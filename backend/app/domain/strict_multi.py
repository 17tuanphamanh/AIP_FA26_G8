"""One authenticated selection from two complete, independently proven self-actions.

No child graph is created. Selection is not consent: the exact chosen redacted
segment is screened and classified again, then the normal Strict transaction
preview/confirmation applies. The original redacted request remains in evidence.
"""
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from app.core.hashing import sha256_key
from app.domain.direct_action import DirectIntent, parse_direct_action
from app.domain.requester_choice import NeedChoice
from app.domain.slots import IntentSlots, sanitize_slots
from app.domain.target import target_check

_SEPARATOR = re.compile(r"\s+và\s+", re.IGNORECASE)
type OptionNumber = Literal[1, 2]


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _source_hash(text: str) -> str:
    return sha256_key("strict_multi_source", text)


class StrictMultiOption(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    segment: str = Field(min_length=1, max_length=220)
    intent: str
    action: str
    fields: tuple[tuple[str, str], ...]

    @model_validator(mode="after")
    def exact_proof(self) -> "StrictMultiOption":
        proof = parse_direct_action(self.segment)
        if proof != DirectIntent(self.intent, self.action, self.fields):
            raise ValueError("not an exact direct action")
        return self


def _parts(source: str) -> tuple[str, str] | None:
    if len(source) > 440:
        return None
    segments = tuple(part.strip() for part in _SEPARATOR.split(source))
    if len(segments) != 2 or any(not part for part in segments) or _normalized(segments[0]) == _normalized(segments[1]):
        return None
    return segments[0], segments[1]


class StrictMultiChoice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    requester_id: str
    nonce: str = Field(pattern=r"^[0-9a-f]{12}$")
    expires_at: AwareDatetime
    original_request: str = Field(min_length=1, max_length=440)
    source_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    options: tuple[StrictMultiOption, StrictMultiOption]
    selected: OptionNumber | None = None

    @model_validator(mode="after")
    def original_evidence(self) -> "StrictMultiChoice":
        if (_source_hash(self.original_request) != self.source_hash
                or _parts(self.original_request) != tuple(option.segment for option in self.options)):
            raise ValueError("multi source changed")
        return self

    @classmethod
    def open(cls, ticket_id: str, requester_id: str, turn_id: str, expires_at: datetime,
             source: str, options: tuple[StrictMultiOption, StrictMultiOption]) -> "StrictMultiChoice":
        digest = _source_hash(source)
        nonce = NeedChoice.open(ticket_id, requester_id, f"{turn_id}:strict_multi:{digest}", expires_at).nonce
        return cls(ticket_id=ticket_id, requester_id=requester_id, nonce=nonce, expires_at=expires_at,
                   original_request=source, source_hash=digest, options=options)

    def prompt(self) -> str:
        return (
            "Bạn gửi hai việc. Chỉ chọn một việc cho yêu cầu này; việc còn lại cần tạo yêu cầu mới. "
            "Chưa thực hiện thao tác nào.\n"
            f"1. {self.options[0].segment}\n2. {self.options[1].segment}\n"
            f"Chọn: CHỌN 1 {self.nonce} | CHỌN 2 {self.nonce}"
        )

    def choose(self, text: str, *, ticket_id: str, actor_id: object, source: str, now: datetime) -> OptionNumber | None:
        if (self.selected is not None or self.ticket_id != ticket_id or self.requester_id != actor_id
                or now >= self.expires_at or self.original_request != source or _source_hash(source) != self.source_hash):
            return None
        choices: dict[str, OptionNumber] = {f"chọn 1 {self.nonce}": 1, f"chọn 2 {self.nonce}": 2}
        return choices.get(unicodedata.normalize("NFC", text).strip().casefold())

    def selected_option(self) -> StrictMultiOption | None:
        return self.options[self.selected - 1] if self.selected is not None else None

    def selected_matches(self, *, ticket_id: str, requester_id: str, source: str, now: datetime) -> bool:
        option = self.selected_option()
        return bool(option is not None and self.ticket_id == ticket_id and self.requester_id == requester_id
                    and now < self.expires_at and source == option.segment)


def read_strict_multi_choice(raw: object) -> StrictMultiChoice | None:
    try:
        return StrictMultiChoice.model_validate(raw)
    except ValidationError:
        return None


def _span_agrees(option: StrictMultiOption, span: str) -> bool:
    # The model may omit a polite prefix/suffix, but cannot omit a field:
    # both the source segment and the literal subspan must independently parse
    # as the same complete action and field tuple.
    full, literal = _normalized(option.segment), _normalized(span)
    return bool(literal and re.search(rf"(?<!\w){re.escape(literal)}(?!\w)", full)
                and parse_direct_action(span) == DirectIntent(option.intent, option.action, option.fields))


def option_agrees(option: StrictMultiOption, classification: Mapping[str, Any], *, spec: IntentSlots,
                  requester: str, prefixes: frozenset[str], threshold: float) -> bool:
    """Independent grammar plus exact complete model span, action and slots."""
    hint = classification.get("action_hint")
    raw = dict(classification.get("slots") or {})
    if (classification.get("type") != option.intent or classification.get("confidence", 0) < threshold
            or not _span_agrees(option, str(classification.get("span") or ""))
            or (hint is not None and raw.get("action") not in (None, hint))):
        return False
    if hint is not None:
        raw["action"] = hint
    clean, dropped = sanitize_slots(spec, raw, text=option.segment, device_prefixes=prefixes)
    expected = {"action": option.action, **dict(option.fields)}
    if dropped or clean.keys() != expected.keys() or any(
        clean[key].casefold() != expected[key].casefold() for key in expected
    ):
        return False
    _, reason = target_check(option.intent, clean, dropped, spec.keys, option.segment, requester,
                             device_prefixes=prefixes)
    return reason is None and clean.get("target_user") in (None, requester)


def multi_options(source: str, classifications: Sequence[Mapping[str, Any]], *, specs: Mapping[str, IntentSlots],
                  requester: str, prefixes: frozenset[str], threshold: float) -> tuple[StrictMultiOption, StrictMultiOption] | None:
    parts = _parts(source)
    if parts is None or len(classifications) != 2 or not requester:
        return None
    options: list[StrictMultiOption] = []
    remaining = list(classifications)
    for segment in parts:
        proof = parse_direct_action(segment)
        if proof is None or proof.intent not in specs:
            return None
        option = StrictMultiOption(segment=segment, intent=proof.intent, action=proof.action, fields=proof.fields)
        matches = [i for i, item in enumerate(remaining)
                   if option_agrees(option, item, spec=specs[proof.intent], requester=requester,
                                    prefixes=prefixes, threshold=threshold)]
        if len(matches) != 1:
            return None
        remaining.pop(matches[0])
        options.append(option)
    return options[0], options[1]
