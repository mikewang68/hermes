# OpenClaw 个人论文审阅工作流

## 流程

1. 提交论文 → 获取 paper_id
2. Reviewer → 提交结果
3. Coach → 提交结果
4. Code → 生成评阅意见
5. 汇报 Mike

---

## Step 1: 提交论文

curl -X POST http://192.168.1.2:7777/paper/personal/submit \
 -H "Content-Type: application/json" \
 -d '{"pdf_base64":"<base64>","author":"闫鑫钰","title":"论文标题","date":"2026-04-30"}'

返回: {"success":true,"paper_id":"2026-04-30-闫鑫钰",...}

---

## Step 2: Reviewer

### 2.1 获取提示词
curl -s "http://192.168.1.2:7777/paper/prompt/reviewer/2026-04-30-闫鑫钰"

返回 {"success":true,"content":"提示词+论文内容全文"}

### 2.2 读取并分析论文
- 提取 content 中的论文内容部分
- **必须完整读完论文**，不能只读摘要
- 理解论文的研究问题、方法、实验、结论

### 2.3 生成 Part1-3 并计算分数
**必须展示计算过程：**

```
根据论文内容，评分如下：

科学突破性: XX/30 - 理由：...
实验严谨性: XX/25 - 理由：...
理论重构: XX/15 - 理由：...
实用性/风险: XX/15 - 理由：...
逻辑自洽: XX/15 - 理由：...
-----------------
总分: XX/100

等级判定: (根据总分)
- 90+=优秀
- 80-89=良好
- 70-79=可投稿
- 60-69=返修
- <60=拒稿
```

### 2.4 验证分数一致性（必须检查）
- overall_quality 等级必须与总分匹配
- suitable_journal_level 中的分数必须与总分一致
- scores 数组中的 total_score 必须等于实际计算的总分

### 2.5 生成 JSON 并提交
curl -X POST http://192.168.1.2:7777/paper/personal/reviewer/result \
 -H "Content-Type: application/json" \
 -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"<JSON>"}'

### 2.6 验证 API 返回
- 检查 ok=true
- 检查 score 与计算的总分一致

---

## Step 3: Coach

### 3.1 获取提示词
curl -s "http://192.168.1.2:7777/paper/prompt/coach/2026-04-30-闫鑫钰"

返回 {"success":true,"content":"提示词+reviewer JSON+论文内容全文"}

### 3.2 检查 Reviewer 分数合理性
- 读取 Reviewer 的分数
- 验证分数是否与论文内容匹配
- 如有明显问题，在 Coach 中指出

### 3.3 生成 Part4-5

### 3.4 验证 JSON 格式
- part4 的 p0/p1/p2 必须有内容
- compliance_audit 必须完整
- restructure_items 必须有实际内容

### 3.5 生成 JSON 并提交
curl -X POST http://192.168.1.2:7777/paper/coach/result \
 -H "Content-Type: application/json" \
 -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"<JSON>","workflow":"personal"}'

---

## Step 4: Code

### 4.1 直接 POST
curl -X POST http://192.168.1.2:7777/paper/code/result \
 -H "Content-Type: application/json" \
 -d '{"date":"2026-04-30","paper_id":"2026-04-30-闫鑫钰","llm_result":"dummy","workflow":"personal","feishu_push":false}'

### 4.2 验证返回
- 检查 ok=true
- 检查 obsidian_path

---

## 约束

- 无 80 分门槛
- 不推飞书
- author 来自 PDF 文件名（日期-作者.pdf）

---

## 禁止事项

- **禁止不计算分数就填写** - 必须展示计算过程
- **禁止分数不一致** - overall_quality/suitable_journal_level/总分三者必须一致
- **禁止编造分数** - 必须基于论文内容实际评分