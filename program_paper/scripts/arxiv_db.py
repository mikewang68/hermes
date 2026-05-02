#!/usr/bin/env python3
"""
arxiv_db.py — arxiv 论文审阅流水线的 MongoDB 操作模块

Schema 设计（papers 集合）：
  _id: str, arxiv_id, 主键
  arxiv_id: str, arxiv ID（不含版本号，如 "2604.25917"）
  arxiv_version: str, 完整版本（"2604.25917v1"）
  title: str
  authors: list[str]
  abstract: str
  categories: list[str]
  published: datetime
  published_date: str, "YYYY-MM-DD"，方便按日期查询
  pipeline_date: str, "YYYY-MM-DD"，进入流水线的日期
  search_direction: str, 搜索方向
  stage: str, 当前阶段（见 STAGE_ORDER）
  status: str, pending/in_progress/completed/failed
  stage_history: list[dict], 每阶段完成记录
  files: dict, 文件路径字典
    paper_md: str
    reviewer_json: str
    coach_json: str
    review_md: str
    pdf: str
  total_score: int, 最终评分（reviewer part2 总分）
  reviewer_score: int, 同 total_score（兼容旧字段）
  screen_score: int, 初筛分数
  screen_decision: str, pass/fail
  screen_llm_result: dict, 初筛原始结果
  created_at: datetime
  updated_at: datetime

arxiv_runs 集合（每日任务汇总）：
  _id: str, "YYYY-MM-DD"
  workflow: "arxiv"
  date: str, "YYYY-MM-DD"
  raw_count: int, 原始论文数
  passed_count: int, 初筛通过数
  completed_count: int, 完成审阅数
  failed_count: int
  status: idle/running/completed/crashed
  created_at: datetime
  updated_at: datetime
"""

import os
import json
import re
from datetime import datetime
from typing import Optional

try:
    from pymongo import MongoClient
except ImportError:
    raise ImportError("pymongo not found. Run: uv run --with pymongo python3 arxiv_db.py")


# ===== Stage 定义 =====
STAGE_ORDER = [
    "paper_extracted",
    "screen",
    "reviewer",
    "v1",
    "coach",
    "v2",
    "code",
    "v3",
    "completed",
]

STAGE_SCORE_THRESHOLD = 80  # reviewer 分数 <80 跳过 coach


# ===== MongoDB 连接 =====
def _get_mongo_uri():
    return os.getenv("MONGO_URI", "mongodb://192.168.1.2:27017/?authSource=admin")


def _get_mongo_auth():
    return (
        os.getenv("MONGO_USER", "stock"),
        os.getenv("MONGO_PASS", "681123"),
    )


def get_db():
    uri = _get_mongo_uri()
    user, password = _get_mongo_auth()
    client = MongoClient(uri, username=user, password=password)
    return client["paper_pipeline"]


# ===== 论文 ID 解析 =====
def arxiv_id_to_version(aid: str) -> tuple[str, str]:
    """从 arxiv ID（含或不含版本）提取 (不带版本, 带版本)"""
    m = re.match(r"(\d{4}\.\d{4,5})(v\d+)?$", aid.strip())
    if m:
        base = m.group(1)
        ver = m.group(2) or "v1"
        return base, base + ver
    return aid, aid


def paper_id_to_date(paper_id: str) -> Optional[str]:
    """从 paper_id 提取日期，arxiv 格式如 2604.25917v1"""
    m = re.match(r"(\d{4}\.\d{4,5})", paper_id)
    if m:
        yymm = m.group(1)  # "2604"
        yy = int(yymm[:2]) + 2000
        mm = int(yymm[2:])
        return f"{yy:04d}-{mm:02d}-01"
    return None


# ===== papers 集合操作 =====

def upsert_paper(paper: dict) -> str:
    """
    插入或更新一篇论文（Phase1a 搜索后调用）。
    paper 至少包含: arxiv_id, title, authors, abstract, published, categories, search_direction
    返回 arxiv_id（含版本）
    """
    db = get_db()
    base_id, full_id = arxiv_id_to_version(paper.get("arxiv_id", ""))

    # 解析 published 日期
    pub_raw = paper.get("published", "")
    if isinstance(pub_raw, str):
        try:
            pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
        except ValueError:
            pub_dt = datetime.now()
    else:
        pub_dt = pub_raw

    pub_date = pub_dt.strftime("%Y-%m-%d")
    pipeline_date = datetime.now().strftime("%Y-%m-%d")

    doc = {
        "_id": full_id,
        "arxiv_id": base_id,
        "arxiv_version": full_id,
        "title": paper.get("title", ""),
        "authors": paper.get("authors", []),
        "abstract": paper.get("abstract", ""),
        "categories": paper.get("categories", []),
        "published": pub_dt,
        "published_date": pub_date,
        "pipeline_date": pipeline_date,
        "search_direction": paper.get("search_direction", ""),
        "stage": "pending",
        "status": "pending",
        "stage_history": [],
        "files": {},
        "total_score": None,
        "reviewer_score": None,
        "screen_score": None,
        "screen_decision": None,
        "screen_llm_result": None,
        "created_at": datetime.now(),
        "updated_at": datetime.now(),
    }

    db["papers"].update_one({"_id": full_id}, {"$set": doc}, upsert=True)
    return full_id


def get_paper(arxiv_id: str) -> Optional[dict]:
    """查询单篇论文（优先用带版本的完整 ID）"""
    db = get_db()
    base_id, full_id = arxiv_id_to_version(arxiv_id)
    # 先试完整 ID，再试 base_id
    doc = db["papers"].find_one({"_id": full_id})
    if not doc:
        doc = db["papers"].find_one({"arxiv_id": base_id})
    return doc


def get_papers_by_date(pipeline_date: str, stage: Optional[str] = None,
                       status: Optional[str] = None) -> list:
    """查询指定日期的论文，可选 stage/status 过滤"""
    db = get_db()
    query = {"pipeline_date": pipeline_date}
    if stage:
        query["stage"] = stage
    if status:
        query["status"] = status
    return list(db["papers"].find(query))


def get_pending_papers(limit: int = 20) -> list:
    """获取待处理的论文（按 pipeline_date 倒序）"""
    db = get_db()
    return list(db["papers"].find(
        {"status": {"$in": ["pending", "in_progress"]}}
    ).sort("pipeline_date", -1).limit(limit))


def get_current_stage(doc: dict) -> tuple[Optional[str], list]:
    """从文档获取当前 stage 和已完成列表"""
    history = doc.get("stage_history", [])
    done = [h["stage"] for h in history if h.get("done")]
    current = done[-1] if done else doc.get("stage")
    return current, done


def get_next_stage(current: str) -> Optional[str]:
    """获取下一个要执行的 stage"""
    if current not in STAGE_ORDER:
        return None
    idx = STAGE_ORDER.index(current)
    if idx + 1 < len(STAGE_ORDER):
        return STAGE_ORDER[idx + 1]
    return None


def can_proceed_to_coach(doc: dict) -> bool:
    """判断 reviewer 分数是否够进 coach（≥80）"""
    score = doc.get("total_score") or doc.get("reviewer_score")
    if score is None:
        return False
    try:
        return int(score) >= STAGE_SCORE_THRESHOLD
    except (ValueError, TypeError):
        return False


# ===== stage_history 写入 =====

def record_stage(arxiv_id: str, stage: str,
                 duration_seconds: Optional[float] = None,
                 reviewer_tokens: Optional[int] = None,
                 coach_tokens: Optional[int] = None,
                 total_score: Optional[int] = None,
                 output_md: Optional[str] = None,
                 screen_score: Optional[int] = None,
                 screen_decision: Optional[str] = None,
                 screen_llm_result: Optional[dict] = None,
                 files: Optional[dict] = None,
                 ) -> bool:
    """
    写入单个 stage 完成记录到 papers 集合。
    同时更新顶层 stage / status / reviewer_score / files 等字段。
    """
    db = get_db()

    entry = {
        "stage": stage,
        "done": True,
        "at": datetime.now(),
    }
    if duration_seconds is not None:
        entry["duration_seconds"] = duration_seconds
    if reviewer_tokens is not None:
        entry["reviewer_tokens"] = reviewer_tokens
    if coach_tokens is not None:
        entry["coach_tokens"] = coach_tokens
    if total_score is not None:
        entry["total_score"] = total_score
    if output_md:
        entry["output_md"] = output_md

    now = datetime.now()
    set_fields = {
        "stage": stage,
        "updated_at": now,
    }
    if total_score is not None:
        set_fields["total_score"] = total_score
        set_fields["reviewer_score"] = total_score  # 兼容旧字段
    if screen_score is not None:
        set_fields["screen_score"] = screen_score
    if screen_decision is not None:
        set_fields["screen_decision"] = screen_decision
    if screen_llm_result is not None:
        set_fields["screen_llm_result"] = screen_llm_result
    if files:
        # 合并 files（不覆盖已有非空字段）
        existing = db["papers"].find_one({"_id": arxiv_id}, {"files": 1})
        existing_files = existing.get("files", {}) if existing else {}
        merged = {**existing_files, **files}
        # 用 None 清除旧字段
        for k, v in merged.items():
            if v is None:
                merged.pop(k, None)
        set_fields["files"] = merged

    if stage == "completed":
        set_fields["status"] = "completed"
    elif stage != "pending":
        set_fields["status"] = "in_progress"

    result = db["papers"].update_one(
        {"_id": arxiv_id},
        {
            "$set": set_fields,
            "$push": {"stage_history": entry},
        },
    )
    return result.modified_count > 0 or result.upserted_id is not None


def update_screen_result(arxiv_id: str, score: int, decision: str,
                          llm_result: dict, duration: float = 0) -> bool:
    """记录初筛结果"""
    return record_stage(
        arxiv_id=arxiv_id,
        stage="screen",
        screen_score=score,
        screen_decision=decision,
        screen_llm_result=llm_result,
        duration_seconds=duration,
    )


# ===== arxiv_runs 集合（每日汇总） =====

def upsert_arxiv_run(pipeline_date: str, **kwargs) -> str:
    """创建或更新每日任务汇总记录"""
    db = get_db()
    now = datetime.now()
    defaults = {
        "_id": pipeline_date,
        "workflow": "arxiv",
        "date": pipeline_date,
        "raw_count": 0,
        "passed_count": 0,
        "completed_count": 0,
        "failed_count": 0,
        "status": "running",
        "created_at": now,
        "updated_at": now,
    }
    defaults.update(kwargs)
    db["arxiv_runs"].update_one({"_id": pipeline_date}, {"$set": defaults}, upsert=True)
    return pipeline_date


def get_arxiv_run(pipeline_date: str) -> Optional[dict]:
    """获取每日任务汇总"""
    db = get_db()
    return db["arxiv_runs"].find_one({"_id": pipeline_date})


def refresh_arxiv_run_counts(pipeline_date: str) -> dict:
    """刷新每日任务的 paper 计数"""
    db = get_db()
    raw = db["papers"].count_documents({"pipeline_date": pipeline_date})
    passed = db["papers"].count_documents({"pipeline_date": pipeline_date, "screen_decision": "pass"})
    completed = db["papers"].count_documents({"pipeline_date": pipeline_date, "status": "completed"})
    failed = db["papers"].count_documents({"pipeline_date": pipeline_date, "status": "failed"})

    db["arxiv_runs"].update_one(
        {"_id": pipeline_date},
        {"$set": {
            "raw_count": raw,
            "passed_count": passed,
            "completed_count": completed,
            "failed_count": failed,
            "updated_at": datetime.now(),
        }}
    )
    return {"raw": raw, "passed": passed, "completed": completed, "failed": failed}


# ===== 统计 & 导出 =====

def pipeline_summary(pipeline_date: str) -> dict:
    """返回指定日期的流水线汇总"""
    db = get_db()
    docs = list(db["papers"].find({"pipeline_date": pipeline_date}))

    total = len(docs)
    if total == 0:
        return {"total": 0, "by_stage": {}, "scores": []}

    by_stage = {}
    for d in docs:
        s = d.get("stage", "?")
        by_stage[s] = by_stage.get(s, 0) + 1

    scores = [d.get("total_score") or d.get("reviewer_score")
              for d in docs if d.get("status") == "completed"]
    scores = [s for s in scores if s is not None]

    return {
        "total": total,
        "by_stage": by_stage,
        "completed": len(scores),
        "scores": scores,
        "avg_score": sum(scores) / len(scores) if scores else None,
    }


# ===== 批量操作（Phase1 用） =====

def bulk_upsert_papers(papers: list) -> list:
    """批量插入论文，返回实际插入/更新的 ID 列表"""
    ids = []
    for p in papers:
        rid = upsert_paper(p)
        ids.append(rid)
    return ids


# ===== 初筛结果批量更新 =====

def bulk_update_screen_results(pipeline_date: str, results: list[dict],
                                output_dir: str = "/program/shared/arxiv") -> dict:
    """
    批量更新初筛结果到 MongoDB，并保存 pass.json。

    results: [{"arxiv_id": "...", "score": int, "decision": "pass"|"fail",
               "novelty": int, "significance": int, "soundness": int, "clarity": int,
               "reason": str, "llm_result": {...}}, ...]

    返回: {"passed": N, "failed": M, "pass_ids": [...], "pass_path": "...", "all_path": "..."}
    """
    import os, json
    os.makedirs(output_dir, exist_ok=True)

    passed_docs = []
    passed_ids = []
    passed_count = 0
    failed_count = 0

    for r in results:
        arxiv_id = r.get("arxiv_id", "")
        if not arxiv_id:
            continue

        base_id, full_id = arxiv_id_to_version(arxiv_id)

        # 构建 llm_result 存储
        llm_result = r.get("llm_result", {})
        llm_result.update({
            "novelty": r.get("novelty", 0),
            "significance": r.get("significance", 0),
            "soundness": r.get("soundness", 0),
            "clarity": r.get("clarity", 0),
            "reason": r.get("reason", ""),
        })

        ok = update_screen_result(
            arxiv_id=base_id,
            score=r.get("score", 0),
            decision=r.get("decision", "fail"),
            llm_result=llm_result,
            duration=r.get("duration", 0),
        )

        if ok and r.get("decision") == "pass":
            passed_count += 1
            passed_ids.append(base_id)
            # 获取论文详情用于 pass.json
            doc = get_paper(base_id)
            if doc:
                passed_docs.append({
                    "arxiv_id": doc.get("arxiv_id", base_id),
                    "arxiv_version": doc.get("arxiv_version", ""),
                    "title": doc.get("title", ""),
                    "abstract": doc.get("abstract", ""),
                    "authors": doc.get("authors", []),
                    "categories": doc.get("categories", []),
                    "published": str(doc.get("published", "")),
                    "search_direction": doc.get("search_direction", ""),
                    "screen_score": r.get("score", 0),
                    "screen_decision": r.get("decision", "fail"),
                })
        elif ok:
            failed_count += 1

    # 刷新每日统计
    refresh_arxiv_run_counts(pipeline_date)

    # 保存 pass.json
    pass_path = os.path.join(output_dir, f"{pipeline_date}_pass.json")
    with open(pass_path, "w", encoding="utf-8") as f:
        json.dump(passed_docs, f, ensure_ascii=False, indent=2)

    # 保存 all.json（所有结果）
    all_path = os.path.join(output_dir, f"{pipeline_date}_screen_results.json")
    with open(all_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)

    print(f"✅ 初筛完成: 通过 {passed_count} 篇，失败 {failed_count} 篇")
    print(f"📄 pass.json: {pass_path}")
    print(f"📄 screen_results.json: {all_path}")

    return {
        "passed": passed_count,
        "failed": failed_count,
        "pass_ids": passed_ids,
        "pass_path": pass_path,
        "all_path": all_path,
    }


# ===== CLI 测试 =====
if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法: python3 arxiv_db.py <arxiv_id>")
        sys.exit(1)

    arxiv_id = sys.argv[1]
    doc = get_paper(arxiv_id)
    if doc:
        print(f"✅ 找到: {doc['_id']}")
        print(f"   stage={doc.get('stage')}, status={doc.get('status')}")
        print(f"   score={doc.get('total_score') or doc.get('reviewer_score')}")
        print(f"   files={doc.get('files')}")
        print(f"   stage_history={len(doc.get('stage_history', []))} entries")
    else:
        print(f"❌ 未找到: {arxiv_id}")
