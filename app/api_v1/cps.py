"""CPS 中转配对配置管理 API（仅管理员）。"""
from decimal import Decimal, InvalidOperation
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_admin
from app.core.utils import get_app_now_naive, parse_date_to_app_timezone
from app.models.models import (
    Advertiser, Publisher, CPSBindingConfig, CPSForwardDecision,
    PostbackForwardLog, PostbackConversion, CPSInboundIpDeniedLog,
)
from app.services.cps_inbound_ip_guard import parse_cps_ip_allowlist

router = APIRouter(dependencies=[Depends(require_admin)])


def _positive_id(value, field_name: str) -> int:
    """解析 JSON ID，只接受正整数或 ASCII 数字字符串，拒绝 bool/float/截断转换。"""
    if isinstance(value, bool):
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是正整数")
    if isinstance(value, int):
        identifier = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            identifier = int(value)
        except (ValueError, OverflowError):
            raise HTTPException(status_code=422, detail=f"{field_name} 必须是正整数")
    else:
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是正整数")
    if identifier <= 0:
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是正整数")
    return identifier


def _ratio(value, field_name: str) -> Decimal:
    try:
        ratio = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是 0 到 1 之间的数字")
    if not ratio.is_finite() or ratio < 0 or ratio > 1:
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是 0 到 1 之间的数字")
    if ratio != ratio.quantize(Decimal("0.000001")):
        raise HTTPException(status_code=422, detail=f"{field_name} 最多允许 6 位小数")
    return ratio


def _boolean(payload: dict, field_name: str, default: bool) -> bool:
    value = payload.get(field_name, default)
    if type(value) is not bool:
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是布尔值")
    return value


def _serialize(row: CPSBindingConfig) -> dict:
    return {
        "id": row.id,
        "advertiser_id": row.advertiser_id,
        "publisher_id": row.publisher_id,
        "is_active": row.is_active,
        "enable_volume_deduction": row.enable_volume_deduction,
        "volume_deduction_ratio": str(row.volume_deduction_ratio or 0),
        "volume_deduction_strategy": row.volume_deduction_strategy,
        "enable_amount_deduction": row.enable_amount_deduction,
        "amount_deduction_ratio": str(row.amount_deduction_ratio or 0),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/advertisers/{advertiser_id}/inbound-ip-whitelist")
async def get_advertiser_inbound_ip_whitelist(
    advertiser_id: int, db: AsyncSession = Depends(get_db)
):
    """读取单个 CPS 上游的入站来源 IP 白名单。"""
    advertiser = await db.get(Advertiser, advertiser_id)
    if not advertiser:
        raise HTTPException(status_code=404, detail="广告主不存在")
    raw = advertiser.cps_inbound_ip_whitelist or ""
    return {
        "success": True,
        "data": {
            "advertiser_id": advertiser_id,
            "allowlist": raw,
            "entries": parse_cps_ip_allowlist(raw),
        },
    }


@router.put("/advertisers/{advertiser_id}/inbound-ip-whitelist")
async def update_advertiser_inbound_ip_whitelist(
    advertiser_id: int, payload: dict = Body(...), db: AsyncSession = Depends(get_db)
):
    """更新单个 CPS 上游的白名单；空字符串代表关闭所有来源（fail-closed）。"""
    advertiser = await db.get(Advertiser, advertiser_id)
    if not advertiser:
        raise HTTPException(status_code=404, detail="广告主不存在")
    raw = payload.get("allowlist", "")
    if raw is not None and not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="allowlist 必须是字符串")
    try:
        entries = parse_cps_ip_allowlist(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    advertiser.cps_inbound_ip_whitelist = ",".join(entries)
    await db.commit()
    await db.refresh(advertiser)
    return {
        "success": True,
        "data": {
            "advertiser_id": advertiser_id,
            "allowlist": advertiser.cps_inbound_ip_whitelist or "",
            "entries": entries,
        },
    }


@router.get("/advertisers/{advertiser_id}/inbound-ip-denials")
async def list_advertiser_inbound_ip_denials(
    advertiser_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """查看该上游最近被白名单拒绝的来源 IP；不返回任何回调 payload。"""
    if not await db.get(Advertiser, advertiser_id):
        raise HTTPException(status_code=404, detail="广告主不存在")
    query = select(CPSInboundIpDeniedLog).where(
        CPSInboundIpDeniedLog.advertiser_id == advertiser_id
    )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(
        query.order_by(
            CPSInboundIpDeniedLog.created_at.desc(), CPSInboundIpDeniedLog.id.desc()
        ).offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    return {
        "success": True,
        "data": [
            {
                "id": row.id,
                "platform": row.platform,
                "source_ip": row.source_ip,
                "deny_reason": row.deny_reason,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
    }


@router.get("/bindings")
async def list_bindings(
    advertiser_id: Optional[int] = Query(None, ge=1),
    publisher_id: Optional[int] = Query(None, ge=1),
    is_active: Optional[bool] = Query(None),
    keyword: Optional[str] = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    query = select(CPSBindingConfig)
    if advertiser_id is not None:
        query = query.where(CPSBindingConfig.advertiser_id == advertiser_id)
    if publisher_id is not None:
        query = query.where(CPSBindingConfig.publisher_id == publisher_id)
    if is_active is not None:
        query = query.where(CPSBindingConfig.is_active == is_active)
    if keyword:
        adv_ids = select(Advertiser.id).where(Advertiser.advertiser_name.ilike(f"%{keyword}%"))
        pub_ids = select(Publisher.id).where(Publisher.publisher_name.ilike(f"%{keyword}%"))
        query = query.where(or_(CPSBindingConfig.advertiser_id.in_(adv_ids), CPSBindingConfig.publisher_id.in_(pub_ids)))
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(
        query.order_by(CPSBindingConfig.id.desc()).offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()
    advertiser_ids = {row.advertiser_id for row in rows}
    publisher_ids = {row.publisher_id for row in rows}
    advertisers = (await db.execute(select(Advertiser).where(Advertiser.id.in_(advertiser_ids)))).scalars().all() if advertiser_ids else []
    publishers = (await db.execute(select(Publisher).where(Publisher.id.in_(publisher_ids)))).scalars().all() if publisher_ids else []
    adv_names = {row.id: row.advertiser_name for row in advertisers}
    pub_names = {row.id: row.publisher_name for row in publishers}
    data = []
    for row in rows:
        item = _serialize(row)
        item["advertiser_name"] = adv_names.get(row.advertiser_id)
        item["publisher_name"] = pub_names.get(row.publisher_id)
        data.append(item)
    return {"success": True, "data": data, "total": int(total or 0), "page": page, "page_size": page_size}


@router.post("/bindings")
async def create_binding(payload: dict = Body(...), db: AsyncSession = Depends(get_db)):
    advertiser_id = _positive_id(payload.get("advertiser_id"), "advertiser_id")
    publisher_id = _positive_id(payload.get("publisher_id"), "publisher_id")
    advertiser = await db.get(Advertiser, advertiser_id)
    publisher = await db.get(Publisher, publisher_id)
    if not advertiser or not publisher:
        raise HTTPException(status_code=404, detail="指定的广告主或渠道不存在")
    row = CPSBindingConfig(
        advertiser_id=advertiser_id,
        publisher_id=publisher_id,
        is_active=_boolean(payload, "is_active", True),
        enable_volume_deduction=_boolean(payload, "enable_volume_deduction", False),
        volume_deduction_ratio=_ratio(payload.get("volume_deduction_ratio", 0), "扣量比例"),
        volume_deduction_strategy="deterministic_hash",
        enable_amount_deduction=_boolean(payload, "enable_amount_deduction", False),
        amount_deduction_ratio=_ratio(payload.get("amount_deduction_ratio", 0), "扣金额比例"),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="该广告主与渠道的 CPS 绑定已存在")
    await db.refresh(row)
    return {"success": True, "data": _serialize(row)}


@router.put("/bindings/{binding_id}")
async def update_binding(binding_id: int, payload: dict = Body(...), db: AsyncSession = Depends(get_db)):
    row = await db.get(CPSBindingConfig, binding_id)
    if not row:
        raise HTTPException(status_code=404, detail="CPS 绑定不存在")
    if "is_active" in payload:
        row.is_active = _boolean(payload, "is_active", row.is_active)
    if "enable_volume_deduction" in payload:
        row.enable_volume_deduction = _boolean(payload, "enable_volume_deduction", row.enable_volume_deduction)
    if "volume_deduction_ratio" in payload:
        row.volume_deduction_ratio = _ratio(payload["volume_deduction_ratio"], "扣量比例")
    if "enable_amount_deduction" in payload:
        row.enable_amount_deduction = _boolean(payload, "enable_amount_deduction", row.enable_amount_deduction)
    if "amount_deduction_ratio" in payload:
        row.amount_deduction_ratio = _ratio(payload["amount_deduction_ratio"], "扣金额比例")
    await db.commit()
    await db.refresh(row)
    return {"success": True, "data": _serialize(row)}


@router.delete("/bindings/{binding_id}")
async def delete_binding(binding_id: int, db: AsyncSession = Depends(get_db)):
    row = await db.get(CPSBindingConfig, binding_id)
    if not row:
        raise HTTPException(status_code=404, detail="CPS 绑定不存在")
    await db.delete(row)
    await db.commit()
    return {"success": True, "data": {"id": binding_id}}




def _apply_date_filters(query, column, start_date: Optional[str], end_date: Optional[str]):
    if start_date:
        try:
            start = parse_date_to_app_timezone(start_date, is_end_date=False)
        except ValueError:
            raise HTTPException(status_code=422, detail="开始日期必须为 YYYY-MM-DD")
        query = query.where(column >= start)
    if end_date:
        try:
            end = parse_date_to_app_timezone(end_date, is_end_date=True)
        except ValueError:
            raise HTTPException(status_code=422, detail="结束日期必须为 YYYY-MM-DD")
        query = query.where(column <= end)
    return query


@router.get("/decisions")
async def list_decisions(
    advertiser_id: Optional[int] = Query(None, ge=1),
    publisher_id: Optional[int] = Query(None, ge=1),
    decision: Optional[str] = Query(None, pattern="^(forward|volume_deducted)$"),
    forward_status: Optional[str] = Query(None, pattern="^(pending|sent|failed|unknown|skipped)$"),
    currency: Optional[str] = Query(None, min_length=3, max_length=10),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    query = select(
        CPSForwardDecision, Advertiser.advertiser_name, Publisher.publisher_name
    ).outerjoin(Advertiser, Advertiser.id == CPSForwardDecision.advertiser_id).outerjoin(
        Publisher, Publisher.id == CPSForwardDecision.publisher_id
    )
    if advertiser_id is not None:
        query = query.where(CPSForwardDecision.advertiser_id == advertiser_id)
    if publisher_id is not None:
        query = query.where(CPSForwardDecision.publisher_id == publisher_id)
    if decision:
        query = query.where(CPSForwardDecision.decision == decision)
    if forward_status:
        query = query.where(CPSForwardDecision.forward_status == forward_status)
    if currency:
        query = query.where(CPSForwardDecision.currency == currency.strip().upper())
    query = _apply_date_filters(query, CPSForwardDecision.created_at, start_date, end_date)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(
        query.order_by(CPSForwardDecision.created_at.desc(), CPSForwardDecision.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).all()
    data = []
    for decision_row, advertiser_name, publisher_name in rows:
        item = {
            "id": decision_row.id,
            "platform": decision_row.platform,
            "conversion_id": decision_row.conversion_id,
            "event_name": decision_row.event_name,
            "advertiser_id": decision_row.advertiser_id,
            "advertiser_name": advertiser_name,
            "publisher_id": decision_row.publisher_id,
            "publisher_name": publisher_name,
            "decision": decision_row.decision,
            "forward_status": decision_row.forward_status,
            "original_amount": str(decision_row.original_amount),
            "deducted_amount": str(decision_row.deducted_amount),
            "final_amount": str(decision_row.final_amount),
            "currency": decision_row.currency,
            "currency_source": decision_row.currency_source,
            "volume_deduction_ratio": str(decision_row.volume_deduction_ratio),
            "amount_deduction_ratio": str(decision_row.amount_deduction_ratio),
            "rule_snapshot": decision_row.rule_snapshot,
            "created_at": decision_row.created_at.isoformat() if decision_row.created_at else None,
        }
        data.append(item)
    return {"success": True, "data": data, "total": int(total or 0), "page": page, "page_size": page_size}


@router.get("/stats")
async def cps_stats(
    advertiser_id: Optional[int] = Query(None, ge=1),
    publisher_id: Optional[int] = Query(None, ge=1),
    currency: Optional[str] = Query(None, min_length=3, max_length=10),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    # 币种必须进入 GROUP BY，绝不跨币种求和。
    query = select(
        CPSForwardDecision.advertiser_id,
        CPSForwardDecision.publisher_id,
        CPSForwardDecision.currency,
        CPSForwardDecision.currency_source,
        CPSForwardDecision.decision,
        CPSForwardDecision.forward_status,
        func.count(CPSForwardDecision.id).label("event_count"),
        func.sum(CPSForwardDecision.original_amount).label("original_amount"),
        func.sum(CPSForwardDecision.deducted_amount).label("deducted_amount"),
        func.sum(CPSForwardDecision.final_amount).label("final_amount"),
    )
    if advertiser_id is not None:
        query = query.where(CPSForwardDecision.advertiser_id == advertiser_id)
    if publisher_id is not None:
        query = query.where(CPSForwardDecision.publisher_id == publisher_id)
    if currency:
        query = query.where(CPSForwardDecision.currency == currency.strip().upper())
    if not start_date and not end_date:
        # 默认只聚合最近 30 天，避免全历史大表统计造成无界扫描。
        query = query.where(CPSForwardDecision.created_at >= get_app_now_naive() - timedelta(days=30))
    query = _apply_date_filters(query, CPSForwardDecision.created_at, start_date, end_date)
    query = query.group_by(
        CPSForwardDecision.advertiser_id,
        CPSForwardDecision.publisher_id,
        CPSForwardDecision.currency,
        CPSForwardDecision.currency_source,
        CPSForwardDecision.decision,
        CPSForwardDecision.forward_status,
    ).order_by(
        CPSForwardDecision.currency,
        CPSForwardDecision.advertiser_id,
        CPSForwardDecision.publisher_id,
        CPSForwardDecision.decision,
        CPSForwardDecision.forward_status,
    )
    rows = (await db.execute(query)).all()
    data = [{
        "advertiser_id": row.advertiser_id,
        "publisher_id": row.publisher_id,
        "currency": row.currency,
        "currency_source": row.currency_source,
        "decision": row.decision,
        "forward_status": row.forward_status,
        "event_count": int(row.event_count or 0),
        "original_amount": str(row.original_amount or 0),
        "deducted_amount": str(row.deducted_amount or 0),
        "final_amount": str(row.final_amount or 0),
    } for row in rows]
    return {"success": True, "data": data}


@router.get("/forward-logs")
async def list_cps_forward_logs(
    advertiser_id: Optional[int] = Query(None, ge=1),
    publisher_id: Optional[int] = Query(None, ge=1),
    currency: Optional[str] = Query(None, min_length=3, max_length=10),
    success: Optional[bool] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    query = select(
        PostbackForwardLog, PostbackConversion, Advertiser.advertiser_name,
        Publisher.publisher_name, CPSForwardDecision
    ).join(PostbackConversion, PostbackConversion.id == PostbackForwardLog.conversion_id).outerjoin(
        Advertiser, Advertiser.id == PostbackConversion.advertiser_id
    ).outerjoin(Publisher, Publisher.id == PostbackForwardLog.publisher_id).outerjoin(
        CPSForwardDecision,
        (CPSForwardDecision.platform == PostbackConversion.platform)
        & (CPSForwardDecision.conversion_id == PostbackConversion.conversion_id)
        & (CPSForwardDecision.event_name == func.coalesce(PostbackConversion.event_name, ""))
        & (CPSForwardDecision.advertiser_id == PostbackConversion.advertiser_id)
        & (CPSForwardDecision.publisher_id == PostbackForwardLog.publisher_id),
    ).where(PostbackForwardLog.publisher_id.is_not(None))
    if advertiser_id is not None:
        query = query.where(PostbackConversion.advertiser_id == advertiser_id)
    if publisher_id is not None:
        query = query.where(PostbackForwardLog.publisher_id == publisher_id)
    if currency:
        query = query.where(
            func.upper(func.coalesce(CPSForwardDecision.currency, PostbackConversion.currency))
            == currency.strip().upper()
        )
    if success is not None:
        query = query.where(PostbackForwardLog.success == success)
    query = _apply_date_filters(query, PostbackForwardLog.created_at, start_date, end_date)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = (await db.execute(
        query.order_by(PostbackForwardLog.created_at.desc(), PostbackForwardLog.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).all()
    data = []
    for log, conversion, advertiser_name, publisher_name, decision_row in rows:
        data.append({
            "id": log.id,
            "conversion_record_id": conversion.id,
            "conversion_id": conversion.conversion_id,
            "advertiser_id": conversion.advertiser_id,
            "advertiser_name": advertiser_name,
            "publisher_id": log.publisher_id,
            "publisher_name": publisher_name,
            "success": bool(log.success),
            "response_status": log.response_status,
            "cps_decision": decision_row.decision if decision_row else None,
            "cps_forward_status": decision_row.forward_status if decision_row else None,
            "cps_final_amount": str(decision_row.final_amount) if decision_row else None,
            "currency": decision_row.currency if decision_row else conversion.currency,
            "currency_source": decision_row.currency_source if decision_row else conversion.currency_source,
            "created_at": log.created_at.isoformat() if log.created_at else None,
            "completed_at": log.completed_at.isoformat() if log.completed_at else None,
        })
    return {"success": True, "data": data, "total": int(total or 0), "page": page, "page_size": page_size}


@router.get("/options")
async def binding_options(
    advertiser_keyword: Optional[str] = Query(None, max_length=100),
    publisher_keyword: Optional[str] = Query(None, max_length=100),
    limit: int = Query(100, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """为 CPS 选择器提供有界远程搜索，禁止一次加载全部广告主/渠道。"""
    bounded_limit = min(max(int(limit), 1), 100)
    advertiser_query = select(
        Advertiser.id, Advertiser.advertiser_name
    ).order_by(Advertiser.advertiser_name, Advertiser.id).limit(bounded_limit)
    publisher_query = select(
        Publisher.id, Publisher.publisher_name
    ).order_by(Publisher.publisher_name, Publisher.id).limit(bounded_limit)

    advertiser_term = (advertiser_keyword or "").strip()
    publisher_term = (publisher_keyword or "").strip()
    if advertiser_term:
        advertiser_query = advertiser_query.where(
            Advertiser.advertiser_name.startswith(advertiser_term, autoescape=True)
        )
    if publisher_term:
        publisher_query = publisher_query.where(
            Publisher.publisher_name.startswith(publisher_term, autoescape=True)
        )

    advertisers = (await db.execute(advertiser_query)).all()
    publishers = (await db.execute(publisher_query)).all()
    return {
        "success": True,
        "data": {
            "advertisers": [{"id": row.id, "name": row.advertiser_name} for row in advertisers],
            "publishers": [{"id": row.id, "name": row.publisher_name} for row in publishers],
        },
        "limit": bounded_limit,
    }
