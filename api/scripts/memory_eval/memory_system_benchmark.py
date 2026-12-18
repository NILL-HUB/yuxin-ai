"""记忆系统大规模合成基准（真实写入路径 + 多题型 + 注入/延迟/精度联合测量）。

为什么新增而不是改旧 ``qa_eval.py``：
- 旧脚本语料只有 15–60 字短句（每条记忆只承载一个短事实），且把
  ``len(ctx)//2`` 写进 ``avg_ctx_chars``、答案 prompt 把上下文截到 3000 字符，
  导致「注入体积」和答案可见证据同时被系统性压低（历史报告里的「平均 45 token」
  即源于此口径）；
- 旧脚本每个账号仅 20 条记忆、单跳题为主，无法测海量噪声下的候选池/rerank、
  多跳证据链、否定/跨语言、长证据按预算装配等真实瓶颈。

本脚本：
1. **确定性生成** 1000 条多样化合成记忆（身份/健康/偏好/习惯/目标/关系/事件，
   含 90~320 字长证据、40 组多跳配对、60 条信息更新、30 条同主题长偏好、130 条噪声），
   全部经生产写入入口 ``LedgerWriter.write_agent_curated`` 落库（真实 Neo4j + PG 向量）；
2. 生成覆盖 direct/colloquial/crosslingual/negation/conflict/multihop/followup/open_long
   的查询集（黄金答案由模板确定，避免旧脚本 LLM 现场生成导致问法不可答）；
3. 逐题调用生产入口 ``MemoryRetriever.retrieve_for_chat``（可调 top_k/max_chars 做注入
   预算 A/B），记录：
   - 注入统计：条目数、字符数、cl100k token 估算、预算利用率；
   - 检索指标：目标证据是否进入候选池 / rerank 后 / plan 过滤后 / 最终注入；
   - 答案指标：LLM 按完整注入片段作答 + LLM judge；
   - 延迟：端到端 ms + 关键阶段累计 ms（embedding / BM25 / 向量 / 词面 /
     问法向量 / community / 图扩展 / rerank / episode 补召 / diary 补召 / 装配）；
   - 回答/判定耗时；
4. 输出 JSON 结果（含逐题行）与终端汇总，支持与改动后同脚本同语料直接对比。

测试隔离与清理：只操作邮箱 ``memopt_bench@{domain}``（默认 ``memopt.local``）的账号，
``--reset`` / ``--cleanup`` 只定向删该账号的 user_memory / 向量分表 / Neo4j 节点。
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

from app.http.app import app

OUT_DIR = Path("/app/api/tmp/memory_eval")
NL = chr(10)

ANSWER_PROMPT = """下面是从记忆里检索到的片段：
{ctx}

最近对话（可能为空）：
{history}

问题：{q}
请只根据上面的片段回答；片段里没有就说「不知道」。回答不超过 30 字。"""

OPEN_ANSWER_PROMPT = """下面是从记忆里检索到的片段：
{ctx}

最近对话（可能为空）：
{history}

问题：{q}
请尽量完整地列出片段中提到的所有相关偏好，用短句列出，不要编造片段里没有的内容（不超过 1200 字）。"""

JUDGE_PROMPT = """问题：{q}
参考答案：{gold}
助手回答：{ans}
助手回答是否与参考答案一致（同义即可，允许更简短）？只回答 yes 或 no。"""


# ---------------------------------------------------------------------------
# 确定性语料生成
# ---------------------------------------------------------------------------
CITIES = [
    "杭州", "成都", "南京", "苏州", "武汉", "长沙", "西安", "青岛", "厦门", "宁波",
    "合肥", "济南", "郑州", "福州", "无锡", "佛山", "东莞", "大连", "沈阳", "昆明",
]
SURNAMES = "林陈周吴徐孙胡朱高何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡"
GIVEN = ["可", "宁", "安", "然", "予", "川", "禾", "言", "舟", "清", "远", "知", "夏", "沐", "岚", "书", "遥", "星", "辰", "野"]
PLATE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
ALLERGENS = ["花生", "芒果", "腰果", "虾", "螃蟹", "牛奶", "鸡蛋", "芝麻", "小麦", "大豆", "贝类", "桃子", "猕猴桃", "芹菜", "芥末"]
DRINKS = ["燕麦拿铁", "桂花乌龙", "手冲耶加雪菲", "抹茶生椰", "陈皮普洱", "冰美式", "茉莉奶绿", "桂花拿铁", "白桃乌龙", "阿芙佳朵"]
CUPS = ["中杯", "大杯", "小杯", "超大杯"]
SUGARS = ["无糖", "少糖", "半糖", "微糖", "正常糖"]
LINES = ["地铁2号线", "地铁5号线", "地铁8号线", "BRT3路", "公交17路", "地铁1号线换乘3号线", "有轨电车1号线", "快速公交B1线"]
FIRMS = ["青禾科技", "云杉数据", "澄明设计", "木石工作室", "北辰物流", "溪山教育", "南风文化", "星河制造", "松果咨询", "白鹭医疗"]
STATIONS = ["城西产业园站", "滨江中心站", "软件园站", "市民中心站", "火车站北广场站", "大学城站"]
BOOKS = ["Deep Work", "Atomic Habits", "The Pragmatic Programmer", "Sapiens", "Thinking Fast and Slow",
         "Educated", "The Almanack of Naval Ravikant", "Clean Code", "The Design of Everyday Things", "Range"]
MONTHS = ["一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "十一月", "十二月"]
OLD_APPS = ["随手记", "钱迹", "鲨鱼记账", "网易有钱", "小日常", "飞书表格"]
NEW_APPS = ["支付宝账本", "微信记账本", "飞书多维表格", "Notion 账本", "Excel 家庭账本", "滴答清单账本"]
PROJECTS = ["晨曦", "星河", "远山", "青木", "北岸", "南风", "云帆", "松涛", "清泉", "明月"]
SEATS = ["A区3排靠窗", "B区2排中间", "C区1排靠过道", "D区4排靠窗", "E区2排靠窗", "F区3排靠过道"]
DECOR_ASPECTS = [
    ("厨房台面", "一定用浅色石英石，不要深色岩板", "石英石"),
    ("客厅地面", "铺原木色橡木地板，不选亮面瓷砖", "橡木"),
    ("墙面颜色", "全屋刷暖白色乳胶漆，不要冷白", "暖白"),
    ("阳台收纳", "做一整面到顶的白色收纳柜", "到顶"),
    ("主卧灯光", "用2700K暖光，不要冷白光", "2700K"),
    ("玄关换鞋区", "必须留一个落尘区并加感应灯", "落尘区"),
    ("卫生间防水", "淋浴区防水做到1米8高度", "1米8"),
    ("儿童房书桌", "靠窗放1米2长书桌并预留插座", "1米2"),
    ("厨房动线", "冰箱到水槽到灶台要按取洗切炒顺序", "取洗切炒"),
    ("客厅沙发", "选深灰色布艺三人位，不要真皮", "布艺三人位"),
    ("餐厅吊灯", "选黄铜色小吊灯，离桌面75厘米", "75厘米"),
    ("储物间", "留出放吸尘器和行李箱的高柜", "高柜"),
    ("书房隔音", "窗户换双层中空玻璃", "双层中空"),
    ("厨房水槽", "用大单槽配抽拉龙头", "大单槽"),
    ("衣柜内部", "多做挂衣区少做叠放格", "挂衣区"),
    ("飘窗", "改成可收纳的榻榻米座位", "榻榻米"),
    ("电视墙", "做隐藏式走线，不露明线", "隐藏走线"),
    ("空调位", "客厅用风管机，卧室用挂机", "风管机"),
    ("门把手", "选哑光黑色，和门框同色", "哑光黑"),
    ("踢脚线", "用与墙面同色的隐藏式踢脚线", "隐藏式"),
    ("窗帘", "选遮光率90%的亚麻灰双层帘", "遮光率90%"),
    ("餐边柜", "预留咖啡机和直饮机两个插座", "咖啡机"),
    ("阳台晾衣", "装电动升降晾衣架并藏进吊顶", "电动升降"),
    ("厨房电器", "嵌入式蒸烤箱要提前定好尺寸", "蒸烤箱"),
    ("书房书架", "做到顶并加玻璃柜门防尘", "玻璃柜门"),
    ("客厅茶几", "选带圆角的原木小茶几", "圆角"),
    ("主卫镜柜", "要有除雾和侧面灯带", "除雾"),
    ("次卧床", "选1米5床并留出衣柜开门位", "1米5床"),
    ("阳台绿植", "预留自动滴灌和排水口", "自动滴灌"),
    ("全屋插座", "每个房间至少预留四个五孔插座", "五孔插座"),
]


def _date_text(i: int) -> str:
    year = 2027 + (i // 12)
    month = (i % 12) + 1
    day = ((i * 7) % 27) + 1
    return f"{year}年{month}月{day}日"


def _name(i: int) -> str:
    s = SURNAMES[i % len(SURNAMES)]
    g = GIVEN[(i * 7 + i // len(SURNAMES)) % len(GIVEN)]
    return f"{s}{g}"


def build_facts() -> list[dict]:
    """生成 1000 条确定性事实及其单跳/多跳查询模板。"""
    rng = random.Random(20261219)
    facts: list[dict] = []
    # 人名用「姓×名」全组合池（25×20=500），seed 300–389 / 700–739 取模后错开，
    # 保证唯一且不会因循环探测陷入死循环。
    name_pool = [
        SURNAMES[k % len(SURNAMES)] + GIVEN[(k // len(SURNAMES)) % len(GIVEN)]
        for k in range(len(SURNAMES) * len(GIVEN))
    ]

    def uniq_name(seed: int) -> str:
        return name_pool[seed % len(name_pool)]

    # 90 车牌 identity
    for i in range(90):
        car = f"车{i + 1:03d}" if i >= 12 else f"{['白色SUV','灰色轿车','蓝色两厢车','黑色MPV','银色旅行车','红色小车','绿色电动车','商务车','越野车','家用轿车','小面包车','代步车'][i]}"
        plate = f"浙A·{PLATE_LETTERS[i % len(PLATE_LETTERS)]}{(i * 37 + 11) % 10}{chr(65 + (i * 3) % 26)}{(i * 13 + 7) % 10}{(i * 29 + 5) % 10}"
        text = f"我名下那辆「{car}」的车牌号是{plate}，平时主要用来接送孩子和周末采购，保险到明年续。"
        facts.append({
            "key": f"plate_{i}", "type": "identity", "text": text,
            "check": plate, "gold": plate,
            "queries": {
                "direct": {"q": f"我名下「{car}」的车牌号是什么？", "gold": plate},
                "colloquial": {"q": f"「{car}」平时挂的那串号牌还记得吗？", "gold": plate},
                "crosslingual": {"q": f"What is the license plate number of my car named \"{car}\"?", "gold": plate},
                "followup": {"q": "那它的车牌号是多少？", "hist": f"我名下那辆「{car}」的车平时谁在开？", "gold": plate},
            },
        })

    # 90 健康过敏 health
    for i in range(90):
        city = CITIES[i % len(CITIES)]
        clinic = f"{city}安康{i + 1:02d}号诊所"
        allergen = ALLERGENS[i % len(ALLERGENS)]
        drug = ["氯雷他定", "西替利嗪", "依巴斯汀", "地氯雷他定"][i % 4]
        text = f"我在{city}的{clinic}做过敏原检测，结果是对{allergen}过敏，医生开了{drug}，叮嘱必须避开含{allergen}的食物。"
        facts.append({
            "key": f"allergy_{i}", "type": "health", "text": text,
            "check": clinic, "gold": allergen,
            "queries": {
                "direct": {"q": f"我在{clinic}查出对什么过敏？", "gold": allergen},
                "colloquial": {"q": f"上次在{clinic}查过敏，结果说我不能碰啥？", "gold": allergen},
                "crosslingual": {"q": f"What am I allergic to according to the test at {clinic}?", "gold": allergen},
                "negation": {"q": f"在{clinic}的检测说我不会对{allergen}过敏，对吗？", "gold": "不对"},
            },
        })

    # 90 饮食偏好 preference
    for i in range(90):
        shop = f"青禾小馆{i + 1:02d}号店"
        drink = DRINKS[i % len(DRINKS)]
        cup, sugar = CUPS[i % len(CUPS)], SUGARS[(i * 3) % len(SUGARS)]
        bad = ["香菜", "薄荷", "肉桂", "姜汁", "奶油顶", "仙草"][i % 6]
        text = f"在{shop}我最喜欢点{drink}，固定要{cup}{sugar}，最讨厌店员往里加{bad}。"
        facts.append({
            "key": f"pref_{i}", "type": "preference", "text": text,
            "check": shop, "gold": drink,
            "queries": {
                "direct": {"q": f"我在{shop}最喜欢点什么喝的？", "gold": drink},
                "colloquial": {"q": f"去{shop}那家店我平时固定点哪杯？", "gold": drink},
                "crosslingual": {"q": f"What is my favorite drink to order at {shop}?", "gold": drink},
                "negation": {"q": f"我在{shop}最讨厌点{drink}，对吗？", "gold": "不对"},
            },
        })

    # 90 通勤习惯 habit
    for i in range(90):
        firm = f"{FIRMS[i % len(FIRMS)]}分部{i + 1:02d}"
        line = LINES[i % len(LINES)]
        minutes = 15 + (i * 5) % 46
        leave = f"{(7 + i % 2):02d}:{[15, 25, 35, 45, 50][i % 5]:02d}"
        text = f"我在「{firm}」上班，每个工作日早上{leave}出门，固定坐{line}通勤，单程大约{minutes}分钟。"
        facts.append({
            "key": f"commute_{i}", "type": "habit", "text": text,
            "check": firm, "gold": line,
            "queries": {
                "direct": {"q": f"我去「{firm}」上班每天怎么通勤？", "gold": line},
                "colloquial": {"q": f"每天去「{firm}」那趟一般靠什么线路？", "gold": line},
                "crosslingual": {"q": f"How do I commute to work at {firm}?", "gold": line},
            },
        })

    # 90 存钱目标 goal
    for i in range(90):
        goal_name = f"存钱目标{i + 1:02d}号"
        deadline = _date_text(i)
        amount = 30000 + i * 2500
        deposit = 1500 + (i % 12) * 500
        text = f"我给自己定了「{goal_name}」，要在{deadline}之前存到{amount}元，计划每周固定存{deposit}元。"
        facts.append({
            "key": f"goal_{i}", "type": "goal", "text": text,
            "check": goal_name, "gold": str(amount),
            "queries": {
                "direct": {"q": f"「{goal_name}」要求存到多少钱？", "gold": str(amount)},
                "colloquial": {"q": f"「{goal_name}」那个攒钱计划要攒到多少？", "gold": str(amount)},
                "crosslingual": {"q": f"What is the savings target amount for {goal_name}?", "gold": str(amount)},
            },
        })

    # 90 团队关系 relationship
    for i in range(90):
        team = f"项目{PROJECTS[i % len(PROJECTS)]}{i + 1:02d}组"
        count = 3 + (i * 7) % 12
        leader = uniq_name(i + 300)
        domain = ["后端平台", "移动端", "数据看板", "增长运营", "设计体验", "支付结算"][i % 6]
        text = f"我带的「{team}」团队现在有{count}个人，主要做{domain}，我的直属主管是{leader}。"
        facts.append({
            "key": f"team_{i}", "type": "relationship", "text": text,
            "check": leader, "gold": str(count),
            "queries": {
                "direct": {"q": f"「{team}」团队现在有多少人？", "gold": f"{count}"},
                "colloquial": {"q": f"「{team}」这边手底下带多少人？", "gold": f"{count}"},
                "crosslingual": {"q": f"How many people are in the team called {team}?", "gold": f"{count}"},
            },
        })

    # 80 读书 episode
    for i in range(80):
        book = f"{BOOKS[i % len(BOOKS)]}（第{i // len(BOOKS) + 1}卷笔记）"
        page = 40 + (i * 17) % 360
        text = f"我最近在读《{book}》，已经读到第{page}页，最喜欢里面讲{['习惯养成','深度专注','认知偏差','系统设计','人物成长'][i % 5]}的那一章。"
        facts.append({
            "key": f"book_{i}", "type": "episode", "text": text,
            "check": book, "gold": str(page),
            "queries": {
                "direct": {"q": f"《{book}》我读到第几页了？", "gold": str(page)},
                "colloquial": {"q": f"《{book}》那本我翻到哪儿啦？", "gold": str(page)},
                "crosslingual": {"q": f"How many pages into \"{book}\" am I?", "gold": str(page)},
                "followup": {"q": "那本读到第几页了？", "hist": f"我最近在读《{book}》，你觉得怎么样？", "gold": str(page)},
            },
        })

    # 80 出差 episode
    for i in range(80):
        city = CITIES[(i * 3) % len(CITIES)]
        trip = f"Project {chr(65 + i % 26)}{i + 1:02d}"
        date = _date_text(i + 20)
        area = ["滨江", "高新区", "老城区", "会展中心", "大学城", "机场"][i % 6]
        flight = f"{['CA', 'MU', 'CZ', 'HU', 'MF'][i % 5]}{1000 + i}"
        text = f"我下个月{date}要去{city}出差，项目叫「{trip}」，已经订了{flight}航班，酒店在{area}附近。"
        facts.append({
            "key": f"travel_{i}", "type": "episode", "text": text,
            "check": trip, "gold": city,
            "queries": {
                "direct": {"q": f"「{trip}」这趟出差要去哪个城市？", "gold": city},
                "colloquial": {"q": f"「{trip}」那趟出门是飞去哪儿来着？", "gold": city},
                "crosslingual": {"q": f"Which city is the \"{trip}\" business trip going to?", "gold": city},
                "followup": {
                    "q": "那趟出差是去哪里？",
                    # 追问的「指代对象」必须真的在上一轮对话里出现过（否则题面不可答，
                    # 不是系统召回问题）：带上行程项目名让指代消解能定位到目标。
                    "hist": f"我下个月出差，项目叫「{trip}」，航班订好了。",
                    "gold": city,
                },
            },
        })

    # 60 信息更新 conflict preference
    for i in range(60):
        project = f"家庭账本{i + 1:02d}号"
        old = OLD_APPS[i % len(OLD_APPS)]
        new = NEW_APPS[(i * 2) % len(NEW_APPS)]
        month = MONTHS[(i * 3) % len(MONTHS)]
        text = f"自从换了「{project}」，我以前一直用{old}记账，今年{month}开始已经改成用{new}记账，旧的{old}账号不再使用。"
        facts.append({
            "key": f"conflict_{i}", "type": "preference", "text": text,
            "check": project, "gold": new,
            "queries": {
                "direct": {"q": f"「{project}」现在我用的记账软件是什么？", "gold": new},
                "colloquial": {"q": f"「{project}」那本账我换了软件之后现在用哪个？", "gold": new},
                "crosslingual": {"q": f"Which bookkeeping app do I currently use for {project}?", "gold": new},
                "conflict": {"q": f"「{project}」的记账软件是{old}还是{new}？", "gold": new},
            },
        })

    # 40 组多跳（80 条）
    for i in range(40):
        project = f"Project {PROJECTS[i % len(PROJECTS)]}-{i + 1:02d}"
        person = uniq_name(i + 700)
        seat = SEATS[i % len(SEATS)]
        ext = 8000 + i
        company = f"{FIRMS[i % len(FIRMS)]}分部{i + 11:02d}"
        a_key, b_key = f"hopA_{i}", f"hopB_{i}"
        fa = {
            "key": a_key, "type": "episode",
            "text": f"项目「{project}」的负责人是{person}，这个项目今年重点交付会员增长。",
            "check": project, "gold": person,
        }
        fb = {
            "key": b_key, "type": "identity",
            "text": f"{person}平时在{company}的{seat}办公，分机号是{ext}，周一和周四在工位。",
            # check 必须是只在 B 出现、不在 A 出现的唯一标记：此前用 person 名，
            # 而 A 里也含负责人 person → 只注入 A 也会被误判成「两跳都覆盖」。
            "check": f"分机号是{ext}", "gold": seat,
        }
        facts.extend([fa, fb])

    # 30 条同主题长偏好（open_long / 注入体积压测）
    for i, (aspect, detail, _token) in enumerate(DECOR_ASPECTS):
        text = (
            f"关于家里装修，我有一个明确偏好：{aspect}方面，{detail}。"
            f"为了这个偏好我对比过不少样板间和材料报价，也跟设计师反复确认过细节，"
            f"预算大概{8000 + i * 350}元，参考风格是{'原木奶油风' if i % 2 == 0 else '现代简约风'}，"
            f"施工时希望先做样品确认再大面积铺开，验收要按这个标准逐项检查，不能擅自替换成别的做法。"
        )
        facts.append({
            "key": f"decor_{i}", "type": "preference", "text": text,
            "check": aspect, "gold": aspect, "open_long": True,
            "queries": {},
        })

    # 130 条噪声日常事件（增加语义密度）
    for i in range(130):
        place = f"{CITIES[i % len(CITIES)]}{['图书馆', '市民中心', '社区活动室', '公园', '咖啡店'][i % 5]}{i + 1:02d}号"
        folder = f"单据盒{i + 1:03d}"
        text = f"上周我在{place}处理了一件杂事，顺便整理了{folder}里的旧票据，整体进展还算顺利。"
        facts.append({
            "key": f"noise_{i}", "type": "episode", "text": text,
            "check": folder, "gold": folder, "queries": {},
        })

    assert len(facts) == 1000, len(facts)
    return facts


# ---------------------------------------------------------------------------
# 账号/写入/清理
# ---------------------------------------------------------------------------
def _ensure_account(db, email: str) -> str:
    from internal.model.account import Account
    from sqlalchemy import text

    row = db.session.execute(
        text("SELECT id::text FROM account WHERE email=:e"), {"e": email}
    ).fetchone()
    if row:
        return row[0]
    import random
    import uuid

    user_no = str(random.randint(1000000000, 9999999999))
    while db.session.execute(
        text("SELECT 1 FROM account WHERE user_no=:u"), {"u": user_no}
    ).fetchone():
        user_no = str(random.randint(1000000000, 9999999999))
    acc = Account(
        id=uuid.uuid4(), name=email.split("@")[0], user_no=user_no,
        username=email.split("@")[0], email=email, status="active",
    )
    db.session.add(acc)
    db.session.commit()
    return str(acc.id)


def _purge_owner(account_id: str) -> dict:
    """定向清空该测试账号的记忆（PG 向量分表 + user_memory + Neo4j + Redis 缓存）。"""
    from internal.extension.database_extension import db
    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from sqlalchemy import text

    out: dict[str, int] = {}
    for tbl in ("user_memory_question_embedding_1536", "user_memory_embedding_1536", "user_memory"):
        try:
            res = db.session.execute(
                text(f"DELETE FROM {tbl} WHERE owner_account_id::text = :o"),
                {"o": account_id},
            )
            out[tbl] = int(res.rowcount or 0)
            db.session.commit()
        except Exception:
            db.session.rollback()
            out[tbl] = -1
    try:
        owner = MemoryOwnerKey.for_user(account_id).to_key()
        from app.http import asgi_app as a
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.lexical_recall import LexicalRecallService

        a._get_service(DigestManager).invalidate(owner, schedule_refresh=False)
        LexicalRecallService().invalidate(owner)
    except Exception:
        pass
    try:
        drv = app.extensions.get("neo4j")
        if drv is not None:
            with drv.session() as s:
                rec = s.run(
                    "MATCH (n) WHERE n.user_id=$u DETACH DELETE n RETURN count(*) AS c",
                    u=account_id,
                ).single()
                out["neo4j"] = int(rec["c"]) if rec else 0
    except Exception:
        out["neo4j"] = -1
    return out


def _cleanup_account(account_id: str) -> None:
    _purge_owner(account_id)
    from internal.extension.database_extension import db
    from sqlalchemy import text

    # 仅删除该 @domain 测试账号本身（无会话数据；保守逐表尝试）
    for sql in (
        "DELETE FROM account WHERE id::text = :o",
    ):
        try:
            db.session.execute(text(sql), {"o": account_id})
            db.session.commit()
        except Exception:
            db.session.rollback()


def _seed(facts: list[dict], account_id: str, workers: int, limit: int) -> list[dict]:
    from app.http import asgi_app as a
    from internal.extension.database_extension import db
    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.service.memory.ledger_writer import LedgerWriter
    from internal.service.model_failover_context import model_failover_scope
    from sqlalchemy import text

    subset = facts[:limit] if limit > 0 else facts
    owner = MemoryOwnerKey.for_user(account_id).to_key()

    # 批量预计算向量：逐条 embed_query 1000 次会让写入耗时数十分钟且受供应商
    # 并发限流影响；真实写入链路的内容向量与批量文档向量同模型同口径
    # （Qwen3-Embedding 官方文档侧不带 Instruct 前缀，查询侧才带）。
    # 这里只把“远端 embedding 调用”换成批量结果；write_agent_curated 的
    # Neo4j 节点写入、PG 投影/向量分表 upsert、加密/去重逻辑全部走真实路径。
    from internal.lib.relative_time import normalize_relative_time

    normalized_texts = [normalize_relative_time(str(it["text"])) for it in subset]
    from internal.service.embeddings_service import EmbeddingsService
    from internal.service.model_failover_context import model_failover_scope as _scope

    emb_service = a._get_service(EmbeddingsService)
    vec_by_text: dict[str, list[float]] = {}
    chunks = [normalized_texts[i : i + 16] for i in range(0, len(normalized_texts), 16)]
    print(f"[seed] pre-embed chunks={len(chunks)} texts={len(normalized_texts)}", flush=True)
    t_emb = time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(chunks)))) as epool:
        def _embed_chunk(pair):
            idx, chunk = pair
            with model_failover_scope(
                account_id=account_id, trigger_kind="platform",
                activity_kind="memory_bench_embed", activity_id=f"chunk-{idx}",
            ):
                return chunk, emb_service.embeddings.embed_documents(chunk)

        for f in as_completed([epool.submit(_embed_chunk, (i, c)) for i, c in enumerate(chunks)]):
            chunk, vectors = f.result()
            if len(vectors) != len(chunk):
                raise RuntimeError("batch embedding count mismatch")
            for txt, vec in zip(chunk, vectors):
                vec_by_text[txt] = [float(x) for x in vec]
    print(f"[seed] pre-embed done {len(vec_by_text)} vecs wall={time.perf_counter()-t_emb:.0f}s", flush=True)

    def write_one(item: dict) -> tuple[str, str, str]:
        with app.app_context():
            try:
                lw = a._get_service(LedgerWriter)
                # 仅替换远端 embedding 调用；其余写入路径保持生产实现。
                lw._embed_content = lambda content: vec_by_text.get(content, [])
                with model_failover_scope(
                    account_id=account_id,
                    trigger_kind="platform",
                    activity_kind="memory_bench_write",
                    activity_id=item["key"],
                ):
                    mid = lw.write_agent_curated(
                        owner_key=MemoryOwnerKey.for_user(account_id),
                        content=item["text"],
                        memory_type=item["type"],
                    )
                return item["key"], str(mid or ""), ""
            except Exception as exc:
                return item["key"], "", f"{type(exc).__name__}: {str(exc)[:160]}"
            finally:
                try:
                    db.session.remove()
                except Exception:
                    pass

    results: dict[str, str] = {}
    errors: list[str] = []
    t0 = time.perf_counter()
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [pool.submit(write_one, item) for item in subset]
        for fut in as_completed(futs):
            key, mid, err = fut.result()
            done += 1
            if mid:
                results[key] = mid
            else:
                errors.append(f"{key}:{err}")
            if done % 100 == 0:
                elapsed = time.perf_counter() - t0
                print(f"[seed] {done}/{len(subset)} ok={len(results)} err={len(errors)} "
                      f"wall={elapsed:.0f}s ({done / max(elapsed, 0.001) * 60:.1f}/min)", flush=True)

    # 从 PG 读回流投影，记录内容与双 ID 空间
    rows = db.session.execute(
        text(
            """SELECT id::text, coalesce(embedding_node_id,''), content, memory_type
               FROM user_memory
               WHERE owner_account_id=:o AND status='active'"""
        ),
        {"o": account_id},
    ).fetchall()
    by_node = {str(r[1]): r for r in rows if r[1]}
    by_id = {str(r[0]): r for r in rows}
    out = []
    for item in subset:
        mid = results.get(item["key"], "")
        row = by_id.get(mid) or by_node.get(mid)
        if row is None:
            # 写入返回的是 node_id，也可能是 PG id；兜底按内容定位
            continue
        out.append({
            **item,
            "memory_id": str(row[0]),
            "node_id": str(row[1] or row[0]),
            "landed_content": str(row[2] or ""),
            "landed_type": str(row[3] or ""),
        })
    print(f"[seed] subset={len(subset)} landed={len(out)} errors={len(errors)} "
          f"wall={time.perf_counter() - t0:.0f}s", flush=True)
    if errors[:3]:
        print("[seed] sample errors:", errors[:3], flush=True)
    return out


# ---------------------------------------------------------------------------
# 任务构造
# ---------------------------------------------------------------------------
def build_tasks(landed: list[dict], per_mode: int, seed: int = 20261219) -> list[dict]:
    rng = random.Random(seed)
    by_key = {f["key"]: f for f in landed}
    tasks: list[dict] = []

    def add(kind: str, f: dict, qinfo: dict, need: list[dict]) -> None:
        q = str(qinfo.get("q") or "").strip()
        if not q:
            return
        tasks.append({
            "mode": kind,
            "query": q,
            "history": [qinfo["hist"]] if qinfo.get("hist") else [],
            "need_ids": sorted({str(x["memory_id"]) for x in need} | {str(x["node_id"]) for x in need}),
            "need_primary": [str(x["memory_id"]) for x in need],
            "need_tokens": [x["check"] for x in need],
            "gold": str(qinfo.get("gold") or f.get("gold") or ""),
            "target_key": f["key"],
        })

    mode_keys = {
        "direct": [f for f in landed if "direct" in (f.get("queries") or {})],
        "colloquial": [f for f in landed if "colloquial" in (f.get("queries") or {})],
        "crosslingual": [f for f in landed if "crosslingual" in (f.get("queries") or {})],
        "negation": [f for f in landed if "negation" in (f.get("queries") or {})],
        "conflict": [f for f in landed if "conflict" in (f.get("queries") or {})],
        "followup": [f for f in landed if "followup" in (f.get("queries") or {})],
    }
    for kind, pool in mode_keys.items():
        if not pool:
            continue
        sample = rng.sample(pool, min(per_mode, len(pool)))
        for f in sample:
            add(kind, f, f["queries"][kind], [f])

    # multihop：需要 A、B 两条
    hops = []
    for i in range(40):
        ak, bk = f"hopA_{i}", f"hopB_{i}"
        if ak in by_key and bk in by_key:
            hops.append((by_key[ak], by_key[bk]))
    for fa, fb in hops[: max(1, min(per_mode, len(hops)))]:
        project = fa["check"]
        add("multihop", fa, {
            "q": f"项目「{project}」的负责人平时坐在哪里？",
            "gold": fb["gold"],
        }, [fa, fb])

    # open_long：多条同主题长偏好（同一组 30 条），验证注入容量与预算装配
    longs = [f for f in landed if f.get("open_long")]
    if longs:
        for variant in (
            "装修时我有哪些偏好和要求？",
            "总结一下我对家里装修的具体要求。",
            "你还记得我在装修上有哪些明确偏好吗？",
        )[: max(1, min(per_mode, 3))]:
            tasks.append({
                "mode": "open_long",
                "query": variant,
                "history": [],
                "need_ids": sorted({str(x["memory_id"]) for x in longs} | {str(x["node_id"]) for x in longs}),
                "need_primary": [str(x["memory_id"]) for x in longs],
                "need_tokens": [x["check"] for x in longs],
                "gold": "；".join(f"{x['gold']}" for x in longs),
                "target_key": "open_long",
            })

    return tasks


# ---------------------------------------------------------------------------
# 评测
# ---------------------------------------------------------------------------
def _est_tokens(text: str) -> int:
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text or ""))
    except Exception:
        return int(len(text or "") * 0.65)


def _make_timed_retriever(need_ids: set[str], probe: dict):
    from internal.service.memory.retriever import MemoryRetriever

    r = MemoryRetriever(digest_manager=probe.get("dm"))
    timings: defaultdict[str, float] = defaultdict(float)
    calls: Counter = Counter()

    def wrap(name: str):
        orig = getattr(r, name)

        def wrapped(*a, **kw):
            t0 = time.perf_counter()
            try:
                return orig(*a, **kw)
            finally:
                dt = time.perf_counter() - t0
                timings[name] += dt
                calls[name] += 1
        setattr(r, name, wrapped)

    for name in (
        "_system2_deep_search", "_embed_query", "_tkg_recall", "_vector_recall",
        "_question_vector_recall", "_community_recall", "_graph_spread",
        "_canonicalize_candidate_ids", "_attach_search_anchors", "_maybe_rerank",
        "_append_episode_recall", "_append_diary_recall", "_append_cold_recall",
        "apply_recall_plan", "_assemble_text", "_rewrite_extra_queries",
    ):
        if hasattr(r, name):
            wrap(name)

    # 抓取各节点目标是否进入候选池/重排后/plan 后
    orig_rerank = r._maybe_rerank
    def rerank_probe(q, results, owner_key=""):
        if not probe["hit_before_rerank"] and any(
            str(getattr(x, "memory_id", "")) in need_ids for x in results
        ):
            probe["hit_before_rerank"] = True
        out = orig_rerank(q, results, owner_key)
        if any(str(getattr(x, "memory_id", "")) in need_ids for x in out):
            probe["hit_after_rerank"] = True
        return out
    r._maybe_rerank = rerank_probe

    orig_apply = r.apply_recall_plan
    def apply_probe(plan, results):
        out = orig_apply(plan, results)
        if any(str(getattr(x, "memory_id", "")) in need_ids for x in out):
            probe["hit_after_plan"] = True
        return out
    r.apply_recall_plan = apply_probe
    return r, timings, calls


def _evidence_grade(probe: dict) -> str:
    return (
        f"pool={probe['hit_before_rerank']} rerank={probe['hit_after_rerank']} "
        f"plan={probe['hit_after_plan']}"
    )


def _llm_answer_and_judge(llm, task: dict, ctx: str) -> tuple[str, bool, float, float]:
    t0 = time.perf_counter()
    history_text = " / ".join(str(h) for h in (task.get("history") or []) if str(h).strip()) or "（无）"
    try:
        if task["mode"] == "open_long":
            prompt = OPEN_ANSWER_PROMPT.format(
                ctx=ctx or "（无）", history=history_text, q=task["query"]
            )
        else:
            prompt = ANSWER_PROMPT.format(
                ctx=ctx or "（无）", history=history_text, q=task["query"]
            )
        msg = llm.invoke(prompt)
        ans = str(getattr(msg, "content", msg) or "").strip()[:1200]
    except Exception:
        ans = ""
    t_ans = (time.perf_counter() - t0) * 1000

    if task["mode"] == "open_long":
        # 不跑逐项 judge：按“目标偏好关键字出现在答案中”的覆盖率计分
        return ans, False, t_ans, 0.0

    t1 = time.perf_counter()
    try:
        msg = llm.invoke(JUDGE_PROMPT.format(q=task["query"], gold=task["gold"], ans=ans or "（空）"))
        raw = str(getattr(msg, "content", msg) or "").strip().lower()
        ok = bool(re.match(r"^[\s`*\"']*(yes|是)", raw))
    except Exception:
        ok = False
    t_judge = (time.perf_counter() - t1) * 1000
    return ans, ok, t_ans, t_judge


def evaluate(args) -> dict:
    corpus_path = Path(args.corpus) if args.corpus else OUT_DIR / "memopt_corpus.json"
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    landed = corpus["landed"]
    account_id = corpus["account_id"]
    owner_key = corpus["owner_key"]
    tasks = build_tasks(landed, args.per_mode)
    if args.mode_filter:
        wanted = {x.strip() for x in args.mode_filter.split(",") if x.strip()}
        tasks = [t for t in tasks if t["mode"] in wanted]
    print(f"eval_tasks={len(tasks)} modes={dict(Counter(t['mode'] for t in tasks))}", flush=True)

    from internal.config.memory_settings import settings
    if args.assemble_items > 0:
        settings.retrieval.assemble_max_items = int(args.assemble_items)
    if args.per_item > 0 and hasattr(settings.retrieval, "assemble_per_item"):
        settings.retrieval.assemble_per_item = int(args.per_item)
    top_k = int(args.top_k) if args.top_k else int(settings.retrieval.assemble_max_items)
    max_chars = int(args.max_chars) if args.max_chars else 6000
    print(f"eval config top_k={top_k} max_chars={max_chars} workers={args.workers}", flush=True)

    with app.app_context():
        from app.http import asgi_app as a
        from internal.service.language_model_service import LanguageModelService
        from internal.service.memory.digest_manager import DigestManager

        dm = a._get_service(DigestManager)
        llm = LanguageModelService.get_feature_model(args.answer_feature)

        local_llm_state = threading.local()

        def _local_llm():
            from internal.service.language_model_service import LanguageModelService as LMS

            llm_obj = getattr(local_llm_state, "llm", None)
            if llm_obj is None:
                llm_obj = LMS.get_feature_model(args.answer_feature)
                local_llm_state.llm = llm_obj
            return llm_obj

        def run_one(task: dict) -> dict:
            with app.app_context():
                local_llm = _local_llm()
                probe = {
                    "hit_before_rerank": False,
                    "hit_after_rerank": False,
                    "hit_after_plan": False,
                    "dm": dm,
                }
                need_ids = set(task["need_ids"])
                r, timings, calls = _make_timed_retriever(need_ids, probe)
                t0 = time.perf_counter()
                status: dict = {}
                try:
                    ctx = r.retrieve_for_chat(
                        task["query"], owner_key,
                        top_k=top_k, max_chars=max_chars,
                        status=status, history=task["history"],
                    ) or ""
                except Exception as exc:
                    ctx = ""
                    status = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
                wall_ms = (time.perf_counter() - t0) * 1000
                # 注入统计：条目数 = 非空行；字符/ token 按完整 ctx
                lines = [x for x in ctx.splitlines() if x.strip()]
                covered_flags = [str(tok) in ctx for tok in task["need_tokens"]]
                covered = sum(1 for x in covered_flags if x)
                full = covered == len(task["need_tokens"])
                if task["mode"] == "open_long":
                    ans, ok, t_ans, t_judge = _llm_answer_and_judge(local_llm, task, ctx)
                    answer_mentions = sum(1 for tok in task["need_tokens"] if tok in ans)
                else:
                    ans, ok, t_ans, t_judge = _llm_answer_and_judge(local_llm, task, ctx)
                    answer_mentions = None
                metadata = {
                    "intent": status.get("intent"),
                    "candidate_count": status.get("candidate_count"),
                    "relevant_count": status.get("relevant_count"),
                    "withheld": len(status.get("withheld") or []),
                    "clarify": bool(status.get("clarify")),
                    "error": status.get("error"),
                }
                return {
                    "mode": task["mode"],
                    "query": task["query"],
                    "history": task["history"],
                    "gold": task["gold"],
                    "need_n": len(task["need_tokens"]),
                    "covered": covered,
                    "retrieval_full": full,
                    "need_hit_before_rerank": probe["hit_before_rerank"],
                    "need_hit_after_rerank": probe["hit_after_rerank"],
                    "need_hit_after_plan": probe["hit_after_plan"],
                    "ctx_chars": len(ctx),
                    "ctx_lines": len(lines),
                    "ctx_tokens_cl100k": _est_tokens(ctx),
                    "injected_targets": covered,
                    "answer": ans,
                    "answer_correct": ok,
                    "answer_mentions": answer_mentions,
                    "answer_ms": round(t_ans, 1),
                    "judge_ms": round(t_judge, 1),
                    "retrieval_ms": round(wall_ms, 1),
                    "timings_ms": {k: round(v * 1000, 1) for k, v in timings.items()},
                    "calls": dict(calls),
                    "meta": metadata,
                    "ctx_head": ctx[:240],
                }

        rows: list[dict] = []
        t_all = time.perf_counter()
        if args.workers <= 1:
            for task in tasks:
                rows.append(run_one(task))
        else:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = [pool.submit(run_one, t) for t in tasks]
                done = 0
                for fut in as_completed(futs):
                    rows.append(fut.result())
                    done += 1
                    if done % 20 == 0:
                        print(f"[eval] {done}/{len(tasks)} wall={time.perf_counter()-t_all:.0f}s", flush=True)
        rows.sort(key=lambda x: (x["mode"], x["query"]))

    by_mode: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_mode[row["mode"]].append(row)

    def _pct(vals: list[float], p: float) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        idx = min(len(s) - 1, max(0, int(math.ceil(p / 100 * len(s))) - 1))
        return round(s[idx], 1)

    modes_summary = {}
    for mode, items in by_mode.items():
        n = max(len(items), 1)
        lat = [x["retrieval_ms"] for x in items]
        modes_summary[mode] = {
            "n": len(items),
            "retrieval_full": round(sum(x["retrieval_full"] for x in items) / n * 100, 1),
            "answer_correct": None if mode == "open_long" else round(
                sum(x["answer_correct"] for x in items) / n * 100, 1),
            "target_coverage": round(sum(x["covered"] for x in items) /
                                     max(sum(x["need_n"] for x in items), 1) * 100, 1),
            "avg_ctx_lines": round(sum(x["ctx_lines"] for x in items) / n, 1),
            "avg_ctx_chars": round(sum(x["ctx_chars"] for x in items) / n, 1),
            "avg_ctx_tokens_cl100k": round(sum(x["ctx_tokens_cl100k"] for x in items) / n, 1),
            "p50_retrieval_ms": _pct(lat, 50),
            "p95_retrieval_ms": _pct(lat, 95),
            "pool_hit_rate": round(sum(x["need_hit_before_rerank"] for x in items) / n * 100, 1),
            "rerank_hit_rate": round(sum(x["need_hit_after_rerank"] for x in items) / n * 100, 1),
            "plan_hit_rate": round(sum(x["need_hit_after_plan"] for x in items) / n * 100, 1),
            "avg_answer_ms": round(sum(x["answer_ms"] for x in items) / n, 1),
            "avg_judge_ms": round(sum(x["judge_ms"] for x in items) / n, 1),
            "open_answer_mentions_avg": round(
                sum(x["answer_mentions"] or 0 for x in items) / n, 2
            ) if mode == "open_long" else None,
        }
    n_all = max(len(rows), 1)
    summary = {
        "config": {
            "top_k": top_k, "max_chars": max_chars, "workers": args.workers,
            "answer_feature": args.answer_feature, "corpus_size": len(landed),
            "tasks": len(rows),
        },
        "overall": {
            "retrieval_full": round(sum(x["retrieval_full"] for x in rows) / n_all * 100, 1),
            "answer_correct_non_open": round(
                sum(1 for x in rows if x["answer_correct"]) /
                max(sum(1 for x in rows if x["mode"] != "open_long"), 1) * 100, 1
            ),
            "avg_ctx_lines": round(sum(x["ctx_lines"] for x in rows) / n_all, 1),
            "avg_ctx_chars": round(sum(x["ctx_chars"] for x in rows) / n_all, 1),
            "avg_ctx_tokens_cl100k": round(sum(x["ctx_tokens_cl100k"] for x in rows) / n_all, 1),
            "p50_retrieval_ms": _pct([x["retrieval_ms"] for x in rows], 50),
            "p95_retrieval_ms": _pct([x["retrieval_ms"] for x in rows], 95),
        },
        "by_mode": modes_summary,
        "rows": rows,
    }
    out_path = Path(args.out) if args.out else OUT_DIR / f"bench_{int(time.time())}.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, ensure_ascii=False, indent=2))
    print("saved:", out_path, flush=True)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default="memopt.local")
    ap.add_argument("--reset", action="store_true", help="清空测试账号记忆后重新写入")
    ap.add_argument("--cleanup", action="store_true", help="评测后删除测试账号及其全部记忆")
    ap.add_argument("--write", action="store_true", help="创建语料并写入（默认也写入，除非 --skip-write）")
    ap.add_argument("--skip-write", action="store_true", help="复用已落盘 memopt_corpus.json")
    ap.add_argument("--only-write", action="store_true")
    ap.add_argument("--limit-memories", type=int, default=0, help="仅写入前 N 条（冒烟）")
    ap.add_argument("--workers", type=int, default=2, help="评测并发（延迟基线请用 1）")
    ap.add_argument("--write-workers", type=int, default=8)
    ap.add_argument("--per-mode", type=int, default=15)
    ap.add_argument("--mode-filter", default="")
    ap.add_argument("--top-k", type=int, default=0, help="覆盖 top_k（默认取 assemble_max_items）")
    ap.add_argument("--max-chars", type=int, default=0, help="覆盖 max_chars（默认 6000）")
    ap.add_argument("--assemble-items", type=int, default=0, help="覆盖 assemble_max_items")
    ap.add_argument("--per-item", type=int, default=0, help="覆盖 assemble_per_item 字符上限")
    ap.add_argument("--answer-feature", default="memory_entity_extraction")
    ap.add_argument("--corpus", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    corpus_path = Path(args.corpus) if args.corpus else OUT_DIR / "memopt_corpus.json"

    with app.app_context():
        from internal.extension.database_extension import db
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        email = f"memopt_bench@{args.domain}"
        account_id = _ensure_account(db, email)
        owner_key = MemoryOwnerKey.for_user(account_id).to_key()
        print(f"account={email} id={account_id}", flush=True)

        if args.reset:
            print("reset:", _purge_owner(account_id), flush=True)

        if not args.skip_write:
            all_facts = build_facts()
            if args.limit_memories > 0:
                all_facts = all_facts[: args.limit_memories]
            landed = _seed(all_facts, account_id, args.write_workers, 0)
            corpus_path.write_text(
                json.dumps({
                    "account_id": account_id, "owner_key": owner_key,
                    "domain": args.domain, "landed": landed,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print("corpus saved:", corpus_path, flush=True)
        if args.only_write:
            if args.cleanup:
                _cleanup_account(account_id)
                print("cleanup done", flush=True)
            return

    if args.cleanup:
        # 评测完成后（或仅 cleanup 调用时）清理账号
        pass

    summary = evaluate(args)
    if args.cleanup:
        with app.app_context():
            _cleanup_account(account_id)
            print("cleanup done", flush=True)


if __name__ == "__main__":
    main()
