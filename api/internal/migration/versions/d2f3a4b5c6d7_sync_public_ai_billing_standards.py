"""公共 AI 配置计费口径全量同步（2026-12-18）

Revision ID: d2f3a4b5c6d7
Revises: f9c8b7a6d5e4
Create Date: 2026-12-18

按 2026-12-18 计费口径同步：
- 用户会话/主动式/定时/记忆工作类 billable=true；平台治理项保持 false；
- 删除 admin_agent（平台治理不再绑定模型）与 memory_policy_routing（死配置）；
- 同步名称/分类/描述/档位/模型类型；
- 纯计费开关项清空无效模型绑定。
"""
from alembic import op
import sqlalchemy as sa

revision = "d2f3a4b5c6d7"
down_revision = "f9c8b7a6d5e4"
branch_labels = None
depends_on = None

_FEATURES = [
    ('assistant_agent', '首页助手对话', 'chat', '首页助手（小钰）主对话模型：**在「公共 AI 配置」绑定后优先生效**；未绑定时按 global-control-config 的 model_routing.assistant_fallback_tier 走档位池', '3', 'chat', True),
    ('home_session_route', '主页会话路由', 'routing', '判断主页新消息是否指代历史会话（resume/new/clarify）；未绑定时降级为反问，不猜', '1', 'chat', True),
    ('thought_summary', '思考摘要旁白', 'chat', '异步把本轮已完成的工具动作压成一句口语旁白（不阻塞主流式，计入当前消息消耗）', '1', 'chat', True),
    ('action_content_review', '行动内容审查', 'chat', '对外发送/发布前独立审查内容风险（只升级不降级；未绑定则一律需确认）', '1', 'chat', True),
    ('proactive_assessment', '主动事件研判', 'chat', '判断模糊的主动候选是否值得进入动态流（不执行动作，默认 observe）', '1', 'chat', True),
    ('agent_evolution', '垂直 Agent 自进化', 'chat', '识别用户重复任务并生成/优化垂直应用配置（会话内由用户重复任务派生时计入用户消耗）', '2', 'chat', True),
    ('conductor', '指挥官决策', 'routing', 'LLM 指挥官：任务规划、Agent 派发、模型档位匹配', '3', 'chat', True),
    ('pool_intent_resolution', '子池匹配', 'routing', '按语义把用户意图匹配到 Agent 子池（首页与旧 Orchestrator 共用）', '2', 'chat', False),
    ('tool_selection', '工具选择', 'routing', '按查询语义选择最相关的 builtin 工具（首页与旧 Orchestrator 共用）', '2', 'chat', True),
    ('subtask_completion_evaluation', '子任务完成度评估', 'routing', '编排层兜底评审子代理回答是否真正完成子任务（仅在结果可疑时调用一次）', '2', 'chat', True),
    ('quality_attribution', '任务失败归因', 'routing', '离线把未解决/失败的任务片段归因到固定枚举，供质量改进使用（每账号每轮限量）', '2', 'chat', False),
    ('public_agent_router', '公共 Agent 路由裁决', 'routing', '在召回的公共 Agent 候选中做二次相关性裁决，决定委派哪些 Agent', '2', 'chat', True),
    ('schedule_intent_parser', '定时任务配置解析', 'routing', '把用户一句话需求解析为 6 段秒级 cron + 精化 prompt + 缺失字段反问', '3', 'chat', True),
    ('vision_analyze', '视觉分析（图片/视频帧识别）', 'assistant', '多模态视觉模型：图片 OCR 与摘要、视频关键帧/逐帧画面描述（L1 解析、视频时间线、以图搜图的视觉编码输入来源）', '2', 'chat', True),
    ('image_generation', '图片生成', 'generation', '文生图/改图/拆图层（按张 × 单张像素分档计价；价格与档位配置在模型池）', '2', 'image_generation', True),
    ('video_generation', '视频生成', 'generation', '文生视频/图生视频（按实际出片秒数计价；价格配置在模型池）', '3', 'video_generation', True),
    ('tts', '语音合成', 'generation', '文本转语音（按实际合成量计价；价格配置在模型池）', '2', 'tts', True),
    ('asr', '语音识别', 'generation', '语音转文本（按实际识别量计价；价格配置在模型池）', '2', 'asr', True),
    ('ocr', 'OCR 文字识别', 'generation', '图片文字识别（按次计价；价格配置在模型池）', '2', 'ocr', True),
    ('app_auto_creation', '应用自动创建', 'assistant', '从用户描述自动生成应用草稿', '1', 'chat', True),
    ('assistant_agent_intro', '辅助 Agent 介绍', 'conversation', '生成辅助 Agent 的开场白/介绍文案', '1', 'chat', True),
    ('code_assistant', '代码助手', 'assistant', '对话内代码编写、解释与调试', '1', 'chat', True),
    ('conversation_summary', '会话摘要', 'conversation', '为长会话生成可读摘要/自动命名（会话内自然衍生，归因到触发消息并计入会话消耗）', '1', 'chat', True),
    ('direct_answer', '直接回答', 'conversation', '无需工具/编排的轻量直接回答', '1', 'chat', True),
    ('icon_image_generation', '图标图像生成', 'icon', '为应用/工具/知识库生成图标图像', '1', 'image_generation', True),
    ('icon_prompt', '图标提示词生成', 'icon', '把名称/描述转成图标生成提示词', '1', 'chat', True),
    ('intent_recognition', '意图识别', 'routing', '首页/入口的轻量意图识别', '1', 'chat', False),
    ('memory_compression', '记忆压缩', 'memory', '长记忆内容的压缩与要点提取', '1', 'chat', True),
    ('memory_conflict_detection', '记忆冲突检测', 'memory', '检测新旧记忆之间的冲突', '1', 'chat', True),
    ('memory_consolidation', '记忆巩固', 'memory', '把情景记忆巩固为长期知识', '1', 'chat', True),
    ('memory_digest', '记忆摘要', 'memory', '生成用户记忆摘要', '1', 'chat', True),
    ('memory_entity_extraction', '实体关系抽取', 'memory', '从对话中抽取实体与关系', '1', 'chat', True),
    ('memory_query_rewrite', '记忆检索查询改写', 'memory', '召回前把口语问句改写成完整检索查询，与原查询并集召回（超时/失败自动退回单查询）', '1', 'chat', True),
    ('memory_explicit_detection', '显式陈述检测', 'memory', '判断用户是否显式要求记住某事', '1', 'chat', True),
    ('memory_salience_scoring', '显著性评分', 'memory', '评估记忆内容的显著性/值得记住程度', '1', 'chat', True),
    ('memory_skill_emergence', '技能涌现', 'memory', '从重复任务中归纳可复用技能（含检索指纹）', '1', 'chat', True),
    ('memory_write_conflict_resolution', '写时冲突判定', 'memory', '写入记忆时判定覆盖/合并/冲突处理', '1', 'chat', True),
    ('prompt_optimization', '提示词优化', 'assistant', '优化用户提供的提示词', '1', 'chat', True),
    ('rerank_fallback', '重排兜底', 'conversation', '无专用 rerank 模型时的 LLM 重排兜底', '1', 'chat', True),
    ('schema_assistant', 'Schema 助手', 'assistant', '辅助生成/修正 OpenAPI 与 MCP Schema', '1', 'chat', True),
    ('tag_assignment', '标签分配', 'assistant', '为应用/工作流/知识库自动分配标签', '1', 'chat', True),
    ('knowledge_query_rewrite', '知识库查询改写', 'general', '知识库检索无命中时改写查询/HyDE 扩展（可按功能开关关闭或绑定专用模型）', '1', 'chat', True),
    ('digital_human', '数字人口播（按秒）', 'chat', '口播视频按实际时长计费，提交预扣、完成多退少补', '1', 'digital_human', True),
    ('persona_guide', '分身创作导师', 'conversation', 'L1 对话式创作的导师模型：根据问答生成结构化分身草稿（用户主动操作，计入用户消耗）', '1', 'chat', True),
    ('persona_call', '合伙人分身调用', 'conversation', '调用分身时按分身单价扣算力；关闭 billable 则平台承担', '1', 'persona', True),
]
_BILLING_ONLY = ('digital_human', 'image_generation', 'ocr', 'persona_call', 'asr', 'tts', 'video_generation')


def upgrade() -> None:
    conn = op.get_bind()
    for key, name, category, description, tier, model_type, billable in _FEATURES:
        conn.execute(
            sa.text(
                "INSERT INTO public_ai_feature_config "
                "(feature_key, feature_name, feature_category, feature_description, "
                " model_config_id, enabled, fallback_tier, model_type, billable, "
                " deprecated, extra_config, updated_at, created_at) "
                "VALUES (:key, :name, :category, :description, NULL, true, :tier, "
                " :model_type, :billable, false, '{}'::jsonb, NOW(), NOW()) "
                "ON CONFLICT (feature_key) DO UPDATE SET "
                " feature_name = EXCLUDED.feature_name, "
                " feature_category = EXCLUDED.feature_category, "
                " feature_description = EXCLUDED.feature_description, "
                " fallback_tier = EXCLUDED.fallback_tier, "
                " model_type = EXCLUDED.model_type, "
                " billable = EXCLUDED.billable, "
                " updated_at = NOW()"
            ),
            {
                "key": key,
                "name": name,
                "category": category,
                "description": description,
                "tier": tier,
                "model_type": model_type,
                "billable": bool(billable),
            },
        )
    conn.execute(
        sa.text(
            "DELETE FROM public_ai_feature_config "
            "WHERE feature_key IN ('admin_agent', 'memory_policy_routing')"
        )
    )
    conn.execute(
        sa.text(
            "UPDATE public_ai_feature_config SET model_config_id = NULL, model_type = 'billing' "
            "WHERE feature_key IN ('image_generation', 'video_generation', 'tts', 'asr', "
            "'ocr', 'digital_human', 'persona_call')"
        )
    )


def downgrade() -> None:
    # 数据口径迁移：仅恢复被删除的两行历史配置（不还原旧 billable/描述）。
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT INTO public_ai_feature_config "
            "(feature_key, feature_name, feature_category, feature_description, "
            " model_config_id, enabled, fallback_tier, model_type, billable, "
            " deprecated, extra_config, updated_at, created_at) "
            "VALUES ('admin_agent', '管理端 Agent 对话', 'routing', "
            " '管理端 Agent 的对话与板块动作执行（受管理员监督的后台自动化）', "
            " NULL, true, '3', 'chat', false, false, '{}'::jsonb, NOW(), NOW()) "
            "ON CONFLICT (feature_key) DO NOTHING"
        )
    )
    conn.execute(
        sa.text(
            "INSERT INTO public_ai_feature_config "
            "(feature_key, feature_name, feature_category, feature_description, "
            " model_config_id, enabled, fallback_tier, model_type, billable, "
            " deprecated, extra_config, updated_at, created_at) "
            "VALUES ('memory_policy_routing', '查询意图分类', 'memory', "
            " '记忆检索前的查询意图与视图选路', "
            " NULL, true, '1', 'chat', false, false, '{}'::jsonb, NOW(), NOW()) "
            "ON CONFLICT (feature_key) DO NOTHING"
        )
    )
