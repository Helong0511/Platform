"""CPS 受控补发双人审批状态机测试。"""
from app.api_v1.cps_review import (
    cps_retry_approval_allowed,
    cps_retry_rejection_allowed,
    cps_retry_request_allowed,
)


def test_retry_request_requires_unknown_confirmed_not_delivered_and_snapshot():
    assert cps_retry_request_allowed("unknown", "confirmed_not_delivered", True)
    assert not cps_retry_request_allowed("unknown", "inconclusive", True)
    assert not cps_retry_request_allowed("unknown", "confirmed_delivered", True)
    assert not cps_retry_request_allowed("sent", "confirmed_not_delivered", True)
    assert not cps_retry_request_allowed("unknown", "confirmed_not_delivered", False)
    assert not cps_retry_request_allowed("unknown", "confirmed_not_delivered", True, has_active_attempt=True)


def test_retry_approval_requires_separation_of_duties_and_unchanged_snapshot():
    assert cps_retry_approval_allowed(10, 11, "awaiting_approval", "unknown", "confirmed_not_delivered", True)
    assert not cps_retry_approval_allowed(10, 10, "awaiting_approval", "unknown", "confirmed_not_delivered", True)
    assert not cps_retry_approval_allowed(10, 11, "approved", "unknown", "confirmed_not_delivered", True)
    assert not cps_retry_approval_allowed(10, 11, "awaiting_approval", "sent", "confirmed_not_delivered", True)
    assert not cps_retry_approval_allowed(10, 11, "awaiting_approval", "unknown", "inconclusive", True)
    assert not cps_retry_approval_allowed(10, 11, "awaiting_approval", "unknown", "confirmed_not_delivered", False)



def test_retry_rejection_requires_a_different_reviewer_and_pending_status():
    assert cps_retry_rejection_allowed(10, 11, "awaiting_approval")
    assert not cps_retry_rejection_allowed(10, 10, "awaiting_approval")
    assert not cps_retry_rejection_allowed(10, 11, "approved")
    assert not cps_retry_rejection_allowed(10, 11, "rejected")
