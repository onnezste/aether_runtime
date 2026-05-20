"""Policy Guard tests."""
from __future__ import annotations

import pytest

from aether.kernel.policy_guard import (
    ActionContext,
    ActionValidator,
    DANGEROUS_KEYWORDS,
    scrub_credentials,
)
from aether.kernel.types import Verdict


def test_safe_default() -> None:
    v = ActionValidator()
    result = v.check({"type": "click", "coords": [10, 20]}, ActionContext())
    assert result.verdict == Verdict.SAFE


def test_password_field_input_blocked() -> None:
    v = ActionValidator()
    result = v.check(
        {"type": "input", "text": "anything"},
        ActionContext(focus_field_is_password=True),
    )
    assert result.verdict == Verdict.BLOCKED


def test_dangerous_keyword_requires_confirmation() -> None:
    v = ActionValidator()
    for kw in DANGEROUS_KEYWORDS:
        result = v.check({"type": "action", "verb": kw}, ActionContext())
        assert result.verdict == Verdict.REQUIRES_CONFIRMATION, kw


def test_sensitive_page_type_requires_confirmation() -> None:
    v = ActionValidator()
    result = v.check(
        {"type": "click"},
        ActionContext(page_type="banking"),
    )
    assert result.verdict == Verdict.REQUIRES_CONFIRMATION


def test_app_whitelist_blocks_unlisted() -> None:
    v = ActionValidator()
    result = v.check(
        {"type": "click"},
        ActionContext(app="Photoshop", allowed_apps=("Chrome", "Firefox")),
    )
    assert result.verdict == Verdict.BLOCKED


def test_app_whitelist_allows_listed() -> None:
    v = ActionValidator()
    result = v.check(
        {"type": "click"},
        ActionContext(app="Chrome", allowed_apps=("Chrome", "Firefox")),
    )
    assert result.verdict == Verdict.SAFE


def test_first_time_triggers_shadow_mode() -> None:
    v = ActionValidator()
    result = v.check({"type": "click"}, ActionContext(first_time=True))
    assert result.verdict == Verdict.REQUIRES_CONFIRMATION


def test_scrub_credentials_redacts_api_key() -> None:
    text = "use sk-abcdef1234567890123456 for auth"
    out = scrub_credentials(text)
    assert "sk-abcdef" not in out
    assert "[REDACTED]" in out


def test_scrub_credentials_redacts_bearer() -> None:
    text = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz"
    out = scrub_credentials(text)
    assert "abcdefghij" not in out


def test_scrub_credentials_redacts_credit_card_number() -> None:
    text = "card 4111111111111111 expires soon"
    out = scrub_credentials(text)
    assert "4111111111111111" not in out
