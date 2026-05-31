"""Tests for ``pds.archetype``."""

from __future__ import annotations

from pathlib import Path

import pytest

from pds.archetype import (
    ArchetypeValidationError,
    load_archetype,
    load_archetypes,
    resolve_model_string,
)


REPO_ARCHETYPES = Path(__file__).resolve().parent.parent / "archetypes"


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / f"{name}.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_load_valid_archetype():
    cfg = load_archetype(REPO_ARCHETYPES / "powergamer.yaml")
    assert cfg.name == "powergamer"
    assert cfg.model == "claude"
    assert cfg.model_version is None
    assert cfg.human is False
    assert "powergamer" in cfg.system_prompt.lower()


def test_voice_traits_appended_to_system_prompt():
    cfg = load_archetype(REPO_ARCHETYPES / "powergamer.yaml")
    assert "Characteristic behaviors:" in cfg.system_prompt
    assert cfg.raw_voice_traits, "expected voice_traits to be carried through"


def test_missing_required_field_raises(tmp_path: Path):
    body = (
        "description: missing name\n"
        "model: claude\n"
        "system_prompt: hi\n"
    )
    path = _write(tmp_path, "bad", body)
    with pytest.raises(ArchetypeValidationError):
        load_archetype(path)


def test_human_flag_preserved(tmp_path: Path):
    body = (
        "name: human_player\n"
        "description: human seat\n"
        "model: claude\n"
        "human: true\n"
        "system_prompt: human plays this slot\n"
    )
    path = _write(tmp_path, "human_player", body)
    cfg = load_archetype(path)
    assert cfg.human is True


def test_model_version_null_preserved(tmp_path: Path):
    body = (
        "name: pg\n"
        "description: d\n"
        "model: claude\n"
        "model_version: null\n"
        "system_prompt: hi\n"
    )
    path = _write(tmp_path, "pg", body)
    cfg = load_archetype(path)
    assert cfg.model_version is None


def test_load_archetypes_missing_file(tmp_path: Path):
    with pytest.raises(FileNotFoundError) as exc:
        load_archetypes(["nonexistent"], tmp_path)
    assert "nonexistent" in str(exc.value)


def test_resolve_model_claude_player_default(tmp_path: Path):
    body = (
        "name: pg\n"
        "description: d\n"
        "model: claude\n"
        "model_version: null\n"
        "system_prompt: hi\n"
    )
    path = _write(tmp_path, "pg", body)
    cfg = load_archetype(path)
    resolved = resolve_model_string(cfg)
    assert resolved == "claude-sonnet-4-6"


def test_resolve_model_version_explicit(tmp_path: Path):
    body = (
        "name: pg\n"
        "description: d\n"
        "model: claude\n"
        "model_version: claude-opus-4\n"
        "system_prompt: hi\n"
    )
    path = _write(tmp_path, "pg", body)
    cfg = load_archetype(path)
    assert resolve_model_string(cfg) == "claude-opus-4"
