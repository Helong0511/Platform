import pytest
from pydantic import ValidationError

from app.api_v1.cps_review import CPSReviewRequest


@pytest.mark.parametrize(
    "outcome",
    ["confirmed_delivered", "confirmed_not_delivered", "inconclusive"],
)
def test_cps_review_request_accepts_explicit_review_outcomes(outcome):
    request = CPSReviewRequest(outcome=outcome, reason="已核对下游请求日志")
    assert request.outcome == outcome


def test_cps_review_request_rejects_implicit_or_unknown_outcome():
    with pytest.raises(ValidationError):
        CPSReviewRequest(outcome="retry", reason="强制重试")


def test_cps_review_request_requires_a_reason():
    with pytest.raises(ValidationError):
        CPSReviewRequest(outcome="inconclusive", reason="短")
