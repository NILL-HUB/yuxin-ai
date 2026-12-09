# 实施计划：视频创作链路「脚本优先」改造（工具层缺口）

> 2026-12-09。用户明确指出：**现在的工作链路本身就有问题**——应该是
> 「先看已有资产 → 按主题做脚本 → 按脚本选素材 → 缺口才生成」，
> 而现状是「先生成一堆不知道用不用得上的素材，然后乱七八糟糊在一起」。

## 一、已落地（本轮，提示词层）

| 改动 | 说明 |
|---|---|
| `_VIDEO_TOOL_NAMES` 补全 | 出片草稿链（create/get/edit/list/render draft）与素材生成（video_generate / image_generate / bailian_video_generate）、解析（video_analyze / batch / deconstruct）**此前全部漏登记** → 走这些工具的轮次**不注入导演规范**，模型没有任何纪律约束 |
| `short_video_director` 重排 | 从「先看素材→学风格→缺什么补什么」改为**五步硬顺序**：第 0 步盘点已有资产（知识库+文件中心+平台作品）→ 第 1 步先写脚本（镜头表：画面/时长/文案/素材来源）→ 第 2 步按脚本从已有资产选材 → 第 3 步只对确实缺的镜头补（生成是最后手段，显式禁止「先批量生成再拼」）→ 第 4 步建草稿/出片 |
| 守卫测试 | `test_video_director_prompt.py` 8 例：草稿链工具必须全在 `_VIDEO_TOOL_NAMES`；提示词必须含「盘点在前、脚本在选材前、生成是最后手段、禁止先批量生成」 |

**能解决的**：模型不再一上来就生成；会在写脚本前先盘点；生成前会先说明缺哪一镜。

**不能解决的**（本计划要做的）：脚本目前只有「文字」，没有落到草稿对象的可编辑结构里——
用户在工作台看不到脚本、无法逐镜调整，模型跨轮也容易忘记脚本。

## 二、工具层缺口：草稿 plan 没有「脚本/分镜」位

### 现状

`video_create_draft(plan=...)` 的 plan 与 `video_finish` 同 schema：
`clips / transitions / overlays / audio / subtitles / output`。

- `clips[*]` 必须带 `document_id`（真实素材）；
- **没有** `script` / `storyboard` / `shots` 这类「计划要什么画面」的字段。

于是「只给主题、没有素材」时，模型只能二选一：
1. `video_create_draft(knowledge_base_id=...)` → 自动取最近视频拼朴素初稿（用户没给库就不行）；
2. 先生成素材 → 凑够 clips 再建草稿（实测 250s，烧 4 次视频生成）。

**两者都不是用户要的「先有脚本再选材」。**

### 目标形态

```
plan = {
  "script": {
    "hook": "前 3 秒的钩子文案",
    "shots": [
      {
        "index": 1,
        "duration_sec": 3.0,
        "visual": "苏堤垂柳晨雾，低角度，缓慢横移",
        "subtitle": "早春，西湖醒得比人早",
        "material": {
          "status": "ready | needs_edit | needs_generate | missing",
          "document_id": "（ready/needs_edit 时填）",
          "generate_prompt": "（needs_generate 时填）",
          "note": "缺口说明"
        }
      }
    ],
    "cta": "结尾行动号召文案"
  },
  "clips": [...],        # 可空：脚本阶段允许空
  "subtitles": {...},    # 可从 script 自动生成
  "audio": {...},
  "output": {...}
}
```

### 需要的改动（分阶段）

| 阶段 | 改动 | 风险 |
|---|---|---|
| P0 | `VideoDraftService` 的 plan 校验允许 `script` 字段与空 `clips`；`status` 增加「脚本态」（或复用 `draft` + `script_only` 标记） | 低：仅放宽校验，不动渲染 |
| P0 | `video_create_draft` 描述与 schema 增加 `script` 说明；`video_get_draft`/`video_edit_draft` 支持 `script.shots[i].xxx` 路径编辑 | 低：`video_edit_draft` 已是通用路径编辑 |
| P1 | 脚本 → 字幕自动生成（`script.shots[*].subtitle` → `subtitles.cues`，时间轴按 duration 累加） | 中：时间轴与转场重叠要对齐（成片时长 = Σ段 − (段数−1)×转场） |
| P1 | 工作台展示脚本（镜头表 + 每镜素材状态），支持逐镜替换素材 | 中：前端新增视图 |
| P2 | 渲染前校验：clips 未覆盖全部 shot 时报「还有 N 镜缺素材」，而不是静默出片 | 中：需与 `video_finish` 的校验口径统一 |

### 不做（明确排除）

- **不新建第二套「脚本服务」**：脚本就是 plan 的一个字段，由 `VideoDraftService` 统一持久化
  （「禁止新建平行机制」）。
- **不让脚本字段参与渲染**：渲染仍只读 clips/subtitles/audio；script 是**规划层**，
  渲染前由「脚本→计划」的转换步骤落到 clips（单一方向，避免两套真相源）。
- **不自动生成素材**：脚本标了 `needs_generate` 也只是「计划」，是否生成由用户确认
  （防呆：不擅自烧算力）。

## 三、验收标准（改造后）

| 用例 | 期望 |
|---|---|
| 「做一个西湖主题 15 秒草稿」 | ① 先调 `list_knowledge_base_documents` + `file_center` 盘点；② 输出**文字脚本**（镜头表）；③ 只对确实缺的镜头询问/生成；④ 不再出现「先批量生成素材」 |
| 「按脚本第 2 镜换成我库里的素材」 | `video_edit_draft` 支持按 `script.shots[1].material.document_id` 精调，并同步 clips |
| 「脚本 OK，出片」 | 脚本→clips 转换后渲染；缺素材的镜次必须明确报出 |

## 四、工作量与优先级建议

- P0（plan 放宽 + 工具描述）：约半天，可立即消除「只能先生成素材」的死结；
- P1（字幕同步 + 工作台脚本视图）：约 2 天，用户才能看到并逐镜调整；
- P2（渲染前缺口校验）：约半天。

建议先做 P0 并实测，确认模型会用 `script` 后再投入 P1 的前端改造。
