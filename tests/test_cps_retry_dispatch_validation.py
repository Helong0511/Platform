"""CPS 受控补发 dispatch 前置校验测试。"""
from decimal import Decimal
from types import SimpleNamespace

from app.models.models import CPSForwardRetryAudit
from app.services.cps_retry_approval import (
    cps_retry_attempt_matches_decision,
    cps_retry_review_resolution,
)


def _fixtures():
    decision = SimpleNamespace(
        decision="forward",
        forward_status="unknown",
        target_snapshot_ciphertext="ciphertext",
        target_snapshot_key_version="key-v1",
        rule_snapshot='{"publisher_target_fingerprint":"' + ("a" * 64) + '","publisher_target_config_version":7}',
        final_amount=Decimal("12.340000"),
        currency="USD",
    )
    attempt = SimpleNamespace(
        status="approved",
        requested_by_user_id=10,
        approved_by_user_id=11,
        evidence_reference="evidence://ticket/123",
        target_snapshot_ciphertext="ciphertext",
        target_snapshot_key_version="key-v1",
        target_fingerprint="a" * 64,
        publisher_config_version=7,
        final_amount=Decimal("12.340000"),
        currency="usd",
    )
    review = SimpleNamespace(
        outcome="confirmed_not_delivered",
        evidence_reference="evidence://ticket/123",
    )
    return attempt, decision, review


def test_dispatchable_attempt_requires_two_person_approval_and_matching_financial_snapshot():
    attempt, decision, review = _fixtures()
    assert cps_retry_attempt_matches_decision(attempt, decision, review)


def test_dispatchable_attempt_fails_closed_on_same_actor_or_changed_snapshot():
    attempt, decision, review = _fixtures()
    attempt.approved_by_user_id = attempt.requested_by_user_id
    assert not cps_retry_attempt_matches_decision(attempt, decision, review)

    attempt, decision, review = _fixtures()
    attempt.final_amount = Decimal("99")
    assert not cps_retry_attempt_matches_decision(attempt, decision, review)

    attempt, decision, review = _fixtures()
    attempt.target_snapshot_key_version = "key-v2"
    assert not cps_retry_attempt_matches_decision(attempt, decision, review)


def test_dispatchable_attempt_requires_latest_confirmed_not_delivered_evidence():
    attempt, decision, review = _fixtures()
    review.outcome = "inconclusive"
    assert not cps_retry_attempt_matches_decision(attempt, decision, review)

    attempt, decision, review = _fixtures()
    review.evidence_reference = "evidence://ticket/other"
    assert not cps_retry_attempt_matches_decision(attempt, decision, review)



def test_manual_review_resolves_retry_attempt_and_outbox_without_requeue():
    assert cps_retry_review_resolution(
        "unknown", "confirmed_delivered", dispatch_count=1
    ) == ("sent", "sent")
    assert cps_retry_review_resolution(
        "unknown", "confirmed_delivered", dispatch_count=0
    ) == ("rejected", "failed")
    assert cps_retry_review_resolution("approved", "confirmed_delivered") == ("rejected", "failed")
    assert cps_retry_review_resolution("awaiting_approval", "confirmed_not_delivered") == ("failed", "failed")
    assert cps_retry_review_resolution("unknown", "confirmed_not_delivered") == ("failed", "failed")
    assert cps_retry_review_resolution("approved", "inconclusive") == ("unknown", "unknown")



def test_retry_audit_supports_user_and_system_actors():
    assert CPSForwardRetryAudit.__table__.c.actor_user_id.nullable is True
    assert CPSForwardRetryAudit.__table__.c.actor_type.nullable is False
    assert CPSForwardRetryAudit.__table__.c.actor_type.default.arg == "user"
