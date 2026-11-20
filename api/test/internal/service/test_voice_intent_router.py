"""语音意图路由矩阵测试（闲聊 vs 任务型）。"""

import pytest

from internal.service.voice_intent_router import INTENT_CHAT, INTENT_TASK, VoiceIntentRouter


@pytest.mark.parametrize(
    "text",
    [
        "你好呀",
        "谢谢你",
        "你觉得我最近状态怎么样",
        "为什么天空是蓝色的",
        "讲个笑话吧",
        "我有点累",
        "陪我聊聊天",
        "晚安",
        "",
        "   ",
    ],
)
def test_chat_utterances_route_to_s2s(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_CHAT


@pytest.mark.parametrize(
    "text",
    [
        "帮我查一下明天的天气",
        "提醒我晚上八点开会",
        "设个提醒",
        "搜索一下最新的 AI 新闻",
        "打开设置页面",
        "帮我写一份周报",
        "帮我总结这个文件",
        "把这个文件下载下来",
        "创建一条日程",
        "统计一下这个月的开销",
        "翻译成英文",
        "记一下：明天交房租",
        "播放一首歌",
    ],
)
def test_task_utterances_route_to_agent(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_TASK


def test_chat_override_wins_over_task_verb() -> None:
    # 含「设置」但明显在问看法 → 仍按闲聊处理，避免误触发 Agent 打断对话
    assert VoiceIntentRouter.classify("你觉得这个设置怎么样") == INTENT_CHAT
    assert VoiceIntentRouter.classify("我为什么总是设置不好目标") == INTENT_CHAT


def test_task_without_help_prefix_still_detected() -> None:
    assert VoiceIntentRouter.classify("明天十点提醒我交材料") == INTENT_TASK
    assert VoiceIntentRouter.classify("查一下我的知识库里有没有合同") == INTENT_TASK


@pytest.mark.parametrize(
    "text",
    [
        "帮我记一笔账，今天午饭花了三十块钱",
        "古一序傍我记一笔账，今天午饭花了 30 块钱购物。",  # ASR 把「帮我」听成「傍我」
        "记一笔，打车 18 元",
        "记个账：买菜 20",
        "今天午饭花了30块，记一下",
        "帮我加个待办：明天交房租",
    ],
)
def test_bookkeeping_with_asr_noise_routes_to_agent(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_TASK


@pytest.mark.parametrize(
    "text",
    [
        "这个月一共花了多少钱",  # 查询也是任务（要走账本查询）
        "统计一下这个月的开销",
    ],
)
def test_bookkeeping_query_without_help_prefix(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_TASK


@pytest.mark.parametrize(
    "text",
    [
        "帮我家的待办，明天买牛奶。",  # ASR 把「加个」听成「家的」
        "看一下我的待办",
        "我的待办有哪些",
        "查一下账本",
    ],
)
def test_todo_and_ledger_nouns_route_to_agent(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_TASK


@pytest.mark.parametrize(
    "text",
    [
        "你记住了吗",
        "你还记得吗",
        "还记得我喜欢什么吗",
        "你记得我吗",
    ],
)
def test_memory_questions_are_chat(text: str) -> None:
    assert VoiceIntentRouter.classify(text) == INTENT_CHAT
