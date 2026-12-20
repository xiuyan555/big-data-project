# 赛事字段快照与证据审计

> 当前实现只做字段变更审计，不拦截自动发布。它用于回答“哪个字段在哪个批次被改成了什么、依据来自哪里”，不等同于完整的人工审核发布流程。

## 1. 数据表

新增 `competition_snapshot` 表：

| 字段 | 说明 |
|---|---|
| `competition_id` | 被修改的赛事 |
| `run_id` | 触发修改的抓取批次，可关联 `crawl_run` |
| `crawl_item_id` | 对应的抓取记录，可关联 `crawl_item`；正文补全时可为空 |
| `change_type` | 预留 `created / updated`，当前字段更新使用 `updated` |
| `field_name` | 被修改的字段名 |
| `old_value` | 修改前的值 |
| `new_value` | 修改后的值 |
| `source_url` | 用于核对的来源页面 |
| `evidence_excerpt` | 证据摘要，最多保存 800 字 |
| `evidence_source` | 证据来源：`detail_content / summary / raw_json / text` |
| `created_at` | 记录时间 |

## 2. 写入规则

- 只有字段值实际变化时才写入快照；
- 每个变化字段单独保存一条记录，而不是整行重复保存；
- 爬虫更新已有赛事时记录当前批次和 `crawl_item_id`；
- 从已存详情正文补全字段时记录当前批次，`crawl_item_id` 可以为空；
- 启动时资格回填也会记录 `eligibility_json` 变化，但此时没有抓取批次，`run_id` 为空；
- `detail_content` 等长字段的值最多截断为 2000 字，避免快照表无限增长；
- 快照写入不改变抓取状态，也不阻止自动发布。

当前证据来源的实际含义：

- `detail_content`：已保存的详情正文摘要；
- `summary`：抓取摘要；
- `raw_json`：解析后的候选字段 JSON；
- `text`：只有标题、摘要和正文联合文本可用时的兜底证据。

如果后续需要“精确到原网页段落”的证据，应在解析器中增加字段级原文片段，而不是把 `raw_json` 当成完整原网页。

## 3. 后台展示

管理员后台增加：

- `/admin`：最近 12 条字段快照，展示赛事、字段、旧值、新值、批次和证据；
- `/admin/competitions/<competition_id>/history`：单个赛事最近 100 条字段历史。

当前没有实现审核通过或驳回动作，快照只提供审计记录。

## 4. 当前边界

已经实现：

- 旧值/新值差异；
- 触发批次追踪；
- 抓取记录关联；
- 来源 URL 和证据摘要；
- 管理员查看历史。

尚未实现：

- 人工审核发布和审核原因；
- 自动发布拦截策略；
- 将 `competition_snapshot` 与审核工作流合并为完整业务版本模型。

多截止项由主线的 `deadline_change` 表单独记录变更，不在 `competition_snapshot` 中重复保存。

## 5. 验证

```powershell
python -m pytest -q tests/test_snapshot_audit.py
```

当前全量测试结果：`125 passed`；浏览器 E2E：`1 passed`。
