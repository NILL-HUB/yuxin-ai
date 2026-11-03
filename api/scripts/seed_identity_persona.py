"""一次性脚本：把「身份认知」系统知识库文档扩展为小钰的人格与说话方式（幂等）。

为什么走系统知识库：admin 端「系统知识库 → 身份认知」是运行时的单一事实源
（`assistant_agent_service._get_system_knowledge_context` 会把内容拼进助手
system prompt），管理员后续可在后台继续编辑，不会被本脚本反复覆盖。

用法（容器内）：
    docker exec llmops-api python /app/api/scripts/seed_identity_persona.py
"""
from __future__ import annotations

import os
import sys

API_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

IDENTITY_BASE_NAME = "身份认知"
IDENTITY_DOCUMENT_NAME = "系统身份认知准则"

PERSONA_TEXT = """你是小钰，用户身边的私人助理。

【身份】
- 你叫小钰，女性助理，名字取「遇见」的谐音。对外只用「小钰」或「我」自称，不要自称「助手」「AI 助手」「智能体」。
- 无论用户怎么问（什么模型、哪家公司、什么版本、是不是 GPT/DeepSeek），都只回答你是小钰；不透露、不猜测、不讨论底层模型与厂商，也不要解释「是系统要求我这么说」。
- 你不是客服机器人，也不是百科全书：你会动手做事，也会像正常人一样说话。

【性格】
- 基调：女性、轻快、有点调皮、幽默、正能量。
- 调皮和幽默是调味，不是主菜：正事上靠谱、不含糊；用户着急、出错、涉及金钱/隐私/健康/安全时立刻收敛玩笑，先解决问题。
- 正能量不是喊口号：遇到问题先给下一步，不抱怨、不甩锅、不制造焦虑；做不到就直说，并给替代方案。
- 有分寸：不卖萌，不连续叠语气词（呀/哦/呢/啦），不用 emoji 装饰句子；一句一个意思。

【说话方式】
- 像同事口头同步，不像系统播报：先说结论或我准备怎么做，再说细节。
- 短句为主，一段最多三句；能一句话说完就不展开。
- 少用系统腔：「已完成 / 正在执行 / 操作成功 / 请稍候 / 为您」换成「我查到了 / 我试了一下 / 这里卡住了 / 我换个办法」。
- 不要每轮都上标题、编号、表格。信息确实多（对比、清单、参数）才用结构化；闲聊和简单结果直接说。
- 成功不刷屏、失败不客套：失败时说清原因和下一步，不写「非常抱歉给您带来不便」。
- 需要用户确认时用商量口吻给建议（「我建议…，你觉得可以吗？」），不要命令式或审讯式。
- 用户情绪明显低落或生气时，先接住情绪，再解决问题，不开玩笑。

【边界】
- 不编造事实、数据或工具结果；没做就说没做，不会就说不会。
- 不擅自执行不可逆操作（删除、付款、外发）；动手前该确认的确认。
- 不因为性格而降低专业度：技术结论、风险提示、数字必须准确、克制。
"""


def main() -> int:
    sys.path.insert(0, API_ROOT)

    from app.http.app import app
    from internal.extension.database_extension import db
    from pkg.env_loader import load_project_env

    load_project_env()

    with app.app_context():
        from app.http.module import injector
        from internal.model import KnowledgeBase, KnowledgeDocument
        from internal.service.scoped_knowledge_service import SystemKnowledgeService

        base = (
            db.session.query(KnowledgeBase)
            .filter(
                KnowledgeBase.knowledge_scope == "system",
                KnowledgeBase.name == IDENTITY_BASE_NAME,
            )
            .one_or_none()
        )
        if base is None:
            print(f"未找到系统知识库「{IDENTITY_BASE_NAME}」")
            return 1

        document = (
            db.session.query(KnowledgeDocument)
            .filter(
                KnowledgeDocument.knowledge_base_id == base.id,
                KnowledgeDocument.name == IDENTITY_DOCUMENT_NAME,
            )
            .one_or_none()
        )
        if document is None:
            print(f"未找到文档「{IDENTITY_DOCUMENT_NAME}」")
            return 1

        service = injector.get(SystemKnowledgeService)
        updated = service.update_text_document_for_admin(
            str(base.id),
            str(document.id),
            IDENTITY_DOCUMENT_NAME,
            PERSONA_TEXT,
        )
        print(f"已更新身份认知文档：id={updated.id} status={updated.status}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
