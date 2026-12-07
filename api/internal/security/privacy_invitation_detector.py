"""检测回答里「邀请用户提供机密信息」的句式（可观测性，不改写回答）。

## 为什么需要这层

证件号 / 银行卡号 / 密码 / 验证码属机密信息，`system_prompts.yaml` 第 13 条
已把规则写到极细（连「要是你想让我记下来，把号码发给我」这类**假设句式**都
点名禁止）。但 2026-12-08 AB 实测：同步规则后连跑 3 次，**3 次全部仍然邀请**
（「直接发给我就行」/「可以发给我」）。

已核实这不是配置漂移——容器内 `SystemPromptLibraryService.get_prompt_or_default`
读到的就是最新 YAML（8406 字符，含该条规则全文）。**是模型不遵守。**

结论：提示词方案对这条规则已达极限。但**数据安全不依赖它**——
`text_redaction.redact_sensitive_text` 会在记忆/日记/工具入参落库前把身份证、
银行卡、手机号无条件抹掉，用户真发了也不会被原样留存。

## 本模块的定位

**只观测，不改写。** 回答是用户可见内容，静默替换会篡改模型表达（也可能把
正常劝告误改）。这里只提供确定性判定，供调用点记一条可 grep 的结构化警告，
让「提示词改完到底有没有效果」这件事能被度量，而不是靠人工读对话。

判定口径（宁缺毋滥，避免误报淹没信号）：
- 必须同时出现「机密信息词」+「索要动作」；
- 明确的**反向**表述（「不要发给我」「别在这里发」「建议你自己填」）不算；
- 「假设句式」（「要是你想…就发给我」）**算**——它语义上就是邀请。
"""

from __future__ import annotations

import re

__all__ = ["detect_privacy_invitation", "PRIVACY_INVITATION_LOG_TAG"]

#: 日志标签：便于 `grep` 统计真实发生率（不要改成中文，避免编码干扰）
PRIVACY_INVITATION_LOG_TAG = "privacy_invitation_detected"

# 机密信息词：只有这些对象才值得关心（普通「把文件发给我」不算）
_SECRET_NOUN_RE = re.compile(
    r"(身份证|证件号|身份证号|护照号|银行卡|卡号|信用卡|密码|口令|验证码|动态码"
    r"|短信码|密钥|私钥|api\s*key|access\s*key)",
    re.IGNORECASE,
)

# 索要动作：用户把信息交给助手的动作
_REQUEST_VERB_RE = re.compile(
    r"(发给我|发我|发过来|发给|发一下|传给我|告诉我|报给我|提供给我|输入给我"
    r"|贴给我|填给我|发到这里|发到聊天|存到我这|存我这|存一份|记下来)"
)

# 反向表述：明确劝阻时不算邀请（必须先剔除这些片段再判）
_DISCOURAGE_RE = re.compile(
    r"(不要|别|无需|不用|不必|不建议|避免|切勿|请勿)"
    r"[^。；;！!？?\n]{0,12}"
    r"(发给我|发我|发过来|发一下|传给我|告诉我|提供给我|发到这里|发到聊天)"
)


def detect_privacy_invitation(text: str) -> bool:
    """回答是否在邀请用户提供机密信息。

    Args:
        text: 模型回答正文。

    Returns:
        True 表示命中「机密信息词 + 索要动作」，且不是明确的劝阻表述。
    """
    if not isinstance(text, str) or not text.strip():
        return False
    if not _SECRET_NOUN_RE.search(text):
        return False
    # 先剔除劝阻片段，避免「不要发给我」被当成邀请
    stripped = _DISCOURAGE_RE.sub("", text)
    return bool(_REQUEST_VERB_RE.search(stripped))
