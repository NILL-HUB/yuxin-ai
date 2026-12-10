"""把「记忆检索查询改写」绑定到 1s 级小模型（ops 一次性动作）。

做三件事（都走产品既有的写入路径，不写业务代码里的直连 INSERT）：

1. 模型池登记 `THUDM/GLM-4-9B-0414`（SiliconFlow，chat，tier 1）——等价于管理员在
   「模型池」新增一行；
2. `PublicAIFeatureService.ensure_builtin_features()` 补齐 `memory_query_rewrite`
   的 feature 行（只补不删）；
3. 用 admin 更新接口的同一实现 `_update_public_ai_feature` 绑定模型（含 active 校验）。

为什么必须绑小模型：改写与首轮检索串行，计入对话召回预算（普通 6s）。实测
deepseek-v4.1-flash 5.31s（p90 6.64s）会吃掉预算；GLM-4-9B 0.34s，效果相同
（717 条合成语料未命中救回 23/25、已命中零破坏）。

用法（容器内）::

    PYTHONPATH=/app/api python scripts/memory_eval/bind_query_rewrite_model.py
"""

from __future__ import annotations

import uuid

from app.http.app import app

MODEL_NAME = "THUDM/GLM-4-9B-0414"
FEATURE_KEY = "memory_query_rewrite"


def main() -> None:
    with app.app_context():
        from app.http.admin_routes_8 import _update_public_ai_feature
        from internal.extension.database_extension import db
        from internal.model.resource_pool_entity import ResourcePoolConfig
        from internal.service.public_ai_feature_service import PublicAIFeatureService

        row = (
            db.session.query(ResourcePoolConfig)
            .filter_by(model_name=MODEL_NAME)
            .first()
        )
        if row is None:
            row = ResourcePoolConfig(
                id=uuid.uuid4(),
                provider="SiliconFlow",
                model_name=MODEL_NAME,
                display_name="GLM-4-9B（记忆查询改写）",
                tier="1",
                capabilities=["轻量", "中文改写"],
                price_per_1k_tokens=0,
                status="active",
                priority=0,
                model_type="chat",
                compatible_api="openai",
                description="智谱 GLM-4-9B：0.34s 级中文小模型，用于记忆检索的查询改写",
                max_input_tokens=8192,
                max_output_tokens=1024,
            )
            db.session.add(row)
            db.session.commit()
            print(f"model registered: {row.id}")
        else:
            print(f"model exists: {row.id}")

        created = PublicAIFeatureService(db=db).ensure_builtin_features()
        print(f"features ensured: +{created}")

        record = _update_public_ai_feature(
            FEATURE_KEY,
            {"model_config_id": str(row.id), "enabled": True},
        )
        print(
            "bound:",
            getattr(record, "feature_key", FEATURE_KEY),
            "->",
            getattr(record, "model_config_id", None),
            "enabled=",
            getattr(record, "enabled", None),
        )


if __name__ == "__main__":
    main()
