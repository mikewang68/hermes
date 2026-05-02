#!/usr/bin/env python3
"""
Pipeline Todo List 管理脚本
每篇论文每个阶段 = 独立状态文件，支持断点续跑

设计：
- 每篇论文一个 _stage.json（唯一真实状态源）
- _pipeline_stage.json（全局计数器）
- 原子写入保证崩溃不丢失状态
"""

import os
import json
import glob
from datetime import datetime
from pathlib import Path

PAPERS_BASE = "/home/node/.openclaw/workspace/workareas/shared/papers"


def load_json(path, default=None):
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except:
            pass
    return default


def save_json(path, data):
    """原子写入"""
    tmp = path + ".tmp"
    dir_path = os.path.dirname(path)
    if dir_path:
        os.makedirs(dir_path, exist_ok=True)
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def get_pipeline_dir(date):
    return f"{PAPERS_BASE}/{date}"


def get_stage_file(paper_dir, arxiv_id=None):
    """支持两种调用方式：
    1. get_stage_file(f'{pipeline_dir}/{arxiv_id}')  # paper_dir 已是完整路径
    2. get_stage_file(pipeline_dir, arxiv_id)         # 需要拼接
    """
    if arxiv_id is not None:
        paper_dir = f"{paper_dir}/{arxiv_id}"
    return f"{paper_dir}/_stage.json"


# ─── 1. 初始化 pipeline ───────────────────────────────────

def init_pipeline(date, total_papers):
    """
    初始化 pipeline 元数据（只在 research 完成后调用一次）
    - 写入 _pipeline_stage.json
    - 不创建 per-paper stages（那是 Phase2 开始时才创建）
    """
    pipeline_dir = get_pipeline_dir(date)
    os.makedirs(pipeline_dir, exist_ok=True)

    stage_file = f"{pipeline_dir}/_pipeline_stage.json"

    # 如果已有数据，不覆盖（支持重新初始化前的断点续跑）
    existing = load_json(stage_file, {})
    if existing.get("stage") in ("reviewing", "done"):
        print(f"[init_pipeline] Pipeline 已初始化（stage={existing.get('stage')}），跳过")
        return existing

    data = {
        "date": date,
        "stage": "reviewing",  # research 完成，进入 Phase2
        "total_papers": total_papers,
        "created_at": datetime.now().isoformat(),
        "reviewer": {
            "pending": total_papers,
            "in_progress": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0
        },
        "coach": {
            "pending": 0,
            "in_progress": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0
        },
        "code": {
            "pending": 0,
            "in_progress": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0
        },
        "all_done": False,
        "completed_at": None
    }

    save_json(stage_file, data)
    print(f"[init_pipeline] Pipeline {date} 初始化完成，共 {total_papers} 篇论文")
    return data


# ─── 2. Per-Paper Stage 管理 ─────────────────────────────

def ensure_paper_stage(date, arxiv_id):
    """
    确保论文的 _stage.json 存在
    刚进入 Phase2 时调用
    """
    pipeline_dir = get_pipeline_dir(date)
    paper_dir = f"{pipeline_dir}/{arxiv_id}"
    stage_file = get_stage_file(paper_dir, arxiv_id)

    if os.path.exists(stage_file):
        return load_json(stage_file)

    data = {
        "arxiv_id": arxiv_id,
        "date": date,
        "pipeline_stage": "reviewing",
        "reviewer": {"status": "pending", "score": None},
        "coach": {"status": "pending"},
        "code": {"status": "pending", "feishu_sync": False},
        "final": {"status": "pending"}
    }

    save_json(stage_file, data)
    return data


def update_paper_stage(date, arxiv_id, stage_updates):
    """
    更新论文的 stage（原子写入）
    stage_updates: dict，如 {"reviewer": {"status": "in_progress"}}
    """
    pipeline_dir = get_pipeline_dir(date)
    paper_dir = f"{pipeline_dir}/{arxiv_id}"
    stage_file = get_stage_file(paper_dir, arxiv_id)

    # 读取现有数据
    data = load_json(stage_file, {})
    if not data:
        print(f"[update_paper_stage] 警告：{arxiv_id} 无 _stage.json，先创建")
        data = ensure_paper_stage(date, arxiv_id)

    # 合并更新
    for key, value in stage_updates.items():
        if isinstance(value, dict) and key in data:
            data[key].update(value)
        else:
            data[key] = value

    data["updated_at"] = datetime.now().isoformat()
    save_json(stage_file, data)

    # 同时更新全局计数器
    _sync_pipeline_counters(date)

    return data


def _sync_pipeline_counters(date):
    """
    同步 per-paper stages 到全局计数器
    每次更新 paper stage 后调用
    """
    pipeline_dir = get_pipeline_dir(date)
    stage_file = f"{pipeline_dir}/_pipeline_stage.json"
    passed_file = f"{pipeline_dir}/passed.json"

    pipeline_data = load_json(stage_file, {})
    if not pipeline_data:
        return

    passed = load_json(passed_file, [])
    total = len(passed)

    reviewer_stats = {"pending": 0, "in_progress": 0, "done": 0, "skipped": 0, "failed": 0}
    coach_stats = {"pending": 0, "in_progress": 0, "done": 0, "skipped": 0, "failed": 0}
    code_stats = {"pending": 0, "in_progress": 0, "done": 0, "skipped": 0, "failed": 0}

    coach_eligible = 0  # reviewer ≥80 的论文数

    for paper in passed:
        arxiv_id = paper.get("arxiv_id", "").replace("v1", "").strip()
        s = load_json(get_stage_file(f"{pipeline_dir}", arxiv_id), {})

        if not s:
            reviewer_stats["pending"] += 1
            continue

        r = s.get("reviewer", {})
        c = s.get("coach", {})
        cd = s.get("code", {})

        r_status = r.get("status", "pending")
        c_status = c.get("status", "pending")
        cd_status = cd.get("status", "pending")

        reviewer_stats[r_status] = reviewer_stats.get(r_status, 0) + 1

        if r_status == "done":
            score = r.get("score") or 0
            if score >= 80:
                coach_eligible += 1
                coach_stats[c_status] = coach_stats.get(c_status, 0) + 1
                if c_status == "done":
                    code_stats[cd_status] = code_stats.get(cd_status, 0) + 1
                elif cd_status == "pending":
                    code_stats["pending"] += 1
            else:
                coach_stats["skipped"] += 1
                code_stats["skipped"] += 1
        elif r_status == "skipped":
            coach_stats["skipped"] += 1
            code_stats["skipped"] += 1
        elif r_status == "failed":
            coach_stats["failed"] += 1
            code_stats["failed"] += 1

    # coach 的 pending = reviewer ≥80 还未跑 coach 的
    coach_total = coach_eligible
    coach_stats["pending"] = coach_total - coach_stats["done"] - coach_stats["in_progress"] - coach_stats["failed"]

    # code 的 pending = coach done 还未跑 code 的
    code_total = coach_stats["done"]
    code_stats["pending"] = code_total - code_stats["done"] - code_stats["in_progress"] - code_stats["failed"]

    pipeline_data["total_papers"] = total
    pipeline_data["reviewer"] = reviewer_stats
    pipeline_data["coach"] = coach_stats
    pipeline_data["code"] = code_stats

    # 判断是否全部完成
    reviewer_done = reviewer_stats["done"] + reviewer_stats["skipped"] + reviewer_stats["failed"]
    code_done = code_stats["done"] + code_stats["failed"]
    pipeline_data["all_done"] = (reviewer_done == total) and (code_done == coach_stats["done"])

    if pipeline_data["all_done"]:
        pipeline_data["completed_at"] = datetime.now().isoformat()
        pipeline_data["stage"] = "done"

    save_json(stage_file, pipeline_data)
    return pipeline_data


# ─── 3. 获取待跑队列 ─────────────────────────────────────

def get_pending_reviewers(date):
    """
    返回待跑 reviewer 的论文列表（按 passed.json 顺序）
    """
    pipeline_dir = get_pipeline_dir(date)
    passed = load_json(f"{pipeline_dir}/passed.json", [])
    pending = []

    for paper in passed:
        arxiv_id = paper.get("arxiv_id", "").replace("v1", "").strip()
        paper_dir = f"{pipeline_dir}/{arxiv_id}"
        stage_file = get_stage_file(paper_dir)
        s = load_json(stage_file)

        if not s:
            pending.append((arxiv_id, paper_dir))
            continue

        r_status = s.get("reviewer", {}).get("status", "pending")
        if r_status in ("pending", "in_progress"):
            pending.append((arxiv_id, paper_dir))

    return pending


def get_pending_coaches(date):
    """
    返回待跑 coach 的论文列表（reviewer 分数≥80 且 coach 未完成）
    """
    pipeline_dir = get_pipeline_dir(date)
    passed = load_json(f"{pipeline_dir}/passed.json", [])
    pending = []

    for paper in passed:
        arxiv_id = paper.get("arxiv_id", "").replace("v1", "").strip()
        paper_dir = f"{pipeline_dir}/{arxiv_id}"
        stage_file = get_stage_file(paper_dir)
        s = load_json(stage_file)

        if not s:
            continue

        r = s.get("reviewer", {})
        c = s.get("coach", {})

        r_status = r.get("status")
        r_score = r.get("score") or 0
        c_status = c.get("status", "pending")

        if r_status == "done" and r_score >= 80 and c_status in ("pending", "in_progress"):
            pending.append((arxiv_id, paper_dir))

    return pending


def get_pending_codes(date):
    """
    返回待跑 code 的论文列表（coach 已完成且 code 未完成）
    """
    pipeline_dir = get_pipeline_dir(date)
    passed = load_json(f"{pipeline_dir}/passed.json", [])
    pending = []

    for paper in passed:
        arxiv_id = paper.get("arxiv_id", "").replace("v1", "").strip()
        paper_dir = f"{pipeline_dir}/{arxiv_id}"
        stage_file = get_stage_file(paper_dir)
        s = load_json(stage_file)

        if not s:
            continue

        c = s.get("coach", {})
        cd = s.get("code", {})

        c_status = c.get("status")
        cd_status = cd.get("status", "pending")

        if c_status == "done" and cd_status in ("pending", "in_progress"):
            pending.append((arxiv_id, paper_dir))

    return pending


# ─── 4. 获取 pipeline 状态 ───────────────────────────────

def get_pipeline_status(date):
    """返回 pipeline 全局状态"""
    pipeline_dir = get_pipeline_dir(date)
    stage_file = f"{pipeline_dir}/_pipeline_stage.json"
    return load_json(stage_file, {"stage": "unknown"})


def get_paper_stage(date, arxiv_id):
    """返回单篇论文状态"""
    pipeline_dir = get_pipeline_dir(date)
    paper_dir = f"{pipeline_dir}/{arxiv_id}"
    stage_file = get_stage_file(paper_dir, arxiv_id)
    return load_json(stage_file, {})


# ─── 5. 命令行接口 ───────────────────────────────────────

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage:")
        print("  python3 pipeline_todo.py status <date>")
        print("  python3 pipeline_todo.py pending <date>")
        print("  python3 pipeline_todo.py init <date> <total_papers>")
        print("  python3 pipeline_todo.py update <date> <arxiv_id> <stage> <status>")
        print("  python3 pipeline_todo.py ensure <date> <arxiv_id>")
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "status":
        date = sys.argv[2] if len(sys.argv) > 2 else datetime.now().strftime("%Y-%m-%d")
        st = get_pipeline_status(date)
        print(json.dumps(st, indent=2, ensure_ascii=False))

    elif cmd == "pending":
        date = sys.argv[2] if len(sys.argv) > 2 else datetime.now().strftime("%Y-%m-%d")
        print("=== Reviewer 待跑 ===")
        for ar, td in get_pending_reviewers(date):
            print(f"  {ar}")
        print("=== Coach 待跑 ===")
        for ar, td in get_pending_coaches(date):
            print(f"  {ar}")
        print("=== Code 待跑 ===")
        for ar, td in get_pending_codes(date):
            print(f"  {ar}")

    elif cmd == "init":
        date = sys.argv[2]
        total = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        init_pipeline(date, total)

    elif cmd == "ensure":
        date = sys.argv[2]
        arxiv_id = sys.argv[3]
        ensure_paper_stage(date, arxiv_id)
        print(f"OK: {arxiv_id}")

    elif cmd == "update":
        date = sys.argv[2]
        arxiv_id = sys.argv[3]
        stage = sys.argv[4]
        status = sys.argv[5] if len(sys.argv) > 5 else "in_progress"
        update_paper_stage(date, arxiv_id, {stage: {"status": status}})

    elif cmd == "paper":
        date = sys.argv[2]
        arxiv_id = sys.argv[3]
        st = get_paper_stage(date, arxiv_id)
        print(json.dumps(st, indent=2, ensure_ascii=False))

    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
