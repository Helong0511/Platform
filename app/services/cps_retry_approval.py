"""CPS 受控补发 attempt 的统一 dispatch 前置校验。"""
from __future__ import annotations

import json


def cps_retry_attempt_matches_decision(attempt, decision, latest_review) -> bool:
    """校验双人审批、最近未送达证据、加密目标快照及财务载荷仍完全一致。"""
    if attempt is None or decision is None or latest_review is None:
        return False
    if getattr(attempt, "decision_id", None) != getattr(decision, "id", None):
        return False
    if getattr(attempt, "status", None) != "approved":
        return False
    if getattr(decision, "decision", None) != "forward":
        return False
    if getattr(decision, "forward_status", None) != "unknown":
        return False
    requester = getattr(attempt, "requested_by_user_id", None)
    approver = getattr(attempt, "approved_by_user_id", None)
    if requester is None or approver is None or int(requester) == int(approver):
        return False
    if getattr(latest_review, "outcome", None) != "confirmed_not_delivered":
        return False
    if (
        not getattr(latest_review, "evidence_reference", None)
        or getattr(attempt, "evidence_reference", None) != latest_review.evidence_reference
    ):
        return False
    ciphertext = getattr(decision, "target_snapshot_ciphertext", None)
    key_version = getattr(decision, "target_snapshot_key_version", None)
    if (
        not ciphertext
        or not key_version
        or getattr(attempt, "target_snapshot_ciphertext", None) != ciphertext
        or getattr(attempt, "target_snapshot_key_version", None) != key_version
    ):
        return False
    try:
        snapshot = json.loads(getattr(decision, "rule_snapshot", None) or "{}")
        if not isinstance(snapshot, dict):
            return False
        target_fingerprint = str(snapshot.get("publisher_target_fingerprint") or "")
        config_version = int(snapshot.get("publisher_target_config_version") or 0)
    except (TypeError, ValueError):
        return False
    if (
        len(target_fingerprint) != 64
        or config_version < 1
        or getattr(attempt, "target_fingerprint", None) != target_fingerprint
        or int(getattr(attempt, "publisher_config_version", 0) or 0) != config_version
    ):
        return False
    if (
        getattr(attempt, "final_amount", None) != getattr(decision, "final_amount", None)
        or str(getattr(attempt, "currency", "") or "").upper()
        != str(getattr(decision, "currency", "") or "").upper()
    ):
        return False
    return True



def cps_retry_review_resolution(
    attempt_status: str,
    outcome: str,
    *,
    dispatch_count: int = 0,
) -> tuple[str, str]:
    """人工核对结果对历史 attempt/outbox 的收敛状态。"""
    if attempt_status not in {"awaiting_approval", "approved", "unknown"}:
        raise ValueError("CPS retry attempt is not reviewable")
    if outcome == "confirmed_delivered":
        next_attempt = (
            "sent" if attempt_status == "unknown" and dispatch_count > 0 else "rejected"
        )
    elif outcome == "confirmed_not_delivered":
        next_attempt = "failed"
    elif outcome == "inconclusive":
        next_attempt = "unknown"
    else:
        raise ValueError("unsupported CPS review outcome")

    if next_attempt == "sent":
        return next_attempt, "sent"
    if next_attempt in {"failed", "rejected"}:
        return next_attempt, "failed"
    return next_attempt, "unknown"
