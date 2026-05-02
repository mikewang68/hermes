#!/usr/bin/env python3
"""
arxiv_monitor.py — 监控每日 arxiv pipeline 状态
用法: python3 arxiv_monitor.py [date]
"""
import json, os, sys, subprocess
from datetime import datetime, timedelta, timezone

DATE = sys.argv[1] if len(sys.argv) > 1 else (datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))) - timedelta(days=1)).strftime('%Y-%m-%d')
SHARED = "/program/shared/arxiv"
BASE = f"{SHARED}/{DATE}"
PASS_JSON = f"{SHARED}/{DATE}_pass.json"

def mongo(cmd):
    script = f"""
import sys
sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient
from collections import Counter
client = MongoClient('mongodb://stock:681123@192.168.1.2:27017/admin')
db = client['paper_pipeline']
{cmd}
"""
    r = subprocess.run(['python3', '-c', script], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except:
        return r.stdout.strip()

def main():
    print(f"\n{'='*60}")
    print(f"📊 arxiv pipeline 监控 — {DATE}")
    print(f"{'='*60}")

    # MongoDB 状态
    docs = mongo(f"""
docs = list(db.papers.find({{'pipeline_date': '{DATE}'}}))
c = Counter(d.get('stage','?') for d in docs)
print(json.dumps({{'total': len(docs), 'stages': dict(c)}}))
""")
    if docs:
        print(f"\nMongoDB papers: {docs['total']} 篇")
        for s, n in sorted(docs['stages'].items()):
            print(f"  {s}: {n}")

    # 本地文件状态
    if not os.path.exists(BASE):
        print(f"\n⚠️ 本地目录不存在: {BASE}")
        return
    subdirs = [d for d in os.listdir(BASE) if os.path.isdir(os.path.join(BASE, d)) and not d.startswith('.')]
    paper_dirs = [d for d in subdirs if d[0].isdigit()]

    reviewer_done = sum(1 for d in paper_dirs if os.path.exists(os.path.join(BASE, d, 'reviewer.json')))
    coach_done = sum(1 for d in paper_dirs if os.path.exists(os.path.join(BASE, d, 'coach.json')))
    completed = sum(1 for d in paper_dirs if os.path.exists(os.path.join(BASE, d, 'review.md')))
    has_md = sum(1 for d in paper_dirs if os.path.exists(os.path.join(BASE, d, 'paper.md')))

    print(f"\n本地文件 ({BASE}):")
    print(f"  论文目录: {len(paper_dirs)}")
    print(f"  paper.md: {has_md}")
    print(f"  reviewer.json: {reviewer_done}")
    print(f"  coach.json: {coach_done}")
    print(f"  review.md (completed): {completed}")

    # pass.json 存在性
    if os.path.exists(PASS_JSON):
        with open(PASS_JSON) as f:
            pd = json.load(f)
        passed = len(pd.get('passed', pd))
        print(f"\npass.json: {PASS_JSON} ({passed} 篇通过)")

    # Phase2d pending
    if coach_done > completed:
        pending = coach_done - completed
        print(f"\n⚠️ Phase2d 待执行: {pending} 篇")

if __name__ == "__main__":
    main()
