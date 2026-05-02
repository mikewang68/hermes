#!/usr/bin/env python3
"""
修复 0501 批次：本地文件已有完整数据，但 MongoDB papers 集合缺失
将 0501_pass.json 的 33 篇论文 upsert 到 papers 集合
"""
import json, sys
from datetime import datetime

# pymongo from uv cache
sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient

MONGODB_URI = "mongodb://stock:681123@192.168.1.2:27017/admin"
DATE = "2026-05-01"

client = MongoClient(MONGODB_URI)
db = client['paper_pipeline']

# 读取数据
with open(f'/program/shared/arxiv/{DATE}_all_papers.json') as f:
    all_papers_raw = json.load(f)
all_papers = {p['arxiv_id']: p for p in all_papers_raw}

with open(f'/program/shared/arxiv/{DATE}_screen_results.json') as f:
    screen_data = json.load(f)
screen_results = {r['arxiv_id']: r for r in screen_data['results']}

with open(f'/program/shared/arxiv/{DATE}_pass.json') as f:
    pass_data = json.load(f)
passed_list = pass_data.get('passed', pass_data) if isinstance(pass_data, dict) else pass_data
passed_ids = set(p['arxiv_id'] for p in passed_list)

print(f"总论文: {len(all_papers)}")
print(f"通过: {len(passed_ids)}")

now = datetime.now()
inserted = 0
updated = 0
errors = 0

for arxiv_id, paper in all_papers.items():
    base = arxiv_id.rsplit('v', 1)[0] if 'v' in arxiv_id else arxiv_id
    screen = screen_results.get(arxiv_id, {})
    scores = screen.get('scores', {})
    total = scores.get('total', 0)
    decision = screen.get('decision', 'fail')

    is_pass = arxiv_id in passed_ids

    doc = {
        "arxiv_id": base,
        "arxiv_version": arxiv_id,  # 含版本
        "title": paper.get('title', ''),
        "authors": paper.get('authors', []),
        "abstract": paper.get('abstract', ''),
        "categories": paper.get('categories', []),
        "published": paper.get('published', ''),
        "published_date": paper.get('published', '')[:10] if paper.get('published') else '',
        "pipeline_date": DATE,
        "search_direction": paper.get('search_direction', ''),
        "stage": "screen_passed" if is_pass else "screen_rejected",
        "status": "pending" if is_pass else "done",
        "screen_score": total,
        "screen_decision": decision,
        "screen_llm_result": json.dumps(screen, ensure_ascii=False),
        "files": {},  # Phase2 阶段填充
        "total_score": None,
        "reviewer_score": None,
        "stage_history": [],
        "created_at": now,
        "updated_at": now,
    }

    try:
        result = db.papers.update_one(
            {"_id": base},
            {"$set": doc},
            upsert=True
        )
        if result.matched_count > 0 and result.modified_count > 0:
            updated += 1
        elif result.upserted_id:
            inserted += 1
        else:
            # matched but not modified - same data already exists
            pass
    except Exception as e:
        print(f"  ERROR {arxiv_id}: {e}")
        errors += 1

print(f"\n完成: 新插入={inserted}, 更新={updated}, 错误={errors}")

# 更新 arxiv_runs 0501 的 passed_count 为实际值
run_update = db.arxiv_runs.update_one(
    {"_id": DATE},
    {"$set": {
        "passed_count": len(passed_ids),
        "failed_count": len(all_papers) - len(passed_ids),
        "stage": "screen_passed",
        "updated_at": now,
    }}
)
print(f"arxiv_runs 更新: matched={run_update.matched_count}, modified={run_update.modified_count}")

# 验证
saved = db.papers.count_documents({"pipeline_date": DATE})
print(f"MongoDB {DATE} papers 数量: {saved}")
