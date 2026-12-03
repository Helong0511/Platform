"""版本化 SQL migration 清单与完整性校验。

本模块只负责发现、排序和校验迁移文件；不执行 SQL，不连接数据库。
正式 Runner 必须先调用 validate_manifest()，再实施独立的锁、ledger 和 SQL 执行策略。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class Migration:
    """一条不可变的迁移声明。"""

    revision: str
    path: str
    sha256: str
    depends_on: tuple[str, ...] = ()
    # 仅显式登记、经过集成测试的可恢复分批回填；其它 running ledger 仍 fail closed。
    backfill_handler: str | None = None


# 仅允许显式登记的迁移；新增 SQL 文件必须先经过审查并登记 SHA-256。
MIGRATION_MANIFEST: tuple[Migration, ...] = (
    Migration(
        revision="20261110_short_link_click_sync_idempotency",
        path="sql/migrations/20261110_short_link_click_sync_idempotency.sql",
        sha256="e814f85af3881485d3322e812aaa3a656a096a630a2f177b7690daa3a7a0788b",
    ),
    Migration(
        revision="20261110_third_party_report_event_idempotency",
        path="sql/migrations/20261110_third_party_report_event_idempotency.sql",
        sha256="57c865bea2818b1923260838a9594a6043a0892081c7d68085794f79092f1c26",
        backfill_handler="third_party_report_event_key",
    ),
    Migration(
        revision="20261111_cap_reservation_ledger",
        path="sql/migrations/20261111_cap_reservation_ledger.sql",
        sha256="672a0dc9f5a8f50c256d4acc5105c177034524f4b0c2866d9bd8db3fda2cbad7",
    ),
    Migration(
        revision="20261111_third_party_report_outbox",
        path="sql/migrations/20261111_third_party_report_outbox.sql",
        sha256="96d14e271a7f8cea7f1a8f3ba4173859b1b3002bb81aac06bf6d774c1231583b",
        depends_on=("20261110_third_party_report_event_idempotency",),
    ),
    Migration(
        revision="20261112_third_party_report_pii_retention",
        path="sql/migrations/20261112_third_party_report_pii_retention.sql",
        sha256="2d9a32a7e0a71f9ec8cdce77c40cea834d912c97d65c1926c8fbac34db5e33cb",
    ),
    Migration(
        revision="20261113_cap_reservation_key_hex",
        path="sql/migrations/20261113_cap_reservation_key_hex.sql",
        sha256="7cd84df9412d0ba753d3d1a9721a7a330334780c05fee69b84783ed2417ca552",
        depends_on=("20261111_cap_reservation_ledger",),
    ),
    Migration(
        revision="20261113_cap_reservation_schema_guard",
        path="sql/migrations/20261113_cap_reservation_schema_guard.sql",
        sha256="014c549db77112c521467a3a37fc74e5bc2e0f2ffb594142962356661db149e1",
        depends_on=("20261111_cap_reservation_ledger",),
    ),
    Migration(
        revision="20261113_third_party_report_identity_scope",
        path="sql/migrations/20261113_third_party_report_identity_scope.sql",
        sha256="1c9971602ac456cb35552a11f21cce935bcda754d766a292fcf563d26e28c66a",
        depends_on=(
            "20261111_third_party_report_outbox",
            "20261112_third_party_report_pii_retention",
        ),
    ),
    Migration(
        revision="20261113_third_party_report_identity_scope_constraints",
        path="sql/migrations/20261113_third_party_report_identity_scope_constraints.sql",
        sha256="5cf0615eed331b99efdd2650a09b48f8d6c9249f4ca644fc206268b2e8190939",
        depends_on=("20261113_third_party_report_identity_scope",),
    ),
    Migration(
        revision="20261113_third_party_report_identity_scope_locks",
        path="sql/migrations/20261113_third_party_report_identity_scope_locks.sql",
        sha256="ee2ff49f0afd71727c0d00c03bd7a99f0c25592b4d27351ccb8f357b8596ebc4",
        depends_on=("20261113_third_party_report_identity_scope",),
    ),
    Migration(
        revision="20261114_third_party_report_manual_retry_budget",
        path="sql/migrations/20261114_third_party_report_manual_retry_budget.sql",
        sha256="b58e9729060e26c54001ee15ef32ef7d69544b26506a086062e7447662f502f8",
        depends_on=("20261113_third_party_report_identity_scope",),
    ),
    Migration(
        revision="20261114_third_party_report_platform_binary_collation",
        path="sql/migrations/20261114_third_party_report_platform_binary_collation.sql",
        sha256="9357f7d6cb29c23fe28499697e032169892f1ee50b50cd78279db879c0b08b4d",
        depends_on=("20261113_third_party_report_identity_scope",),
    ),
    Migration(
        revision="20261116_postback_forward_queue_lease_fencing",
        path="sql/migrations/20261116_postback_forward_queue_lease_fencing.sql",
        sha256="c8fccbd65b265597bcb6b2f1b9fe0520d741aa8f3da8a824ff0ace165f3b1ab0",
    ),
    Migration(
        revision="20261116_third_party_report_random_lease_token",
        path="sql/migrations/20261116_third_party_report_random_lease_token.sql",
        sha256="7728278d87ffbc42e6f6e6b1c6a1d09ab303c62aa6ea0e7778e33a8333f79121",
        depends_on=("20261114_third_party_report_manual_retry_budget", "20261114_third_party_report_platform_binary_collation"),
    ),
    Migration(
        revision="20261119_users_password_hash_length",
        path="sql/migrations/20261119_users_password_hash_length.sql",
        sha256="28bae4c3bf2559b28ee4810ef43009dcd8b8828fdc2b325c9f69172ae91158a6",
    ),

    Migration(
        revision="20261120_telegram_postback_approval_audit",
        path="sql/migrations/20261120_telegram_postback_approval_audit.sql",
        sha256="8bd43771b0064498733f88bb0a3c0ff34d04ac1a41f57d775be5bb5696902e24",
    ),
    Migration(
        revision="20261121_postback_pending_dedupe",
        path="sql/migrations/20261121_postback_pending_dedupe.sql",
        sha256="daff528884b60e581ac422d0dab0ba4c9946c5a28aadfa6d2e34a767f53d4d0d",
    ),
    Migration(
        revision="20261121_postback_pending_queue_guard",
        path="sql/migrations/20261121_postback_pending_queue_guard.sql",
        sha256="cf2806625e2f65da86bfbaca651ba19c86b9722283a50d93d21edea2402fa71f",
    ),
    Migration(
        revision="20261122_pending_postback_pii_retention",
        path="sql/migrations/20261122_pending_postback_pii_retention.sql",
        sha256="f2bccb27ae8aaa93a7c2cd037f2a3eaa089fdb61163df04b00db485d307737ab",
        depends_on=(
            "20261121_postback_pending_dedupe",
            "20261121_postback_pending_queue_guard",
        ),
    ),

    Migration(
        revision="20261122_z_click_archive_url_fields",
        path="sql/migrations/20261122_z_click_archive_url_fields.sql",
        sha256="c6ea68d66dd0a69105d25afb6b50b4d659aac3f9423f914d8ac49a010c3269d7",
    ),

    Migration(
        revision="20261123_ad_data_cache_generation_outbox",
        path="sql/migrations/20261123_ad_data_cache_generation_outbox.sql",
        sha256="15bee79048cdbc1df3e0994e1ba652bf1bd37dacf08d4e9a013e7bc52d3018fc",
    ),

    Migration(
        revision="20261123_click_sync_ledger_cleanup_state",
        path="sql/migrations/20261123_click_sync_ledger_cleanup_state.sql",
        sha256="2389eb4aa10774170ce4994a82bb220b2d6a28bce0dda3f6416d9976d334e643",
    ),

    Migration(
        revision="20261124_click_client_attribution_snapshot",
        path="sql/migrations/20261124_click_client_attribution_snapshot.sql",
        sha256="f1f1eee2ee85dfdc3675770fae52e14d37eb4bfc602d8cf68bed2b82e93ec72c",
    ),

    Migration(
        revision="20261124_cpl_deduction_cache_generation",
        path="sql/migrations/20261124_cpl_deduction_cache_generation.sql",
        sha256="8c078bb17aa43cc79bc7b05c08513b1442a96fcf086d1f7d8bd3ed2fe38da2b7",
        depends_on=("20261123_ad_data_cache_generation_outbox",),
    ),

    Migration(
        revision="20261124_offer_cache_invalidation_outbox",
        path="sql/migrations/20261124_offer_cache_invalidation_outbox.sql",
        sha256="e0f9ad9f0ff253d5d26717c9ca4028677d112f66280f7ecb68e0b9bd15ea95c1",
    ),

    Migration(
        revision="20261124_postback_event_deduction_receipts",
        path="sql/migrations/20261124_postback_event_deduction_receipts.sql",
        sha256="f0edae91a1a3a5f22120f74a28679fd0e4de047144c9d616a645dd025879ae70",
    ),

    Migration(
        revision="20261124_short_link_cache_invalidation_outbox",
        path="sql/migrations/20261124_short_link_cache_invalidation_outbox.sql",
        sha256="3e8b436bb75eba04933b2a05ffe067ba98ffc63d835cdfb3415450eb24372eca",
    ),

    Migration(
        revision="20261124_user_stats_cache_generation",
        path="sql/migrations/20261124_user_stats_cache_generation.sql",
        sha256="81110a9f80a191f7463fb723571252cde2c589f22075170d30a87f95a17b3408",
        depends_on=("20261123_ad_data_cache_generation_outbox",),
    ),


    Migration(
        revision="20261125_cloak_postback_currency_no_default",
        path="sql/migrations/20261125_cloak_postback_currency_no_default.sql",
        sha256="3ef9b35066173329a00a5a500cfc6dc496460f4131a364f67064ddb5dcea13ed",
    ),

    Migration(
        revision="20261125_cpl_deduction_scope_locks",
        path="sql/migrations/20261125_cpl_deduction_scope_locks.sql",
        sha256="3cfa80ab57aadda52ee37224a1a91f51dadfd75af494906b407b0faf6ddb4701",
    ),

    Migration(
        revision="20261125_cpl_deduction_scope_restrict_fks",
        path="sql/migrations/20261125_cpl_deduction_scope_restrict_fks.sql",
        sha256="4d964092779db0bc0920461471abf140bb26e8f69fcfe7aa6f838a18a81be30f",
        depends_on=("20261125_cpl_deduction_scope_locks",),
    ),

    Migration(
        revision="20261125_cpl_deduction_scope_unique",
        path="sql/migrations/20261125_cpl_deduction_scope_unique.sql",
        sha256="aa31d7a02d092b2f6bdeb6859cf757f2169403c16a087d5e8a07730a1f6b4a84",
        depends_on=(
            "20261125_cpl_deduction_scope_locks",
            "20261125_cpl_deduction_scope_restrict_fks",
        ),
    ),

    Migration(
        revision="20261125_postback_approval_receipt_outcome",
        path="sql/migrations/20261125_postback_approval_receipt_outcome.sql",
        sha256="7280df97b834a95111b671ecb009ec3738a541513fed8b96aa00124c70eaaf76",
        depends_on=("20261124_postback_event_deduction_receipts",),
    ),
    Migration(
        revision="20261126_currency_usd_fallback_attribution",
        path="sql/migrations/20261126_currency_usd_fallback_attribution.sql",
        sha256="9f10b704241c71a0374b1d460dbf09a2680635915af8b4a28a66dc2f5723a90a",
    ),


    Migration(
        revision="20261126_third_party_outbox_api_version_snapshot",
        path="sql/migrations/20261126_third_party_outbox_api_version_snapshot.sql",
        sha256="d9c3cdccd368a163fe89caeddd5097f0e7935755a97987fd84299d169f5a9306",
        depends_on=("20261111_third_party_report_outbox",),
    ),

    Migration(
        revision="20261127_conversion_deduction_log_conversion_fk",
        path="sql/migrations/20261127_conversion_deduction_log_conversion_fk.sql",
        sha256="c9e973859bbb568d3653efb86829c707a58ec2765e6cf651ab9ffef0644759aa",
        depends_on=("20261126_currency_usd_fallback_attribution",),
    ),
    Migration(
        revision="20261127_offer_payout_currency",
        path="sql/migrations/20261127_offer_payout_currency.sql",
        sha256="9dff8302720fb29b48723dd0b6995f52be6baea5bd15e37cb87c2ca43dbe9697",
        depends_on=("20261126_currency_usd_fallback_attribution",),
    ),
    Migration(
        revision="20261128_offer_payout_decimal_precision",
        path="sql/migrations/20261128_offer_payout_decimal_precision.sql",
        sha256="f500206745f92ed0d2fcba74771bfb8076f81cf072257bb7ed86328b426b35ff",
        depends_on=("20261127_offer_payout_currency",),
    ),

    Migration(
        revision="20261129_postback_payout_decimal_precision",
        path="sql/migrations/20261129_postback_payout_decimal_precision.sql",
        sha256="d2e8bedc68b1d6d19abf8529323a09c3d0bbb89559e275cee13444a525d75a42",
        depends_on=("20261128_offer_payout_decimal_precision",),
    ),
    Migration(
        revision="20261130_notification_summary_batches",
        path="sql/migrations/20261130_notification_summary_batches.sql",
        sha256="227fef050a894bb57a9a8436e89d4645330be4fd05a3758fa5c2bff7944469db",
        depends_on=("20261129_postback_payout_decimal_precision",),
    ),

    Migration(
        revision="20261201_cps_many_to_many_bindings",
        path="sql/migrations/20261201_cps_many_to_many_bindings.sql",
        sha256="8bec17679f09c3ec7c639fc6d3e675be1fdb17dc3dbe625cc31c37386a79e16a",
        depends_on=(
            "20261116_postback_forward_queue_lease_fencing",
            "20261129_postback_payout_decimal_precision",
        ),
    ),

    Migration(
        revision="20261201_cps_z_currency_source_snapshot",
        path="sql/migrations/20261201_cps_z_currency_source_snapshot.sql",
        sha256="d70b5009ca989a08fb49d87d9e4f5a602b66a2c242223319d821251e7e31b10f",
        depends_on=("20261201_cps_many_to_many_bindings",),
    ),

    Migration(
        revision="20261202_cps_forward_review_audit",
        path="sql/migrations/20261202_cps_forward_review_audit.sql",
        sha256="72fb17109fe112bc85026468a698741a59649a3fd96d7355405b08381dc5e3e7",
        depends_on=("20261201_cps_z_currency_source_snapshot",),
    ),
    Migration(
        revision="20261202_cps_z_target_snapshot_encryption",
        path="sql/migrations/20261202_cps_z_target_snapshot_encryption.sql",
        sha256="41436079a3eb774a807a30eb06b57e0ffae68786c5f831b10ed030032f38a666",
        depends_on=("20261202_cps_forward_review_audit",),
    ),
    Migration(
        revision="20261202_cps_zz_publisher_target_config_version",
        path="sql/migrations/20261202_cps_zz_publisher_target_config_version.sql",
        sha256="71d0f5e58f3d875106e73ef0535a2105bc97ac3b44f0c32c6464d6fe9f0aa8a7",
        depends_on=("20261202_cps_z_target_snapshot_encryption",),
    ),
    Migration(
        revision="20261202_cps_zzz_publisher_auth_config_version",
        path="sql/migrations/20261202_cps_zzz_publisher_auth_config_version.sql",
        sha256="3d6781f934e97778227914fc022186d802c4dde9583fff9def568b0fb6e5e0f3",
        depends_on=("20261202_cps_zz_publisher_target_config_version",),
    ),
    Migration(
        revision="20261202_cps_zzzz_controlled_retry_approval_outbox",
        path="sql/migrations/20261202_cps_zzzz_controlled_retry_approval_outbox.sql",
        sha256="4f759189254fa8296558d7164241e8c5deec3c49e2ab8c558c94decc4592df1f",
        depends_on=("20261202_cps_zzz_publisher_auth_config_version",),
    ),
    Migration(
        revision="20261202_cps_zzzzz_retry_dispatch_audit_actor",
        path="sql/migrations/20261202_cps_zzzzz_retry_dispatch_audit_actor.sql",
        sha256="2a6d14861b7b5f79be4c9ba0586e1d03435a95e4147fab2723dc91628397832e",
        depends_on=("20261202_cps_zzzz_controlled_retry_approval_outbox",),
    ),
    Migration(
        revision="20261202_cps_zzzzz_retry_outbox_fencing",
        path="sql/migrations/20261202_cps_zzzzz_retry_outbox_fencing.sql",
        sha256="4c55e771af3cfb26913bc9ec36fee24ee68f6efec1585cda725319c40ac51bfc",
        depends_on=("20261202_cps_zzzz_controlled_retry_approval_outbox",),
    ),
    Migration(
        revision="20261203_cps_advertiser_inbound_ip_allowlist",
        path="sql/migrations/20261203_cps_advertiser_inbound_ip_allowlist.sql",
        sha256="d3340c911d40980b1b98ef4f3cd9b6b1e39c419e025fbf693a4cb0d3618e0183",
    ),

)

_REVISION_PATTERN = re.compile(r"^20[0-9]{6}_[a-z0-9_]+$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_BACKFILL_HANDLERS = {"third_party_report_event_key"}


class MigrationManifestError(RuntimeError):
    """迁移清单、顺序或文件内容不可信时拒绝继续。"""


def _repository_root() -> Path:
    """从源码位置定位仓库根目录，不依赖当前工作目录。"""
    return Path(__file__).resolve().parents[3]


def validate_manifest(
    repository_root: Path | None = None,
    migrations: Iterable[Migration] | None = None,
) -> tuple[Migration, ...]:
    """验证 revision、依赖、文件集合和 SHA-256，成功后返回确定执行顺序。

    此函数不会执行 SQL 或创建/修改任何数据库对象。
    """
    root = (repository_root or _repository_root()).resolve()
    entries = tuple(migrations if migrations is not None else MIGRATION_MANIFEST)

    if not entries:
        raise MigrationManifestError("migration manifest is empty")

    by_revision: dict[str, Migration] = {}
    seen_paths: set[str] = set()
    for entry in entries:
        if not _REVISION_PATTERN.fullmatch(entry.revision):
            raise MigrationManifestError(f"invalid migration revision: {entry.revision!r}")
        if entry.revision in by_revision:
            raise MigrationManifestError(f"duplicate migration revision: {entry.revision}")
        if entry.backfill_handler is not None and entry.backfill_handler not in _ALLOWED_BACKFILL_HANDLERS:
            raise MigrationManifestError(
                f"unsupported migration backfill handler: {entry.backfill_handler!r}"
            )
        if not _SHA256_PATTERN.fullmatch(entry.sha256):
            raise MigrationManifestError(f"invalid SHA-256 for revision: {entry.revision}")
        if entry.path in seen_paths:
            raise MigrationManifestError(f"duplicate migration path: {entry.path}")
        expected_path = f"sql/migrations/{entry.revision}.sql"
        if entry.path != expected_path:
            raise MigrationManifestError(
                f"migration path does not match revision {entry.revision}: {entry.path}"
            )
        candidate = (root / entry.path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise MigrationManifestError(
                f"migration path escapes repository root: {entry.path}"
            ) from exc
        if not candidate.is_file():
            raise MigrationManifestError(f"migration file missing: {entry.path}")
        actual_hash = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if actual_hash != entry.sha256:
            raise MigrationManifestError(
                f"migration checksum mismatch: {entry.revision}"
            )
        by_revision[entry.revision] = entry
        seen_paths.add(entry.path)

    # revision 使用日期前缀；清单顺序必须与 revision 字典序一致，避免隐式重排。
    revisions = [entry.revision for entry in entries]
    if revisions != sorted(revisions):
        raise MigrationManifestError("migration manifest is not in deterministic revision order")

    for entry in entries:
        if entry.revision in entry.depends_on:
            raise MigrationManifestError(f"migration depends on itself: {entry.revision}")
        for dependency in entry.depends_on:
            if dependency not in by_revision:
                raise MigrationManifestError(
                    f"unknown dependency {dependency!r} for {entry.revision}"
                )
            if dependency >= entry.revision:
                raise MigrationManifestError(
                    f"dependency must precede {entry.revision}: {dependency}"
                )

    # 防止未登记 SQL 被悄悄遗漏，也防止登记路径之外的脚本被误执行。
    migration_dir = (root / "sql" / "migrations").resolve()
    if not migration_dir.is_dir():
        raise MigrationManifestError("migration directory is missing: sql/migrations")
    discovered = {
        path.relative_to(root).as_posix()
        for path in migration_dir.glob("*.sql")
        if path.is_file()
    }
    if discovered != seen_paths:
        missing = sorted(discovered - seen_paths)
        stale = sorted(seen_paths - discovered)
        raise MigrationManifestError(
            f"migration file set mismatch: unregistered={missing}, missing={stale}"
        )

    return entries
