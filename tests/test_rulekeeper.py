"""Unit tests for ``pds.rulekeeper.RulekeeperAgent``.

These tests use a mocked AsyncAnthropic client; they assert the shape of the
annotations the rulekeeper produces given a controlled response.
"""

from __future__ import annotations

import json

import pytest

from pds.rulekeeper import RulekeeperAgent


def _turn(n: int, agent: str, text: str) -> dict:
    return {
        "type": "turn",
        "turn": n,
        "agent": agent,
        "text": text,
        "rule_refs": [],
        "state_delta": None,
        "source": "ai",
        "ts": "2026-01-01T00:00:00+00:00",
    }


async def test_annotate_turn_detects_explicit_uncertainty(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response(
        json.dumps(
            {
                "rule": "intimidate_dc",
                "type": "missing_procedure",
                "summary": "Powergamer asks what DC governs Intimidate vs hostile NPC.",
                "severity": "high",
            }
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn(
        [_turn(1, "powergamer", "I'm not sure if Intimidate is contested or flat.")]
    )
    assert ann is not None
    assert ann["confusion"]["type"] == "missing_procedure"
    assert ann["turn"] == 1


async def test_annotate_turn_detects_missing_procedure(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response(
        json.dumps(
            {
                "rule": "stealth_during_combat",
                "type": "missing_procedure",
                "summary": "No rule for stealth in active combat.",
                "severity": "medium",
            }
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn(
        [_turn(2, "storyteller", "Dren slips behind the bar mid-fight.")]
    )
    assert ann is not None
    assert ann["confusion"]["severity"] == "medium"


async def test_annotate_turn_returns_null_for_clean_turn(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response("null")
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn(
        [_turn(3, "powergamer", "Kira walks across the room.")]
    )
    assert ann is not None
    assert ann["confusion"] is None


async def test_annotate_turn_handles_api_failure(sample_rulebook_text):
    class FailingClient:
        class messages:
            @staticmethod
            async def create(**kw):
                raise RuntimeError("boom")

    rk = RulekeeperAgent(FailingClient(), sample_rulebook_text)
    ann = await rk.annotate_turn([_turn(1, "powergamer", "anything")])
    assert ann is None


async def test_scene_batch_detects_inconsistency(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response(
        json.dumps(
            [
                {
                    "turn": 3,
                    "rule": "intimidate_dc",
                    "type": "inconsistent_ruling",
                    "summary": "Two players applied Intimidate differently.",
                    "severity": "high",
                }
            ]
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    anns = await rk.scene_batch_pass(
        [
            _turn(1, "powergamer", "I intimidate as a flat check."),
            _turn(2, "storyteller", "I intimidate as a contested check."),
            _turn(3, "gm", "ok."),
        ]
    )
    assert len(anns) == 1
    assert anns[0]["confusion"]["type"] == "inconsistent_ruling"
    assert anns[0]["turn"] == 3


async def test_severity_high_for_blocking_confusion(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response(
        json.dumps(
            {
                "rule": "death_save",
                "type": "missing_procedure",
                "summary": "Kira is dying and the rules don't cover stabilization.",
                "severity": "high",
            }
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn([_turn(4, "gm", "Kira goes down.")])
    assert ann is not None
    assert ann["confusion"]["severity"] == "high"


async def test_severity_low_for_cosmetic(
    anthropic_client_mock, sample_rulebook_text
):
    anthropic_client_mock.queue_response(
        json.dumps(
            {
                "rule": "spelling",
                "type": "rule_misquote",
                "summary": "Minor wording inconsistency.",
                "severity": "low",
            }
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn([_turn(5, "powergamer", "I think it's spelled differently.")])
    assert ann["confusion"]["severity"] == "low"


async def test_generate_feedback_artifact_writes_file(
    anthropic_client_mock, sample_rulebook_text, tmp_path
):
    anthropic_client_mock.queue_response(
        "# Session Feedback: abc\n\nrulebook patched.\n"
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    events = [
        {
            "type": "session_start",
            "session_id": "abc",
            "rulebook": "rules/heroes-v0.1.md",
            "players": ["powergamer"],
            "gm_mode": "human",
            "resolved_models": {},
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
                "characters": {},
            },
        },
        _turn(1, "powergamer", "hi"),
        {
            "type": "annotation",
            "turn": 1,
            "agent": "rulekeeper",
            "confusion": {
                "rule": "intimidate_dc",
                "type": "missing_procedure",
                "summary": "no DC",
                "severity": "high",
            },
            "ts": "2026-01-01T00:00:01+00:00",
        },
    ]
    path = await rk.generate_feedback_artifact(
        events,
        session_id="abc",
        rulebook_path="rules/heroes-v0.1.md",
        feedback_dir=tmp_path,
    )
    assert path.endswith("abc-feedback.md")
    assert (tmp_path / "abc-feedback.md").exists()
