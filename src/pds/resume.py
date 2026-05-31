"""Session resume — restore an in-progress session from its transcript.

We reconstruct the state from the most recent ``checkpoint`` event, replay
turns since that checkpoint into the orchestrator's in-memory buffers, and
hand control back to ``SessionOrchestrator._turn_loop``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

from .archetype import ArchetypeConfig, load_archetypes
from .session import SessionOrchestrator
from .transcript import (
    find_last_checkpoint,
    get_annotations_for_scene,
    get_scene_summary,
    get_turns_since_checkpoint,
    read_transcript,
)
from .types import (
    AnnotationEvent,
    CheckpointEvent,
    SessionStartEvent,
    StateSnapshot,
    TurnEvent,
)

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


@dataclass
class ResumeContext:
    session_start: SessionStartEvent
    last_checkpoint: CheckpointEvent
    turns_since_checkpoint: list[TurnEvent]
    scene_summaries: dict[str, str] = field(default_factory=dict)
    annotations: list[AnnotationEvent] = field(default_factory=list)


def load_session_for_resume(transcript_path: str | Path) -> ResumeContext:
    """Build the context object needed to resume ``transcript_path``."""

    path = Path(transcript_path)
    events = read_transcript(path)

    session_start = next(
        (e for e in events if e.get("type") == "session_start"), None
    )
    if session_start is None:
        raise ValueError(f"Transcript {path} has no session_start event")

    last_cp = find_last_checkpoint(events)
    if last_cp is None:
        raise ValueError(f"Transcript {path} has no checkpoint to resume from")

    turns = get_turns_since_checkpoint(events, last_cp["id"])

    # All scene summaries by checkpoint id
    summaries: dict[str, str] = {}
    for ev in events:
        if ev.get("type") == "scene_summary":
            summaries[ev["id"]] = ev.get("summary", "")

    annotations: list[AnnotationEvent] = [
        e for e in events if e.get("type") == "annotation"
    ]

    return ResumeContext(
        session_start=session_start,  # type: ignore[arg-type]
        last_checkpoint=last_cp,
        turns_since_checkpoint=turns,
        scene_summaries=summaries,
        annotations=annotations,
    )


def resume_session(
    context: ResumeContext,
    rulebook_text: str,
    archetypes: list[ArchetypeConfig],
    transcript_path: Path,
    state_path: Path,
    console: Console,
    client: "AsyncAnthropic",
) -> SessionOrchestrator:
    """Reconstruct a ``SessionOrchestrator`` ready to ``await orch.resume()``."""

    snap: StateSnapshot = context.last_checkpoint["state_snapshot"]
    orch = SessionOrchestrator(
        rulebook_text=rulebook_text,
        rulebook_path=context.session_start["rulebook"],
        archetypes=archetypes,
        transcript_path=transcript_path,
        state_path=state_path,
        gm_mode=context.session_start.get("gm_mode", "human"),
        console=console,
        client=client,
        session_id=context.session_start["session_id"],
    )

    # Override initial state with the checkpointed snapshot
    orch.state._state = dict(snap)  # type: ignore[assignment]
    orch.state.write()

    # Restore scene + turn counters
    orch.scene_name = snap["scene"]
    orch.scene_turn = snap.get("scene_turn", 0)

    # Derive checkpoint_index from the id, e.g. cp_004 → index 3 (so next is cp_005)
    cp_id = context.last_checkpoint["id"]
    try:
        cp_num = int(cp_id.split("_")[-1])
    except ValueError:
        cp_num = 1
    orch.checkpoint_index = cp_num - 1

    # Replay turns into the orchestrator's buffers without re-writing them.
    for t in context.turns_since_checkpoint:
        orch._scene_turn_buffer.append(t)
        orch._all_turns.append(t)
        orch.global_turn = max(orch.global_turn, int(t["turn"]) + 1)

    # Rebuild prior scene summaries from earlier checkpoints
    for cp_id, summary in context.scene_summaries.items():
        if cp_id == context.last_checkpoint["id"]:
            # this is the upcoming scene's id, not a prior one
            continue
        orch._prior_scene_summaries.append((cp_id, summary))

    # Carry over confusion counter
    orch._confusion_count = sum(
        1 for a in context.annotations if a.get("confusion")
    )

    return orch
