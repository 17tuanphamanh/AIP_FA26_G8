"""Kiểm tĩnh graph — P1 mục 5, 5.1.1 (D-29), mục 11 dòng 3 + "Mọi goto trong graph/nodes/ qua
is_allowed"; cổng 2 "mọi trạng thái ra của mỗi node có đích định tuyến".

Quét AST mọi `goto(state, S_X, next_node=…)` trong graph/nodes/: đích phải thuộc ROUTES của node; trạng
thái vào của node suy từ các goto khác trỏ tới nó; mọi cặp (vào → ra) phải qua `is_allowed`.
"""

import ast
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import app.graph.nodes
import pytest
from app.core.hashing import hash_action
from app.domain import states
from app.domain.requester_choice import ActionConsent, NeedChoice
from app.domain.states import S_NEW, forbidden_rule, is_allowed
from app.graph.routing import (
    AUDIT,
    ENTRY,
    REVIEW_WAIT_NODES,
    RISK_REVIEW_NODE,
    WAIT_NODES,
    routes_for,
)
from langgraph.graph import END
from tests.fakes.graph import GraphHarness

ALL_ROUTES = routes_for(risk_review=True)
NODES_DIR = Path(app.graph.nodes.__file__).parent
PARENT_NODES = {"parent_wait", "parent_reply_wait"}  # quy tắc 3 (D-31): chỉ ticket cha
D20 = (states.S_CLARIFYING, states.S_DIAGNOSING)


def _const_targets(node: ast.expr) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _const_targets(node.body) | _const_targets(node.orelse)
    raise AssertionError(f"next_node phải là hằng chuỗi (dòng {node.lineno})")


def _node_functions(tree: ast.AST) -> list[tuple[str, ast.AST]]:
    """(tên node, hàm) — hàm node VÀ mọi hàm phụ khai báo cùng `make()` (vd `_block`/`_pass` của B2, 3e): goto
    trong hàm phụ cũng phải qua kiểm tĩnh, không được lọt vì nằm ngoài thân hàm node."""
    out: list[tuple[str, ast.AST]] = []
    for make in ast.walk(tree):
        if not (isinstance(make, ast.FunctionDef) and make.name == "make"):
            continue
        inner = [f for f in make.body if isinstance(f, ast.AsyncFunctionDef)]
        names = [f.name for f in inner if f.name in ALL_ROUTES]
        if names:
            assert len(names) == 1, f"make() có nhiều node: {names}"
            out += [(names[0], f) for f in inner]
    return out


def collect_gotos() -> dict[str, list[tuple[str, set[str], str, str]]]:
    """node → [(to_status, next_nodes, step, event)] cho mọi lời gọi goto trong graph/nodes/."""
    found: dict[str, list[tuple[str, set[str], str, str]]] = defaultdict(list)
    for path in sorted(NODES_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node_name, fn in _node_functions(tree):
            for call in ast.walk(fn):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                        and call.func.id == "goto"):  # fmt: skip
                    continue
                to = call.args[1]
                assert isinstance(to, ast.Name) and to.id.startswith("S_"), f"{path.name}:{call.lineno}"
                kw = {k.arg: k.value for k in call.keywords}
                event = kw["event"]
                event_s = event.value if isinstance(event, ast.Constant) else "<expr>"
                step = kw["step"]
                assert isinstance(step, ast.Constant)
                found[node_name].append(
                    (getattr(states, to.id), _const_targets(kw["next_node"]), cast(str, step.value), cast(str, event_s))
                )
    return found


GOTOS = collect_gotos()


def entry_states() -> dict[str, set[str]]:
    entries: dict[str, set[str]] = defaultdict(set)
    entries[ENTRY].add(S_NEW)
    for calls in GOTOS.values():
        for to, targets, _, _ in calls:
            for t in targets:
                entries[t].add(to)
    return entries


def requester_stop(stop: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(state đang chờ xác nhận, `fields` hợp lệ mà `clarify_wait` ghi) khi người gửi hủy / để hết hạn."""
    receipt = ActionConsent.open(
        ticket_id="t1", requester_id="nv001", turn_id="turn", expires_at=datetime.now(UTC) + timedelta(hours=24),
        action_hash="b" * 64, policy_hash="a" * 64, rule_id="R20", within_business_hours=True, target_is_other=False,
    )
    closed = receipt.model_copy(update={"selected": "cancelled"}) if stop == "cancelled" else receipt
    return ({"action_consent": receipt.model_dump(mode="json")},
            {"action_consent": closed.model_dump(mode="json"), "consent_stop": stop})  # fmt: skip


STOP = {"step": "B11", "event": "requester_confirmation_closed"}


@pytest.mark.parametrize("stop", ["cancelled", "expired"])
def test_requester_stop_needs_the_exact_receipt(stop: str) -> None:
    before, good = requester_stop(stop)
    frm, to = states.S_CLARIFYING, states.S_REJECTED
    states.check_transition(before, frm, to, step=STOP["step"], event=STOP["event"], fields=good)
    other = "expired" if stop == "cancelled" else "cancelled"
    changed = {**good["action_consent"], "nonce": "0" * 12}
    confirmed = {**good["action_consent"], "selected": "confirmed"}
    refused: list[tuple[dict[str, Any], dict[str, Any], dict[str, str]]] = [
        ({}, good, STOP),  # không có phiếu xác nhận đang mở
        (before, {}, STOP),
        (before, {**good, "consent_stop": other}, STOP),
        (before, {**good, "consent_stop": "invalid"}, STOP),
        (before, {**good, "consent_stop": None}, STOP),
        (before, {**good, "action_consent": changed}, STOP),
        (before, {**good, "action_consent": confirmed}, STOP),
        ({"action_consent": confirmed}, good, STOP),  # đã xác nhận rồi thì không đóng bằng đường này
        (before, good, {**STOP, "step": "B12"}),
        (before, good, {**STOP, "event": "rejected"}),
    ]
    for state, fields, where in refused:
        with pytest.raises(states.IllegalTransition):
            states.check_transition(state, frm, to, step=where["step"], event=where["event"], fields=fields)


def test_every_node_except_audit_has_gotos() -> None:
    assert set(GOTOS) == set(ALL_ROUTES) - {AUDIT}


def test_every_goto_target_is_in_routes_of_its_node() -> None:
    for node, calls in GOTOS.items():
        for _, targets, _, _ in calls:
            assert targets <= ALL_ROUTES[node], (node, targets - ALL_ROUTES[node])


def test_every_entry_to_exit_pair_passes_is_allowed() -> None:
    entries = entry_states()
    needs_flag: set[tuple[str, str]] = set()
    for node, calls in GOTOS.items():
        assert entries[node], f"{node} không có đường vào"
        view = {"is_parent": node in PARENT_NODES}
        for frm in entries[node]:
            for to, _, step, event in calls:
                assert forbidden_rule(view, frm, to, step=step, event=event) is None or (
                    frm, to) in {(states.S_PENDING_APPROVAL, states.S_EXECUTING)}, (node, frm, to)
                if event in {"strict_fact_read_requested", "strict_fact_read_deferred"}:
                    initial = event == "strict_fact_read_requested"
                    assert node == ("b10_route" if initial else "b11_slots")
                    read_before = {**view, "strict_transaction_required": True,
                              "strict_fact_read_phase": None if initial else "pending"}
                    read_fields = {"strict_fact_read_phase": "pending" if initial else "checked"}
                    if frm == to == states.S_RETRIEVING:
                        states.check_transition(read_before, frm, to, step=step, event=event, fields=read_fields)
                        with pytest.raises(states.IllegalTransition):
                            states.check_transition(read_before, frm, to, step=step, event=event)
                        with pytest.raises(states.IllegalTransition):
                            states.check_transition({**read_before, "intended_action": {}}, frm, to, step=step, event=event, fields=read_fields)
                    else:
                        with pytest.raises(states.IllegalTransition):
                            states.check_transition(read_before, frm, to, step=step, event=event, fields=read_fields)
                    continue
                if is_allowed(view, frm, to):
                    continue
                if (frm, to) in states.DENY_ONLY:  # D-104 R3A: chỉ B12, chỉ khi luật cấm quyết định
                    assert node == "b12_assess"
                    assert is_allowed({**view, "risk": {"decided_by": "rule", "policy_decision": "deny"}}, frm, to)
                    continue
                if (frm, to, step, event) == (states.S_CLARIFYING, states.S_RETRIEVING, "B11", "need_choice_selected"):
                    assert node == "clarify_wait"
                    pending = NeedChoice.open("t1", "nv001", "turn", datetime.now(UTC) + timedelta(hours=24))
                    states.check_transition(
                        {**view, "need_choice": pending.model_dump(mode="json")}, frm, to, step=step, event=event,
                        fields={"need_choice": pending.model_copy(update={"selected": "info"}).model_dump(mode="json")},
                    )
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition(view, frm, to, step=step, event=event)
                    continue
                if (frm, to, step, event) == (states.S_ASSESSING, states.S_CLARIFYING, "B12", "requester_confirmation_asked"):
                    assert node == "b12_assess"
                    action = {"type": "renew_vpn_cert"}
                    receipt = ActionConsent.open(
                        ticket_id="t1", requester_id="nv001", turn_id="turn", expires_at=datetime.now(UTC) + timedelta(hours=24),
                        action_hash=hash_action(action), policy_hash="a"*64, rule_id="R20",
                        within_business_hours=True, target_is_other=False,
                    )
                    before: dict[str, Any] = {**view, "ticket_id": "t1", "requester_context": {"user_id": "nv001"}, "intended_action": action}
                    fields: dict[str, Any] = {"action_consent": receipt.model_dump(mode="json"),
                              "risk": {"decided_by": "rule", "policy_decision": "allow", "route": "AUTO", "matched_rule_id": "R20"}}
                    states.check_transition(before, frm, to, step=step, event=event, fields=fields)
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition(before, frm, to, step=step, event=event)
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition(before, frm, to, step=step, event=event,
                                                fields={**fields, "risk": {"decided_by": "llm", "policy_decision": "allow"}})
                    continue
                if (frm, to, step, event) == (states.S_CLARIFYING, states.S_CONFIRMING, "B11", "strict_unlock_not_needed"):
                    assert node == "b11_slots"
                    fields = {"strict_transaction_required": True, "intent": "account", "slots": {"action": "unlock_account", "account_type": "ad"},
                              "requester_context": {"user_id": "nv001"}, "facts": {"target_account_locked": False}, "need_type": "info",
                              "intended_action": None, "action_consent": None}
                    states.check_transition(view, frm, to, step=step, event=event, fields=fields)
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition(view, frm, to, step=step, event=event, fields={**fields, "facts": {"target_account_locked": True}})
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition(view, frm, to, step=step, event=event)
                    continue
                if (frm, to, step, event) == (states.S_CLARIFYING, states.S_REJECTED, "B11", "requester_confirmation_closed"):
                    assert node == "clarify_wait"  # chi tiết từng ca: `test_requester_stop_needs_the_exact_receipt`
                    before, good = requester_stop("cancelled")
                    states.check_transition({**view, **before}, frm, to, step=step, event=event, fields=good)
                    with pytest.raises(states.IllegalTransition):
                        states.check_transition({**view, **before}, frm, to, step=step, event=event)
                    continue
                assert is_allowed(view, frm, to, rediagnose_on_new_slot=True), (node, frm, to)
                needs_flag.add((frm, to))
    assert needs_flag <= {D20}  # chỉ đích D-20 cần cờ REDIAGNOSE_ON_NEW_SLOT


@pytest.mark.parametrize("risk_review", [False, True])
def test_every_node_reaches_audit_and_is_reachable_from_entry(risk_review: bool) -> None:
    routes = routes_for(risk_review=risk_review)
    assert (RISK_REVIEW_NODE in routes) == risk_review
    assert (RISK_REVIEW_NODE in routes["b12_assess"]) == risk_review
    for node in routes:
        if node != AUDIT:
            assert node in GOTOS
            for status, targets, step, event in GOTOS[node]:
                if node == "b12_assess" and RISK_REVIEW_NODE in targets:
                    assert targets == {RISK_REVIEW_NODE}
                    assert (status, step, event) == (states.S_ASSESSING, "B14", "review_requested")
                    assert (targets <= routes[node]) == risk_review
                else:
                    assert targets <= routes[node]
    assert all(AUDIT in targets for name, targets in routes.items() if name != AUDIT)
    assert routes[AUDIT] == {END}
    seen, todo = {ENTRY}, [ENTRY]
    while todo:
        for nxt in routes.get(todo.pop(), ()):
            if nxt != END and nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    assert seen == set(routes)


def test_wait_nodes_are_routed_nodes() -> None:
    assert set(WAIT_NODES) <= set(routes_for())
    assert set(REVIEW_WAIT_NODES) <= set(ALL_ROUTES)


@pytest.mark.parametrize(
    ("risk_review", "name"),
    [(flag, name) for flag in (False, True) for name in sorted(routes_for(risk_review=flag))],
)
def test_every_compiled_node_is_traced_then_boundary(risk_review: bool, name: str) -> None:
    graph = GraphHarness(risk_review=risk_review).runner.graph
    outer = cast(Any, graph.builder.nodes[name]).runnable.afunc  # RunnableCallable.afunc (kiểu công khai là union)
    assert outer.__dict__.get("traced"), name  # traced(...) ngoài cùng
    inner = outer.__wrapped__
    assert inner.__dict__.get("error_boundary") and not inner.__dict__.get("traced"), name
    assert inner.__wrapped__.__name__ == name
