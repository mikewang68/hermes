#!/usr/bin/env python3
"""
每日 arxiv pipeline 脚本 — 支持断点续跑
用法: python3 /program/paper/scripts/arxiv_daily.py <date>
  date: YYYY-MM-DD (默认昨天)
  脚本会自动查询 MongoDB，按 stage 分阶段执行/跳过
"""
import json, os, sys, subprocess, glob, re
from datetime import datetime, timedelta

# ========== 常量 ==========
DATE = sys.argv[1] if len(sys.argv) > 1 else (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
BASE = f"/program/shared/arxiv/{DATE}"
PASS_JSON = f"/program/shared/arxiv/{DATE}_pass.json"
OBSIDIAN_VAULT = "/obsidian"
FIRECRAWL_URL = "http://192.168.1.2:8080/v1/scrape"
FIRECRAWL_DELAY = 4
MONGODB_URI = "mongodb://stock:681123@192.168.1.2:27017/admin"

def mongo(cmd):
    """执行 MongoDB 命令，返回结果列表或单个文档"""
    script = f"""
import sys
sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient
from datetime import datetime
client = MongoClient('{MONGODB_URI}')
db = client['paper_pipeline']
{cmd}
"""
    result = subprocess.run(['python3', '-c', script], capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  MongoDB error: {result.stderr[:200]}")
        return None
    try:
        return json.loads(result.stdout)
    except:
        return result.stdout.strip()

def mongo_write(cmd):
    script = f"""
import sys
sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient
from datetime import datetime
client = MongoClient('{MONGODB_URI}')
db = client['paper_pipeline']
{cmd}
"""
    result = subprocess.run(['python3', '-c', script], capture_output=True, text=True)
    return result.returncode == 0, result.stdout.strip()

def get_papers(stage_filter=None, pipeline_date=None):
    """查询论文列表"""
    q = {}
    if pipeline_date:
        q['pipeline_date'] = pipeline_date
    if stage_filter:
        if isinstance(stage_filter, list):
            q['stage'] = {'$in': stage_filter}
        else:
            q['stage'] = stage_filter
    result = mongo(f"""
docs = list(db.papers.find({q}, {{'arxiv_id':1,'title':1,'stage':1,'total_score':1,'v3':1}}).sort('arxiv_id',1))
print(json.dumps([{{'arxiv_id':d['arxiv_id'],'title':d.get('title',''),'stage':d['stage'],'total_score':d.get('total_score'),'v3':d.get('v3')}} for d in docs]))
""")
    if result and isinstance(result, list):
        return result
    return []

def get_status():
    """获取当前各阶段数量"""
    result = mongo(f"""
docs = list(db.papers.find({{'pipeline_date':'{DATE}'}}))
from collections import Counter
c = Counter(d.get('stage','?') for d in docs)
total = len(docs)
print(json.dumps({{'total':total, 'stages':dict(c)}}))
""")
    return result or {}

def update_arxiv_runs(**kwargs):
    """更新 arxiv_runs"""
    set_fields = {k: v for k, v in kwargs.items() if v is not None}
    set_fields['updated_at'] = 'datetime.now()'
    ok, out = mongo_write(f"""
result = db.arxiv_runs.update_one(
    {{'date':'{DATE}'}},
    {{'$set': {set_fields}}},
    upsert=True
)
print(f'matched={{result.matched_count}}, modified={{result.modified_count}}')
""")
    return ok

# ========== Phase 1a: 搜索入库 ==========
def phase1a():
    print(f"\n{'='*60}")
    print(f"[Phase 1a] 搜索 arxiv 论文入库")
    print(f"{'='*60}")
    status = get_status()
    if status.get('total', 0) > 0:
        print(f"  已入库 {status['total']} 篇，跳过 Phase 1a")
        update_arxiv_runs(phase1a_done=True)
        return
    # 运行搜索脚本（后台防超时）
    print("  运行 arxiv_search.py ...")
    result = subprocess.run(
        ['python3', '/program/paper/scripts/arxiv_search.py', '--date', DATE],
        capture_output=True, text=True, timeout=300
    )
    if result.returncode == 0:
        # 保存 all_papers.json
        all_json = f"/program/shared/arxiv/{DATE}_all_papers.json"
        docs = get_papers(pipeline_date=DATE)
        with open(all_json, 'w') as f:
            json.dump({'date': DATE, 'total': len(docs), 'papers': docs}, f, ensure_ascii=False, indent=2)
        print(f"  ✅ Phase 1a 完成: {len(docs)} 篇")
        update_arxiv_runs(phase1a_done=True, raw_count=len(docs))
    else:
        print(f"  ⚠️ Phase 1a 失败: {result.stderr[:200]}")

# ========== Phase 1b: 初筛评分 ==========
def phase1b():
    print(f"\n{'='*60}")
    print(f"[Phase 1b] LLM 初筛评分（≥8分通过）")
    print(f"{'='*60}")
    # 查询 screen_rejected 和 screen_passed 总数
    docs = get_papers(pipeline_date=DATE)
    total = len(docs)
    screened = sum(1 for d in docs if d['stage'] in ('screen_passed', 'screen_rejected'))
    if screened >= total and total > 0:
        print(f"  已完成筛选，跳过 Phase 1b")
        return
    pending = [d for d in docs if d['stage'] not in ('screen_passed', 'screen_rejected')]
    print(f"  待筛选: {len(pending)} 篇")
    print(f"  ⚠️ Phase 1b 需要 LLM 评分，请在 Hermes 对话中手动处理")
    print(f"  或将 {DATE}_all_papers.json 发送给 LLM 批量评分")

# ========== Phase 2a: 下载 paper.md ==========
def phase2a():
    print(f"\n{'='*60}")
    print(f"[Phase 2a] 下载 paper.md (Firecrawl)")
    print(f"{'='*60}")
    # 读取 pass.json（Phase1b 通过的论文）
    if not os.path.exists(PASS_JSON):
        print(f"  ⚠️ pass.json 不存在，请先运行 Phase 1b")
        return
    with open(PASS_JSON) as f:
        pass_data = json.load(f)
    passed_list = pass_data.get('passed', []) if isinstance(pass_data, dict) else pass_data

    os.makedirs(BASE, exist_ok=True)
    done, fail = 0, 0
    for item in passed_list:
        aid = item.get('arxiv_id')
        if not aid:
            continue
        paper_dir = f"{BASE}/{aid}"
        pm = f"{paper_dir}/paper.md"
        if os.path.exists(pm) and os.path.getsize(pm) > 500:
            continue  # 已下载
        os.makedirs(paper_dir, exist_ok=True)
        payload = json.dumps({
            'url': f'https://arxiv.org/abs/{aid}',
            'delay': FIRECRAWL_DELAY
        }).encode()
        req = subprocess.run(
            ['curl', '-s', '-X', 'POST', FIRECRAWL_URL,
             '-H', 'Content-Type: application/json', '-d', payload],
            capture_output=True, text=True
        )
        try:
            rd = json.loads(req.stdout)
            content = rd.get('content', '')
            if content and len(content) > 200:
                with open(pm, 'w') as f:
                    f.write(content)
                done += 1
            else:
                fail += 1
        except:
            fail += 1
        subprocess.run(['sleep', '0.5'])

    print(f"  ✅ Phase 2a 完成: 新下载 {done} 篇, 失败 {fail} 篇")
    update_arxiv_runs(phase2a_done=True)

def sync_local_to_mongo():
    """扫描本地目录，同步 reviewer/coach/completed 状态到 MongoDB"""
    import glob
    dirs = glob.glob(f"{BASE}/*/")

    def _stage_of(dir_path):
        review_md  = os.path.join(dir_path, "review.md")
        coach_json = os.path.join(dir_path, "coach.json")
        reviewer_json = os.path.join(dir_path, "reviewer.json")
        # 优先级: completed > coach_done > reviewer_done
        if os.path.exists(review_md):
            return "completed", review_md
        if os.path.exists(coach_json):
            return "coach_done", coach_json
        if os.path.exists(reviewer_json):
            return "reviewer_done", reviewer_json
        return None, None

    updated = {"reviewer_done": 0, "coach_done": 0, "completed": 0}
    for d in dirs:
        aid = os.path.basename(d.rstrip("/"))
        stage, fpath = _stage_of(d)
        if not stage:
            continue
        score = None
        if fpath and os.path.exists(fpath):
            try:
                with open(fpath) as f:
                    data = json.load(f)
                    score = data.get("total_score") or data.get("reviewer_score")
            except:
                pass
        # 写 MongoDB（用 mongo_write 避免路径问题）
        set_stage = {"stage": stage}
        if score is not None:
            set_stage["total_score"] = score
            set_stage["reviewer_score"] = score
        if stage == "completed":
            set_stage["status"] = "completed"
        ok, _ = mongo_write(f"""
result = db.papers.update_one(
    {{'_id':'{aid}'}},
    {{'$set': {set_stage}}}
)
print(f'matched={{result.matched_count}}')
""")
        if ok:
            updated[stage] = updated.get(stage, 0) + 1
    return updated


# ========== Phase 2b: Reviewer ==========
def phase2b():
    print(f"\n{'='*60}")
    print(f"[Phase 2b] Reviewer 审阅")
    print(f"{'='*60}")
    docs = get_papers(stage_filter='screen_passed')
    done = get_papers(stage_filter=['reviewer_done', 'reviewer_skipped', 'coach_done', 'completed'])
    done_ids = set(d['arxiv_id'] for d in done)
    pending = [d for d in docs if d['arxiv_id'] not in done_ids]
    print(f"  待处理: {len(pending)} 篇")
    # 同步本地已有的 reviewer 结果到 MongoDB
    sync_result = sync_local_to_mongo()
    if sync_result['reviewer_done'] > 0:
        print(f"  ↳ 本地已有 {sync_result['reviewer_done']} 篇同步到 MongoDB")
    if pending:
        print(f"  ⚠️ Phase 2b 需要 LLM 评分，请在 Hermes 对话中手动处理")

# ========== Phase 2c: Coach ==========
def phase2c():
    print(f"\n{'='*60}")
    print(f"[Phase 2c] Coach 审阅")
    print(f"{'='*60}")
    docs = get_papers(stage_filter=['reviewer_done'])
    print(f"  待处理: {len(docs)} 篇")
    # 同步本地已有的 coach/completed 结果到 MongoDB
    sync_result = sync_local_to_mongo()
    if sync_result['coach_done'] > 0 or sync_result['completed'] > 0:
        print(f"  ↳ 本地已有 {sync_result['coach_done']} 篇 coach + {sync_result['completed']} 篇 completed 同步到 MongoDB")
    if docs:
        print(f"  ⚠️ Phase 2c 需要 LLM 评分，请在 Hermes 对话中手动处理")

# ========== Phase 2d: 评阅文档生成 ==========
def phase2d():
    print(f"\n{'='*60}")
    print(f"[Phase 2d] 评阅文档生成 + Obsidian + 飞书")
    print(f"{'='*60}")
    docs = get_papers(stage_filter='coach_done')
    pending = [d for d in docs if d.get('v3') != 'pass']
    if not pending:
        print(f"  全部完成，跳过 Phase 2d")
        return
    print(f"  待处理: {len(pending)} 篇")
    # 调用 phase2d 脚本
    result = subprocess.run(
        ['python3', '/program/paper/scripts/arxiv_phase2d.py'],
        capture_output=True, text=True, timeout=900
    )
    print(result.stdout[-2000:] if len(result.stdout) > 2000 else result.stdout)
    if result.returncode != 0:
        print(f"  ⚠️ Phase 2d 有错误: {result.stderr[-500:]}")

# ========== 主流程 ==========
def main():
    today = datetime.now().strftime('%Y-%m-%d')
    print(f"\n{'#'*60}")
    print(f"# Arxiv Daily Pipeline — {DATE}")
    print(f"# 运行时: {today}")
    print(f"{'#'*60}")

    status = get_status()
    print(f"\n当前状态: total={status.get('total',0)}, stages={status.get('stages',{})}")

    # Phase 1a — 搜索入库（已有数据则跳过）
    phase1a()

    # Phase 1b — LLM 初筛（交互式，需要 Hermes 对话）
    phase1b()

    # Phase 2a — 下载 paper.md（有 pass.json 才跑）
    if os.path.exists(PASS_JSON):
        phase2a()
    else:
        print(f"\n[Phase 2a] pass.json 不存在，跳过")

    # Phase 2b — Reviewer（交互式）
    phase2b()

    # Phase 2c — Coach（交互式）
    phase2c()

    # Phase 2d — 文档生成（可自动）
    phase2d()

    # 最终状态
    print(f"\n{'='*60}")
    print(f"[完成] 最终状态:")
    final = get_status()
    print(f"  total={final.get('total',0)}")
    for s, n in sorted(final.get('stages',{}).items()):
        print(f"  {s}: {n}")
    print(f"{'='*60}")

if __name__ == '__main__':
    main()
