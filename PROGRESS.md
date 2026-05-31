# PROGRESS

## Status: Planning Complete — Implementation Not Started

Engineering review completed. PLAN.md written. No implementation code exists yet.

---

## Phase Summary

| Phase | Description | Status |
|-------|-------------|--------|
| 0 | Repository foundation | TODO |
| 1 | `types.py` — TypedDicts for all JSONL events | TODO |
| 2 | `archetype.py` — Archetype loading and model resolution | TODO |
| 3 | `transcript.py` — TranscriptWriter | TODO |
| 4 | `state.py` — StateManager with Haiku extraction | TODO |
| 5 | `rulekeeper.py` — RulekeeperAgent | TODO |
| 6 | `session.py` — SessionOrchestrator | TODO |
| 7 | `agents/gm.py` + `prompts/gm.md` — GM agent | TODO |
| 8 | `resume.py` — Session resume | TODO |
| 9 | `report.py` — Report generation | TODO |
| 10 | `iterate.py` — Patch list generation | TODO |
| 11 | `cli.py` — Typer CLI | TODO |
| 12 | Archetypes and character sheets | TODO |
| 13 | Test suite | TODO |
| 14 | Final polish and README | TODO |

---

## Phase 0 — Repository Foundation

- [ ] `pyproject.toml` with exact deps (anthropic, PyYAML, python-dotenv, rich, typer)
- [ ] `.gitignore` (sessions/, .env, __pycache__, .pytest_cache, dist/)
- [ ] `.env.example` with `ANTHROPIC_API_KEY=` placeholder
- [ ] `pds/` package directory with `__init__.py`

## Phase 1 — types.py

- [ ] `SessionStartEvent` TypedDict
- [ ] `TurnEvent` TypedDict (with `source: Literal["ai", "human", "fallback_human"]`)
- [ ] `AnnotationEvent` TypedDict (with `turn` reference field, may be out-of-order)
- [ ] `CheckpointEvent` TypedDict
- [ ] `SceneSummaryEvent` TypedDict
- [ ] `CharacterState` TypedDict
- [ ] `StateSnapshot` TypedDict (with `state_stale: bool`)
- [ ] `ConfusionDetail` TypedDict

## Phase 2 — archetype.py

- [ ] `ArchetypeConfig` dataclass
- [ ] `load_archetype(path)` — loads YAML, validates required fields
- [ ] `voice_traits` appended to `system_prompt` at load time
- [ ] `model_version: null` resolved to explicit model string at session start
- [ ] `model_version` logged in `session_start` transcript event

## Phase 3 — transcript.py

- [ ] `TranscriptWriter` class — append-only JSONL, flushed per write
- [ ] `write_session_start()`
- [ ] `write_turn()`
- [ ] `write_annotation()` — may be written out of JSONL order (async)
- [ ] `write_checkpoint()`
- [ ] `write_scene_summary()`
- [ ] `write_session_end()`
- [ ] `find_last_checkpoint(path)` — reads from end
- [ ] `get_annotations_for_scene(path, scene_id)` — reads by `turn` field, not JSONL order

## Phase 4 — state.py

- [ ] `StateManager` class
- [ ] `async extract_and_merge(turn_text)` — Haiku call with structured output
- [ ] `_merge(current, delta)` — conditions union/remove_conditions logic
- [ ] `state_stale: true` injection on Haiku failure
- [ ] Consecutive failure counter (N=3 → disable extraction, warn user)
- [ ] `apply_command(cmd, args)` — handles `/hp`, `/condition`, `/note`
- [ ] `save()` → `session.state.json`

## Phase 5 — rulekeeper.py

- [ ] `RulekeeperAgent` class
- [ ] `annotate_turn(turn_event, context_turns, rulebook_text)` — async
- [ ] 5-turn context window + full rulebook injected
- [ ] Returns `AnnotationEvent | None`
- [ ] `scene_batch_pass(annotations)` — end-of-scene aggregation
- [ ] `generate_feedback_artifact(session_annotations, rulebook_text)` — returns markdown
- [ ] Rulekeeper eval fixture: `fixtures/tavern_confrontation.jsonl`

## Phase 6 — session.py

- [ ] `SessionOrchestrator` class
- [ ] `run()` — main asyncio loop
- [ ] `handle_gm_narration(text)` — appends turn, fires state extraction, fires rulekeeper annotation
- [ ] `_handle_player_turn()` — AI player response via SDK
- [ ] Fire-and-forget rulekeeper: `asyncio.create_task()`, tracked in `_pending_annotations`
- [ ] `/scene` slash command — scene summary with Haiku, fallback to last 10 turns + WARNING
- [ ] `/checkpoint` slash command
- [ ] `/status` slash command
- [ ] `/quit` slash command — awaits pending annotation tasks before exit
- [ ] `_drain_annotations()` — called at scene boundary and quit

## Phase 7 — agents/gm.py + prompts/gm.md

- [ ] `gm.md` system prompt
- [ ] `GMAgent` class (or standalone function)
- [ ] GM context assembly

## Phase 8 — resume.py

- [ ] `ResumeContext` dataclass
- [ ] `load_session_for_resume(session_dir)` — finds last checkpoint, rebuilds state
- [ ] Validates transcript integrity before resume

## Phase 9 — report.py

- [ ] `generate_report(session_dir)` — reads transcript + annotations
- [ ] Confusion event summary grouped by type
- [ ] Rule reference frequency table
- [ ] Outputs markdown report

## Phase 10 — iterate.py

- [ ] `generate_patches(report, rulebook_text)` — calls Sonnet
- [ ] Output: numbered patch list (Section / Before / After / Reason)
- [ ] NOT full rulebook rewrite — structured patch list only

## Phase 11 — cli.py

- [ ] `pds session run` — start new session
- [ ] `pds session resume` — resume from checkpoint
- [ ] `pds report` — generate report from session dir
- [ ] `pds iterate` — generate patch list
- [ ] `--archetype`, `--sheet`, `--rulebook`, `--session-dir` flags
- [ ] Typer app with auto-help

## Phase 12 — Archetypes and Character Sheets

- [ ] `archetypes/powergamer.yaml`
- [ ] `archetypes/storyteller.yaml`
- [ ] `sheets/` — example character sheet(s)
- [ ] Both archetypes: `model_version: null` (resolved at runtime)

## Phase 13 — Test Suite

- [ ] `test_archetype.py` — load, voice_traits append, model resolution
- [ ] `test_state.py` — merge rules, state_stale, fail counter
- [ ] `test_rulekeeper.py` — annotation output shape, None on non-confused turn
- [ ] `test_transcript.py` — write/read round-trip, out-of-order annotations
- [ ] `test_rulekeeper_evals.py` — tavern confrontation fixture → `missing_procedure` event detected
- [ ] `test_cli.py` — CLI commands with mocked orchestrator
- [ ] `test_session.py` — fire-and-forget task tracking, scene fallback
- [ ] All tests: `pytest-asyncio` with `asyncio_mode = "auto"`

## Phase 14 — Final Polish

- [ ] README.md — installation, quickstart, architecture overview
- [ ] All pytest tests green
- [ ] Type annotations complete on all public functions
- [ ] `pds --help` renders correctly

---

## Architectural Decisions Locked

All 13 decisions from engineering review are incorporated in PLAN.md:

| # | Decision |
|---|----------|
| D1 | CLI framework: Typer |
| D2 | LLM calls: native Anthropic SDK (not subprocess) |
| D3 | Rulekeeper latency: fire-and-forget asyncio.create_task() |
| D4 | State extraction failure: state_stale flag + N=3 disable |
| D5 | model_version null: pinned at session start, logged in session_start |
| D6 | voice_traits: appended to system_prompt at archetype load time |
| D7 | Scene summarization failure: last 10 turns + terminal WARNING |
| D8 | Rulebook delivery: full text in context, no chunking in Phase 1 |
| D9 | pds iterate output: structured patch list, not full rewrite |
| D10 | Full rulebook in rulekeeper context |
| D11 | Rulekeeper eval suite in Phase 1 with tavern confrontation fixture |
| D12 | Test framework: pytest + pytest-asyncio, asyncio_mode = auto |
| D13 | confusion_source field: deferred to TODOS.md (post Phase 1 sessions) |
