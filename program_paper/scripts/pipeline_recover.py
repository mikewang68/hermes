#!/usr/bin/env python3
"""
Pipeline Recover - 独立恢复调度脚本
被 watchdog cron 调用，检查论文目录并决定是否补充调度
"""
import os, json, sys, subprocess
from datetime import datetime

DATE = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
BASE = f"/home/node/.openclaw/workspace/workareas/shared/papers/{DATE}"
STATUS_FILE = "/home/node/.openclaw/workspace/workareas/shared/papers/_pipeline_status.json"

def load_status():
    with open(STATUS_FILE) as f:
        return json.load(f)

def save_status(s):
    tmp = STATUS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATUS_FILE)

def normalize_id(aid):
    return aid.rsplit("v", 1)[0] if len(aid) > 5 and aid[-2] == "v" and aid[-1].isdigit() else aid

# 检查目录是否存在
if not os.path.exists(BASE):
    print(f"NO_PAPERS: {DATE} not found")
    sys.exit(0)

passed_path = f"{BASE}/passed.json"
if not os.path.exists(passed_path):
    print(f"NO_PASSED: passed.json not found")
    sys.exit(0)

# 加载passed论文
with open(passed_path) as f:
    passed = json.load(f)
passed_ids = {normalize_id(p["arxiv_id"]) for p in passed}
total = len(passed_ids)

# 统计reviewer/coach完成情况
reviewer_done = 0
coach_done = 0
pending_reviewers = []
pending_coaches = []

for pid in passed_ids:
    pdir = f"{BASE}/{pid}"
    if not os.path.isdir(pdir):
        continue
    reviewer_path = f"{pdir}/reviewer.json"
    coach_path = f"{pdir}/coach.json"
    if os.path.exists(reviewer_path):
        reviewer_done += 1
        if os.path.exists(coach_path):
            coach_done += 1
        else:
            pending_coaches.append(pid)
    else:
        pending_reviewers.append(pid)

print(f"Reviewer: {reviewer_done}/{total}, Coach: {coach_done}/{total}", flush=True)

# 判断状态
if reviewer_done >= total:
    print("ALL_REVIEWER_DONE", flush=True)
    s = load_status()
    s["status"] = "completed"
    s["phase"] = "done"
    s["last_heartbeat"] = datetime.now().isoformat()
    save_status(s)
    sys.exit(0)

# 检查是否有活跃session
has_active = False
try:
    r = subprocess.run(
        ["openclaw", "sessions", "list", "--json", "--active-minutes", "30"],
        capture_output=True, text=True, timeout=10
    )
    if r.returncode == 0:
        data = json.loads(r.stdout)
        has_active = data.get("total", 0) > 0
except:
    has_active = True  # 假设有，防止误判

if has_active:
    print("PIPELINE_ACTIVE", flush=True)
    sys.exit(0)

# 需要恢复
print(f"STALLED: {len(pending_reviewers)} reviewers pending, no active agents", flush=True)
print(f"RECOVER_NEEDED: spawn {min(3, len(pending_reviewers))} reviewers", flush=True)
print(f"PENDING_REVIEWERS: {','.join(pending_reviewers[:10])}", flush=True)

# 更新状态文件
s = load_status()
s["status"] = "running"
s["phase"] = "phase2b"
s["date"] = DATE
s["last_heartbeat"] = datetime.now().isoformat()
s["papers_total"] = total
s["papers_completed"] = coach_done
s["papers_pending"] = len(pending_reviewers)
save_status(s)

sys.exit(3)  # 3 = 需要补充调度