"""Append-only JSONL transcript writer and read helpers.

Every session writes a JSONL transcript at ``transcripts/<session_id>.jsonl``.
The writer flushes after each event so a crash loses at most the in-progress
API call, not any completed turn or checkpoint.

Annotation events are written fire-and-forget from ``asyncio.create_task`` and
may therefore appear out of JSONL order relative to ``turn``. Consumers must
correlate annotations to scenes/turns by reading the ``turn`` field, not by
line position.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO

from .types import (
    AnnotationEvent,
    CheckpointEvent,
    SceneSummaryEvent,
    SessionEndEvent,
    SessionStartEvent,
    TurnEvent,
)


class TranscriptWriter:
    """A small wrapper over an append-mode JSONL file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._file: IO[str] | None = None

    # -- lifecycle --------------------------------------------------------

    def open(self) -> "TranscriptWriter":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a", encoding="utf-8")
        return self

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> "TranscriptWriter":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- core write -------------------------------------------------------

    def write(self, event: dict) -> None:
        """Serialize ``event`` to a single JSONL line and flush.

        Flushing is important for crash recovery: between the user typing a
        line of GM narration and Claude returning a player response can be
        several seconds, and we don't want to lose the GM turn if the process
        dies in between.
        """

        if self._file is None:
            self.open()
        assert self._file is not None
        self._file.write(json.dumps(event) + "\n")
        self._file.flush()

    # -- typed helpers (for call-site clarity) ----------------------------

    def write_session_start(self, event: SessionStartEvent) -> None:
        self.write(dict(event))

    def write_checkpoint(self, event: CheckpointEvent) -> None:
        self.write(dict(event))

    def write_turn(self, event: TurnEvent) -> None:
        self.write(dict(event))

    def write_annotation(self, event: AnnotationEvent) -> None:
        self.write(dict(event))

    def write_scene_summary(self, event: SceneSummaryEvent) -> None:
        self.write(dict(event))

    def write_session_end(self, event: SessionEndEvent) -> None:
        self.write(dict(event))


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------


def read_transcript(path: str | Path) -> list[dict]:
    """Read all events from a JSONL transcript."""

    path = Path(path)
    events: list[dict] = []
    with path.open("r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            events.append(json.loads(line))
    return events


def find_last_checkpoint(events: list[dict]) -> CheckpointEvent | None:
    """Return the most recent checkpoint event, or ``None`` if there is none."""

    last: CheckpointEvent | None = None
    for ev in events:
        if ev.get("type") == "checkpoint":
            last = ev  # type: ignore[assignment]
    return last


def get_scene_summary(events: list[dict], checkpoint_id: str) -> str | None:
    """Return the ``scene_summary.summary`` whose ``id`` matches ``checkpoint_id``."""

    for ev in events:
        if ev.get("type") == "scene_summary" and ev.get("id") == checkpoint_id:
            return ev.get("summary")
    return None


def get_turns_since_checkpoint(
    events: list[dict], checkpoint_id: str
) -> list[TurnEvent]:
    """Return all ``turn`` events that appear after the matching checkpoint."""

    out: list[TurnEvent] = []
    found = False
    for ev in events:
        if not found:
            if ev.get("type") == "checkpoint" and ev.get("id") == checkpoint_id:
                found = True
            continue
        if ev.get("type") == "turn":
            out.append(ev)  # type: ignore[arg-type]
    return out


def get_annotations_for_scene(
    events: list[dict], scene: str
) -> list[AnnotationEvent]:
    """Return annotations whose referenced turn falls inside ``scene``.

    Annotations are written fire-and-forget and so may appear out of JSONL
    order relative to their referenced turn. We cross-reference annotations
    against turn events by ``turn`` number. A turn belongs to ``scene`` if the
    most recent ``checkpoint`` event preceding the turn matches that scene.
    """

    # Map each turn number to the scene it belongs to.
    turn_scene: dict[int, str] = {}
    current_scene: str | None = None
    for ev in events:
        t = ev.get("type")
        if t == "checkpoint":
            current_scene = ev.get("scene")
        elif t == "turn" and current_scene is not None:
            turn_scene[int(ev["turn"])] = current_scene

    out: list[AnnotationEvent] = []
    for ev in events:
        if ev.get("type") != "annotation":
            continue
        ref = int(ev.get("turn", -1))
        if turn_scene.get(ref) == scene:
            out.append(ev)  # type: ignore[arg-type]
    return out
