# API 契约（全量 OpenAPI，自动生成）

> **单一事实源**：代码是唯一权威；本目录下的生成物由 `api/internal/lib/api_contract/` 静态扫描
> `api/app/http/*_routes.py` 与 `api/internal/schema/*.py` 得到。**禁止手改生成物**。
> 更新时机：任何新增/删除/重命名路由、修改请求参数或响应结构、修改前端 API 调用之后。

## 一、产物

| 文件 | 用途 | 是否手写 |
|---|---|---|
| `openapi.yaml` | 全量 OpenAPI 3.0.3（790 条操作 / 677 唯一路径 / 381 个 schema，2026-11-24 快照） | 生成，禁止手改 |
| `ROUTES.md` | 模块索引：路由数、鉴权分布、分模块页链接 | 生成，禁止手改 |
| `routes/<module>.md` | 按路由文件拆分的紧凑清单，供人和模型按需读取 | 生成，禁止手改 |
| `README.md` | 本文（口径、命令、边界） | 手写 |
| `commerce-distribution-api.md` 等 7 篇 | 既有专题说明文档 | 手写，保持原定位 |
| `ui/src/shared/models/generated/api-contract.ts` | 前端 TS 契约类型（`ApiRoute` / schema 接口 / `ApiResponseMap`） | 生成，禁止手改 |

为什么拆 `routes/<module>.md`：全量 YAML 约 1.3MB，不适合模型整读；分模块页让模型只读相关模块，
`ROUTES.md` 仅作索引。

## 二、命令

```bash
# 从源码重新生成全部产物（仓库根目录）
python api/scripts/api_contract.py generate

# 校验：生成物是否过期、路由文件是否注册、是否有重复路由、前端调用是否指向真实路由
python api/scripts/api_contract.py check

# 告警也视为失败（CI 可用）
python api/scripts/api_contract.py check --strict

# 前端目录下也可直接生成
cd ui && npm run api:contract
```

守卫同时挂在 pytest：`api/test/scripts/test_api_contract.py`。

## 三、扫描口径与精度约定

### 3.1 路由与参数

- 路由来源只有一种：`api/app/http/*.py` 的 `@quart_app.<verb>("<path>")`。**新路由必须用这种写法**，
  其他注册形式扫描不到。
- path 参数：`<uuid:x>` → `{x}`（string/uuid）、`<int:x>` → integer、`<string:x>` / 其它 → string。
- query/body/form/file 参数名来自代码实际读取：`request.args.get("x")`、`payload.get("x")`、
  `request.form.get("x")`、`request.files.get("x")`、`_int_arg("x", d)`，以及 handler 内
  `_int_param("x", d)` 一类「按参数名读取」的局部 helper。
- 参数类型只在能确定时给出；确定不了就标 `x-type: unknown`。
- **必填性**：只有 path 参数与 WTForms `DataRequired` 标 `required: true`；其余一律
  `x-required: "unknown"`，**不猜**。Markdown 里 `!` 表示明确必填，无标记不代表可选。
- `payload.get(变量)`、`for k in payload`、`**payload` 等动态读取 → `x-params-incomplete: true`，
  并在 `check` 里给出 `PARAMS_INCOMPLETE` 告警（当前 8 条，均为真实动态参数，需人工补注解）。

### 3.2 鉴权

| `x-auth` | 判定方式 |
|---|---|
| `user` | handler 调用 `_resolve_account` / `_resolve_webapp_actor`（Authorization: Bearer 用户 JWT） |
| `admin` | handler 调用 `_resolve_admin_*`，**或路径命中 `/admin/*`**（由 `asgi_app._enforce_admin_rbac` 全局门禁统一校验） |
| `public` | 无解析器且不在 `/admin/*`；`/admin/auth/login` 等 `_ADMIN_PUBLIC_PATHS` 例外 |
| `a2a` | `/a2a*` 且无上述解析器 |

- 管理端权限点：handler 显式调用 `_resolve_admin_permission("code")` 时写入 `x-permission`；否则写
  `x-permission-source: global-rbac`，说明权限由 `app/http/support.py::_admin_route_permission`
  按路径映射统一校验（运行时权威，不在文档里重复一份路径→权限表）。

### 3.3 响应

- 成功响应统一 `{code, message, data}`。**业务错误同样返回 HTTP 200**（`code != success`），
  前端必须按 `code` 判断，不能只看 HTTP 状态码。
- `data` 结构：能解析到 marshmallow `Resp().dump(...)` → `$ref`；字面量 dict → 顶层键；
  `_ok_msg` / `_ok(None)` → `null`；否则 `x-response-incomplete: true`。
- SSE：检测到 `_sse_response(...)` 或 `text/event-stream` → `x-sse: true`，响应为 `text/event-stream`。

### 3.4 Schema

- 解析 `api/internal/schema/*.py` 与 `api/pkg/paginator/paginator.py` 的类定义，递归合并基类字段。
- marshmallow：`fields.String/Integer/Boolean/List/Nested/Dict/...`；`Method/Function` → 类型 unknown；
  含 `@pre_dump/@post_dump` → `x-schema-partial: true`（运行期可能补字段）。
- WTForms：字段类型、中文 label（description）、`DataRequired`、`Length(max)`、`NumberRange`、
  `OneOf` / `SelectField.choices`。
- **重名 schema 类**：唯一类名用 `ClassName`；重名时 components 键用 `<module>.<ClassName>`，
  前端 TS 接口名用 `<ClassName>_<module>`，避免静默覆盖。

## 四、守卫规则

### 硬失败（`check` 退出码 1）

| code | 含义 | 修复 |
|---|---|---|
| `SPEC_STALE` | 生成物与代码不一致（含缺失/多余模块页） | 重新 `generate` |
| `ROUTE_FILE_UNREGISTERED` | 路由文件存在但未在 `asgi_app.py` 注册（运行时 404 断链） | 补 import + `register_routes(quart_app)` |
| `DUPLICATE_ROUTE` | 同一 `METHOD + path` 注册两次（后者覆盖前者） | 合并或删除 |
| `UI_CALL_MISSING` | 前端可静态解析的调用在 spec 中找不到（路径拼错/接口已删） | 修前端或补后端 |

### 告警（`--strict` 时失败）

| code | 含义 |
|---|---|
| `PARAMS_INCOMPLETE` | handler 存在动态 payload 读取，参数清单不完整 |
| `UI_CALL_DYNAMIC` | 前端 URL 为纯变量/由调用方传入，无法静态校验 |
| `ADMIN_ROUTE_NO_AUTH` | `/admin/*` 未命中任何管理端鉴权（理论上仅公开路径例外） |
| `SCHEMA_PARSE_ERROR` | schema 文件解析失败 |

`api/scripts/api_contract_allowlist.yaml` 只允许登记 `UI_CALL_DYNAMIC` 等告警，**不允许登记硬失败**；
每项必须写 `reason`。当前登记的是「URL 由调用方传入」的通用请求/SSE 封装。

## 五、开发环境端点

| 端点 | 说明 |
|---|---|
| `GET /openapi.json` | 运行时即时生成（进程内缓存），`Cache-Control: no-store` |
| `GET /api-docs` | Swagger UI；经 nginx 访问为 `/api/api-docs` |
| `GET /admin/openapi/contract` | 管理端全量契约（`openapi:read`，标准 `{code,message,data}` 信封，`data` 为 spec），生产可用；管理后台「OpenAPI → 接口契约」页（`/admin/openapi/contract`）用它做检索/详情/下载 |

- **生产默认关闭**：仅 `DEV_RELOAD` 为真，或 `APP_DEBUG` 未设置/为真时开放；两者都为假返回 404。
  生产 compose 已显式 `APP_DEBUG: '0'`。
- Swagger UI 使用 CDN；离线环境直接读 `/openapi.json` 或 `docs/api/routes/`。
- 运行时端点自身也出现在 spec 中（`/openapi.json`、`/api-docs`），属正常。

## 六、前端 TS 类型

```ts
import type {
  ApiEnvelope,
  ApiResponseMap,
  ApiRoute,
} from '@/shared/models/generated/api-contract'

// 路径字面量类型：写错路径在编译期报错
const route: ApiRoute = 'GET /apps'

// 已知响应 data 结构
type AppPage = ApiResponseMap['GET /apps']
```

- 生成物在 `ui/src` 下，自动纳入 `vue-tsc --build` 类型检查。
- 未知类型统一 `unknown`，不生成 `any`。
- `Req` / WTForms 请求结构的字段在非必填时标 `?`；响应结构不标可选（dump 默认输出全字段），
  含 `@pre_dump/@post_dump` 的类以 `x-schema-partial` 提示可能补字段。

## 七、已知边界

- **不覆盖 Socket.IO / WebSocket 事件**（后续如需另做 AsyncAPI）。
- 前端通过工厂函数拼出的 URL（如 `createChatQueueApi(base)`）、纯变量 URL 无法静态校验，
  走 `UI_CALL_DYNAMIC` 告警 + allowlist；**不要**用放宽匹配的方式掩盖。
- 动态 payload 的 8 个端点参数清单不完整，已在 `check` 中持续告警；补注解前不做猜测。
- OpenAPI 是静态契约，不替代 service 层业务规则（配额、权限、计费口径等），后者看对应模块文档与代码。

## 八、新增/修改路由的流程

1. 在 `api/app/http/*_routes.py` 用 `@quart_app.<verb>("<path>")` 写路由，并在 `asgi_app.py` 注册。
2. 前端调用前先查 `docs/api/routes/` 或 `/openapi.json`，不要凭记忆猜路径/参数名。
3. 运行 `python api/scripts/api_contract.py generate`。
4. 运行 `python api/scripts/api_contract.py check`，确保 0 硬失败。
5. 提交时同时带上生成物（否则 CI 的 `SPEC_STALE` 会拦截）。

## 九、新接口为什么会被自动记录

契约不是"记得去写文档"，而是从源码推导：

1. **自动发现**：扫描器只认 `@quart_app.<verb>("<path>")`，新路由写在任何 `*_routes.py` 里都会被
   抓到；请求参数从 `payload.get(...)` / `request.args.get(...)` / `_int_arg(...)` 等实际读取点提取；
   响应从 `Resp().dump(...)` 或字面量 dict 提取。**不需要也不允许**再维护一份手写接口清单。
2. **本地守卫**：`api/test/scripts/test_api_contract.py` 在 pytest 里比对生成物；漏跑 `generate`
   会以 `SPEC_STALE` 失败。另有 `ROUTE_FILE_UNREGISTERED`（写了路由文件没注册）、
   `DUPLICATE_ROUTE`、`UI_CALL_MISSING` 三类硬失败。
3. **CI 强制**：`.github/workflows/api-contract.yml` 在 PR 与 `main` push 时运行
   `python api/scripts/api_contract.py check`；生成物过期/断链会直接红，不能合并。
4. **运行时自然生效**：`/openapi.json` 与管理后台「接口契约」页每次都从当前源码生成（进程启动后缓存），
   部署新版本即自动包含新接口，不依赖 docs 是否已提交。
5. **前端类型**：同一份 IR 生成 `api-contract.ts`，`ApiRoute` 是全部路由的字面量联合——前端写错路径
   在编译期就报错。

仍然需要人工处理的只有两类（且会被告警，不会被静默忽略）：
- 新的路由注册形式（非 `@quart_app.<verb>`）→ 必须扩展扫描器，不得手写补丁；
- 动态 payload / 纯变量前端 URL → `PARAMS_INCOMPLETE` / `UI_CALL_DYNAMIC` 告警，按 allowlist 登记原因。
