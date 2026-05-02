#!/usr/bin/env python3
"""
stage_recorder.py
轻量 MongoDB stage 状态写入器。

用法:
    python3 stage_recorder.py <paper_id> <stage> [--reviewer-json <path>] [--coach-json <path>] [--duration <seconds>]

示例:
    # reviewer 完成后
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" reviewer \
        --reviewer-json /program/shared/papers/personal/2026-04-30-周绪敬/stage_reviewer.json \
        --duration 45

    # coach 完成后
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" coach \
        --coach-json /program/shared/papers/personal/2026-04-30-周绪敬/stage_coach.json \
        --duration 120

    # v1 验证通过
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" v1

    # code 阶段完成
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" code \
        --output-md /program/shared/papers/personal/2026-04-30-周绪敬/outputs/2026-04-30-周绪敬-评阅意见.md

    # v3 验证通过 = 完成
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" completed

    # 恢复模式：从断点继续
    python3 stage_recorder.py "personal:2026-04-30-周绪敬" resume
    # 打印当前断点和已完成 stages

环境变量:
    MONGO_URI   : MongoDB URI（默认 mongodb://192.168.1.2:27017/）
    MONGO_USER  : 用户名（默认 stock）
    MONGO_PASS  : 密码（默认 681123）
    MONGO_DB    : 数据库（默认 paper_pipeline）
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from pymongo import MongoClient
except ImportError:
    print("ERROR: pymongo not found. Run: uv run --with pymongo python3 stage_recorder.py ...")
    sys.exit(1)


def get_mongo_client():
    uri = os.getenv("MONGO_URI", "mongodb://192.168.1.2:27017/?authSource=admin")
    user = os.getenv("MONGO_USER", "stock")
    password = os.getenv("MONGO_PASS", "681123")
    db_name = os.getenv("MONGO_DB", "paper_pipeline")
    client = MongoClient(uri, username=user, password=password)
    return client[db_name]


STAGE_ORDER = [
    "paper_extracted",
    "reviewer",
    "v1",
    "coach",
    "v2",
    "code",
    "v3",
    "completed",
]

STAGE_FILES = {
    "reviewer": "stage_reviewer.json",
    "coach": "stage_coach.json",
    "code": None,  # output-md 指定
}


def load_json_cached(path):
    """加载 JSON 并估算 token（4字符≈1 token）"""
    if not path or not os.path.exists(path):
        return None, 0
    with open(path) as f:
        data = json.load(f)
    # 估算 token
    text = json.dumps(data, ensure_ascii=False)
    tokens = len(text) // 4
    return data, tokens


def get_current_stage(db, paper_id):
    """获取当前进度（最后一个 done 的 stage）"""
    doc = db["review_tasks"].find_one({"paper_id": paper_id})
    if not doc:
        return None, []
    history = doc.get("stage_history", [])
    done = [h["stage"] for h in history if h.get("done")]
    if done:
        current = done[-1]
    else:
        current = doc.get("stage", None)
    return current, done


def record_stage(paper_id, stage, args):
    """写入单个 stage 状态到 MongoDB"""
    db = get_mongo_client()

    # 获取 reviewer/coach 的分数（如果有）
    reviewer_json, reviewer_tokens = load_json_cached(args.reviewer_json)
    coach_json, coach_tokens = load_json_cached(args.coach_json)

    total_score = None
    if reviewer_json:
        try:
            total_score = reviewer_json["part2"]["scores"][-1]["total_score"]
        except (KeyError, IndexError):
            pass

    # 构建 stage 记录
    entry = {
        "stage": stage,
        "done": True,
        "at": datetime.now(),
    }
    if args.duration:
        entry["duration_seconds"] = args.duration
    if reviewer_tokens:
        entry["reviewer_tokens"] = reviewer_tokens
    if coach_tokens:
        entry["coach_tokens"] = coach_tokens
    if total_score:
        entry["total_score"] = total_score
    if args.output_md:
        entry["output_md"] = args.output_md

    now = datetime.now()

    # 原子 upsert：更新 stage_history 和顶层字段
    update = {
        "$set": {
            "paper_id": paper_id,
            "workflow": paper_id.split(":")[0] if ":" in paper_id else "unknown",
            "stage": stage,
            "updated_at": now,
        },
        "$push": {"stage_history": entry},
    }

    # 只有第一次写入时才设置 created_at
    doc = db["review_tasks"].find_one({"paper_id": paper_id})
    if not doc:
        update["$set"]["created_at"] = now

    db["review_tasks"].update_one(
        {"paper_id": paper_id},
        update,
        upsert=True,
    )

    print(f"✅ [{paper_id}] {stage} done" +
          (f" ({args.duration}s)" if args.duration else "") +
          (f" (reviewer≈{reviewer_tokens} tokens)" if reviewer_tokens else "") +
          (f" (coach≈{coach_tokens} tokens)" if coach_tokens else "") +
          (f" score={total_score}" if total_score else ""))


def resume_from_breakpoint(paper_id):
    """从断点恢复——打印当前状态"""
    db = get_mongo_client()
    current, done = get_current_stage(db, paper_id)

    if current is None:
        print(f"❌ [{paper_id}] 未找到任何记录")
        sys.exit(1)

    print(f"📍 [{paper_id}] 当前断点: {current}")
    print(f"   已完成: {done}")

    # 找下一个要跑的 stage
    if current in STAGE_ORDER:
        idx = STAGE_ORDER.index(current)
        if current == "completed":
            print("✅ 工作流已全部完成，无需恢复")
        else:
            next_stage = STAGE_ORDER[idx + 1]
            print(f"   下一步: {next_stage}")
    else:
        print(f"⚠️  当前 stage '{current}' 不在标准流程中")

    return current, done


def main():
    parser = argparse.ArgumentParser(description="论文审阅 stage 状态记录器")
    parser.add_argument("paper_id", help="论文 ID，如 personal:2026-04-30-周绪敬")
    parser.add_argument("stage", help=f"stage 名称，可选: {', '.join(STAGE_ORDER)}")
    parser.add_argument("--reviewer-json", help="Reviewer JSON 路径（用于估算 tokens）")
    parser.add_argument("--coach-json", help="Coach JSON 路径（用于估算 tokens）")
    parser.add_argument("--duration", type=float, help="该 stage 耗时（秒）")
    parser.add_argument("--output-md", help="code 阶段输出的 Markdown 路径")
    parser.add_argument("--resume", action="store_true", help="恢复模式：打印当前断点")
    parser.add_argument("--tokens", type=int, dest="manual_tokens", help="手动指定 token 数量")

    args = parser.parse_args()

    if args.resume:
        resume_from_breakpoint(args.paper_id)
        return

    if args.stage not in STAGE_ORDER:
        print(f"ERROR: stage 必须是 {STAGE_ORDER} 之一")
        sys.exit(1)

    # token 覆盖
    if args.manual_tokens:
        tokens = args.manual_tokens
    else:
        _, tokens = load_json_cached(args.reviewer_json or args.coach_json)
        if args.reviewer_json:
            _, tokens = load_json_cached(args.reviewer_json)
        if args.coach_json:
            _, ct = load_json_cached(args.coach_json)
            tokens = (tokens or 0) + ct

    # duration 覆盖
    duration = args.duration

    record_stage(args.paper_id, args.stage, args)


if __name__ == "__main__":
    main()
