# 实施计划：内容风格沉淀为可复用 Skill（替代「每次重跑」）

> 2026-12-09。用户指出核心缺陷：
>
> > 之前的旧规范，实际上并不是每次都跑一遍的工作流，而是一份提前建好的 skills。
> > 学习风格的本质是先让小钰去某账号上学习视频的内容风格和剪辑节奏，然后沉淀成
> > 一份用户的内容风格 skills，然后在给出主题内容开始创作的时候根据这个 skills
> > 做内容，这才是完整的闭环链路。而原来把这份 skills 的内容提成了系统提示词，
> > 每次都让模型重头去跑一遍，这才是核心缺陷。用户的技能涌现刚好就是干这个的。

## 一、现状与缺陷

### 现状链路（每次重跑）

```
用户「做一个西湖主题视频」
  → 导演规范说「先查风格画像库」
  → list_knowledge_base_documents / search_knowledge_base（每次）
  → 读到一份 style_profile JSON/Markdown（指标数据）
  → 模型自己理解并把指标换算成 plan 参数
  → 创作
```

问题：
1. **每次都查一遍**（检索成本 + token）；
2. **读到的是一堆指标**（`avg_shot_sec: 2.8` / `cut_density: 3.6`），模型每次要自己
   「翻译」成「每镜 2.8 秒、0.35 秒转场、fresh 调色」——**理解成本与不一致风险**；
3. 风格里**没有被转写归纳的文案风格/结构模板**（虽然参考素材入了库，但没有成文的
   「怎么写文案、怎么排结构」）；
4. 跨轮/跨会话无法稳定复用——模型可能这次用、下次忘。

### 目标链路（一次性沉淀，之后直接加载）

```
一次性（首次/更新时）：
  用户「学习 @钰安 的小红书风格」
  → video_style_learn 分析参考作品（节奏/画幅/响度 + 转写 + 视觉解析）
  → 归纳成 prompt-only Skill：
      source_key = style__yuxin_xhs
      category   = 内容风格
      owner      = 当前用户（私有）
      fingerprint.capabilities = ["按钰安风格", "做成我账号那样", "小红书爆款风格", ...]
      bundle.readme = <风格应用指南（硬参数 + 结构模板 + 文案风格 + 参考素材 + 边界）>

之后每次创作：
  → 工具池里有 skill_prompt__style__yuxin_xhs（技能目录可见）
  → 模型判断「用户要按这个风格做」→ 调一次加载器 → 正文 ephemeral 注入本轮
  → 直接照指南做（硬参数已写成可直接套用的形式）
```

**关键区别**：加载的是**应用指南**（怎么写、用什么参数、什么结构），不是原始指标数据。
模型不需要自己换算；风格也是账号级资产，跨会话稳定复用。

## 二、为什么用 skill 而不是「继续放系统提示词」

| 维度 | 系统提示词 | Skill（本方案） |
| --- | --- | --- |
| 作用域 | 全局（所有用户所有视频都背这几百字） | 按用户/账号私有，只在该用户创作时召回 |
| 多账号 | 只能塞一份，多账号风格互相污染 | 一个账号一个 skill，可并存 |
| 更新 | 改 YAML → 全站生效（影响别人） | 重新学一次即更新自己的 skill |
| 上下文成本 | 常驻 | ephemeral 按需注入（加载才占） |
| 可发现性 | 模型要靠提示词记住「去查」 | 技能目录/指纹召回（换词也能命中） |

## 三、实施步骤

### P0-1｜plan 支持脚本（字段补全，用户要求）

- `VideoDraftService` 的 plan 校验：允许 `script` 字段（结构见下）与**空 `clips`**
  （脚本态草稿）；`status` 复用 `draft`，新增 `plan.script.only = true` 标记。
- `video_create_draft` 描述与 schema 增加 `script` 说明。
- `video_edit_draft` 已支持通用路径编辑（`script.shots[1].visual` 可直接改），无需改动。
- 渲染前校验：`clips` 未覆盖全部 shot 时报「还有 N 镜缺素材」（P2，后续）。

```json
"script": {
  "only": true,
  "hook": "前 3 秒钩子",
  "shots": [
    {"index": 1, "duration_sec": 3.0, "visual": "画面描述",
     "subtitle": "字幕文案",
     "material": {"status": "ready|needs_edit|needs_generate|missing",
                  "document_id": "", "generate_prompt": "", "note": ""}}
  ],
  "cta": "结尾行动号召"
}
```

### P0-2｜风格沉淀为 Skill（核心）

**新增** `internal/service/video_style_skill_service.py`（单一权威）：

```python
class VideoStyleSkillService:
    def upsert_from_profile(self, *, account_id, profile, source_link, owner_name) -> dict:
        """把风格画像转成用户私有 prompt-only Skill（幂等 upsert）。

        - source_key = f"style__{slug}"（slug 由账号名/链接推导，同账号重复学一次即更新）
        - executor_type = "prompt"
        - owner_account_id = account_id（私有）
        - fingerprint.capabilities = 中英双语触发词
        - bundle.readme = render_style_guide(profile)  # 应用指南（见下）
        """
```

**`render_style_guide(profile)`**：把指标 + 转写摘要渲染成**可直接照做**的指南：

```markdown
# 「@钰安」的小红书短视频风格

## 什么时候用
用户说「按钰安风格」「做成我账号那样」「小红书爆款感」时加载。

## 硬参数（直接套用，不要自行换算）
- 画幅 9:16（1080×1920）、30fps
- 每镜 2.8 秒（区间 2.2–3.4）
- 切点密度：每 10 秒 3.6 个
- 转场 0.35 秒（fade）、调色 fresh
- BGM -18dB + ducking、响度 -14 LUFS

## 结构模板
1. 前 3 秒：大标题 + 最强画面
2. 中段 3–4 个场景，每镜一句字幕（≤14 字）
3. 结尾 CTA

## 文案风格（从 N 条作品转写归纳）
- 平均句长 / 常用句式 / 情绪基调（有转写数据时填，无则注明「待补充」）

## 参考素材（document_id）
- ...

## 边界
- 不适用于口播、教程、带货等结构差异大的品类
```

**接线**：`video_style_learn` 成功产出画像后调用 `upsert_from_profile`，返回体带上
`style_skill: {source_key, skill_id, loader_tool: "skill_prompt__style__xxx"}`。

**导演规范改写**：把「每次去查风格画像库」改成
「先看技能目录有没有 `style__*` 类风格技能；有就 `skill_prompt__` 加载并按它做；
没有且用户给了对标链接 → 先 `video_style_learn`（它会在学完后自动生成技能）」。

### P1｜技能可见性

- 用户私有 skill 需要出现在该账号的工具池/技能目录里（`owner_account_id` 过滤已有，
  确认 `ToolCandidateCollector` 会收集 owner 匹配的 prompt-only 技能）。
- 技能目录里显示为「内容风格 · 钰安 小红书」这类可读标签。

## 四、验收（用真实账号 @钰安）

| 步骤 | 期望 |
| --- | --- |
| 1. 「学一下这个账号的风格 https://xhslink.com/o/rYJIKxPWeG」 | `video_style_learn` 在设备端分析 → 产出画像 → **自动生成 skill**（返回 `loader_tool`）；技能表出现 `style__*` 行，owner=当前账号 |
| 2. 查技能表 | `executor_type=prompt`、`fingerprint.capabilities` 含中英双语、`bundle.readme` 是应用指南（含硬参数块） |
| 3. 新会话「按钰安风格做一个 15 秒西湖视频草稿」 | 工具池**召回**该 skill → 模型调 `skill_prompt__style__*` → 按指南里的硬参数建草稿（每镜 ~2.8s、fresh 调色、0.35s 转场）→ 不再重新 learn、不再查画像库 |
| 4. 二次创作（另一个主题） | 同样一次加载即用，证明「沉淀」生效 |

## 五、不做

- 不新建「风格服务」的第二套存储：风格仍以 skill 为唯一沉淀形态，画像文档保留作为
  原始测量数据（可追溯，不参与创作链路的每次读取）。
- 不让 skill 正文塞原始 JSON：正文必须是**人/模型可读的应用指南**，指标数字已换算好。
- 不自动为所有历史画像批量生成 skill：只对「用户主动学过」的账号生成（避免污染技能列表）。
