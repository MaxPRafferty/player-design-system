"""Tests for ``pds.state.StateManager``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pds.state import StateCommandError, StateManager
from pds.types import StateSnapshot


@pytest.fixture
def state(tmp_path: Path, initial_state: StateSnapshot) -> StateManager:
    return StateManager(tmp_path / "state.json", initial_state)


def test_merge_new_key(state: StateManager):
    state._merge({"characters": {"Hex": {"conditions": ["calm"], "notes": "new"}}})
    snap = state.current
    assert "Hex" in snap["characters"]
    assert snap["characters"]["Hex"]["conditions"] == ["calm"]
    assert snap["characters"]["Hex"]["notes"] == "new"


def test_merge_conditions_union(state: StateManager):
    state._merge({"characters": {"Kira": {"conditions": ["shaken"]}}})
    state._merge({"characters": {"Kira": {"conditions": ["prone"]}}})
    assert state.current["characters"]["Kira"]["conditions"] == ["shaken", "prone"]


def test_merge_conditions_dedup(state: StateManager):
    state._merge({"characters": {"Kira": {"conditions": ["shaken"]}}})
    state._merge({"characters": {"Kira": {"conditions": ["shaken"]}}})
    assert state.current["characters"]["Kira"]["conditions"] == ["shaken"]


def test_merge_remove_conditions(state: StateManager):
    state._merge({"characters": {"Kira": {"conditions": ["shaken", "prone"]}}})
    state._merge({"characters": {"Kira": {"remove_conditions": ["shaken"]}}})
    assert state.current["characters"]["Kira"]["conditions"] == ["prone"]


def test_merge_notes_overwrite(state: StateManager):
    state._merge({"characters": {"Kira": {"notes": "first"}}})
    state._merge({"characters": {"Kira": {"notes": "second"}}})
    assert state.current["characters"]["Kira"]["notes"] == "second"


def test_merge_notes_none_preserves(state: StateManager):
    state._merge({"characters": {"Kira": {"notes": "first"}}})
    state._merge({"characters": {"Kira": {"notes": None}}})
    assert state.current["characters"]["Kira"]["notes"] == "first"


async def test_extraction_failure_sets_stale(state: StateManager):
    class FailingClient:
        class messages:
            @staticmethod
            async def create(**kw):
                raise RuntimeError("boom")

    ok = await state.extract_and_merge("anything", FailingClient())
    assert ok is False
    assert state.current["state_stale"] is True
    assert state.extraction_fail_count == 1
    assert state.extraction_disabled is False


async def test_consecutive_failure_disables_extraction(state: StateManager):
    class FailingClient:
        class messages:
            @staticmethod
            async def create(**kw):
                raise RuntimeError("boom")

    for _ in range(3):
        await state.extract_and_merge("x", FailingClient())
    assert state.extraction_disabled is True
    # subsequent calls return False without raising
    assert await state.extract_and_merge("x", FailingClient()) is False


async def test_extraction_success_clears_stale(state: StateManager, anthropic_client_mock):
    # First, force a failure to set stale.
    class FailingClient:
        class messages:
            @staticmethod
            async def create(**kw):
                raise RuntimeError("boom")

    await state.extract_and_merge("x", FailingClient())
    assert state.current["state_stale"] is True

    # Now have the mock return a valid delta.
    anthropic_client_mock.queue_response(
        '{"characters": {"Kira": {"conditions": ["shaken"]}}}'
    )
    ok = await state.extract_and_merge("Kira flinches.", anthropic_client_mock)
    assert ok is True
    assert state.current["state_stale"] is False
    assert state.extraction_fail_count == 0
    assert "shaken" in state.current["characters"]["Kira"]["conditions"]


async def test_extraction_null_no_merge(state: StateManager, anthropic_client_mock):
    anthropic_client_mock.queue_response("null")
    ok = await state.extract_and_merge("nothing happens", anthropic_client_mock)
    assert ok is True
    # No changes
    assert state.current["characters"]["Kira"]["conditions"] == []


def test_apply_command_conditions(state: StateManager):
    state.apply_command('Kira.conditions=["shaken"]')
    assert state.current["characters"]["Kira"]["conditions"] == ["shaken"]


def test_apply_command_notes(state: StateManager):
    state.apply_command('Kira.notes="took a hit"')
    assert state.current["characters"]["Kira"]["notes"] == "took a hit"


def test_apply_command_invalid(state: StateManager):
    with pytest.raises(StateCommandError):
        state.apply_command("not a valid expression")


def test_apply_command_persists(state: StateManager, tmp_path: Path):
    state.apply_command('Kira.conditions=["shaken"]')
    with state.state_path.open() as fp:
        on_disk = json.load(fp)
    assert on_disk["characters"]["Kira"]["conditions"] == ["shaken"]
