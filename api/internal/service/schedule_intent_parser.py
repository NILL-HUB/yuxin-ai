import json
import logging
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from croniter import croniter

from internal.exception import FailException


logger = logging.getLogger(__name__)


class ScheduleIntentParser:
    """把用户的模糊需求解析为：6 段 cron + 精化 prompt + 缺失字段反问

    提示词统一从系统提示词库读取（system_prompts.yaml 默认值，管理员可编辑覆盖）；
    模型走公共 AI 功能配置（feature_key=schedule_intent_parser）。
    """

    PROMPT_KEY = "schedule_intent_parser_prompt"
    FEATURE_KEY = "schedule_intent_parser"

    def parse(self, user_input: str, history: list[dict] | None = None) -> dict:
        """解析用户需求（可携带多轮补全历史），返回结构化意图。"""
        from internal.service.language_model_service import LanguageModelService
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        # 公共 AI 功能配置：系统侧辅助调用，模型可在后台绑定/降级
        llm = LanguageModelService.get_feature_model(self.FEATURE_KEY)
        system_prompt = SystemPromptLibraryService().get_prompt_or_default(self.PROMPT_KEY)

        messages = self._build_messages(system_prompt, user_input, history)
        raw = llm.invoke(messages).content if hasattr(llm, "invoke") else str(llm(messages))
        return self._parse_json(raw)

    def _build_messages(self, system_prompt: str, user_input: str, history: list[dict] | None) -> list:
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        # 业务时间上下文：没有它模型会把「明天上午 9 点」当成缺信息，反问用户
        # 「今天是几号」（2026-11-02 真实走查）。换算责任在系统侧，不在用户。
        messages = [SystemMessage(system_prompt + self._time_context())]
        for turn in history or []:
            if turn.get("user"):
                messages.append(HumanMessage(turn["user"]))
            if turn.get("assistant"):
                messages.append(AIMessage(turn["assistant"]))
        messages.append(HumanMessage(user_input))
        return messages

    @staticmethod
    def _time_context() -> str:
        """当前业务时区时间（供模型换算「今天/明天/下周一」）。"""
        from internal.service.schedule_task_service import _app_timezone

        tz = _app_timezone()
        now = datetime.now(UTC).astimezone(tz)
        weekday = "一二三四五六日"[now.weekday()]
        return (
            f"\n\n当前时间：{now.strftime('%Y-%m-%d %H:%M:%S')}"
            f"（周{weekday}，时区 {getattr(tz, 'key', str(tz))}）。\n"
            "用户说的「今天/明天/后天/下周X/下个月」一律基于该当前时间换算，"
            "不要反问用户今天是几号；只有确实无法从上下文确定日期时，"
            "才把日期问题放进 missing_fields。"
        )

    def _parse_json(self, raw: str) -> dict:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("解析失败：模型未返回 JSON")
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            raise ValueError("解析失败：JSON 不合法")
        data.setdefault("missing_fields", [])
        data.setdefault("trigger_type", "cron")
        data.setdefault("cron_expression", "0 0 0 * * *")
        data.setdefault("cron_humanized", "每天 00:00:00")
        data.setdefault("task_name", "定时任务")
        data.setdefault("prompt", "")
        data.setdefault("run_at", None)
        if data.get("trigger_type") != "once":
            data["trigger_type"] = "cron"
            data["run_at"] = None
        else:
            run_at_dt = self._parse_run_at(data.get("run_at"))
            # 统一回传 UTC 秒级时间戳，前端原样回传即可（避免无时区字符串歧义）
            data["run_at"] = int(run_at_dt.replace(tzinfo=UTC).timestamp()) if run_at_dt else None
        return data

    def _parse_run_at(self, value) -> datetime | None:
        """解析模型返回的单次执行时刻（支持 ISO8601 与秒级时间戳）。"""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            try:
                return datetime.fromtimestamp(float(value), tz=UTC).replace(tzinfo=None)
            except (OverflowError, OSError, ValueError):
                return None
        raw = str(value).strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            try:
                return datetime.fromtimestamp(float(raw), tz=UTC).replace(tzinfo=None)
            except (OverflowError, OSError, ValueError):
                return None
        if dt.tzinfo is not None:
            return dt.astimezone(UTC).replace(tzinfo=None)
        # 模型可能返回业务时区（北京）的裸时间，按业务时区解释
        return dt.replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(UTC).replace(tzinfo=None)

    def validate_cron(self, cron_expression: str) -> str:
        """校验并归一化 cron，非法时抛 FailException（由 handler 转 400）"""
        if not cron_expression:
            raise FailException("定时表达式不能为空")
        parts = cron_expression.strip().split()
        if len(parts) != 6:
            raise FailException("定时表达式需要 6 段：秒 分 时 日 月 周")
        try:
            croniter(cron_expression, datetime.now(UTC).replace(tzinfo=None), second_at_beginning=True)
        except Exception as exc:
            raise FailException(f"定时表达式不合法：{exc}")
        return cron_expression

    _WEEKDAY_NAMES = {0: "周日", 1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}

    def humanize(self, cron_expression: str) -> str:
        """把 6 段秒级 cron 转成中文时间描述。

        优先识别常见模式（每X秒/每分钟/每N分钟/每小时/每天/每周/每月/每年/
        小时区间）；无法识别时只给**纯描述**（`自定义周期（<cron>）`）。

        ⚠️ 本方法的返回值会存进 `schedule_task.cron_humanized`，是**创建时的一次性
        快照**；因此绝不能嵌入"下次执行 <日期>"这类动态值——否则列表会长期显示
        过去时刻（2026-11-21 实测）。下次执行的唯一权威是 API 的 `next_run_at`。
        """
        cron_expression = cron_expression.strip()
        parts = cron_expression.split()
        if len(parts) == 6 and parts[5] != "*":
            # 周位 7 在标准 cron 中表示周日，但 croniter 6.x 不接受，统一归一化为 0（语义等价）
            dow = parts[5]
            if dow == "7":
                parts[5] = "0"
            elif "," in dow:
                parts[5] = ",".join("0" if part.strip() == "7" else part for part in dow.split(","))
            cron_expression = " ".join(parts)
        cron_expression = self.validate_cron(cron_expression)
        second, minute, hour, dom, month, dow = cron_expression.strip().split()

        is_num = lambda tok: tok.isdigit()
        is_step = lambda tok: tok.startswith("*/") and tok[2:].isdigit()
        all_star = lambda *toks: all(tok == "*" for tok in toks)

        # 每X秒：*/N * * * * *
        if is_step(second) and all_star(minute, hour, dom, month, dow):
            return f"每{int(second[2:])}秒"
        # 每分钟：秒位固定，其余全部通配
        if is_num(second) and all_star(minute, hour, dom, month, dow):
            if int(second) == 0:
                return "每分钟"
            return f"每分钟第{int(second)}秒"
        # 每N分钟：0 */N * * * *
        if second == "0" and is_step(minute) and all_star(hour, dom, month, dow):
            return f"每{int(minute[2:])}分钟"
        # 每小时：秒/分固定，时位通配
        if is_num(second) and is_num(minute) and hour == "*" and all_star(dom, month, dow):
            if int(minute) == 0:
                return "每小时"
            return f"每小时第{int(minute)}分"
        # 每天固定时刻：秒/分/时固定，日/月/周通配
        if all(is_num(tok) for tok in (second, minute, hour)) and all_star(dom, month, dow):
            return f"每天 {int(hour):02d}:{int(minute):02d}:{int(second):02d}"
        # 每周固定时刻：秒/分/时固定，日/月通配，周位指定
        if all(is_num(tok) for tok in (second, minute, hour)) and all_star(dom, month) and dow != "*":
            return f"每{self._weekday_desc(dow)} {int(hour):02d}:{int(minute):02d}:{int(second):02d}"
        # 每月固定时刻：秒/分/时固定，日位指定，月/周通配
        dom_fixed = dom.isdigit() or ("," in dom and all(tok.isdigit() for tok in dom.split(",")))
        if all(is_num(tok) for tok in (second, minute, hour)) and dom_fixed and all_star(month, dow):
            return f"每月{self._dom_desc(dom)} {int(hour):02d}:{int(minute):02d}:{int(second):02d}"
        # 年周期（每年某月某日某时）：生日/年检这类最容易被兜底成 cron 原文
        if (
            all(is_num(tok) for tok in (second, minute, hour))
            and dom.isdigit()
            and month.isdigit()
            and all_star(dow)
        ):
            return f"每年{int(month)}月{int(dom)}日 {int(hour):02d}:{int(minute):02d}"

        # 小时区间/集合（如 9-21、9,12,18）且其余通配 → 「每天 9:00 到 21:00 每小时」，
        # 比直接甩 cron 原文对普通用户可读得多。
        if (
            is_num(second)
            and is_num(minute)
            and re.fullmatch(r"\d{1,2}(-\d{1,2})?(,\d{1,2}(-\d{1,2})?)*", hour)
            and all_star(dom, month, dow)
        ):
            parts = hour.split(",")
            suffix = "" if int(minute) == 0 else f"（第 {int(minute)} 分）"
            if "-" in hour and len(parts) == 1:
                start, end = hour.split("-")
                return f"每天 {int(start)}:00 到 {int(end)}:00 每小时{suffix}"
            return f"每天 {hour.replace(',', '/')} 点每小时{suffix}"

        # 兜底：只给**纯描述**，不写入"下次执行"时间快照。
        #
        # 历史缺陷（2026-11-21 实测）：此兜底曾把「接下来 3 次执行时间」写进
        # `cron_humanized` 存库；该字段是**创建时的一次性快照**，之后永不重算，
        # 于是侧边栏长期显示「下次执行：2026-11-20 21:00:00…」这类过去时刻，
        # 用户会以为任务停摆（实际调度正常、run_count 在涨）。
        # 下次执行时间是动态值，唯一权威是 API 的 `next_run_at`（每次实时计算）。
        return f"自定义周期（{cron_expression}）"

    def _weekday_desc(self, dow: str) -> str:
        """周位数值映射：1=周一..7=周日/0=周日，支持逗号列表与区间"""
        if dow.isdigit():
            return self._WEEKDAY_NAMES.get(int(dow), f"星期{int(dow)}")
        if "," in dow and all(part.isdigit() for part in dow.split(",")):
            return "、".join(self._WEEKDAY_NAMES.get(int(part), f"星期{int(part)}") for part in dow.split(","))
        if "-" in dow and dow.replace("-", "").isdigit():
            start, end = dow.split("-")
            return f"{self._WEEKDAY_NAMES.get(int(start), '星期' + start)}至{self._WEEKDAY_NAMES.get(int(end), '星期' + end)}"
        return dow

    def _dom_desc(self, dom: str) -> str:
        """日位描述：支持单值、逗号列表"""
        if dom.isdigit():
            return f"{int(dom)}号"
        if "," in dom and all(part.isdigit() for part in dom.split(",")):
            return "、".join(f"{int(part)}号" for part in dom.split(","))
        return dom
