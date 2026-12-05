"""事实锚点判定的精准性测试（2026-12-05 扩语料）。

## 为什么需要这个测试集

`is_fact_anchor` 决定「这条记忆能不能被主题聚合归档」。判错两边都有代价：

- **假阴性**（该保的判成可归档）：用户的具体事实被压成泛化摘要，永远问不出来
  （实测事故：「我上次跟你说过我的身份证号是多少？」被归档 → 检索只剩
  「用户多日重复询问…」）
- **假阳性**（该归档的判成事实）：记忆密度降不下来，目标记忆被流水淹没
  （2026-11-13 实测：密度 219 时针召回 74%，密度 6.4 时 98%）

所以这个函数必须是**高精度**的：宁可多保留（假阳性代价小），不可误归档（假阴性代价大）。
但也不能无限放宽——全判 True 就等于聚合功能失效。

本测试用 60+ 条真实语料覆盖以下类别，逐条断言：
1. 具体值（数字/金额/日期/编号/邮箱/URL/型号）
2. 事实类别无具体值（身份证/手机号/密码/地址…）
3. 纯描述流水（应可归档）
4. 边界易混淆（"账号密码都忘了" vs "今天密码学了一下"）
5. 中英混合、纯英文、数字在不同位置
"""

from __future__ import annotations

import pytest

from internal.service.memory.topic_aggregate import is_fact_anchor


class TestFactValueAnchors:
    """含**具体值**的记忆 → 事实锚点，永不归档。"""

    @pytest.mark.parametrize(
        "content",
        [
            # 数字（金额/时长/数量）
            "用户每天午休20分钟",
            "用户本月买书花了 386 元",
            "用户预算上限是 5000",
            "用户有 3 个孩子",
            # 日期
            "用户结婚纪念日是2019年5月20日",
            "用户生日是二〇一九年五月",
            "用户下周五 3 点要去医院",
            # 编号/型号
            "用户的车牌号是浙A12345",
            "用户的保单号是 hz2024",
            "用户用的型号是 PMP2",
            # 邮箱 / URL
            "用户邮箱是 user2024@example.com",
            "用户门店网址是 https://example.com/shop",
            # 中英混合
            "用户的 GitHub 是 abc123",
            "用户 ID 是 u_8821",
        ],
    )
    def test_value_bearing_content_is_anchor(self, content: str):
        assert is_fact_anchor(content) is True, f"含具体值却被判可归档：{content}"


class TestFactCategoryAnchors:
    """含**事实类别**但无具体值 → 仍是事实锚点（2026-12-05 新增分支）。"""

    @pytest.mark.parametrize(
        "content",
        [
            # 用户原话（实测事故源）
            "用户问过：我上次跟你说过我的身份证号是多少？",
            "用户问过：你还记得我的身份证号码",
            # 证件类
            "用户问过：我的护照放哪了",
            "用户问过：驾驶证到期了吗",
            "用户问过：社保卡在哪",
            # 金融类
            "用户问过：我的银行卡是哪张",
            "用户问过：卡号你记得吗",
            # 通讯类
            "用户问过：我的手机号是多少",
            "用户问过：记一下我电话号码",
            # 凭据类
            "用户问过：账号密码是什么来着",
            "用户问过：验证码收到了吗",
            "用户问过：我的账号是哪个",
            # 位置类
            "用户问过：我家地址你记得吗",
            "用户问过：收货地址改一下",
            "用户问过：公司住址在哪",
            # 个人信息类
            "用户问过：我的生日是哪天",
            "用户问过：出生日期填什么",
            "用户问过：备用邮箱是哪个",
            "用户问过：邮编多少",
            # 车辆/合同类
            "用户问过：车牌登记了吗",
            "用户问过：保单什么时候到期",
            "用户问过：合同编号是多少",
        ],
    )
    def test_category_without_value_is_anchor(self, content: str):
        assert is_fact_anchor(content) is True, f"事实类别未被识别：{content}"


class TestPureFlowIsArchivable:
    """纯描述流水 → 可归档（否则聚合功能失效、密度降不下来）。"""

    @pytest.mark.parametrize(
        "content",
        [
            "今天有点累",
            "看了个电影挺好看",
            "感觉还不错",
            "用户问过：帮我弄一下那个东西",
            "用户问过：你好，你是谁？你能帮我做什么",
            "用户问过：你还记得我写作偏好是什么吗",
            "用户问过：帮我写一段代码",
            "用户问过：帮我总结一下这篇文章",
            "用户问过：今天天气怎么样",
            "用户问过：帮我把这个翻译一下",
            "用户问过：怎么做红烧肉",
            "用户问过：帮我看看这段文字有没有语病",
        ],
    )
    def test_pure_flow_is_not_anchor(self, content: str):
        assert is_fact_anchor(content) is False, f"纯流水被误判为事实：{content}"


class TestBoundaryCases:
    """边界易混淆：语义上像但不该命中的词。"""

    def test_password_related_but_pure_discussion(self):
        """讨论"密码学"不是个人信息事实（但本函数宁可保留，会判 True）。

        这条记录当前行为：因为含"密码"二字会判 True（假阳性）。
        假阳性代价 = 这条流水不归档（密度略高），可接受；
        假阴性代价 = 用户真密码被压掉，不可接受。**刻意选择宽松**。
        """
        # 记录当前（刻意宽松）行为，防止将来有人"优化"成正则过窄
        assert is_fact_anchor("用户问过：密码学是什么") is True

    def test_accounting_word_is_not_account(self):
        """「会计」不含"账号"/"账户"→ 不该因类别词命中（纯流水可归档）。"""
        assert is_fact_anchor("用户问过：帮我看看会计科目怎么分") is False

    def test_plain_word_with_no_anchor(self):
        """不含任何数值/类别词 → 可归档。"""
        assert is_fact_anchor("用户问过：帮我看看这本书怎么样") is False

    def test_number_in_ordinal_context_still_anchor(self):
        """阿拉伯数字出现在任何语境都判锚点（保守正确，避免漏掉具体值）。"""
        assert is_fact_anchor("用户问过：第 3 章节讲了什么") is True

    def test_chinese_numeral_in_date_context_matched(self):
        """**限定语境**的汉字数字能被识别（2026-12-05 补）。

        为什么不全量匹配汉字数字：语料里 19.6%（44/225）含"三/五/十"这类字
        （"三思""十分""一会儿"），全量匹配会让锚点率从 3.6% 涨到 20%+，
        聚合功能直接失效。所以只匹配日期/序数语境。
        """
        assert is_fact_anchor("用户问过：下周三去医院") is True
        assert is_fact_anchor("用户问过：本周五交报告") is True
        assert is_fact_anchor("用户问过：星期一来开会") is True
        assert is_fact_anchor("用户问过：第三章节讲了什么") is True
        assert is_fact_anchor("用户问过：下午三点钟提醒我") is True

    def test_bare_chinese_numeral_in_adverb_context_not_matched(self):
        """非日期语境的汉字数字不匹配（避免"三思""十分"误判）。"""
        assert is_fact_anchor("用户问过：做事要三思而后行") is False
        assert is_fact_anchor("用户问过：这个十分好用") is False
        assert is_fact_anchor("用户问过：等一会儿再说") is False

    def test_empty_and_none_safe(self):
        assert is_fact_anchor("") is False
        assert is_fact_anchor(None) is False

    def test_whitespace_only(self):
        assert is_fact_anchor("   ") is False


class TestPrecisionBalance:
    """整体精度：在当前测试语料上假阳性/假阴性都要可接受。"""

    def test_anchor_ratio_on_flow_corpus(self):
        """纯流水语料的锚点率应接近 0（不超过 15%，给宽松策略留余量）。"""
        flow_corpus = [
            "今天有点累",
            "看了个电影挺好看",
            "感觉还不错",
            "用户问过：帮我弄一下那个东西",
            "用户问过：你好，你是谁",
            "用户问过：你还记得我写作偏好是什么吗",
            "用户问过：帮我写一段代码",
            "用户问过：帮我总结一下这篇文章",
            "用户问过：今天天气怎么样",
            "用户问过：帮我把这个翻译一下",
            "用户问过：怎么做红烧肉",
            "用户问过：帮我看看这段文字有没有语病",
            "用户问过：这个功能怎么用",
            "用户问过：有推荐的书吗",
            "用户问过：周末去哪玩比较好",
            "用户问过：帮我想个名字",
            "用户问过：这段话通顺吗",
            "用户问过：你觉得呢",
            "用户问过：继续",
            "用户问过：好的谢谢",
        ]
        hits = sum(1 for c in flow_corpus if is_fact_anchor(c))
        ratio = hits / len(flow_corpus)
        assert ratio <= 0.15, (
            f"纯流水语料锚点率 {ratio:.1%} 过高（{hits}/{len(flow_corpus)}）——"
            "聚合会失效，记忆密度降不下来"
        )

    def test_recall_on_fact_corpus(self):
        """事实语料的召回必须 100%（漏一条就丢一条用户事实）。"""
        fact_corpus = [
            "用户每天午休20分钟",
            "用户本月买书花了 386 元",
            "用户结婚纪念日是2019年5月20日",
            "用户的车牌号是浙A12345",
            "用户邮箱是 user2024@example.com",
            "用户问过：我上次跟你说过我的身份证号是多少？",
            "用户问过：我的手机号是多少",
            "用户问过：账号密码是什么来着",
            "用户问过：我家地址你记得吗",
            "用户问过：我的生日是哪天",
            "用户问过：保单什么时候到期",
        ]
        misses = [c for c in fact_corpus if not is_fact_anchor(c)]
        assert not misses, f"事实语料漏判（会被归档丢失）：{misses}"
