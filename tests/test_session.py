"""End-to-end session tests using a mocked AsyncAnthropic client.

These tests exercise the orchestrator's public-ish methods directly rather
than going through stdin, because the turn loop pulls input from the
terminal. We invoke ``handle_gm_narration`` and ``_handle_end_command``
explicitly.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from rich.console import Console

from pds.archetype import ArchetypeConfig
from pds.session import SessionOrchestrator
from pds.transcript import find_last_checkpoint, read_transcript


def _archetype(name: str) -> ArchetypeConfig:
    return ArchetypeConfig(
        name=name,
        description="test",
        model="claude",
        model_version=None,
        human=False,
        system_prompt=f"You are {name}.",
        raw_voice_traits=[],
    )


async def test_full_session_single_scene(tmp_path: Path, anthropic_client_mock):
    """A GM narration + 2 player turns + /end yields a complete transcript."""

    # Queue responses for, in order:
    #   1. state extraction (Haiku) → null (no state change)
    #   2. player powergamer response
    #   3. rulekeeper annotate_turn → null
    #   4. player storyteller response
    #   5. rulekeeper annotate_turn → null
    #   6. scene_batch_pass on /end → []
    #   7. generate_feedback_artifact → markdown
    anthropic_client_mock._queue.extend(
        [
            "null",
            "Kira eyes the half-orc and steps forward.",
            "null",
            "Dren slips a vial out of his satchel.",
            "null",
            "[]",
            "# Feedback: test\n",
        ]
    )

    archetypes = [_archetype("powergamer"), _archetype("storyteller")]
    transcript_path = tmp_path / "test.jsonl"
    state_path = tmp_path / "test.state.json"

    orch = SessionOrchestrator(
        rulebook_text="# Rules\n",
        rulebook_path="rules/test.md",
        archetypes=archetypes,
        transcript_path=transcript_path,
        state_path=state_path,
        gm_mode="human",
        console=Console(record=True),
        client=anthropic_client_mock,
        session_id="test-session",
    )

    # Manually run start() preamble (writes session_start + cp_001), then
    # one GM narration cycle, then /end.
    orch.transcript.open()
    from pds.archetype import resolve_model_string

    resolved_models = {a.name: resolve_model_string(a) for a in archetypes}
    orch.transcript.write_session_start(
        {
            "type": "session_start",
            "session_id": orch.session_id,
            "rulebook": orch.rulebook_path,
            "players": [a.name for a in archetypes],
            "gm_mode": "human",
            "resolved_models": resolved_models,
            "ts": "2026-01-01T00:00:00+00:00",
        }
    )
    orch._write_checkpoint()

    await orch.handle_gm_narration("A half-orc demands the silver chain.")
    # Drain fire-and-forget annotations
    if orch._pending_annotations:
        await asyncio.gather(
            *orch._pending_annotations, return_exceptions=True
        )
        orch._pending_annotations = []
    await orch._handle_end_command()

    events = read_transcript(transcript_path)
    types = [e["type"] for e in events]
    assert "session_start" in types
    assert "checkpoint" in types
    assert types.count("turn") == 3  # gm + 2 players
    assert "session_end" in types
    end_event = next(e for e in events if e["type"] == "session_end")
    assert end_event["turns"] >= 3
    assert end_event["scenes"] >= 1


async def test_session_resume_continues_from_checkpoint(
    tmp_path: Path, anthropic_client_mock
):
    """A transcript with a checkpoint can be loaded for resume."""

    from pds.resume import load_session_for_resume, resume_session

    # Craft a transcript with session_start + cp_001 + a couple of turns
    transcript_path = tmp_path / "resume.jsonl"
    events_in = [
        {
            "type": "session_start",
            "session_id": "resume-session",
            "rulebook": str(tmp_path / "rules.md"),
            "players": ["powergamer"],
            "gm_mode": "human",
            "resolved_models": {"powergamer": "claude-sonnet-4-6"},
            "ts": "2026-01-01T00:00:00+00:00",
        },
        {
            "type": "checkpoint",
            "id": "cp_001",
            "scene": "scene_1",
            "state_snapshot": {
                "scene": "scene_1",
                "scene_turn": 0,
                "checkpoint_id": "cp_001",
                "rulebook_version": "v0.1",
                "state_stale": False,
                "characters": {"Kira": {"conditions": [], "notes": ""}},
            },
        },
        {
            "type": "turn",
            "turn": 0,
            "agent": "gm",
            "text": "the door creaks open.",
            "rule_refs": [],
            "state_delta": None,
            "source": "human",
            "ts": "2026-01-01T00:00:01+00:00",
        },
    ]
    with transcript_path.open("w", encoding="utf-8") as fp:
        for ev in events_in:
            fp.write(json.dumps(ev) + "\n")

    # Write a minimal rulebook so resume can read it
    (tmp_path / "rules.md").write_text("# rules\n")

    ctx = load_session_for_resume(transcript_path)
    assert ctx.session_start["session_id"] == "resume-session"
    assert ctx.last_checkpoint["id"] == "cp_001"
    assert len(ctx.turns_since_checkpoint) == 1

    archetypes = [_archetype("powergamer")]
    orch = resume_session(
        context=ctx,
        rulebook_text="# rules\n",
        archetypes=archetypes,
        transcript_path=transcript_path,
        state_path=tmp_path / "resume.state.json",
        console=Console(record=True),
        client=anthropic_client_mock,
    )
    assert orch.scene_name == "scene_1"
    assert orch.global_turn == 1  # next turn number after replayed turn 0


async def test_pending_annotations_drained_at_scene_boundary(
    tmp_path: Path, anthropic_client_mock
):
    """``/scene`` awaits pending annotation tasks before checkpointing."""

    anthropic_client_mock._queue.extend(
        [
            "null",  # state extraction
            "ok.",  # powergamer response
            "null",  # annotate_turn
            "[]",  # scene_batch_pass
            "scene summary text",  # scene summary
        ]
    )

    archetypes = [_archetype("powergamer")]
    transcript_path = tmp_path / "test.jsonl"
    state_path = tmp_path / "test.state.json"

    orch = SessionOrchestrator(
        rulebook_text="# Rules\n",
        rulebook_path="rules/test.md",
        archetypes=archetypes,
        transcript_path=transcript_path,
        state_path=state_path,
        gm_mode="human",
        console=Console(record=True),
        client=anthropic_client_mock,
        session_id="scene-test",
    )
    orch.transcript.open()
    orch._write_checkpoint()

    await orch.handle_gm_narration("the lights flicker.")
    assert orch._pending_annotations  # at least one task fired

    await orch._handle_scene_command("hallway")
    assert orch._pending_annotations == []
    assert orch.scene_name == "hallway"

    events = read_transcript(transcript_path)
    summaries = [e for e in events if e["type"] == "scene_summary"]
    assert summaries  # one summary was written
