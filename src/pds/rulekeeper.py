"""RulekeeperAgent — detects confusion events in turns and scenes.

The rulekeeper runs Haiku against a 5-turn window plus the full rulebook to
detect three kinds of confusion:

1. ``missing_procedure`` — the rulebook has no procedure for what an agent
   tried to do.
2. ``rule_misquote`` — an agent cited a rule that doesn't exist or got the
   wording wrong.
3. ``inconsistent_ruling`` — two agents applied the same rule differently
   across a scene. This is only detected by ``scene_batch_pass`` because it
   needs the full scene context.

The feedback artifact generator uses Sonnet to produce a Markdown report
grouping the annotations into a human-readable form.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .types import AnnotationEvent, ConfusionDetail, TurnEvent, parse_rulebook_version

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


_TURN_PROMPT = """\
You are a rulekeeper observing a TTRPG session. Read the rulebook and the last 5 turns.

Detect confusion ONLY if one of these is true:
1. An agent explicitly states uncertainty about a rule ("I'm not sure if...", "the rules say X but I think Y")
2. An agent attempts an action that has no defined procedure in the rulebook
3. An agent cites a rule passage that doesn't exist or misquotes one that does

If confusion is detected, respond with JSON:
{{
  "rule": "short_slug",
  "type": "missing_procedure" | "rule_misquote",
  "summary": "one sentence description",
  "severity": "low" | "medium" | "high"
}}

Severity guide:
- high: play cannot proceed without a ruling
- medium: different players could rule differently
- low: cosmetic ambiguity only

If no confusion, respond with: null

RULEBOOK:
{rulebook_text}

LAST 5 TURNS:
{formatted_turns}
"""


_SCENE_PROMPT = """\
You are a rulekeeper reviewing a full scene from a TTRPG session.

Detect confusion of any of these types:
1. An agent explicitly states uncertainty about a rule.
2. An agent attempts an action that has no defined procedure in the rulebook.
3. An agent cites a rule passage that doesn't exist or misquotes one that does.
4. Two agents applying the same rule differently (inconsistent_ruling).

Return a JSON array of confusion objects. If no confusion is present, return [].
Each object:
{{
  "turn": <turn number it relates to (use the latest involved turn)>,
  "rule": "short_slug",
  "type": "missing_procedure" | "rule_misquote" | "inconsistent_ruling",
  "summary": "one sentence description",
  "severity": "low" | "medium" | "high"
}}

RULEBOOK:
{rulebook_text}

SCENE TURNS:
{formatted_turns}
"""


_FEEDBACK_PROMPT = """\
You are producing a session feedback artifact for a TTRPG playtest.

You will be given the full rulebook text and a list of confusion annotations
captured during the session. Produce a Markdown document with these sections,
in this order:

# Session Feedback: {session_id}
Rulebook: {rulebook_path} {version} | Date: {date} | Turns: {turns}

## Confusion Events
A numbered list. For each entry use the format:

### N. {{type}}: {{rule}} (severity: {{severity}})
Scene: {{scene}} | Turn {{turn}}
{{summary sentence}}
**Suggested fix:** {{one or two-sentence rulebook patch suggestion}}

## What Worked
Two or three bullet points naming places where the rulebook was applied cleanly
(infer from the absence of confusion in some rule areas).

## Rulebook Gaps
A short prose summary of the most pressing gaps. Group ``missing_procedure``
events together.

Be terse and concrete. Do not invent confusion events — only use the ones in
the annotations list below.

RULEBOOK:
{rulebook_text}

ANNOTATIONS (JSON):
{annotations_json}
"""


def _format_turns(turns: list[TurnEvent]) -> str:
    lines = []
    for t in turns:
        lines.append(f"[turn {t['turn']} · {t['agent']}]: {t['text']}")
    return "\n".join(lines)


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


def _strip_fence(s: str) -> str:
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def _parse_confusion(text: str) -> ConfusionDetail | None:
    s = _strip_fence(text)
    if not s or s.lower() == "null":
        return None
    parsed = json.loads(s)
    if parsed is None:
        return None
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("expected object or null", s, 0)
    # Validate required keys
    for k in ("rule", "type", "summary", "severity"):
        if k not in parsed:
            raise json.JSONDecodeError(f"missing key: {k}", s, 0)
    return {
        "rule": str(parsed["rule"]),
        "type": parsed["type"],
        "summary": str(parsed["summary"]),
        "severity": parsed["severity"],
    }


def _parse_confusion_array(text: str) -> list[dict]:
    s = _strip_fence(text)
    if not s or s.lower() == "null":
        return []
    parsed = json.loads(s)
    if parsed is None:
        return []
    if not isinstance(parsed, list):
        raise json.JSONDecodeError("expected array", s, 0)
    return parsed


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RulekeeperAgent:
    """Detect confusion events using Haiku and produce feedback artifacts."""

    MODEL = "claude-haiku-4-5-20251001"
    FEEDBACK_MODEL = "claude-sonnet-4-6"

    def __init__(self, client: "AsyncAnthropic", rulebook_text: str):
        self.client = client
        self.rulebook_text = rulebook_text

    # ---------------------------------------------------------------- Turn

    async def annotate_turn(
        self, last_5_turns: list[TurnEvent]
    ) -> AnnotationEvent | None:
        """Annotate the most recent turn.

        Returns an ``AnnotationEvent`` either way (``confusion: None`` if the
        rulekeeper decided no confusion is present). Returns ``None`` only if
        the API call itself fails.
        """

        if not last_5_turns:
            return None

        latest_turn = last_5_turns[-1]
        prompt = _TURN_PROMPT.format(
            rulebook_text=self.rulebook_text,
            formatted_turns=_format_turns(last_5_turns[-5:]),
        )

        try:
            response = await self.client.messages.create(
                model=self.MODEL,
                max_tokens=512,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as exc:  # anthropic.APIError, etc.
            print(f"rulekeeper API failure: {exc}", file=sys.stderr)
            return None

        text = _first_text_block(response)
        try:
            confusion = _parse_confusion(text)
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"rulekeeper JSON parse failure: {exc}", file=sys.stderr)
            return None

        return {
            "type": "annotation",
            "turn": int(latest_turn["turn"]),
            "agent": "rulekeeper",
            "confusion": confusion,
            "ts": _now(),
        }

    # --------------------------------------------------------------- Scene

    async def scene_batch_pass(
        self, scene_turns: list[TurnEvent]
    ) -> list[AnnotationEvent]:
        """Detect cross-agent inconsistency across a full scene."""

        if not scene_turns:
            return []

        prompt = _SCENE_PROMPT.format(
            rulebook_text=self.rulebook_text,
            formatted_turns=_format_turns(scene_turns),
        )

        try:
            response = await self.client.messages.create(
                model=self.MODEL,
                max_tokens=2048,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as exc:
            print(f"rulekeeper scene-batch API failure: {exc}", file=sys.stderr)
            return []

        text = _first_text_block(response)
        try:
            entries = _parse_confusion_array(text)
        except (json.JSONDecodeError, ValueError) as exc:
            print(f"rulekeeper scene-batch parse failure: {exc}", file=sys.stderr)
            return []

        out: list[AnnotationEvent] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            turn = int(entry.get("turn", scene_turns[-1]["turn"]))
            confusion: ConfusionDetail = {
                "rule": str(entry.get("rule", "")),
                "type": entry.get("type", "missing_procedure"),
                "summary": str(entry.get("summary", "")),
                "severity": entry.get("severity", "medium"),
            }
            out.append(
                {
                    "type": "annotation",
                    "turn": turn,
                    "agent": "rulekeeper",
                    "confusion": confusion,
                    "ts": _now(),
                }
            )
        return out

    # ------------------------------------------------------------ Feedback

    async def generate_feedback_artifact(
        self,
        transcript_events: list[dict],
        session_id: str,
        rulebook_path: str,
        feedback_dir: str | Path = "feedback",
    ) -> str:
        """Write the session feedback Markdown artifact and return its path."""

        annotations = [
            ev for ev in transcript_events if ev.get("type") == "annotation"
        ]
        turn_count = sum(1 for ev in transcript_events if ev.get("type") == "turn")

        # Map turn → scene for cross-reference
        turn_scene: dict[int, str] = {}
        current_scene = "unknown"
        for ev in transcript_events:
            if ev.get("type") == "checkpoint":
                current_scene = ev.get("scene", current_scene)
            elif ev.get("type") == "turn":
                turn_scene[int(ev["turn"])] = current_scene

        enriched = []
        for ann in annotations:
            if not ann.get("confusion"):
                continue
            enriched.append(
                {
                    "turn": ann["turn"],
                    "scene": turn_scene.get(int(ann["turn"]), "unknown"),
                    **ann["confusion"],
                }
            )

        annotations_json = json.dumps(enriched, indent=2)
        version = parse_rulebook_version(rulebook_path)
        date = datetime.now().strftime("%Y-%m-%d")

        prompt = _FEEDBACK_PROMPT.format(
            session_id=session_id,
            rulebook_path=rulebook_path,
            version=version,
            date=date,
            turns=turn_count,
            rulebook_text=self.rulebook_text,
            annotations_json=annotations_json,
        )

        response = await self.client.messages.create(
            model=self.FEEDBACK_MODEL,
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}],
        )
        markdown = _first_text_block(response)

        out_dir = Path(feedback_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{session_id}-feedback.md"
        out_path.write_text(markdown, encoding="utf-8")
        return str(out_path)
