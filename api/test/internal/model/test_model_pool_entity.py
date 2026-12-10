from internal.model.resource_pool_entity import ResourcePoolConfig


def test_resource_pool_config_has_cost_columns():
    columns = ResourcePoolConfig.__table__.columns.keys()
    assert "input_cost_per_1k_tokens" in columns
    assert "output_cost_per_1k_tokens" in columns