"""
广告主（上游）服务层。

功能说明：
- 广告主 CRUD、分页搜索、关联 Offer 统计
- 广告主信息以数据库为权威来源；当前没有独立的广告主缓存读写路径

在系统中的位置：
- 被管理端广告主 API 调用；写操作记录审计日志

注意事项：
1. 删除广告主前须确认无活跃 Offer 与转化数据
2. slug/名称变更会影响 Postback platform 匹配，需同步更新诊断工具提示
"""
import logging
from typing import Optional, List, Dict, Any

from sqlalchemy import func, String, or_, and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import object_session

from app.core.audit_log import log_user_action, commit_audit_log
from app.core.errors import ErrorCode
from app.core.exceptions import raise_api_exception
from app.core.pagination import calculate_pagination_offset
from app.models.models import (
    Advertiser,
    User,
    UserRole,
    Offer,
    OfferPublisherAssignment,
    Publisher,
    Client,
    ConversionDeductionConfig,
)
from app.services.base_service import BaseService
from app.services.cpl.deduction.helpers import lock_deduction_scopes

logger = logging.getLogger(__name__)


def _sanitize_advertiser_for_client(advertiser: Advertiser) -> Advertiser:
    """客户可见广告主时脱敏联系方式与参数模板。

    先从 Session expunge，避免 get_db 自动 commit 把 NULL 写回数据库。
    """
    session = object_session(advertiser)
    if session is not None:
        session.expunge(advertiser)
    advertiser.email = None
    advertiser.mobile = None
    advertiser.advertiser_params = None
    return advertiser


class AdvertiserService(BaseService[Advertiser]):
    """
    广告主业务服务。

    继承 BaseService，以 Advertiser 为实体类型。
    广告主即上游供应方，是 Offer 的归属主体。
    """

    def __init__(self, db: AsyncSession):
        """注入异步数据库会话。"""
        super().__init__(db, Advertiser)

    async def _client_ids_for_user(self, user: User) -> List[int]:
        """返回客户账号全部启用中的 Client ID。"""
        if user.role != UserRole.CLIENT:
            return []
        result = await self.db.execute(
            select(Client.id)
            .where(Client.user_id == user.id, Client.is_active.is_(True))
            .order_by(Client.id.asc())
        )
        return [int(value) for value in result.scalars().all()]

    async def _advertiser_ids_for_clients(self, client_ids: List[int]) -> List[int]:
        """客户全部启用主体下已分配 Offer 关联的广告主 ID。"""
        if not client_ids:
            return []
        result = await self.db.execute(
            select(Offer.advertiser_id)
            .join(
                OfferPublisherAssignment,
                OfferPublisherAssignment.offer_id == Offer.id,
            )
            .join(Publisher, OfferPublisherAssignment.publisher_id == Publisher.id)
            .where(
                and_(
                    Publisher.client_id.in_(client_ids),
                    Publisher.is_active == True,  # noqa: E712
                    OfferPublisherAssignment.is_active == True,  # noqa: E712
                )
            )
            .distinct()
        )
        return [row[0] for row in result.all() if row[0] is not None]

    async def get_advertiser_by_id(
            self,
            advertiser_id: int,
            current_user: User
    ) -> Advertiser:
        """
        按主键获取广告主详情。

        Args:
            advertiser_id: 广告主主键
            current_user: 当前登录用户

        Returns:
            Advertiser: 广告主 ORM 对象

        Raises:
            APIException: 记录不存在或无权访问时抛出 RESOURCE_NOT_FOUND
        """
        advertiser = await self.get_by_id(advertiser_id)

        if not advertiser:
            raise_api_exception(
                ErrorCode.RESOURCE_NOT_FOUND,
                detail=f"广告主ID {advertiser_id} 不存在"
            )

        if current_user.role == UserRole.CLIENT:
            client_ids = await self._client_ids_for_user(current_user)
            allowed = set(await self._advertiser_ids_for_clients(client_ids))
            if advertiser.id not in allowed:
                raise_api_exception(
                    ErrorCode.RESOURCE_NOT_FOUND,
                    detail=f"广告主ID {advertiser_id} 不存在"
                )
            return _sanitize_advertiser_for_client(advertiser)

        return advertiser

    async def get_advertisers(
            self,
            current_user: User,
            page: int = 1,
            page_size: int = 20,
            search: Optional[str] = None,
            is_active: Optional[bool] = None
    ) -> tuple[List[Advertiser], int]:
        """
        分页查询广告主列表。

        支持按名称或 ID 模糊搜索、按激活状态过滤，按创建时间倒序。
        客户仅可见「本客户渠道已分配 Offer」关联的广告主，并脱敏敏感字段。

        Args:
            current_user: 当前登录用户
            page: 页码，从 1 开始
            page_size: 每页条数
            search: 搜索词，匹配 advertiser_name 或 id
            is_active: True/False 过滤激活状态，None 不过滤

        Returns:
            tuple[List[Advertiser], int]: (当前页列表, 符合条件的总条数)
        """
        offset = calculate_pagination_offset(page, page_size, resource_name="广告主列表")
        query = select(Advertiser)

        # 筛选条件
        conditions = []

        if current_user.role == UserRole.CLIENT:
            client_ids = await self._client_ids_for_user(current_user)
            allowed_ids = await self._advertiser_ids_for_clients(client_ids)
            if not allowed_ids:
                return [], 0
            conditions.append(Advertiser.id.in_(allowed_ids))

        if search:
            # 搜索：名称或ID
            search_pattern = f"%{search}%"
            conditions.append(
                or_(
                    Advertiser.advertiser_name.like(search_pattern),
                    Advertiser.id.cast(String).like(search_pattern)
                )
            )

        if is_active is not None:
            conditions.append(Advertiser.is_active == is_active)

        if conditions:
            query = query.where(and_(*conditions))

        # 总数查询
        count_query = select(func.count(Advertiser.id))
        if conditions:
            count_query = count_query.where(and_(*conditions))

        total_result = await self.db.execute(count_query)
        total = total_result.scalar() or 0

        # 分页查询
        query = query.order_by(Advertiser.created_at.desc(), Advertiser.id.desc())
        query = query.offset(offset).limit(page_size)

        result = await self.db.execute(query)
        advertisers = list(result.scalars().all())

        if current_user.role == UserRole.CLIENT:
            advertisers = [_sanitize_advertiser_for_client(a) for a in advertisers]

        return advertisers, total

    async def create_advertiser(
            self,
            advertiser_data: Dict[str, Any],
            current_user: User
    ) -> Advertiser:
        """
        创建广告主（仅管理员）。

        Args:
            advertiser_data: 含 advertiser_name（必填）、email、mobile、
                advertiser_params、is_active 等字段
            current_user: 当前登录用户，须为管理员

        Returns:
            Advertiser: 已持久化并 refresh 的广告主对象

        Raises:
            APIException: 非管理员无权限
        """
        # 权限检查：仅管理员可创建
        self.require_admin(current_user)

        # 创建广告主前完整校验白名单；非法项不得被静默忽略。
        from app.services.cps_inbound_ip_guard import parse_cps_ip_allowlist
        normalized_allowlist = ','.join(parse_cps_ip_allowlist(advertiser_data.get('cps_inbound_ip_whitelist')))
        advertiser = Advertiser(
            advertiser_name=advertiser_data['advertiser_name'],
            email=advertiser_data.get('email'),
            mobile=advertiser_data.get('mobile'),
            advertiser_params=advertiser_data.get('advertiser_params'),
            cps_inbound_ip_whitelist=normalized_allowlist,
            is_active=advertiser_data.get('is_active', True)
        )

        self.db.add(advertiser)
        await self.db.flush()
        await self.db.refresh(advertiser)

        # 记录审计日志
        await log_user_action(
            db=self.db,
            action_type="CREATE",
            user=current_user,
            username=current_user.username,
            resource_type="ADVERTISER",
            resource_id=advertiser.id,
            resource_name=advertiser.advertiser_name,
            success=True
        )
        await commit_audit_log(self.db)

        logger.info(f"广告主已创建: {advertiser.advertiser_name} (ID: {advertiser.id})")
        return advertiser

    async def update_advertiser(
            self,
            advertiser_id: int,
            advertiser_data: Dict[str, Any],
            current_user: User
    ) -> Advertiser:
        """
        更新广告主信息（仅管理员）。

        仅更新请求体中出现的字段；成功后失效该广告主下 Offer 相关缓存。

        Args:
            advertiser_id: 待更新广告主主键
            advertiser_data: 部分字段字典，键存在才覆盖
            current_user: 当前登录用户，须为管理员

        Returns:
            Advertiser: 更新后的广告主对象
        """
        # 权限检查
        self.require_admin(current_user)

        # 获取广告主
        advertiser = await self.get_advertiser_by_id(advertiser_id, current_user)

        # 与扣量配置写入口使用同一 scope 锁，避免删除与配置创建并发穿透。
        await lock_deduction_scopes(self.db, [("advertiser", advertiser_id)])
        deduction_count = await self.db.execute(
            select(func.count(ConversionDeductionConfig.id)).where(
                ConversionDeductionConfig.advertiser_id == advertiser_id
            )
        )
        if deduction_count.scalar() > 0:
            raise_api_exception(
                ErrorCode.OPERATION_FAILED,
                detail="广告主仍有关联扣量配置，无法删除",
            )

        # 更新字段
        if 'advertiser_name' in advertiser_data:
            advertiser.advertiser_name = advertiser_data['advertiser_name']
        if 'email' in advertiser_data:
            advertiser.email = advertiser_data['email']
        if 'mobile' in advertiser_data:
            advertiser.mobile = advertiser_data['mobile']
        if 'advertiser_params' in advertiser_data:
            advertiser.advertiser_params = advertiser_data['advertiser_params']
        if 'cps_inbound_ip_whitelist' in advertiser_data:
            from app.services.cps_inbound_ip_guard import parse_cps_ip_allowlist
            advertiser.cps_inbound_ip_whitelist = ','.join(parse_cps_ip_allowlist(advertiser_data['cps_inbound_ip_whitelist']))
        if 'cps_inbound_ip_whitelist' in advertiser_data:
            from app.services.cps_inbound_ip_guard import parse_cps_ip_allowlist
            raw_allowlist = advertiser_data['cps_inbound_ip_whitelist']
            parse_cps_ip_allowlist(raw_allowlist)
            advertiser.cps_inbound_ip_whitelist = ','.join(parse_cps_ip_allowlist(raw_allowlist))
        if 'is_active' in advertiser_data:
            advertiser.is_active = advertiser_data['is_active']

        await self.db.flush()
        await self.db.refresh(advertiser)

        # 记录审计日志
        await log_user_action(
            db=self.db,
            action_type="UPDATE",
            user=current_user,
            username=current_user.username,
            resource_type="ADVERTISER",
            resource_id=advertiser.id,
            resource_name=advertiser.advertiser_name,
            success=True
        )
        await commit_audit_log(self.db)

        logger.info(f"广告主已更新: {advertiser.advertiser_name} (ID: {advertiser.id})")
        return advertiser

    async def delete_advertiser(
            self,
            advertiser_id: int,
            current_user: User
    ) -> None:
        """
        删除广告主（仅管理员）。

        若仍有关联 Offer 则拒绝删除，避免破坏投放链路。

        Args:
            advertiser_id: 待删除广告主主键
            current_user: 当前登录用户，须为管理员

        Raises:
            APIException: 存在关联 Offer 或记录不存在
        """
        # 权限检查
        self.require_admin(current_user)

        # 获取广告主
        advertiser = await self.get_advertiser_by_id(advertiser_id, current_user)

        # 检查是否有关联的Offer
        offer_count = await self.db.execute(
            select(func.count(Offer.id)).where(Offer.advertiser_id == advertiser_id)
        )
        if offer_count.scalar() > 0:
            raise_api_exception(
                ErrorCode.OPERATION_FAILED,
                detail=f"广告主 {advertiser.advertiser_name} 有关联的Offer，无法删除"
            )

        # 记录审计日志（在删除前）
        await log_user_action(
            db=self.db,
            action_type="DELETE",
            user=current_user,
            username=current_user.username,
            resource_type="ADVERTISER",
            resource_id=advertiser.id,
            resource_name=advertiser.advertiser_name,
            success=True
        )

        # 删除广告主
        await self.db.delete(advertiser)
        await self.db.flush()
        await commit_audit_log(self.db)

        logger.info(f"广告主已删除: {advertiser.advertiser_name} (ID: {advertiser_id})")
