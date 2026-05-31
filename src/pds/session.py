"""SessionOrchestrator — the main asyncio runtime.

Owns the transcript writer, state manager, rulekeeper, and the running turn
loop. Player turns drive Claude calls; rulekeeper annotation is fired
fire-and-forget via ``asyncio.create_task`` and tracked in
``_pending_annotations``. Pending annotations are drained at scene boundaries
and on ``/end`` so we never lose annotations to a session crash.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel

from .archetype import ArchetypeConfig, resolve_model_string
from .rulekeeper import RulekeeperAgent
from .state import StateCommandError, StateManager
from .transcript import TranscriptWriter
from .types import (
    AnnotationEvent,
    CheckpointEvent,
    SceneSummaryEvent,
    SessionEndEvent,
    SessionStartEvent,
    StateSnapshot,
    TurnEvent,
    parse_rulebook_version,
)

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _first_text_block(response: Any) -> str:
    content = getattr(response, "content", None)
    if not content:
        return ""
    for block in content:
        text = getattr(block, "text", None)
        if text:
            return text
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text", "")
    return ""


_SCENE_SUMMARY_PROMPT = """\
Summarize this TTRPG scene in <=500 tokens. Focus on:
- What happened (who did what to whom).
- Outstanding open threads / unresolved actions.
- Notable rule references invoked.

Scene name: {scene}

TURNS:
{turns}
"""


class SessionOrchestrator:
    SCENE_SUMMARY_MODEL = "claude-haiku-4-5-20251001"

    def __init__(
        self,
        rulebook_text: str,
        rulebook_path: str,
        archetypes: list[ArchetypeConfig],
        transcript_path: Path,
        state_path: Path,
        gm_mode: Literal["human", "autonomous"],
        console: Console,
        client: "AsyncAnthropic",
        session_id: str | None = None,
        autonomous_gm: Any = None,
    ):
        self.rulebook_text = rulebook_text
        self.rulebook_path = rulebook_path
        self.archetypes = archetypes
        self.transcript_path = transcript_path
        self.state_path = state_path
        self.gm_mode: Literal["human", "autonomous"] = gm_mode
        self.console = console
        self.client = client
        self.session_id = session_id or uuid.uuid4().hex
        self.autonomous_gm = autonomous_gm

        rulebook_version = parse_rulebook_version(rulebook_path)
        initial_state: StateSnapshot = {
            "scene": "scene_1",
            "scene_turn": 0,
            "checkpoint_id": "cp_001",
            "rulebook_version": rulebook_version,
            "state_stale": False,
            "characters": {},
        }
        self.state = StateManager(state_path, initial_state)
        self.transcript = TranscriptWriter(transcript_path)
        self.rulekeeper = RulekeeperAgent(client, rulebook_text)

        self.scene_name: str = "scene_1"
        self.scene_turn: int = 0
        self.global_turn: int = 0
        self.checkpoint_index: int = 0
        self._scene_count: int = 1
        self._confusion_count: int = 0
        self._pending_annotations: list[asyncio.Task] = []
        self._scene_turn_buffer: list[TurnEvent] = []
        self._prior_scene_summaries: list[tuple[str, str]] = []
        self._all_turns: list[TurnEvent] = []
        self._human_overrides: set[str] = set()

    # --------------------------------------------------------------- Start

    async def start(self, players: list[str]) -> None:
        """Run a fresh session from the beginning."""

        self.transcript.open()

        resolved_models = {a.name: resolve_model_string(a) for a in self.archetypes}
        session_start: SessionStartEvent = {
            "type": "session_start",
            "session_id": self.session_id,
            "rulebook": self.rulebook_path,
            "players": players,
            "gm_mode": self.gm_mode,
            "resolved_models": resolved_models,
            "ts": _now(),
        }
        self.transcript.write_session_start(session_start)

        # cp_001 — initial checkpoint
        self.checkpoint_index = 0
        self._write_checkpoint()

        await self._turn_loop()

    async def resume(self) -> None:
        """Continue a session that already wrote a session_start + checkpoint."""

        self.transcript.open()
        await self._turn_loop()

    # ---------------------------------------------------------------- Loop

    async def _turn_loop(self) -> None:
        loop = asyncio.get_event_loop()
        self.console.print(
            Panel.fit(
                "Type GM narration to advance the scene. "
                "Slash commands: /scene, /human, /state, /state set, /end.",
                title="pds session",
                border_style="cyan",
            )
        )

        while True:
            try:
                line = await loop.run_in_executor(None, self._read_line)
            except KeyboardInterrupt:
                self.console.print(
                    "[yellow]KeyboardInterrupt — use /end to finish cleanly.[/yellow]"
                )
                continue

            if line is None:
                # EOF
                await self._handle_end_command()
                break

            line = line.strip()
            if not line:
                continue

            if line.startswith("/"):
                stop = await self.handle_command(line)
                if stop:
                    break
            else:
                await self.handle_gm_narration(line)

    def _read_line(self) -> str | None:
        try:
            return input("gm> ")
        except EOFError:
            return None

    # ---------------------------------------------------------------- Turn handling

    async def handle_gm_narration(self, text: str, source: str = "human") -> None:
        """Append a GM turn, run state extraction, then run each player turn."""

        gm_turn: TurnEvent = {
            "type": "turn",
            "turn": self.global_turn,
            "agent": "gm",
            "text": text,
            "rule_refs": [],
            "state_delta": None,
            "source": source,  # type: ignore[typeddict-item]
            "ts": _now(),
        }
        self._record_turn(gm_turn)

        # State extraction is awaited — agents need fresh state before responding.
        try:
            await self.state.extract_and_merge(text, self.client)
        except Exception as exc:  # safety net only
            print(f"state extraction error: {exc}", file=sys.stderr)

        # Update tracked scene_turn on state snapshot
        cur = self.state._state  # internal mutation OK from orchestrator
        cur["scene"] = self.scene_name
        cur["scene_turn"] = self.scene_turn
        self.state.write()

        for archetype in self.archetypes:
            await self._handle_player_turn(archetype)

        self.scene_turn += 1

    async def _handle_player_turn(self, archetype: ArchetypeConfig) -> None:
        is_human = archetype.human or archetype.name in self._human_overrides
        text: str
        source: str

        if is_human:
            loop = asyncio.get_event_loop()
            self.console.print(f"[bold]{archetype.name}[/bold] (human):")
            line = await loop.run_in_executor(None, lambda: input(f"{archetype.name}> "))
            text = line.strip()
            source = "human"
        else:
            try:
                text = await self._call_player_agent(archetype)
                source = "ai"
            except Exception as exc:
                self.console.print(
                    f"[yellow]API failure for {archetype.name}: {exc}. "
                    f"Retrying once after 2s...[/yellow]"
                )
                await asyncio.sleep(2)
                try:
                    text = await self._call_player_agent(archetype)
                    source = "ai"
                except Exception as exc2:
                    self.console.print(
                        f"[red]WARNING: API failure, taking over as "
                        f"{archetype.name}[/red] ({exc2})"
                    )
                    loop = asyncio.get_event_loop()
                    text = (
                        await loop.run_in_executor(
                            None, lambda: input(f"{archetype.name} (fallback)> ")
                        )
                    ).strip()
                    source = "fallback_human"

        turn: TurnEvent = {
            "type": "turn",
            "turn": self.global_turn,
            "agent": archetype.name,
            "text": text,
            "rule_refs": [],
            "state_delta": None,
            "source": source,  # type: ignore[typeddict-item]
            "ts": _now(),
        }
        self._record_turn(turn)

        # Fire-and-forget rulekeeper annotation
        task = asyncio.create_task(self._annotate_turn(turn["turn"]))
        self._pending_annotations.append(task)

    async def _call_player_agent(self, archetype: ArchetypeConfig) -> str:
        model_string = resolve_model_string(archetype)
        messages = await self._build_agent_context(archetype)

        response = await self.client.messages.create(
            model=model_string,
            max_tokens=1024,
            system=archetype.system_prompt,
            messages=messages,
        )
        text = _first_text_block(response).strip()
        self.console.print(
            Panel(Markdown(text), title=archetype.name, border_style="green")
        )
        return text

    async def _build_agent_context(
        self, archetype: ArchetypeConfig
    ) -> list[dict]:
        """Build the ``messages`` list for a player agent call.

        We use a single user turn that bundles the rulebook, current state,
        prior-scene summaries, and current-scene turns verbatim. The model is
        instructed (via its system prompt) to respond as the named character.
        """

        sections: list[str] = []
        sections.append("RULEBOOK:\n" + self.rulebook_text)
        sections.append("CURRENT STATE:\n" + _format_state(self.state.current))

        if self._prior_scene_summaries:
            summaries = "\n\n".join(
                f"[Scene: {name}]\n{summary}"
                for name, summary in self._prior_scene_summaries
            )
            sections.append("PRIOR SCENES:\n" + summaries)

        if self._scene_turn_buffer:
            sections.append(
                "CURRENT SCENE TURNS SO FAR:\n"
                + "\n".join(
                    f"[turn {t['turn']} · {t['agent']}]: {t['text']}"
                    for t in self._scene_turn_buffer
                )
            )

        sections.append(
            f"You are {archetype.name}. Respond with your next action or "
            f"line. Cite rulebook sections when you invoke them."
        )

        content = "\n\n".join(sections)
        return [{"role": "user", "content": content}]

    # --------------------------------------------------------------- Annotate

    async def _annotate_turn(self, turn_num: int) -> None:
        """Fire-and-forget rulekeeper invocation for a turn."""

        try:
            # Find the 5 turns ending at turn_num
            relevant = [t for t in self._all_turns if int(t["turn"]) <= turn_num]
            last5 = relevant[-5:]
            annotation = await self.rulekeeper.annotate_turn(last5)
            if annotation is None:
                return
            self.transcript.write_annotation(annotation)
            if annotation.get("confusion"):
                self._confusion_count += 1
                conf = annotation["confusion"]
                self.console.print(
                    f"[magenta]rulekeeper:[/magenta] turn {turn_num} — "
                    f"{conf['type']} ({conf['severity']}): {conf['summary']}"
                )
        except Exception as exc:  # never raise from fire-and-forget
            print(f"annotation task error: {exc}", file=sys.stderr)

    # --------------------------------------------------------------- Commands

    async def handle_command(self, line: str) -> bool:
        """Dispatch a slash command. Returns ``True`` if the loop should exit."""

        parts = line.split(maxsplit=1)
        cmd = parts[0]
        rest = parts[1] if len(parts) > 1 else ""

        if cmd == "/end":
            await self._handle_end_command()
            return True
        if cmd == "/scene":
            await self._handle_scene_command(rest or None)
            return False
        if cmd == "/human":
            self._handle_human_toggle(rest.strip())
            return False
        if cmd == "/state":
            if rest.startswith("set"):
                expr = rest[len("set") :].strip()
                try:
                    self.state.apply_command(expr)
                    self.console.print("[green]state updated.[/green]")
                except StateCommandError as exc:
                    self.console.print(f"[red]{exc}[/red]")
            else:
                self.state.print_state(self.console)
            return False

        self.console.print(f"[yellow]unknown command: {cmd}[/yellow]")
        return False

    def _handle_human_toggle(self, agent_name: str) -> None:
        if not agent_name:
            self.console.print(
                "[yellow]/human requires an agent name.[/yellow]"
            )
            return
        if agent_name in self._human_overrides:
            self._human_overrides.discard(agent_name)
            self.console.print(
                f"[cyan]{agent_name} returned to AI control.[/cyan]"
            )
        else:
            self._human_overrides.add(agent_name)
            self.console.print(
                f"[cyan]{agent_name} now under human control.[/cyan]"
            )

    async def _handle_scene_command(self, name: str | None) -> None:
        # Drain annotations for this scene
        if self._pending_annotations:
            await asyncio.gather(
                *self._pending_annotations, return_exceptions=True
            )
            self._pending_annotations = []

        # Scene-batch rulekeeper pass
        batch = await self.rulekeeper.scene_batch_pass(
            list(self._scene_turn_buffer)
        )
        for ann in batch:
            self.transcript.write_annotation(ann)
            if ann.get("confusion"):
                self._confusion_count += 1

        summary_text, fallback = await self._summarize_scene(
            list(self._scene_turn_buffer)
        )
        cp_id = f"cp_{self.checkpoint_index + 1:03d}"
        summary_event: SceneSummaryEvent = {
            "type": "scene_summary",
            "id": f"cp_{self.checkpoint_index + 1:03d}",
            "scene": self.scene_name,
            "summary": summary_text,
            "fallback": fallback,
            "ts": _now(),
        }
        # The scene-summary id references the CURRENT scene's checkpoint.
        summary_event["id"] = f"cp_{self.checkpoint_index + 1:03d}"
        self.transcript.write_scene_summary(summary_event)
        self._prior_scene_summaries.append((self.scene_name, summary_text))

        # Advance to new scene + checkpoint
        self.checkpoint_index += 1
        self._scene_count += 1
        self.scene_name = name.strip() if name else f"scene_{self._scene_count}"
        self.scene_turn = 0
        self._scene_turn_buffer = []

        # Update state snapshot to reflect new scene
        cur = self.state._state
        cur["scene"] = self.scene_name
        cur["scene_turn"] = 0
        cur["checkpoint_id"] = f"cp_{self.checkpoint_index + 1:03d}"
        self.state.write()

        self._write_checkpoint()

    def _write_checkpoint(self) -> None:
        cp_id = f"cp_{self.checkpoint_index + 1:03d}"
        snap = self.state.current
        snap["checkpoint_id"] = cp_id
        snap["scene"] = self.scene_name
        snap["scene_turn"] = self.scene_turn
        cp: CheckpointEvent = {
            "type": "checkpoint",
            "id": cp_id,
            "scene": self.scene_name,
            "state_snapshot": snap,
        }
        self.transcript.write_checkpoint(cp)

    async def _summarize_scene(
        self, turns: list[TurnEvent]
    ) -> tuple[str, bool]:
        if not turns:
            return ("(empty scene)", False)

        formatted = "\n".join(
            f"[turn {t['turn']} · {t['agent']}]: {t['text']}" for t in turns
        )
        prompt = _SCENE_SUMMARY_PROMPT.format(
            scene=self.scene_name, turns=formatted
        )

        try:
            response = await self.client.messages.create(
                model=self.SCENE_SUMMARY_MODEL,
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}],
            )
            summary = _first_text_block(response).strip()
            if not summary:
                raise RuntimeError("empty summary response")
            return (summary, False)
        except Exception as exc:
            self.console.print(
                f"[yellow]WARNING: scene summary failed ({exc}), "
                f"using last 10 turns as fallback.[/yellow]"
            )
            tail = turns[-10:]
            fallback_text = "FALLBACK: last {n} turns\n".format(n=len(tail))
            fallback_text += "\n".join(
                f"[turn {t['turn']} · {t['agent']}]: {t['text']}" for t in tail
            )
            return (fallback_text, True)

    async def _handle_end_command(self) -> None:
        # Drain any pending annotations
        if self._pending_annotations:
            await asyncio.gather(
                *self._pending_annotations, return_exceptions=True
            )
            self._pending_annotations = []

        # Scene-batch for the final scene
        batch = await self.rulekeeper.scene_batch_pass(
            list(self._scene_turn_buffer)
        )
        for ann in batch:
            self.transcript.write_annotation(ann)
            if ann.get("confusion"):
                self._confusion_count += 1

        # Read the events back from disk to capture out-of-order annotations.
        events = _read_events(self.transcript_path)

        try:
            feedback_path = await self.rulekeeper.generate_feedback_artifact(
                events,
                session_id=self.session_id,
                rulebook_path=self.rulebook_path,
            )
            self.console.print(
                f"[green]feedback artifact:[/green] {feedback_path}"
            )
        except Exception as exc:
            self.console.print(
                f"[red]feedback generation failed: {exc}[/red]"
            )

        end_event: SessionEndEvent = {
            "type": "session_end",
            "scenes": self._scene_count,
            "turns": self.global_turn,
            "confusion_events": self._confusion_count,
            "ts": _now(),
        }
        self.transcript.write_session_end(end_event)
        self.transcript.close()

    # ----------------------------------------------------------------- Util

    def _record_turn(self, turn: TurnEvent) -> None:
        self.transcript.write_turn(turn)
        self._scene_turn_buffer.append(turn)
        self._all_turns.append(turn)
        self.global_turn += 1


def _format_state(state: StateSnapshot) -> str:
    lines = [f"scene={state['scene']} turn={state['scene_turn']}"]
    if state.get("state_stale"):
        lines.append("[STALE — extraction failure]")
    for name, char in sorted(state["characters"].items()):
        conds = ", ".join(char["conditions"]) or "—"
        notes = char["notes"] or "—"
        lines.append(f"  {name}: conditions=[{conds}] notes={notes!r}")
    return "\n".join(lines)


def _read_events(path: Path) -> list[dict]:
    from .transcript import read_transcript

    if not path.exists():
        return []
    return read_transcript(path)
