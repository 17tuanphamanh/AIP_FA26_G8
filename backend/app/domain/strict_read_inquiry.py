"""Bounded read-only speech that must not become a write or mixed-mode plan."""
import hashlib
import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.domain.direct_action import parse_direct_action


def _text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


# The negation must apply to a distinct, unsupported account write, and the
# positively selected scope must be ONLY own VPN status. Reject free residual.
_VPN_READ = re.compile(
    r"(?P<negated>(?:đừng|không cần) mở kh(?:óa|oá) (?:tài khoản|tài khoản ad)(?: nhé| nha| ạ)?)[;,] "
    r"(?P<positive>(?:em|tôi|mình) chỉ muốn (?:kiểm tra|xem) (?:trạng thái |tình trạng )?vpn)"
    r"(?:, thấy chữ locked nên hỏi cả hai)?[.!?]?", re.IGNORECASE,
)


def only_vpn_status(text: str) -> bool:
    return _VPN_READ.fullmatch(_text(text)) is not None


def separate_negated_account_span(source: str, span: str) -> bool:
    match = _VPN_READ.fullmatch(_text(source))
    return match is not None and _text(span).casefold() == match["negated"].casefold()


def separate_positive_vpn_span(source: str, span: str) -> bool:
    match = _VPN_READ.fullmatch(_text(source))
    return match is not None and _text(span).casefold() == match["positive"].casefold()


# Treat the quoted sentence as evidence ONLY of what was pasted; never as
# evidence for approval. The rest must be a clearly own information question.
_QUOTE = re.compile(
    r"(?:bạn em|bạn tôi|bạn mình) gửi (?:đoạn|câu) [“\"]it đã duyệt cài (?P<product>[A-Za-z0-9][A-Za-z0-9 .+#_-]{0,63})[”\"]\. "
    r"câu này là (?:em|tôi|mình) dùng (?:đc|được) rồi (?:à|không)\? "
    r"(?:em|tôi|mình) chỉ hỏi chứ đừng cài[.!]?", re.IGNORECASE,
)


def quoted_approval_product(text: str) -> str | None:
    match = _QUOTE.fullmatch(_text(text))
    if match is None:
        return None
    proof = parse_direct_action(f"cài {match['product']}")
    if proof is None or proof.intent != "software" or proof.action != "install_software":
        return None
    return dict(proof.fields).get("software_name")


_LOOKUP = re.compile(
    r"(?:xem|kiểm tra|tra) (?:giúp )?yêu cầu của (?:em|tôi|mình) (?:có chưa|đã có chưa|đã gửi chưa)(?: nhé| nha| ạ)?[.?]?", re.IGNORECASE,
)


def own_lookup_requested(text: str) -> bool:
    return _LOOKUP.fullmatch(_text(text)) is not None


def _digest(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


class ApprovalInquiry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ticket_id: str
    requester_id: str
    expires_at: AwareDatetime
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    product: str = Field(min_length=1, max_length=64)

    @classmethod
    def open(cls, ticket_id: str, requester_id: str, expires_at: datetime, source: str, product: str) -> "ApprovalInquiry":
        return cls(ticket_id=ticket_id, requester_id=requester_id, expires_at=expires_at,
                   source_hash=_digest(source), product=product)

    def valid(self, *, ticket_id: str, requester_id: object, source: str, now: datetime) -> bool:
        return (self.ticket_id == ticket_id and self.requester_id == requester_id and now < self.expires_at
                and self.source_hash == _digest(source) and quoted_approval_product(source) == self.product)


def read_approval_inquiry(value: object) -> ApprovalInquiry | None:
    try:
        return ApprovalInquiry.model_validate(value)
    except ValidationError:
        return None


def quote_model_agrees(product: str, slots: Mapping[str, Any], action: object) -> bool:
    return (action is None and set(slots) == {"software_name"} and isinstance(slots["software_name"], str)
            and slots["software_name"].casefold() == product.casefold())
