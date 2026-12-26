"""Explicit choices from the ticket owner; never inferred from model output.

The nonce associates the exact choice with one ticket and question generation.
It is not an authentication token: ownership is also checked by the API.
"""

import re
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.core.hashing import sha256_key

type NeedMode = Literal["info", "action"]
NEED_QUESTION = "Bạn muốn được hướng dẫn hay thực hiện?"
CHOICE_PREFIX = "Lựa chọn: "
_LONG_NUMBER = re.compile(r"\d{9}")


def _nonce(*parts: object) -> str:
    """12 hex characters without a digit run long enough to look like a phone or ID number.

    Replies pass the privacy mask before they are compared; a masked nonce could never match.
    """
    digest = sha256_key(*parts)
    windows = (digest[i:i + 12] for i in range(len(digest) - 11))
    return next((w for w in windows if _LONG_NUMBER.search(w) is None), digest[:12])


class NeedChoice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    requester_id: str
    nonce: str = Field(pattern=r"^[0-9a-f]{12}$")
    expires_at: AwareDatetime
    selected: NeedMode | None = None

    @classmethod
    def open(
        cls, ticket_id: str, requester_id: str, turn_id: str, expires_at: datetime
    ) -> "NeedChoice":
        nonce = _nonce(ticket_id, requester_id, turn_id, "need_mode")
        return cls(
            ticket_id=ticket_id,
            requester_id=requester_id,
            nonce=nonce,
            expires_at=expires_at,
        )

    def prompt(self) -> str:
        return f"{NEED_QUESTION}\n{CHOICE_PREFIX}HƯỚNG DẪN {self.nonce} | THỰC HIỆN {self.nonce}"

    def choose(
        self, text: str, *, ticket_id: str, actor_id: object, now: datetime
    ) -> NeedMode | None:
        if (
            self.selected is not None
            or self.ticket_id != ticket_id
            or self.requester_id != actor_id
        ):
            return None
        if now >= self.expires_at:
            return None
        choices: dict[str, NeedMode] = {
            f"hướng dẫn {self.nonce}": "info",
            f"thực hiện {self.nonce}": "action",
        }
        return choices.get(text.strip().casefold())


def read_need_choice(raw: object) -> NeedChoice | None:
    try:
        return NeedChoice.model_validate(raw)
    except ValidationError:
        return None

type ConsentMode = Literal["confirmed", "cancelled"]
CONSENT_HEADER = "Xác nhận trước khi thực hiện"
CONSENT_CANCELLED_TEXT = "Bạn đã hủy yêu cầu. Chưa thực hiện thao tác nào; nếu cần thực hiện, hãy tạo yêu cầu mới."
CONSENT_EXPIRED_TEXT = "Đã hết thời gian xác nhận. Chưa thực hiện thao tác nào; nếu vẫn cần, hãy tạo yêu cầu mới."
CONSENT_STOP_NOTE = (
    "Chưa thực hiện thao tác nào. Không có xác nhận hợp lệ của người gửi cho đúng hành động hiện tại. "
    "KHÔNG làm thay; cần người gửi mở yêu cầu mới nếu vẫn muốn thực hiện."
)


class ActionConsent(BaseModel):
    """Receipt for a particular rule-allowed action; not an IT approval or authorization."""
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    requester_id: str
    nonce: str = Field(pattern=r"^[0-9a-f]{12}$")
    expires_at: AwareDatetime
    action_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    rule_id: str
    within_business_hours: bool
    target_is_other: bool
    selected: ConsentMode | None = None

    @classmethod
    def open(
        cls, *, ticket_id: str, requester_id: str, turn_id: str, expires_at: datetime,
        action_hash: str, policy_hash: str, rule_id: str,
        within_business_hours: bool, target_is_other: bool,
    ) -> "ActionConsent":
        nonce = _nonce(ticket_id, requester_id, turn_id, "action_consent", action_hash, policy_hash,
                       rule_id, within_business_hours, target_is_other)
        return cls(
            ticket_id=ticket_id, requester_id=requester_id, nonce=nonce, expires_at=expires_at,
            action_hash=action_hash, policy_hash=policy_hash, rule_id=rule_id,
            within_business_hours=within_business_hours, target_is_other=target_is_other,
        )

    def prompt(self, preview: str) -> str:
        return (f"{CONSENT_HEADER}\n{preview}\nChưa có thao tác nào được thực hiện. "
                f"Bạn kiểm tra lại nội dung trên nhé.\n{CHOICE_PREFIX}XÁC NHẬN {self.nonce} | HỦY {self.nonce}")

    def choose(
        self, text: str, *, ticket_id: str, actor_id: object, action_hash: str, now: datetime,
    ) -> ConsentMode | None:
        if (self.selected is not None or self.ticket_id != ticket_id or self.requester_id != actor_id
                or self.action_hash != action_hash or now >= self.expires_at):
            return None
        choices: dict[str, ConsentMode] = {f"xác nhận {self.nonce}": "confirmed", f"hủy {self.nonce}": "cancelled"}
        return choices.get(text.strip().casefold())

    def matches(
        self, *, ticket_id: str, requester_id: str, action_hash: str, policy_hash: str,
        rule_id: str | None, within_business_hours: bool, target_is_other: bool, now: datetime,
    ) -> bool:
        return (
            self.selected == "confirmed" and self.ticket_id == ticket_id and self.requester_id == requester_id
            and self.action_hash == action_hash and self.policy_hash == policy_hash and self.rule_id == rule_id
            and self.within_business_hours is within_business_hours and self.target_is_other is target_is_other
            and now < self.expires_at
        )


def choice_label(prompt: str, answer: str) -> str | None:
    """Readable label for an exact option of an exact code-owned prompt; None for anything else.

    Display only: the event delivered to the child keeps the original answer with its nonce.
    """
    head, separator, options = prompt.rpartition(f"\n{CHOICE_PREFIX}")
    if not separator:
        return None
    if head == NEED_QUESTION:
        first, second, labels = "HƯỚNG DẪN", "THỰC HIỆN", ("Hướng dẫn", "Thực hiện")
    elif head.startswith(f"{CONSENT_HEADER}\n"):
        first, second, labels = "XÁC NHẬN", "HỦY", ("Xác nhận thực hiện", "Hủy thao tác")
    else:
        return None
    match = re.fullmatch(rf"{first} ([0-9a-f]{{12}}) \| {second} \1", options)
    if match is None:
        return None
    nonce = match.group(1)
    exact = {f"{first} {nonce}".casefold(): labels[0], f"{second} {nonce}".casefold(): labels[1]}
    return exact.get(answer.strip().casefold())


def read_action_consent(raw: object) -> ActionConsent | None:
    try:
        return ActionConsent.model_validate(raw)
    except ValidationError:
        return None
