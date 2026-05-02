#!/usr/bin/env python3
"""
arxiv_search.py — arXiv 论文搜索，写入 MongoDB（替代 search_arxiv_24h.py）

用法:
    python3 arxiv_search.py                  # 搜索昨天，输出 MongoDB
    python3 arxiv_search.py --date 2026-04-30  # 搜索指定日期
    python3 arxiv_search.py --dry-run         # 只搜不入库，查看数量
"""

import urllib.request
import urllib.parse
import json
import time
import xml.etree.ElementTree as ET
import argparse
from datetime import datetime, timedelta, timezone
from collections import Counter

try:
    from pymongo import MongoClient
except ImportError:
    print("ERROR: pymongo not found. Run: uv run --with pymongo python3 arxiv_search.py")
    import sys; sys.exit(1)

# ========== 配置 ==========

MONGO_URI = "mongodb://stock:681123@192.168.1.2:27017/admin"
MONGO_DB = "paper_pipeline"

CATEGORIES = [
    ("cs.LG", "机器学习", None),
    ("cs.CL", "大模型", None),
    ("cs.CR", "区块链", "blockchain OR distributed ledger OR DeFi OR decentralized finance OR smart contract"),
    ("q-fin.TR", "量化交易", None),
    ("q-fin.ST", "量化交易", None),
    ("q-fin.PM", "量化交易", None),
    ("cs.CR", "数字资产安全", "cryptocurrency OR crypto-asset OR token OR wallet OR digital asset OR LLM security OR large language model security OR prompt injection OR AI safety"),
]

QUERY_DELAY = 12  # 秒（防 429）
MAX_RESULTS = 100


# ========== MongoDB ==========

def get_db():
    client = MongoClient(MONGO_URI, username=MONGO_USER, password=MONGO_PASS)
    return client[MONGO_DB]


def arxiv_base_id(aid: str) -> str:
    """提取不带版本的 arxiv ID"""
    if "v" in aid:
        return aid.rsplit("v", 1)[0]
    return aid


# ========== 日期窗口 ==========

def compute_date_window(target_date_str: str = None):
    """
    计算 arXiv 查询日期窗口。
    target_date: "YYYY-MM-DD" 格式，为 CST 日期（前一天 00:00 CST ~ 当天 00:00 CST）
    返回: (DATE_FROM_YYYYMMDD, DATE_TO_YYYYMMDD, date_str, window_desc, pub_date_from, pub_date_to)
    """
    now_utc = datetime.now(timezone.utc)
    cst_offset = timedelta(hours=8)
    now_cst = now_utc.astimezone(timezone(cst_offset))

    if target_date_str:
        target = datetime.strptime(target_date_str, "%Y-%m-%d").date()
        today_date = now_cst.date()
        if target > today_date:
            raise ValueError(f"--date 不能是未来日期: {target_date_str}")
        # 搜索 target_date 00:00 CST ~ (target+1)_00:00 CST
        # = target-1 16:00 UTC ~ target 16:00 UTC
        pub_from = datetime(target.year, target.month, target.day, 16, 0, 0, tzinfo=timezone.utc) - timedelta(days=1)
        pub_to   = datetime(target.year, target.month, target.day, 16, 0, 0, tzinfo=timezone.utc)
        date_str = target_date_str
        window_desc = f"{target_date_str} 00:00~23:59 CST"
    else:
        # 默认昨天
        yesterday = now_cst.date() - timedelta(days=1)
        date_str = yesterday.strftime("%Y-%m-%d")
        # 昨天 00:00 CST = 前天 16:00 UTC
        pub_from = datetime(yesterday.year, yesterday.month, yesterday.day, 16, 0, 0, tzinfo=timezone.utc) - timedelta(days=1)
        pub_to   = datetime(yesterday.year, yesterday.month, yesterday.day, 16, 0, 0, tzinfo=timezone.utc)
        window_desc = f"最近24小时（手动模式）"

    date_from = pub_from.strftime("%Y%m%d")
    date_to   = pub_to.strftime("%Y%m%d")
    pub_date_from = pub_from.strftime("%Y-%m-%d")
    pub_date_to   = pub_to.strftime("%Y-%m-%d")

    return date_from, date_to, date_str, window_desc, pub_date_from, pub_date_to


# ========== arXiv API ==========

def fetch_arxiv(query: str, max_results: int = 100, max_retries: int = 5):
    base_url = "https://export.arxiv.org/api/query"
    params = {
        "search_query": query,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": max_results,
    }
    url = f"{base_url}?{urllib.parse.urlencode(params)}"
    delays = [2, 4, 8, 16, 32]
    last_err = None
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; arxiv_search.py/1.0)"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429 and attempt < max_retries - 1:
                delay = delays[attempt]
                print(f"     429 限速，{delay}s 后重试（第 {attempt+1}/{max_retries} 次）...")
                time.sleep(delay)
                continue
            raise
    raise last_err


def parse_entries(xml_data: str) -> list:
    root = ET.fromstring(xml_data)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    papers = []
    for entry in root.findall("atom:entry", ns):
        def T(tag):
            e = entry.find(f"atom:{tag}", ns)
            return e.text.strip().replace("\n", " ") if e is not None else ""
        def A():
            return [a.find("atom:name", ns).text or "" for a in entry.findall("atom:author", ns)]
        def C():
            return [c.get("term") or "" for c in entry.findall("atom:category", ns)]
        link = entry.find("atom:id", ns)
        link_text = link.text if link is not None else ""
        arxiv_id = link_text.rstrip("/").split("/")[-1] if link_text else ""
        papers.append({
            "arxiv_id": arxiv_id,
            "title": T("title"),
            "published": T("published"),
            "summary": T("summary"),
            "authors": A(),
            "categories": C(),
            "link": link_text,
        })
    return papers


# ========== 主流程 ==========

def search_and_save(target_date: str = None, dry_run: bool = False):
    date_from, date_to, date_str, window_desc, pub_date_from, pub_date_to = compute_date_window(target_date)

    print(f"{'='*60}")
    print(f"📡 arXiv 搜索")
    print(f"   日期: {date_str}")
    print(f"   窗口: {window_desc}")
    print(f"   UTC: {date_from} ~ {date_to}")
    print(f"   CST论文过滤: {pub_date_from} ~ {pub_date_to}")
    print(f"{'='*60}")

    # === Phase1a: 搜索 ===
    all_raw = []
    raw_by_direction = {}
    for i, (cat, name, keywords) in enumerate(CATEGORIES):
        query = f"cat:{cat}" + (f" AND ({keywords})" if keywords else "")
        print(f"\n🔍 [{name}] {cat}: {query[:70]}...")
        try:
            xml = fetch_arxiv(query, MAX_RESULTS)
            papers = parse_entries(xml)
            # CST 日期过滤
            filtered = [p for p in papers if pub_date_from <= p["published"][:10] <= pub_date_to]
            raw_by_direction[name] = len(filtered)
            all_raw.extend(filtered)
            print(f"   ✅ {len(filtered)} 篇（从 {len(papers)} 篇中过滤）")
        except Exception as e:
            raw_by_direction[name] = 0
            print(f"   ❌ {e}")
        if i + 1 < len(CATEGORIES):
            time.sleep(QUERY_DELAY)

    # === 去重（按 base ID）===
    seen = {}
    unique = []
    for p in all_raw:
        base = arxiv_base_id(p["arxiv_id"])
        if base not in seen:
            seen[base] = True
            # 补 search_direction（同一篇可能多个方向）
            unique.append(p)

    dedup_count = len(unique)
    raw_count = len(all_raw)

    print(f"\n{'='*60}")
    print(f"📊 搜索结果")
    print(f"   原始论文: {raw_count} 篇")
    print(f"   去重后:   {dedup_count} 篇")
    print(f"   各方向: {dict(raw_by_direction)}")

    if dry_run:
        print(f"\n⚠️  Dry Run，不写入 MongoDB")
        return {"raw": raw_count, "dedup": dedup_count, "by_direction": raw_by_direction}

    # === 写入 MongoDB ===
    db = get_db()
    now = datetime.now()

    # 写入每篇论文
    # 收集每篇论文对应的方向（按 base ID 去重时记录）
    base_to_direction = {}
    for p in unique:
        base = arxiv_base_id(p["arxiv_id"])
        # 找第一个匹配的方向
        for cat, name, keywords in CATEGORIES:
            query = f"cat:{cat}" + (f" AND ({keywords})" if keywords else "")
            # 用 categories 匹配（不完美，但可行）
            if any(cat in p.get("categories", []) for cat, _, _ in CATEGORIES):
                base_to_direction[base] = name
                break

    dir_counter = Counter()
    for p in unique:
        # 同一 base ID 可能出现多次（不同版本），保留最新版本
        base = arxiv_base_id(p["arxiv_id"])
        # 用 base ID 作为 _id，版本信息存入 arxiv_version
        full_id = p["arxiv_id"]  # 含版本
        ver_match = p["arxiv_id"].rsplit("v", 1) if "v" in p["arxiv_id"] else [p["arxiv_id"], "v1"]
        arxiv_version = ver_match[1] if len(ver_match) > 1 else "v1"

        pub_dt = datetime.fromisoformat(p["published"].replace("Z", "+00:00"))

        # 确定方向
        direction = base_to_direction.get(base, "")

        doc = {
            "_id": base,
            "arxiv_id": base,
            "arxiv_version": full_id,
            "title": p["title"],
            "authors": p["authors"],
            "abstract": p["summary"],
            "categories": p["categories"],
            "published": pub_dt,
            "published_date": pub_dt.strftime("%Y-%m-%d"),
            "pipeline_date": date_str,
            "search_direction": direction,
            "stage": "pending",
            "status": "pending",
            "stage_history": [],
            "files": {},
            "total_score": None,
            "reviewer_score": None,
            "screen_score": None,
            "screen_decision": None,
            "screen_llm_result": None,
            "created_at": now,
            "updated_at": now,
        }
        db["papers"].update_one({"_id": base}, {"$set": doc}, upsert=True)
        dir_counter[direction] += 1

    # === 更新 arxiv_runs ===
    run = {
        "_id": date_str,
        "workflow": "arxiv",
        "date": date_str,
        "raw_count": raw_count,
        "dedup_count": dedup_count,
        "direction_counts": dict(raw_by_direction),
        "passed_count": 0,
        "completed_count": 0,
        "failed_count": 0,
        "status": "running",
        "created_at": now,
        "updated_at": now,
    }
    db["arxiv_runs"].update_one({"_id": date_str}, {"$set": run}, upsert=True)

    # === 保存 JSON 文件 ===
    output_dir = "/program/shared/arxiv"
    import os
    os.makedirs(output_dir, exist_ok=True)

    # 构建带方向信息的完整论文列表
    papers_for_json = []
    for p in unique:
        base = arxiv_base_id(p["arxiv_id"])
        direction = base_to_direction.get(base, "")
        papers_for_json.append({
            "arxiv_id": base,
            "arxiv_version": p["arxiv_id"],
            "title": p["title"],
            "abstract": p["summary"],
            "authors": p["authors"],
            "categories": p["categories"],
            "published": p["published"],
            "search_direction": direction,
            "pipeline_date": date_str,
        })

    # all_papers.json — 全部论文
    all_path = os.path.join(output_dir, f"{date_str}_all_papers.json")
    with open(all_path, "w", encoding="utf-8") as f:
        json.dump(papers_for_json, f, ensure_ascii=False, indent=2)
    print(f"\n📄 已保存: {all_path} ({len(papers_for_json)} 篇)")

    # === 验证 ===
    saved = db["papers"].count_documents({"pipeline_date": date_str})
    run_check = db["arxiv_runs"].find_one({"_id": date_str})

    print(f"\n✅ 已写入 MongoDB")
    print(f"   papers 集合: {saved} 篇")
    print(f"   arxiv_runs: {run_check['_id']} raw={run_check['raw_count']} dedup={run_check['dedup_count']}")
    print(f"   各方向: {dict(dir_counter)}")

    return {"raw": raw_count, "dedup": dedup_count, "by_direction": dict(dir_counter), "all_path": all_path}


# ========== CLI ==========

def main():
    parser = argparse.ArgumentParser(description="arXiv 论文搜索 → MongoDB")
    parser.add_argument("--date", type=str, default=None, help="指定 CST 日期（YYYY-MM-DD），默认昨天")
    parser.add_argument("--dry-run", action="store_true", help="只搜不入库")
    args = parser.parse_args()

    result = search_and_save(args.date, args.dry_run)
    print(f"\n{'='*60}")
    print(f"🎉 完成：raw={result['raw']}, dedup={result['dedup']}")


if __name__ == "__main__":
    main()
