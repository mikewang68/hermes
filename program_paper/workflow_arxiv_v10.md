# workflow_arxiv_v10.md

**版本**：V10
**用途**：arXiv 论文发现与初筛工作流
**数据目录**：`/program/shared/arxiv/`

---

## 目录结构

```
/program/shared/arxiv/
  {date}/                        # 每日运行目录
    {arxiv_id}/
      paper.md                   # 论文全文markdown
      reviewer.json              # Reviewer评审结果
      coach.json                 # Coach评审结果
      review.md                  # 最终评阅文档
  {date}_all_papers.json        # 全部论文
  {date}_pass.json              # 通过初筛的论文
```

---

## Phase 1：搜索与初筛

```bash
# 搜索
python3 /program/paper/scripts/arxiv_search.py --date 2026-05-01

# 初筛（Hermes对话内执行）
# 读取 /program/shared/arxiv/screen_input_{date}.json
# LLM评分后保存到 /program/shared/arxiv/screen_output_{date}.json
# 运行 import_screening_results() 导入MongoDB
```

---

## Phase 2：审阅流程

**Phase2a**：Firecrawl下载
```bash
python3 /program/paper/scripts/arxiv_phase2a.py {date}
```

**Phase2b/2c**：Reviewer + Coach（Hermes对话内执行）

**Phase2d**：文档生成
```bash
python3 /program/paper/scripts/arxiv_phase2d.py {date}
```

---

## 数据存储策略

- **MongoDB**：只存 arxiv daily pipeline 数据（`papers` + `arxiv_runs` 集合）
- **本地文件系统**：`/program/shared/arxiv/` — 永久存储，不定期清理
- **Obsidian**：最终评阅文档（永久保留）
