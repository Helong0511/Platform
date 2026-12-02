"""CPS unknown 投递结果人工核对 API（仅管理员）。"""
import hashlib
import json
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_admin
from app.core.utils import get_app_now_naive, parse_date_to_app_timezone
from app.services.cps_retry_approval import cps_retry_review_resolution
from app.models.models import (
    CPSForwardDecision, CPSForwardReviewAudit, CPSForwardRetryAttempt,
    CPSForwardRetryOutbox, CPSForwardRetryAudit, User,
)

router = APIRouter(dependencies=[Depends(require_admin)])


def cps_manual_review_next_status(current_status: str, outcome: str) -> str:
    """人工核对状态机：非 unknown 不可核对；未证实送达绝不放行。"""
    if current_status != "unknown":
        raise ValueError("only unknown CPS decisions can be reviewed")
    if outcome == "confirmed_delivered":
        return "sent"
    if outcome in {"confirmed_not_delivered", "inconclusive"}:
        return "unknown"
    raise ValueError("unsupported CPS review outcome")


def cps_retry_snapshot_ready(
    encrypted_snapshot: Optional[str],
    key_version: Optional[str],
    rule_snapshot: Optional[str],
) -> bool:
    """仅在加密目标快照、密钥版本、配置版本和 SHA-256 指纹完整时开放补发申请。"""
    if not encrypted_snapshot or not key_version or not rule_snapshot:
        return False
    try:
        snapshot = json.loads(rule_snapshot)
    except (TypeError, ValueError):
        return False
    if not isinstance(snapshot, dict):
        return False
    fingerprint = snapshot.get("publisher_target_fingerprint")
    if not isinstance(fingerprint, str) or len(fingerprint) != 64:
        return False
    try:
        if len(bytes.fromhex(fingerprint)) != 32:
            return False
    except ValueError:
        return False
    return _positive_publisher_config_version(snapshot) is not None


class CPSReviewRequest(BaseModel):
    outcome: Literal["confirmed_delivered", "confirmed_not_delivered", "inconclusive"]
    reason: str = Field(min_length=5, max_length=1000)
    evidence_reference: str = Field(min_length=8, max_length=500)


@router.get("/unknown-decisions")
async def list_unknown_decisions(
    advertiser_id: Optional[int] = Query(None, ge=1),
    publisher_id: Optional[int] = Query(None, ge=1),
    currency: Optional[str] = Query(None, min_length=3, max_length=10),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """按最近优先列出待人工核对的未知投递结果，并复用监控页筛选条件。"""
    latest_review_outcome = (
        select(CPSForwardReviewAudit.outcome)
        .where(CPSForwardReviewAudit.decision_id == CPSForwardDecision.id)
        .order_by(CPSForwardReviewAudit.created_at.desc(), CPSForwardReviewAudit.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    active_attempt_id = (
        select(CPSForwardRetryAttempt.id)
        .where(
            CPSForwardRetryAttempt.decision_id == CPSForwardDecision.id,
            CPSForwardRetryAttempt.status.in_(("awaiting_approval", "approved", "unknown")),
        )
        .order_by(CPSForwardRetryAttempt.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    base = select(
        CPSForwardDecision,
        latest_review_outcome.label("latest_review_outcome"),
        active_attempt_id.label("active_attempt_id"),
    ).where(CPSForwardDecision.forward_status == "unknown")
    if advertiser_id is not None:
        base = base.where(CPSForwardDecision.advertiser_id == advertiser_id)
    if publisher_id is not None:
        base = base.where(CPSForwardDecision.publisher_id == publisher_id)
    if currency:
        base = base.where(CPSForwardDecision.currency == currency.strip().upper())
    if start_date:
        try:
            start = parse_date_to_app_timezone(start_date, is_end_date=False)
        except ValueError:
            raise HTTPException(status_code=422, detail="开始日期必须为 YYYY-MM-DD")
        base = base.where(CPSForwardDecision.created_at >= start)
    if end_date:
        try:
            end = parse_date_to_app_timezone(end_date, is_end_date=True)
        except ValueError:
            raise HTTPException(status_code=422, detail="结束日期必须为 YYYY-MM-DD")
        base = base.where(CPSForwardDecision.created_at <= end)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.execute(
        base.order_by(CPSForwardDecision.created_at.desc(), CPSForwardDecision.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).all()
    data = []
    for row, latest_outcome, active_attempt in rows:
        snapshot_ready = cps_retry_snapshot_ready(
            row.target_snapshot_ciphertext,
            row.target_snapshot_key_version,
            row.rule_snapshot,
        )
        can_request_retry = cps_retry_request_allowed(
            row.forward_status,
            latest_outcome,
            snapshot_ready,
            has_active_attempt=active_attempt is not None,
        )
        data.append({
            "id": row.id,
            "platform": row.platform,
            "conversion_id": row.conversion_id,
            "event_name": row.event_name,
            "advertiser_id": row.advertiser_id,
            "publisher_id": row.publisher_id,
            "final_amount": str(row.final_amount),
            "currency": row.currency,
            "currency_source": row.currency_source,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "latest_review_outcome": latest_outcome,
            "has_active_retry_attempt": active_attempt is not None,
            "can_request_retry": can_request_retry,
        })
    return {
        "success": True,
        "data": data,
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
    }


@router.post("/decisions/{decision_id}/review")
async def review_unknown_decision(
    decision_id: int,
    payload: CPSReviewRequest,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """追加人工核对记录；只有明确确认已送达才将状态转为 sent。

    确认未送达或证据不足时仍保持 unknown，绝不在此接口触发重发。
    """
    result = await db.execute(
        select(CPSForwardDecision)
        .where(CPSForwardDecision.id == decision_id)
        .with_for_update()
    )
    decision = result.scalar_one_or_none()
    if decision is None:
        raise HTTPException(status_code=404, detail="CPS 决策不存在")
    if not payload.reason.strip() or not payload.evidence_reference.strip():
        raise HTTPException(status_code=422, detail="处理理由和证据引用不能为空")
    processing_outbox_id = await db.scalar(
        select(CPSForwardRetryOutbox.id)
        .join(
            CPSForwardRetryAttempt,
            CPSForwardRetryAttempt.id == CPSForwardRetryOutbox.attempt_id,
        )
        .where(
            CPSForwardRetryAttempt.decision_id == decision_id,
            CPSForwardRetryOutbox.status == "processing",
        )
        .limit(1)
    )
    if processing_outbox_id is not None:
        raise HTTPException(
            status_code=409,
            detail="该决策的受控补发正在发送中，需等待 Worker 结果或租约到期停车后再核对",
        )

    try:
        next_status = cps_manual_review_next_status(decision.forward_status, payload.outcome)
    except ValueError:
        raise HTTPException(status_code=409, detail="该决策已不处于待核对状态或核对结论无效")

    # 人工核对与待发送 Outbox 串行化：新核对结论会取消尚未发送的旧申请。
    retry_attempts = (await db.execute(
        select(CPSForwardRetryAttempt)
        .where(
            CPSForwardRetryAttempt.decision_id == decision_id,
            CPSForwardRetryAttempt.status.in_(("awaiting_approval", "approved", "unknown")),
        )
        .order_by(CPSForwardRetryAttempt.id.asc())
        .with_for_update()
    )).scalars().all()
    for retry_attempt in retry_attempts:
        retry_outbox = await db.scalar(
            select(CPSForwardRetryOutbox)
            .where(CPSForwardRetryOutbox.attempt_id == retry_attempt.id)
            .with_for_update()
        )
        retry_attempt.status, next_outbox_status = cps_retry_review_resolution(
            retry_attempt.status,
            payload.outcome,
            dispatch_count=int(retry_outbox.dispatch_count or 0) if retry_outbox is not None else 0,
        )
        if retry_outbox is not None:
            retry_outbox.status = next_outbox_status
        if retry_outbox is not None:
            retry_outbox.lease_token = None
            retry_outbox.lease_expires_at = None

    audit = CPSForwardReviewAudit(
        decision_id=decision.id,
        actor_user_id=current_user.id,
        outcome=payload.outcome,
        reason=payload.reason.strip(),
        evidence_reference=payload.evidence_reference.strip(),
    )
    decision.forward_status = next_status
    # confirmed_not_delivered 与 inconclusive 均保持 unknown。
    # 自动重试队列已被停车；确认未送达后的受控重发需独立审核流程。
    db.add(audit)
    await db.commit()
    await db.refresh(audit)
    return {
        "success": True,
        "data": {
            "audit_id": audit.id,
            "decision_id": decision_id,
            "outcome": audit.outcome,
            "forward_status": next_status,
            "created_at": audit.created_at.isoformat() if audit.created_at else None,
        },
    }


@router.get("/decisions/{decision_id}/reviews")
async def list_decision_reviews(
    decision_id: int,
    db: AsyncSession = Depends(get_db),
):
    if await db.get(CPSForwardDecision, decision_id) is None:
        raise HTTPException(status_code=404, detail="CPS 决策不存在")
    rows = (await db.execute(
        select(CPSForwardReviewAudit)
        .where(CPSForwardReviewAudit.decision_id == decision_id)
        .order_by(CPSForwardReviewAudit.created_at.desc(), CPSForwardReviewAudit.id.desc())
        .limit(100)
    )).scalars().all()
    return {
        "success": True,
        "data": [{
            "id": row.id,
            "actor_user_id": row.actor_user_id,
            "outcome": row.outcome,
            "reason": row.reason,
            "evidence_reference": row.evidence_reference,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row in rows],
    }



class CPSRetryRequest(BaseModel):
    request_key: str = Field(min_length=16, max_length=128)
    reason: str = Field(min_length=5, max_length=1000)


class CPSRetryApproval(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


def cps_retry_request_allowed(
    decision_status: str,
    latest_review_outcome: Optional[str],
    has_encrypted_snapshot: bool,
    has_active_attempt: bool = False,
) -> bool:
    """仅允许 unknown 且最近一次人工结论为确认未送达、并有完整加密目标快照的决策申请补发。"""
    return (
        decision_status == "unknown"
        and latest_review_outcome == "confirmed_not_delivered"
        and has_encrypted_snapshot
        and not has_active_attempt
    )


def cps_retry_approval_allowed(
    requester_id: int,
    approver_id: int,
    attempt_status: str,
    decision_status: str,
    latest_review_outcome: Optional[str],
    snapshot_matches: bool,
) -> bool:
    """审批必须职责分离，且决策状态、最新证据及冻结快照仍然有效。"""
    return (
        requester_id != approver_id
        and attempt_status == "awaiting_approval"
        and decision_status == "unknown"
        and latest_review_outcome == "confirmed_not_delivered"
        and snapshot_matches
    )


def _positive_publisher_config_version(snapshot: dict) -> Optional[int]:
    """解析冻结的 Publisher 配置版本；损坏/非正数一律返回 None，避免 500 或错误放行。"""
    value = snapshot.get("publisher_target_config_version")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        version = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            version = int(value)
        except (ValueError, OverflowError):
            return None
    else:
        return None
    return version if version > 0 else None


async def _latest_cps_review(db: AsyncSession, decision_id: int):
    result = await db.execute(
        select(CPSForwardReviewAudit)
        .where(CPSForwardReviewAudit.decision_id == decision_id)
        .order_by(CPSForwardReviewAudit.created_at.desc(), CPSForwardReviewAudit.id.desc())
        .limit(1)
    )
    return result.scalars().first()


@router.post("/decisions/{decision_id}/retry-attempts")
async def request_cps_retry_attempt(
    decision_id: int,
    payload: CPSRetryRequest,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """创建受控补发申请；不修改原决策状态，不直接创建普通 Postback 队列。"""
    result = await db.execute(
        select(CPSForwardDecision)
        .where(CPSForwardDecision.id == decision_id)
        .with_for_update()
    )
    decision = result.scalar_one_or_none()
    if decision is None:
        raise HTTPException(status_code=404, detail="CPS 决策不存在")

    if not payload.request_key.strip() or not payload.reason.strip():
        raise HTTPException(status_code=422, detail="幂等键和申请理由不能为空")
    if decision.decision != "forward":
        raise HTTPException(status_code=409, detail="只有实际应转发的 CPS 决策允许申请受控补发")

    request_key = hashlib.sha256(payload.request_key.strip().encode("utf-8")).hexdigest()
    existing_result = await db.execute(
        select(CPSForwardRetryAttempt).where(
            CPSForwardRetryAttempt.decision_id == decision_id,
            CPSForwardRetryAttempt.request_key == request_key,
        )
    )
    existing = existing_result.scalars().first()
    if existing is not None:
        return {
            "success": True,
            "idempotent_replay": True,
            "data": {
                "attempt_id": existing.id,
                "attempt_number": existing.attempt_number,
                "status": existing.status,
            },
        }

    latest_review = await _latest_cps_review(db, decision_id)
    has_snapshot = bool(
        decision.target_snapshot_ciphertext
        and decision.target_snapshot_key_version
    )
    if not cps_retry_request_allowed(
        decision.forward_status,
        latest_review.outcome if latest_review else None,
        has_snapshot,
    ):
        raise HTTPException(
            status_code=409,
            detail="仅允许最近一次人工结论为确认未送达、且具有完整加密目标快照的 unknown 决策申请补发",
        )

    try:
        rule_snapshot = json.loads(decision.rule_snapshot or "{}")
    except (TypeError, ValueError):
        rule_snapshot = {}
    if not isinstance(rule_snapshot, dict):
        rule_snapshot = {}
    target_fingerprint = str(rule_snapshot.get("publisher_target_fingerprint") or "")
    publisher_config_version = _positive_publisher_config_version(rule_snapshot)
    if len(target_fingerprint) != 64 or publisher_config_version is None:
        raise HTTPException(status_code=409, detail="决策缺少有效的目标指纹或配置版本，禁止补发申请")

    active_result = await db.execute(
        select(CPSForwardRetryAttempt.id).where(
            CPSForwardRetryAttempt.decision_id == decision_id,
            CPSForwardRetryAttempt.status.in_(("awaiting_approval", "approved", "unknown")),
        ).limit(1)
    )
    if active_result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="该决策已有待审批或已批准的补发申请")

    max_number = await db.scalar(
        select(func.max(CPSForwardRetryAttempt.attempt_number)).where(
            CPSForwardRetryAttempt.decision_id == decision_id
        )
    )
    attempt = CPSForwardRetryAttempt(
        decision_id=decision.id,
        attempt_number=int(max_number or 0) + 1,
        request_key=request_key,
        requested_by_user_id=current_user.id,
        status="awaiting_approval",
        reason=payload.reason.strip(),
        evidence_reference=latest_review.evidence_reference,
        target_snapshot_ciphertext=decision.target_snapshot_ciphertext,
        target_snapshot_key_version=decision.target_snapshot_key_version,
        target_fingerprint=target_fingerprint,
        publisher_config_version=publisher_config_version,
        final_amount=decision.final_amount,
        currency=decision.currency,
    )
    db.add(attempt)
    await db.flush()
    db.add(CPSForwardRetryAudit(
        attempt_id=attempt.id,
        actor_user_id=current_user.id,
        action="requested",
        reason=payload.reason.strip(),
    ))
    await db.commit()
    await db.refresh(attempt)
    return {
        "success": True,
        "idempotent_replay": False,
        "data": {
            "attempt_id": attempt.id,
            "attempt_number": attempt.attempt_number,
            "status": attempt.status,
            "decision_id": decision_id,
            "evidence_reference": attempt.evidence_reference,
        },
    }


@router.post("/retry-attempts/{attempt_id}/approve")
async def approve_cps_retry_attempt(
    attempt_id: int,
    payload: CPSRetryApproval,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """由不同管理员审批；事务内锁定 attempt/decision 并原子写入唯一 Outbox。"""
    attempt_preview = await db.get(CPSForwardRetryAttempt, attempt_id)
    if attempt_preview is None:
        raise HTTPException(status_code=404, detail="CPS 补发申请不存在")

    # 所有 CPS 状态变更统一按 decision -> attempt -> outbox 顺序加锁，避免审批/核对死锁。
    decision_result = await db.execute(
        select(CPSForwardDecision)
        .where(CPSForwardDecision.id == attempt_preview.decision_id)
        .with_for_update()
    )
    decision = decision_result.scalar_one_or_none()
    attempt_result = await db.execute(
        select(CPSForwardRetryAttempt)
        .where(CPSForwardRetryAttempt.id == attempt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    attempt = attempt_result.scalar_one_or_none()
    if decision is None:
        raise HTTPException(status_code=404, detail="原 CPS 决策不存在")
    if attempt is None:
        raise HTTPException(status_code=404, detail="CPS 补发申请不存在")
    if attempt.decision_id != decision.id:
        raise HTTPException(status_code=409, detail="补发申请与原始决策关联不一致")

    latest_review = await _latest_cps_review(db, decision.id)
    try:
        snapshot = json.loads(decision.rule_snapshot or "{}")
    except (TypeError, ValueError):
        snapshot = {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    snapshot_matches = (
        decision.decision == "forward"
        and bool(decision.target_snapshot_ciphertext)
        and attempt.target_snapshot_ciphertext == decision.target_snapshot_ciphertext
        and attempt.target_snapshot_key_version == decision.target_snapshot_key_version
        and attempt.target_fingerprint == str(snapshot.get("publisher_target_fingerprint") or "")
        and _positive_publisher_config_version(snapshot) is not None
        and attempt.publisher_config_version == _positive_publisher_config_version(snapshot)
        and attempt.final_amount == decision.final_amount
        and attempt.currency == decision.currency
        and latest_review is not None
        and attempt.evidence_reference == latest_review.evidence_reference
    )
    if not cps_retry_approval_allowed(
        attempt.requested_by_user_id,
        current_user.id,
        attempt.status,
        decision.forward_status,
        latest_review.outcome if latest_review else None,
        snapshot_matches,
    ):
        raise HTTPException(
            status_code=409,
            detail="审批被拒绝：必须由不同管理员审批，且原决策、未送达证据和冻结快照均须保持一致",
        )

    if not payload.reason.strip():
        raise HTTPException(status_code=422, detail="审批理由不能为空")

    attempt.status = "approved"
    attempt.approved_by_user_id = current_user.id
    attempt.approval_reason = payload.reason.strip()
    attempt.approved_at = get_app_now_naive()
    db.add(CPSForwardRetryOutbox(attempt_id=attempt.id, status="pending"))
    db.add(CPSForwardRetryAudit(
        attempt_id=attempt.id,
        actor_user_id=current_user.id,
        action="approved",
        reason=payload.reason.strip(),
    ))
    await db.commit()
    await db.refresh(attempt)
    return {
        "success": True,
        "data": {
            "attempt_id": attempt.id,
            "status": attempt.status,
            "outbox_status": "pending",
            "dispatch_started": False,
        },
    }


@router.get("/decisions/{decision_id}/retry-attempts")
async def list_cps_retry_attempts(
    decision_id: int,
    db: AsyncSession = Depends(get_db),
):
    if await db.get(CPSForwardDecision, decision_id) is None:
        raise HTTPException(status_code=404, detail="CPS 决策不存在")
    rows = (await db.execute(
        select(CPSForwardRetryAttempt)
        .where(CPSForwardRetryAttempt.decision_id == decision_id)
        .order_by(CPSForwardRetryAttempt.attempt_number.desc())
        .limit(50)
    )).scalars().all()
    return {
        "success": True,
        "data": [{
            "id": row.id,
            "attempt_number": row.attempt_number,
            "status": row.status,
            "requested_by_user_id": row.requested_by_user_id,
            "approved_by_user_id": row.approved_by_user_id,
            "reason": row.reason,
            "evidence_reference": row.evidence_reference,
            "approval_reason": row.approval_reason,
            "final_amount": str(row.final_amount),
            "currency": row.currency,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        } for row in rows],
    }



def cps_retry_rejection_allowed(requester_id: int, reviewer_id: int, attempt_status: str) -> bool:
    """拒绝操作同样要求职责分离，且只能处理待审批申请。"""
    return requester_id != reviewer_id and attempt_status == "awaiting_approval"


@router.post("/retry-attempts/{attempt_id}/reject")
async def reject_cps_retry_attempt(
    attempt_id: int,
    payload: CPSRetryApproval,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """由另一名管理员拒绝补发申请；不创建 Outbox，不改变原 CPS 决策。"""
    result = await db.execute(
        select(CPSForwardRetryAttempt)
        .where(CPSForwardRetryAttempt.id == attempt_id)
        .with_for_update()
    )
    attempt = result.scalar_one_or_none()
    if attempt is None:
        raise HTTPException(status_code=404, detail="CPS 补发申请不存在")
    if not cps_retry_rejection_allowed(
        attempt.requested_by_user_id, current_user.id, attempt.status
    ):
        raise HTTPException(status_code=409, detail="拒绝操作必须由不同管理员执行，且申请仍须处于待审批状态")
    if not payload.reason.strip():
        raise HTTPException(status_code=422, detail="拒绝理由不能为空")

    attempt.status = "rejected"
    attempt.approval_reason = payload.reason.strip()
    db.add(CPSForwardRetryAudit(
        attempt_id=attempt.id,
        actor_user_id=current_user.id,
        action="rejected",
        reason=payload.reason.strip(),
    ))
    await db.commit()
    await db.refresh(attempt)
    return {
        "success": True,
        "data": {
            "attempt_id": attempt.id,
            "status": attempt.status,
            "outbox_created": False,
        },
    }



@router.get("/retry-attempts/{attempt_id}/audits")
async def list_cps_retry_attempt_audits(
    attempt_id: int,
    db: AsyncSession = Depends(get_db),
):
    """读取用户/系统追加式补发审计，不返回目标密文或认证凭据。"""
    if await db.get(CPSForwardRetryAttempt, attempt_id) is None:
        raise HTTPException(status_code=404, detail="CPS 补发申请不存在")
    rows = (await db.execute(
        select(CPSForwardRetryAudit)
        .where(CPSForwardRetryAudit.attempt_id == attempt_id)
        .order_by(CPSForwardRetryAudit.created_at.desc(), CPSForwardRetryAudit.id.desc())
        .limit(100)
    )).scalars().all()
    return {
        "success": True,
        "data": [{
            "id": row.id,
            "actor_type": row.actor_type,
            "actor_user_id": row.actor_user_id,
            "action": row.action,
            "reason": row.reason,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row in rows],
    }
