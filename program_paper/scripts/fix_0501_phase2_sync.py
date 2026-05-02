#!/usr/bin/env python3
"""
同步 0501 批次 Phase2b/2c 结果到 MongoDB
reviewer.json → reviewer_done
coach.json    → coach_done
"""
import json, os, sys
from datetime import datetime

sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient

MONGODB_URI = "mongodb://stock:681123@192.168.1.2:27017/admin"
DATE = "2026-05-01"
BASE = f"/program/shared/arxiv/{DATE}"

client = MongoClient(MONGODB_URI)
db = client['paper_pipeline']
now = datetime.now()

# 统计本地文件状态
dirs = sorted(os.listdir(BASE))
print(f"0501 目录: {len(dirs)} 篇")

reviewer_done = []
coach_done = []
phase2d_completed = []

for aid in dirs:
    paper_dir = os.path.join(BASE, aid)
    reviewer_path = os.path.join(paper_dir, "reviewer.json")
    coach_path = os.path.join(paper_dir, "coach.json")
    note_files = [f for f in os.listdir(paper_dir) if f.endswith("-评阅意见.md")]

    has_reviewer = os.path.exists(reviewer_path)
    has_coach = os.path.exists(coach_path)
    has_note = len(note_files) > 0

    # 读取 reviewer_score（如果有）
    reviewer_score = None
    if has_reviewer:
        try:
            with open(reviewer_path) as f:
                rj = json.load(f)
            # 从 part2.overall_score 提取
            overall = rj.get("part2", {}).get("overall_score", "")
            if overall == "Excellent":
                reviewer_score = 10
            elif overall == "Good":
                reviewer_score = 8
            elif overall == "Marginal Accept":
                reviewer_score = 6
            elif overall == "Weak Accept":
                reviewer_score = 5
            elif overall == "Reject":
                reviewer_score = 3
            else:
                reviewer_score = None
        except:
            pass

    # 构建 files 字段
    files = {}
    paper_md = os.path.join(paper_dir, "paper.md")
    if os.path.exists(paper_md):
        files["paper_md"] = paper_md
    if has_reviewer:
        files["reviewer_json"] = reviewer_path
    if has_coach:
        files["coach_json"] = coach_path
    if has_note:
        files["note_md"] = os.path.join(paper_dir, note_files[0])

    # 合并 existing files
    existing = db.papers.find_one({"_id": aid}, {"files": 1})
    existing_files = existing.get("files", {}) if existing else {}
    merged_files = {**existing_files, **files}
    # 清除 None
    for k, v in list(merged_files.items()):
        if v is None:
            merged_files.pop(k)

    update = {
        "files": merged_files,
        "updated_at": now,
    }
    if has_reviewer:
        update["stage"] = "reviewer_done"
        update["status"] = "pending"
        if reviewer_score is not None:
            update["reviewer_score"] = reviewer_score
        reviewer_done.append(aid)
    if has_coach:
        update["stage"] = "coach_done"
        update["status"] = "pending"
        coach_done.append(aid)
    if has_note:
        update["stage"] = "completed"
        update["status"] = "completed"
        phase2d_completed.append(aid)

    try:
        db.papers.update_one({"_id": aid}, {"$set": update})
    except Exception as e:
        print(f"  ERROR {aid}: {e}")

print(f"\nreviewer_done: {len(reviewer_done)} 篇")
print(f"coach_done: {len(coach_done)} 篇")
print(f"completed (phase2d): {len(phase2d_completed)} 篇")

# 更新 arxiv_runs
run = {
    "reviewer_done_count": len(reviewer_done),
    "coach_done_count": len(coach_done),
    "phase2d_completed": len(phase2d_completed),
    "stage": "completed",
    "status": "completed",
    "updated_at": now,
}
db.arxiv_runs.update_one({"_id": DATE}, {"$set": run})
print(f"\narxiv_runs 更新完成")

# 验证
docs = list(db.papers.find({'pipeline_date': DATE}))
from collections import Counter
stage_c = Counter(p.get('stage') for p in docs)
print(f"\nMongoDB {DATE} stage 分布: {dict(stage_c)}")
