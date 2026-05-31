# TODOS

## confusion_source field in rulekeeper annotations

**What:** Add `confusion_source` to the rulekeeper annotation schema. Values: `rulebook_gap | model_uncertainty | unknown`.

**Why:** Codex raised signal confounding: agent confusion has multiple causes — bad rulebook, model hallucination, archetype bias. Labeling the source makes the feedback artifact more actionable. A `model_uncertainty` tag tells the designer to run the scene again rather than change the rulebook.

**Pros:** More actionable feedback artifact. Helps distinguish "fix the rulebook" from "this is model noise."

**Cons:** Second-order reasoning — the rulekeeper has to assess its own confidence about the confusion cause, which may itself be unreliable. Build this after a few sessions reveal whether cause classification is accurate.

**Context:** Surfaced during /plan-eng-review, from Codex outside voice (D13). Full rulebook is now in context for the rulekeeper (D10 decision), so `retrieval_failure` as a cause is less likely in Phase 1. Start with `rulebook_gap | model_uncertainty | unknown`.

**Depends on:** 2-3 completed sessions to validate whether cause classification is useful enough to ship.

---

## Archetype library expansion

**What:** Ship a third and fourth archetype beyond powergamer and storyteller.

**Why:** Two archetypes probe two points in the player-behavior space. A "casual" player (no rules knowledge, acts on vibes) and a "rules lawyer" (adversarially pedantic) would stress-test different failure modes in the rulebook.

**Pros:** Broader coverage of rule gaps — a rules lawyer will surface gaps the powergamer misses, and vice versa.

**Cons:** More archetypes = more API calls per session = higher cost and longer sessions.

**Context:** Phase 1 ships with powergamer + storyteller as the minimum viable pair. Expand once the session loop is proven.

**Depends on:** Phase 1 complete, at least 2 successful sessions.
