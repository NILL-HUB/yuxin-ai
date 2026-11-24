# 全量 API 契约（OpenAPI）与防漂移闭环实施计划

> 状态：**已落地（2026-11-24）**。实测：788 条操作 / 675 唯一路径 / 381 个 schema / 24 条 SSE；
> 四类硬守卫（SPEC_STALE / ROUTE_FILE_UNREGISTERED / DUPLICATE_ROUTE / UI_CALL_MISSING）全部生效，
> 8 条 PARAMS_INCOMPLETE 告警为真实动态参数；dev `/openapi.json` + `/api-docs`、前端 TS 类型、
> 死接线审计收编均已完成。入口：`python api/scripts/api_contract.py generate|check`。
> 落地后 `docs/api/openapi.yaml` + `docs/api/routes/` 成为 API 契约的机器可读事实源；**代码是唯一权威，生成物禁止手改**。
> 解决的问题：模型开发时猜错接口（路径/方法/参数名）与留下断链（路由文件未注册、前端调用不存在的路径）。

## 一、现状实测（2026-11-24）

| 项 | 实测值 | 来源 |
|---|---|---|
| 后端路由 | **763 个**（POST 387 / GET 330 / DELETE 32 / PATCH 20 / PUT 17） | `api/app/http/*_routes*.py` |
| 唯一路径 | 652 条 | 同上 |
| 路由文件 | 35 个，全部通过 `register_routes(quart_app)` 注册 | `api/app/http/asgi_app.py` |
| 注册形式 | 100% `@quart_app.get/post/put/patch/delete("<path>")`；无 `add_url_rule`、无 `@quart_app.route` | 全仓 grep |
| 请求参数 | `payload.get("x")` 530 处、`request.args.get("x")` 245 处、`_field(...)` 141 处、`_int_arg(...)` 10 处；WTForms `XXXReq()` 仅 4 处 | 同上 |
| 响应 | `_ok(...)` 459 处、`_json_resp(...)` 340 处、`_ok_msg(...)` 50 处；marshmallow `Resp().dump()` 108 处 | 同上 |
| Schema | 63 个文件、258 处 import；**3 个类名跨文件重名**（`AdminUserResp` / `BatchOperationResp` / `RedeemCodeResp`） | `api/internal/schema/*.py` |
| 鉴权 | 用户 JWT：`_resolve_account` 89 处；管理端：`_resolve_admin_operator` 185、`_resolve_admin_permission` 59、`_resolve_admin_account` 4、`_resolve_admin_ai_account` 4；均为 `Authorization: Bearer` | `api/app/http/support.py` |
| 前端调用 | **172 处** `request.*`；其中 108 处字面量路径、96 处模板字符串（可归一匹配）；`request(url)` 等纯变量调用 8 处 | `ui/src/**/*.{ts,vue}` |
| 现有 API 文档 | `docs/api/` 仅 7 篇手写专题文档，覆盖不到 1% 路由 | `docs/api/` |
| OpenAPI | 全仓无任何 OpenAPI/Swagger 产物 | 全仓 grep |

**结论**：靠人和模型逐个读 35 个路由文件必然漂移；只补一份静态文档，路由一改就会立刻过期。必须同时交付**自动生成**与**机器守卫**。

## 二、目标与非目标

### 目标

1. 生成全量 OpenAPI 3.0.3：763 路由的 path/method/鉴权/路径参数/query/body 参数名/响应 schema/SSE/源码模块。
2. 生成面向人读与模型 grep 的分模块路由索引（避免一次读 35 个源码文件）。
3. 四类**硬失败**守卫 + 三类**告警**，挂进 pytest，提交即拦截。
4. dev 环境暴露 `/openapi.json` 与 Swagger UI，生产默认关闭。
5. 生成前端 TS 契约类型，纳入 `vue-tsc` 类型检查。

### 非目标

- 不把 763 个路由迁移到 FastAPI / Flask-Smorest（改造成本远大于收益）。
- 不覆盖 Socket.IO / WebSocket 事件（后续可另做 AsyncAPI）。
- 不臆造代码里无法确定的字段类型与必填性；无法确定时明确标 `unknown`，**精度优先于覆盖率**。
- 不手写全量接口文档；现有 7 篇专题文档保持手写定位。

## 三、总体架构（单一权威）

```text
                     ┌──────────────────────────────────────────┐
                     │ api/internal/lib/api_contract/           │
                     │  （纯静态扫描：不启服务、不连库）         │
                     │                                          │
  api/app/http/*.py ─┤  route_scanner.py  ─┐                    │
  api/internal/      │  schema_scanner.py ─┤→ ir.py（中间表示）  │
  schema/*.py       ─┤  path_matcher.py   ─┘        │            │
                     │                              ├→ openapi_builder.py  → docs/api/openapi.yaml
                     │                              ├→ markdown_builder.py → docs/api/ROUTES.md
                     │                              │                        docs/api/routes/<module>.md
                     │                              └→ ts_builder.py       → ui/src/shared/models/generated/api-contract.ts
                     │  checks.py（守卫：生成物同步 / 未注册 / 重复 / 前端调用断链）
                     └──────────────────────────────────────────┘
                                    ↑                    ↑
                 api/scripts/api_contract.py      api/app/http/openapi_routes.py（dev-only）
                 （generate / check CLI）          /openapi.json + /api-docs
```

**单一权威约定**：

- 路由与 schema 的扫描逻辑只存在于 `api/internal/lib/api_contract/`。
- `api/scripts/audit_dead_wiring.py` 的 `scan_admin_routes()` 改为复用该内核，删除原有独立正则，避免第二套路由扫描。
- 运行时 `/openapi.json`、CLI、pytest 守卫、死接线审计全部调用同一内核。

## 四、扫描与生成规则（精度优先）

### 4.1 路由扫描

以 `api/app/http/*.py` 中实际出现的 `@quart_app.<verb>("<path>")` 为唯一来源（实测无其他注册形式）。每个 handler 提取：

| 字段 | 提取方式 |
|---|---|
| method / path | 装饰器字面量；非字面量 → `x-unresolved: true` 告警 |
| handler / 模块 | `FunctionDef.name` / 文件相对路径（**不记录行号**，避免无关改动导致守卫噪声） |
| 鉴权 | 函数体内调用：`_resolve_admin_permission("code")` → admin + 权限点；`_resolve_admin_operator/_resolve_admin_account/_resolve_admin_ai_account` → admin；`_resolve_account/_resolve_webapp_actor` → user；`/a2a*` 且无解析器 → a2a；其余 → public |
| 路径参数 | `<uuid:x>` / `<string:x>` / `<int:x>` / `<path:x>` → `{x}` + 类型/format |
| query 参数 | `request.args.get/getlist("k")`、`_int_arg("k", d)`、`_field(request.args.get("k"))` |
| body 参数 | `payload = await request.get_json(...)` 后的 `payload.get("k")` / `payload["k"]`；直接 `(await request.get_json()).get("k")` |
| form / file | `request.form.get/getlist("k")`、`request.files.get/getlist("k")` |
| 请求模型 | `XXXReq()`（WTForms）→ 解析 schema 字段；仅 4 处，按需覆盖 |
| 响应 | `_ok(Schema().dump(...))` / `resp = Schema()` → `$ref`；`_ok({...})` → 字面量键；`_ok_msg(...)` → data=null；`_json_resp` 视为错误/特殊响应，不当作成功契约 |
| SSE | `_sse_response(...)` 或 `text/event-stream` → `x-sse: true`，响应为 `text/event-stream`，无 JSON schema |
| 动态盲区 | `payload.get(<非字面量>)`、`payload.keys()`、`for k in payload`、`**payload`、`dict(payload)` → `x-params-incomplete: true` 并在 check 中列为告警 |

### 4.2 参数类型推断表

| 代码形态 | OpenAPI 类型 | 标注 |
|---|---|---|
| `payload.get("k", "x")` / `""` | string | `x-inferred-type: true` |
| `payload.get("k", 0)` / `_int_arg(...)` / `int(...)` | integer | 同上 |
| `payload.get("k", 0.0)` / `float(...)` | number | 同上 |
| `payload.get("k", False)` / `bool(...)` | boolean | 同上 |
| `payload.get("k", [])` | array（items 未知） | 同上 |
| `payload.get("k", {})` | object（additionalProperties） | 同上 |
| `payload.get("k")` 无默认值 | 空 schema | `x-type: unknown` |
| 无法解析 | 空 schema | `x-type: unknown` |

**必填性**：只有路径参数与 WTForms `DataRequired` 标 `required: true`；其余不标 required，并加 `x-required: "unknown"`，不猜测。

### 4.3 Schema 解析

- 解析 `api/internal/schema/*.py` 与 `api/pkg/paginator/*.py` 的类定义（AST），递归合并基类字段。
- marshmallow：`fields.Str/String/Integer/Float/Decimal/Boolean/UUID/DateTime/Date/List/Nested/Dict/Raw/Method/Function`；`Method/Function` → 类型未知但字段名保留；`@pre_dump/@post_dump` → `x-schema-partial: true`。
- WTForms：`StringField/IntegerField/BooleanField/FloatField/DecimalField/SelectField/FileField/TextAreaField/DateTimeField`；第一个位置参数（中文 label）作为 `description`；`DataRequired` → required；`OneOf` / `SelectField.choices` → enum；`Length(max)` → maxLength；`NumberRange` → minimum/maximum。
- **重名类**（3 个）：唯一类名用 `ClassName`；重名时组件键用 `<module>.<ClassName>`，路由引用按 import 模块精确解析，并标 `x-ambiguous-schema: true`。
- 解析失败/跨文件找不到：`x-unresolved: true`，不阻塞生成。

### 4.4 响应信封

所有成功响应统一为 `{code, message, data}`（`pkg/response` 与 `support._json_resp` 一致）。OpenAPI 中定义：

- `ApiEnvelope`：`code: string`、`message: string`、`data: object`
- 已知 data schema 时用 `allOf: [ApiEnvelope, {properties: {data: $ref}}]`
- 业务错误（`_err` / `_json_resp(code!=success)`）返回 **HTTP 200**，在 spec description 与 `docs/api/README.md` 中显式说明，避免前端按 HTTP 状态码判断失败。

## 五、守卫规则（`api_contract.py check`）

### 硬失败（退出码 1）

| code | 判据 | 修复提示 |
|---|---|---|
| `SPEC_STALE` | `openapi.yaml` / `ROUTES.md` / `routes/*.md` / TS 与当前代码生成结果不一致 | 运行 `python api/scripts/api_contract.py generate` |
| `ROUTE_FILE_UNREGISTERED` | 含路由装饰器的文件未被 `asgi_app.py` 导入并调用 `register_routes` | 在 `asgi_app.py` 补 import + 调用 |
| `DUPLICATE_ROUTE` | 同一 `METHOD + path` 被注册两次（Quart 后者覆盖前者） | 删除/合并重复路由 |
| `UI_CALL_MISSING` | `ui/src` 中可静态解析的请求调用，在 spec 中找不到匹配的 method + path | 修前端路径或补后端路由 |

### 告警（`--strict` 时升级为失败）

| code | 判据 |
|---|---|
| `UI_CALL_DYNAMIC` | 请求 URL 为纯变量/无法静态解析；需在 `api/scripts/api_contract_allowlist.yaml` 登记原因 |
| `ADMIN_ROUTE_NO_AUTH` | `/admin/*` 路由未检测到任何 admin 解析器（可能是公开回调，需确认） |
| `PARAMS_INCOMPLETE` | handler 存在动态 payload 读取，参数清单不完整 |

`api/scripts/api_contract_allowlist.yaml` 只允许登记告警项，**不允许登记硬失败**；每项必须写 `reason`。

### 前端调用匹配

- 只扫描从 `@/shared/utils/request` 导入的 `get/post/put/patch/del/sseGet/ssePost/upload/request`，避免把 `Map.get` / `Object.get` 误判为 HTTP。
- 支持 `'/path'`、`` `/path/${id}/x` ``（`${...}` 归一为 `{param}`）、`'/path/' + id`（归一为 `/path/{param}`）。
- 忽略非 `/` 开头、`http(s)://`、注释与测试文件（`__tests__`、`*.spec.ts`）。
- path 参数段按 `[^/]+` 匹配；method 必须一致（`ssePost`/`upload` 默认 POST，`request` 读取字面量 `method`）。

## 六、运行时端点（dev-only）

新增 `api/app/http/openapi_routes.py`，并在 `asgi_app.py` 注册（同时会被本计划的路由守卫校验）：

| 端点 | 行为 |
|---|---|
| `GET /openapi.json` | 调 `internal.lib.api_contract.build_spec()` 生成并返回（进程内缓存）；`Cache-Control: no-store` |
| `GET /api-docs` | 返回 Swagger UI HTML，`url: 'openapi.json'`（相对路径，兼容直连与 nginx `/api` 前缀） |

**开关**：`DEV_RELOAD` 为真，或 `APP_DEBUG` 未设置/为真时开启；两者都为假时返回 404。
依据：`docker/docker-compose.yaml` 生产套件显式 `APP_DEBUG: '0'`；`docker/api-dev.*` 设置 `DEV_RELOAD=1`。
Swagger UI 使用 CDN；离线环境回落为直接访问 `/openapi.json` 或 `docs/api/routes/`，在 `docs/api/README.md` 说明。

## 七、前端 TS 类型

生成 `ui/src/shared/models/generated/api-contract.ts`（文件头标注 AUTO-GENERATED）：

- `export type ApiRoute = 'GET /admin/apps' | ...`（全部 763 条，类型安全的路径引用）
- `export interface ApiEnvelope<T = unknown> { code: string; message: string; data: T }`
- 全部 schema 组件 → `export interface Xxx { ... }`（字段类型来自 AST；未知用 `unknown`；不生成 `any`）
- `export interface ApiResponseMap { 'GET /admin/apps': AdminAppPageResp; ... }`（仅已解析 data schema 的路由）
- 枚举字段 → 字面量联合类型

接入：

- `ui/package.json` 新增 `"api:contract": "python ../api/scripts/api_contract.py generate"`。
- 生成文件位于 `src` 下，自动纳入 `npm run type-check`（`vue-tsc --build`）。
- TS 与 spec 同一中间表示产出，不反向解析 YAML；`check` 同时校验其同步性。

## 八、与既有资产的关系

| 资产 | 处置 |
|---|---|
| `api/scripts/audit_dead_wiring.py` 的 `scan_admin_routes()` | 改为复用 `api_contract` 的路由扫描与路径匹配，删除其独立正则；输出结构保持不变 |
| 现有 7 篇 `docs/api/*.md` | 保持手写专题文档，不改写、不迁入生成物 |
| `api/internal/router/router.py`（旧 Flask 路由） | 已删除，仅注释残留；本计划不依赖 |
| `docs/api/openapi.yaml` | 新增，生成物，禁止手改 |

## 九、分阶段任务（TDD，每个阶段独立提交）

### 阶段 0：基线快照（不提交）

- 记录 `git status`、763 路由数、`audit_dead_wiring.py --json` 输出，供阶段 6 对比。

### 阶段 1：静态扫描内核

- 新增 `api/internal/lib/api_contract/`：`ir.py`、`route_scanner.py`、`schema_scanner.py`、`path_matcher.py`、`__init__.py`。
- 先写单测（fixture 源码字符串，不读仓库文件）：
  - 路由装饰器/鉴权/query/body/form/SSE/响应 schema 提取
  - schema 字段类型、必填、枚举、基类合并、重名消歧
  - 路径模板归一与匹配（`${id}`、`<uuid:id>`、`{id}`）
- 提交：`feat(api-contract): 新增路由与 schema 静态扫描内核`

### 阶段 2：生成物与 CLI

- 新增 `openapi_builder.py`、`markdown_builder.py`、CLI `api/scripts/api_contract.py`（`generate`）。
- 产出：
  - `docs/api/openapi.yaml`
  - `docs/api/ROUTES.md`（索引：模块、路由数、鉴权统计、链接）
  - `docs/api/routes/<module>.md`（35 个分模块页）
- 新增手写 `docs/api/README.md`（生成命令、推断口径、未知标注、禁止手改）。
- 提交：`feat(api-contract): 生成全量 OpenAPI 与分模块路由索引`

### 阶段 3：防漂移守卫

- 新增 `checks.py`、CLI `check`、`api_contract_allowlist.yaml`。
- 新增测试：
  - `api/test/internal/lib/test_api_contract_scan.py`（单元）
  - `api/test/scripts/test_api_contract.py`（同步/未注册/重复/前端断链）
- 变异验证：临时改路由路径、注释注册调用，确认对应守卫变红后还原。
- 提交：`test(api-contract): 增加契约防漂移守卫与前端调用校验`

### 阶段 4：dev 运行时端点

- 新增 `api/app/http/openapi_routes.py`，在 `asgi_app.py` 注册。
- 测试：门控开/关两种环境变量下 200/404；`/openapi.json` paths 数 ≥ 765。
- 提交：`feat(api-contract): dev 环境暴露 OpenAPI 与 Swagger UI`

### 阶段 5：前端 TS 类型

- 新增 `ts_builder.py`，生成 `ui/src/shared/models/generated/api-contract.ts`。
- `ui/package.json` 增加 `api:contract` 脚本。
- 运行 `npm run type-check` 验证。
- 提交：`feat(api-contract): 生成前端 TS 契约类型`

### 阶段 6：收编死接线审计

- `audit_dead_wiring.scan_admin_routes()` 改用统一内核。
- 对比阶段 0 输出：findings 集合应一致（允许顺序变化）；有差异需逐条解释。
- 提交：`refactor(audit): 死接线审计复用统一路由扫描`

### 阶段 7：规则与导航同步

- 项目 `AGENTS.md` 新增「API 契约（单一事实源）」强制规则：
  - 新增/修改/删除路由、schema、前端 API 调用后必须 `generate`；
  - 开发前先查 `docs/api/routes/` 或 `/openapi.json`；
  - `check` 必须 0 硬失败；
  - 生成物禁止手改；扫描器禁止复制第二套。
- `docs/README.md` 登记 `docs/api/README.md`（全量契约入口）。
- `docs/api/README.md` 补运行开关、离线说明、allowlist 政策。
- 提交：`docs(agents): 登记 API 契约单一事实源与防漂移规则`

## 十、验收清单（逐条可执行）

1. `python api/scripts/api_contract.py generate` 成功，三处产物生成且无未解析异常。
2. `python api/scripts/api_contract.py check` 退出码 0，硬失败 0；告警清单均有 allowlist 原因或可解释。
3. `cd api && python -m pytest test/internal/lib/test_api_contract_scan.py test/scripts/test_api_contract.py -q` 全绿。
4. 变异 1：临时把某路由 path 改一个字符但不 generate → `check` 报 `SPEC_STALE`；若前端调用该路径同时报 `UI_CALL_MISSING`；还原后重新全绿。
5. 变异 2：临时注释 `asgi_app.py` 中一个 `_register_*` 调用 → `check` 报 `ROUTE_FILE_UNREGISTERED`；还原。
6. dev 运行时：`curl -s http://127.0.0.1:5001/openapi.json` 返回 JSON，`len(paths) ≥ 765`；`curl -s http://127.0.0.1:5001/api-docs` 返回 HTML。
7. 生产门控：`APP_DEBUG=0 DEV_RELOAD=0` 启动（或单测模拟）时两端点 404。
8. `cd ui && npm run type-check` 通过。
9. `python api/scripts/audit_dead_wiring.py --json` 输出与阶段 0 对比无意外变化。
10. 文档齐全：`AGENTS.md` 规则、`docs/README.md` 导航、`docs/api/README.md` 说明三处同步完成。

## 十一、风险与边界

| 风险 | 处置 |
|---|---|
| 静态扫描无法覆盖动态 payload 键 | `x-params-incomplete` + `PARAMS_INCOMPLETE` 告警，不伪装完整；后续按模块补注解 |
| 3 个 schema 类名重名 | 组件键用 `module.Class` 消歧，引用按 import 精确定位 |
| Swagger UI 依赖 CDN，离线不可用 | 文档说明回落方式：直接读 `/openapi.json` 或 `docs/api/routes/` |
| UI 纯变量 URL 调用（8 处量级） | 报告为 `UI_CALL_DYNAMIC`，在 allowlist 写原因，后续可改为可静态解析的模板字符串 |
| 生成物体量大（openapi.yaml 预计 1–2MB） | 分模块 `routes/*.md` 保证模型只读相关模块；YAML 仅作为工具/校验输入 |
| 业务错误返回 HTTP 200 | 在 README 与 spec description 显式标注，避免前端误判 |
| 未来出现新的路由注册形式 | 守卫会漏扫；在 `AGENTS.md` 明确新路由必须用 `@quart_app.<verb>`，并在扫描器 `x-unresolved` 告警中暴露 |

## 十二、文档同步（架构规则要求）

| 文档 | 更新 |
|---|---|
| `docs/api/README.md` | 新增：契约入口、生成/检查命令、推断与未知口径、dev 端点、allowlist 政策 |
| `docs/api/openapi.yaml`、`docs/api/ROUTES.md`、`docs/api/routes/*.md` | 生成物，纳入 `docs/api/README.md` 说明，不逐条登记 `docs/README.md` |
| `docs/README.md` | 在「接口与规范」登记 `docs/api/README.md`（全量 API 契约入口） |
| 项目 `AGENTS.md` | 新增「API 契约（单一事实源）」强制规则与收尾自检项 |
| `docs/prd/architecture-design.md` | 不新增章节；本能力属 API 契约工程化，按映射表归 `docs/api/` |
