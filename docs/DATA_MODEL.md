# 赛知 CampusComp AI 数据模型

本文描述当前基础工程的数据库结构，覆盖初始迁移和邮件投递迁移。图中列出主键、外键及业务关系所需的字段。[SQLAlchemy 模型](../backend/app/models.py) [初始迁移](../backend/migrations/versions/eb3c6cd25ea4_initial_schema.py) [邮件迁移](../backend/migrations/versions/710999d8b353_add_email_delivery_table.py)

## 实体关系图

```mermaid
erDiagram
    USERS ||--o| PROFILES : has
    USERS ||..o{ LOGIN_SESSIONS : opens
    USERS |o..o{ AUDIT_LOGS : acts_in
    USERS ||..o{ EMAIL_DELIVERIES : owns
    SOURCES ||..o{ NOTICES : provides
    NOTICES ||..o{ NOTICE_VERSIONS : keeps
    SOURCES ||..o{ COMPETITIONS : supplies
    NOTICE_VERSIONS ||..o{ COMPETITIONS : supports
    USERS ||..o{ SUBSCRIPTIONS : creates
    COMPETITIONS ||..o{ SUBSCRIPTIONS : receives
    SUBSCRIPTIONS ||..o{ REMINDER_JOBS : schedules
    REMINDER_JOBS ||..o| OUTBOX_EVENTS : enqueues
    USERS ||..o{ NOTIFICATIONS : receives
    COMPETITIONS ||..o{ NOTIFICATIONS : concerns

    USERS {
        int id PK
        string username UK
        string role
        string email
        boolean email_verified
        boolean email_opt_in
    }
    PROFILES {
        int user_id PK, FK
        string major
        string school
        string level
        int grade
        json skills
        json interests
        json unavailable_dates
        int version
    }
    LOGIN_SESSIONS {
        string token_hash PK
        int user_id FK
        datetime expires_at
    }
    AUDIT_LOGS {
        int id PK
        int actor_id FK
        string action
        int object_id
        json detail
    }
    SOURCES {
        int id PK
        string base_url UK
        boolean is_demo
        boolean network_enabled
        string policy_status
    }
    NOTICES {
        int id PK
        int source_id FK
        string canonical_url
        string current_hash
    }
    NOTICE_VERSIONS {
        int id PK
        int notice_id FK
        string body_hash
        text body
    }
    COMPETITIONS {
        int id PK
        int source_id FK
        int notice_version_id FK
        string external_key
        string edition
        string source_url
        json evidence
        datetime deadline_at
        string deadline_date
        string deadline_precision
        string deadline_kind
        string event_date
        string status
        string review_status
        int version
    }
    SUBSCRIPTIONS {
        int id PK
        int user_id FK
        int competition_id FK
        int lead_hours
        boolean active
        int version
    }
    REMINDER_JOBS {
        int id PK
        int subscription_id FK
        int competition_version
        int subscription_version
        string dedup_key UK
        datetime due_at
        string state
    }
    OUTBOX_EVENTS {
        int id PK
        int reminder_id FK, UK
        string state
        int attempts
        datetime next_attempt_at
    }
    NOTIFICATIONS {
        int id PK
        int user_id FK
        int competition_id FK
        string dedup_key UK
        string kind
        string channel
        string delivery_status
        boolean read
    }
    EMAIL_DELIVERIES {
        int id PK
        int user_id FK
        string idempotency_key UK
        string status
        string error_message
        int retry_count
        datetime created_at
        datetime updated_at
    }
```

`PK` 为主键，`FK` 为外键，`UK` 为单列唯一约束或唯一索引。连线表示实际外键，基数表示数据库允许的行数。画像以 `user_id` 同时作为主键和外键，因此一个用户至多有一份画像。每条提醒计划至多有一条待投递事件。审计记录的 `actor_id` 允许为空，适用于系统导入。`object_id` 由 `action` 解释，现有动作可指向赛事或提醒计划。

## 业务键与重复引用

| 表 | 业务唯一键 | 作用 |
|---|---|---|
| `notices` | `(source_id, canonical_url)` | 同一来源的同一规范链接对应一条通知。 |
| `notice_versions` | `(notice_id, body_hash)` | 同一通知相同内容指纹复用已有版本。 |
| `competitions` | `(source_id, external_key)` | 在来源内识别赛事，保留稳定赛事编号供用户订阅。 |
| `subscriptions` | `(user_id, competition_id)` | 一个用户对同一赛事复用一条订阅，退订更新其状态。 |
| `reminder_jobs` | `dedup_key` | 以订阅编号、订阅版本、赛事版本和提前量识别同一计划。 |
| `outbox_events` | `reminder_id` | 同一计划复用同一事件，重投计入已有事件的尝试次数。 |
| `notifications` | `dedup_key` | 同一事件的重复处理只保留一条对应的站内通知。 |
| `email_deliveries` | `idempotency_key` | 以用户编号、提醒计划编号和赛事版本识别同一邮件记录。 |

赛事同时保存 `source_id` 和 `notice_version_id`。前者用于来源范围内的赛事识别，后者定位支撑该赛事信息的通知版本。两个外键各自校验目标存在，来源一致性由导入逻辑维护。赛事还保存 `source_url` 与字段 `evidence`，便于公开详情直接展示对应链接与证据片段。通知的 `current_hash` 用于快速判断此次导入是否有变化，通知版本的 `body_hash` 则用于查找或复用历史版本。当前指纹由规范化后的合成输入计算，覆盖正文及结构化字段。

站内通知直接保存用户和赛事编号。消息中心按用户筛选通知，同时可定位消息所属赛事。通知可以由保存订阅、赛事更新或提醒消费产生，因此现有结构以消息去重键关联业务事件。提醒计划则通过订阅找到用户与赛事，用保存的版本值复核计划是否仍有效。

## 版本与提醒

- `profiles.version` 在保存画像成功时增加。规则推荐实时读取画像和赛事，结果附带这两种版本，供页面识别对应数据。
- `notice_versions.id` 标识一份通知内容，`competitions.version` 记录当前赛事的业务变化。合成导入更新赛事时调整其通知版本引用并递增赛事版本。管理员改期演练直接更新赛事的截止字段与演示证据，并递增赛事版本。
- `subscriptions.version` 在退订、重新启用或修改提前量时更新。计划里的 `competition_version` 和 `subscription_version` 是排期时保存的整数值。处理任务前会复核当前版本、有效订阅、赛事状态及截止精度。旧计划失效后，满足条件的新计划使用新的去重键。
- 截止精度为 `datetime` 时用带时区的 `deadline_at`。`date` 使用 `deadline_date`，`unknown` 保持无具体时间。`event_date` 表示比赛日程。当前只为已发布、开放、具有明确精确截止且触发时间在未来的订阅安排定时提醒。
- 到期扫描在同一数据库事务内生成 `outbox_events` 并将提醒计划转为 `queued`。消费通过通知去重键写入站内消息，并在同一事务记录完成。`delivery_status=recorded` 表示站内消息已保存。

SQLite 连接启用外键检查，时刻处理采用 UTC 约定。导入、排期和消费以对应服务实现为准。[数据库配置](../backend/app/db.py) [导入服务](../backend/app/services/ingestion.py) [提醒服务](../backend/app/services/reminders.py)

## 邮件记录

提醒消费创建站内通知时，若用户填写邮箱、已验证并同意接收，服务同时创建 `pending` 邮件记录。记录使用形如 `email_{user_id}_{job_id}_{competition_version}` 的业务键。邮件记录的外键只指向用户，键里的提醒计划编号和赛事版本用于去重。记录保存状态、错误信息、重试计数和时间。[提醒服务](../backend/app/services/reminders.py) [邮件迁移](../backend/migrations/versions/710999d8b353_add_email_delivery_table.py)

邮件状态枚举包含 `pending`、`accepted`、`delivered`、`failed` 和 `unknown`。当前本地 Worker 通过模拟适配器处理待发记录，`delivered` 表示模拟适配器返回成功。管理接口可列出记录，并将 `failed` 或 `unknown` 重置为 `pending`。实际外部邮件接入与结果核查属于后续工作。[本地 Worker](../backend/app/worker.py) [模拟适配器](../backend/app/services/email_provider.py) [管理接口](../backend/app/routers/admin.py)

## 通知输入与持久化

来源模块的 `NormalizedNotice`、`DeadlineInput` 和 `EvidenceRef` 是 Pydantic 输入结构。`NormalizedNotice` 用于验证离线样本和约定通知数据，可以表示多个时间事项、字段证据、赛道、适用范围、报名入口和解析版本。`source_id` 在该输入中是来源标识字符串，在数据库中则是整数外键。输入的 `notice_version` 也独立于 `notice_versions.id`。现有赛事表保存一组截止字段、单独的 `event_date` 和 `evidence` JSON，多项截止及字段证据尚待映射到共享持久化结构。[通知输入定义](../backend/app/crawlers/normalized.py) [通知格式说明](sources/notification-schema.md)

`ApprovedStaticPageAdapter` 受来源准入和网络策略限制，可将列表及详情页读成带原文、指纹和页面依据的中间结果。当前结果标记 `parser_ready=False`，待补充来源专用的资格与截止提取。现有 `ingest_notice` 接收合成演示适配器产生的字典，并拒绝真实来源。将采集结果规范化、入库待审及核验发布是后续集成工作。[静态页面适配器](../backend/app/crawlers/approved_source.py) [演示数据导入](../backend/app/services/ingestion.py)

## 当前范围与后续设计

当前数据库支持离线合成赛事、画像、规则推荐、订阅、站内通知、合成改期演练和模拟邮件记录。公开列表与详情按 `review_status=approved` 读取。`sources.policy_status` 描述来源准入，`competitions.review_status` 描述赛事发布审核，`competitions.status` 描述赛事业务状态。合成种子数据使用演示发布路径。[公开赛事接口](../backend/app/routers/competitions.py) [演示数据初始化](../backend/app/seed.py)

真实通知审批流、多项截止存储、外部邮件投递和 AI 解释缓存属于后续工作。持久化结构发生变化时，模型与迁移一并更新。
