"""Requester consent is an additional write invariant, never policy authority."""
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from app.core.hashing import hash_action
from app.domain.action import Action
from app.domain.requester_choice import (
    DirectActionModeReceipt,
    StrictActionConsent,
    StrictOperation,
    read_action_consent,
)
from app.domain.strict_scope import action_mode_receipt
from app.executor.plans import READ_ONLY_ACTIONS
from app.risk.models import RiskContext, RuleVerdict
from app.settings import policy_sha256
from app.tools.models import PermissionList


def strict_active(state: Mapping[str, Any], *, enabled: bool) -> bool:
    raw = state.get("action_consent")
    return enabled or state.get("strict_transaction_required") is True or (
        isinstance(raw, dict) and "operation" in raw
    )


def consent_required(state: Mapping[str, Any], action: Action, *, enabled: bool) -> bool:
    # A receipt already opened remains mandatory even if a flag is switched off later.
    return state.get("action_consent") is not None or (
        action.type not in READ_ONLY_ACTIONS and (enabled or state.get("requester_confirm_required") is True)
    )


def strict_operation(
    state: Mapping[str, Any], action: Action, ctx: RiskContext, verdict: RuleVerdict | None, *, revision: str
) -> StrictOperation | None:
    """Build from a valid requester-owned ACTION mode and current exact plan."""
    mode = action_mode_receipt(state, ctx.now)
    if (mode is None or mode.selected != "action" or mode.ticket_id != state["ticket_id"]
            or mode.requester_id != ctx.requester.user_id or ctx.now >= mode.expires_at
            or verdict is None or not verdict.matched or verdict.decision not in {"allow", "approval_required"}
            or not verdict.rule_id or action.type in READ_ONLY_ACTIONS
            or (isinstance(mode, DirectActionModeReceipt) and (mode.action_type != action.type or action.requested_for != mode.requester_id))):
        return None
    try:
        return StrictOperation.build(
            ticket_id=state["ticket_id"], requester=ctx.requester, action=action, intent=state["intent"],
            mode_nonce=mode.nonce, revision=revision, policy_hash=policy_sha256(),
            rule_id=verdict.rule_id, policy_decision=verdict.decision,
        )
    except (ValidationError, KeyError, TypeError):
        return None


def consent_matches(state: Mapping[str, Any], action: Action, ctx: RiskContext, verdict: RuleVerdict | None) -> bool:
    receipt = read_action_consent(state.get("action_consent"))
    if isinstance(receipt, StrictActionConsent):
        current = strict_operation(state, action, ctx, verdict, revision=receipt.operation.revision)
        return current == receipt.operation and receipt.matches(
            ticket_id=state["ticket_id"], requester_id=ctx.requester.user_id, action_hash=hash_action(action),
            policy_hash=policy_sha256(), rule_id=verdict.rule_id if verdict else None,
            within_business_hours=ctx.within_business_hours, target_is_other=ctx.target_is_other, now=ctx.now,
        )
    return (
        receipt is not None and verdict is not None and verdict.matched and verdict.decision == "allow"
        and receipt.matches(
            ticket_id=state["ticket_id"], requester_id=ctx.requester.user_id, action_hash=hash_action(action),
            policy_hash=policy_sha256(), rule_id=verdict.rule_id, within_business_hours=ctx.within_business_hours,
            target_is_other=ctx.target_is_other, now=ctx.now,
        )
    )


def strict_consent_matches(state: Mapping[str, Any], action: Action, ctx: RiskContext, verdict: RuleVerdict | None) -> bool:
    """Strict must never accept a legacy receipt, including after flag toggles."""
    return isinstance(read_action_consent(state.get("action_consent")), StrictActionConsent) and consent_matches(
        state, action, ctx, verdict
    )


def strict_access_record_matches(action: Action, results: list[Any], *, selected: Mapping[str, Any] | None = None, now: datetime | None = None) -> bool:
    """Extension targets an exact single ACL, never an aggregate/max of multiple records."""
    if action.type != "extend_permission":
        return True
    permissions = [result.data for result in results if result.tool == "check_current_permissions"]
    if len(permissions) != 1 or not isinstance(permissions[0], PermissionList):
        return False
    matches = [row for row in permissions[0].root if row.path == action.params.get("resource_path")]
    if len(matches) != 1 or matches[0].level != action.facts.get("existing_permission_level"):
        return False
    # A suggested current finite grant must remain exactly the grant that was proposed.
    # Re-run this at B11, approval creation, and execution; never let renewal target drift.
    if selected and selected.get("resource_path") == action.params.get("resource_path"):
        record = matches[0]
        if (now is None or record.status != "active" or record.expires_at is None
                or record.expires_at.tzinfo is None or record.expires_at <= now):
            return False
        if selected.get("acl_level") is not None and record.level != selected.get("acl_level"):
            return False
        if selected.get("acl_expires_at") is not None and record.expires_at.isoformat() != selected.get("acl_expires_at"):
            return False
    return True
