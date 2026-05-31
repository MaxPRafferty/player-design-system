"""Typer CLI entrypoint for pds.

Commands:
    pds session run <rulebook> --players ...
    pds session resume <transcript.jsonl>
    pds report <transcript.jsonl>
    pds iterate <rulebook> --feedback <feedback.md>
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console

app = typer.Typer(help="TTRPG AI playtesting CLI.")
session_app = typer.Typer(help="Run or resume a session.")
app.add_typer(session_app, name="session")

console = Console()


def _check_api_key() -> str:
    load_dotenv(override=False)
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        console.print(
            "[red]ANTHROPIC_API_KEY not set. Add it to .env or your shell.[/red]"
        )
        raise typer.Exit(code=1)
    return api_key


def _check_file(path: Path, label: str) -> None:
    if not path.exists():
        console.print(f"[red]{label} not found: {path}[/red]")
        raise typer.Exit(code=1)


@session_app.command("run")
def session_run(
    rulebook: Path = typer.Argument(..., help="Path to the rulebook markdown file."),
    players: str = typer.Option(
        ..., "--players", help="Comma-separated archetype names."
    ),
    sheets: str = typer.Option(
        None, "--sheets", help="Comma-separated character sheet paths (optional)."
    ),
    gm: str = typer.Option(
        "human", "--gm", help="GM mode: 'human' or 'autonomous'."
    ),
    archetypes_dir: Path = typer.Option(
        Path("archetypes"), "--archetypes-dir", help="Where to look for archetype YAMLs."
    ),
) -> None:
    """Start a new playtest session."""

    api_key = _check_api_key()
    _check_file(rulebook, "Rulebook")

    if gm not in ("human", "autonomous"):
        console.print(f"[red]--gm must be 'human' or 'autonomous' (got {gm!r}).[/red]")
        raise typer.Exit(code=1)

    from anthropic import AsyncAnthropic

    from .archetype import load_archetypes
    from .session import SessionOrchestrator

    player_names = [p.strip() for p in players.split(",") if p.strip()]
    try:
        archetypes = load_archetypes(player_names, archetypes_dir)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    rulebook_text = rulebook.read_text(encoding="utf-8")
    session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    transcript_path = Path("transcripts") / f"{session_id}.jsonl"
    state_path = Path("transcripts") / f"{session_id}.state.json"

    autonomous_gm = None
    if gm == "autonomous":
        from .agents.gm import AutonomousGM

        campaign_text = ""
        # Future: load campaign doc; for now blank.
        autonomous_gm = AutonomousGM(
            client=AsyncAnthropic(api_key=api_key),
            campaign_text=campaign_text,
            rulebook_text=rulebook_text,
        )

    client = AsyncAnthropic(api_key=api_key)
    orchestrator = SessionOrchestrator(
        rulebook_text=rulebook_text,
        rulebook_path=str(rulebook),
        archetypes=archetypes,
        transcript_path=transcript_path,
        state_path=state_path,
        gm_mode=gm,  # type: ignore[arg-type]
        console=console,
        client=client,
        session_id=session_id,
        autonomous_gm=autonomous_gm,
    )

    console.print(
        f"[cyan]session {session_id} starting — transcript: {transcript_path}[/cyan]"
    )
    asyncio.run(orchestrator.start(player_names))


@session_app.command("resume")
def session_resume(
    transcript: Path = typer.Argument(..., help="Path to a transcript .jsonl file."),
    archetypes_dir: Path = typer.Option(
        Path("archetypes"), "--archetypes-dir"
    ),
) -> None:
    """Resume an interrupted session."""

    api_key = _check_api_key()
    _check_file(transcript, "Transcript")

    from anthropic import AsyncAnthropic

    from .archetype import load_archetypes
    from .resume import load_session_for_resume, resume_session

    context = load_session_for_resume(transcript)
    rulebook_path = Path(context.session_start["rulebook"])
    rulebook_text = rulebook_path.read_text(encoding="utf-8") if rulebook_path.exists() else ""

    try:
        archetypes = load_archetypes(
            context.session_start["players"], archetypes_dir
        )
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    state_path = transcript.parent / f"{context.session_start['session_id']}.state.json"

    client = AsyncAnthropic(api_key=api_key)
    orch = resume_session(
        context=context,
        rulebook_text=rulebook_text,
        archetypes=archetypes,
        transcript_path=transcript,
        state_path=state_path,
        console=console,
        client=client,
    )
    console.print(
        f"[cyan]Resuming session from scene {orch.scene_name}, "
        f"turn {orch.global_turn}.[/cyan]"
    )
    asyncio.run(orch.resume())


@app.command("report")
def report(
    transcript: Path = typer.Argument(..., help="Transcript file to summarize.")
) -> None:
    """Generate a feedback artifact from an existing transcript."""

    api_key = _check_api_key()
    _check_file(transcript, "Transcript")

    from .report import generate_report

    feedback_path = asyncio.run(generate_report(transcript))
    console.print(f"[green]feedback written:[/green] {feedback_path}")


@app.command("iterate")
def iterate(
    rulebook: Path = typer.Argument(..., help="Rulebook markdown to patch."),
    feedback: Path = typer.Option(
        ..., "--feedback", help="Feedback artifact produced by `pds report`."
    ),
) -> None:
    """Generate a structured patch list for a rulebook."""

    api_key = _check_api_key()
    _check_file(rulebook, "Rulebook")
    _check_file(feedback, "Feedback")

    from .iterate import generate_patches

    out_path = asyncio.run(generate_patches(rulebook, feedback))
    console.print(f"[green]patch list written:[/green] {out_path}")


if __name__ == "__main__":  # pragma: no cover
    app()
