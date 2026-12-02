# API约定

业务接口以 `/api/v1` 开头。下表路径省略此前缀。按默认演示端口启动后可在 [Swagger UI](http://127.0.0.1:8000/docs) 查看交互文档，或读取 [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)。本地启动方式和演示账号见 [README](../README.md)。

请求体使用 JSON，设置 `Content-Type: application/json`。受保护的接口使用 `Authorization: Bearer <access_token>` 请求头。访问令牌在登录后 12 小时内有效，退出登录会撤销当前令牌。前端把令牌保存在当前浏览器会话的 `sessionStorage`，调用时通过请求头发送。

## 已实现的接口

| 方法与路径 | 权限 | 主要输入 | 成功响应 |
|---|---|---|---|
| GET `/health` | 公开 | 无 | `status`、`demo_mode`、`ai_provider`、`email_provider` |
| GET `/competitions` | 公开 | 查询参数 `q`、`category`、`include_expired` | 已发布赛事对象数组 |
| GET `/competitions/{competition_id}` | 公开 | 整数赛事 ID | 赛事对象，含来源证据 |
| POST `/auth/login` | 公开 | `username`、`password` | `access_token`、`token_type: "bearer"`、`user` |
| POST `/auth/logout` | 登录用户 | 当前 Bearer 令牌 | `{"ok": true}` |
| GET `/me` | 登录用户 | 无 | 当前用户的 `id`、`username`、`role` |
| GET `/me/profile` | 登录用户 | 无 | 本人画像，含 `version` |
| PUT `/me/profile` | 登录用户 | 完整画像字段，见下文 | 已保存的本人画像，新 `version` |
| GET `/me/recommendations` | 登录用户 | 无 | `items`、`excluded_count`、`provider`、`rule_version` |
| GET `/me/subscriptions` | 登录用户 | 无 | 本人有效订阅数组，每项含 `id`、`lead_hours`、`competition` |
| POST `/me/subscriptions` | 登录用户 | `competition_id`、可选 `lead_hours` | `id`、`reminder_scheduled`、`channel: "in_app"` |
| DELETE `/me/subscriptions/{subscription_id}` | 订阅所有者 | 整数订阅 ID | `{"ok": true}`，取消订阅及待处理提醒 |
| GET `/me/notifications` | 登录用户 | 无 | 本人最多 100 条站内记录，按 ID 降序 |
| POST `/me/notifications/{notification_id}/read` | 通知所有者 | 整数通知 ID | `{"ok": true}`，将通知标为已读 |
| GET `/admin/sources` | 管理员 | 无 | 来源对象数组，含网络和准入状态 |
| GET `/admin/status` | 管理员 | 无 | 数据计数、待处理提醒、失败事件和外部服务状态 |
| POST `/admin/import-fixtures` | 管理员，演示模式 | 无 | `imported_or_updated`、`dataset: "synthetic_only"`、`network_requests: 0` |
| POST `/admin/run-cycle` | 管理员 | 无 | `due_jobs`、`claimed_events`、`recorded_notifications`、`sent_emails` |
| POST `/admin/demo-trigger` | 管理员，演示模式 | 无 | 提前处理一条待处理的合成赛事提醒，返回同 `/admin/run-cycle` |
| PATCH `/admin/competitions/{competition_id}/deadline` | 管理员，演示模式下的合成赛事 | 整数赛事 ID、`precision`、`reason`、相应时间字段 | 更新后的赛事对象，含新 `version` |
| GET `/admin/emails` | 管理员 | 可选整数 `limit`，默认 50 | 按创建时间降序的邮件投递记录数组 |
| POST `/admin/emails/{email_id}/retry` | 管理员 | 整数邮件记录 ID | `message`，确认记录已重新置为待处理 |

上表各业务接口成功时返回 HTTP 200。`/health` 成功时返回 `status: "ok"`、当前 `demo_mode`、`ai_provider: "rules"` 和 `email_provider: "disabled"`。`/auth/login` 的用户名长度为 1–60，密码长度为 1–128，返回的 `user` 结构与 `GET /me` 一致。

### 赛事浏览与时间

`GET /competitions` 仅列出审核状态为 `approved` 的记录，按赛事 ID 升序排列。`q` 最多 100 个字符，对标题和简介拼接结果做不区分大小写的子串匹配。`category` 最多 40 个字符，按分类精确匹配。这两个条件同时生效，可省略。`include_expired` 默认为 `false`，筛掉已截止或状态并非 `open` 的赛事。设为 `true` 可查询这些历史记录，仍受审核状态和其他查询条件限制。详情接口按 ID 读取已发布记录，已截止的已发布记录仍可读取。

赛事对象字段如下。`[]` 表示数组，`null` 表示值缺失。

| 字段 | 含义 |
|---|---|
| `id`、`title`、`organizer`、`category`、`summary`、`edition` | 赛事标识及基本展示信息 |
| `tags`、`skill_tags` | 兴趣或分类标签、技能标签，均为字符串数组 |
| `allowed_majors`、`allowed_levels`、`allowed_school`、`grade_min`、`grade_max` | 专业、培养层次、学校和年级限制；学校及年级上下限可为 `null` |
| `deadline_precision`、`deadline_at`、`deadline_date`、`deadline_kind`、`event_date` | 截止精度、时刻、日期、截止事项，以及另行记录的比赛日期 |
| `source_url`、`evidence` | 来源地址和按字段组织的证据对象；现有证据含 `quote`、`origin`，管理演练记录还可含 `value` |
| `status`、`review_status`、`version`、`is_demo` | 赛事状态、核验状态、版本及合成数据标记 |

- `deadline_precision: "datetime"` 读 `deadline_at`。精确时间以 UTC ISO 8601 表示，页面按北京时间展示。
- `deadline_precision: "date"` 读 `deadline_date`（`YYYY-MM-DD`）。北京时间的当日仍在有效日期内，次日才视为已过期。
- `deadline_precision: "unknown"` 保留时间未知状态。`event_date` 是比赛日期，独立于报名截止字段。
- `is_demo: true` 时页面持续标明合成演示，`source_url` 为展示用占位地址。

### 画像与推荐

两个画像接口使用登录身份确定所有者。`PUT /me/profile` 保存完整画像，未传字段使用默认值。每次成功保存都会增加 `version`。响应包含下列字段的保存值及 `version`。

| 字段 | 输入约束和默认值 |
|---|---|
| `major`、`school` | 字符串，各最多 100 个字符，默认空字符串 |
| `level` | `本科`、`专科`、`硕士`、`博士`，默认 `本科` |
| `grade` | 1–8 的整数或 `null`，默认 `null` |
| `skills`、`interests` | 字符串数组，各最多 30 项，单项最多 40 个字符，默认 `[]`；保存时去掉空项、首尾空格，转小写后去重 |
| `weekly_hours` | 0–100 的数值或 `null`，默认 `null` |
| `unavailable_dates` | 最多 366 个日期，使用 `YYYY-MM-DD`，默认 `[]` |

`GET /me/recommendations` 返回 `provider: "rules"` 和 `rule_version: "baseline-v1"`。`excluded_count` 统计因未获审核通过、已过期（含非开放状态）或已有明确资格冲突而排除的赛事数。`items` 中每条包含以下字段。

| 字段 | 含义 |
|---|---|
| `competition` | 当前赛事对象 |
| `score`、`dimensions` | 0–100 的排序分，以及 `skills`、`interests`、`major`、`time` 四个评分维度 |
| `qualification` | `待确认` 或 `未发现已知资格冲突`，与排序分分别展示 |
| `reasons`、`warnings` | 规则理由数组和提示字符串数组；单条理由含 `code`、`text`、`evidence_field`，证据字段可为 `null` |
| `profile_version`、`competition_version`、`explanation_provider` | 画像和赛事版本，当前解释来源为 `rules` |

排序先展示未发现已知资格冲突的候选，其次是待确认候选。组内按 `score` 降序，同分按赛事 ID 升序。`score` 用于比较匹配程度，报名资格以官方公告和审核结果为准。

### 订阅与站内通知

订阅请求示例。

```json
{"competition_id": 1, "lead_hours": 48}
```

`competition_id` 取赛事对象的 `id`。`lead_hours` 接受 1–720 的整数，省略时用 24。一位用户对同一赛事只有一条订阅记录。重复提交相同参数不会重复创建计划。修改提前量或重新启用已取消的订阅后，按当前设置重新计算。

POST 成功即已保存订阅。`reminder_scheduled` 表示有一条按当前设置匹配的提醒计划。仅在赛事有精确截止且「截止时刻减提前量」仍在未来时能安排计划。仅日期、未知时间或错过提前量的赛事可保存有效订阅，此时返回 `false`。通过 `GET /me/subscriptions` 查已保存的 `lead_hours`。

`GET /me/notifications` 的每项包含 `id`、`title`、`body`、`kind`、`channel`、`delivery_status`、`read`、`created_at`。当前 `kind` 包括订阅确认 `subscription`、变更 `change`、截止提醒 `deadline` 和处理时已截止 `expired`。`channel: "in_app"` 和 `delivery_status: "recorded"` 表明站内记录已保存，`read` 单独表示阅读状态。`created_at` 为 UTC ISO 8601 时刻。

### 来源管理与演练

- `/admin/sources` 每项含 `id`、`name`、`base_url`、`is_demo`、`network_enabled`、`policy_status`、`interval_seconds`。
- `/admin/status` 包含 `sources`、`notices`、`pending_reminders`（`pending` 与 `queued` 的数量）、`failed_events`、`outbound_crawling: "disabled"`、`email: "not_implemented"`、`ai: "rules_only"`。
- `/admin/import-fixtures` 从本地文件导入合成通知。`/admin/run-cycle` 执行本地到期扫描、站内消费和模拟邮件处理。`/admin/demo-trigger` 先调整一条待处理合成任务的触发时刻，再运行同一个本地周期。`sent_emails` 计数来自本地模拟适配器的成功返回。
- 来源列表的 `policy_status` 与 `network_enabled` 是数据库中的准入及启用状态。仓库的[来源登记表](sources/registry.csv)暂无 `allowed` 来源。[已实现的网络策略和适配器骨架](sources/network-policy.md)采用离线测试，站点字段解析和真实来源采集、核验、发布仍待接入。
- 截止变更接口要求 `reason` 为 5–500 个字符。`precision: "datetime"` 只传带时区的 `deadline_at`，如 `2027-01-15T18:00:00+08:00`。`precision: "date"` 只传 `deadline_date`。`precision: "unknown"` 两个字段均不提供，或均为 `null`。变更会增加赛事版本、更新截止证据、重新安排受影响的提醒，并写入审计记录。

### 管理员邮件记录

`GET /admin/emails` 每项包含 `id`、`user_id`、`idempotency_key`、`status`、`error_message`、`retry_count`、`created_at`、`updated_at`。时间由数据库日期直接生成 ISO 8601 字符串，SQLite 返回结果可能无时区后缀。当前状态包含 `pending`、`accepted`、`delivered`、`failed` 和 `unknown`。

符合邮箱条件的用户在处理提醒时可以生成邮件记录。本地周期每次最多处理 10 条待发送邮件，调用只输出模拟结果的适配器。`accepted` 是当前模拟处理的中间状态，`delivered` 及 `sent_emails` 反映模拟处理成功。`/health` 的 `email_provider: "disabled"` 与 `/admin/status` 的 `email: "not_implemented"` 仍是固定的外部服务状态字段。

`POST /admin/emails/{email_id}/retry` 目前可将 `failed` 或 `unknown` 记录重置为 `pending`，`retry_count` 归零，返回 `{"message": "已成功重置状态，Worker 将在下一个周期尝试发送"}`。此响应确认已重置。`unknown` 的服务商结果查询及重试保护属于后续正式投递需求。

## 错误响应

应用主动拒绝请求时，返回带字符串 `detail` 的 JSON，例如 `{"detail": "请先登录"}`。客户端可按状态码处理，提示文案取 `detail`。

| 状态 | 触发条件 | `detail` |
|---|---|---|
| 400 | 订阅时赛事不存在、未发布、关闭或已截止 | `赛事未发布或已截止` |
| 400 | 截止变更处于非演示模式，或目标为真实赛事 | `此入口只用于合成数据演练；真实赛事须由经核验的通知版本更新` |
| 400 | 非演示模式调用合成导入或提前触发 | `演示模式已关闭` |
| 400 | 提前触发时没有待处理的合成赛事提醒 | `请先用学生账号订阅一个截止时间精确的演示赛事` |
| 400 | 邮件记录状态不为 `failed` 或 `unknown` | `只能重试失败或结果未知的邮件` |
| 401 | 登录时账号或密码不匹配 | `用户名或密码错误` |
| 401 | 受保护接口未提交 Bearer 凭据 | `请先登录` |
| 401 | 令牌无效、过期或已撤销 | `登录已过期，请重新登录` |
| 401 | 令牌关联的用户不存在 | `账号不存在` |
| 403 | 非管理员调用管理接口 | `需要管理员权限` |
| 404 | 公开详情的赛事不存在或未发布 | `赛事不存在或尚未发布` |
| 404 | 管理员修改截止日期时赛事不存在 | `赛事不存在` |
| 404 | 订阅不存在或归属其他用户 | `订阅不存在` |
| 404 | 通知不存在或归属其他用户 | `通知不存在` |
| 404 | 管理员欲重试的邮件记录不存在 | `邮件记录不存在` |
| 422 | 路径、查询参数或请求体验证失败 | `detail` 是校验信息数组，每项含 `type`、`loc`、`msg`，可附 `input` 和 `ctx` |

例如 `lead_hours` 为 0 时，返回 HTTP 422，错误数组中的对应项形如：

```json
{
  "detail": [
    {
      "type": "greater_than_equal",
      "loc": ["body", "lead_hours"],
      "msg": "Input should be greater than or equal to 1",
      "input": 0,
      "ctx": {"ge": 1}
    }
  ]
}
```

## 正常调用示例

先按 [本地演示说明](../README.md) 启动应用，使用其中的学生演示账号密码。PowerShell 依次检查健康状态、登录、查询一项合成赛事、读取推荐并订阅。演示赛事已经过期时，公开查询会过滤该赛事，请选一项仍有效的精确截止赛事验证。

```powershell
$api = 'http://127.0.0.1:8000/api/v1'
Invoke-RestMethod -Uri "$api/health"

$credential = Get-Credential -UserName 'student' -Message '输入 README 中的学生演示密码'
$login = Invoke-RestMethod -Uri "$api/auth/login" -Method Post -ContentType 'application/json' -Body (
    @{ username = $credential.UserName; password = $credential.GetNetworkCredential().Password } | ConvertTo-Json
)
$headers = @{ Authorization = "Bearer $($login.access_token)" }

$query = [uri]::EscapeDataString('校园数据洞察挑战赛')
$events = Invoke-RestMethod -Uri "$api/competitions?q=$query"
if (-not $events) {
    throw '目标演示赛事未出现在有效列表中'
}
$competitionId = @($events)[0].id
Invoke-RestMethod -Uri "$api/me/recommendations" -Headers $headers
Invoke-RestMethod -Uri "$api/me/subscriptions" -Method Post -Headers $headers -ContentType 'application/json' -Body (
    @{ competition_id = $competitionId; lead_hours = 48 } | ConvertTo-Json
)
Invoke-RestMethod -Uri "$api/me/subscriptions" -Headers $headers
Invoke-RestMethod -Uri "$api/auth/logout" -Method Post -Headers $headers
```

## 计划中的能力

以下需求仍待实现及确定接口契约。前端当前可联调的是「已实现的接口」表中的路径。

| 后续需求 | 当前可用能力 |
|---|---|
| [组合筛选与提前量选择](tasks/TASK-01-A-frontend.md) | 从已有赛事和订阅字段派生视图，复用当前接口 |
| [学生邮件偏好、正式投递及未知结果核查](tasks/TASK-02-B-email.md) | 管理员可查询和重置邮件记录，本地周期可模拟处理 |
| [真实来源接入、核验和发布](tasks/TASK-03-C-source.md) | 已有网络策略和取证骨架，来源状态查询与合成数据演练可用 |
| [经核验的 AI 解释](tasks/TASK-04-D-ai.md) | `GET /me/recommendations` 提供规则结果和版本字段 |

新增接口沿用 `/api/v1` 前缀。先确认请求、响应、权限及错误语义，再接入前端。
