"""
HTTP 客户端

发送 Postback HTTP 请求。发请求前与重定向链上均做 SSRF 校验，避免打到内网/元数据地址。
"""
import asyncio
import logging
from typing import Dict, Any, Optional, Tuple
import httpx

from app.core.ssrf_guard import (
    SSRFForbiddenError,
    resolve_public_ip,
)

logger = logging.getLogger(__name__)


class _PinnedDNSAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """
    DNS 固定传输层：连接前再次解析并校验，然后把 TCP 目标固定为该 IP。

    HTTP Host 与 TLS SNI 仍使用原始域名；禁用 keep-alive，避免不同域名解析到同一 IP
    时错误复用 TLS 连接。每次重定向都会经过该传输层重新解析和校验。
    """

    def __init__(self, delegate: Optional[httpx.AsyncBaseTransport] = None):
        self._delegate = delegate or httpx.AsyncHTTPTransport(
            trust_env=False,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        original_url = request.url
        original_sni = request.extensions.get("sni_hostname")
        original_host = original_url.host

        if original_url.scheme not in ("http", "https") or not original_host:
            raise SSRFForbiddenError("仅允许带主机名的 HTTP/HTTPS 出站 URL")

        # 连接前最后一刻只解析一次并固定 IP，避免重复 DNS 查询及校验/连接竞态。
        pinned_ip = await asyncio.to_thread(resolve_public_ip, original_host)
        if original_url.scheme == "https":
            request.extensions["sni_hostname"] = original_host
        request.url = original_url.copy_with(host=pinned_ip)

        try:
            return await self._delegate.handle_async_request(request)
        finally:
            # 让 HTTPX 的响应/重定向仍以原始 URL 为基准，而不是 IP URL。
            request.url = original_url
            if original_sni is None:
                request.extensions.pop("sni_hostname", None)
            else:
                request.extensions["sni_hostname"] = original_sni

    async def aclose(self) -> None:
        await self._delegate.aclose()


class HttpClient:
    """HTTP 客户端"""

    DEFAULT_TIMEOUT = 12
    CONNECT_TIMEOUT = 5
    # 限制重定向跳数，确保单次下游 HTTP 请求的最长耗时可被队列租约覆盖。
    MAX_REDIRECTS = 10
    # HTTPX 的读超时是单次读操作超时，不是整个响应的总时限；
    # 使用外层总 deadline，避免下游逐块慢速响应无限占用队列租约。
    TOTAL_REQUEST_TIMEOUT_SECONDS = 60

    @staticmethod
    async def send_request(
        url: str,
        method: str = "GET",
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        allow_redirects: bool = True,
    ) -> Tuple[bool, int, str]:
        """
        发送 HTTP 请求。

        Returns:
            tuple: (是否成功，状态码，响应内容)
        """
        normalized_method = (method or "").upper()
        if normalized_method not in {"GET", "POST"}:
            logger.warning("拒绝不支持的 Postback HTTP 方法：%s", method)
            return False, 0, f"Unsupported HTTP method: {method}"

        try:
            async with httpx.AsyncClient(
                transport=_PinnedDNSAsyncHTTPTransport(),
                timeout=httpx.Timeout(
                    HttpClient.DEFAULT_TIMEOUT,
                    connect=HttpClient.CONNECT_TIMEOUT,
                ),
                follow_redirects=allow_redirects,
                max_redirects=HttpClient.MAX_REDIRECTS,
                trust_env=False,
            ) as client:

                if normalized_method == "GET":
                    response = await asyncio.wait_for(
                        client.get(url, params=params, headers=headers),
                        timeout=HttpClient.TOTAL_REQUEST_TIMEOUT_SECONDS,
                    )
                elif normalized_method == "POST":
                    response = await asyncio.wait_for(
                        client.post(
                            url,
                            params=params,
                            json=json_data,
                            headers=headers,
                        ),
                        timeout=HttpClient.TOTAL_REQUEST_TIMEOUT_SECONDS,
                    )
                else:  # 前置白名单校验保证不可达
                    raise AssertionError("未处理的 Postback HTTP 方法")

                success = 200 <= response.status_code < (400 if allow_redirects else 300)
                content = response.text

                logger.info(
                    "HTTP 请求完成：method=%s status=%s success=%s",
                    method,
                    response.status_code,
                    success,
                )

                return success, response.status_code, content

        except asyncio.TimeoutError:
            logger.error(
                "HTTP 请求超过总时限：%.0fs",
                HttpClient.TOTAL_REQUEST_TIMEOUT_SECONDS,
            )
            return False, 0, "Timeout: Total request deadline exceeded"

        except httpx.TimeoutException as e:
            logger.error("HTTP 请求超时：%s", type(e).__name__)
            return False, 0, "Timeout"

        except httpx.RequestError as e:
            err = str(e)
            if err.startswith("SSRF blocked:"):
                logger.warning("Postback 重定向/出站被 SSRF 防护拦截")
                return False, 0, "SSRF blocked"
            logger.error("HTTP 请求失败：%s", type(e).__name__)
            return False, 0, f"Request Error: {type(e).__name__}"

        except SSRFForbiddenError:
            logger.warning("Postback SSRF 防护拒绝出站请求")
            return False, 0, "SSRF blocked"

        except Exception as e:
            logger.error("HTTP 请求异常：%s", type(e).__name__)
            return False, 0, f"Exception: {type(e).__name__}"
