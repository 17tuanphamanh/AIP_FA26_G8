"""Read-only public business projection. Graph/audit states retain their original meaning.

Only deterministic stored states and outcomes are used. A terminal audit row is not a
completed request while the final turn is still saving conversation/notice.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

type DisplayStatus = Literal[
    "processing", "clarification", "requester_confirmation", "approval", "risk_review",
    "result_confirmation", "reply", "it_waiting", "it_processing", "it_completed", "it_closed",
    "resolved", "auto_closed", "policy_denied", "rejected", "cancelled", "expired", "blocked", "mixed",
]


@dataclass(frozen=True)
class DisplayRow:
    ticket_id: str
    parent_ticket_id: str | None
    is_parent: bool
    final_state: str | None
    exit_code: str | None
    close_reason: str | None
    closed_at: datetime | None
    open_turn: bool
    last_status: str | None
    last_event: str | None
    pending_approval: bool
    pending_review: bool
    handling_stage: str | None
    handling_result: str | None
    consent_stop: str | None


def display_status(
    *, final_state: str | None, close_reason: str | None,
    exit_code: str | None, settled: bool, waiting: str | None = None,
    handling_stage: str | None = None, handling_result: str | None = None,
    consent_stop: str | None = None, requester_confirmation: bool = False,
) -> DisplayStatus | None:
    """A label, not a new graph state or authority to act."""
    if final_state is not None:
        if not settled:
            return "processing"
        if final_state == "S_ESCALATED" or (final_state == "S_BLOCKED" and exit_code == "E0"):
            if handling_stage in ("claimed", "raised"):
                return "it_processing"
            if handling_stage == "closed":
                return "it_completed" if final_state == "S_ESCALATED" and handling_result == "completed" else "it_closed"
            if handling_stage == "waiting":
                return "it_waiting"
            # No durable handling row is not evidence that someone is waiting/assigned.
            return "it_closed" if close_reason in ("resolved_after_escalation", "resolved_after_deny_review") else None
        if final_state == "S_RESOLVED":
            return "auto_closed" if close_reason == "resolved_auto_timeout_48h" else "resolved"
        if final_state == "S_REJECTED":
            if close_reason is None and exit_code is None and consent_stop in ("cancelled", "expired"):
                return "cancelled" if consent_stop == "cancelled" else "expired"
            return "policy_denied" if close_reason == "rejected_by_policy" else "rejected"
        return "blocked" if final_state == "S_BLOCKED" else "mixed"

    if waiting == "clarify":
        return "requester_confirmation" if requester_confirmation else "clarification"
    if waiting == "approval":
        return "approval"
    if waiting == "risk_review":
        return "risk_review"
    if waiting == "confirm":
        return "result_confirmation"
    if waiting == "reply":
        return "reply"
    return "processing"


def row_status(row: DisplayRow) -> DisplayStatus | None:
    """Batch/list fallback: DB, latest transition and open-turn marker, never reads a checkpoint per row."""
    waiting = None
    if not row.open_turn and row.final_state is None:
        if row.pending_review or row.last_event in ("review_requested", "review_manual"):
            waiting = "risk_review"
        elif row.pending_approval:
            waiting = "approval"
        elif row.last_status == "S_CLARIFYING":
            waiting = "clarify"
        elif row.last_status == "S_CONFIRMING":
            waiting = "reply" if row.is_parent else "confirm"
    return display_status(
        final_state=row.final_state, close_reason=row.close_reason, exit_code=row.exit_code,
        settled=not row.open_turn, waiting=waiting, handling_stage=row.handling_stage,
        handling_result=row.handling_result, consent_stop=row.consent_stop,
        requester_confirmation=row.last_event == "requester_confirmation_asked",
    )


DONE = frozenset({"resolved", "auto_closed", "it_completed"})


def family_status(
    root: DisplayStatus | None, children: Sequence[DisplayStatus | None], *,
    final: bool, own_handling: bool = False, escalated_parent: bool = False,
) -> DisplayStatus | None:
    """Parent summary stays honest when there are mixed child outcomes."""
    if not children or root == "reply":
        return root
    if root == "processing" and final:
        return root
    if final:
        if own_handling:
            return root  # an independent parent incident cannot be declared done by child completion
        if "it_processing" in children:
            return "it_processing"
        if "it_waiting" in children:
            return "it_waiting"
        # A normal historical escalated parent has no escalation row of its own.
        # Its children determine the business result; unknown children prevent success.
        if escalated_parent and root is None:
            if all(c in DONE for c in children):
                return "it_completed"
            if any(c is None for c in children):
                return None
            return "it_closed" if any(c == "it_closed" for c in children) else "mixed"
        return root if all(c in DONE for c in children) else "mixed"
    if root != "processing":
        return root
    if any(c in {"processing", "clarification", "requester_confirmation", "result_confirmation", "reply"} for c in children):
        return root
    if "risk_review" in children:
        return "risk_review"
    if "approval" in children:
        return "approval"
    return root
