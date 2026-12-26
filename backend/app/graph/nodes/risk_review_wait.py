"""Node chờ L1 xác minh dữ kiện (D-104, M5 rework R2). Ticket ở nguyên `S_ASSESSING` suốt lúc chờ. Chỉ có trong đồ thị khi
`ENABLE_RISK_REVIEW` bật (`routing.routes_for`). KHÔNG side effect nào trước `interrupt()` — resume chạy lại node từ đầu.

Sau `interrupt()`:
1. Kiểm lại cặp mục → tài nguyên theo hồ sơ trong BẢNG (không tin sự kiện) rồi `resolve`: một UPDATE có điều kiện trên phiên bản, mã băm,
   người đang nhận. Chạy lại cùng sự kiện → `replayed`, đi tiếp như lần đầu.
2. Ghi được → về `b12_assess` để xét lại từ đầu. Node này không đặt `risk`, `approval_result` hay tuyến nào: xác minh không phải duyệt.
3. Hồ sơ đã đổi (quá hạn vừa thả người nhận, Trưởng IT vừa nhận lại, mục vừa hết hạn) → `review_stale`, chờ tiếp ở chính node này.
"""

from datetime import datetime
from typing import Any

from langgraph.types import interrupt

from app.domain.risk_review import (
    ACTIVE_REVIEW_STATUSES,
    ReviewBinding,
    VerifyReview,
    check_bindings,
)
from app.domain.states import S_ASSESSING
from app.graph.context import current_run
from app.graph.fakes import NodeDeps
from app.graph.goto import goto
from app.graph.ports import RiskReviews
from app.graph.tracing import NodeFn


async def _resolve(reviews: RiskReviews, review_id: str, sent: dict[str, Any], at: str) -> bool:
    req = VerifyReview(
        review_id=int(review_id), version=int(sent["version"]), dossier_hash=str(sent["dossier_hash"]),
        verifier_id=str(sent["verifier_id"]), bindings=tuple(ReviewBinding.model_validate(b) for b in sent["bindings"]),
        at=datetime.fromisoformat(at),
    )  # fmt: skip
    row = await reviews.get(req.review_id)
    if row is None:
        return False
    if row.status in ACTIVE_REVIEW_STATUSES:
        # Hạn dùng kiểm trên ĐÚNG phiên bản + mã băm mà `resolve` sẽ so lại trong WHERE; nội dung hồ sơ không đổi sau khi tạo → dòng
        # đổi giữa hai lệnh (thả người, nhận lại) thì `resolve` trả `stale`, không ghi theo lần đọc cũ.
        if (row.version, row.dossier_hash) != (req.version, req.dossier_hash):
            return False
        if check_bindings(row.case, req.bindings, current_run().clock.now()) != "ok":
            return False
    return await reviews.resolve(req) != "stale"


def make(deps: NodeDeps) -> NodeFn:
    async def risk_review_wait(state: Any) -> dict[str, Any]:
        review_id = state.get("risk_review_id")
        ev = interrupt({"wait": "risk_review", "review_id": review_id})
        if review_id is None:  # không có định danh an toàn để lưu, không nhận xác minh
            return await goto(
                state, S_ASSESSING, next_node="risk_review_wait", step="B14", event="review_stale", audit_detail={"manual": True},
            )
        if deps.risk_reviews is None:
            raise RuntimeError("risk_review_wait: thiếu kho hồ sơ hoặc mã hồ sơ")  # bug → E9
        sent = ev["review"]  # `domain.risk_review.verified_payload`
        detail = {"review_id": review_id, **{k: sent[k] for k in ("version", "dossier_hash", "verifier_id")}}
        same_case = str(sent["review_id"]) == str(review_id)
        if not same_case or not await _resolve(deps.risk_reviews, review_id, sent, str(ev["at"])):
            return await goto(
                state, S_ASSESSING, next_node="risk_review_wait", step="B14", event="review_stale", audit_detail=detail,
            )  # fmt: skip
        return await goto(
            state, S_ASSESSING, next_node="b12_assess", step="B14", event="review_verified",
            audit_detail={**detail, "bound_items": len(sent["bindings"])},
        )  # fmt: skip

    return risk_review_wait
