"""Requester consent is an additional AUTO-write invariant, never policy authority."""
from collections.abc import Mapping
from typing import Any

from app.core.hashing import hash_action
from app.domain.action import Action
from app.domain.requester_choice import read_action_consent
from app.executor.plans import READ_ONLY_ACTIONS
from app.risk.models import RiskContext, RuleVerdict
from app.settings import policy_sha256


def consent_required(state: Mapping[str, Any], action: Action, *, enabled: bool) -> bool:
    # A receipt already opened remains mandatory even if a flag is switched off later.
    return state.get("action_consent") is not None or (
        action.type not in READ_ONLY_ACTIONS and (enabled or state.get("requester_confirm_required") is True)
    )


def consent_matches(state: Mapping[str, Any], action: Action, ctx: RiskContext, verdict: RuleVerdict | None) -> bool:
    receipt = read_action_consent(state.get("action_consent"))
    return (
        receipt is not None and verdict is not None and verdict.matched and verdict.decision == "allow"
        and receipt.matches(
            ticket_id=state["ticket_id"], requester_id=ctx.requester.user_id, action_hash=hash_action(action),
            policy_hash=policy_sha256(), rule_id=verdict.rule_id, within_business_hours=ctx.within_business_hours,
            target_is_other=ctx.target_is_other, now=ctx.now,
        )
    )
