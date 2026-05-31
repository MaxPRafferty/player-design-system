# PLAN: pds — TTRPG AI Playtest Loop

## What we're building

`pds` is a terminal CLI that runs TTRPG playtesting sessions with AI player agents. The primary output is *confusion* — places where the agents couldn't apply the rules correctly. Confusion events drive rulebook iteration.

Architecture decisions locked in from /plan-eng-review:
- No rulebook chunking in Phase 1 — full rulebook injected into every agent context
- `state_stale: true` flag + 3-failure counter on GM narration extraction
- `model_version: null` pinned to explicit string at session start, logged in transcript
- `voice_traits` appended to `system_prompt` at archetype load time
- asyncio throughout session runner; rulekeeper calls are fire-and-forget
- Scene summarization failure → fallback to last 10 turns + terminal WARNING
- `pds iterate` produces structured patch list, not a full rewrite
- Full pytest test suite including rulekeeper eval fixtures

---

## Phase 0: Repository Foundation

### Step 0.1: Create directory skeleton

```
player-design-system/
├── src/pds/
│   └── agents/
├── tests/fixtures/
├── archetypes/
├── prompts/
├── sheets/
├── transcripts/     ← .gitkeep
├── feedback/        ← .gitkeep
└── rules/           ← .gitkeep (game content lives here, not committed)
```

### Step 0.2: `pyproject.toml`

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.backends.legacy:build"

[project]
name = "pds"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
    "anthropic>=0.40.0",
    "PyYAML>=6.0",
    "python-dotenv>=1.0",
    "rich>=13.0",
    "typer>=0.12",
]

[project.scripts]
pds = "pds.cli:app"

[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
    "pytest-mock>=3.12",
]

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
```

### Step 0.3: `.gitignore`

Ignore: `.env`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `dist/`, `*.egg-info/`, `transcripts/*.jsonl`, `feedback/*.md`, `rules/` contents.

### Step 0.4: `.env.example`

```
ANTHROPIC_API_KEY=sk-ant-...
# Phase 2 (not required for Phase 1):
# OPENAI_API_KEY=...
# GOOGLE_API_KEY=...
```

### Step 0.5: `README.md` skeleton

- What it is, what it does
- Quick start: `pip install -e .` + `.env` + `pds session run rules/my-game.md --players powergamer,storyteller`
- Point to PLAN.md for architecture
- Known limitation: confusion events may reflect model noise as well as rulebook gaps — designer-GM filters false positives

### Step 0.6: `CLAUDE.md`

```markdown
## Testing
pytest

## Commands
- pds session run <rulebook> --players <archetypes>
- pds session resume <transcript.jsonl>
- pds report <transcript.jsonl>
- pds iterate <rulebook> --feedback <feedback.md>

## Skill routing
- Architecture → /plan-eng-review
- Bugs/errors → /investigate
- QA → /qa
- Ship/PR → /ship
```

---

## Phase 1: Core Type Definitions (`src/pds/types.py`)

All JSONL event shapes as `TypedDict`. This is the schema that everything else depends on.

### Step 1.1: Session-level event types

```python
class SessionStartEvent(TypedDict):
    type: Literal["session_start"]
    session_id: str           # uuid4
    rulebook: str             # path to rulebook file
    players: list[str]        # archetype names in slot order
    gm_mode: Literal["human", "autonomous"]
    resolved_models: dict[str, str]  # {"powergamer": "claude-sonnet-4-6", ...}
    ts: str                   # ISO 8601

class SessionEndEvent(TypedDict):
    type: Literal["session_end"]
    scenes: int
    turns: int
    confusion_events: int
    ts: str
```

### Step 1.2: Checkpoint and scene summary types

```python
class StateSnapshot(TypedDict):
    scene: str
    scene_turn: int
    checkpoint_id: str
    rulebook_version: str
    state_stale: bool          # True if last extraction failed
    characters: dict[str, CharacterState]

class CharacterState(TypedDict):
    conditions: list[str]
    notes: str

class CheckpointEvent(TypedDict):
    type: Literal["checkpoint"]
    id: str                    # cp_NNN
    scene: str
    state_snapshot: StateSnapshot

class SceneSummaryEvent(TypedDict):
    type: Literal["scene_summary"]
    id: str                    # cp_NNN (matches prior checkpoint)
    scene: str
    summary: str               # ≤500 tokens; may be "FALLBACK: last N turns" if summary call failed
    fallback: bool             # True if summary API call failed
    ts: str
```

### Step 1.3: Turn and annotation types

```python
class TurnEvent(TypedDict):
    type: Literal["turn"]
    turn: int
    agent: str                 # "gm" | archetype name
    text: str
    rule_refs: list[str]       # page refs the agent cited
    state_delta: dict | None   # raw delta before merge; None if not a GM turn
    source: Literal["ai", "human", "fallback_human"]
    ts: str

class ConfusionDetail(TypedDict):
    rule: str                  # short slug, e.g. "intimidate_dc"
    type: Literal["missing_procedure", "rule_misquote", "inconsistent_ruling"]
    summary: str               # one sentence
    severity: Literal["low", "medium", "high"]

class AnnotationEvent(TypedDict):
    type: Literal["annotation"]
    turn: int                  # which turn this annotates (not JSONL position)
    agent: Literal["rulekeeper"]
    confusion: ConfusionDetail | None   # None = no confusion detected
    ts: str
```

### Step 1.4: Helper: `parse_rulebook_version(path: str) -> str`

- Regex match `v\d+\.\d+` in the filename stem
- Returns matched version or `"unknown"`

---

## Phase 2: Archetype Loading (`src/pds/archetype.py`)

### Step 2.1: `ArchetypeConfig` dataclass

```python
@dataclass
class ArchetypeConfig:
    name: str
    description: str
    model: str                 # "claude" | "codex" | "gemini"
    model_version: str | None  # None = resolve at session start
    human: bool
    system_prompt: str         # includes voice_traits appended at load time
    raw_voice_traits: list[str]
```

### Step 2.2: `load_archetype(path: str | Path) -> ArchetypeConfig`

1. Open and parse YAML with `yaml.safe_load`
2. Validate required fields: `name`, `description`, `model`, `system_prompt`
3. Raise `ArchetypeValidationError` with field name if missing
4. Append `voice_traits` to `system_prompt`:
   ```python
   if voice_traits := data.get("voice_traits"):
       traits_text = "\n".join(f"- {t}" for t in voice_traits)
       system_prompt = f"{data['system_prompt'].rstrip()}\n\nCharacteristic behaviors:\n{traits_text}"
   ```
5. Return `ArchetypeConfig` with `human` defaulting to `False`

### Step 2.3: `load_archetypes(names: list[str], archetypes_dir: Path) -> list[ArchetypeConfig]`

- Looks for `{archetypes_dir}/{name}.yaml` for each name
- Raises `FileNotFoundError` with clear message if archetype file missing

### Step 2.4: `resolve_model_string(archetype: ArchetypeConfig) -> str`

Called at session start (not load time). Maps `model: "claude"` + `model_version: None` to the current recommended model string:

```python
MODEL_DEFAULTS = {
    "claude": "claude-haiku-4-5-20251001",   # rulekeeper
    "claude_player": "claude-sonnet-4-6",     # player agents
}
```

Returns the resolved string. The caller logs this into the `session_start` transcript event.

---

## Phase 3: Transcript I/O (`src/pds/transcript.py`)

### Step 3.1: `TranscriptWriter` class

```python
class TranscriptWriter:
    def __init__(self, path: Path):
        self.path = path
        self._file = None
```

### Step 3.2: `open()` / `close()` / context manager

- Opens file in append mode
- `__enter__` / `__exit__` for `with TranscriptWriter(path) as tw:`

### Step 3.3: `write(event: dict)` — core append method

- `json.dumps(event)` + newline
- Flush after each write (durability — session crashes lose at most the in-progress API call, not completed turns)

### Step 3.4: Per-event typed write helpers

```python
def write_session_start(self, event: SessionStartEvent) -> None
def write_checkpoint(self, event: CheckpointEvent) -> None
def write_turn(self, event: TurnEvent) -> None
def write_annotation(self, event: AnnotationEvent) -> None
def write_scene_summary(self, event: SceneSummaryEvent) -> None
def write_session_end(self, event: SessionEndEvent) -> None
```

Each calls `self.write(event)` — typed wrappers exist for call-site clarity.

### Step 3.5: `read_transcript(path: Path) -> list[dict]`

- Opens file, reads line-by-line, `json.loads` each line
- Returns list of all events

### Step 3.6: `find_last_checkpoint(events: list[dict]) -> CheckpointEvent | None`

- Filters `type == "checkpoint"`, returns last one
- Returns `None` if no checkpoints found

### Step 3.7: `get_scene_summary(events: list[dict], checkpoint_id: str) -> str | None`

- Finds `type == "scene_summary"` with matching `id`
- Returns `summary` string or `None`

### Step 3.8: `get_turns_since_checkpoint(events: list[dict], checkpoint_id: str) -> list[TurnEvent]`

- Returns all `type == "turn"` events after the checkpoint with the given id

### Step 3.9: `get_annotations_for_scene(events: list[dict], scene: str) -> list[AnnotationEvent]`

- Returns all `type == "annotation"` events whose `turn` field corresponds to a turn in the given scene
- Annotations may be out of JSONL order (fire-and-forget async) — find them by cross-referencing with turn events in that scene

---

## Phase 4: Session State (`src/pds/state.py`)

### Step 4.1: `StateManager` class

```python
class StateManager:
    def __init__(self, state_path: Path, initial_state: StateSnapshot):
        self.state_path = state_path
        self._state: StateSnapshot = initial_state
        self._extraction_fail_count: int = 0
        self._extraction_disabled: bool = False
```

### Step 4.2: `current` property

Returns a copy of `self._state`. Callers never mutate the internal state directly.

### Step 4.3: `write()` — persist to disk

- `json.dump(self._state, fp, indent=2)` to `state_path`
- Called after every successful merge or manual set

### Step 4.4: `async extract_and_merge(narration_text: str, client: AsyncAnthropic) -> bool`

If `self._extraction_disabled`:
- Return `False` immediately

Call Haiku with the narration text and the current character list. Prompt:

```
Given this GM narration, extract any state changes as JSON.
Characters: {character_names}
Output ONLY valid JSON matching this schema or null:
{
  "characters": {
    "CharName": {
      "conditions": ["add_this_condition"],
      "remove_conditions": ["remove_this_condition"],
      "notes": "updated note or null to keep current"
    }
  }
}
Return null if no state changes are present.
```

On `anthropic.APIError` or `json.JSONDecodeError`:
- Increment `self._extraction_fail_count`
- If `self._extraction_fail_count >= 3`: set `self._extraction_disabled = True`, print `WARNING: state extraction disabled after 3 consecutive failures. Use /state set to update state manually.`
- Set `self._state["state_stale"] = True`
- `self.write()`
- Return `False`

On success:
- Reset `self._extraction_fail_count = 0`
- Set `self._state["state_stale"] = False`
- Call `self._merge(delta)`
- `self.write()`
- Return `True`

### Step 4.5: `_merge(delta: dict)` — merge rules

For each character name in `delta["characters"]`:
1. If character not in `self._state["characters"]`: add with empty conditions and notes
2. Merge `conditions`: `union` — append new conditions, deduplicate
3. Apply `remove_conditions` if present: remove listed conditions from the character's conditions list
4. If `notes` is not `None`: overwrite existing notes

### Step 4.6: `apply_command(command: str)` — handle `/state set`

Parse `Kira.conditions=["shaken"]` or `Kira.notes="took a hit"`. Update the relevant field directly. `self.write()`.

Raise `StateCommandError` with helpful message if parse fails.

### Step 4.7: `print_state(console: Console)` — rich-formatted display for `/state` command

Shows current scene, characters, conditions, and `[STALE]` badge if `state_stale == True`.

---

## Phase 5: Rulekeeper (`src/pds/rulekeeper.py`)

### Step 5.1: `RulekeeperAgent` class

```python
class RulekeeperAgent:
    MODEL = "claude-haiku-4-5-20251001"

    def __init__(self, client: AsyncAnthropic, rulebook_text: str):
        self.client = client
        self.rulebook_text = rulebook_text
```

### Step 5.2: `async annotate_turn(last_5_turns: list[TurnEvent]) -> AnnotationEvent | None`

Builds prompt with:
- Full `rulebook_text`
- Last 5 turns formatted as `[agent]: text`
- Instruction to detect confusion and return JSON

```
You are a rulekeeper observing a TTRPG session. Read the rulebook and the last 5 turns.

Detect confusion ONLY if one of these is true:
1. An agent explicitly states uncertainty about a rule ("I'm not sure if...", "the rules say X but I think Y")
2. An agent attempts an action that has no defined procedure in the rulebook
3. An agent cites a rule passage that doesn't exist or misquotes one that does

If confusion is detected, respond with JSON:
{
  "rule": "short_slug",
  "type": "missing_procedure" | "rule_misquote",
  "summary": "one sentence description",
  "severity": "low" | "medium" | "high"
}

Severity guide:
- high: play cannot proceed without a ruling
- medium: different players could rule differently
- low: cosmetic ambiguity only

If no confusion, respond with: null

RULEBOOK:
{rulebook_text}

LAST 5 TURNS:
{formatted_turns}
```

On JSON parse failure: return `None` (log warning to stderr, non-blocking).

Returns `AnnotationEvent` with the parsed confusion, or `AnnotationEvent` with `confusion: None` if no confusion detected, or `None` if the API call itself failed.

### Step 5.3: `async scene_batch_pass(scene_turns: list[TurnEvent]) -> list[AnnotationEvent]`

Detects cross-agent inconsistency across a full scene. Additional detection criterion:

```
Also detect:
4. Two agents applying the same rule differently (inconsistent_ruling)
```

Returns list of `AnnotationEvent` instances (may be empty).

### Step 5.4: `async generate_feedback_artifact(transcript_events: list[dict], session_id: str, rulebook_path: str) -> str`

Calls Claude Sonnet with all annotation events from the transcript plus the full rulebook. Produces Markdown matching the feedback artifact format:

```markdown
# Session Feedback: {session_id}
Rulebook: {path} v{version} | Date: {date} | Turns: {N}

## Confusion Events
### 1. {type}: {rule} (severity: {severity})
Scene: {scene} | Turn {turn}
{summary}
**Suggested fix:** ...

## What Worked
...

## Rulebook Gaps
...
```

Writes to `feedback/{session_id}-feedback.md`. Returns the path.

---

## Phase 6: Session Orchestrator (`src/pds/session.py`)

This is the main runtime. Uses asyncio throughout.

### Step 6.1: `SessionOrchestrator` class

```python
class SessionOrchestrator:
    def __init__(
        self,
        rulebook_text: str,
        rulebook_path: str,
        archetypes: list[ArchetypeConfig],
        transcript_path: Path,
        state_path: Path,
        gm_mode: Literal["human", "autonomous"],
        console: Console,
        client: AsyncAnthropic,
    ):
```

Internal state:
- `self.transcript: TranscriptWriter`
- `self.state: StateManager`
- `self.rulekeeper: RulekeeperAgent`
- `self.scene_name: str`
- `self.scene_turn: int`
- `self.global_turn: int`
- `self.checkpoint_index: int`
- `self._pending_annotations: list[asyncio.Task]` — fire-and-forget tasks

### Step 6.2: `async start(players: list[str]) -> None`

1. Write `session_start` event with resolved model versions
2. Prompt GM for first scene name (or auto-start if autonomous)
3. Write first `checkpoint` event (cp_001)
4. Enter `_turn_loop()`

### Step 6.3: `async _turn_loop() -> None`

Main `while True` loop:

```
read line of input from console
if line starts with "/": handle_command(line)
else: handle_gm_narration(line)
```

Handles input gracefully: `KeyboardInterrupt` → confirm quit, offer `/end`.

### Step 6.4: `async handle_gm_narration(text: str) -> None`

1. Write `TurnEvent` (agent=`"gm"`, source=`"human"` or `"ai"`)
2. Fire state extraction async (but wait for it — state must update before players respond):
   ```python
   await self.state.extract_and_merge(text, self.client)
   ```
   State extraction is not fire-and-forget — agents need current state before their turn.
3. For each archetype in slot order:
   - Call `_handle_player_turn(archetype)`
4. Increment `self.scene_turn`

### Step 6.5: `async _handle_player_turn(archetype: ArchetypeConfig) -> None`

1. If `archetype.human == True`: prompt human for input, write TurnEvent with `source: "human"`
2. Else: build agent context and call Claude
3. Build context:
   ```
   system_prompt = archetype.system_prompt  (includes voice_traits)
   messages = [
     # prior scene summaries (injected as assistant/user pairs or as system context)
     # current scene turns verbatim
     # state.json injected as a system message
     # full rulebook text injected as a system message
   ]
   ```
4. Call `client.messages.create(...)` with streaming; stream to console via `rich.live`
5. On `anthropic.APIError`:
   - Retry once after 2-second backoff
   - On second failure: print `WARNING: API failure, taking over as {archetype.name}`, prompt human
   - Write TurnEvent with `source: "fallback_human"`
6. After writing the turn: fire-and-forget rulekeeper annotation:
   ```python
   task = asyncio.create_task(self._annotate_turn(self.global_turn))
   self._pending_annotations.append(task)
   ```
7. Increment `self.global_turn`

### Step 6.6: `async _annotate_turn(turn_num: int) -> None`

Called fire-and-forget. Gets last 5 turns from the transcript (by turn number), calls `rulekeeper.annotate_turn()`, writes the `AnnotationEvent` to the transcript. Any exception is caught and logged to stderr (non-blocking).

### Step 6.7: `async _build_agent_context(archetype: ArchetypeConfig) -> list[dict]`

Builds the `messages` list for the Claude API call:
1. System context block: full rulebook text
2. System context block: current `session.state.json`
3. For each prior scene: inject `scene_summary.summary` (fallback text if `fallback == True`)
4. Current scene turns verbatim (all `TurnEvent`s since last checkpoint)
5. Return as `[{"role": "user", "content": ...}]` chain

### Step 6.8: `async handle_command(command: str) -> None`

Dispatches:
- `/scene [name]` → `_handle_scene_command(name)`
- `/human <agent>` → `_handle_human_toggle(agent)`
- `/end` → `_handle_end_command()`
- `/state` → `state.print_state(console)`
- `/state set <expr>` → `state.apply_command(expr)`

### Step 6.9: `async _handle_scene_command(name: str | None) -> None`

1. Await all pending annotation tasks (`asyncio.gather(*self._pending_annotations, return_exceptions=True)`)
2. Run `rulekeeper.scene_batch_pass(current_scene_turns)` — write any new annotations
3. Summarize scene:
   ```python
   summary = await self._summarize_scene(current_scene_turns)
   ```
4. Write `SceneSummaryEvent` (with `fallback=True` if summarization failed)
5. Increment `self.checkpoint_index`
6. Write new `CheckpointEvent` with updated state snapshot
7. Reset `self.scene_turn = 0`, `self._pending_annotations = []`
8. Set `self.scene_name = name or f"scene_{self.checkpoint_index + 1}"`

### Step 6.10: `async _summarize_scene(turns: list[TurnEvent]) -> tuple[str, bool]`

Calls Haiku to produce ≤500 token scene summary. Returns `(summary_text, is_fallback)`.

On API failure: return last 10 turns formatted as plain text + `is_fallback=True`. Print `WARNING: scene summary failed, using last 10 turns as fallback.` to console.

### Step 6.11: `async _handle_end_command() -> None`

1. Await all pending annotation tasks
2. Run `rulekeeper.scene_batch_pass(current_scene_turns)` for the final scene
3. Run `rulekeeper.generate_feedback_artifact(all_events, session_id, rulebook_path)`
4. Write `session_end` event
5. Print feedback artifact path to console
6. `break` out of `_turn_loop()`

---

## Phase 7: Autonomous GM Agent (`src/pds/agents/gm.py`)

### Step 7.1: `AutonomousGM` class

```python
class AutonomousGM:
    def __init__(self, client: AsyncAnthropic, campaign_text: str, rulebook_text: str):
```

### Step 7.2: `async narrate(context: list[dict], state: StateSnapshot) -> str`

Calls Claude Sonnet with the campaign doc, rulebook, and current scene context. Returns narration text. Streamed to console.

System prompt loaded from `prompts/gm.md`.

### Step 7.3: `prompts/gm.md` — GM system prompt template

```markdown
You are the Game Master for a TTRPG session. Your job is to create dramatic situations
that force players to engage with the rules. Prefer scenes where rules will need to be
invoked over scenes where outcomes are obvious.

Present challenges that require specific rule lookups. Don't adjudicate on the players'
behalf — present the situation and let them figure out what rule applies.

Campaign notes:
{campaign_text}

Current state:
{state}
```

---

## Phase 8: Session Resume (`src/pds/resume.py`)

### Step 8.1: `load_session_for_resume(transcript_path: Path) -> ResumeContext`

```python
@dataclass
class ResumeContext:
    session_start: SessionStartEvent
    last_checkpoint: CheckpointEvent
    turns_since_checkpoint: list[TurnEvent]
    scene_summaries: dict[str, str]   # checkpoint_id → summary text
    annotations: list[AnnotationEvent]
```

1. Read transcript events
2. Find `session_start` event
3. Find last checkpoint
4. Get all turns since that checkpoint
5. Build scene summaries dict from `scene_summary` events

### Step 8.2: `resume_session(context: ResumeContext, ...) -> SessionOrchestrator`

Constructs a `SessionOrchestrator` with state restored from the checkpoint snapshot. Sets `scene_name`, `scene_turn`, `global_turn`, `checkpoint_index` from the context. Returns the orchestrator ready to run.

---

## Phase 9: `pds report` (`src/pds/report.py`)

### Step 9.1: `async generate_report(transcript_path: Path) -> str`

1. Read transcript
2. Extract all annotation events (by `turn` reference)
3. If no annotations present: run `rulekeeper.scene_batch_pass()` on each scene's turns (recovery path)
4. Call `rulekeeper.generate_feedback_artifact(events, session_id, rulebook_path)`
5. Print and return feedback path

---

## Phase 10: `pds iterate` (`src/pds/iterate.py`)

### Step 10.1: `async generate_patches(rulebook_path: Path, feedback_path: Path) -> str`

1. Load rulebook markdown text
2. Load feedback artifact markdown text
3. Build prompt:
   ```
   You are helping a TTRPG designer improve their rulebook based on playtesting feedback.

   Produce a numbered patch list. Each patch should contain:
   - Patch number
   - Section: the heading this patch applies to
   - Before: quote the current text (exact quote, or "MISSING — add new section")
   - After: the proposed replacement text
   - Reason: the confusion event that motivates this patch

   Do NOT rewrite the full rulebook. Only list patches.
   Only propose patches for confusion events listed in the feedback artifact.

   RULEBOOK:
   {rulebook_text}

   FEEDBACK:
   {feedback_text}
   ```
4. Call Claude Sonnet, receive patch list
5. Write to `feedback/{session_id}-patches.md`
6. Return path

---

## Phase 11: CLI (`src/pds/cli.py`)

### Step 11.1: `app = typer.Typer()` with `session_app = typer.Typer()`

### Step 11.2: `pds session run`

```python
@session_app.command("run")
def session_run(
    rulebook: Path = typer.Argument(...),
    players: str = typer.Option(...),         # comma-separated archetype names
    sheets: str = typer.Option(None),         # comma-separated sheet paths
    gm: str = typer.Option("human"),          # "human" | "autonomous"
    archetypes_dir: Path = typer.Option(Path("archetypes")),
):
```

1. Check `ANTHROPIC_API_KEY` in env; exit with clear error if missing
2. Validate `rulebook` path exists; exit with clear error if not
3. Parse `players` as comma-separated list
4. Load archetypes with `load_archetypes(player_names, archetypes_dir)`
5. Load rulebook text from file
6. Generate `session_id = datetime.now().strftime("%Y%m%d-%H%M%S")`
7. Open transcript at `transcripts/{session_id}.jsonl`
8. Open state file at `transcripts/{session_id}.state.json`
9. Build `SessionOrchestrator` and call `asyncio.run(orchestrator.start(players))`

### Step 11.3: `pds session resume`

```python
@session_app.command("resume")
def session_resume(transcript: Path = typer.Argument(...)):
```

1. Load resume context with `load_session_for_resume(transcript)`
2. Print: `Resuming session from scene {scene_name}, turn {turn}`
3. Reconstruct orchestrator and call `asyncio.run(orchestrator.resume())`

### Step 11.4: `pds report`

```python
@app.command()
def report(transcript: Path = typer.Argument(...)):
```

Calls `asyncio.run(generate_report(transcript))`. Prints feedback path.

### Step 11.5: `pds iterate`

```python
@app.command()
def iterate(
    rulebook: Path = typer.Argument(...),
    feedback: Path = typer.Option(...),
):
```

Calls `asyncio.run(generate_patches(rulebook, feedback))`. Prints patch file path.

---

## Phase 12: Archetype Content Files

### Step 12.1: `archetypes/powergamer.yaml`

Full YAML matching the design doc spec. `model_version: null`.

### Step 12.2: `archetypes/storyteller.yaml`

Full YAML matching the design doc spec. `model_version: null`.

### Step 12.3: `prompts/gm.md`

GM system prompt (from Phase 7.3).

### Step 12.4: `sheets/example_kira.md`

Minimal example character sheet: name, a few narrative traits, no numeric stats (v1 is narrative-only).

### Step 12.5: `sheets/example_dren.md`

Same format.

---

## Phase 13: Tests (`tests/`)

### Step 13.1: `tests/conftest.py`

Shared fixtures:
- `anthropic_client_mock` — mock `AsyncAnthropic` with configurable responses
- `sample_rulebook_text` — short in-memory rulebook with 3 sections
- `sample_archetype_powergamer` — `ArchetypeConfig` instance
- `tmp_transcript_path` — `tmp_path / "test.jsonl"`

### Step 13.2: `tests/fixtures/tavern_confrontation.jsonl`

A 6-turn fixture transcript with the tavern confrontation scene from the design doc. Turn 2 has powergamer asking about Intimidate DC — a known `missing_procedure` confusion event. This is the canonical eval fixture.

### Step 13.3: `tests/test_archetype.py`

- `test_load_valid_archetype` — loads powergamer.yaml, checks fields
- `test_voice_traits_appended_to_system_prompt` — "Characteristic behaviors:" present in system_prompt
- `test_missing_required_field_raises` — `ArchetypeValidationError` on YAML missing `name`
- `test_human_flag_preserved` — `human: true` in YAML → `ArchetypeConfig.human == True`
- `test_model_version_null_preserved` — `model_version: null` in YAML → `None` in config (resolved later)
- `test_load_archetypes_missing_file` — `FileNotFoundError` with clear message

### Step 13.4: `tests/test_state.py`

- `test_merge_new_key` — delta with new character name adds that character
- `test_merge_conditions_union` — existing `["shaken"]` + delta `["prone"]` → `["shaken", "prone"]`
- `test_merge_conditions_dedup` — delta adding `"shaken"` to character already shaken → no duplicate
- `test_merge_remove_conditions` — `"remove_conditions": ["shaken"]` → removes shaken
- `test_merge_notes_overwrite` — delta notes field overwrites existing
- `test_extraction_failure_sets_stale` — mock API error → `state_stale == True`
- `test_consecutive_failure_disables_extraction` — 3 consecutive failures → `_extraction_disabled == True`
- `test_extraction_success_clears_stale` — success after failures → `state_stale == False`, fail count reset
- `test_apply_command_conditions` — `/state set Kira.conditions=["shaken"]` updates correctly
- `test_apply_command_notes` — `/state set Kira.notes="took a hit"` updates correctly
- `test_apply_command_invalid` — parse error → `StateCommandError`

### Step 13.5: `tests/test_transcript.py`

- `test_write_and_read_turn` — write TurnEvent, read back, fields match
- `test_write_all_event_types` — session_start, checkpoint, turn, annotation, scene_summary, session_end all serialize/deserialize correctly
- `test_find_last_checkpoint_returns_latest` — 3 checkpoints, returns cp_003
- `test_find_last_checkpoint_none` — no checkpoints → `None`
- `test_get_turns_since_checkpoint` — returns only turns after cp_002
- `test_get_annotations_for_scene` — returns annotations whose turn is in the given scene (handles out-of-order JSONL)
- `test_flush_on_each_write` — each `write()` flushes (simulates crash recovery)

### Step 13.6: `tests/test_rulekeeper.py`

- `test_annotate_turn_detects_explicit_uncertainty` — turn with "I'm not sure if..." → annotation with `type: "missing_procedure"`
- `test_annotate_turn_detects_missing_procedure` — action with no rulebook entry → annotation
- `test_annotate_turn_returns_null_for_clean_turn` — clear, unambiguous turn → `confusion: None`
- `test_annotate_turn_handles_api_failure` — API error → returns `None`, no exception
- `test_scene_batch_detects_inconsistency` — two agents applying same rule differently → `inconsistent_ruling` annotation
- `test_severity_high_for_blocking_confusion` — blocking rule gap → `severity: "high"`
- `test_severity_low_for_cosmetic` — minor wording ambiguity → `severity: "low"`

### Step 13.7: `tests/test_rulekeeper_evals.py` — fixture-based eval suite

- `test_tavern_intimidate_dc_detected` — loads `tavern_confrontation.jsonl`, runs rulekeeper on turn 2, asserts `type: "missing_procedure"` and `rule` contains "intimidate"
- `test_clean_turn_no_false_positive` — loads turns 3-7 from fixture (storyteller's clean narrative turn), asserts no confusion annotation
- `test_scene_batch_pass_finds_cross_agent_inconsistency` — synthetic fixture with two agents applying same rule differently

These tests make real API calls (or use a mock by default; parametrize with `@pytest.mark.live` to run against real API).

### Step 13.8: `tests/test_cli.py`

- `test_session_run_missing_api_key` — exits with clear error when `ANTHROPIC_API_KEY` not set
- `test_session_run_missing_rulebook` — exits with clear error when rulebook file not found
- `test_session_run_missing_archetype` — exits with clear error when archetype file not found
- `test_iterate_creates_patches_file` — mocked Claude call → patches file written

### Step 13.9: `tests/test_session.py` (E2E, slow)

- `test_full_session_single_scene` — `pds session run` with mocked Anthropic calls → reaches `/end`, feedback artifact written, transcript has session_start + checkpoint + turns + session_end
- `test_session_resume_continues_from_checkpoint` — interrupted transcript → resume picks up at last checkpoint, continues

---

## Phase 14: Final Polish

### Step 14.1: Complete `README.md`

- What it is, constraints, quick start
- Archetype authoring guide (write your own YAML)
- Session command reference (`/scene`, `/human`, `/end`, `/state`)
- Known limitation: signal confounding documented explicitly

### Step 14.2: Version and confirm `pyproject.toml` dependencies

Pin all dependencies to `>=X.Y` (minimum known-good). Confirm `pds` entry point works after `pip install -e .`.

### Step 14.3: `pip install -e ".[dev]"` and `pytest` — all tests pass

---

## Dependency diagram

```
                 types.py
                    │
         ┌──────────┼──────────┐
         │          │          │
    archetype.py  transcript.py  state.py
         │          │          │
         └──────────┼──────────┘
                    │
               rulekeeper.py
                    │
                session.py ←── agents/gm.py
                    │            resume.py
               cli.py ──────── report.py
                                iterate.py
```

---

## Phases summary

| Phase | Files | Status |
|-------|-------|--------|
| 0 | pyproject.toml, .gitignore, .env.example, README, CLAUDE.md | TODO |
| 1 | src/pds/types.py | TODO |
| 2 | src/pds/archetype.py | TODO |
| 3 | src/pds/transcript.py | TODO |
| 4 | src/pds/state.py | TODO |
| 5 | src/pds/rulekeeper.py | TODO |
| 6 | src/pds/session.py | TODO |
| 7 | src/pds/agents/gm.py, prompts/gm.md | TODO |
| 8 | src/pds/resume.py | TODO |
| 9 | src/pds/report.py | TODO |
| 10 | src/pds/iterate.py | TODO |
| 11 | src/pds/cli.py | TODO |
| 12 | archetypes/*.yaml, sheets/*.md | TODO |
| 13 | tests/ (all) | TODO |
| 14 | README, pyproject pins, pytest green | TODO |
