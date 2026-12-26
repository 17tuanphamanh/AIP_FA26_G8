"""Explicit choices from the ticket owner; never inferred from model output.

The nonce associates the exact choice with one ticket and question generation.
It is not an authentication token: ownership is also checked by the API.
"""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.core.hashing import sha256_key

type NeedMode = Literal["info", "action"]
NEED_QUESTION = "Bạn muốn được hướng dẫn hay thực hiện?"
CHOICE_PREFIX = "Lựa chọn: "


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
        nonce = sha256_key(ticket_id, requester_id, turn_id, "need_mode")[:12]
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
