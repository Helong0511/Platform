"""CPS 上游入站来源 IP 白名单。"""
import ipaddress
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import Advertiser, CPSBindingConfig, CPSInboundIpDeniedLog


def parse_cps_ip_allowlist(value: Optional[str]) -> list[str]:
    """解析英文逗号分隔的 IP/CIDR，拒绝任何非法项，避免部分保存造成误放行。"""
    raw = str(value or "").strip()
    if not raw:
        return []
    if len(raw) > 2048:
        raise ValueError("CPS IP 白名单最多允许 2048 个字符")
    tokens = [item.strip() for item in raw.split(",")]
    if len(tokens) > 100 or any(not item for item in tokens):
        raise ValueError("CPS IP 白名单最多 100 项，且不能包含空项")
    normalized = []
    seen = set()
    for token in tokens:
        try:
            network = ipaddress.ip_network(token, strict=False)
        except ValueError as exc:
            raise ValueError(f"无效的 IP 地址或 CIDR：{token}") from exc
        canonical = str(network)
        if canonical not in seen:
            normalized.append(canonical)
            seen.add(canonical)
    return normalized


def cps_ip_is_allowed(source_ip: Optional[str], allowlist: Optional[str]) -> bool:
    """精确 IP 与 CIDR 统一按网络匹配；来源不明或白名单为空时拒绝。"""
    if not source_ip:
        return False
    try:
        address = ipaddress.ip_address(source_ip.strip())
        networks = parse_cps_ip_allowlist(allowlist)
    except ValueError:
        return False
    return any(
        address.version == network.version and address in network
        for network in (ipaddress.ip_network(item) for item in networks)
    )


async def validate_cps_advertiser_source_ip(
    *, db: AsyncSession, advertiser_id: int, platform: str, source_ip: Optional[str]
) -> Optional[bool]:
    """CPS 上游专属白名单；拒绝请求只写安全元数据，不进入待审批或转化流水线。"""
    is_cps_bound = await db.scalar(
        select(CPSBindingConfig.id)
        .where(CPSBindingConfig.advertiser_id == advertiser_id)
        .with_for_update(read=True)
        .limit(1)
    )
    if is_cps_bound is None:
        return None
    allowlist = await db.scalar(
        select(Advertiser.cps_inbound_ip_whitelist)
        .where(Advertiser.id == advertiser_id)
        .with_for_update(read=True)
        .limit(1)
    )
    if cps_ip_is_allowed(source_ip, allowlist):
        return True
    db.add(CPSInboundIpDeniedLog(
        advertiser_id=advertiser_id,
        platform=(str(platform or "")[:50] or "unknown"),
        source_ip=(str(source_ip or "")[:64] or "unknown"),
        deny_reason="missing_or_not_in_advertiser_allowlist",
    ))
    await db.commit()
    return False
