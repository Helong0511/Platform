"""CPS unknown 投递结果人工核对 API（仅管理员）。"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_admin
from app.core.utils import parse_date_to_app_timezone
from app.models.models import CPSForwardDecision, CPSForwardReviewAudit, User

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
    base = select(CPSForwardDecision).where(CPSForwardDecision.forward_status == "unknown")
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
    )).scalars().all()
    return {
        "success": True,
        "data": [{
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
        } for row in rows],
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
    try:
        next_status = cps_manual_review_next_status(decision.forward_status, payload.outcome)
    except ValueError:
        raise HTTPException(status_code=409, detail="该决策已不处于待核对状态或核对结论无效")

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
            "decision_id": decision.id,
            "outcome": audit.outcome,
            "forward_status": decision.forward_status,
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
