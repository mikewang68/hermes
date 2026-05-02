# OpenClaw 个人论文审阅工作流

## 流程

```
1. 提交论文 → 获取 paper_id
2. Reviewer → 提交结果
3. Coach → 提交结果
4. Code → 生成评阅意见
5. 汇报 Mike
```

---

## Step 1: 提交论文

```bash
curl -X POST http://192.168.1.2:7777/paper/personal/submit \
  -H "Content-Type: application/json" \
  -d '{"pdf_base64":"<base64>","author":"闫鑫钰","title":"论文标题","date":"2026-04-30"}'
```

返回: `{"success":true,"paper_id":"2026-04-30-闫鑫钰",...}`

---

## Step 2: Reviewer

```bash
# 1. 获取提示词（自动包含论文内容）
curl -s "http://192.168.1.2:7777/paper/prompt/reviewer/2026-04-30-闫鑫钰"
# 返回 {"success":true,"content":"提示词+论文内容全文"}

# 2. 用返回的 content 字段作为 prompt，发送给 LLM

# 3. 接收 LLM 返回的 JSON 结果

# 4. 提交 LLM 的 JSON 输出
curl -X POST http://192.168.1.2:7777/paper/personal/reviewer/result \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"<LLM返回的完整JSON>"}'
```

---

## Step 3: Coach

```bash
# 1. 获取提示词（自动包含 reviewer 意见 + 论文内容）
curl -s "http://192.168.1.2:7777/paper/prompt/coach/2026-04-30-闫鑫钰"
# 返回 {"success":true,"content":"提示词+reviewer JSON+论文内容全文"}

# 2. 用返回的 content 字段作为 prompt，发送给 LLM

# 3. 接收 LLM 返回的 JSON 结果

# 4. 提交 LLM 的 JSON 输出
curl -X POST http://192.168.1.2:7777/paper/coach/result \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"<LLM返回的完整JSON>","workflow":"personal"}'
```

---

## Step 4: Code

```bash
# Python API 内部已调用 markdown_generator.py 生成评阅意见
# OpenClaw 直接 POST 即可

curl -X POST http://192.168.1.2:7777/paper/code/result \
  -H "Content-Type: application/json" \
  -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"dummy","workflow":"personal","feishu_push":false}'
```

---

## 约束

- 无 80 分门槛
- 不推飞书
- author 来自 PDF 文件名（日期-作者.pdf）
- **Reviewer 和 Coach 阶段必须将 API 返回的 content 发送给 LLM，接收 LLM 输出后再提交**