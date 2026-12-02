import pytest
from pydantic import ValidationError

from app.api_v1.cps_review import (
    CPSReviewRequest,
    _positive_publisher_config_version,
    cps_retry_snapshot_ready,
    cps_manual_review_next_status,
)


@pytest.mark.parametrize(
    "outcome",
    ["confirmed_delivered", "confirmed_not_delivered", "inconclusive"],
)
def test_cps_review_request_accepts_explicit_review_outcomes(outcome):
    request = CPSReviewRequest(
        outcome=outcome,
        reason="已核对下游请求日志",
        evidence_reference="ticket-2026-1202",
    )
    assert request.outcome == outcome


def test_cps_review_request_rejects_implicit_or_unknown_outcome():
    with pytest.raises(ValidationError):
        CPSReviewRequest(
            outcome="retry",
            reason="强制重试",
            evidence_reference="ticket-2026-1202",
        )


def test_cps_review_request_requires_a_reason_and_evidence():
    with pytest.raises(ValidationError):
        CPSReviewRequest(
            outcome="inconclusive",
            reason="短",
            evidence_reference="ticket-2026-1202",
        )
    with pytest.raises(ValidationError):
        CPSReviewRequest(
            outcome="confirmed_delivered",
            reason="确认下游已接收",
        )


def test_cps_manual_review_only_marks_explicitly_delivered_as_sent():
    assert cps_manual_review_next_status("unknown", "confirmed_delivered") == "sent"
    assert cps_manual_review_next_status("unknown", "confirmed_not_delivered") == "unknown"
    assert cps_manual_review_next_status("unknown", "inconclusive") == "unknown"


def test_cps_manual_review_rejects_already_resolved_decisions():
    with pytest.raises(ValueError):
        cps_manual_review_next_status("sent", "confirmed_delivered")
    with pytest.raises(ValueError):
        cps_manual_review_next_status("failed", "confirmed_not_delivered")


@pytest.mark.parametrize("value, expected", [
    (1, 1),
    ("2", 2),
    (0, None),
    (-1, None),
    ("", None),
    ("not-a-version", None),
    ("1.5", None),
    (1.5, None),
    (1.0, None),
    (" 1 ", None),
    (None, None),
    (True, None),
    (False, None),
])
def test_publisher_config_version_parser_fails_closed(value, expected):
    assert _positive_publisher_config_version(
        {"publisher_target_config_version": value}
    ) == expected


def test_publisher_config_version_parser_rejects_missing_value():
    assert _positive_publisher_config_version({}) is None


@pytest.mark.parametrize(
    "encrypted,key_version,rule_snapshot,expected",
    [
        ("ciphertext", "v1", '{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":1}', True),
        (None, "v1", '{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":1}', False),
        ("ciphertext", None, '{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":1}', False),
        ("ciphertext", "v1", "not-json", False),
        ("ciphertext", "v1", "[]", False),
        ("ciphertext", "v1", '{"publisher_target_fingerprint":"' + ("z" * 64) + '","publisher_target_config_version":1}', False),
        ("ciphertext", "v1", '{"publisher_target_fingerprint":"' + ("a" * 63) + '","publisher_target_config_version":1}', False),
        ("ciphertext", "v1", '{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":0}', False),
        ("ciphertext", "v1", '{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":true}', False),
    ],
)
def test_cps_retry_snapshot_readiness_fails_closed(encrypted, key_version, rule_snapshot, expected):
    assert cps_retry_snapshot_ready(encrypted, key_version, rule_snapshot) is expected
