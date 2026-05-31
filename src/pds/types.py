"""Core JSONL event shapes used throughout pds.

Every event written to the per-session transcript JSONL conforms to one of the
TypedDicts in this module. Reading the transcript back yields a stream of
``dict`` values which can be narrowed by the ``type`` literal.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, TypedDict


# ---------------------------------------------------------------------------
# Session-level events
# ---------------------------------------------------------------------------


class SessionStartEvent(TypedDict):
    """First event written to every transcript.

    ``resolved_models`` records the explicit model string every archetype was
    bound to at session start. This lets us correlate confusion events with
    specific model versions long after the session has ended.
    """

    type: Literal["session_start"]
    session_id: str
    rulebook: str
    players: list[str]
    gm_mode: Literal["human", "autonomous"]
    resolved_models: dict[str, str]
    ts: str


class SessionEndEvent(TypedDict):
    type: Literal["session_end"]
    scenes: int
    turns: int
    confusion_events: int
    ts: str


# ---------------------------------------------------------------------------
# Character / state events
# ---------------------------------------------------------------------------


class CharacterState(TypedDict):
    conditions: list[str]
    notes: str


class StateSnapshot(TypedDict):
    """The persisted state shape that lives in ``session.state.json``.

    ``state_stale`` is set to ``True`` when the last extraction attempt failed
    and the snapshot may therefore be out of date.
    """

    scene: str
    scene_turn: int
    checkpoint_id: str
    rulebook_version: str
    state_stale: bool
    characters: dict[str, CharacterState]


class CheckpointEvent(TypedDict):
    type: Literal["checkpoint"]
    id: str
    scene: str
    state_snapshot: StateSnapshot


class SceneSummaryEvent(TypedDict):
    """A scene-summary event written at scene boundaries.

    ``fallback`` is ``True`` when the summarization API call failed and the
    summary string is the last-10-turns fallback text instead.
    """

    type: Literal["scene_summary"]
    id: str
    scene: str
    summary: str
    fallback: bool
    ts: str


# ---------------------------------------------------------------------------
# Turn / annotation events
# ---------------------------------------------------------------------------


class TurnEvent(TypedDict):
    type: Literal["turn"]
    turn: int
    agent: str
    text: str
    rule_refs: list[str]
    state_delta: dict | None
    source: Literal["ai", "human", "fallback_human"]
    ts: str


class ConfusionDetail(TypedDict):
    rule: str
    type: Literal["missing_procedure", "rule_misquote", "inconsistent_ruling"]
    summary: str
    severity: Literal["low", "medium", "high"]


class AnnotationEvent(TypedDict):
    """A rulekeeper annotation for a specific turn.

    Annotations are written fire-and-forget from ``asyncio.create_task``, so
    they may appear in the JSONL stream out of order with respect to ``turn``.
    Consumers must reconcile by reading the ``turn`` field, not the line
    position.
    """

    type: Literal["annotation"]
    turn: int
    agent: Literal["rulekeeper"]
    confusion: ConfusionDetail | None
    ts: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_VERSION_RE = re.compile(r"v(\d+\.\d+)")


def parse_rulebook_version(path: str | Path) -> str:
    """Return the ``vX.Y`` token from the rulebook filename, or ``"unknown"``.

    >>> parse_rulebook_version("rules/heroes-v1.2.md")
    'v1.2'
    >>> parse_rulebook_version("rules/heroes.md")
    'unknown'
    """

    stem = Path(path).stem
    match = _VERSION_RE.search(stem)
    if match is None:
        return "unknown"
    return f"v{match.group(1)}"
