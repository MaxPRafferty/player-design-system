"""StateManager — extracts and merges character state from GM narration.

The state manager owns the canonical character state for the running session
and persists it as JSON next to the transcript. State extraction is an async
Haiku call against the GM's narration; on consecutive failures we set the
``state_stale`` flag and (after 3 failures) disable extraction entirely so the
session can continue with manual ``/state set`` overrides.
"""

from __future__ import annotations

import ast
import copy
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .types import CharacterState, StateSnapshot

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


class StateCommandError(ValueError):
    """Raised when ``/state set`` cannot be parsed."""


_EXTRACTION_PROMPT = """\
Given this GM narration, extract any state changes as JSON.
Characters: {character_names}
Output ONLY valid JSON matching this schema or null:
{{
  "characters": {{
    "CharName": {{
      "conditions": ["add_this_condition"],
      "remove_conditions": ["remove_this_condition"],
      "notes": "updated note or null to keep current"
    }}
  }}
}}
Return null if no state changes are present.

NARRATION:
{narration}
"""


class StateManager:
    EXTRACTION_MODEL = "claude-haiku-4-5-20251001"
    FAILURE_LIMIT = 3

    def __init__(self, state_path: str | Path, initial_state: StateSnapshot):
        self.state_path = Path(state_path)
        self._state: StateSnapshot = initial_state
        self._extraction_fail_count: int = 0
        self._extraction_disabled: bool = False

    # ------------------------------------------------------------------ R/W

    @property
    def current(self) -> StateSnapshot:
        """Return a deep copy of the current state — callers must not mutate the internal dict."""
        return copy.deepcopy(self._state)

    @property
    def extraction_disabled(self) -> bool:
        return self._extraction_disabled

    @property
    def extraction_fail_count(self) -> int:
        return self._extraction_fail_count

    def write(self) -> None:
        """Persist the current state to ``state_path``."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with self.state_path.open("w", encoding="utf-8") as fp:
            json.dump(self._state, fp, indent=2)

    # ---------------------------------------------------------------- Extract

    async def extract_and_merge(
        self,
        narration_text: str,
        client: "AsyncAnthropic",
    ) -> bool:
        """Call Haiku to extract state changes from narration and merge them.

        Returns ``True`` on success, ``False`` on failure (or when extraction
        has been disabled).
        """

        if self._extraction_disabled:
            return False

        character_names = list(self._state["characters"].keys())
        prompt = _EXTRACTION_PROMPT.format(
            character_names=", ".join(character_names) or "(none yet)",
            narration=narration_text,
        )

        try:
            response = await client.messages.create(
                model=self.EXTRACTION_MODEL,
                max_tokens=1024,
                messages=[{"role": "user", "content": prompt}],
            )
            text = _first_text_block(response)
            delta = _parse_delta(text)
        except Exception:  # anthropic.APIError, json.JSONDecodeError, etc.
            return self._record_failure()

        # Reset fail count + clear stale flag
        self._extraction_fail_count = 0
        self._state["state_stale"] = False

        if delta is not None:
            self._merge(delta)

        self.write()
        return True

    def _record_failure(self) -> bool:
        self._extraction_fail_count += 1
        if self._extraction_fail_count >= self.FAILURE_LIMIT:
            self._extraction_disabled = True
            print(
                "WARNING: state extraction disabled after 3 consecutive "
                "failures. Use /state set to update state manually.",
                file=sys.stderr,
            )
        self._state["state_stale"] = True
        self.write()
        return False

    # ----------------------------------------------------------------- Merge

    def _merge(self, delta: dict) -> None:
        chars = delta.get("characters") or {}
        if not isinstance(chars, dict):
            return

        for name, change in chars.items():
            if not isinstance(change, dict):
                continue
            existing: CharacterState = self._state["characters"].setdefault(
                name, {"conditions": [], "notes": ""}
            )

            # Conditions: union new entries
            new_conditions = change.get("conditions") or []
            if isinstance(new_conditions, list):
                for cond in new_conditions:
                    if cond and cond not in existing["conditions"]:
                        existing["conditions"].append(cond)

            # Removed conditions
            remove = change.get("remove_conditions") or []
            if isinstance(remove, list):
                existing["conditions"] = [
                    c for c in existing["conditions"] if c not in remove
                ]

            # Notes overwrite (but only if not None)
            if "notes" in change and change["notes"] is not None:
                existing["notes"] = str(change["notes"])

    # --------------------------------------------------------------- Command

    _COMMAND_RE = re.compile(
        r"^\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
        r"\.(?P<field>conditions|notes)"
        r"\s*=\s*(?P<value>.+?)\s*$"
    )

    def apply_command(self, command: str) -> None:
        """Apply a ``/state set`` expression like ``Kira.conditions=["shaken"]``."""

        match = self._COMMAND_RE.match(command)
        if not match:
            raise StateCommandError(
                "Could not parse /state set expression. "
                "Expected e.g. Kira.conditions=[\"shaken\"] "
                "or Kira.notes=\"took a hit\"."
            )

        name = match.group("name")
        field_name = match.group("field")
        raw_value = match.group("value")

        try:
            value = ast.literal_eval(raw_value)
        except (ValueError, SyntaxError) as exc:
            raise StateCommandError(
                f"Could not parse value {raw_value!r}: {exc}"
            ) from exc

        existing = self._state["characters"].setdefault(
            name, {"conditions": [], "notes": ""}
        )

        if field_name == "conditions":
            if not isinstance(value, list):
                raise StateCommandError("conditions must be a list literal")
            existing["conditions"] = [str(v) for v in value]
        else:  # notes
            existing["notes"] = str(value)

        self.write()

    # ------------------------------------------------------------------ View

    def print_state(self, console: Console) -> None:
        """Render the state snapshot for the ``/state`` command."""

        snap = self._state
        title = f"Scene: {snap['scene']} (turn {snap['scene_turn']})"
        if snap.get("state_stale"):
            title += "  [STALE]"

        table = Table(title=title, show_lines=False)
        table.add_column("Character")
        table.add_column("Conditions")
        table.add_column("Notes")
        for name, char in sorted(snap["characters"].items()):
            table.add_row(
                name,
                ", ".join(char["conditions"]) or "—",
                char["notes"] or "—",
            )
        console.print(Panel(table, title="state", border_style="cyan"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _first_text_block(response: Any) -> str:
    """Extract the first ``text`` block from an Anthropic Messages response."""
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


def _parse_delta(text: str) -> dict | None:
    """Parse a Haiku JSON response into a delta dict or ``None``."""

    stripped = (text or "").strip()
    if not stripped or stripped.lower() == "null":
        return None

    # Strip optional ```json fences
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)

    parsed = json.loads(stripped)
    if parsed is None:
        return None
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("delta must be a JSON object", stripped, 0)
    return parsed
