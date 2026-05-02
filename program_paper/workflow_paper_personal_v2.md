# workflow_paper_personal_v2.md - 个人论文审阅工作流（新架构）

**版本**：V7.0
**架构**：Python API (状态存储/验证/文件操作) + OpenClaw (LLM调用)
**最后更新**：2026-04-30

---

## 与 V6.3（旧架构）的区别

| 特性 | V6.3（旧） | V7.0（新） |
|------|-----------|------------|
| PDF 传递 | 复制到本地路径 | Base64 JSON 传 API |
| API 入口 | 无 | `POST /paper/personal/submit` |
| 状态存储 | 仅本地文件 | MongoDB + 本地文件 |
| 重试机制 | Agent 侧处理 | API 幂等性保障 |
| 工作流触发 | Mike 发送 PDF | API 调用 |

---

## 核心约束（与 V6.3 一致）

1. **PDF来源**：本地PDF附件（非arXiv）
2. **无分数门槛**：Reviewer不论多少分都进Coach（无≥80门槛）
3. **不推飞书**：始终跳过飞书推送（本地文件含中文姓名，属隐私）
4. **PDF命名**：`{YYYY-MM-DD}-{author}.pdf`（如 `2026-04-30-张三.pdf`）
5. **评阅意见MD**：`{YYYY-MM-DD}-{author}-评阅意见.md`

---

## 流程概览

```
Mike 发送 PDF 附件
       ↓
【OpenClaw】接收 PDF，base64 编码
       ↓
POST /paper/personal/submit {pdf_base64, author, title}
       ↓
【Python API】
  1. 保存 PDF → /obsidian/01_Input/04_PDF/{date}-{author}.pdf
  2. pdftotext 提取文本 → paper.md
  3. 创建工作目录 → {SHARED_PAPERS}/personal/{date}-{author}/
  4. 初始化 status.json
  5. MongoDB 初始化
       ↓
返回 {paper_id, paper_dir, paper_md_path}
       ↓
【OpenClaw】调用 LLM 审阅
       ↓
POST /paper/personal/reviewer/result {date, paper_id, llm_result}
       ↓
【Python API】V1 验证（无 80 分门槛）→ {author}_reviewer.json
       ↓
POST /paper/coach/result {date, paper_id, llm_result, workflow="personal"}
       ↓
【Python API】V2 验证 → {author}_coach.json
       ↓
POST /paper/code/result {date, paper_id, llm_result, workflow="personal", feishu_push=false}
       ↓
【Python API】V3 验证 → 写 Obsidian
       ↓
【OpenClaw】向 Mike 汇报结果
```

---

## 状态流转

| status | 含义 |
|--------|------|
| reviewer_pending | 等待 Reviewer |
| reviewer_done | Reviewer 完成（V1 通过） |
| reviewer_failed | Reviewer V1 验证失败 |
| coach_pending | 等待 Coach |
| coach_done | Coach 完成（V2 通过） |
| coach_failed | Coach V2 验证失败 |
| code_pending | 等待 Code |
| completed | 全部完成 |
| code_failed | Code V3 验证失败 |

**注意**：Personal 模式**无 80 分门槛**，Reviewer 任何分数都进 Coach。

---

## API 接口一览

| 接口 | 方法 | 作用 |
|------|------|------|
| `/paper/personal/submit` | POST | 提交论文 PDF，初始化工作流 |
| `/paper/personal/reviewer/result` | POST | 提交 Reviewer 结果（无门槛） |
| `/paper/coach/result` | POST | 提交 Coach 结果（需传 workflow="personal"） |
| `/paper/code/result` | POST | 提交 Code 结果（feishu_push=false） |
| `/paper/prompt?name=reviewer\|coach` | GET | 获取提示词 |

---

## Step 1: 提交论文

```bash
# PDF 需要先 base64 编码
PDF_BASE64=$(base64 -w 0 paper.pdf)

curl -X POST http://192.168.1.2:7777/paper/personal/submit \
  -H "Content-Type: application/json" \
  -d "{
    \"pdf_base64\": \"$PDF_BASE64\",
    \"author\": \"张三\",
    \"title\": \"论文标题\",
    \"date\": \"2026-04-30\"
  }"
```

**返回**：
```json
{
  "success": true,
  "paper_id": "2026-04-30-张三",
  "paper_dir": "/home/node/.openclaw/workspace/workareas/shared/papers/personal/2026-04-30-张三",
  "paper_md_path": "/home/node/.openclaw/workspace/workareas/shared/papers/personal/2026-04-30-张三/paper.md",
  "status": "reviewer_pending"
}
```

---

## Step 2: 获取提示词

```bash
# 获取 Reviewer 提示词
curl -s "http://192.168.1.2:7777/paper/prompt?name=reviewer"

# 获取 Coach 提示词
curl -s "http://192.168.1.2:7777/paper/prompt?name=coach"
```

---

## Step 3: Reviewer 阶段

```
1. 读取 paper.md 内容
2. 拼装 prompt（Reviewer 提示词 + 论文内容）
3. claude --print < 完整prompt
   → 得到 LLM 返回的 JSON 字符串
4. 提交结果:
curl -X POST http://192.168.1.2:7777/paper/personal/reviewer/result \
  -H "Content-Type: application/json" \
  -d "{
    \"date\": \"2026-04-30\",
    \"paper_id\": \"2026-04-30-张三\",
    \"llm_result\": \"<LLM返回的原始JSON>\"
  }"
```

**返回**：
```json
{
  "success": true,
  "ok": true,
  "score": 85,
  "proceed_to_coach": true,
  "message": "[V1] ✅ 检查通过"
}
```

**注意**：`proceed_to_coach` 始终等于 `ok`（无 80 分门槛）

---

## Step 4: Coach 阶段

```
1. 读取 {author}_reviewer.json 内容
2. 读取 paper.md 内容
3. 拼装 prompt（Coach 提示词 + 审阅意见 + 论文内容）
4. claude --print < 完整prompt
   → 得到 LLM 返回的 JSON 字符串
5. 提交结果:
curl -X POST http://192.168.1.2:7777/paper/coach/result \
  -H "Content-Type: application/json" \
  -d "{
    \"date\": \"2026-04-30\",
    \"paper_id\": \"2026-04-30-张三\",
    \"llm_result\": \"<LLM返回的原始JSON>\",
    \"workflow\": \"personal\"
  }"
```

**返回**：
```json
{
  "success": true,
  "ok": true,
  "message": "[V2] ✅ 检查通过 (p0=3项, p1=5项, p2=2项, restructure=4项)"
}
```

---

## Step 5: Code 阶段

```
1. 合并生成评阅意见 Markdown:
   claude --print << 'EOF'
   你是一个学术论文审阅意见生成专家。
   请合并审阅意见(reviewer.json)和修改建议(coach.json)，生成完整的评阅意见Markdown。
   EOF

2. 提交结果:
curl -X POST http://192.168.1.2:7777/paper/code/result \
  -H "Content-Type: application/json" \
  -d "{
    \"date\": \"2026-04-30\",
    \"paper_id\": \"2026-04-30-张三\",
    \"llm_result\": \"<review.md内容>\",
    \"workflow\": \"personal\",
    \"feishu_push\": false
  }"
```

**返回**：
```json
{
  "success": true,
  "ok": true,
  "message": "[V3] ✅ 检查通过 (3245 bytes)",
  "obsidian_path": "/obsidian/02_Output/04_论文/paper_reviews/personal/2026-04-30/2026-04-30-张三-评阅意见.md"
}
```

---

## 工作目录结构

```
SHARED_PAPERS/personal/{date}-{author}/
├── status.json              # 工作流状态
├── paper.pdf               # 原始 PDF
├── paper.md                # 提取的文本
├── {author}_reviewer.json  # Reviewer 审阅意见（如 曹德龙_reviewer.json）
├── {author}_coach.json     # Coach 修改建议（如 曹德龙_coach.json）
└── review.md               # 最终评阅意见
```

---

## Obsidian 输出

```
PDF:   /obsidian/01_Input/04_PDF/{date}-{author}.pdf
评阅:  /obsidian/02_Output/04_论文/paper_reviews/personal/{date}/{date}-{author}-评阅意见.md
```

---

## Mike 汇报格式

```
【Personal】📋 个人论文审阅报告

论文：{标题}
作者：{作者}
评分：{总分}/100
审阅状态：✅完成

| 环节 | 状态 |
|------|------|
| Reviewer | ✅ |
| V1检查 | ✅ |
| Coach | ✅ |
| V2检查 | ✅ |
| Code | ✅ |
| V3检查 | ✅ |

输出文件：/obsidian/02_Output/04_论文/paper_reviews/personal/{日期}/{日期}-{作者}-评阅意见.md
```

---

## 验证规则

### V1（Reviewer JSON）
- part1 字段完整（tags, title, keywords, date, source）
- part2.scores 有效分数
- part3 五项审查完整

### V2（Coach JSON）
- part4.p0/p1/p2 非空
- part4.compliance_audit 五项完整
- part5.restructure_items 结构完整

### V3（Markdown）
- 五部分完整（## 第一部分 ~ ## 第五部分）
- 无占位符 `{{`
- 无 Obsidian 路径残片
- PDF 文件存在

---

**状态**：新架构 V7.0，2026-04-30
