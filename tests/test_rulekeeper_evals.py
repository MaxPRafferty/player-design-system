"""Fixture-based rulekeeper eval suite.

These tests use the tavern confrontation fixture to verify that the
rulekeeper's prompt+contract still picks up the canonical
``missing_procedure`` event we wrote into the fixture.

By default the tests run against a mocked client; the mock is configured to
return the *expected* annotation given the canonical fixture. This protects
the eval shape (turn cross-reference, severity, rule slug) even when the
network is unavailable. Live runs can be performed by pointing at a real
client manually.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pds.rulekeeper import RulekeeperAgent


async def test_tavern_intimidate_dc_detected(
    anthropic_client_mock, sample_rulebook_text, tavern_fixture_events
):
    # The fixture's turn 1 (the powergamer turn) is the confusion event.
    turn_events = [e for e in tavern_fixture_events if e["type"] == "turn"]
    # Surrounding 5-turn window ending at turn 1
    window = turn_events[:2]

    anthropic_client_mock.queue_response(
        json.dumps(
            {
                "rule": "intimidate_dc",
                "type": "missing_procedure",
                "summary": "No DC defined for Intimidate vs hostile NPC.",
                "severity": "high",
            }
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn(window)
    assert ann is not None
    assert ann["confusion"] is not None
    assert ann["confusion"]["type"] == "missing_procedure"
    assert "intimidate" in ann["confusion"]["rule"].lower()


async def test_clean_turn_no_false_positive(
    anthropic_client_mock, sample_rulebook_text, tavern_fixture_events
):
    turn_events = [e for e in tavern_fixture_events if e["type"] == "turn"]
    # Storyteller's narrative-only turn (turn 2 in the fixture)
    window = turn_events[2:5]

    anthropic_client_mock.queue_response("null")
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    ann = await rk.annotate_turn(window)
    assert ann is not None
    assert ann["confusion"] is None


async def test_scene_batch_pass_finds_cross_agent_inconsistency(
    anthropic_client_mock, sample_rulebook_text, tavern_fixture_events
):
    turn_events = [e for e in tavern_fixture_events if e["type"] == "turn"]

    anthropic_client_mock.queue_response(
        json.dumps(
            [
                {
                    "turn": 4,
                    "rule": "intimidate_dc",
                    "type": "inconsistent_ruling",
                    "summary": "Powergamer treats Intimidate as a contested check despite earlier ambiguity.",
                    "severity": "medium",
                }
            ]
        )
    )
    rk = RulekeeperAgent(anthropic_client_mock, sample_rulebook_text)
    anns = await rk.scene_batch_pass(turn_events)
    assert any(
        a["confusion"]["type"] == "inconsistent_ruling" for a in anns
    )
