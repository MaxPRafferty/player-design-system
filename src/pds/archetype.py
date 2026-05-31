"""Archetype YAML loading and model-string resolution.

Archetypes are stored as YAML files in ``archetypes/``. Each describes a player
persona (name, model family, system prompt, voice traits). ``voice_traits`` are
appended to ``system_prompt`` at load time so the rest of the system can treat
``system_prompt`` as the complete, ready-to-send system message.

``model_version`` may be ``null`` in the YAML. In that case it is resolved to an
explicit model string at session start, and the resolution is logged in the
``session_start`` transcript event.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


# ---------------------------------------------------------------------------
# Model defaults — resolved when ``model_version is None``
# ---------------------------------------------------------------------------

# Player agents default to Sonnet; rulekeeper/state/scene-summary use Haiku.
# We resolve player archetypes against ``claude_player`` when their ``model``
# field is just ``"claude"``.
MODEL_DEFAULTS: dict[str, str] = {
    "claude": "claude-haiku-4-5-20251001",
    "claude_player": "claude-sonnet-4-6",
}


class ArchetypeValidationError(ValueError):
    """Raised when an archetype YAML is missing a required field."""


@dataclass
class ArchetypeConfig:
    name: str
    description: str
    model: str
    model_version: str | None
    human: bool
    system_prompt: str
    raw_voice_traits: list[str] = field(default_factory=list)


_REQUIRED_FIELDS = ("name", "description", "model", "system_prompt")


def _validate(data: dict, path: Path) -> None:
    for key in _REQUIRED_FIELDS:
        if key not in data or data[key] in (None, ""):
            raise ArchetypeValidationError(
                f"Archetype at {path} is missing required field: {key!r}"
            )


def load_archetype(path: str | Path) -> ArchetypeConfig:
    """Load and validate a single archetype YAML file.

    Appends ``voice_traits`` to ``system_prompt`` so callers receive the fully
    composed prompt.
    """

    path = Path(path)
    with path.open("r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}

    if not isinstance(data, dict):
        raise ArchetypeValidationError(
            f"Archetype at {path} did not parse to a mapping"
        )

    _validate(data, path)

    voice_traits = data.get("voice_traits") or []
    if not isinstance(voice_traits, list):
        raise ArchetypeValidationError(
            f"Archetype at {path}: voice_traits must be a list if provided"
        )

    system_prompt = str(data["system_prompt"]).rstrip()
    if voice_traits:
        traits_text = "\n".join(f"- {t}" for t in voice_traits)
        system_prompt = (
            f"{system_prompt}\n\nCharacteristic behaviors:\n{traits_text}"
        )

    return ArchetypeConfig(
        name=str(data["name"]),
        description=str(data["description"]),
        model=str(data["model"]),
        model_version=data.get("model_version"),
        human=bool(data.get("human", False)),
        system_prompt=system_prompt,
        raw_voice_traits=list(voice_traits),
    )


def load_archetypes(
    names: list[str], archetypes_dir: str | Path
) -> list[ArchetypeConfig]:
    """Load several archetypes by name in the order given.

    Raises ``FileNotFoundError`` with a clear message if any archetype file is
    missing.
    """

    archetypes_dir = Path(archetypes_dir)
    loaded: list[ArchetypeConfig] = []
    for name in names:
        candidate = archetypes_dir / f"{name}.yaml"
        if not candidate.exists():
            raise FileNotFoundError(
                f"Archetype {name!r} not found at {candidate}. "
                f"Available files in {archetypes_dir}: "
                f"{sorted(p.name for p in archetypes_dir.glob('*.yaml'))}"
            )
        loaded.append(load_archetype(candidate))
    return loaded


def resolve_model_string(archetype: ArchetypeConfig) -> str:
    """Return the explicit model string for this archetype.

    Behaviour:

    * If ``model_version`` is set, use it verbatim.
    * If ``model`` is ``"claude"`` and ``model_version is None``, resolve to
      the player default (``claude-sonnet-4-6``). Archetypes are player agents
      by convention; the ``claude`` key in ``MODEL_DEFAULTS`` is the
      rulekeeper default and is not used here.
    * For other ``model`` values, look up ``MODEL_DEFAULTS`` and fall back to
      the literal ``model`` string if no default is registered.
    """

    if archetype.model_version:
        return archetype.model_version

    if archetype.model == "claude":
        return MODEL_DEFAULTS["claude_player"]

    return MODEL_DEFAULTS.get(archetype.model, archetype.model)
