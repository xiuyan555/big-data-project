# C 部分：Flask 版来源、入库、审核与评估

本文件说明 C 部分在 Flask + SQLite 版本中的实现位置和运行方式。旧的 FastAPI/Vue 分支保留为历史备份，不再合并到当前项目。

## 已迁移内容

| 任务 | Flask 实现 |
|---|---|
| C1 来源准入 | `campuscomp/services/source_admission.py`、管理后台来源准入概览 |
| C2 通知规范化、证据与版本 | `campuscomp/services/normalized_ingestion.py`、`notice_version`、`competition_deadline` |
| C3 来源访问边界 | `campuscomp/services/fetcher.py`、`campuscomp/services/crawler.py` |
| C4 待审、发布、驳回与修正 | `campuscomp/services/review_workflow.py`、`/admin/reviews` |
| C5 字段提取评估 | `campuscomp/services/extraction_evaluation.py`、`evaluate_extraction.py` |

## 数据表

`campuscomp/schema.sql` 在原有表和 `init_db` 自动补列基础上增加了：

```text
notice_version
notice_review
competition_deadline
```

`competition` 增加：

```text
review_status   默认 approved，兼容原抓取数据
version         内容发布版本
evidence_json   字段、截止项、缺失状态和来源证据
```

## 本地演示

写入一条待审演示通知：

```powershell
python stage_notice.py
```

启动 Flask 后使用管理员账号 `admin / admin123` 进入“通知审核”：

```powershell
python app.py
```

审核页面支持：

- 待审列表；
- 待审与当前公开值对照；
- 原文证据查看；
- 批准发布；
- 驳回；
- 修改 JSON 后重新提交待审。

普通学生页面只读取 `review_status=approved` 的赛事。

## 来源访问策略

`PoliteFetcher` 当前会检查：

- HTTP/HTTPS 与来源域名范围；
- 允许路径前缀；
- 解析结果是否为公网 IP；
- 每次跳转重新校验目标地址；
- robots.txt；
- 401/403、登录或验证码停止；
- 429 Retry-After 退避或暂停；
- 请求间隔、超时和响应大小限制。

`crawler.py` 会跳过显式标记为 `pending` 或 `rejected` 的来源；现有未配置 `policy_status` 的来源继续保持原启用行为。

## C5 评估

```powershell
python evaluate_extraction.py
```

默认读取 `fixtures/c_part_extraction_trial.json`。当前只有 12 条合成样本，因此输出：

```text
mode: trial
status: trial
formal_threshold_met: false
missing_formal_sample_count: 88
```

正式评估要求 100 条真实可留存通知、两名标注人员、复核记录和复核时间，准确率达到 95%、召回率达到 90%。

## 验证

```powershell
python -m pytest -q
```

当前 Flask 版应为 84 项测试通过（原有 63 项 + C 部分 21 项）。
