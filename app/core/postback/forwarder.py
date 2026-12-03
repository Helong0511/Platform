"""
Postback 转发器（重构版）

负责将转化数据转发给渠道（Publisher）的 Postback URL

处理流程：
1. 获取渠道信息（带缓存）
2. 构建 Postback URL（占位符替换）
3. 发送 HTTP 请求
4. 检查转发结果
5. 记录转发日志
6. 发送通知（失败时）
"""
import asyncio
import logging
import json
from typing import Dict, Any, Optional
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    PostbackConversion, PostbackForwardLog, PostbackForwardQueue, Publisher,
    AdminNotificationConfig, CPSForwardDecision, CPSForwardRetryAttempt,
    CPSForwardRetryOutbox, CPSForwardReviewAudit,
)
from app.core.postback.forwarding.cache_manager import CacheManager
from app.core.postback.forwarding.url_builder import UrlBuilder
from app.core.postback.forwarding.placeholder_resolver import PlaceholderResolver
from app.core.postback.forwarding.http_client import HttpClient
from app.core.postback.forwarding.success_checker import SuccessChecker
from app.core.utils import get_app_now_naive, get_app_now_sql_expression
from app.core.third_party_currency import resolve_currency
from app.services.telegram_notification_service import TelegramNotificationService
from app.services.cps_target_snapshot import decrypt_target_snapshot
from app.services.cps_retry_approval import cps_retry_attempt_matches_decision
from app.services.cps_postback_credentials import (
    cps_postback_credential_fingerprint,
    resolve_cps_postback_auth_headers,
)
from app.services.cps_forwarding import (
    cps_decision_matches_conversion,
    cps_decision_allows_delivery,
    cps_decision_requires_manual_review,
    cps_delivery_result_status,
    cps_publisher_target_fingerprint,
    cps_conversion_source_fingerprint,
    cps_click_association_fingerprint,
)
from app.core.url.url_params_util import (
    build_click_association_payload,
    scalar_query_value,
)

logger = logging.getLogger(__name__)

# Worker 从 PostbackConversion 与当前目标配置重建请求，不需要在队列重复保存展开后的 PII。
FORWARD_QUEUE_REBUILD_MARKER = "[RECONSTRUCTED_AT_RETRY]"


def _bind_publisher_target(
    click_association_data: Dict[str, Any],
    target_publisher_id: Optional[int],
) -> Dict[str, Any]:
    """队列任务以持久化渠道 ID 覆盖可变的 Click 关联快照。"""
    bound_data = dict(click_association_data)
    if target_publisher_id is not None:
        bound_data["publisher_id"] = target_publisher_id
    return bound_data


def _cps_target_fingerprint_matches(decision, publisher) -> bool:
    """仅当当前下游配置与首次决策指纹完全一致时允许 CPS 投递。"""
    if decision is None:
        return False
    try:
        snapshot = json.loads(getattr(decision, "rule_snapshot", None) or "{}")
    except (TypeError, ValueError):
        return False
    expected = str(snapshot.get("publisher_target_fingerprint") or "")
    try:
        # 只有完全缺少版本字段的历史决策才按 v1 只读兼容。
        # 显式的 null、0、空字符串或未知版本均视为损坏/不受支持，必须 fail-closed。
        if "publisher_target_fingerprint_version" not in snapshot:
            version = 1
        else:
            version = int(snapshot["publisher_target_fingerprint_version"])
    except (TypeError, ValueError):
        return False
    if version not in (1, 2):
        return False
    actual = cps_publisher_target_fingerprint(publisher, version=version)
    return bool(expected and actual and expected == actual)


def _cps_target_origin(url: str, *, require_https: bool = False) -> tuple[str, str, Optional[int]]:
    """解析并冻结 CPS 目标 origin；拒绝 URL userinfo、缺失主机和不安全协议。"""
    parsed = urlsplit(str(url or ""))
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        raise ValueError("CPS target URL origin is invalid")
    if require_https and scheme != "https":
        raise ValueError("CPS authenticated target must use HTTPS")
    return scheme, hostname, parsed.port


def _redact_cps_target_url_for_log(url: Optional[str]) -> str:
    """CPS 日志保留目标主机/路径和参数名，不保存 URL userinfo 或 query 值。"""
    if not url:
        return ""
    try:
        parsed = urlsplit(str(url))
        hostname = parsed.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        if parsed.port:
            hostname = f"{hostname}:{parsed.port}"
        # 路径和查询值都可能携带 token、click_id 或个人数据；日志只保留 scheme/host。
        return urlunsplit((parsed.scheme, hostname, "/[REDACTED]", "", ""))
    except (TypeError, ValueError):
        return "[REDACTED_CPS_TARGET_URL]"


def _safe_forward_log_request_summary(payload: Optional[Dict[str, Any]]) -> Optional[str]:
    """转发日志只保留请求字段数量，不持久化可能含 PII 的参数值。"""
    if not payload:
        return None
    return json.dumps(
        {"redacted": True, "field_count": len(payload)},
        ensure_ascii=False,
        separators=(",", ":"),
    )


# 通知是尽力而为的旁路任务，不应占用 Postback 队列租约。
# 保留 Task 引用，避免后台通知协程在完成前被垃圾回收。
_notification_tasks: set[asyncio.Task] = set()


def _schedule_admin_notification(
    *,
    message: str,
    telegram_chat_id: str,
    notification_type: str,
) -> None:
    """异步调度管理员通知，不阻塞下游回传队列的确认/重试。"""
    task = asyncio.create_task(
        TelegramNotificationService.send_admin_notification(
            message=message,
            telegram_chat_id=telegram_chat_id,
            notification_type=notification_type,
        )
    )
    _notification_tasks.add(task)

    def _on_done(completed: asyncio.Task) -> None:
        _notification_tasks.discard(completed)
        if completed.cancelled():
            return
        try:
            error = completed.exception()
        except Exception as exc:
            logger.warning("读取 Postback 通知后台任务结果失败：%s", type(exc).__name__)
            return
        if error:
            logger.warning("Postback 管理员通知后台任务异常：%s", type(error).__name__)

    task.add_done_callback(_on_done)


async def _lock_conversion_for_queue_enqueue(
    db: AsyncSession,
    conversion_id: int,
) -> bool:
    """锁定转化主记录，串行化同一转化的队列去重检查与插入。

    仅依赖「先 SELECT 队列、再 INSERT」会在并发首次入队时产生重复记录。
    所有入队路径先锁同一转化行，再检查目标队列；锁持续到外层事务提交。
    """
    result = await db.execute(
        select(PostbackConversion.id)
        .where(PostbackConversion.id == conversion_id)
        .with_for_update()
    )
    return result.scalars().first() is not None


class PostbackForwarder:
    """Postback 转发器"""
    
    @staticmethod
    async def forward_to_publisher(
        conversion: PostbackConversion,
        db: AsyncSession,
        click_association: Optional[Dict[str, Any]] = None,
        target_publisher_id: Optional[int] = None,
        cps_decision_id: Optional[int] = None,
        cps_retry_attempt_id: Optional[int] = None,
        cps_retry_lease_token: Optional[str] = None,
        cps_retry_lease_owner: Optional[str] = None,
        cps_retry_fencing_epoch: Optional[int] = None,
    ) -> Optional[PostbackForwardLog]:
        """
        将转化数据转发给渠道（Publisher）的 Postback URL
        
        Args:
            conversion: 转化记录
            db: 数据库会话
            click_association: Click 关联信息（可选）

        Returns:
            None：未找到有效渠道或渠道未配置/未启用，未发送请求；
            PostbackForwardLog：已尝试发送并持久化真实下游结果。
        """
        if (cps_retry_attempt_id is not None or cps_retry_lease_token is not None or cps_retry_lease_owner is not None or cps_retry_fencing_epoch is not None) and cps_decision_id is None:
            raise RuntimeError("CPS 受控补发必须绑定原始 decision ID")

        logger.info(f"开始转发 Postback 到渠道：conversion_id={conversion.id}")
        
        # 详细日志：开始转发流程
        logger.info(f"=== PostBack 转发流程开始 ===")
        logger.info("转化记录已加载：record_id=%s", conversion.id)
        logger.info(f"平台: {conversion.platform}")
        logger.info("Click ID 是否存在：present=%s", bool(conversion.click_id))
        logger.info("接收到 payout 字段：present=%s", conversion.payout is not None)
        
        # ========== 第 1 步：获取渠道信息 ==========
        publisher_id = None  # 渠道 ID
        click_association_data = {}  # Click 关联数据
        
        # 如果提供了 click_association，直接使用
        if click_association:
            publisher_id = click_association.get('publisher_id')
            click_association_data = build_click_association_payload(click_association)
            
            # 详细日志：Click 关联信息
            logger.info(f"=== Click 关联信息 ===")
            logger.info("click_id 是否存在：present=%s", bool(click_association_data.get("click_id")))
            logger.info(f"advertiser_id: {click_association_data.get('advertiser_id')}")
            logger.info(f"offer_id: {click_association_data.get('offer_id')}")
            logger.info(f"publisher_id: {click_association_data.get('publisher_id')}")
            logger.info(f"short_link_id: {click_association_data.get('short_link_id')}")
            logger.info("url_params 字段数：%s", len(click_association_data.get("url_params") or {}))
        else:
            # 如果没有提供 click_association，尝试从 conversion 中获取
            if conversion.click_id:
                from app.core.postback.transformers.click_associator import ClickAssociator
                # 通过 ClickAssociator 关联点击信息
                logger.warning("尝试通过 Click ID 关联转化：present=%s", bool(conversion.click_id))
                click_association = await ClickAssociator.associate(
                    conversion.click_id,
                    db
                )
                if click_association:
                    publisher_id = click_association.get('publisher_id')
                    click_association_data = build_click_association_payload(
                        click_association
                    )
                    
                    # 详细日志：Click 关联信息
                    logger.info(f"=== Click 关联信息 ===")
                    logger.info("click_id 是否存在：present=%s", bool(click_association_data.get("click_id")))
                    logger.info(f"advertiser_id: {click_association_data.get('advertiser_id')}")
                    logger.info(f"offer_id: {click_association_data.get('offer_id')}")
                    logger.info(f"publisher_id: {click_association_data.get('publisher_id')}")
                    logger.info(f"short_link_id: {click_association_data.get('short_link_id')}")
                    logger.info("url_params 字段数：%s", len(click_association_data.get("url_params") or {}))
        
        # 队列任务必须使用入队时绑定的目标；目标身份同时用于 URL 占位符和请求参数，
        # 避免实际接收渠道与 Click 关联快照中的 publisher_id 不一致。
        if target_publisher_id is not None:
            publisher_id = target_publisher_id
            click_association_data = _bind_publisher_target(
                click_association_data,
                target_publisher_id,
            )

        # 如果没有找到 publisher_id，跳过转发
        if not publisher_id:
            logger.debug("没有 Publisher ID，跳过转发")
            return None
        
        # CPS 决策按事件和目标 Publisher 绑定；重试/手动补发必须复用已保存快照。
        cps_decision = None
        cps_auth_headers = None
        cps_target_expected_origin = None
        if cps_decision_id is not None:
            decision_result = await db.execute(
                select(CPSForwardDecision)
                .where(CPSForwardDecision.id == cps_decision_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            cps_decision = decision_result.scalar_one_or_none()
            decision_advertiser_id = (
                getattr(conversion, "advertiser_id", None)
                or click_association_data.get("advertiser_id")
            )
            if not cps_decision_matches_conversion(
                cps_decision,
                conversion,
                publisher_id,
                decision_advertiser_id,
            ):
                raise RuntimeError("CPS 转发决策与当前转化/上下游配对身份不匹配，拒绝发送")
            # 普通 Worker 只允许首次 forward/pending。unknown 只能通过双人审批后的独立 Outbox，
            # 并在当前有效租约内显式传入 attempt ID + lease token 才能进入受控补发路径。
            if cps_retry_attempt_id is not None or cps_retry_lease_token is not None or cps_retry_lease_owner is not None or cps_retry_fencing_epoch is not None:
                if (
                    cps_retry_attempt_id is None
                    or cps_retry_lease_token is None
                    or cps_retry_lease_owner is None
                    or cps_retry_fencing_epoch is None
                    or int(cps_retry_fencing_epoch) < 1
                    or not cps_decision_requires_manual_review(cps_decision)
                    or len(cps_retry_lease_token) != 32
                    or not (1 <= len(cps_retry_lease_owner) <= 128)
                    or any(ord(ch) < 33 or ord(ch) > 126 for ch in cps_retry_lease_owner)
                ):
                    raise RuntimeError("CPS 受控补发租约参数无效，拒绝发送")
                try:
                    int(cps_retry_lease_token, 16)
                except ValueError as exc:
                    raise RuntimeError("CPS 受控补发租约 token 格式无效") from exc

                attempt_result = await db.execute(
                    select(CPSForwardRetryAttempt)
                    .where(CPSForwardRetryAttempt.id == cps_retry_attempt_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                retry_attempt = attempt_result.scalar_one_or_none()
                outbox_result = await db.execute(
                    select(CPSForwardRetryOutbox)
                    .where(
                        CPSForwardRetryOutbox.attempt_id == cps_retry_attempt_id,
                        CPSForwardRetryOutbox.status == "processing",
                        CPSForwardRetryOutbox.lease_token == cps_retry_lease_token,
                        CPSForwardRetryOutbox.lease_owner == cps_retry_lease_owner,
                        CPSForwardRetryOutbox.fencing_epoch == cps_retry_fencing_epoch,
                        CPSForwardRetryOutbox.lease_expires_at > get_app_now_sql_expression(),
                        CPSForwardRetryOutbox.dispatch_deadline_at > get_app_now_sql_expression(),
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                retry_outbox = outbox_result.scalar_one_or_none()
                review_result = await db.execute(
                    select(CPSForwardReviewAudit)
                    .where(CPSForwardReviewAudit.decision_id == cps_decision.id)
                    .order_by(CPSForwardReviewAudit.created_at.desc(), CPSForwardReviewAudit.id.desc())
                    .limit(1)
                )
                latest_review = review_result.scalars().first()
                if (
                    retry_attempt is None
                    or retry_attempt.decision_id != cps_decision.id
                    or retry_outbox is None
                    or int(retry_outbox.dispatch_count or 0) != 1
                    or not cps_retry_attempt_matches_decision(
                        retry_attempt, cps_decision, latest_review
                    )
                ):
                    raise RuntimeError("CPS 受控补发申请、最新证据或租约不匹配，拒绝发送")
            elif not cps_decision_allows_delivery(cps_decision):
                if cps_decision_requires_manual_review(cps_decision):
                    raise RuntimeError("CPS 下游投递结果未知，已暂停自动重发，需人工核对下游处理状态")
                raise RuntimeError(
                    "CPS 决策不是 forward/pending 状态，拒绝普通 Worker 重复投递"
                )
        if cps_decision and cps_decision.decision == "volume_deducted":
            logger.info("CPS 扣量决策命中，禁止向该渠道发送：conversion_id=%s publisher_id=%s", conversion.id, publisher_id)
            return None

        # 从缓存中获取渠道信息
        logger.info(f"获取渠道信息：publisher_id={publisher_id}")
        publisher = await CacheManager.get_cached_publisher(publisher_id, db)

        # CPS 必须绕过缓存读取最新目标配置，避免缓存旧值掩盖下游配置轮换。
        if cps_decision is not None:
            publisher = await db.get(Publisher, publisher_id, populate_existing=True)

        # CPS 转化源字段必须与首次决策摘要一致；历史快照缺失或数据漂移均停车。
        if cps_decision is not None:
            try:
                decision_snapshot = json.loads(cps_decision.rule_snapshot or "{}")
            except (TypeError, ValueError):
                decision_snapshot = {}
            if not isinstance(decision_snapshot, dict):
                decision_snapshot = {}
            expected_source = str(decision_snapshot.get("conversion_source_fingerprint") or "")
            actual_source = cps_conversion_source_fingerprint(conversion)
            if not expected_source or expected_source != actual_source:
                cps_decision.forward_status = "unknown"
                cps_decision.updated_at = get_app_now_naive()
                await db.commit()
                logger.critical(
                    "CPS 转化源数据与首次决策摘要不一致或摘要缺失，已在 HTTP 前停车：decision_id=%s publisher_id=%s",
                    cps_decision.id,
                    publisher_id,
                )
                raise RuntimeError("CPS 转化源数据与首次决策快照不一致，已停车并需人工核对")

        # CPS 点击归因上下文（包括 url_params）必须与首次决策一致；变化或摘要缺失均停车。
        if cps_decision is not None:
            try:
                decision_snapshot = json.loads(cps_decision.rule_snapshot or "{}")
            except (TypeError, ValueError):
                decision_snapshot = {}
            expected_click_association = str(
                decision_snapshot.get("click_association_fingerprint") or ""
            )
            actual_click_association = cps_click_association_fingerprint(
                click_association_data, publisher_id
            )
            if not expected_click_association or expected_click_association != actual_click_association:
                cps_decision.forward_status = "unknown"
                cps_decision.updated_at = get_app_now_naive()
                await db.commit()
                logger.critical(
                    "CPS 点击归因上下文与首次决策摘要不一致或摘要缺失，已在 HTTP 前停车：decision_id=%s publisher_id=%s",
                    cps_decision.id,
                    publisher_id,
                )
                raise RuntimeError("CPS 点击归因上下文与首次决策快照不一致，已停车并需人工核对")

        # 新决策从 AEAD 加密快照恢复首次目标配置，不读取当前 Publisher 的新 URL/方法。
        # 旧决策没有加密快照时仅保留历史指纹兼容校验；不猜测、不重定向历史投递。
        if cps_decision is not None:
            ciphertext = getattr(cps_decision, "target_snapshot_ciphertext", None)
            if ciphertext:
                try:
                    if not publisher or not publisher.is_active:
                        raise ValueError("CPS publisher is missing or inactive")
                    target_snapshot = decrypt_target_snapshot(
                        ciphertext,
                        str(cps_decision.target_snapshot_key_version or ""),
                        str(cps_decision.idempotency_key or ""),
                    )
                    decision_fingerprint = str(decision_snapshot.get("publisher_target_fingerprint") or "")
                    if target_snapshot.get("target_config_version") != decision_fingerprint:
                        raise ValueError("CPS encrypted target snapshot fingerprint mismatch")
                    expected_config_version = int(decision_snapshot.get("publisher_target_config_version") or 0)
                    if expected_config_version < 1 or int(target_snapshot.get("publisher_config_version") or 0) != expected_config_version:
                        raise ValueError("CPS encrypted target snapshot config version mismatch")
                    if target_snapshot.get("parameter_template_version") != "publisher-postback-v1":
                        raise ValueError("unsupported CPS parameter template version")
                    auth_ref = str(target_snapshot.get("auth_credential_ref") or "")
                    auth_version = str(target_snapshot.get("auth_credential_version") or "")
                    expected_auth_fingerprint = str(target_snapshot.get("auth_credential_fingerprint") or "")
                    if bool(auth_ref) != bool(auth_version):
                        raise ValueError("CPS auth credential reference/version mismatch")
                    cps_target_expected_origin = _cps_target_origin(
                        str(target_snapshot.get("url") or ""),
                        require_https=bool(auth_ref),
                    )
                    if auth_ref:
                        cps_auth_headers = resolve_cps_postback_auth_headers(auth_ref, auth_version)
                        actual_auth_fingerprint = cps_postback_credential_fingerprint(cps_auth_headers)
                        if not expected_auth_fingerprint or actual_auth_fingerprint != expected_auth_fingerprint:
                            raise ValueError("CPS auth credential version fingerprint mismatch")
                    elif expected_auth_fingerprint:
                        raise ValueError("CPS auth credential fingerprint has no reference")
                    # 不复制/修改 SQLAlchemy ORM 实体，避免浅拷贝共享 ORM state 导致快照值污染持久化配置。
                    publisher = SimpleNamespace(
                        publisher_name=publisher.publisher_name,
                        is_active=publisher.is_active,
                        postback_url=target_snapshot["url"],
                        postback_method=target_snapshot["method"],
                        postback_success_check=target_snapshot.get("success_check") or None,
                    )
                except Exception as exc:
                    cps_decision.forward_status = "unknown"
                    cps_decision.updated_at = get_app_now_naive()
                    await db.commit()
                    logger.critical(
                        "CPS 加密目标快照不可用，已在 HTTP 前停车：decision_id=%s reason=%s",
                        cps_decision.id,
                        type(exc).__name__,
                    )
                    raise RuntimeError("CPS 加密目标快照无法验证，已停车并需人工核对") from exc
            elif not _cps_target_fingerprint_matches(cps_decision, publisher):
                cps_decision.forward_status = "unknown"
                cps_decision.updated_at = get_app_now_naive()
                await db.commit()
                logger.critical(
                    "CPS 历史目标指纹不一致或快照缺失，已在 HTTP 前停车：decision_id=%s publisher_id=%s",
                    cps_decision.id,
                    publisher_id,
                )
                raise RuntimeError("CPS 历史目标配置无法验证，已停车并需人工核对")
            else:
                # 旧快照兼容只允许无认证引用的历史目标；禁止静默跳过新配置的认证 Header。
                legacy_auth_ref = str(getattr(publisher, "postback_auth_credential_ref", None) or "")
                legacy_auth_version = str(getattr(publisher, "postback_auth_credential_version", None) or "")
                if legacy_auth_ref or legacy_auth_version:
                    cps_decision.forward_status = "unknown"
                    cps_decision.updated_at = get_app_now_naive()
                    await db.commit()
                    raise RuntimeError("CPS 历史目标缺少认证密文快照，已停车")
                try:
                    cps_target_expected_origin = _cps_target_origin(
                        str(getattr(publisher, "postback_url", None) or "")
                    )
                except ValueError as exc:
                    cps_decision.forward_status = "unknown"
                    cps_decision.updated_at = get_app_now_naive()
                    await db.commit()
                    raise RuntimeError("CPS 历史目标 origin 无法验证，已停车") from exc

        # 检查渠道是否存在且有 postback_url
        if not publisher or not publisher.postback_url:
            logger.warning(f"渠道无 Postback URL：publisher_id={publisher_id}")
            return None
        
        # 检查渠道是否激活
        if not publisher.is_active:
            logger.warning(f"渠道未激活：publisher_id={publisher_id}")
            return None
        
        # 详细日志：渠道信息
        logger.info(f"=== 渠道信息 ===")
        logger.info(f"渠道名称: {publisher.publisher_name}")
        logger.info("已加载渠道 Postback URL 配置")
        logger.info(f"postback_method: {publisher.postback_method or 'GET'}")
        # 成功判定配置可能包含内部规则或敏感匹配值，日志只记录配置已加载，不输出原文。
        
        # ========== 第 2 步：准备数据 ==========
        # 转发前校验 ISO 4217；缺失时按统一规则 USD 兜底，非法历史值 fail-closed。
        forward_currency, _currency_source = resolve_currency(
            getattr(conversion, "currency", None),
            source=getattr(conversion, "currency_source", None),
        )
        # 构建转化数据字典
        # CPS 决策币种是财务快照的一部分；发送前再次校验持久化值，
        # 防止历史脏数据或人工数据库修改绕过入队时的 ISO 4217 校验。
        cps_decision_currency = (
            resolve_currency(
                cps_decision.currency,
                source=getattr(cps_decision, "currency_source", None),
            )[0]
            if cps_decision is not None
            else forward_currency
        )
        conversion_data = {
            'conversion_id': conversion.conversion_id,  # 转化 ID
            'payout': cps_decision.final_amount if cps_decision else conversion.payout,  # CPS 只覆盖该下游的转发金额
            'currency': cps_decision_currency,  # 金额币种
            '_include_zero_payout': bool(cps_decision),
            'event_name': conversion.event_name,  # 事件名称
            'event_value': conversion.event_value,  # 事件值
            'ip': conversion.ip,  # IP 地址
        }
        
        # 详细日志：转化数据
        logger.info(f"=== 转化数据 ===")
        logger.info("转化数据字段数：%s", len(conversion_data))
        logger.info("转发金额已从 CPS 决策快照绑定：%s", cps_decision is not None)
        logger.info(f"event_name: {conversion_data.get('event_name')}")
        
        # ========== 第 3 步：构建 URL ==========
        base_url = publisher.postback_url  # 渠道的 postback URL
        
        # 详细日志：URL 构建过程
        logger.info(f"=== URL 构建过程 ===")
        logger.info("开始解析渠道 Postback URL 配置")
        
        # 合并数据用于占位符替换
        url_data = {**conversion_data, **click_association_data}
        # 解析 URL 中的占位符
        resolved_url = PlaceholderResolver.resolve(base_url, url_data)
        logger.info("Postback URL 占位符解析完成")
        
        # 构建最终的 postback URL，添加必要的参数
        final_url, params = UrlBuilder.build_postback_url(
            resolved_url,
            conversion_data,
            click_association_data
        )
        logger.info("Postback 目标 URL 构建完成")
        logger.info("Postback 请求参数字段数：%s", len(params or {}))
        
        # ========== 第 4 步：发送 HTTP 请求 ==========
        # 获取渠道配置的请求方法，默认为 GET
        method = publisher.postback_method or 'GET'
        
        # 详细日志：请求准备
        logger.info(f"=== 请求准备 ===")
        logger.info(f"请求方法: {method}")
        
        # 准备请求参数
        request_params = None  # GET 请求参数
        json_data = None  # POST 请求的 JSON 数据
        
        if method.upper() == 'POST':
            # 对于 POST 请求，构建 JSON 数据
            json_data = {}
            
            # 从 conversion_data 中提取数据
            if conversion_data.get('payout') or conversion_data.get('_include_zero_payout'):
                json_data['payout'] = conversion_data['payout']
            json_data['currency'] = conversion_data['currency']
            if conversion_data.get('conversion_id'):
                json_data['conversion_id'] = conversion_data['conversion_id']
            if conversion_data.get('event_name'):
                json_data['event_name'] = conversion_data['event_name']
            
            # 从 click_association 中提取数据，优先使用 url_params
            url_params = click_association_data.get('url_params', {})
            cid = scalar_query_value(url_params.get('click_id')) or click_association_data.get(
                'click_id'
            )
            if cid:
                json_data['clickid'] = str(cid)
                json_data['click_id'] = str(cid)

            oid = scalar_query_value(url_params.get('offer_id')) or click_association_data.get(
                'offer_id'
            )
            if oid is not None:
                json_data['offer_id'] = str(oid)
            
            logger.info("POST JSON 字段数：%s", len(json_data or {}))
        else:
            # UrlBuilder 已将参数编码进 final_url；再次传入 params 会被 HTTPX 合并，造成重复查询参数。
            # 保留 params 仅用于脱敏日志，不作为第二份请求参数发送。
            request_params = None
            logger.info("GET 参数字段数：%s", len(params or {}))
        
        # 详细日志：发送请求
        logger.info(f"=== 发送 HTTP 请求 ===")
        logger.info("开始向配置的下游主机发送请求")
        
        # CPS 发送前先持久化 unknown 标记：若进程在 HTTP 前后崩溃，恢复 Worker 会暂停自动重发。
        # 这是保守的 at-most-once 保护；可能牺牲自动补发，但避免超时/崩溃窗口造成重复结算。
        if cps_decision:
            cps_decision.forward_status = "unknown"
            cps_decision.updated_at = get_app_now_naive()
            await db.commit()
            await db.refresh(cps_decision)

        # 认证 Header 仅允许发送到 HTTPS 原始目标；不跟随重定向，避免跨主机泄漏凭据。
        if cps_decision is not None:
            try:
                final_origin = _cps_target_origin(
                    final_url,
                    require_https=bool(cps_auth_headers),
                )
            except ValueError as exc:
                raise RuntimeError("CPS Postback final origin is not safe") from exc
            if final_origin != cps_target_expected_origin:
                raise RuntimeError("CPS Postback origin changed after placeholder resolution")

        # 发送 HTTP 请求
        success, status_code, response_content = await HttpClient.send_request(
            url=final_url,
            method=method,
            params=request_params,
            json_data=json_data,
            headers=cps_auth_headers,
            allow_redirects=cps_decision is None,
        )
        
        # 详细日志：请求结果
        logger.info(f"=== 请求结果 ===")
        logger.info(f"请求成功: {success}")
        logger.info(f"状态码: {status_code}")
        logger.info("下游响应已接收：body_length=%s", len(response_content or ""))
        
        # ========== 第 5 步：检查转发结果 ==========
        # 获取渠道配置的成功检查规则
        success_check_config = publisher.postback_success_check
        # 检查转发是否成功
        check_success, check_message = SuccessChecker.check(
            status_code=status_code,
            response_content=response_content,
            success_check_config=success_check_config
        )
        
        # 最终成功状态：请求成功且检查通过
        final_success = success and check_success
        
        # ========== 第 6 步：记录转发日志 ==========
        # 创建转发日志记录
        forward_log = PostbackForwardLog(
            conversion_id=conversion.id,  # 转化 ID
            product_id=conversion.product_id,  # 产品 ID
            publisher_id=publisher_id,  # 渠道 ID
            # 仅保存配置模板；实际 URL 可能已展开 click_id/email 等个人数据。
            downstream_url=_redact_cps_target_url_for_log(base_url) if cps_decision else base_url,
            request_method=method,
            # 请求值和响应正文可能回显个人信息，转发日志仅保留字段数量。
            request_data=_safe_forward_log_request_summary(json_data),
            request_params=_safe_forward_log_request_summary(
                request_params if request_params is not None else params
            ),
            response_status=status_code,
            response_body=None,
            success=final_success,  # 是否成功
            error_message="下游响应未满足成功检查规则" if not final_success else None,  # 脱敏错误信息
            created_at=get_app_now_naive(),  # 创建时间
            completed_at=get_app_now_naive()  # 完成时间
        )
        
        # 添加到数据库
        db.add(forward_log)
        if cps_decision:
            cps_decision.forward_status = cps_delivery_result_status(
                final_success,
                status_code,
            )
            cps_decision.updated_at = get_app_now_naive()
        await db.flush()
        
        logger.info(
            f"Postback 转发完成：conversion_id={conversion.id}, "
            f"publisher_id={publisher_id}, success={final_success}"
        )

        if not final_success and cps_decision is None:
            # 普通 Publisher 沿用既有自动重试；CPS 在目标配置快照和受控补发完成前禁止自动重试。
            # 即使收到 4xx，也不能仅凭 HTTP 状态推断业务副作用绝未发生。
            await PostbackForwarder._enqueue_publisher_forward_retry(
                db=db,
                conversion=conversion,
                publisher_id=publisher_id,
                downstream_url=final_url,
                method=method,
                params=params,
                json_data=json_data if method.upper() == "POST" else None,
            )
        elif not final_success and cps_decision is not None:
            logger.critical(
                "CPS 下游回传失败，已停车且不自动重发：conversion_id=%s publisher_id=%s decision_id=%s",
                conversion.id,
                publisher_id,
                cps_decision.id,
            )
        
        # ========== 第 7 步：发送通知（失败和成功时） ==========
        if not final_success:
            # 发送转发失败通知
            await PostbackForwarder._send_failure_notification(
                conversion=conversion,
                publisher=publisher,
                status_code=status_code,
                response_content=None if cps_decision is not None else response_content,
                check_message="CPS 下游响应检查未通过" if cps_decision is not None else check_message,
                db=db
            )
        else:
            # 发送转发成功通知（如果启用）
            await PostbackForwarder._send_success_notification(
                conversion=conversion,
                publisher=publisher,
                status_code=status_code,
                response_content=None if cps_decision is not None else response_content,
                db=db
            )

        # 返回真实转发日志，让手动补发入口区分跳过、成功和下游失败。
        return forward_log

    
    @staticmethod
    async def _send_failure_notification(
        conversion: PostbackConversion,
        publisher: Publisher,
        status_code: int,
        response_content: str,
        check_message: str,
        db: AsyncSession
    ):
        """发送转发失败通知"""
        try:
            # 查询管理员通知配置
            admin_config_result = await db.execute(
                select(AdminNotificationConfig).where(AdminNotificationConfig.id == 1)
            )
            admin_config = admin_config_result.scalars().first()
            
            # 检查是否启用了 Telegram 通知且配置了聊天 ID
            if (
                admin_config
                and admin_config.telegram_enabled
                and admin_config.notify_forward_failure
                and admin_config.telegram_chat_id
            ):
                # 构建通知消息
                msg_lines = [
                    "❌ Postback 转发失败",
                    "",
                    f"平台：{conversion.platform}",
                    f"转化记录 ID: {conversion.id}",
                    f"渠道：{publisher.publisher_name}",
                    f"状态码：{status_code}",
                    "检查结果：转发失败，请在受控系统查看脱敏详情",
                    "",
                    "响应正文：已省略（可能包含个人信息）"
                ]
                
                # 通知异步旁路发送，不能让 Telegram 限流/网络重试延长队列租约。
                _schedule_admin_notification(
                    message="\n".join(msg_lines),
                    telegram_chat_id=admin_config.telegram_chat_id,
                    notification_type='forward_failure',
                )
                
        except Exception as e:
            # 记录发送通知失败的错误
            logger.warning("发送转发失败通知失败：%s", type(e).__name__)
    
    @staticmethod
    async def _send_success_notification(
        conversion: PostbackConversion,
        publisher: Publisher,
        status_code: int,
        response_content: str,
        db: AsyncSession
    ):
        """发送转发成功通知"""
        try:
            # 查询管理员通知配置
            admin_config_result = await db.execute(
                select(AdminNotificationConfig).where(AdminNotificationConfig.id == 1)
            )
            admin_config = admin_config_result.scalars().first()
            
            # 检查是否启用了 Telegram 通知且配置了聊天 ID，并且启用了转发成功通知
            if (
                admin_config
                and admin_config.telegram_enabled
                and admin_config.notify_forward_success
                and admin_config.telegram_chat_id
            ):
                # 构建通知消息
                msg_lines = [
                    "✅ Postback 转发成功",
                    "",
                    f"平台：{conversion.platform}",
                    f"转化记录 ID: {conversion.id}",
                    f"渠道：{publisher.publisher_name}",
                    f"状态码：{status_code}",
                    "",
                    "响应正文：已省略（可能包含个人信息）"
                ]
                
                # 通知异步旁路发送，不能让 Telegram 限流/网络重试延长队列租约。
                _schedule_admin_notification(
                    message="\n".join(msg_lines),
                    telegram_chat_id=admin_config.telegram_chat_id,
                    notification_type='forward_success',
                )
                
        except Exception as e:
            # 记录发送通知失败的错误
            logger.warning("发送转发成功通知失败：%s", type(e).__name__)

    @staticmethod
    async def forward_to_product(
        conversion: PostbackConversion,
        db: AsyncSession,
        click_association: Optional[Dict[str, Any]] = None,
        target_product_id: Optional[int] = None,
    ) -> None:
        """
        将转化数据转发到产品配置的下游 Postback URL（追加于渠道转发之外）。

        仅当 conversion.product_id 存在且产品配置了 downstream_postback_url 时执行。
        """
        # 队列任务使用持久化的目标 ID；不得因 conversion 当前关联变化而改投其它产品。
        product_id = (
            target_product_id
            if target_product_id is not None
            else conversion.product_id
        )
        if not product_id:
            logger.debug("转化无 product_id，跳过产品级转发")
            return

        logger.info(
            "开始产品级 Postback 转发：conversion_id=%s product_id=%s",
            conversion.id,
            product_id,
        )

        product = await CacheManager.get_cached_product(product_id, db)
        if not product or not product.downstream_postback_url:
            logger.debug(
                "产品无下游 Postback URL，跳过：product_id=%s",
                product_id,
            )
            return
        if not product.is_active:
            logger.warning(
                "产品未激活，跳过产品级转发：product_id=%s",
                product_id,
            )
            return

        click_association_data = {}
        if click_association:
            click_association_data = build_click_association_payload(click_association)
        elif conversion.click_id:
            from app.core.postback.transformers.click_associator import ClickAssociator
            click_association = await ClickAssociator.associate(conversion.click_id, db)
            if click_association:
                click_association_data = build_click_association_payload(click_association)

        conversion_data = {
            'conversion_id': conversion.conversion_id,
            'payout': conversion.payout,
            'event_name': conversion.event_name,
            'event_value': conversion.event_value,
            'ip': conversion.ip,
        }

        base_url = product.downstream_postback_url
        url_data = {**conversion_data, **click_association_data}
        resolved_url = PlaceholderResolver.resolve(base_url, url_data)
        final_url, params = UrlBuilder.build_postback_url(
            resolved_url,
            conversion_data,
            click_association_data,
        )

        method = product.downstream_postback_method or 'GET'
        request_params = None
        json_data = None

        if method.upper() == 'POST':
            json_data = {}
            if conversion_data.get('payout'):
                json_data['payout'] = conversion_data['payout']
            if conversion_data.get('conversion_id'):
                json_data['conversion_id'] = conversion_data['conversion_id']
            if conversion_data.get('event_name'):
                json_data['event_name'] = conversion_data['event_name']
            url_params = click_association_data.get('url_params', {})
            cid = scalar_query_value(url_params.get('click_id')) or click_association_data.get(
                'click_id'
            )
            if cid:
                json_data['clickid'] = str(cid)
                json_data['click_id'] = str(cid)
            oid = scalar_query_value(url_params.get('offer_id')) or click_association_data.get(
                'offer_id'
            )
            if oid is not None:
                json_data['offer_id'] = str(oid)
        else:
            # UrlBuilder 已将参数编码进 final_url；避免 HTTPX 再次合并 params 造成重复键。
            request_params = None

        success, status_code, response_content = await HttpClient.send_request(
            url=final_url,
            method=method,
            params=request_params,
            json_data=json_data,
        )

        check_success, check_message = SuccessChecker.check(
            status_code=status_code,
            response_content=response_content,
            success_check_config=product.downstream_postback_success_check,
        )
        final_success = success and check_success

        forward_log = PostbackForwardLog(
            conversion_id=conversion.id,
            product_id=product_id,
            publisher_id=None,
            # 不保存展开后的个人数据 URL、请求参数值或下游响应正文。
            downstream_url=base_url,
            request_method=method,
            request_data=_safe_forward_log_request_summary(json_data),
            request_params=_safe_forward_log_request_summary(
                request_params if request_params is not None else params
            ),
            response_status=status_code,
            response_body=None,
            success=final_success,
            error_message="下游响应未满足成功检查规则" if not final_success else None,
            created_at=get_app_now_naive(),
            completed_at=get_app_now_naive(),
        )
        db.add(forward_log)
        await db.flush()

        logger.info(
            "产品级 Postback 转发完成：conversion_id=%s, product_id=%s, success=%s",
            conversion.id,
            product_id,
            final_success,
        )

        if not final_success:
            await PostbackForwarder._enqueue_product_forward_retry(
                db=db,
                conversion=conversion,
                product_id=product_id,
                downstream_url=final_url,
                method=method,
                params=params,
                json_data=json_data if method.upper() == "POST" else None,
            )

    @staticmethod
    async def _enqueue_publisher_forward_retry(
        db: AsyncSession,
        conversion: PostbackConversion,
        publisher_id: int,
        downstream_url: str,
        method: str,
        params: Optional[Dict[str, Any]],
        json_data: Optional[Dict[str, Any]],
        cps_decision_id: Optional[int] = None,
    ) -> None:
        """转发失败时写入重试队列，由定时任务指数退避重试。"""
        try:
            # 对同一 conversion 加行锁，使并发首次入队的去重查询串行执行。
            if not await _lock_conversion_for_queue_enqueue(db, conversion.id):
                logger.warning(
                    "转发入队跳过：转化记录不存在: conversion_id=%s",
                    conversion.id,
                )
                return
            existing = await db.execute(
                select(PostbackForwardQueue).where(
                    PostbackForwardQueue.conversion_id == conversion.id,
                    PostbackForwardQueue.publisher_id == publisher_id,
                )
                # 使用当前读：在 MySQL REPEATABLE READ 下，普通 SELECT 可能沿用
                # 等待行锁前建立的旧快照，看不到刚由前一个事务提交的队列记录。
                .with_for_update()
            )
            if existing.scalars().first():
                logger.debug(
                    "转发重试队列已存在: conversion_id=%s publisher_id=%s",
                    conversion.id,
                    publisher_id,
                )
                return

            task = PostbackForwardQueue(
                conversion_id=conversion.id,
                product_id=None,
                publisher_id=publisher_id,
                cps_decision_id=cps_decision_id,
                # process_single_task 不读取这些载荷，而是根据 conversion 和目标当前配置重建请求。
                # 不在长期重试队列重复保存已展开 click_id/IP 等敏感值。
                downstream_url=FORWARD_QUEUE_REBUILD_MARKER,
                request_method=method,
                request_params=None,
                request_data=None,
                retry_count=0,
                next_retry_time=get_app_now_naive(),
            )
            db.add(task)
            await db.flush()
            logger.info(
                "转发失败已入重试队列: conversion_id=%s publisher_id=%s",
                conversion.id,
                publisher_id,
            )
            import asyncio
            from app.scheduler_module.tasks.forward_tasks import trigger_forward_processing

            asyncio.create_task(trigger_forward_processing())
        except Exception as exc:
            logger.error(
                "入队转发重试失败：conversion_record_id=%s error_type=%s",
                conversion.id,
                type(exc).__name__,
            )

    @staticmethod
    async def _enqueue_product_forward_retry(
        db: AsyncSession,
        conversion: PostbackConversion,
        product_id: int,
        downstream_url: str,
        method: str,
        params: Optional[Dict[str, Any]],
        json_data: Optional[Dict[str, Any]],
    ) -> None:
        """产品级转发失败时写入重试队列。"""
        try:
            # 与渠道级共用转化主记录锁，避免不同消费者同时插入重复产品任务。
            if not await _lock_conversion_for_queue_enqueue(db, conversion.id):
                logger.warning(
                    "产品级转发入队跳过：转化记录不存在: conversion_id=%s",
                    conversion.id,
                )
                return
            existing = await db.execute(
                select(PostbackForwardQueue).where(
                    PostbackForwardQueue.conversion_id == conversion.id,
                    PostbackForwardQueue.product_id == product_id,
                    PostbackForwardQueue.publisher_id.is_(None),
                )
                # 与渠道级查询一样必须读取最新已提交状态，避免旧快照导致重复插入。
                .with_for_update()
            )
            if existing.scalars().first():
                logger.debug(
                    "产品级转发重试队列已存在: conversion_id=%s product_id=%s",
                    conversion.id,
                    product_id,
                )
                return

            task = PostbackForwardQueue(
                conversion_id=conversion.id,
                product_id=product_id,
                publisher_id=None,
                # process_single_task 不读取这些载荷，而是根据 conversion 和目标当前配置重建请求。
                # 不在长期重试队列重复保存已展开 click_id/IP 等敏感值。
                downstream_url=FORWARD_QUEUE_REBUILD_MARKER,
                request_method=method,
                request_params=None,
                request_data=None,
                retry_count=0,
                next_retry_time=get_app_now_naive(),
            )
            db.add(task)
            await db.flush()
            logger.info(
                "产品级转发失败已入重试队列: conversion_id=%s product_id=%s",
                conversion.id,
                product_id,
            )
            import asyncio
            from app.scheduler_module.tasks.forward_tasks import trigger_forward_processing

            asyncio.create_task(trigger_forward_processing())
        except Exception as exc:
            logger.error(
                "入队产品级转发重试失败：conversion_record_id=%s error_type=%s",
                conversion.id,
                type(exc).__name__,
            )


# 向后兼容：导入 select
from sqlalchemy import select
