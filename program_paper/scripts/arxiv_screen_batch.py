#!/usr/bin/env python3
"""
arxiv_screen_batch.py — 批量对 arXiv 论文做初筛
用法:
    python3 arxiv_screen_batch.py --date 2026-04-30   # 指定日期
    python3 arxiv_screen_batch.py                    # 默认昨天
"""
import json
import sys
import argparse
sys.path.insert(0, '/program/paper/scripts')
from arxiv_db import get_db
from datetime import datetime, timedelta, timezone

def export_papers_for_screening(date_str):
    """从 MongoDB 导出待筛选论文"""
    db = get_db()
    papers = list(db["papers"].find({
        "pipeline_date": date_str,
        "stage": "pending"
    }))
    output = []
    for p in papers:
        output.append({
            "arxiv_id": p["arxiv_id"],
            "title": p["title"],
            "abstract": p["abstract"],
            "search_direction": p.get("search_direction", ""),
        })
    return output

def import_screening_results(date_str, results):
    """把筛选结果写回 MongoDB"""
    db = get_db()
    passed = 0
    failed = 0
    for r in results:
        aid = r["arxiv_id"]
        decision = r["decision"]
        scores = r.get("scores", {})
        total = scores.get("total", 0)
        screen_result = json.dumps(r, ensure_ascii=False)

        update = {
            "screen_score": total,
            "screen_decision": decision,
            "screen_llm_result": screen_result,
            "updated_at": datetime.now(),
        }
        if decision == "pass":
            update["stage"] = "screen_passed"
            update["status"] = "pending"
            passed += 1
        else:
            update["stage"] = "screen_rejected"
            update["status"] = "done"
            failed += 1

        db["papers"].update_one({"_id": aid}, {"$set": update})

    # 更新 arxiv_runs
    db["arxiv_runs"].update_one(
        {"_id": date_str},
        {"$set": {
            "passed_count": passed,
            "failed_count": failed,
            "updated_at": datetime.now(),
            "status": "screen_done" if passed > 0 else "running",
        }}
    )
    return {"passed": passed, "failed": failed}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=str, default=None, help="CST 日期 YYYY-MM-DD，默认昨天")
    args = parser.parse_args()

    # 默认昨天
    if args.date:
        date_str = args.date
    else:
        now_utc = datetime.now(timezone.utc)
        cst_offset = timedelta(hours=8)
        now_cst = now_utc.astimezone(timezone(cst_offset))
        yesterday = now_cst.date() - timedelta(days=1)
        date_str = yesterday.strftime("%Y-%m-%d")

    print(f"📋 初筛任务: {date_str}")

    # 导出论文
    papers = export_papers_for_screening(date_str)
    print(f"待筛选: {len(papers)} 篇")

    if not papers:
        print("无待筛选论文")
        return

    # 保存 JSON
    with open(f"/program/shared/arxiv/screen_input_{date_str}.json", "w") as f:
        json.dump(papers, f, ensure_ascii=False, indent=2)
    print(f"已保存到 /program/shared/arxiv/screen_input_{date_str}.json")

    # 提示 LLM 输入已准备好
    # 实际评分由 Hermes 读取 /program/shared/arxiv/screen_input_*.json 后在对话内完成
    # 结果写入 /program/shared/arxiv/screen_output_*.json
    print(f"\n请在 Hermes 对话内执行初筛:")
    print(f"  读取: /program/shared/arxiv/screen_input_{date_str}.json")
    print(f"  LLM 评分后保存到: /program/shared/arxiv/screen_output_{date_str}.json")
    print(f"  然后运行: python3 -c \"import json;...")
    print(f"             with open('/program/shared/arxiv/screen_output_{date_str}.json') as f:")
    print(f"             results=json.load(f);")
    print(f"             from arxiv_screen_batch import import_screening_results;")
    print(f"             import_screening_results('{date_str}', results)\"")

if __name__ == "__main__":
    main()
