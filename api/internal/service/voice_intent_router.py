"""语音请求意图路由：一句语音请求交给「闲聊」还是「Agent 任务链路」。

背景：豆包端到端实时语音（S2S）不支持工具调用，只能闲聊；小钰的工具/知识库/
记忆能力在 Agent 链路里。因此语音链路需要一次**单一权威**的意图判定：

- ``chat``：S2S 自己回答（低延迟、有情绪表达）。
- ``task``：打断 S2S，转交 Agent 执行，执行结果用 ChatTTSText 交给 S2S 播报。

规则集中在本类，禁止在调用点散落「if 包含某关键词」。
新增场景只改 ``TASK_VERBS`` / ``CHAT_OVERRIDES`` 并补矩阵测试。
"""

from __future__ import annotations

import re
from typing import Literal

INTENT_CHAT = "chat"
INTENT_TASK = "task"

# 需要外部动作（工具/文件/日程/检索/创作）的动词与名词：
# 命中即视为任务型。刻意保持"动词短语"而非单词（"查"太宽，"查一下/搜索"更准）。
TASK_VERBS: tuple[str, ...] = (
    "提醒我", "提醒一下", "设个提醒", "设置提醒", "定个提醒", "闹钟", "日程", "会议",
    "安排", "预约", "订票", "订个", "帮我订", "帮我买", "帮我查", "帮我搜", "帮我找",
    "帮我写", "帮我做", "帮我生成", "帮我整理", "帮我总结", "帮我翻译", "帮我记",
    "帮我发", "帮我删", "帮我改", "帮我设置", "帮我打开", "帮我关闭", "帮我创建",
    "查一下", "查询", "搜索", "搜一下", "找一下", "找找", "打开", "关闭", "播放",
    "发消息", "发邮件", "发个消息", "创建", "新建", "写一份", "写一个", "生成",
    "做一份", "做一份报告", "下载", "上传", "总结", "整理", "翻译", "记住",
    "记一下", "记一下这个", "取消", "删除", "修改", "设置", "执行", "运行",
    "分析", "对比", "统计", "导出", "保存", "定时",
)

# 明显的闲聊/情绪表达：即便包含任务词汇（如"你觉得我该设置什么目标"），也按闲聊处理。
# 只保留强标记；"有没有/是什么"这类宽问句会误伤"查一下知识库有没有合同"等任务请求。
CHAT_OVERRIDES: tuple[str, ...] = (
    "你觉得", "你认为", "你怎么看", "为什么", "是什么意思",
    "好不好", "可以吗", "聊天", "聊聊", "陪我",
    "讲个笑话", "讲故事", "唱首歌", "谢谢", "你好", "早上好", "晚安", "再见",
    "开心", "难过", "累", "无聊", "心情",
)

_WHITESPACE = re.compile(r"\s+")


class VoiceIntentRouter:
    """单一权威的语音意图分类器（纯函数、无 IO，便于矩阵测试）。"""

    @classmethod
    def classify(cls, text: str) -> Literal["chat", "task"]:
        normalized = _WHITESPACE.sub("", str(text or "")).lower()
        if not normalized:
            return INTENT_CHAT
        if any(marker in normalized for marker in CHAT_OVERRIDES):
            return INTENT_CHAT
        if any(verb in normalized for verb in TASK_VERBS):
            return INTENT_TASK
        return INTENT_CHAT
