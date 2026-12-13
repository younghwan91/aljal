"""Which tier runs each model flow, and on which model. The one table to read or change.

  L1  one Messages API call with structured output (bot/l1.py): the code reads the JSON, writes the record or
      draft through the same guarded toolbox the agent uses, and people confirm with buttons.
  L2  the tool loop (bot/agent.py): flows that need several steps, questions to the person, or record lookups.

Code-only flows (L0: brief, my work, buttons, routines parsing, the catch-up record list) never reach a model.
"""
from __future__ import annotations

from .config import Settings

L1, L2 = "L1", "L2"

# flow -> (tier, model): "receipt" is Settings.receipt_model (RECEIPT_MODEL), "agent" is Settings.model (AGENT_MODEL)
FLOWS: dict[str, tuple[str, str]] = {
    "receipt": (L1, "receipt"),
    "receipt_attach": (L1, "receipt"),
    "invoice": (L1, "receipt"),
    "catchup": (L1, "agent"),
    "thread_tasks": (L1, "agent"),
    "thread_tasks_fix": (L1, "agent"),
    "reply_draft": (L1, "agent"),
    "mail_followup": (L1, "agent"),
    "receipt_fix": (L2, "receipt"),
    "transcript": (L2, "agent"),
    "task": (L2, "agent"),
    "decision": (L2, "agent"),
    "approval": (L2, "agent"),
    "ask": (L2, "agent"),
    "routine": (L2, "agent"),
}


def tier(flow: str) -> str:
    return FLOWS[flow][0]


def model_for(flow: str, settings: Settings) -> str:
    return settings.receipt_model if FLOWS[flow][1] == "receipt" else settings.model
