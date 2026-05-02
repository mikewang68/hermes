#!/usr/bin/env python3
"""
Phase 2d: 评阅文档生成 + 写Obsidian + 推飞书 + 写MongoDB
用法: python3 arxiv_phase2d.py <date>  # date: YYYY-MM-DD
"""
import json, os, re, shutil, subprocess, sys
from datetime import datetime

DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-05-01"
BASE = f"/program/shared/arxiv/{DATE}"
OBSIDIAN_VAULT = "/obsidian"
FEISHU_TMP = f"/program/shared/arxiv/feishu_tmp"
os.makedirs(FEISHU_TMP, exist_ok=True)

def safe_name(s, max_len=30):
    return re.sub(r'[^a-zA-Z0-9]', '_', s[:max_len])

def verify_v3(md_path):
    errors = []
    if not os.path.exists(md_path):
        return False, f"[V3] ❌ 文件不存在: {md_path}"
    size = os.path.getsize(md_path)
    if size < 500:
        return False, f"[V3] ❌ 文件太小: {size} bytes"
    with open(md_path) as f:
        content = f.read()
    for section in ["## 第一部分", "## 第二部分", "## 第三部分", "## 第四部分", "## 第五部分"]:
        if section not in content:
            errors.append(f"缺少 {section}")
    if "{{" in content:
        errors.append("包含未填充占位符 {{")
    if "_obsidian_" in content:
        errors.append("包含_obsidian_路径残片")
    if errors:
        return False, "[V3] ❌ 检查失败:\n" + "\n".join(f"  - {e}" for e in errors)
    return True, f"[V3] ✅ 检查通过 ({size} bytes)"

def process_paper(arxiv_id):
    paper_dir = os.path.join(BASE, arxiv_id)
    rj_path = os.path.join(paper_dir, "reviewer.json")
    cj_path = os.path.join(paper_dir, "coach.json")
    pm_path = os.path.join(paper_dir, "paper.md")

    with open(rj_path) as f:
        rj = json.load(f)
    title = rj.get("part1", {}).get("Title", "未知标题")
    source_pdf = rj.get("part1", {}).get("source", "")
    safe_title = safe_name(title)

    print(f"\n{'='*60}")
    print(f"📄 {arxiv_id}: {title[:50]}")
    print(f"{'='*60}")

    # Step 1: 生成评阅文档
    print(f"  [1/7] 生成评阅文档...")
    gen_cmd = (
        f"python3 {PAPER}/markdown_generator.py "
        f"{rj_path} {cj_path} {paper_dir} "
        f'"" "{DATE}" "{arxiv_id}"'
    )
    result = subprocess.run(gen_cmd, shell=True, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ⚠️ markdown_generator.py 失败: {result.stderr}")
        return False
    md_files = [f for f in os.listdir(paper_dir) if f.endswith("-评阅意见.md")]
    if not md_files:
        print(f"  ⚠️ 未找到生成的评阅文档")
        return False
    local_md = os.path.join(paper_dir, md_files[0])
    print(f"  ✅ 生成: {md_files[0]}")

    # Step 2: V3验证
    print(f"  [2/7] V3验证...")
    v3_ok, v3_msg = verify_v3(local_md)
    print(f"  {v3_msg}")
    if not v3_ok:
        return False

    # Step 3: PDF
    pdf_src = None
    for fname in os.listdir(paper_dir):
        if fname.endswith(".pdf"):
            pdf_src = os.path.join(paper_dir, fname)
            break
    obs_pdf = os.path.join(OBSIDIAN_VAULT, "01_Input", "04_PDF", f"{DATE}-{safe_title}.pdf")
    os.makedirs(os.path.dirname(obs_pdf), exist_ok=True)
    if pdf_src:
        shutil.copy2(pdf_src, obs_pdf)
        print(f"  [3/7] ✅ PDF → {obs_pdf}")
    else:
        print(f"  [3/7] 📥 curl 下载 PDF: {arxiv_id}")
        dl = subprocess.run(["curl", "-s", "-L", "-o", obs_pdf,
                           f"https://arxiv.org/pdf/{arxiv_id}"],
                          capture_output=True, text=True)
        if dl.returncode == 0 and os.path.exists(obs_pdf) and os.path.getsize(obs_pdf) > 1000:
            print(f"  [3/7] ✅ PDF → {obs_pdf} ({os.path.getsize(obs_pdf)/1024/1024:.1f}MB)")
        else:
            if os.path.exists(obs_pdf):
                os.remove(obs_pdf)
            print(f"  [3/7] ⚠️ PDF下载失败，跳过")
            obs_pdf = None

    # Step 4: paper.md → Obsidian
    md2md_dst = os.path.join(OBSIDIAN_VAULT, "01_Input", "05_PDF2MD", f"{DATE}-{safe_title}.md")
    os.makedirs(os.path.dirname(md2md_dst), exist_ok=True)
    if os.path.exists(pm_path):
        shutil.copy2(pm_path, md2md_dst)
        print(f"  [4/7] ✅ paper.md → {md2md_dst}")

    # Step 5: 评阅文档 → Obsidian
    obs_review = os.path.join(OBSIDIAN_VAULT, "02_Output", "04_论文", f"{DATE}-{safe_title}-评阅意见.md")
    os.makedirs(os.path.dirname(obs_review), exist_ok=True)
    shutil.copy2(local_md, obs_review)
    print(f"  [5/7] ✅ 评阅文档 → {obs_review}")

    # Step 6: 飞书推送
    print(f"  [6/7] 推送飞书...")
    feishu_pdf_arg = obs_pdf if (obs_pdf and os.path.exists(obs_pdf)) else ""
    if not feishu_pdf_arg:
        tmp_txt = os.path.join(FEISHU_TMP, f"arxiv_{arxiv_id}.txt")
        with open(tmp_txt, 'w') as f:
            f.write(f"https://arxiv.org/pdf/{arxiv_id}.pdf")
        feishu_pdf_arg = tmp_txt
    feishu_cmd = f"python3 {PAPER}/sync_feishu.py "{obs_review}" "{feishu_pdf_arg}""
    feishu_result = subprocess.run(feishu_cmd, shell=True, capture_output=True, text=True)
    if feishu_result.returncode == 0:
        print(f"  ✅ 飞书推送成功")
    else:
        print(f"  ⚠️ 飞书推送失败: {feishu_result.stderr.strip()[:100]}")

    # Step 7: MongoDB
    print(f"  [7/7] 更新 MongoDB...")
    update_script = f"""
import sys
sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
from pymongo import MongoClient
from datetime import datetime
client = MongoClient('mongodb://stock:681123@192.168.1.2:27017/admin')
db = client['paper_pipeline']
result = db.papers.update_one(
    {{'arxiv_id': '{arxiv_id}'}},
    {{'$set': {{
        'stage': 'completed',
        'obsidian_path': '{obs_review}',
        'v3': 'pass',
        'v3_message': '{v3_msg}',
        'updated_at': datetime.now()
    }}}}
)
print(f"matched={{result.matched_count}}")
"""
    upd = subprocess.run(["python3", "-c", update_script], capture_output=True, text=True)
    if upd.returncode == 0 and "matched=1" in upd.stdout:
        print(f"  ✅ MongoDB updated")
    else:
        print(f"  ⚠️ MongoDB update 失败")

    return True

def main():
    # 从 MongoDB 查询 coach_done 的论文
    import sys
    sys.path.insert(0, '/opt/data/home/.cache/uv/archive-v0/2Mndq4QMzHPsRt6yAiXic/lib/python3.13/site-packages')
    from pymongo import MongoClient
    client = MongoClient('mongodb://stock:681123@192.168.1.2:27017/admin')
    db = client['paper_pipeline']
    docs = list(db.papers.find({'pipeline_date': DATE, 'stage': 'coach_done'}, {'arxiv_id': 1}))
    paper_ids = [d['arxiv_id'] for d in docs]

    success, failed = 0, []
    for i, aid in enumerate(paper_ids, 1):
        print(f"\n[{i}/{len(paper_ids)}] 处理 {aid}")
        try:
            if process_paper(aid):
                success += 1
            else:
                failed.append(aid)
        except Exception as e:
            print(f"  ❌ 异常: {e}")
            failed.append(aid)

    print(f"\n{'='*60}")
    print(f"Phase 2d 完成: {success}/{len(paper_ids)} 成功")
    if failed:
        print(f"失败: {failed}")

if __name__ == "__main__":
    main()
