# pds — Player Design System

A terminal CLI for running TTRPG playtest sessions with AI player agents. The
primary output is **confusion events** — places where AI agents could not apply
the rulebook correctly. Confusion events drive rulebook iteration.

## Quick start

```bash
pip install -e ".[dev]"
cp .env.example .env   # fill in ANTHROPIC_API_KEY
pds session run rules/my-game.md --players powergamer,storyteller
```

Other commands:

```bash
pds session resume transcripts/<session_id>.jsonl
pds report transcripts/<session_id>.jsonl
pds iterate rules/my-game.md --feedback feedback/<session_id>-feedback.md
```

## In-session slash commands

- `/scene [name]` — end the current scene, summarize, checkpoint, start a new one
- `/human <agent>` — toggle an archetype to human-controlled
- `/state` — print current state snapshot
- `/state set Kira.conditions=["shaken"]` — override extracted state
- `/end` — finish the session, run scene-batch annotation, generate feedback

## Architecture

See `PLAN.md` for the full 14-phase spec and architecture decisions. Key choices:

- No rulebook chunking — full rulebook injected into every agent context.
- asyncio runtime; rulekeeper annotation is fire-and-forget.
- `state_stale: true` flag + 3-failure counter on extraction.
- `model_version: null` in archetypes is pinned at session start.
- `voice_traits` is appended to `system_prompt` at archetype load time.
- Scene summarization failure → last 10 turns fallback + terminal WARNING.
- `pds iterate` returns a structured patch list, not a full rewrite.

## Known limitation

Confusion events may reflect model noise as well as genuine rulebook gaps. The
designer-GM is expected to filter false positives during iteration. We log the
resolved model string in every transcript so apparent rule misunderstandings
can be correlated with model changes.

## Testing

```bash
pytest
```
