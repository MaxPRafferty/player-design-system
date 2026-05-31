"""AutonomousGM — narrates scenes when running with ``--gm autonomous``.

Loads its system prompt template from ``prompts/gm.md`` and binds the campaign
notes plus the current state on each turn. We use Sonnet here because the GM
needs to invent dramatic situations rather than transform existing text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..types import StateSnapshot

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


def _first_text_block(response: Any) -> str:
    content = getattr(response, "content", None)
    if not content:
        return ""
    for block in content:
        text = getattr(block, "text", None)
        if text:
            return text
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text", "")
    return ""


def _load_prompt_template() -> str:
    here = Path(__file__).resolve().parent.parent.parent.parent  # repo root
    candidate = here / "prompts" / "gm.md"
    if candidate.exists():
        return candidate.read_text(encoding="utf-8")
    # Fallback if installed from a different layout
    return (
        "You are the Game Master for a TTRPG session.\n\n"
        "Campaign notes:\n{campaign_text}\n\nCurrent state:\n{state}\n"
    )


class AutonomousGM:
    MODEL = "claude-sonnet-4-6"

    def __init__(
        self,
        client: "AsyncAnthropic",
        campaign_text: str,
        rulebook_text: str,
    ):
        self.client = client
        self.campaign_text = campaign_text
        self.rulebook_text = rulebook_text
        self._template = _load_prompt_template()

    def _system_prompt(self, state: StateSnapshot) -> str:
        return self._template.format(
            campaign_text=self.campaign_text,
            state=json.dumps(state, indent=2),
        )

    async def narrate(
        self,
        context: list[dict],
        state: StateSnapshot,
    ) -> str:
        """Return narration text for the next GM beat.

        ``context`` is the running ``messages`` list (player turns so far in
        the scene). The full rulebook is injected as part of the system
        prompt so the GM can reach for specific rules when framing scenes.
        """

        system = (
            self._system_prompt(state)
            + "\n\nRulebook (for reference, do not adjudicate):\n"
            + self.rulebook_text
        )

        messages = list(context) or [
            {"role": "user", "content": "Begin the next beat of the scene."}
        ]

        response = await self.client.messages.create(
            model=self.MODEL,
            max_tokens=1024,
            system=system,
            messages=messages,
        )
        return _first_text_block(response).strip()
