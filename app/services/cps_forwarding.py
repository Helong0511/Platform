"""CPS 下游决策与首次入队服务。所有决策在转化事务中持久化。"""
import hashlib
import hmac
import json
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from app.models.models import (
    CPSBindingConfig,
    CPSForwardDecision,
    PostbackConversion,
    PostbackForwardQueue,
    Publisher,
)
from app.services.cps_target_snapshot import encrypt_target_snapshot
from app.core.utils import get_app_now_naive
from app.core.config import settings
from app.core.url.url_params_util import build_click_association_payload
from app.core.third_party_currency import resolve_currency


_AMOUNT_QUANTUM = Decimal("0.000001")
_HASH_SPACE = 1 << 64
_ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW",
    "PYG", "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF",
})
_THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})
_FOUR_DECIMAL_CURRENCIES = frozenset({"CLF", "UYW"})


def cps_decision_matches_conversion(
    decision,
    conversion,
    publisher_id: int,
    advertiser_id: int | None = None,
) -> bool:
    """Fail-closed 校验持久化 CPS 决策是否属于当前转化及上下游配对。"""
    if decision is None or conversion is None:
        return False
    resolved_advertiser_id = getattr(conversion, "advertiser_id", None) or advertiser_id
    if resolved_advertiser_id is None:
        return False
    try:
        return (
            int(decision.advertiser_id) == int(resolved_advertiser_id)
            and int(decision.publisher_id) == int(publisher_id)
            and str(decision.platform or "") == str(conversion.platform or "")
            and str(decision.conversion_id or "") == str(conversion.conversion_id or "")
            and str(decision.event_name or "") == str(conversion.event_name or "")
        )
    except (AttributeError, TypeError, ValueError):
        return False



def cps_conversion_source_fingerprint(conversion) -> str:
    """对会影响 CPS 请求的转化源字段生成摘要；不持久化原始 PII。"""
    if conversion is None:
        return ""
    payload = {
        "platform": getattr(conversion, "platform", None),
        "conversion_id": getattr(conversion, "conversion_id", None),
        "event_name": getattr(conversion, "event_name", None),
        "event_value": (
            str(getattr(conversion, "event_value"))
            if getattr(conversion, "event_value", None) is not None
            else None
        ),
        "ip": getattr(conversion, "ip", None),
        "click_id": getattr(conversion, "click_id", None),
        "click_time": (
            getattr(conversion, "click_time", None).isoformat()
            if getattr(conversion, "click_time", None) is not None
            else None
        ),
        "offer_id": getattr(conversion, "offer_id", None),
        "product_id": getattr(conversion, "product_id", None),
        "advertiser_id": getattr(conversion, "advertiser_id", None),
        "publisher_id": getattr(conversion, "publisher_id", None),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    secret = str(getattr(settings, "SECRET_KEY", "") or "").encode("utf-8")
    if len(secret) < 32:
        # 没有稳定的应用密钥时不生成可被低熵 PII 离线枚举的普通哈希。
        return ""
    derived_key = hmac.new(secret, b"cps-conversion-source-fingerprint:v1", hashlib.sha256).digest()
    return hmac.new(derived_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()



def cps_click_association_fingerprint(click_association, publisher_id: int) -> str:
    """绑定首次决策时的点击归因上下文；PII 只进入带密钥摘要，不写入快照。"""
    association = click_association if isinstance(click_association, dict) else {}
    payload = build_click_association_payload(association)
    # M:N 扇出时每个 Publisher 的实际接收目标不同，必须绑定当前目标 ID。
    payload["publisher_id"] = int(publisher_id)
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    secret = str(getattr(settings, "SECRET_KEY", "") or "").encode("utf-8")
    if len(secret) < 32:
        return ""
    derived_key = hmac.new(
        secret, b"cps-click-association-fingerprint:v1", hashlib.sha256
    ).digest()
    return hmac.new(derived_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()


def cps_publisher_target_fingerprint(publisher, version: int = 2) -> str:
    """对下游目标配置生成带密钥指纹；v1 仅用于兼容历史决策，不再用于新决策。"""
    if publisher is None:
        return ""
    payload = {
        "postback_url": str(getattr(publisher, "postback_url", None) or ""),
        "postback_method": str(getattr(publisher, "postback_method", None) or "GET").upper(),
        "postback_success_check": str(getattr(publisher, "postback_success_check", None) or ""),
        "is_active": bool(getattr(publisher, "is_active", False)),
    }
    if int(version) == 1:
        # v1 仅供历史决策验证，必须保持原始字段集合与字节序列不变。
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if int(version) != 2:
        return ""
    # v2 将显式 Publisher 配置版本纳入 HMAC，避免仅靠内容相同推断配置身份。
    payload["cps_target_config_version"] = int(getattr(publisher, "cps_target_config_version", 1) or 1)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    encoded = canonical.encode("utf-8")
    secret = str(getattr(settings, "SECRET_KEY", "") or "").encode("utf-8")
    if len(secret) < 32:
        return ""
    derived_key = hmac.new(
        secret, b"cps-publisher-target-fingerprint:v2", hashlib.sha256
    ).digest()
    return hmac.new(derived_key, encoded, hashlib.sha256).hexdigest()


def cps_decision_allows_delivery(decision) -> bool:
    """只有 forward + pending 决策允许进入首次投递；其余状态一律 fail-closed。"""
    return (
        decision is not None
        and getattr(decision, "decision", None) == "forward"
        and getattr(decision, "forward_status", None) == "pending"
    )


def cps_decision_requires_manual_review(decision) -> bool:
    """未知投递结果不能自动重发，必须先人工核对下游是否已处理。"""
    return decision is not None and getattr(decision, "forward_status", None) == "unknown"


def cps_delivery_result_status(final_success: bool, status_code: int | None) -> str:
    """CPS 非成功结果一律停车；HTTP 状态码不足以证明业务副作用绝未发生。"""
    if final_success:
        return "sent"
    return "unknown"


def _event_publisher_identity(conversion, advertiser_id: int, publisher_id: int) -> tuple[str, str, str, int, int]:
    return (
        str(conversion.platform or ""),
        str(conversion.conversion_id or ""),
        str(conversion.event_name or ""),
        int(advertiser_id),
        int(publisher_id),
    )


def _idempotency_key(identity: tuple[str, str, str, int, int]) -> str:
    payload = "\x1f".join(str(value) for value in identity).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _volume_deducted(identity: tuple[str, str, str, int, int], ratio: Decimal) -> bool:
    if ratio <= 0:
        return False
    if ratio >= 1:
        return True
    digest = hashlib.sha256("\x1f".join(str(value) for value in identity).encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:8], "big")
    threshold = int(ratio * _HASH_SPACE)
    return bucket < threshold


def _currency_quantum(currency: str) -> Decimal:
    code = str(currency or "USD").upper()
    if code in _ZERO_DECIMAL_CURRENCIES:
        precision = 0
    elif code in _THREE_DECIMAL_CURRENCIES:
        precision = 3
    elif code in _FOUR_DECIMAL_CURRENCIES:
        precision = 4
    else:
        precision = 2
    return Decimal("1").scaleb(-precision)


def _amount_snapshot(
    original_amount: Decimal,
    enabled: bool,
    ratio: Decimal,
    currency: str = "USD",
) -> tuple[Decimal, Decimal]:
    original = original_amount.quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)
    if not enabled or ratio <= 0:
        return Decimal("0.000000"), original
    final_amount = (original * (Decimal("1") - ratio)).quantize(
        _currency_quantum(currency), rounding=ROUND_HALF_UP
    )
    deducted = (original - final_amount).quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)
    return deducted, final_amount.quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP)


async def enqueue_cps_forward_targets(db, conversion, click_association) -> int | None:
    """返回 None 表示该广告主没有任何 CPS 配置，应走旧版单 Publisher 路径。"""
    advertiser_id = getattr(conversion, "advertiser_id", None) or (click_association or {}).get("advertiser_id")
    if not advertiser_id:
        return None

    # 同一转化的所有 CPS 扇出 Worker 必须先锁定同一主记录，再读取决策/队列。
    # MySQL REPEATABLE READ 下，后续锁定读与普通快照读语义不同；决策和队列去重
    # 均使用当前读，避免等待锁后仍读到旧快照而重复创建任务。
    conversion_lock = await db.execute(
        select(PostbackConversion.id)
        .where(PostbackConversion.id == conversion.id)
        .with_for_update()
    )
    if conversion_lock.scalars().first() is None:
        raise RuntimeError("CPS 入队转化记录不存在，拒绝创建决策和下游队列")

    # 绑定配置也必须使用 MySQL 当前读：同一请求事务此前可能已建立 RR 快照，
    # 普通 SELECT 会漏掉事务开始后新增/启用的 CPS 配对，随后错误返回 None 并回退旧单渠道路径。
    # 锁定读同时保证本次扇出期间配对规则不会被并发修改。
    configs = (await db.execute(
        select(CPSBindingConfig)
        .where(CPSBindingConfig.advertiser_id == advertiser_id)
        .order_by(CPSBindingConfig.publisher_id.asc())
        .with_for_update()
        # 当前事务可能已将配置实体加载进 SQLAlchemy identity map；强制刷新字段，
        # 否则即使数据库锁定读拿到最新行，后续仍可能使用旧的 active/扣量比例。
        .execution_options(populate_existing=True)
    )).scalars().all()
    if not configs:
        return None

    queued = 0
    for config in configs:
        if not config.is_active:
            continue
        publisher_id = int(config.publisher_id)
        identity = _event_publisher_identity(conversion, int(advertiser_id), publisher_id)
        key = _idempotency_key(identity)
        existing = (await db.execute(
            select(CPSForwardDecision)
            .where(CPSForwardDecision.idempotency_key == key)
            .with_for_update()
        )).scalars().first()

        if existing is None:
            original_amount = Decimal(str(conversion.payout or 0))
            configured_volume_ratio = Decimal(str(config.volume_deduction_ratio or 0))
            configured_amount_ratio = Decimal(str(config.amount_deduction_ratio or 0))
            volume_ratio = configured_volume_ratio if config.enable_volume_deduction else Decimal("0")
            amount_ratio = configured_amount_ratio if config.enable_amount_deduction else Decimal("0")
            is_volume_deducted = _volume_deducted(identity, volume_ratio)
            # CPS 决策必须使用与全站财务入口一致的 ISO 4217 结算币种校验。
            # 缺失币种明确回退 USD 并保留来源；非法/已撤销/特殊用途代码直接拒绝，不能静默按两位小数处理。
            currency, currency_source = resolve_currency(
                getattr(conversion, "currency", None),
                source=getattr(conversion, "currency_source", None),
            )
            deducted_amount, final_amount = _amount_snapshot(
                original_amount, bool(config.enable_amount_deduction), amount_ratio, currency
            )
            publisher = await db.get(Publisher, publisher_id)
            can_forward = bool(publisher and publisher.is_active and publisher.postback_url)
            target_fingerprint = cps_publisher_target_fingerprint(publisher)
            encrypted_target_snapshot = (
                encrypt_target_snapshot(publisher, target_fingerprint, key)
                if publisher and target_fingerprint else None
            )
            # 独立快照密钥缺失/无效时首次决策即停车，不允许明文降级。
            target_fingerprint_available = bool(target_fingerprint and encrypted_target_snapshot)
            snapshot = {
                "binding_config_id": config.id,
                "advertiser_id": int(advertiser_id),
                "publisher_id": publisher_id,
                "is_active": bool(config.is_active),
                "enable_volume_deduction": bool(config.enable_volume_deduction),
                "volume_deduction_ratio": str(configured_volume_ratio),
                "effective_volume_deduction_ratio": str(volume_ratio),
                "volume_deduction_strategy": config.volume_deduction_strategy,
                "enable_amount_deduction": bool(config.enable_amount_deduction),
                "amount_deduction_ratio": str(configured_amount_ratio),
                "effective_amount_deduction_ratio": str(amount_ratio),
                "amount_basis": "post_cpl_conversion_payout",
                "currency": currency,
                "currency_source": currency_source,
                "publisher_target_fingerprint_version": 2,
                "publisher_target_config_version": int(getattr(publisher, "cps_target_config_version", 1) or 1),
                "publisher_target_fingerprint": target_fingerprint,
                "publisher_target_fingerprint_state": "available" if target_fingerprint_available else "unavailable_parked",
                "target_snapshot_schema_version": 1 if encrypted_target_snapshot else None,
                "conversion_source_fingerprint": cps_conversion_source_fingerprint(conversion),
                "click_association_fingerprint": cps_click_association_fingerprint(click_association, publisher_id),
            }
            existing = CPSForwardDecision(
                platform=identity[0],
                conversion_id=identity[1],
                event_name=identity[2],
                advertiser_id=int(advertiser_id),
                publisher_id=publisher_id,
                binding_config_id=config.id,
                idempotency_key=key,
                decision="volume_deducted" if is_volume_deducted else "forward",
                forward_status=(
                    "skipped" if is_volume_deducted or not can_forward
                    else "pending" if target_fingerprint_available
                    else "unknown"
                ),
                original_amount=original_amount.quantize(_AMOUNT_QUANTUM, rounding=ROUND_HALF_UP),
                deducted_amount=deducted_amount,
                final_amount=final_amount,
                currency=currency,
                currency_source=currency_source,
                volume_deduction_ratio=volume_ratio,
                amount_deduction_ratio=amount_ratio,
                rule_snapshot=json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                target_snapshot_ciphertext=encrypted_target_snapshot[0] if encrypted_target_snapshot else None,
                target_snapshot_key_version=encrypted_target_snapshot[1] if encrypted_target_snapshot else None,
            )
            db.add(existing)
            await db.flush()

        # 已进入 sent/unknown/failed/skipped 的决策都是终态或人工处置态。
        # 只有首次 pending 决策允许创建/恢复队列，避免上游重复通知重新生成已停车任务。
        if existing.decision != "forward" or existing.forward_status != "pending":
            continue

        queue_exists = (await db.execute(
            select(PostbackForwardQueue.id).where(
                PostbackForwardQueue.conversion_id == conversion.id,
                PostbackForwardQueue.publisher_id == publisher_id,
                PostbackForwardQueue.cps_decision_id == existing.id,
            ).limit(1).with_for_update()
        )).scalar_one_or_none()
        if queue_exists:
            continue

        publisher = await db.get(Publisher, publisher_id)
        if not publisher or not publisher.is_active or not publisher.postback_url:
            existing.forward_status = "skipped"
            existing.updated_at = get_app_now_naive()
            continue

        db.add(PostbackForwardQueue(
            conversion_id=conversion.id,
            product_id=None,
            publisher_id=publisher_id,
            cps_decision_id=existing.id,
            downstream_url="[RECONSTRUCTED_AT_RETRY]",
            request_method=publisher.postback_method or "GET",
            request_params=None,
            request_data=None,
            retry_count=0,
            next_retry_time=get_app_now_naive(),
        ))
        queued += 1

    if queued:
        await db.flush()
    return queued
