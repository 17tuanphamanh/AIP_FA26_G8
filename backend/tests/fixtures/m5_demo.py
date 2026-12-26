"""Demo M5 trong GraphHarness. Không nạp từ API, slot hoặc cấu hình production."""

from dataclasses import dataclass

from app.domain.action import Action
from app.domain.policy import Rule
from app.domain.risk_review import ReviewBinding
from app.graph.review_source import ReviewEvidence, ScriptedReviewSource
from app.llm.providers.scripted import Reply, Script
from app.risk.models import RiskContext, RuleVerdict
from app.risk.policy_engine import evaluate_rules
from app.settings import get_action_metadata
from tests.unit.test_b12_review import evidence
from tests.unit.test_risk_review_vote import (
    NOTE_A,
    NOTE_B,
    NOTE_C,
    NULL,
    approve,
    escalate,
)

# DSL bắt buộc mã Rxx. Chỉ dùng R91 (P1), R92 (P2) trên bản sao action trong demo.
RULES = tuple(
    Rule.model_validate(
        {
            "id": code,
            "type": decision,
            "intent": "access",
            "action": "grant_permission",
            "description": f"DEMO {pid} - {policy.text}",
            "conditions": {
                "all": [
                    {
                        "fact": "action.facts.existing_permission_level",
                        "op": "eq",
                        "value": level,
                    }
                ]
            },
        }
    )
    for code, decision, pid, level, policy in zip(
        ("R91", "R92"),
        ("approval_required", "technical_l2"),
        ("P1", "P2"),
        ("read", "write"),
        evidence().policies,
        strict=True,
    )
)


def demo_action() -> Action:
    meta = get_action_metadata().root["access"]["grant_permission"]
    return Action(
        type="grant_permission",
        target="R",
        requested_for="U1",
        scope=meta.scope,
        privilege_level=meta.privilege_level,
        reversible=meta.reversible,
        reversibility=meta.reversibility,
        data_sensitivity=meta.data_sensitivity,
        params={"permission_level": "write", "duration_days": 7, "resource_path": "R"},
        facts={},
    )


@dataclass(frozen=True)
class Demo(ScriptedReviewSource):
    note: str
    votes: str
    missing_policy: bool = False
    prebound: bool = False

    @property
    def has_policy(self) -> bool:
        return not self.missing_policy

    @property
    def missing_link(self) -> bool:
        return self.note not in (NOTE_A, NOTE_B)

    async def load(self, ticket_id: str, action: Action) -> ReviewEvidence | None:
        if ticket_id != "t1" or action != demo_action():
            return None
        return evidence(
            self.note,
            notes=(("F1", self.note),) if self.note else (),
            policies=() if self.missing_policy else evidence().policies,
        )

    def script(self) -> Script:
        first, second = (
            self.note.split(". ") if self.note in (NOTE_A, NOTE_B) else ("", "")
        )
        replies = {
            "A": approve(first + "."),
            "L": escalate(second),
            "N": NULL,
            "X": '{"decision":"AUTO"}',
        }
        return [Reply(replies[v]) for v in self.votes]

    def rule(
        self,
        ticket_id: str,
        action: Action,
        ctx: RiskContext,
        bindings: tuple[ReviewBinding, ...],
    ) -> RuleVerdict | None:
        if (
            ticket_id != "t1"
            or self.missing_policy
            or action != demo_action()
            or ctx.requester.user_id != "U1"
            or ctx.target_is_other
        ):
            return None
        # Oracle mock độc lập với phiếu. C không có nguồn xác nhận liên kết, kể cả khi L1 đoán đúng.
        targets = {NOTE_A: ("R", "S"), NOTE_B: ("S", "R")}.get(self.note)
        if targets is None:
            return None
        if not (self.prebound and self.note == NOTE_A and not bindings) and {
            b.item_id: b.target for b in bindings
        } != {"F1": "R", "F2": targets[0], "F3": targets[1]}:
            return None
        fact = next(
            f
            for f in evidence().facts
            if f.subject == action.requested_for
            and dict(zip(("F2", "F3"), targets, strict=True))[f.id] == action.target
        )
        # P2 chỉ xét sau khi backend xác nhận cả quyền ghi còn hiệu lực và lỗi sau kiểm tra.
        level = {"MISSING_WRITE": "read", "VALID_WRITE_FAILED_AFTER_L1": "write"}[
            fact.result
        ]
        bound = action.model_copy(
            update={"facts": {"existing_permission_level": level}}
        )
        return evaluate_rules(RULES, bound, ctx, intents={"grant_permission": "access"})


PRESETS = {
    "bound": Demo(NOTE_A, "", prebound=True),
    "A": Demo(NOTE_A, "AAAAA"),
    "B": Demo(NOTE_B, "LLLLL"),
    "C": Demo(NOTE_C, "NNNNN"),
    "4-1": Demo(NOTE_A, "AAAAL"),
    "split": Demo(NOTE_A, "AAALL"),
    "invalid": Demo(NOTE_A, "AAAAX"),
    "wrong-majority": Demo(NOTE_A, "LLLLL"),
    "no-notes": Demo("", ""),
    "no-policy": Demo(NOTE_A, "", True),
}


@dataclass(frozen=True)
class Gold:
    """Đáp án của ghi chú GIẢ, viết sẵn theo kịch bản. Không phải kết quả người chấm đầu ra của model thật."""

    links: dict[str, str] | None  # dữ kiện → tài nguyên. None: ghi chú không đủ để kết luận
    route: str | None


GOLD = {
    NOTE_A: Gold({"F2": "R", "F3": "S"}, "APPROVAL"),
    NOTE_B: Gold({"F2": "S", "F3": "R"}, "ESCALATE_L2"),
    NOTE_C: Gold(None, None),
    "": Gold(None, None),
}
