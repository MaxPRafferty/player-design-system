"""Tests for the JSONL transcript writer and read helpers."""

from __future__ import annotations

from pathlib import Path

from pds.transcript import (
    TranscriptWriter,
    find_last_checkpoint,
    get_annotations_for_scene,
    get_scene_summary,
    get_turns_since_checkpoint,
    read_transcript,
)


def _sample_turn(n: int, agent: str = "gm") -> dict:
    return {
        "type": "turn",
        "turn": n,
        "agent": agent,
        "text": f"turn {n}",
        "rule_refs": [],
        "state_delta": None,
        "source": "human",
        "ts": "2026-01-01T00:00:00+00:00",
    }


def _sample_cp(n: int, scene: str = "scene_1") -> dict:
    return {
        "type": "checkpoint",
        "id": f"cp_{n:03d}",
        "scene": scene,
        "state_snapshot": {
            "scene": scene,
            "scene_turn": 0,
            "checkpoint_id": f"cp_{n:03d}",
            "rulebook_version": "v0.1",
            "state_stale": False,
            "characters": {},
        },
    }


def test_write_and_read_turn(tmp_transcript_path: Path):
    turn = _sample_turn(0)
    with TranscriptWriter(tmp_transcript_path) as tw:
        tw.write_turn(turn)

    events = read_transcript(tmp_transcript_path)
    assert events == [turn]


def test_write_all_event_types(tmp_transcript_path: Path):
    events_in = [
        {
            "type": "session_start",
            "session_id": "abc",
            "rulebook": "rules/x.md",
            "players": ["p1"],
            "gm_mode": "human",
            "resolved_models": {"p1": "claude-sonnet-4-6"},
            "ts": "2026-01-01T00:00:00+00:00",
        },
        _sample_cp(1),
        _sample_turn(0),
        {
            "type": "annotation",
            "turn": 0,
            "agent": "rulekeeper",
            "confusion": None,
            "ts": "2026-01-01T00:00:01+00:00",
        },
        {
            "type": "scene_summary",
            "id": "cp_001",
            "scene": "scene_1",
            "summary": "stuff happened",
            "fallback": False,
            "ts": "2026-01-01T00:00:02+00:00",
        },
        {
            "type": "session_end",
            "scenes": 1,
            "turns": 1,
            "confusion_events": 0,
            "ts": "2026-01-01T00:00:03+00:00",
        },
    ]
    with TranscriptWriter(tmp_transcript_path) as tw:
        for ev in events_in:
            tw.write(ev)

    events_out = read_transcript(tmp_transcript_path)
    assert events_out == events_in


def test_find_last_checkpoint_returns_latest(tmp_transcript_path: Path):
    with TranscriptWriter(tmp_transcript_path) as tw:
        tw.write(_sample_cp(1))
        tw.write(_sample_turn(0))
        tw.write(_sample_cp(2))
        tw.write(_sample_turn(1))
        tw.write(_sample_cp(3))

    events = read_transcript(tmp_transcript_path)
    cp = find_last_checkpoint(events)
    assert cp is not None
    assert cp["id"] == "cp_003"


def test_find_last_checkpoint_none():
    assert find_last_checkpoint([_sample_turn(0)]) is None


def test_get_turns_since_checkpoint(tmp_transcript_path: Path):
    events = [
        _sample_cp(1),
        _sample_turn(0),
        _sample_cp(2),
        _sample_turn(1),
        _sample_turn(2),
    ]
    after = get_turns_since_checkpoint(events, "cp_002")
    assert [t["turn"] for t in after] == [1, 2]


def test_get_annotations_for_scene_handles_out_of_order(tmp_transcript_path: Path):
    # Annotation arrives in the JSONL AFTER a later checkpoint, but
    # references a turn that was inside the first scene.
    events = [
        _sample_cp(1, scene="scene_1"),
        _sample_turn(0, agent="gm"),
        _sample_turn(1, agent="powergamer"),
        _sample_cp(2, scene="scene_2"),
        _sample_turn(2, agent="gm"),
        {
            "type": "annotation",
            "turn": 1,  # references the previous scene
            "agent": "rulekeeper",
            "confusion": {
                "rule": "intimidate",
                "type": "missing_procedure",
                "summary": "no DC",
                "severity": "high",
            },
            "ts": "2026-01-01T00:00:10+00:00",
        },
    ]
    anns = get_annotations_for_scene(events, "scene_1")
    assert len(anns) == 1
    assert anns[0]["turn"] == 1


def test_get_scene_summary(tmp_transcript_path: Path):
    events = [
        {
            "type": "scene_summary",
            "id": "cp_002",
            "scene": "tavern",
            "summary": "they argued",
            "fallback": False,
            "ts": "2026-01-01T00:00:01+00:00",
        }
    ]
    assert get_scene_summary(events, "cp_002") == "they argued"
    assert get_scene_summary(events, "cp_999") is None


def test_flush_on_each_write(tmp_transcript_path: Path):
    # Simulate a crash by re-reading the file after each write without
    # closing the writer.
    tw = TranscriptWriter(tmp_transcript_path).open()
    try:
        for i in range(3):
            tw.write(_sample_turn(i))
            on_disk = read_transcript(tmp_transcript_path)
            assert len(on_disk) == i + 1
    finally:
        tw.close()
