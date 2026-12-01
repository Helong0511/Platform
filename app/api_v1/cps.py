"""CPS 中转配对配置管理 API（仅管理员）。"""
from decimal import Decimal, InvalidOperation
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_admin
from app.models.models import Advertiser, Publisher, CPSBindingConfig

router = APIRouter(dependencies=[Depends(require_admin)])


def _ratio(value, field_name: str) -> Decimal:
    try:
        ratio = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是 0 到 1 之间的数字")
    if not ratio.is_finite() or ratio < 0 or ratio > 1:
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是 0 到 1 之间的数字")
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
        "volume_deduction_ratio": float(row.volume_deduction_ratio or 0),
        "volume_deduction_strategy": row.volume_deduction_strategy,
        "enable_amount_deduction": row.enable_amount_deduction,
        "amount_deduction_ratio": float(row.amount_deduction_ratio or 0),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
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
    try:
        advertiser_id = int(payload["advertiser_id"])
        publisher_id = int(payload["publisher_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="advertiser_id 和 publisher_id 必须提供有效整数")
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


@router.get("/options")
async def binding_options(db: AsyncSession = Depends(get_db)):
    advertisers = (await db.execute(select(Advertiser.id, Advertiser.advertiser_name).order_by(Advertiser.advertiser_name))).all()
    publishers = (await db.execute(select(Publisher.id, Publisher.publisher_name).order_by(Publisher.publisher_name))).all()
    return {
        "success": True,
        "data": {
            "advertisers": [{"id": row.id, "name": row.advertiser_name} for row in advertisers],
            "publishers": [{"id": row.id, "name": row.publisher_name} for row in publishers],
        },
    }
