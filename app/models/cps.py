"""CPS 中转独立数据模型；与 CPL 扣减模型及字段完全隔离。"""
from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.mysql import BIGINT as MySQLBigInteger, VARCHAR as MySQLVarchar
from app.core.utils import get_app_now_naive
from app.models.base import Base


class CPSBindingConfig(Base):
    """广告主—渠道 M:N 绑定及该配对专属 CPS 扣减规则。"""
    __tablename__ = "cps_binding_configs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    advertiser_id = Column(Integer, ForeignKey("advertisers.id", ondelete="RESTRICT"), nullable=False)
    publisher_id = Column(Integer, ForeignKey("publishers.id", ondelete="RESTRICT"), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    enable_volume_deduction = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    volume_deduction_ratio = Column(Numeric(7, 6), nullable=False, default=0, server_default=text("0"))
    volume_deduction_strategy = Column(String(32), nullable=False, default="deterministic_hash", server_default=text("'deterministic_hash'"))
    enable_amount_deduction = Column(Boolean, nullable=False, default=False, server_default=text("0"))
    amount_deduction_ratio = Column(Numeric(7, 6), nullable=False, default=0, server_default=text("0"))
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)
    updated_at = Column(DateTime, nullable=False, default=get_app_now_naive, onupdate=get_app_now_naive)
    __table_args__ = (
        UniqueConstraint("advertiser_id", "publisher_id", name="uq_cps_binding_advertiser_publisher"),
        CheckConstraint("volume_deduction_ratio >= 0 AND volume_deduction_ratio <= 1", name="chk_cps_volume_ratio"),
        CheckConstraint("amount_deduction_ratio >= 0 AND amount_deduction_ratio <= 1", name="chk_cps_amount_ratio"),
        CheckConstraint("volume_deduction_strategy = 'deterministic_hash'", name="chk_cps_volume_strategy"),
        Index("idx_cps_binding_advertiser_active", "advertiser_id", "is_active"),
        Index("idx_cps_binding_publisher_active", "publisher_id", "is_active"),
    )


class CPSForwardDecision(Base):
    """每个上游事件对每个下游渠道的不可变 CPS 决策与转发状态。"""
    __tablename__ = "cps_forward_decisions"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    platform = Column(String(50), nullable=False)
    conversion_id = Column(String(255), nullable=False)
    event_name = Column(String(100), nullable=False, default="", server_default=text("''"))
    advertiser_id = Column(Integer, nullable=False)
    publisher_id = Column(Integer, nullable=False)
    binding_config_id = Column(Integer, ForeignKey("cps_binding_configs.id", ondelete="SET NULL"), nullable=True)
    idempotency_key = Column(String(64), nullable=False)
    decision = Column(String(24), nullable=False)
    forward_status = Column(String(24), nullable=False, default="pending", server_default=text("'pending'"))
    original_amount = Column(Numeric(24, 6), nullable=False)
    deducted_amount = Column(Numeric(24, 6), nullable=False, default=0, server_default=text("0"))
    final_amount = Column(Numeric(24, 6), nullable=False)
    currency = Column(String(10), nullable=False)
    currency_source = Column(String(100), nullable=False, default="legacy_unknown", server_default=text("'legacy_unknown'"))
    volume_deduction_ratio = Column(Numeric(7, 6), nullable=False, default=0, server_default=text("0"))
    amount_deduction_ratio = Column(Numeric(7, 6), nullable=False, default=0, server_default=text("0"))
    rule_snapshot = Column(Text, nullable=False)
    # URL、方法、认证引用及参数模板版本的 AEAD 加密快照；明文不得进入普通 JSON/日志。
    target_snapshot_ciphertext = Column(Text, nullable=True)
    target_snapshot_key_version = Column(String(32), nullable=True)
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)
    updated_at = Column(DateTime, nullable=False, default=get_app_now_naive, onupdate=get_app_now_naive)
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_cps_forward_decision_idempotency"),
        UniqueConstraint("platform", "conversion_id", "event_name", "advertiser_id", "publisher_id", name="uq_cps_event_advertiser_publisher"),
        CheckConstraint("decision IN ('forward', 'volume_deducted')", name="chk_cps_decision"),
        CheckConstraint("forward_status IN ('pending', 'sent', 'failed', 'unknown', 'skipped')", name="chk_cps_forward_status"),
        Index("idx_cps_decision_advertiser_created", "advertiser_id", "created_at"),
        Index("idx_cps_decision_publisher_created", "publisher_id", "created_at"),
        Index("idx_cps_decision_status_created", "forward_status", "created_at"),
        Index("idx_cps_decision_created", "created_at"),
    )



"""CPS 人工核对操作的追加式审计记录。"""

class CPSForwardReviewAudit(Base):
    """记录 CPS unknown 投递结果的人工核对；记录只追加，不覆盖历史。"""
    __tablename__ = "cps_forward_review_audits"

    id = Column(Integer, primary_key=True, autoincrement=True)
    decision_id = Column(
        BigInteger,
        ForeignKey("cps_forward_decisions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    outcome = Column(String(32), nullable=False)
    reason = Column(String(1000), nullable=False)
    evidence_reference = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)

    __table_args__ = (
        Index("idx_cps_review_decision_created", "decision_id", "created_at"),
        Index("idx_cps_review_actor_created", "actor_user_id", "created_at"),
    )



class CPSForwardRetryAttempt(Base):
    """CPS unknown 受控补发申请；保存不可变金额与加密目标快照。"""
    __tablename__ = "cps_forward_retry_attempts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    decision_id = Column(BigInteger, ForeignKey("cps_forward_decisions.id", ondelete="RESTRICT"), nullable=False)
    attempt_number = Column(Integer, nullable=False)
    request_key = Column(String(64), nullable=False)
    requested_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    approved_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    status = Column(String(24), nullable=False, default="awaiting_approval", server_default=text("'awaiting_approval'"))
    reason = Column(String(1000), nullable=False)
    evidence_reference = Column(String(500), nullable=False)
    approval_reason = Column(String(1000), nullable=True)
    target_snapshot_ciphertext = Column(Text, nullable=False)
    target_snapshot_key_version = Column(String(32), nullable=False)
    target_fingerprint = Column(String(64), nullable=False)
    publisher_config_version = Column(BigInteger, nullable=False)
    final_amount = Column(Numeric(24, 6), nullable=False)
    currency = Column(String(10), nullable=False)
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)
    approved_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=get_app_now_naive, onupdate=get_app_now_naive)

    __table_args__ = (
        UniqueConstraint("decision_id", "attempt_number", name="uq_cps_retry_attempt_number"),
        UniqueConstraint("decision_id", "request_key", name="uq_cps_retry_attempt_request_key"),
        CheckConstraint("status IN ('awaiting_approval', 'approved', 'rejected', 'sent', 'failed', 'unknown')", name="chk_cps_retry_attempt_status"),
        Index("idx_cps_retry_attempt_status_created", "status", "created_at"),
        Index("idx_cps_retry_attempt_requester_created", "requested_by_user_id", "created_at"),
    )


class CPSForwardRetryOutbox(Base):
    """双人审批通过后写入的独立补发 Outbox；租约通过 token、owner 和 fencing epoch 进行隔离。"""
    __tablename__ = "cps_forward_retry_outbox"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    attempt_id = Column(BigInteger, ForeignKey("cps_forward_retry_attempts.id", ondelete="RESTRICT"), nullable=False)
    status = Column(String(24), nullable=False, default="pending", server_default=text("'pending'"))
    available_at = Column(DateTime, nullable=False, default=get_app_now_naive)
    lease_token = Column(String(32), nullable=True)
    lease_owner = Column(MySQLVarchar(128, charset="ascii", collation="ascii_bin"), nullable=True)
    fencing_epoch = Column(MySQLBigInteger(unsigned=True), nullable=False, default=0, server_default=text("0"))
    lease_expires_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    dispatch_deadline_at = Column(DateTime, nullable=True)
    dispatch_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)
    updated_at = Column(DateTime, nullable=False, default=get_app_now_naive, onupdate=get_app_now_naive)

    __table_args__ = (
        UniqueConstraint("attempt_id", name="uq_cps_retry_outbox_attempt"),
        CheckConstraint("status IN ('pending', 'processing', 'sent', 'failed', 'unknown')", name="chk_cps_retry_outbox_status"),
        CheckConstraint(
            "(status = 'processing' AND lease_token IS NOT NULL AND CHAR_LENGTH(lease_token) = 32 "
            "AND lease_owner IS NOT NULL AND CHAR_LENGTH(lease_owner) BETWEEN 1 AND 128 "
            "AND fencing_epoch > 0 AND lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL "
            "AND dispatch_deadline_at IS NOT NULL AND lease_expires_at <= dispatch_deadline_at) "
            "OR (status <> 'processing' AND lease_token IS NULL AND lease_owner IS NULL "
            "AND lease_expires_at IS NULL AND heartbeat_at IS NULL AND dispatch_deadline_at IS NULL)",
            name="chk_cps_retry_outbox_fencing_lease_v1",
        ),
        Index("idx_cps_retry_outbox_claim", "status", "available_at", "id"),
        Index("idx_cps_retry_outbox_lease", "status", "lease_expires_at"),
    )


class CPSForwardRetryAudit(Base):
    """CPS 补发申请/审批的追加式审计证据。"""
    __tablename__ = "cps_forward_retry_audits"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    attempt_id = Column(BigInteger, ForeignKey("cps_forward_retry_attempts.id", ondelete="RESTRICT"), nullable=False)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    actor_type = Column(String(16), nullable=False, default="user", server_default=text("'user'"))
    action = Column(String(24), nullable=False)
    reason = Column(String(1000), nullable=False)
    created_at = Column(DateTime, nullable=False, default=get_app_now_naive)

    __table_args__ = (
        CheckConstraint(
            "action IN ('requested', 'approved', 'rejected', 'sent', 'failed', 'unknown', 'lease_expired')",
            name="chk_cps_retry_audit_action",
        ),
        CheckConstraint("actor_type IN ('user', 'system')", name="chk_cps_retry_audit_actor_type"),
        Index("idx_cps_retry_audit_attempt_created", "attempt_id", "created_at"),
        Index("idx_cps_retry_audit_actor_created", "actor_user_id", "created_at"),
    )
