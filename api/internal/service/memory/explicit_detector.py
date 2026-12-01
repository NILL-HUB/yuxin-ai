"""显式陈述检测器（Explicit Statement Detector）。

三层决策架构的第一层，负责识别用户消息中的显式陈述（如"我喜欢苹果"、
"我习惯早起"、"我擅长 Python"），输出 ExplicitDetectionResult。

设计要点:
    - 7 类正则模式库：preference/habit/identity/aversion/goal/meta_instruction/capability
    - 两阶段判定：正则预筛（快速过滤） → LLM 确认（语义提取）
    - 降级策略：LLM 不可用或超时 → 纯正则结果（confidence=0.6）
    - 输出主体/谓词/客体三元组，作为实体种子与关系边构建依据

决策路径（由 MemoryWriteService 编排）:
    - confidence >= fast_path_threshold (0.85)：快路径，直接 FULL 写入
    - boost_threshold (0.5) <= confidence < fast_path_threshold：拉高路径，
      传入 explicitness=0.8 走 6 因子评分
    - confidence < boost_threshold：非显式，走原 5 因子评分

设计参考:
    docs/prd/memory-write-optimization-design.md §3 三层决策架构
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from injector import inject
from pydantic import BaseModel, Field

from internal.config.memory_settings import settings
from internal.model.memory_models import (
    ExplicitCategory,
    ExplicitDetectionResult,
    ExplicitPolarity,
    MemoryEvent,
)
from internal.service.language_model_service import LanguageModelService
from internal.service.memory.metrics import MetricsCollector

logger = logging.getLogger(__name__)


# =========================================================
# LLM 结构化输出辅助模型
# =========================================================


class _ExplicitLLMResult(BaseModel):
    """LLM 显式陈述确认结果。"""

    is_explicit: bool = Field(..., description="是否为显式陈述")
    category: str = Field(
        ...,
        description=(
            "分类：preference/habit/identity/aversion/goal/meta_instruction/"
            "capability/health/relationship/constraint/none"
        ),
    )
    polarity: str = Field(..., description="极性：positive/negative/neutral")
    confidence: float = Field(..., ge=0.0, le=1.0, description="置信度 0-1")
    subject: str = Field(..., description="主体（实体，通常是用户关注的事物，如'苹果'、'Python'）")
    predicate: str = Field(..., description="谓词（如喜欢、讨厌、擅长）")
    object: str = Field(default="", description="客体（如有，如具体事物）")
    reasoning: str = Field(..., description="判断理由")


# =========================================================
# 10 类正则模式库
# =========================================================
# 每项为 (正则, 极性)。正则只做粗筛（作为 LLM 的 hint 或降级兜底），
# 语义判定与三元组提取交给 LLM。
#
# ⚠️ **dict 的插入顺序就是优先级**：`_regex_prescan` 返回的 `hits[0]` 是主类别，
# 所以越靠前越优先。健康类必须排在 AVERSION 之前——否则「我对花粉过敏」
# 会先命中 AVERSION 的「我对…过敏」模式，健康事实被当成喜恶。

_EXPLICIT_PATTERNS: dict[ExplicitCategory, list[tuple[re.Pattern, ExplicitPolarity]]] = {
    ExplicitCategory.HEALTH: [
        # 疾病/诊断
        (re.compile(
            r"我(?:有|得了|查出|确诊|患上|换有|做过)"
            r".{0,8}(?:病|炎|症|癌|结石|高血压|糖尿病|心脏病|哮喘|抑郁|焦虑)"
        ), ExplicitPolarity.NEGATIVE),
        # 身体限制/医生嘱托
        (re.compile(r"(?:医生|大夫|医院)(?:说|让|要求|叮嘱|嘱咐|建议)我"), ExplicitPolarity.NEGATIVE),
        (re.compile(r"我.{0,6}(?:不能吃|不能喝|忌口|戒了|戒酒|戒烟|忌烟|忌辣|忌辛)"), ExplicitPolarity.NEGATIVE),
        # 过敏/体质（**必须在 AVERSION 之前**，过敏是身体事实不是喜恶）
        (re.compile(r"我(?:对).{0,10}(?:过敏|不耐受)"), ExplicitPolarity.NEGATIVE),
        # 手术/治疗史（写在 identity 的「我做…」之前，否则会被身份抢走）
        (re.compile(r"我(?:做过|动过|接受过).{0,8}(?:手术|治疗|化疗|理疗|透析)"), ExplicitPolarity.NEGATIVE),
        # 康复/好转
        (re.compile(r"我.{0,8}(?:已经好了|痊愈|康复|恢复健康|出院了)"), ExplicitPolarity.POSITIVE),
    ],
    ExplicitCategory.CONSTRAINT: [
        # 业务硬边界：只做/不做/必须/一律。
        #
        # 主语常常省略（「只接二手房翻新」「装修只用立邦漆」），不能要求「我」
        # 前缀——2026-12-01 实测这两种最典型的约束表达在带前缀时全部漏检。
        (re.compile(r"[只仅](?:接|做|用|收|卖|提供|接受|认|要)"), ExplicitPolarity.NEUTRAL),
        # 「我从不接清包」——宾语五花八门，动词后不限定字表，用「接+任意宾语」。
        (re.compile(r"(?:一概|一律|绝对|从来|压根|根本)(?:不|没)(?:接|做|用|收|卖|考虑)"), ExplicitPolarity.NEGATIVE),
        (re.compile(r"我(?:从不|从来不|绝不|绝不)(?:接|做|用|收|卖)"), ExplicitPolarity.NEGATIVE),
        (re.compile(r"(?:必须|务必|只能|一定要|硬性要求)(?:用|走|按|通过|是)"), ExplicitPolarity.NEUTRAL),
        # 「别的一概不用」「其他一律不做」这类后置强调
        (re.compile(r"(?:别的|其他|其它|剩下的)(?:一概|一律|都)?(?:不|没)(?:用|要|接|做)"), ExplicitPolarity.NEGATIVE),
    ],
    ExplicitCategory.RELATIONSHIP: [
        # 下属/团队
        (re.compile(r"我(?:手下|团队|公司|店里|工地)(?:有|带|管|雇)"), ExplicitPolarity.NEUTRAL),
        (re.compile(r"我(?:手下带|带着|管着).{0,6}(?:个|人|号)"), ExplicitPolarity.NEUTRAL),
        # 家人/亲友
        (re.compile(r"我(?:老婆|老公|爱人|媳妇|丈夫|妻子|爸|妈|父亲|母亲|儿子|女儿|孩子|哥|姐|弟|妹)"), ExplicitPolarity.NEUTRAL),
        # 客户/合作方
        (re.compile(r"我(?:的)?(?:客户|客人|合作方|供应商|甲方|乙方)(?:主要|大多|都|一般)?"), ExplicitPolarity.NEUTRAL),
    ],
    ExplicitCategory.PREFERENCE: [
        # 正向偏好
        # 允许「我」与谓词之间插入程度副词（2026-12-01 实测漏检）：
        # 「我很爱吃辣」「我很喜欢吃辣」「我特别爱喝咖啡」——原正则要求紧邻，
        # 这类最典型的偏好陈述全部漏检，导致画像库拿不到偏好数据。
        (re.compile(
            r"我(?:很|挺|特|超|非常|特别|比较|相当|十分|尤其|最|真的|确实|一向|一直|也|都|就)?"
            r"(?:喜欢|喜爱|爱|偏好|钟爱|偏爱|中意|看好|爱吃|爱喝|爱玩|爱看|爱听)"
        ), ExplicitPolarity.POSITIVE),
        (re.compile(r"我(?:的偏好|的喜好|的爱好|的口味|的喜爱)(?:是|为|偏向)"), ExplicitPolarity.POSITIVE),
        # 负向偏好
        (re.compile(
            r"我(?:很|挺|特|超|非常|特别|比较|相当|十分|真的|确实)?"
            r"(?:不喜欢|不爱|反感|没感觉|不感冒|不感兴趣|不太喜欢|不是很喜欢)"
        ), ExplicitPolarity.NEGATIVE),
    ],
    ExplicitCategory.HABIT: [
        (re.compile(
            r"我(?:很|挺|特|超|非常|特别|比较|相当|也|都|一般|通常|平时)?"
            r"(?:习惯|通常|经常|总是|一般|常常|惯常|习惯性|一向|向来|历来|往常|平日|大抵|多半)"
        ), ExplicitPolarity.NEUTRAL),
        (re.compile(r"我(?:每天|每周|每月|每年|每次|每逢|每天)(?:都|会)?"), ExplicitPolarity.NEUTRAL),
        (re.compile(r"我(?:习惯于|习惯性地)"), ExplicitPolarity.NEUTRAL),
    ],
    ExplicitCategory.IDENTITY: [
        (re.compile(r"我(?:是|叫|名为|名叫|身为|作为)"), ExplicitPolarity.NEUTRAL),
        # 2026-12-01 实测漏检：「我姓李」「我做装修的」「我干装修的」——
        # 中文自我介绍最常用的三种句式，原正则一个都没覆盖。
        #
        # ⚠️ 但这三个动词极易**误吞关系/约束表达**（2026-12-01 生产实测）：
        #   「我手下带七个人」  → 被「我带」吞成 identity（应 relationship）
        #   「我的客户主要是…」→ 被「我做」…实际是「客户」被后续规则抢
        #   「我只接二手房翻新」→ identity（应 constraint）
        # 原正则 `我(?:姓|做|干|搞|从事|经营|开)(?:着|的)?[一-鿿]` 的
        # `[一-鿿]` 匹配任意汉字，等于「我+动词+任何字」全中。
        #
        # 修法：动词后必须紧跟**行业/职业词**，并显式排除关系语义
        # （带/管/有/的客户/的团队/的兄弟/的伙计）。
        (re.compile(
            r"我(?:姓)[一-鿿]"
            # 「我在杭州开面馆」「我经营一家店」——地点/量词可插在动词与行业词之间
            r"|我(?:在|于).{0,8}?(?:开|做|干|搞|经营)"
            r".{0,4}?(?:装修|家装|设计|工程|施工|销售|餐饮|面馆|店|铺|厂|批发|贸易|"
            r"软件|开发|编程|运营|财务|会计|教育|培训|房产|中介|物流|运输)"
            r"|我(?:做|干|搞|从事|经营|开)"
            r"(?!活|完|好|过|了|嘛|吧|啊|错|对|成)"
            r"(?:装修|家装|设计|工程|施工|销售|餐饮|面馆|店|铺|厂|批发|贸易|"
            r"软件|开发|编程|运营|财务|会计|教育|培训|律师|医生|护士|司机|保安|"
            r"房产|中介|物流|运输|[一-鿿]{0,3}行业|[一-鿿]{0,3}这行)"
        ), ExplicitPolarity.NEUTRAL),
        (re.compile(r"我(?:的身份|职业|角色|岗位|职位|工作|专业|籍贯|性别)(?:是|为)"), ExplicitPolarity.NEUTRAL),
    ],
    ExplicitCategory.AVERSION: [
        # 厌恶
        (re.compile(r"我(?:讨厌|厌恶|憎恶|痛恨|反感|嫌弃|受不了|看不惯|嫌|厌烦)"), ExplicitPolarity.NEGATIVE),
        # 恐惧
        (re.compile(r"我(?:害怕|恐惧|畏惧|惧怕|怕|胆怯|忌惮|发怵)"), ExplicitPolarity.NEGATIVE),
        # 注：「我对 X 过敏」已上移到 HEALTH（2026-12-01）——过敏是身体事实，
        # 影响的是安全决策（推荐食物/材料），不是喜恶。留在这里会让健康记忆
        # 被归进「厌恶」分组，模型据此认为「用户不喜欢花粉」而非「接触会出事」。
        # 厌恶变体（"现在看到菠萝就舌头发麻"类表达）
        (re.compile(r"我(?:现在|现在).{0,5}(?:看到|听到|闻到|吃到|想到).{0,10}(?:就|会|都)(?:麻|吐|烦|腻|反胃|不舒服)"), ExplicitPolarity.NEGATIVE),
    ],
    ExplicitCategory.GOAL: [
        (re.compile(r"我(?:想|要|希望|打算|计划|准备|立志|决心|渴望|期望|盼望|想要|意愿)"), ExplicitPolarity.POSITIVE),
        (re.compile(r"我(?:的目标|计划|愿望|理想|愿景|志向|梦想|心愿)(?:是|为)"), ExplicitPolarity.POSITIVE),
        (re.compile(r"我(?:打算|计划)(?:未来|将来|以后|接下来)"), ExplicitPolarity.POSITIVE),
    ],
    ExplicitCategory.META_INSTRUCTION: [
        (re.compile(r"(?:以后|今后|接下来|往后|日后|以后)(?:请|记得|要|不要|别|默认|总是|一直|务必)"), ExplicitPolarity.NEUTRAL),
        (re.compile(r"(?:记住|别忘了|切记|务必|请始终|请永远|请总是|请默认|请务必)"), ExplicitPolarity.NEUTRAL),
        (re.compile(r"请(?:以后|今后|往后)(?:不要|别|避免)"), ExplicitPolarity.NEGATIVE),
    ],
    ExplicitCategory.CAPABILITY: [
        # 正向能力
        (re.compile(r"我(?:擅长|精通|熟练|会|能|掌握|善于|专长|拿手|在行)"), ExplicitPolarity.POSITIVE),
        (re.compile(r"我(?:的强项|的优势|的特长|的专长|的擅长)(?:是|为)"), ExplicitPolarity.POSITIVE),
        # 负向能力
        (re.compile(r"我(?:不擅长|不精通|不会|不能|没掌握|不善于|不在行|不熟练|不熟)"), ExplicitPolarity.NEGATIVE),
    ],
}


# 降级置信度：LLM 不可用时，正则命中即采用此置信度
_FALLBACK_CONFIDENCE = 0.6
# 降级理由前缀
_FALLBACK_REASON_PREFIX = "LLM降级：正则命中"


# =========================================================
# 主检测器
# =========================================================


# 纯任务指令的句首模式（2026-12-01）：这类句子不可能包含用户自我陈述。
# 只在句首匹配——句中出现「帮我」不影响判断（如「我姓李，帮我记账」）。
_TASK_COMMAND_RE = re.compile(
    r"^\s*(?:"
    r"帮我|帮忙|请你|麻烦你|给我|替我"
    # 把字句：「把文件导出成 Excel」「把这个删了」——中文最常见的命令句式
    r"|把(?:这|那|它|文件|内容|这个|那个)"
    # 疑问代词的纯查询：「这个多少钱」「怎么弄」
    r"|这个|那个|怎么|如何|为什么|是不是"
    r"|导出|生成|创建|新建|删除|删掉|清空|修改|改成|翻译|总结|整理|分析|计算|算一下|统计"
    r"|查一下|查询|搜索|搜一下|打开|关闭|发送|上传|下载|转换|格式|排版|重命名"
    r"|设置|添加|新增|更新|同步|备份|恢复|导入"
    r")"
)

# 「句含自我指涉 + 评价/属性谓词」的识别：这类句子即使句首像指令也不能跳。
# 例：「这个我不太喜欢」「那个我讨厌」「这个我擅长」「怎么我不爱吃辣了」
_SELF_PRONOUN_RE = re.compile(r"[我俺咱]")
# 自我陈述的高信号谓词（含否定与程度副词变体）
_STATEMENT_PREDICATE_RE = re.compile(
    r"(?:"
    r"喜欢|喜爱|爱(?:吃|喝|玩|看|听)?|讨厌|厌恶|反感|害怕|怕|擅长|精通|习惯|爱吃|爱喝"
    r"|是(?:做|干|搞|搞装修)?|姓|叫|住|来自|过敏|受不了|不喜欢|不爱|不太|不擅长|不会"
    r"|每天|每周|通常|一般|经常|总是|想|打算|计划|希望|目标|决心"
    r")"
)


def _has_self_reference_predicate(text: str) -> bool:
    """句子是否含「我/俺/咱」+ 评价性/属性性谓词（= 用户自我陈述信号）。

    用于给「任务指令预筛」加保护：句首像指令、但实质是自述的句子不能跳过。
    """
    return bool(_SELF_PRONOUN_RE.search(text)) and bool(
        _STATEMENT_PREDICATE_RE.search(text)
    )
@inject
@dataclass



class ExplicitStatementDetector:
    """显式陈述检测器。

    依赖注入：
        无构造函数依赖。LanguageModelService 通过类方法调用，
        Neo4j/pgvector 不参与检测。
    """

    # ----------------------------------------------------------
    # 主入口
    # ----------------------------------------------------------

    def detect(self, event: MemoryEvent) -> ExplicitDetectionResult:
        """检测事件是否为显式陈述（三层漏斗，2026-12-01 架构调整）。

        ## 为什么改（用户质疑）

        > 「你不能只依靠正则兜底，用户的词汇变化多端，如何确保以后不会出现
        > 同类型的问题？」

        原实现的流程是「正则不命中 → 直接判非显式」，**LLM 永远没有判定机会**。
        实测「我很爱吃辣」「我姓李，做装修的」全部漏检——正则成了唯一决策者，
        每出现新表达就要补一条正则，这是结构性死路。

        ## 现在的三层

        1. **排除式预筛**（零成本）：只排除「明显不是自我陈述」的
           （寒暄/外部事实查询/极短句），其余**全部放行**；
        2. **LLM 判定**（真正决策者）：正则命中就作为 hint 传进去，
           **不命中也不再短路**，让 LLM 独立判断；
        3. **正则兜底**：仅当 LLM 不可用/超时，才用正则结果（confidence=0.6）。

        关键语义变化：正则从「闸门（gate）」降为「提示（hint）」。
        """
        cfg = settings.explicit_detection
        if not cfg.enabled:
            return self._build_not_explicit(event, reason="显式检测已禁用")

        # ===== 第 1 层：排除式预筛（只排除明显不是的）=====
        if getattr(cfg, "prescreen_enabled", True):
            skip_reason = self._should_skip_detection(event)
            if skip_reason:
                MetricsCollector.record_explicit_detection(
                    category="none", stage=f"skip:{skip_reason}"
                )
                return self._build_not_explicit(event, reason=skip_reason)

        # ===== 正则预筛：结果只作为 hint =====
        regex_hits = self._regex_prescan(self._user_statement(event))
        hint_category = regex_hits[0][0] if regex_hits else None
        if hint_category is not None:
            MetricsCollector.record_explicit_detection(
                category=hint_category.value, stage="regex_hit"
            )

        # ===== 第 2 层：LLM 判定（不管正则是否命中都调用）=====
        llm_enabled = bool(getattr(cfg, "llm_judgement_enabled", True))
        if llm_enabled:
            llm_result = self._llm_confirm(event, hint_category)
            if llm_result is not None:
                return self._build_llm_result(event, llm_result)
            # LLM 不可用 → 落到第 3 层

        # ===== 第 3 层：正则兜底（仅 LLM 不可用时）=====
        if regex_hits:
            primary_category, primary_polarity = regex_hits[0]
            return self._build_fallback_result(
                event, primary_category, primary_polarity
            )

        # ===== 第 3b 层：LLM 全失败 + 正则不命中 → 保守判为画像陈述 =====
        #
        # 为什么不再直接判「非陈述」（2026-12-02 生产实测缺陷）：
        # 这里 `return not_explicit` 等于**静默降级成日记**，用户说了却记不住。
        # 而正则覆盖天然有限——「我开车是个老捷达，开了九年了」一条都不中
        # （「我」与「是」之间插了「开车」）。并发压测复现：同一句话单独发判
        # identity、6 条并发时因 LLM 抖动落进这里 → diary。
        #
        # 判据：原话里有自我指涉代词（我/俺/咱）且长度足够（≥6 字），就当作
        # 「可能是画像陈述」——用最低置信度落 FULL。多记一条的成本远低于
        # 「用户说了但系统当没听见」。
        #
        # 安全性：`confidence=0.5` 低于 `fast_path_threshold(0.85)`，编码策略
        # 会走显著性评分；分数不够仍会落日记，因此不会把闲聊硬塞进画像。
        statement = self._user_statement(event)
        if _SELF_PRONOUN_RE.search(statement) and len(statement.strip()) >= 6:
            MetricsCollector.record_explicit_detection(
                category="unknown", stage="llm_unavailable_conservative"
            )
            return ExplicitDetectionResult(
                is_explicit=True,
                category=ExplicitCategory.IDENTITY,
                polarity=ExplicitPolarity.NEUTRAL,
                confidence=0.5,
                subject=None,
                predicate=None,
                object=None,
                reasoning="LLM 不可用且正则未命中；原话含自我指涉，保守按身份陈述处理（不静默丢弃）",
                fallback_used=True,
            )
        return self._build_not_explicit(event, reason="正则未命中且 LLM 不可用")

    @staticmethod
    def _user_statement(event: MemoryEvent) -> str:
        """**只取用户原话**，剥掉助手回复（分类判定的唯一权威输入）。

        ## 为什么必须剥（2026-12-01 生产实测缺陷）

        `event.content` 的形态是 ``"User: {query}\\nAssistant: {ai_response}"``。
        直接拿它做分类，助手回复里的内容会**污染判定**：

        ```
        User: 我的客户主要是二手房业主
        Assistant: 记下了。现在这轮对话里我记着四条：慢性胃炎忌辣忌油；
                   芒果过敏，一吃就起疹子；七个人在城东…
        ```

        → 检测器看到 5 件事，按最显著的判成 `relationship`，
          该条记忆的 explicit_category 变成 relationship，
          但摘要里同时含 health/preference 内容 → 分类与内容错配。

        同一段文字也会被摘要 LLM 误当「本轮用户说的」提炼进去（助手复述的旧内容
        被重复写入新记忆）。

        ## 取法顺序（宽松降级，绝不返回空导致全漏）

        1. `metadata["query"]`（调用方显式转交的用户原话，最准）；
        2. content 里的 `User:` / `用户：` 段落（剥掉 Assistant 之后的部分）；
        3. 整体 content（无结构可切时的兜底，宁可多留也不漏）。
        """
        query = str((getattr(event, "metadata", None) or {}).get("query") or "").strip()
        if query:
            return query
        raw = str(getattr(event, "content", None) or "")
        for user_marker, assistant_marker in (
            ("User:", "Assistant:"),
            ("用户：", "助手："),
        ):
            if user_marker in raw:
                head = raw.split(assistant_marker, 1)[0] if assistant_marker in raw else raw
                return head.replace(user_marker, "", 1).strip()
        return raw

    # ----------------------------------------------------------
    # 第 1 层：排除式预筛
    # ----------------------------------------------------------

    @staticmethod
    def _should_skip_detection(event: MemoryEvent) -> str:
        """判断是否可以「零成本跳过」检测。

        **只用排除法**（明显不是自我陈述的才跳），绝不用「命中法」——
        后者会重新变成「正则闸门」，回到要不断补规则的老路。

        返回跳过原因（空串 = 继续检测）。三类理由：
        - `greeting`：纯寒暄/确认（「你好」「谢谢」「好的」）
        - `external_fact_query`：纯外部事实查询（「今天天气」「多少钱」）
        - `too_short`：去掉标点后不足 4 字（「嗯」「好」）
        """
        text = ExplicitStatementDetector._user_statement(event).strip()
        if not text:
            return "empty"

        # 1) 寒暄/纯外部查询：复用记忆侧的规则判定（单一权威，不另写一套）
        try:
            from internal.service.memory.recall_gate import rule_need

            ruled = rule_need(text)
            if ruled is not None and getattr(ruled, "skip", False):
                reason = str(getattr(ruled, "reason", "") or "")
                if "寒暄" in reason or "礼貌" in reason or "确认" in reason:
                    return "greeting"
                # 时间/天气这类外部事实问题也不可能是「用户自述」
                return "external_fact_query"
        except Exception:
            # 规则判定失败不影响检测（继续走 LLM）
            pass

        # 2) 纯任务指令：以动词/把字句/疑问代词开头的命令句。
        #    ⚠️ **必须排除句含自我指涉 + 评价谓词的情况**——实测发现
        #    「这个我不太喜欢」「那个我讨厌」这类开头是「这个/那个」但实质是
        #    用户自述，若按句首直接跳就会漏检（与旧正则闸门犯同一个错）。
        if _TASK_COMMAND_RE.match(text) and not _has_self_reference_predicate(text):
            return "task_command"

        # 3) 极短句：去掉标点/空白后不足 4 字。
        #    ⚠️ 阈值不能太低——「我姓李」(3 字) 是最典型的身份陈述，
        #    第一版用 <4 把这类全部误跳（实测），改为 <3 且必须**无自我指涉**。
        core = re.sub(r"[\s\W_]+", "", text)
        if len(core) < 3 and not re.search(r"[我俺咱]", core):
            return "too_short"

        return ""

    # ----------------------------------------------------------
    # 正则预筛
    # ----------------------------------------------------------

    def _regex_prescan(
        self, content: str
    ) -> list[tuple[ExplicitCategory, ExplicitPolarity]]:
        """正则预筛，返回所有命中的 (类别, 极性) 列表。

        多个类别可能同时命中（如"我喜欢 Python 且擅长它"同时命中
        preference 和 capability），按命中顺序返回。
        """
        hits: list[tuple[ExplicitCategory, ExplicitPolarity]] = []
        for category, patterns in _EXPLICIT_PATTERNS.items():
            for pattern, polarity in patterns:
                if pattern.search(content):
                    hits.append((category, polarity))
                    break  # 同类只记录一次
        return hits

    # ----------------------------------------------------------
    # LLM 确认（带超时与降级）
    # ----------------------------------------------------------

    def _llm_confirm(
        self, event: MemoryEvent, hint_category: Optional[ExplicitCategory] = None
    ) -> Optional[_ExplicitLLMResult]:
        """调用 LLM 进行语义确认与三元组提取。

        探针检测到死机或异常时返回 None，触发降级路径。
        降级时不写入任何记忆（宁可不写也不写垃圾）。

        Args:
            event: 原始记忆事件
            hint_category: 正则预筛给出的候选类别（作为 LLM 提示）

        Returns:
            _ExplicitLLMResult 或 None（降级）
        """
        from internal.service.memory.llm_activity_probe import LLMActivityTimeoutError

        cfg = settings.explicit_detection
        if not cfg.llm_fallback_enabled:
            # 配置禁用 LLM，直接走降级
            return None

        prompt = self._build_prompt(event, hint_category)

        # 两次尝试（2026-12-02 生产实测缺陷）。
        #
        # ## 缺陷
        #
        # 原实现失败一次就 `return None` → 落到第 3 层正则兜底。但正则覆盖
        # 有限，很多真实自述根本不命中（实测「我开车是个老捷达，开了九年了」
        # 一条都不中——「我」与「是」之间插了「开车」）。于是**只要 LLM 抖一次，
        # 这条信息就从长期记忆变成日记**，表现为「用户说了但它不记得」。
        #
        # 并发压测复现：同一句「我开车是个老捷达」，
        #   单独发 → identity（LLM 正常）
        #   6 条并发 → diary（LLM 抖动，正则又不命中）
        #
        # ## 为什么只重试一次
        #
        # 判定是异步后台任务，多花 1–2s 可接受；但重试太多会在模型故障时
        # 放大队列压力。一次重试即能覆盖绝大多数瞬时抖动（429/连接重置）。
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                # 使用 LLMActivityProbe 探针包装，检测模型活性
                # 探针每 60s 检测一次，模型仍在产出 token 就继续等待，死机才终止
                return self._call_llm_structured(prompt, _ExplicitLLMResult)
            except LLMActivityTimeoutError as exc:
                # 探针判定死机：模型确实卡死，重试无意义
                logger.warning(
                    "explicit_detector: LLM 探针检测到死机，终止判定（不写垃圾）: %s",
                    exc,
                )
                return None
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    logger.warning(
                        "explicit_detector: LLM 确认异常，重试一次: %s",
                        str(exc)[:120],
                    )
                    continue
        logger.warning(
            "explicit_detector: LLM 两次均失败，降级为纯正则", exc_info=last_exc
        )
        return None

    def _call_llm_structured(
        self, prompt: str, response_model: type
    ) -> Any:
        """通用结构化 LLM 调用（复用 SalienceScorer 模式）。

        使用 LLMActivityProbe 探针包装，检测模型活性，死机时抛出异常。
        """
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )

        llm = LanguageModelService.get_feature_model("memory_explicit_detection")
        result = LLMActivityProbe.invoke_structured_with_probe(
            llm, response_model, prompt, feature_key="memory_explicit_detection"
        )
        self._record_llm_tokens(llm, result, prompt)
        return result

    @staticmethod
    def _record_llm_tokens(llm: Any, result: Any, prompt: str) -> None:
        """从 LLM 响应中提取 token 使用量并记录指标。"""
        try:
            tokens = 0
            usage = getattr(result, "usage_metadata", None)
            if isinstance(usage, dict):
                tokens = int(usage.get("total_tokens", 0))
            if tokens <= 0:
                resp_meta = getattr(result, "response_metadata", None)
                if isinstance(resp_meta, dict):
                    token_usage = resp_meta.get("token_usage", {})
                    tokens = int(token_usage.get("total_tokens", 0))
            if tokens <= 0:
                tokens = max(1, len(prompt) // 4)
            model_name = (
                getattr(llm, "model_name", None)
                or getattr(llm, "model", None)
                or "unknown"
            )
            MetricsCollector.record_llm_tokens(
                str(model_name), "explicit_detection", tokens
            )
        except Exception:
            logger.debug("_record_llm_tokens: 提取 token 失败", exc_info=True)

    def _build_prompt(
        self, event: MemoryEvent, hint_category: Optional[ExplicitCategory] = None
    ) -> str:
        """构造 LLM 判定 prompt。

        ``hint_category`` 为空时（正则未命中），提示 LLM「请独立判断」而不是
        给一个假候选——否则模型可能被无效 hint 带偏。
        """
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        recent_context = "\n".join(event.context_messages[-3:]) or "(无上下文)"
        template = SystemPromptLibraryService().get_prompt_or_default(
            "memory_explicit_detection_prompt"
        )
        return template.format(
            hint_category=(
                hint_category.value
                if hint_category is not None
                else "（正则未命中，请独立判断；不要因为没给候选就默认判非陈述）"
            ),
            # 只把**用户原话**给 LLM（2026-12-01）：带上助手回复会让 LLM
            # 把助手复述的旧事实也当成「用户这轮说的」，判出与内容不匹配的类别。
            event_content=self._user_statement(event),
            recent_context=recent_context,
        )

    # ----------------------------------------------------------
    # 结果组装
    # ----------------------------------------------------------

    def _build_llm_result(
        self, event: MemoryEvent, llm_result: _ExplicitLLMResult
    ) -> ExplicitDetectionResult:
        """组装 LLM 确认结果。"""
        # 解析类别（LLM 可能返回 "none" 或无效值）
        category = self._parse_category(llm_result.category)
        polarity = self._parse_polarity(llm_result.polarity)

        is_explicit = bool(llm_result.is_explicit and category is not None)

        if is_explicit:
            MetricsCollector.record_explicit_detection(
                category=category.value, stage="llm_confirmed"
            )

        return ExplicitDetectionResult(
            is_explicit=is_explicit,
            category=category if is_explicit else None,
            polarity=polarity,
            confidence=float(llm_result.confidence) if is_explicit else 0.0,
            subject=llm_result.subject.strip() if is_explicit and llm_result.subject else None,
            predicate=llm_result.predicate.strip() if is_explicit and llm_result.predicate else None,
            object=llm_result.object.strip() if is_explicit and llm_result.object else None,
            reasoning=llm_result.reasoning,
            fallback_used=False,
        )

    def _build_fallback_result(
        self,
        event: MemoryEvent,
        category: ExplicitCategory,
        polarity: ExplicitPolarity,
    ) -> ExplicitDetectionResult:
        """组装降级结果（纯正则，confidence=0.6）。"""
        MetricsCollector.record_explicit_detection(
            category=category.value, stage="fallback"
        )
        return ExplicitDetectionResult(
            is_explicit=True,
            category=category,
            polarity=polarity,
            confidence=_FALLBACK_CONFIDENCE,
            subject=None,  # 降级时无法提取三元组
            predicate=None,
            object=None,
            reasoning=f"{_FALLBACK_REASON_PREFIX} {category.value}({polarity.value})",
            fallback_used=True,
        )

    def _build_not_explicit(
        self, event: MemoryEvent, reason: str
    ) -> ExplicitDetectionResult:
        """构建非显式结果。"""
        return ExplicitDetectionResult(
            is_explicit=False,
            category=None,
            polarity=ExplicitPolarity.NEUTRAL,
            confidence=0.0,
            subject=None,
            predicate=None,
            object=None,
            reasoning=reason,
            fallback_used=False,
        )

    @staticmethod
    def _parse_category(raw: str) -> Optional[ExplicitCategory]:
        """将 LLM 返回的类别字符串解析为枚举。"""
        try:
            return ExplicitCategory(raw.lower().strip())
        except (ValueError, AttributeError):
            return None

    @staticmethod
    def _parse_polarity(raw: str) -> ExplicitPolarity:
        """将 LLM 返回的极性字符串解析为枚举。"""
        try:
            return ExplicitPolarity(raw.lower().strip())
        except (ValueError, AttributeError):
            return ExplicitPolarity.NEUTRAL


__all__ = ["ExplicitStatementDetector"]
