"""
Postback 回调接收入口服务。

功能说明：
- 解析 HTTP 请求中的 Postback 原始参数（query/body）
- 补充客户端 IP 后委托 ``PostbackProcessor`` 完成校验、入库与下游转发
- 对上游广告主返回固定 plain text「ok」，符合常见 S2S 回调约定

在系统中的位置：
- 被 ``app.api_v1`` Postback 公开回调路由调用

注意事项：
1. 响应须快速返回，耗时逻辑（通知、转发）应异步或后台执行
2. 可恢复错误返回 5xx 促使上游重试；业务拒绝（重复、校验失败）仍返回 200 ok
"""
import logging

from fastapi import HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.postback import PostbackProcessor
from app.core.postback.request_parser import (
    collect_postback_raw_data,
    PostbackPayloadTooLarge,
    UnsupportedPostbackContentType,
)
from app.core.utils import get_client_ip

logger = logging.getLogger(__name__)

# 返回给上游的通用重试提示（不泄露内部细节）
_POSTBACK_RETRY_HINT = "Postback processing failed, please retry"


def raise_if_postback_retryable(result: dict) -> None:
    """S2S 可恢复失败 → HTTP 503，促使上游重试。"""
    if result.get("success") is False and result.get("retryable", True):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            # 上游只需要知道可重试，不应收到内部异常、SQL 细节或可能包含 PII 的错误文本。
            detail=_POSTBACK_RETRY_HINT,
        )


def build_postback_ok_response() -> Response:
    """S2S 成功响应：固定 plain text ok。"""
    return Response(
        content="ok",
        media_type="text/plain; charset=utf-8",
        status_code=200,
    )


class PostbackReceiveService:
    """通用 Postback 回调接收入口，按 platform 路由至统一处理流水线。"""

    async def receive_postback(
            self,
            request: Request,
            platform: str,
            db: AsyncSession,
    ):
        """
        接收并处理指定平台的 Postback 回调。

        Args:
            request: FastAPI 请求对象，用于解析参数与 IP。
            platform: 平台标识（如 bft、各广告主 slug），传入 PostbackProcessor。
            db: 异步数据库会话。

        Returns:
            text/plain 响应，内容为「ok」，HTTP 200。
        """
        try:
            raw_data = await collect_postback_raw_data(request)
            # request_ip 仅用于服务端来源识别、IP 白名单和限流；不要注入为回调声明的用户/点击 IP。
            # 否则非白名单请求会把同一个来源 IP 同时写入 ip 与 request_ip，混淆字段语义并扩大 PII 副本。
            client_ip = get_client_ip(request)

            result = await PostbackProcessor.process(
                platform=platform,
                raw_data=raw_data,
                db=db,
                request_ip=client_ip,
            )
            if result.get("forbidden") is True:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CPS source IP is not allowed")
            raise_if_postback_retryable(result)
            return build_postback_ok_response()
        except HTTPException:
            raise
        except PostbackPayloadTooLarge:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Postback request exceeds the accepted size or field limit",
            )
        except UnsupportedPostbackContentType:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="Unsupported Postback content type",
            )
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Postback request payload",
            )
        except Exception as e:
            # 异常消息/SQL 参数可能包含 click_id、IP、邮箱等原始数据，不写入应用日志。
            logger.error(
                "接收 PostBack 回调失败：exception_type=%s",
                type(e).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_POSTBACK_RETRY_HINT,
            ) from e


postback_receive_service = PostbackReceiveService()
ReceiveHandler = PostbackReceiveService
receive_handler = postback_receive_service
