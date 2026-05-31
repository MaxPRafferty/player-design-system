"""Tests for the Typer CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pds.cli import app

runner = CliRunner()


def test_session_run_missing_api_key(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # Prevent .env from re-supplying the key
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "session",
            "run",
            "rules/missing.md",
            "--players",
            "powergamer",
        ],
    )
    assert result.exit_code != 0
    assert "ANTHROPIC_API_KEY" in result.stdout


def test_session_run_missing_rulebook(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "session",
            "run",
            "rules/does_not_exist.md",
            "--players",
            "powergamer",
        ],
    )
    assert result.exit_code != 0
    assert "not found" in result.stdout.lower()


def test_session_run_missing_archetype(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.chdir(tmp_path)
    rb = tmp_path / "rules.md"
    rb.write_text("# rules\n")
    archetypes_dir = tmp_path / "archetypes"
    archetypes_dir.mkdir()
    result = runner.invoke(
        app,
        [
            "session",
            "run",
            str(rb),
            "--players",
            "nonexistent",
            "--archetypes-dir",
            str(archetypes_dir),
        ],
    )
    assert result.exit_code != 0
    assert "nonexistent" in result.stdout


def test_iterate_creates_patches_file(monkeypatch, tmp_path: Path):
    """``pds iterate`` produces a patches file via a mocked Claude call."""

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    rb = tmp_path / "rules-v0.1.md"
    rb.write_text("# Rules\n## Combat\nFight using Will checks.\n")
    fb = tmp_path / "abc-feedback.md"
    fb.write_text(
        "# Session Feedback: abc\n\n## Confusion Events\n"
        "### 1. missing_procedure: intimidate_dc (severity: high)\nNo DC.\n"
    )

    # Patch the AsyncAnthropic so no network call happens.
    from tests.conftest import MockAnthropic, make_response

    import pds.iterate as iterate_mod

    mock_client = MockAnthropic(responses=["### Patch 1\n**Section:** Combat\n"])
    monkeypatch.setattr(
        iterate_mod,
        "generate_patches",
        iterate_mod.generate_patches,  # keep original
    )

    # Override the AsyncAnthropic constructor used inside generate_patches.
    class FakeAnthropic:
        def __init__(self, *a, **kw):
            self._real = mock_client

        @property
        def messages(self):
            return self._real.messages

    monkeypatch.setattr("anthropic.AsyncAnthropic", FakeAnthropic)

    result = runner.invoke(
        app,
        [
            "iterate",
            str(rb),
            "--feedback",
            str(fb),
        ],
    )
    assert result.exit_code == 0, result.stdout
    patches = tmp_path / "abc-patches.md"
    assert patches.exists()
    assert "Patch 1" in patches.read_text()
