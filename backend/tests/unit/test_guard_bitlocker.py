"""Credential safety: narrow, explicitly labelled BitLocker recovery key in the existing rule 4.

Every numeric value here is synthetic; no provider, real user data or remote write.
"""

from pathlib import Path

import pytest
from app.guard.output import OutputGuard
from app.guard.patterns import PRIVACY_FILE, PRIVACY_RULE_ORDER, load_privacy_patterns
from app.guard.privacy import NOTICE_SECRET, RegexPrivacyGuard
from tests.fakes.desk import desk_env

CONFIG = Path(__file__).resolve().parents[3] / "config"
MASK = "[BÍ_MẬT_ĐÃ_ẨN]"


def _synthetic_key(groups: int = 8) -> str:
    return "-".join(["111111"] * groups)


@pytest.fixture(scope="module")
def guards() -> tuple[RegexPrivacyGuard, OutputGuard]:
    patterns = load_privacy_patterns(CONFIG / PRIVACY_FILE)
    assert tuple(rule.id for rule in patterns.rules) == PRIVACY_RULE_ORDER
    return RegexPrivacyGuard(patterns, ()), OutputGuard.from_config(CONFIG, ())


@pytest.mark.parametrize("label", [
    "BitLocker recovery key: ", "Recovery key BitLocker = ", "mã khôi phục BitLocker là ",
    "KHÓA KHÔI PHỤC BITLOCKER\n", "khoa khoi phuc BitLocker ",
])  # fmt: skip
@pytest.mark.parametrize("suffix", ["", ", giữ kín", "\nMã tham chiếu 123456", " (x)"])
def test_explicit_exact_key_redacted_and_output_blocked(
    guards: tuple[RegexPrivacyGuard, OutputGuard], label: str, suffix: str
) -> None:
    privacy, output = guards
    key = _synthetic_key()
    text = f"{label}{key}{suffix}"
    result = privacy.redact_text(text)
    assert result.text == f"{label}{MASK}{suffix}"
    assert result.secrets_found == 1 and not result.pii_found
    assert result.pii_map_id is None and result.notices == [NOTICE_SECRET]
    assert output.violation(text) == "secret"


@pytest.mark.parametrize(
    ("opening", "closing"),
    [('"', '"'), ("`", "`"), ("```\n", "\n```"), ("(", ")"), ("[", "]")],
)
def test_labeled_key_wrapped_in_punctuation(
    guards: tuple[RegexPrivacyGuard, OutputGuard], opening: str, closing: str
) -> None:
    privacy, output = guards
    text = f"BitLocker recovery key: {opening}{_synthetic_key()}{closing}"
    result = privacy.redact_text(text)
    assert result.text == f"BitLocker recovery key: {opening}{MASK}{closing}"
    assert result.secrets_found == 1
    assert output.violation(text) == "secret"


@pytest.mark.parametrize("template", [
    "Mã khôi phục BitLocker của em là {value}",
    "Khóa khôi phục BitLocker của tôi: {value}",
    "khoa khoi phuc bitlocker cua minh la {value}",
    "**BitLocker recovery key:** {value}",
    "**BitLocker recovery key**: {value}",
    "BitLocker recovery key: **{value}**",
    "__Mã khôi phục BitLocker__ = __{value}__",
    "1. BitLocker recovery key:\n2. {value}",
    "1. **BitLocker recovery key:**\n2. **{value}**",
])  # fmt: skip
def test_explicit_label_format_variants(
    guards: tuple[RegexPrivacyGuard, OutputGuard], template: str
) -> None:
    privacy, output = guards
    raw = template.format(value=_synthetic_key())
    result = privacy.redact_text(raw)
    assert result.text == template.format(value=MASK)
    assert result.secrets_found == 1 and result.notices == [NOTICE_SECRET]
    assert result.pii_map_id is None and not result.pii_found
    assert output.violation(raw) == "secret"


@pytest.mark.parametrize("template", [
    "2. {value}",
    "BitLocker recovery key in folder: {value}",
    "BitLocker recovery key:\n2. thông tin\n3. {value}",
    "**BitLocker recovery key:** {value}-111111",
])  # fmt: skip
def test_format_extension_does_not_match_arbitrary_numbers(
    guards: tuple[RegexPrivacyGuard, OutputGuard], template: str
) -> None:
    privacy, output = guards
    raw = template.format(value=_synthetic_key())
    assert privacy.redact_text(raw).secrets_found == 0
    assert output.violation(raw) is None


@pytest.mark.parametrize(
    "variant",
    [
        "7_groups",
        "9_groups",
        "short_group",
        "long_group",
        "trailing_letter",
        "trailing_dash",
        "unlabelled",
    ],
)
def test_no_new_secret_for_other_numeric_shapes(
    guards: tuple[RegexPrivacyGuard, OutputGuard], variant: str
) -> None:
    privacy, output = guards
    key = _synthetic_key()
    value = {
        "7_groups": _synthetic_key(7),
        "9_groups": _synthetic_key(9),
        "short_group": key[:-1],
        "long_group": key + "1",
        "trailing_letter": key + "x",
        "trailing_dash": key + "-",
        "unlabelled": key,
    }[variant]
    text = value if variant == "unlabelled" else f"BitLocker recovery key: {value}"
    assert privacy.redact_text(text).secrets_found == 0
    assert output.violation(text) is None


def test_conceptual_instruction_without_value_stays_safe(
    guards: tuple[RegexPrivacyGuard, OutputGuard],
) -> None:
    privacy, output = guards
    text = "BitLocker recovery key có 48 chữ số; không gửi khóa này qua chat."
    assert privacy.redact_text(text).text == text
    assert output.violation(text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [
    "BitLocker recovery key: {value}",
    "Mã khôi phục BitLocker của em là {value}",
    "1. **BitLocker recovery key:**\n2. **{value}**",
])  # fmt: skip
async def test_ticket_api_redacts_before_storage_and_audit(
    guards: tuple[RegexPrivacyGuard, OutputGuard],
    template: str,
) -> None:
    privacy, _ = guards
    key = _synthetic_key()
    async with desk_env(guard=privacy) as env:
        an = await env.token("an.nv")
        response = await env.client.post(
            "/api/tickets", json={"text": template.format(value=key)}, headers=an
        )
        await env.drain()
        assert response.status_code == 202 and response.json()["notices"] == [
            NOTICE_SECRET
        ]
        ticket = response.json()["ticket_id"]
        assert env.h.tickets.rows[ticket]["redacted_request"] == template.format(
            value=MASK
        )
        assert env.h.tickets.security_events == [{
            "event_type": "privacy_secret_redacted", "ticket_id": ticket, "user_id": "nv001", "detail": {"count": 1},
        }]  # fmt: skip
        assert key not in response.text + repr(env.h.saver.storage) + repr(
            env.h.saver.blobs
        ) + repr(env.h.audit.rows)
