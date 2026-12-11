# account_auth_routes 路由

> 由 `api/scripts/api_contract.py` 从源码静态扫描生成，**禁止手改**。
> 重新生成：`python api/scripts/api_contract.py generate`；校验：`python api/scripts/api_contract.py check`。
>
> 参数写法：`loc(name:type!, ...)`；`!` 表示代码中明确必填，**无标记不代表可选**（可能无法从代码确定）。
> 响应：`SchemaName` / `{key1, key2}` / `null` / `unknown`。
> 完整定义（含类型、枚举、nullable）以 `docs/api/openapi.yaml` 为准。

- 源码：`app/http/account_auth_routes.py`
- 路由数：54
- 鉴权分布：user 38、public 16

| Method | Path | 鉴权 | 参数 | 响应 | 摘要 |
|---|---|---|---|---|---|
| GET | `/account` | user | — | GetCurrentUserResp | async 获取当前账号信息 |
| GET | `/account/ai-watermark` | user | — | {enabled} | 查询「生成内容带 AI 水印」开关（默认关闭） |
| POST | `/account/ai-watermark` | user | body(enabled:?) | {enabled} | 开关「生成内容带 AI 水印」 |
| POST | `/account/avatar` | user | body(avatar:?) | null | async 更新账号头像（avatar 为空串表示清空头像） |
| POST | `/account/email` | user | body(email:?, code:?, current_password:?) | null | async 更新绑定邮箱 |
| POST | `/account/email/send-code` | user | body(email:?) | null | async 发送换绑邮箱验证码 |
| GET | `/account/login-history` | user | query(current_page:int, page_size:int, status:?, search:?) | GetAccountLoginHistoryResp | async 获取账号登录历史 |
| POST | `/account/name` | user | body(name:?) | null | async 更新账号名称 |
| POST | `/account/oauth/{provider_name}/unbind` | user | path(provider_name:str!) | null | async 解绑第三方登录 |
| POST | `/account/password` | user | body(current_password:?, new_password:?) | null | async 更新账号密码 |
| GET | `/account/privacy` | user | — | unknown | 查询隐私密码状态（不返回哈希） |
| POST | `/account/privacy/change` | user | body(current_pin:?, new_pin:?) | unknown | 修改隐私密码 |
| POST | `/account/privacy/disable` | user | body(pin:?) | unknown | 关闭隐私密码（需验证当前密码） |
| POST | `/account/privacy/reset` | user | body(code:?, new_pin:?) | unknown | 用邮箱验证码重置隐私密码（忘记密码的唯一自助通道） |
| POST | `/account/privacy/reset/send-code` | user | — | null | 向当前绑定邮箱发送隐私密码重置验证码 |
| POST | `/account/privacy/setup` | user | body(pin:?, current_pin:?) | unknown | 首次设置或修改隐私密码 |
| POST | `/account/privacy/verify` | user | body(pin:?, scope:?) | {enabled, expires_at, scope, token} | 验证隐私密码并签发短期解锁令牌 |
| POST | `/account/security/bind-phone` | user | body(code:?, phone:?) | null | async 绑定手机号 |
| POST | `/account/security/send-bind-phone-code` | user | body(phone:?) | null | async 发送绑定手机号验证码 |
| POST | `/account/security/send-verify-email-code` | user | — | null | async 发送邮箱验证码 |
| POST | `/account/security/unbind-phone` | user | body(code:?) | null | async 解绑手机号 |
| POST | `/account/security/verify-email` | user | body(code:?) | null | async 验证邮箱 |
| GET | `/account/sessions` | user | — | GetAccountSessionsResp | async 获取账号登录会话列表 |
| POST | `/account/sessions/revoke-others` | user | — | null | async 撤销其他登录会话 |
| POST | `/account/sessions/{session_id}/revoke` | user | path(session_id:str!) | null | async 撤销指定登录会话 |
| POST | `/account/sms-notify` | user | body(enabled:?) | {sms_notify_enabled} | 更新短信通知开关（审批页：默认开启，可关闭；手机 APP 审批页复用同一接口） |
| POST | `/account/theme` | user | body(theme:?) | {theme} | 更新账号主题（跨设备跟随） |
| POST | `/account/user-no` | user | body(user_no:?) | {user_no, user_no_next_change_at} | async 修改用户ID（仅数字、6~32 位、首位非 0、全局唯一、自然月限一次） |
| DELETE | `/account/voiceprint` | user | — | unknown | 删除声纹（幂等） |
| GET | `/account/voiceprint` | user | — | unknown | 查询声纹录入状态（不含向量本身） |
| PUT | `/account/voiceprint` | user | body(dimension:?, sample_count:?, embedding:?, model_name:?) | unknown | 保存/覆盖声纹向量（由桌面端本机提取后上传，不接收原始录音） |
| GET | `/account/voiceprint/vector` | user | — | unknown | 下发声纹向量（base64 float32 字节），供桌面端缓存后本机比对 |
| POST | `/auth/email-code-login` | public | body(code:?, email:?) | PasswordLoginResp | async 邮箱验证码登录 |
| POST | `/auth/login-challenge/resend` | public | body(challenge_id:?, channel:?) | unknown | async 重发异常登录的二次验证码 |
| POST | `/auth/login-challenge/verify` | public | body(challenge_id:?, code:?, channel:?) | PasswordLoginResp | async 完成异常登录的二次验证码校验 |
| GET | `/auth/login-methods` | public | — | unknown | 获取当前启用的登录方式开关 |
| POST | `/auth/logout` | user | — | null | async 退出登录 |
| POST | `/auth/password-login` | public | body(password:?, identifier:?, email:?) | PasswordLoginResp | async 账号密码登录 |
| POST | `/auth/phone-code-login` | public | body(code:?, phone:?) | PasswordLoginResp | async 手机号验证码登录 |
| POST | `/auth/register/direct` | public | body(password:?, username:?, invite_code:?, phone:?, phone_code:?) | PasswordLoginResp | async 直接注册（无需邮箱验证码） |
| GET | `/auth/register/invite-info` | public | query(code:?) | InviteInfoResp | 校验邀请码有效性并返回注册必填状态（扫码/分享链接预填用） |
| POST | `/auth/register/phone-prepare` | public | body(phone:?) | null | async 手机号注册：发送注册验证码 |
| POST | `/auth/register/phone-verify` | public | body(code:?, password:?, phone:?, username:?, invite_code:?) | PasswordLoginResp | async 手机号注册：校验验证码并创建账号 |
| POST | `/auth/register/prepare` | public | body(password:?, email:?, username:?) | null | async 发送注册验证码 |
| POST | `/auth/register/verify` | public | body(password:?, code:?, email:?, invite_code:?, username:?, phone:?, phone_code:?) | PasswordLoginResp | async 校验注册验证码并创建账号 |
| POST | `/auth/reset-password` | public | body(code:?, new_password:?, email:?) | null | async 重置密码 |
| POST | `/auth/send-code` | public | body(scene:?, email:?, phone:?, challenge_id:?, channel:?) | null | async 统一验证码发送入口（邮箱/手机号通道） |
| POST | `/auth/send-reset-code` | public | body(email:?) | null | async 发送密码重置验证码 |
| POST | `/oauth/authorize/{provider_name}` | user | path(provider_name:str!); query(code:?); body(code:?, intent:?) | AuthorizeResp | async OAuth 授权回调 |
| GET | `/oauth/{provider_name}` | public | path(provider_name:str!) | {redirect_url} | async OAuth 授权入口（返回重定向地址） |
| POST | `/upload-files/audio` | user | — | {audio_url} | async 上传音频附件（对话记忆 ASR 转写用，≤20MB） |
| POST | `/upload-files/file` | user | — | UploadFileResp | async 上传文件/文档 |
| POST | `/upload-files/image` | user | — | {image_url} | async 上传图片 |
| POST | `/upload-files/video` | user | — | {video_url} | async 上传视频附件（对话记忆抽帧/抽音轨描述用，≤50MB） |
