"""
Postback 通知补发命令。
"""
import logging
from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.errors import ErrorCode
from app.core.exceptions import raise_api_exception
from app.core.postback.forwarder import PostbackForwarder
from app.models.models import PostbackConversion, PostbackForwardLog, CPSForwardDecision, User, UserRole
from app.services.notification.helpers import (
    assert_conversion_resend_access,
    get_user_client_ids,
)

logger = logging.getLogger(__name__)


class ResendNotificationCommand:
    """转化 Postback 补发（单条 / 批量 / 基于转发日志）。"""

    def __init__(self, db: AsyncSession):
        self.db = db


    async def _forward_conversion_targets(self, conversion, publisher_id: int | None = None):
        """CPS 事件按已冻结决策逐目标补发；无 CPS 决策时保持旧行为。"""
        if getattr(conversion, "platform", None) and getattr(conversion, "conversion_id", None):
            query = select(CPSForwardDecision).where(
                CPSForwardDecision.platform == conversion.platform,
                CPSForwardDecision.conversion_id == conversion.conversion_id,
                CPSForwardDecision.event_name == (getattr(conversion, "event_name", None) or ""),
                CPSForwardDecision.advertiser_id == getattr(conversion, "advertiser_id", None),
            )
            if publisher_id is not None:
                query = query.where(CPSForwardDecision.publisher_id == publisher_id)
            decisions = (await self.db.execute(query.order_by(CPSForwardDecision.publisher_id))).scalars().all()
        else:
            decisions = []
        decisions = decisions or []
        if decisions:
            logs = []
            for decision in decisions:
                if decision.decision == "volume_deducted":
                    continue
                try:
                    log = await PostbackForwarder.forward_to_publisher(
                        conversion=conversion,
                        db=self.db,
                        target_publisher_id=decision.publisher_id,
                        cps_decision_id=decision.id,
                    )
                    if log is not None:
                        logs.append(log)
                    else:
                        logs.append(type("CPSForwardFailure", (), {"id": None, "success": False})())
                except Exception as exc:
                    logger.error(
                        "CPS 人工补发目标失败，继续处理其他下游：publisher_id=%s error_type=%s",
                        decision.publisher_id,
                        type(exc).__name__,
                    )
                    logs.append(type("CPSForwardFailure", (), {"id": None, "success": False})())
            return logs, True

        if publisher_id is None:
            log = await PostbackForwarder.forward_to_publisher(
                conversion=conversion,
                db=self.db,
            )
        else:
            log = await PostbackForwarder.forward_to_publisher(
                conversion=conversion,
                db=self.db,
                target_publisher_id=publisher_id,
            )
        return ([log] if log is not None else []), False

    async def resend_conversion(
        self,
        conversion_id: int,
        current_user: User,
    ) -> Dict[str, Any]:
        conversion = (
            await self.db.execute(
                select(PostbackConversion).where(PostbackConversion.id == conversion_id)
            )
        ).scalars().first()

        if not conversion:
            raise_api_exception(
                ErrorCode.RESOURCE_NOT_FOUND,
                detail=f"转化记录ID {conversion_id} 不存在",
            )

        await assert_conversion_resend_access(self.db, current_user, conversion)

        try:
            forward_logs, has_cps_decisions = await self._forward_conversion_targets(conversion)
            if not forward_logs and not has_cps_decisions:
                raise_api_exception(
                    ErrorCode.OPERATION_FAILED,
                    detail="未找到可用渠道或有效的 Postback 配置，未执行补发",
                )
            if not forward_logs:
                return {
                    "message": "该事件已命中 CPS 扣量规则，无需向下游补发",
                    "conversion_id": conversion_id,
                    "success": True,
                    "forward_log_ids": [],
                    "target_count": 0,
                }
            success = all(bool(item.success) for item in forward_logs)
            logger.info("用户 %s 补发转化通知: conversion_id=%s targets=%s", current_user.id, conversion_id, len(forward_logs))
            return {
                "message": "通知已补发" if success else "部分下游未确认成功，已记录失败结果",
                "conversion_id": conversion_id,
                "success": success,
                "forward_log_id": forward_logs[0].id,
                "forward_log_ids": [item.id for item in forward_logs],
                "target_count": len(forward_logs),
            }
        except HTTPException:
            raise
        except Exception as e:
            error_msg = self._extract_error_message(e)
            logger.error(
                "补发转化通知失败: conversion_id=%s, error=%s",
                conversion_id,
                error_msg,
                exc_info=True,
            )
            raise_api_exception(
                ErrorCode.OPERATION_FAILED,
                detail=f"补发通知失败: {error_msg}",
            )

    async def resend_from_forward_log(
        self,
        forward_log_id: int,
        current_user: User,
    ) -> Dict[str, Any]:
        if current_user.role != UserRole.ADMIN:
            raise_api_exception(
                ErrorCode.FORBIDDEN,
                detail="仅管理员可访问此接口",
            )

        try:
            forward_log = (
                await self.db.execute(
                    select(PostbackForwardLog).where(PostbackForwardLog.id == forward_log_id)
                )
            ).scalars().first()
            if not forward_log:
                raise_api_exception(
                    ErrorCode.RESOURCE_NOT_FOUND,
                    detail=f"转发日志ID {forward_log_id} 不存在",
                )

            conversion = (
                await self.db.execute(
                    select(PostbackConversion).where(
                        PostbackConversion.id == forward_log.conversion_id
                    )
                )
            ).scalars().first()
            if not conversion:
                raise_api_exception(
                    ErrorCode.RESOURCE_NOT_FOUND,
                    detail=f"转化记录ID {forward_log.conversion_id} 不存在",
                )

            forward_logs, has_cps_decisions = await self._forward_conversion_targets(
                conversion, publisher_id=getattr(forward_log, "publisher_id", None)
            )
            if not forward_logs and not has_cps_decisions:
                raise_api_exception(
                    ErrorCode.OPERATION_FAILED,
                    detail="未找到可用渠道或有效的 Postback 配置，未执行补发",
                )
            if not forward_logs:
                return {
                    "message": "该目标已命中 CPS 扣量规则，未执行补发",
                    "forward_log_id": forward_log_id,
                    "conversion_id": forward_log.conversion_id,
                    "success": True,
                    "new_forward_log_id": None,
                }
            new_forward_log = forward_logs[0]
            logger.info(
                "用户 %s 基于转发日志补发通知: forward_log_id=%s, conversion_id=%s",
                current_user.id,
                forward_log_id,
                forward_log.conversion_id,
            )
            return {
                "message": (
                    "通知已补发"
                    if new_forward_log.success
                    else "下游未确认成功，已记录失败结果"
                ),
                "forward_log_id": forward_log_id,
                "conversion_id": forward_log.conversion_id,
                "success": bool(new_forward_log.success),
                "new_forward_log_id": new_forward_log.id,
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(
                "基于转发日志补发通知失败: forward_log_id=%s, error=%s",
                forward_log_id,
                str(e),
                exc_info=True,
            )
            raise_api_exception(
                ErrorCode.OPERATION_FAILED,
                detail=f"补发通知失败: {str(e)}",
            )

    async def batch_resend_conversions(
        self,
        conversion_ids: List[int],
        current_user: User,
    ) -> Dict[str, Any]:
        if not isinstance(conversion_ids, list):
            raise_api_exception(
                ErrorCode.VALIDATION_ERROR,
                detail="conversion_ids 必须是数组格式",
            )
        if not conversion_ids:
            raise_api_exception(
                ErrorCode.VALIDATION_ERROR,
                detail="转化记录ID列表不能为空",
            )
        if any(
            not isinstance(conversion_id, int)
            or isinstance(conversion_id, bool)
            or conversion_id < 1
            for conversion_id in conversion_ids
        ):
            raise_api_exception(
                ErrorCode.VALIDATION_ERROR,
                detail="conversion_ids 只能包含正整数",
            )
        if len(set(conversion_ids)) != len(conversion_ids):
            raise_api_exception(
                ErrorCode.VALIDATION_ERROR,
                detail="conversion_ids 不能包含重复的转化记录ID",
            )
        if len(conversion_ids) > 50:
            raise_api_exception(
                ErrorCode.VALIDATION_ERROR,
                detail="批量操作最多支持50条记录",
            )

        success_count = 0
        failed_count = 0
        failed_items = []

        # 一次读取用户全部启用 Client，避免逐条补发重复查询并漏掉多主体。
        user_client_ids = None
        if current_user.role != UserRole.ADMIN:
            user_client_ids = set(await get_user_client_ids(self.db, current_user))

        conversions_by_id = {
            c.id: c
            for c in (
                await self.db.execute(
                    select(PostbackConversion).where(
                        PostbackConversion.id.in_(conversion_ids)
                    )
                )
            ).scalars().all()
        }

        for conversion_id in conversion_ids:
            try:
                conversion = conversions_by_id.get(conversion_id)
                if not conversion:
                    failed_items.append({
                        "conversion_id": conversion_id,
                        "error": f"转化记录ID {conversion_id} 不存在",
                    })
                    failed_count += 1
                    continue

                if (
                    user_client_ids is not None
                    and conversion.client_id not in user_client_ids
                ):
                    failed_items.append({
                        "conversion_id": conversion_id,
                        "error": "无权补发该转化记录的通知",
                    })
                    failed_count += 1
                    continue

                forward_logs, has_cps_decisions = await self._forward_conversion_targets(conversion)
                if not forward_logs and has_cps_decisions:
                    success_count += 1
                    continue
                if not forward_logs:
                    failed_items.append({
                        "conversion_id": conversion_id,
                        "error": "未找到可用渠道或有效的 Postback 配置，未执行补发",
                    })
                    failed_count += 1
                    continue
                failed_logs = [item for item in forward_logs if not item.success]
                if failed_logs:
                    failed_items.append({
                        "conversion_id": conversion_id,
                        "error": "一个或多个下游未确认成功",
                        "forward_log_id": next((item.id for item in failed_logs if item.id is not None), None),
                        "forward_log_ids": [item.id for item in failed_logs if item.id is not None],
                    })
                    failed_count += 1
                    continue
                logger.info(
                    "用户 %s 批量补发转化通知: conversion_id=%s targets=%s",
                    current_user.id,
                    conversion_id,
                    len(forward_logs),
                )
                success_count += 1
            except Exception as e:
                failed_items.append({
                    "conversion_id": conversion_id,
                    "error": self._extract_error_message(e),
                })
                failed_count += 1
                logger.error(
                    "批量补发转化通知失败: conversion_id=%s, error=%s",
                    conversion_id,
                    self._extract_error_message(e),
                    exc_info=True,
                )

        return {
            "message": f"批量补发完成，成功 {success_count} 条，失败 {failed_count} 条",
            "success_count": success_count,
            "failed_count": failed_count,
            "failed_items": failed_items,
        }

    @staticmethod
    def _extract_error_message(exc: Exception) -> str:
        if hasattr(exc, "detail"):
            detail = exc.detail
            if isinstance(detail, dict):
                return detail.get("detail", detail.get("message", str(exc)))
            return str(detail)
        return str(exc)
