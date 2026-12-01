from app.models.cps import CPSBindingConfig, CPSForwardDecision


def _unique_column_sets(model):
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in model.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }


def test_cps_binding_is_unique_only_by_advertiser_publisher_pair():
    unique_sets = _unique_column_sets(CPSBindingConfig)
    assert ("advertiser_id", "publisher_id") in unique_sets
    assert ("advertiser_id",) not in unique_sets
    assert ("publisher_id",) not in unique_sets


def test_cps_decision_identity_includes_target_publisher():
    unique_sets = _unique_column_sets(CPSForwardDecision)
    assert ("platform", "conversion_id", "event_name", "advertiser_id", "publisher_id") in unique_sets
    assert ("idempotency_key",) in unique_sets


def test_cps_amount_snapshot_is_separate_from_cpl_conversion_amount():
    columns = CPSForwardDecision.__table__.columns
    assert {"original_amount", "deducted_amount", "final_amount", "currency_source", "rule_snapshot"} <= set(columns.keys())
    assert columns["publisher_id"].nullable is False
