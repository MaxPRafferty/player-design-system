"""``pds report`` — regenerate the feedback artifact for a finished transcript.

If the transcript already contains annotations, we use them directly. If not
(e.g. the rulekeeper crashed or annotations were never written), we recover by
running ``scene_batch_pass`` on each scene's turns before generating the
feedback artifact.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from .rulekeeper import RulekeeperAgent
from .transcript import read_transcript

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


def _group_turns_by_scene(events: list[dict]) -> dict[str, list[dict]]:
    by_scene: dict[str, list[dict]] = {}
    current = "scene_1"
    for ev in events:
        t = ev.get("type")
        if t == "checkpoint":
            current = ev.get("scene", current)
            by_scene.setdefault(current, [])
        elif t == "turn":
            by_scene.setdefault(current, []).append(ev)
    return by_scene


async def generate_report(
    transcript_path: str | Path,
    client: "AsyncAnthropic" | None = None,
    feedback_dir: str | Path = "feedback",
) -> str:
    """Read the transcript, run rulekeeper recovery if needed, write feedback."""

    path = Path(transcript_path)
    events = read_transcript(path)

    session_start = next(
        (e for e in events if e.get("type") == "session_start"), None
    )
    if session_start is None:
        raise ValueError(f"{path} has no session_start event")

    session_id = session_start["session_id"]
    rulebook_path = session_start["rulebook"]

    # Read rulebook text
    rulebook_text = ""
    rb = Path(rulebook_path)
    if rb.exists():
        rulebook_text = rb.read_text(encoding="utf-8")

    if client is None:
        from anthropic import AsyncAnthropic

        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        client = AsyncAnthropic(api_key=api_key)

    rk = RulekeeperAgent(client, rulebook_text)

    # If no annotations exist, do a recovery pass scene-by-scene.
    have_annotations = any(e.get("type") == "annotation" for e in events)
    if not have_annotations:
        by_scene = _group_turns_by_scene(events)
        for scene, turns in by_scene.items():
            anns = await rk.scene_batch_pass(turns)
            for ann in anns:
                events.append(ann)

    feedback_path = await rk.generate_feedback_artifact(
        events,
        session_id=session_id,
        rulebook_path=rulebook_path,
        feedback_dir=feedback_dir,
    )
    return feedback_path
