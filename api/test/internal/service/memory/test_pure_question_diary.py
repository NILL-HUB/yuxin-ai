"""纯问句日记不参与召回（2026-12-01 生产实测缺陷）。

## 真实缺陷

日记把用户提问原样存成向量化记忆（`用户问过：我团队几个人？`）。用户重复问
同一件事时，旧问句与查询**几乎同字面**，向量/词面得分接近 1.0，必然排第一，
占满召回名额；真正能回答的画像记忆（`relationship`：「手底下带了六个人」）
字面不同、排名靠后。

生产实测（qaclean5）：「团队」相关日记 5 条 vs relationship 记忆 1 条，
召回第一条就是旧问句，Agent 据此回答**「我这边查不到你团队的记录」**
——记忆明明在库里。
"""
import pytest

from internal.service.memory.retriever import _is_pure_question_diary


class TestPureQuestionDetection:
    @pytest.mark.parametrize(
        "content",
        [
            "用户问过：我团队几个人？靠谱吗？",
            "用户问过：我还记得我说过什么吗",
            "用户问：今天天气怎么样",
            "用户问过: 帮我写个方案",
        ],
    )
    def test_pure_questions_are_detected(self, content):
        assert _is_pure_question_diary(content) is True

    @pytest.mark.parametrize(
        "content",
        [
            # 带媒体附注：用户发来的真实内容，必须保留（2026-11-28 历史缺陷）
            "用户问过：这张图里是什么\n[图片] 一张装修效果图，米色墙面配胡桃木家具",
            "用户问过：这段录音说了啥\n[语音] 客户要求下周开工",
            # 不是问句日记
            "我特别喜欢实木家具",
            "用户手底下带了六个人",
            "[图片] 纯图片描述，无问句前缀",
            "",
        ],
    )
    def test_real_content_is_kept(self, content):
        assert _is_pure_question_diary(content) is False

    def test_empty_and_whitespace(self):
        assert _is_pure_question_diary("") is False
        assert _is_pure_question_diary("   ") is False
        assert _is_pure_question_diary(None) is False
