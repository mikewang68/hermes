#!/usr/bin/env python3
"""
arxiv_phase1.py — 每日 arXiv 论文审阅 Phase1：搜索 + 初筛

Usage:
    python3 arxiv_phase1.py [date]
    python3 arxiv_phase1.py 2026-04-29

Phase1a: arXiv API 搜索（5方向 × 50篇）
Phase1b: LLM 初筛（≥8分通过）
"""

import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta
from typing import Optional

# 本模块
from arxiv_db import (
    upsert_paper, bulk_upsert_papers, update_screen_result,
    upsert_arxiv_run, get_arxiv_run, refresh_arxiv_run_counts,
    arxiv_id_to_version, get_paper, get_papers_by_date,
    STAGE_ORDER,
)

# ============ 配置 ============

SEARCH_DIRECTIONS = [
    {
        "name": "机器学习",
        "categories": ["cs.LG"],
        "query": None,
    },
    {
        "name": "大模型",
        "categories": ["cs.CL"],
        "query": None,
    },
    {
        "name": "区块链",
        "categories": ["cs.CR"],
        "query": "blockchain OR distributed ledger OR DeFi OR smart contract",
    },
    {
        "name": "量化交易",
        "categories": ["q-fin.TR", "q-fin.ST", "q-fin.PM"],
        "query": None,
    },
    {
        "name": "数字资产安全",
        "categories": ["cs.CR"],
        "query": "cryptocurrency security OR LLM security OR prompt injection",
    },
]

MAX_PAPERS_PER_DIRECTION = 50
ARXIV_API_URL = "http://export.arxiv.org/api/query"


def get_today_date() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def get_yesterday_date() -> str:
    return (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")


# ============ Phase1a: arXiv API ============

def fetch_arxiv_by_category(category: str, query: Optional[str],
                              max_results: int = 50,
                              days_back: int = 1) -> list:
    """
    从 arXiv API 获取最近 days_back 天内更新的论文。
    query: 额外搜索词（可选）
    """
    # 构建日期范围（UTC）
    date_to = datetime.utcnow()
    date_from = date_to - timedelta(days=days_back)
    date_from_str = date_from.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_to_str = date_to.strftime("%Y-%m-%dT%H:%M:%SZ")

    # 构建查询
    parts = [f"cat:{category}"]
    if query:
        parts.append(f"({query})")
    parts.append(f"submittedDate:[{date_from_str} TO {date_to_str}]")
    search_query = " AND ".join(parts)

    params = urllib.parse.urlencode({
        "search_query": search_query,
        "start": 0,
        "max_results": max_results,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    })

    url = f"{ARXIV_API_URL}?{params}"
    print(f"  🔍 {category}: {url[:100]}...")

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read().decode("utf-8")
    except Exception as e:
        print(f"  ❌ API 错误: {e}")
        return []

    # 解析 XML（极简解析，不依赖外部库）
    papers = []
    entries = data.split("<entry>")
    for entry in entries[1:]:  # 跳过 <feed>
        try:
            paper = parse_entry(entry)
            if paper:
                papers.append(paper)
        except Exception:
            continue

    print(f"  ✅ 获取 {len(papers)} 篇")
    return papers


def parse_entry(xml: str) -> Optional[dict]:
    """从 arXiv Atom 条目 XML 片段解析论文信息"""
    import re

    def extract(tag):
        m = re.search(f"<{tag}[^>]*>(.*?)</{tag}>", xml, re.DOTALL)
        return m.group(1).strip() if m else ""

    def extract_authors():
        authors = []
        for m in re.finditer(r"<author>\s*<name>(.*?)</name>", xml):
            authors.append(m.group(1).strip())
        return authors

    def extract_categories():
        cats = []
        for m in re.finditer(r"<category[^>]*term=\"([^\"]+)\"", xml):
            cats.append(m.group(1))
        return cats

    def extract_arxiv_id():
        m = re.search(r"<id>(.*?arxiv.*?)</id>", xml, re.IGNORECASE)
        if not m:
            return None
        url = m.group(1).strip()
        # http://arxiv.org/abs/2301.12345v2 → 2301.12345v2
        m2 = re.search(r"(\d{4}\.\d{4,5}v?\d*)", url)
        return m2.group(1) if m2 else None

    arxiv_id = extract_arxiv_id()
    if not arxiv_id:
        return None

    return {
        "arxiv_id": arxiv_id,
        "title": extract("title").replace("\n", " "),
        "authors": extract_authors(),
        "abstract": extract("summary").replace("\n", " "),
        "published": extract("published"),
        "categories": extract_categories(),
    }


def search_all_directions(days_back: int = 1) -> tuple[list, dict]:
    """
    搜索所有方向，返回 (所有论文, 方向统计)
    """
    all_papers = []
    seen_ids = set()
    direction_stats = {}

    for direction in SEARCH_DIRECTIONS:
        name = direction["name"]
        cats = direction["categories"]
        query = direction["query"]

        direction_papers = []
        for cat in cats:
            papers = fetch_arxiv_by_category(cat, query, MAX_PAPERS_PER_DIRECTION, days_back)
            direction_papers.extend(papers)
            time.sleep(10)  # 防 429

        # 去重
        unique = []
        for p in direction_papers:
            base, _ = arxiv_id_to_version(p["arxiv_id"])
            if base not in seen_ids:
                seen_ids.add(base)
                p["arxiv_id"] = base  # 统一用不带版本的 ID
                p["search_direction"] = name
                unique.append(p)

        direction_stats[name] = len(unique)
        all_papers.extend(unique)
        print(f"  📂 [{name}] 去重后: {len(unique)} 篇")

    return all_papers, direction_stats


# ============ Phase1b: LLM 初筛 ============

def get_reviewer_prompt_path() -> str:
    # 优先用 OBSIDIAN_PROMPTS 环境变量
    prompts_dir = os.environ.get(
        "OBSIDIAN_PROMPTS",
        "/obsidian/00_Auxiliary/03_Prompt"
    )
    return os.path.join(prompts_dir, "reviewer-prompt.md")


def load_prompt(name: str) -> str:
    """加载 prompt 文件"""
    prompts = {
        "screen": "/obsidian/00_Auxiliary/03_Prompt/screen-prompt.md",
        "reviewer": "/obsidian/00_Auxiliary/03_Prompt/reviewer-prompt.md",
        "coach": "/obsidian/00_Auxiliary/03_Prompt/coach-prompt.md",
    }
    path = prompts.get(name, name)
    if not os.path.exists(path):
        # 尝试 search in common paths
        for base in ["/obsidian", "/program"]:
            candidate = os.path.join(base, "00_Auxiliary/03_Prompt", os.path.basename(path))
            if os.path.exists(candidate):
                return open(candidate).read()
        raise FileNotFoundError(f"Prompt 不存在: {path}")
    return open(path).read()


def screen_score_to_decision(score: int) -> str:
    return "pass" if score >= 8 else "fail"


# ============ 主流程 ============

def run_phase1a(pipeline_date: str, days_back: int = 1) -> tuple[list, dict]:
    """Phase1a: 搜索 arXiv"""
    print(f"\n{'='*60}")
    print(f"📡 Phase1a: arXiv 搜索（近 {days_back} 天）")
    print(f"{'='*60}")

    papers, stats = search_all_directions(days_back)
    print(f"\n✅ 共获取 {len(papers)} 篇论文（去重后）")

    # 写入 MongoDB
    ids = bulk_upsert_papers(papers)
    print(f"✅ 写入 MongoDB papers 集合: {len(ids)} 篇")

    # 更新每日汇总
    upsert_arxiv_run(pipeline_date, raw_count=len(papers), status="running")
    refresh_arxiv_run_counts(pipeline_date)

    return papers, stats


def run_phase1b(pipeline_date: str, limit: int = 50) -> dict:
    """
    Phase1b: LLM 初筛（≥8分通过）
    注意：这里只更新 screen 结果到 MongoDB，不在这里调用 LLM。
    LLM 调用由 Hermes 主对话完成，这里只负责结果写入。
    """
    print(f"\n{'='*60}")
    print(f"🎯 Phase1b: LLM 初筛（最多 {limit} 篇）")
    print(f"{'='*60}")
    print("⚠️  初筛需在 Hermes 对话中手动触发，这里只做结果写入。")

    # 统计现状
    docs = get_papers_by_date(pipeline_date, status="pending")
    total = len(docs)
    screened = sum(1 for d in docs if d.get("screen_decision"))
    print(f"   待初筛: {total} 篇，已完成: {screened} 篇")

    refresh_arxiv_run_counts(pipeline_date)
    return {"total": total, "screened": screened}


# ============ 批量写入初筛结果（供 Hermes 调用后写入）============

def save_screen_results(pipeline_date: str, results: list[dict]) -> dict:
    """
    批量写入初筛结果。
    results: [{"arxiv_id": "...", "score": 9, "decision": "pass", "llm_result": {...}}, ...]
    """
    passed = 0
    failed = 0
    for r in results:
        arxiv_id = r.get("arxiv_id")
        if not arxiv_id:
            continue
        _, full_id = arxiv_id_to_version(arxiv_id)
        ok = update_screen_result(
            arxiv_id=full_id,
            score=r.get("score", 0),
            decision=r.get("decision", "fail"),
            llm_result=r.get("llm_result", {}),
            duration=r.get("duration", 0),
        )
        if ok and r.get("decision") == "pass":
            passed += 1
        elif ok:
            failed += 1

    refresh_arxiv_run_counts(pipeline_date)
    print(f"✅ 初筛结果写入完成: 通过 {passed} 篇，失败 {failed} 篇")
    return {"passed": passed, "failed": failed}


# ============ CLI ============

def main():
    parser = argparse.ArgumentParser(description="arxiv_phase1: 搜索 + 初筛")
    parser.add_argument("date", nargs="?", default=get_today_date(),
                        help="Pipeline 日期（YYYY-MM-DD），默认今天")
    parser.add_argument("--days-back", type=int, default=1,
                        help="搜索最近几天内的论文（默认1）")
    parser.add_argument("--phase1a-only", action="store_true",
                        help="只跑 Phase1a（搜索）")
    parser.add_argument("--phase1b-only", action="store_true",
                        help="只跑 Phase1b（初筛，写入结果）")
    args = parser.parse_args()

    pipeline_date = args.date

    if args.phase1a_only or (not args.phase1a_only and not args.phase1b_only):
        papers, stats = run_phase1a(pipeline_date, args.days_back)

    if args.phase1b_only or (not args.phase1a_only and not args.phase1b_only):
        run_phase1b(pipeline_date)

    # 最终汇总
    run = get_arxiv_run(pipeline_date)
    if run:
        print(f"\n📊 每日汇总:")
        print(f"   日期: {run.get('date')}")
        print(f"   原始论文: {run.get('raw_count')}")
        print(f"   通过初筛: {run.get('passed_count')}")
        print(f"   完成审阅: {run.get('completed_count')}")
        print(f"   失败: {run.get('failed_count')}")
        print(f"   状态: {run.get('status')}")


if __name__ == "__main__":
    main()
