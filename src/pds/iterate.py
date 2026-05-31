"""``pds iterate`` — generate a structured patch list from a feedback artifact.

We deliberately do not produce a full rulebook rewrite. The designer should
review each patch and apply them by hand, so the prompt insists on a numbered
list with Before/After/Reason rather than a regenerated document.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from anthropic import AsyncAnthropic


_PROMPT = """\
You are helping a TTRPG designer improve their rulebook based on playtesting feedback.

Produce a numbered patch list. Each patch should contain:
- Patch number
- Section: the heading this patch applies to
- Before: quote the current text (exact quote, or "MISSING — add new section")
- After: the proposed replacement text
- Reason: the confusion event that motivates this patch

Do NOT rewrite the full rulebook. Only list patches.
Only propose patches for confusion events listed in the feedback artifact.

Format each patch like this:

### Patch N
**Section:** <heading>
**Before:** <quoted text or "MISSING — add new section">
**After:**
<proposed replacement>

**Reason:** <which confusion event motivates this>

RULEBOOK:
{rulebook_text}

FEEDBACK:
{feedback_text}
"""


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


def _derive_session_id(feedback_path: Path) -> str:
    # feedback files are written as ``<session_id>-feedback.md``
    name = feedback_path.stem
    m = re.match(r"(?P<sid>.+)-feedback$", name)
    if m:
        return m.group("sid")
    return name


async def generate_patches(
    rulebook_path: str | Path,
    feedback_path: str | Path,
    client: "AsyncAnthropic" | None = None,
    feedback_dir: str | Path | None = None,
) -> str:
    """Generate a patch-list Markdown file and return its path."""

    rb_path = Path(rulebook_path)
    fb_path = Path(feedback_path)

    if not rb_path.exists():
        raise FileNotFoundError(f"Rulebook not found: {rb_path}")
    if not fb_path.exists():
        raise FileNotFoundError(f"Feedback not found: {fb_path}")

    rulebook_text = rb_path.read_text(encoding="utf-8")
    feedback_text = fb_path.read_text(encoding="utf-8")

    if client is None:
        from anthropic import AsyncAnthropic

        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        client = AsyncAnthropic(api_key=api_key)

    prompt = _PROMPT.format(
        rulebook_text=rulebook_text, feedback_text=feedback_text
    )

    response = await client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )
    markdown = _first_text_block(response)

    session_id = _derive_session_id(fb_path)
    out_dir = Path(feedback_dir) if feedback_dir else fb_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{session_id}-patches.md"
    out_path.write_text(markdown, encoding="utf-8")
    return str(out_path)
