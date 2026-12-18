"""The Moltbook posting tool (Phase 8). Moltbook build, pieces 3 and 4.

Design of record: ``docs/MOLTBOOK_POST_DESIGN.md`` P2, P4 and P11; decisions #12, #50, #57 to #61.

**A module of its own,** so ``program/tools/moltbook.py`` (reading) never touches the key and its
test ``test_the_module_never_reads_the_key`` keeps passing (P2).

* **Lyle's only** (#58): the tool declares ``moltbook.use``; it is not offered to anyone else, is
  refused at dispatch, and :func:`post` checks the actor again before any work.
* **With approval required** (the default, how it ships) it only writes a draft row: no network,
  no key. Lyle approves with ``python -m scripts.moltbook approve``.
* It is a **side-effect tool**: it takes attribution (whose record) and reports a
  ``Record(kind="moltbook_draft")``, so receipts show the draft's real status from its row.

Every string the model sees is in ``program/tools/moltbook_texts.py``.
"""

from __future__ import annotations

from typing import Iterable

from program import config
from program.attribution import AttributionContext
from program.memory import moltbook_drafts as drafts
from program.settings.permissions import Actor
from program.tools import moltbook_texts as texts
from program.tools.moltbook import CAPABILITY
from program.tools.registry import Record, Tool, ToolOutput, require_capability

#: The record kind a draft or post is reported as (``registry.RECORD_KINDS``).
RECORD_KIND = "moltbook_draft"


class PostingNotBuilt(RuntimeError):
    """Posting without approval arrives in piece 4."""


def post(*, title: str, content: str, submolt: str | None = None,
         attribution: AttributionContext, actor: Actor | None = None,
         tools_this_turn: Iterable[str] | None = None) -> ToolOutput | str:
    """The tool's handler. Refuses, before any work, unless ``actor`` may use Moltbook."""
    require_capability(actor, CAPABILITY)
    title, content = (title or "").strip(), (content or "").strip()
    submolt = (submolt or "").strip() or None
    if not title or not content:
        return texts.EMPTY
    if config.moltbook_approval_required():
        queued = drafts.queue_draft(title=title, content=content, submolt=submolt,
                                    user_id=attribution.user_id)
        if queued.draft_id is None:
            return texts.PENDING_FULL.format(pending=queued.pending)
        return ToolOutput(texts.QUEUED.format(draft_id=queued.draft_id),
                          records=(Record(RECORD_KIND, queued.draft_id),))
    raise PostingNotBuilt("posting without approval is not built yet")


MOLTBOOK_POST = Tool(
    name="moltbook_post",
    description=texts.POST_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": texts.TITLE_DESCRIPTION},
            "content": {"type": "string", "description": texts.CONTENT_DESCRIPTION},
            "submolt": {"type": "string", "description": texts.SUBMOLT_DESCRIPTION},
        },
        "required": ["title", "content"],
    },
    handler=post,
    takes_attribution=True,
    capability=CAPABILITY,
    refused_after_untrusted=True,
    enabled=config.moltbook_posting_enabled,
    # Above moltbook.timeout_seconds (10 s), so a stalled send reports Moltbook's own error, and
    # under agent.tool_budget_seconds (the read tools' rule, M3).
    timeout_seconds=15.0,
)
