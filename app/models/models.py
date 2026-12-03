"""
ORM 模型重导出垫片（兼容 ``from app.models.models import X``）。

实际定义已按域拆分至 app.models.* 子模块。
"""
from app.models.base import Base, UserRole
from app.models.user import User
from app.models.client_product import Client, Product, AdData, TBSearchData, ProductAssignment
from app.models.ad_data_health import AdDataDayBaseline, AdDataHealthAlert, AdDataHealthSettings
from app.models.system import ScheduledTask, UserAuditLog, CountryInfo, CountryAlias
from app.models.postback import PostbackConversion, PostbackEventReceipt, PostbackForwardLog, PostbackForwardQueue, ClientNotificationConfig, ProductNotificationConfig, AdminNotificationConfig, CloakConfig, PostbackNotification, NotificationSummaryBatch, ShortLink, ShortLinkClickSyncBatch, ShortLinkClickSyncLedgerMaintenanceState, PendingPostbackConversion, PendingPostbackQueueGuard, TelegramPostbackApprovalAudit
from app.models.cpl import Advertiser, Publisher, Offer, OfferPublisherAssignment, Click, OfferCap, OfferDiscount, AdvertiserTest, AffiliateTest
from app.models.cps import CPSBindingConfig, CPSForwardDecision, CPSForwardReviewAudit, CPSForwardRetryAttempt, CPSForwardRetryOutbox, CPSForwardRetryAudit
from app.models.cap_reservation import CapReservation
from app.models.deduction import ConversionDeductionConfig, ConversionDeductionLog, ConversionDeductionScopeLock
from app.models.security import SensitivePathProbeLog, SensitiveBlockedIP, PostbackIpWhitelist, CPSInboundIpDeniedLog
from app.models.third_party import ThirdPartyReportLog, ThirdPartyReportIdentityLock
from app.models.cache_invalidation import CacheNamespaceGeneration, CacheInvalidationOutbox, OfferCacheInvalidationOutbox, ShortLinkCacheInvalidationOutbox

__all__ = [
    "Base", "UserRole",
    "User",
    "Client",
    "Product",
    "AdData",
    "TBSearchData",
    "ProductAssignment",
    "ScheduledTask",
    "UserAuditLog",
    "CountryInfo",
    "CountryAlias",
    "PostbackConversion",
    "PostbackEventReceipt",
    "PostbackForwardLog",
    "PostbackForwardQueue",
    "ClientNotificationConfig",
    "ProductNotificationConfig",
    "AdminNotificationConfig",
    "CloakConfig",
    "PostbackNotification",
    "NotificationSummaryBatch",
    "ShortLink",
    "ShortLinkClickSyncBatch",
    "ShortLinkClickSyncLedgerMaintenanceState",
    "PendingPostbackConversion",
    "PendingPostbackQueueGuard",
    "TelegramPostbackApprovalAudit",
    "Advertiser",
    "Publisher",
    "Offer",
    "OfferPublisherAssignment",
    "Click",
    "OfferCap",
    "OfferDiscount",
    "AdvertiserTest",
    "AffiliateTest",
    "CPSBindingConfig",
    "CPSForwardDecision",
    "CPSForwardReviewAudit",
    "CPSForwardRetryAttempt",
    "CPSForwardRetryOutbox",
    "CPSForwardRetryAudit",
    "CapReservation",
    "ConversionDeductionConfig",
    "ConversionDeductionLog",
    "ConversionDeductionScopeLock",
    "SensitivePathProbeLog",
    "SensitiveBlockedIP",
    "PostbackIpWhitelist",\n    "CPSInboundIpDeniedLog",
    "ThirdPartyReportLog",
    "ThirdPartyReportIdentityLock",
    "CacheNamespaceGeneration",
    "CacheInvalidationOutbox",
    "OfferCacheInvalidationOutbox",
    "ShortLinkCacheInvalidationOutbox",
]
