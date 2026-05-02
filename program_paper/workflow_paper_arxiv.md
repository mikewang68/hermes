# workflow_paper_arxiv.md - 每日arXiv论文审阅工作流

**版本**：V14.0
**架构**：Python（MongoDB状态读写 + 验证脚本）+ Hermes对话内LLM调用（Token Plan）
**并行**：5个subagent常驻池，自动补充直到队列清空
**日期前缀**：所有输出文件带 `{date}_` 前缀，确保次日运行不覆盖
**数据目录**：`/program/shared/arxiv/`（非 /tmp，永久存储）
**脚本目录**：`/program/paper/scripts/`

---

## 目录结构

```
/program/shared/arxiv/
  {date}/                        # 每篇论文单独目录
    {arxiv_id}/
      paper.md                   # Firecrawl提取markdown内容
      reviewer.json              # Phase2b输出
      coach.json                # Phase2c输出
      review.md                 # Phase2d输出（最终评阅文档）
  {date}_all_papers.json        # Phase1a：全部论文
  {date}_pass.json              # Phase1b：通过初审的论文
  {date}_screen_results.json    # Phase1b：所有论文评分结果

/program/paper/scripts/
  arxiv_daily.py                # 主调度脚本（调用各阶段）
  arxiv_search.py               # Phase1a：搜索arXiv入库
  arxiv_screen_batch.py         # Phase1b：初筛评分（导出/导入MongoDB）
  arxiv_phase2a.py              # Phase2a：下载paper.md
  arxiv_phase2d.py              # Phase2d：评阅文档生成+Obsidian+飞书
  arxiv_monitor.py              # 状态监控
  arxiv_db.py                   # MongoDB操作模块
  phase1b_llm_score.py          # Phase1b LLM评分（deprecated，使用Hermes对话）
```

---

## Phase 1a：搜索入库

**执行**：`python3 /program/paper/scripts/arxiv_search.py --date {date}`

**输出**：
1. `/program/shared/arxiv/{date}_all_papers.json` — **必须生成**
2. MongoDB `papers` 集合：每篇论文一条记录，`pipeline_date={date}`
3. MongoDB `arxiv_runs` 集合：每日任务记录

---

## Phase 1b：初筛评分（≥8分通过）

**导出**：`python3 /program/paper/scripts/arxiv_screen_batch.py --date {date}`
→ 生成 `/program/shared/arxiv/screen_input_{date}.json`

**LLM评分**：在 Hermes 对话内读取 `screen_input_{date}.json`，批量评分

**导入**：`import_screening_results(date, results)` → 写 MongoDB

**输出**：
1. `/program/shared/arxiv/{date}_pass.json` — **必须生成**（Phase2a 依赖此文件）
2. MongoDB `papers` 集合：`screen_decision=pass/reject`，`stage=screen_passed/screen_rejected`

---

## Phase 2a：下载 paper.md

**执行**：`python3 /program/paper/scripts/arxiv_phase2a.py {date}`

**输出**：`/program/shared/arxiv/{date}/{arxiv_id}/paper.md`

---

## Phase 2b：Reviewer 审阅（LLM对话内执行）

**执行**：在 Hermes 对话内，读取 `{date}_pass.json`，对每篇论文调用 reviewer prompt

**输出**：`/program/shared/arxiv/{date}/{arxiv_id}/reviewer.json`

---

## Phase 2c：Coach 审阅（LLM对话内执行）

**执行**：在 Hermes 对话内，读取 `reviewer.json`，对每篇论文调用 coach prompt

**输出**：`/program/shared/arxiv/{date}/{arxiv_id}/coach.json`

---

## Phase 2d：评阅文档生成 + Obsidian + 飞书

**执行**：`python3 /program/paper/scripts/arxiv_phase2d.py {date}`

**输出**：
- `/program/shared/arxiv/{date}/{arxiv_id}/review.md` — 本地评阅文档
- `/obsidian/02_Output/04_论文/{date}-{title}-评阅意见.md`
- `/obsidian/01_Input/04_PDF/{date}-{title}.pdf`
- `/obsidian/01_Input/05_PDF2MD/{date}-{title}.md`
- 飞书推送

---

## cron 配置

```cron
0 1 * * * python3 /program/paper/scripts/arxiv_daily.py >> /program/shared/arxiv/cron.log 2>&1
```

**不要用 `/tmp` 存储 pipeline 数据**，数据在 `/program/shared/arxiv/` 永久保留。

---

## 常见问题

**Q: Phase1a 搜索数量为0？**
A: 检查 `arxiv_search.py` 的 `--date` 参数是否正确传递，默认取昨天

**Q: Phase1b 评分结果没写入 MongoDB？**
A: 检查 `screen_decision` 字段名是否为 `screen_rejected`（不是 `screen_failed`）

**Q: 本地文件有但 MongoDB 查不到？**
A: 运行 `python3 /program/paper/scripts/arxiv_monitor.py {date}` 查看本地状态，然后用 `sync_local_to_mongo()` 同步
