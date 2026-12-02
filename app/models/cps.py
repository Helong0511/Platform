"""CPS 中转独立数据模型；与 CPL 扣减模型及字段完全隔离。"""
from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, text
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
