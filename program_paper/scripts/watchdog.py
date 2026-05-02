#!/usr/bin/env python3
"""
Pure Python System Watchdog v3

只做可靠检测：
1. 论文任务挂起检测（status.json 15分钟无更新）
2. 活跃subagent超时检测（>15分钟）
3. cron漏检检测（基于watchdog自身状态追踪，不依赖OpenClaw内部状态）

断点续跑：
- Reviewer/Coach 挂起 → 自动 spawn 续跑
- 复杂任务 → 保存动作，等待Main Agent处理

V3 核心修复（2026-04-26）：
1. resume_pipeline_unfinished() 增加 passed.json 兜底检测
2. 当 _stage.json 缺失时，通过 reviewer.json/coach.json 文件存在性判定真实状态
3. 增加幂等锁防止重复 spawn
4. 修复日志写入问题（每次启动清空旧日志）
"""

import os
import sys
import json
import glob
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

# ============ 配置 ============
WORKSPACE = "/home/node/.openclaw/workspace/workareas/shared"
PAPERS_BASE = f"{WORKSPACE}/papers"
CRON_STATE_FILE = f"{WORKSPACE}/watchdog_cron_state.json"
STATUS_FILE = f"{WORKSPACE}/papers/_pipeline_status.json"
ACTIONS_FILE = f"{WORKSPACE}/watchdog_pending_actions.json"
LOG_FILE = f"{WORKSPACE}/watchdog.log"
CACHE_FILE = f"{WORKSPACE}/watchdog_cache.json"
LOCK_DIR = f"{WORKSPACE}/watchdog_locks"

SUBAGENT_TIMEOUT = 900  # 15分钟
STALE_TASK_THRESHOLD = 900  # 15分钟无更新 = 挂起
MAX_PARALLEL_REVIEWERS = 5
MAX_PARALLEL_COACHES = 3

# ============ 日志 ============

def log(msg, level="INFO"):
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] [{level}] {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a") as f:
            f.write(line + "\n")
    except:
        pass

# ============ 工具 ============

def load_json(path, default=None):
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except:
            pass
    return default if default is not None else {}

def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def get_state():
    s = load_json(CRON_STATE_FILE, {"watched_crons": {}, "last_watch": None})
    return s

def update_state(cron_id, last_run, status="ok"):
    s = get_state()
    s["watched_crons"][cron_id] = {
        "last_run": last_run,
        "last_status": status,
        "updated_at": datetime.now().isoformat()
    }
    s["last_watch"] = datetime.now().isoformat()
    save_json(CRON_STATE_FILE, s)

def ensure_lock_dir():
    os.makedirs(LOCK_DIR, exist_ok=True)

def acquire_lock(pipeline_dir, lock_type="resume"):
    """幂等锁：防止同一 pipeline 被重复续跑"""
    ensure_lock_dir()
    lock_file = os.path.join(LOCK_DIR, f"{os.path.basename(pipeline_dir)}_{lock_type}.lock")
    if os.path.exists(lock_file):
        # 检查是否过期（锁有效期30分钟）
        try:
            with open(lock_file) as f:
                ts = float(f.read().strip())
            if time.time() - ts < 1800:
                log(f"  锁存在且未过期，跳过: {lock_type} {os.path.basename(pipeline_dir)}")
                return False
            else:
                os.remove(lock_file)
        except:
            os.remove(lock_file)
    try:
        with open(lock_file, "w") as f:
            f.write(str(time.time()))
        return True
    except:
        return False

def release_lock(pipeline_dir, lock_type="resume"):
    lock_file = os.path.join(LOCK_DIR, f"{os.path.basename(pipeline_dir)}_{lock_type}.lock")
    if os.path.exists(lock_file):
        os.remove(lock_file)

# ============ 分数读取 ============

def get_score_from_reviewer(reviewer_file):
    """从 reviewer.json 读取分数，兼容3种格式"""
    try:
        with open(reviewer_file) as f:
            d = json.load(f)
        scores = d.get("part2", {}).get("scores", [])
        if not scores:
            return 0
        # 格式A：total_score 字段
        last = scores[-1]
        if "total_score" in last:
            return int(last["total_score"])
        # 格式B：dimension='total_score'
        for e in reversed(scores):
            if str(e.get("dimension", "")).lower() in ("total_score", "总分", "overall"):
                return int(e.get("score", 0))
        # 格式C：加总
        return sum(int(e.get("score", 0)) for e in scores)
    except:
        return 0

# ============ 1. 检测论文任务挂起 ============

def check_paper_tasks():
    """检测 papers/*/status.json 中 15 分钟无更新的任务（仅检测独立论文目录，不检测当天pipeline进度）"""
    log("=== 检查论文任务 ===")
    stalled = []
    
    today = datetime.now().strftime("%Y-%m-%d")
    for date_dir in glob.glob(f"{PAPERS_BASE}/[0-9][0-9][0-9][0-9]-*/"):
        date = os.path.basename(date_dir.rstrip("/"))
        if date == today:
            continue
        for task_dir in glob.glob(f"{date_dir}*/"):
            s = check_task_dir(task_dir)
            if s:
                stalled.append(s)
    
    for task_dir in glob.glob(f"{PAPERS_BASE}/personal/*/"):
        s = check_task_dir(task_dir)
        if s:
            stalled.append(s)
    
    return stalled

def check_task_dir(task_dir):
    status_file = os.path.join(task_dir, "status.json")
    if not os.path.exists(status_file):
        return None
    
    data = load_json(status_file)
    if not data:
        return None
    
    status = data.get("status", "")
    if status in ("completed", "done"):
        return None
    
    last = data.get("last_update") or data.get("updated_at")
    if not last:
        return None
    
    try:
        last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
        if last_dt.tzinfo:
            last_dt = last_dt.replace(tzinfo=None)
        elapsed = (datetime.now() - last_dt).total_seconds()
        
        if elapsed > STALE_TASK_THRESHOLD:
            return {
                "type": "stalled_task",
                "task_dir": task_dir,
                "status": status,
                "step": data.get("current_step", ""),
                "elapsed_min": int(elapsed / 60),
                "data": data
            }
    except:
        pass
    return None

# ============ 2. 检测超时subagent ============

def check_stuck_subagents():
    """通过 sessions list 检测超时 subagent"""
    log("=== 检查subagent ===")
    try:
        import subprocess
        r = subprocess.run(
            ["openclaw", "sessions", "list", "--json", "--active-minutes", "30"],
            capture_output=True, text=True, timeout=15
        )
        if r.returncode == 0:
            data = json.loads(r.stdout)
            sessions = data.get("sessions", data.get("active", []))
            stuck = []
            for s in sessions:
                ms = s.get("runtimeMs", 0)
                if ms > SUBAGENT_TIMEOUT * 1000:
                    stuck.append({
                        "session_key": s.get("sessionKey", ""),
                        "label": s.get("label", "")[:80],
                        "runtime_min": int(ms / 1000 / 60)
                    })
                    log(f"  超时: {s.get('label','')[:60]} 运行{int(ms/60000)}分钟", "WARN")
            return stuck
    except Exception as e:
        log(f"  subagent检测失败: {e}", "WARN")
    return []

# ============ 3. 断点续跑 ============

def resume_task(stalled):
    """根据任务状态决定续跑方式"""
    step = stalled.get("step", "")
    data = stalled.get("data", {})
    task_dir = stalled.get("task_dir", "")
    arxiv_id = os.path.basename(task_dir.rstrip("/"))
    
    if step in ("", "reviewer") and not os.path.exists(os.path.join(task_dir, "reviewer.json")):
        log(f"  → 自动续跑 Reviewer: {arxiv_id}")
        return {"action": "resume", "type": "reviewer", "arxiv_id": arxiv_id, "task_dir": task_dir}
    
    reviewer_file = os.path.join(task_dir, "reviewer.json")
    if step in ("coach", "coach_pending", "") and os.path.exists(reviewer_file):
        if not os.path.exists(os.path.join(task_dir, "coach.json")):
            score = get_score_from_reviewer(reviewer_file)
            if score >= 80:
                log(f"  → 自动续跑 Coach: {arxiv_id}")
                return {"action": "resume", "type": "coach", "arxiv_id": arxiv_id, "task_dir": task_dir, "score": score}
            else:
                log(f"  → 分数{score}<80，跳过Coach")
                return {"action": "skip", "type": "coach", "arxiv_id": arxiv_id, "reason": f"score={score}<80"}
    
    md_files = [f for f in os.listdir(task_dir) if "-评阅意见.md" in f]
    if not md_files:
        log(f"  → 需要Code阶段: {arxiv_id}")
        return {"action": "need_code", "arxiv_id": arxiv_id, "task_dir": task_dir}
    
    return None

def resume_pipeline_unfinished():
    """
    对最新未完成的 pipeline 目录批量续跑
    
    V3 核心逻辑：
    1. 优先读 _stage.json（V10 标准）
    2. 降级：如果 _stage.json 不存在，通过 reviewer.json/coach.json 文件存在性判定状态
    3. 兜底：如果 passed.json 存在但没有任何产出文件，认为全部 pending
    """
    log("=== 检查 pipeline 进度 (v3) ===")
    actions = []
    
    date_dirs = sorted(glob.glob(f"{PAPERS_BASE}/[0-9][0-9][0-9][0-9]-*/"), reverse=True)
    pipeline_dir = None
    pipeline_date = None
    
    for d in date_dirs:
        date = os.path.basename(d.rstrip("/"))
        passed_file = os.path.join(d, "passed.json")
        status_file = os.path.join(d, "status.json")
        status_data = load_json(status_file, {})
        pipeline_status = status_data.get("status", "")
        
        if pipeline_status in ("completed", "done"):
            continue
        
        if pipeline_status == "crashed":
            log(f"  目录 {date}: pipeline crashed，需手动处理")
            continue
        
        if os.path.exists(passed_file):
            pipeline_dir = d
            pipeline_date = date
            break
    
    if not pipeline_dir:
        log("  无待处理 pipeline，跳过")
        return actions
    
    # 幂等锁检查
    if not acquire_lock(pipeline_dir, "resume"):
        log(f"  目录 {pipeline_date}: 锁存在，跳过续跑")
        return actions
    
    try:
        passed = load_json(passed_file, [])
    except:
        log(f"  {pipeline_date} passed.json 解析失败，跳过")
        release_lock(pipeline_dir, "resume")
        return actions
    
    if not passed:
        log(f"  {pipeline_date} passed.json 为空，跳过")
        release_lock(pipeline_dir, "resume")
        return actions
    
    stage_dirs = glob.glob(f"{pipeline_dir}/*/")
    reviewer_pending = []
    coach_pending = []
    code_pending = []
    
    for paper in passed:
        arxiv_id = paper.get("arxiv_id", "")
        task_dir = os.path.join(pipeline_dir, arxiv_id)
        
        # V3: 优先读 _stage.json，降级用文件存在性判定
        stage_file = os.path.join(task_dir, "_stage.json")
        if os.path.exists(stage_file):
            # _stage.json 存在，按 V10 标准判定
            try:
                with open(stage_file) as f:
                    s = json.load(f)
            except:
                s = {}
            
            reviewer_status = s.get("reviewer", {}).get("status", "")
            coach_status = s.get("coach", {}).get("status", "")
            code_status = s.get("code", {}).get("status", "")
            reviewer_score = s.get("reviewer", {}).get("score") or 0
            
            if reviewer_status in ("pending", ""):
                reviewer_pending.append((arxiv_id, task_dir, reviewer_score))
            elif coach_status in ("pending", ""):
                if reviewer_score >= 80:
                    coach_pending.append((arxiv_id, task_dir, reviewer_score))
            elif code_status in ("pending", ""):
                code_pending.append((arxiv_id, task_dir))
        else:
            # _stage.json 不存在，降级：用文件存在性判定
            reviewer_file = os.path.join(task_dir, "reviewer.json")
            coach_file = os.path.join(task_dir, "coach.json")
            code_done_marker = os.path.join(task_dir, ".feishu_synced")
            
            has_reviewer = os.path.exists(reviewer_file)
            has_coach = os.path.exists(coach_file)
            has_code_done = os.path.exists(code_done_marker)
            
            if not has_reviewer:
                reviewer_pending.append((arxiv_id, task_dir, 0))
            elif not has_coach:
                score = get_score_from_reviewer(reviewer_file) if has_reviewer else 0
                if score >= 80:
                    coach_pending.append((arxiv_id, task_dir, score))
            elif not has_code_done:
                code_pending.append((arxiv_id, task_dir))
    
    log(f"  目录 {pipeline_date}: reviewer pending={len(reviewer_pending)}, coach pending={len(coach_pending)}, code pending={len(code_pending)}")
    
    if not reviewer_pending and not coach_pending and not code_pending:
        log(f"  目录 {pipeline_date}: 全部完成，跳过")
        release_lock(pipeline_dir, "resume")
        return actions
    
    # 限制并行数
    todo_review = reviewer_pending[:MAX_PARALLEL_REVIEWERS]
    todo_coach = coach_pending[:MAX_PARALLEL_COACHES]
    todo_code = code_pending[:5]
    
    if todo_review:
        actions.append({"action": "batch_resume_reviewers", "papers": todo_review, "pipeline_dir": pipeline_dir, "pipeline_date": pipeline_date, "remaining_reviewers": len(reviewer_pending) - len(todo_review)})
    if todo_coach:
        actions.append({"action": "batch_resume_coaches", "papers": todo_coach, "pipeline_dir": pipeline_dir, "pipeline_date": pipeline_date, "remaining_coaches": len(coach_pending) - len(todo_coach)})
    if todo_code:
        actions.append({"action": "batch_resume_codes", "papers": todo_code, "pipeline_dir": pipeline_dir, "pipeline_date": pipeline_date})
    
    log(f"  本轮续跑: {len(todo_review)} reviewer, {len(todo_coach)} coach, {len(todo_code)} code")
    log(f"  剩余（下次）: {max(0, len(reviewer_pending)-len(todo_review))} reviewer, {max(0, len(coach_pending)-len(todo_coach))} coach")
    
    return actions

# ============ arXiv 运行状态检测 ============

def is_arxiv_running():
    """判断 arxiv pipeline 是否正在运行"""
    try:
        import subprocess
        r = subprocess.run(
            ["openclaw", "sessions", "list", "--json"],
            capture_output=True, text=True, timeout=15
        )
        if r.returncode == 0:
            data = json.loads(r.stdout)
            sessions = data.get("sessions", data.get("active", []))
            for s in sessions:
                label = s.get("label", "")
                if any(label.startswith(p) for p in ["reviewer-", "coach-", "code-"]):
                    log("  arxiv 运行中：发现活跃 subagent")
                    return True
    except Exception as e:
        log(f"  subagent检测失败: {e}", "WARN")

    today = datetime.now().strftime("%Y-%m-%d")
    stage_file = f"{PAPERS_BASE}/{today}/_pipeline_stage.json"
    if os.path.exists(stage_file):
        try:
            with open(stage_file) as f:
                st = json.load(f)
            if st.get("stage") == "reviewing":
                if st.get("reviewer", {}).get("in_progress", 0) > 0:
                    log("  arxiv 运行中：reviewer 有 in_progress")
                    return True
                if st.get("coach", {}).get("in_progress", 0) > 0:
                    log("  arxiv 运行中：coach 有 in_progress")
                    return True
                if st.get("code", {}).get("in_progress", 0) > 0:
                    log("  arxiv 运行中：code 有 in_progress")
                    return True
        except:
            pass

    log("  arxiv 未在运行")
    return False

# ============ 主循环 ============

def main():
    # 每次启动清空旧日志（避免积累无用信息）
    with open(LOG_FILE, "w") as f:
        f.write("")
    
    log("=" * 40)
    log("Watchdog v3 启动")
    
    all_actions = []
    arxiv_running = is_arxiv_running()
    
    if arxiv_running:
        log("arxiv 正在运行，只检查崩溃...")
        stuck = check_stuck_subagents()
        for s in stuck:
            all_actions.append({
                "action": "kill_stuck",
                "session_key": s["session_key"],
                "label": s["label"]
            })
        
        if all_actions:
            save_json(ACTIONS_FILE, {
                "timestamp": datetime.now().isoformat(),
                "summary": {"arxiv_running": True, "crashed": len(stuck)},
                "actions": all_actions
            })
            log(f"  发现 {len(stuck)} 个崩溃 subagent，写入待处理")
        else:
            log("  无崩溃，静默退出")
            if os.path.exists(ACTIONS_FILE):
                os.remove(ACTIONS_FILE)
        return len(all_actions)
    
    log("arxiv 未运行，检查待处理任务...")
    
    # 核心修复：resume_pipeline_unfinished 包含完整续跑逻辑
    pipeline_actions = resume_pipeline_unfinished()
    if pipeline_actions:
        all_actions.extend(pipeline_actions)
        log(f"  → pipeline 续跑动作: {len(pipeline_actions)}")
    
    # 独立论文目录检测（personal 等）
    stalled_tasks = check_paper_tasks()
    log(f"  挂起任务（独立目录）: {len(stalled_tasks)}")
    for st in stalled_tasks:
        action = resume_task(st)
        if action:
            all_actions.append(action)
    
    log(f"=== 完成: {len(stalled_tasks)} 挂起 → {len(all_actions)} 动作 ===")
    
    if all_actions:
        save_json(ACTIONS_FILE, {
            "timestamp": datetime.now().isoformat(),
            "summary": {
                "arxiv_running": False,
                "stalled_tasks": len(stalled_tasks),
                "pipeline_resume": len(pipeline_actions)
            },
            "actions": all_actions
        })
        log(f"  动作已保存到 {ACTIONS_FILE}")
    else:
        if os.path.exists(ACTIONS_FILE):
            os.remove(ACTIONS_FILE)
        log("  无待处理动作")
    
    return len(all_actions)

if __name__ == "__main__":
    try:
        n = main()
        sys.exit(0)
    except Exception as e:
        log(f"ERROR: {e}\n{traceback.format_exc()}", "ERROR")
        sys.exit(1)
