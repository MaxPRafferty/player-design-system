"""Shared pytest fixtures for the pds test suite.

Most tests run against a mocked ``AsyncAnthropic`` client to avoid network
calls. Live tests live in ``test_rulekeeper_evals.py`` and are skipped unless
``--run-live`` is passed.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

# Make ``src/`` importable without installing the package — important when
# running pytest in a clean checkout.
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pds.archetype import ArchetypeConfig  # noqa: E402
from pds.types import StateSnapshot  # noqa: E402


@dataclass
class MockBlock:
    text: str
    type: str = "text"


@dataclass
class MockResponse:
    content: list[MockBlock]


def make_response(text: str) -> MockResponse:
    return MockResponse(content=[MockBlock(text=text)])


class MockAnthropic:
    """A configurable AsyncAnthropic stand-in.

    Tests can either:
    - Set ``client.messages.create = AsyncMock(return_value=make_response("..."))``
    - Or push a queue: ``client.queue_response("...")`` and the next call pops it.
    """

    def __init__(self, responses: list[str] | None = None):
        self.messages = MagicMock()
        self._queue: list[str] = list(responses or [])
        self.calls: list[dict] = []
        self.messages.create = AsyncMock(side_effect=self._respond)

    def queue_response(self, text: str) -> None:
        self._queue.append(text)

    async def _respond(self, **kwargs: Any) -> MockResponse:
        self.calls.append(kwargs)
        if self._queue:
            return make_response(self._queue.pop(0))
        return make_response("null")


@pytest.fixture
def anthropic_client_mock() -> MockAnthropic:
    return MockAnthropic()


@pytest.fixture
def sample_rulebook_text() -> str:
    return (
        "# Heroes v0.1\n\n"
        "## Combat\n"
        "When two characters fight, each rolls a Will check. The higher roll "
        "wins the round.\n\n"
        "## Social Conflict\n"
        "Social conflict resolves with contested checks. The rulebook does not "
        "yet specify DCs for one-sided social pressure.\n\n"
        "## Stealth\n"
        "On a successful Stealth check, a character is unseen until they act.\n"
    )


@pytest.fixture
def sample_archetype_powergamer() -> ArchetypeConfig:
    return ArchetypeConfig(
        name="powergamer",
        description="optimizer",
        model="claude",
        model_version=None,
        human=False,
        system_prompt="You are a powergamer.\n\nCharacteristic behaviors:\n- terse",
        raw_voice_traits=["terse"],
    )


@pytest.fixture
def tmp_transcript_path(tmp_path: Path) -> Path:
    return tmp_path / "session.jsonl"


@pytest.fixture
def initial_state() -> StateSnapshot:
    return {
        "scene": "scene_1",
        "scene_turn": 0,
        "checkpoint_id": "cp_001",
        "rulebook_version": "v0.1",
        "state_stale": False,
        "characters": {
            "Kira": {"conditions": [], "notes": ""},
            "Dren": {"conditions": [], "notes": ""},
        },
    }


@pytest.fixture
def tavern_fixture_path() -> Path:
    return Path(__file__).parent / "fixtures" / "tavern_confrontation.jsonl"


@pytest.fixture
def tavern_fixture_events(tavern_fixture_path: Path) -> list[dict]:
    events = []
    with tavern_fixture_path.open("r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events
