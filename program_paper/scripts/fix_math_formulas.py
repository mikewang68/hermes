#!/usr/bin/env python3
"""
fix_math_formulas.py
====================
pymupdf PDF 提取的数学公式往往被拆散成碎片（特别是分数、求和、上下标），
本脚本用正则表达式将碎片合并成正确的 LaTeX 格式。

用法:
    python fix_math_formulas.py <input.md> [output.md]

示例:
    python fix_math_formulas.py paper.md paper_fixed.md

依赖: Python 标准库 (re)
"""

import re
import sys
import argparse


def fix_math_formulas(text: str) -> str:
    """
    将 pymupdf 提取的破碎公式修复为标准 LaTeX 格式。

    处理的典型模式:
      - 分数: "1 \\n N \\n N"  → "\\frac{1}{N}"
      - 下标: "Ti" (在公式中)  → "T_i"
      - 求和: "∑\\ni=1\\nN"   → "\\sum_{i=1}^{N}"
      - 集合包含: "∈Hhal"      → "\\in H_{hal}"
      - 特殊减号: "A − B"      → "A - B"  (Unicode minus → ASCII minus)
      - 换行括弧: "(1)\\n(2)"  → "(1)(2)"
      - 编号前置: "\\n(1)\\n"  → "\\tag{1}"
    """

    lines = text.split('\n')
    result = []
    i = 0

    while i < len(lines):
        line = lines[i]

        # ─────────────────────────────────────────
        # 1. 检测公式行（包含关键数学符号的行）
        # ─────────────────────────────────────────
        math_indicators = [
            r'\\frac', r'\\sum', r'\\int', r'\\prod',
            r'\bFPR\b', r'\bHR\b', r'\bFNHR\b', r'\bRecall\b',
            r'\bPrecision\b', r'\bAccuracy\b', r'\bF1\b',
            r'\bN\b', r'\bM\b', r'\bK\b',     # 通常是公式变量
            r'∑', r'∫', r'∏', r'∈', r'⊆', r'⊂',
            r'\^{', r'_{',
        ]
        is_math_line = any(re.search(p, line) for p in math_indicators)

        if not is_math_line:
            result.append(line)
            i += 1
            continue

        # ─────────────────────────────────────────
        # 2. 修复特殊减号: Unicode − → ASCII -
        #    例如 "A − B" → "A - B"
        # ─────────────────────────────────────────
        line = re.sub(r'(\w)\s*−\s*(\w)', r'\1 - \2', line)

        # ─────────────────────────────────────────
        # 3. 修复破碎的分数: "1 \n N \n N" → "\frac{1}{N}"
        #    匹配: 行尾数字 + 下一行单字符(变量) + 下一行相同变量
        # ─────────────────────────────────────────
        # 向前看 2 行，尝试合并分数
        if i + 2 < len(lines):
            next1 = lines[i + 1].strip()
            next2 = lines[i + 2].strip()
            # 模式: 分子 + 分母(单变量) + 重复分母
            m = re.match(r'^(\d+)$', next1)
            if m and next2 == next1:
                numerator = m.group(1)
                # 跳过这两行，在当前位置插入合并后的分数
                line = re.sub(
                    r'\\frac\s*\{[^}]*\}\s*\{[^}]*\}',  # 已有 \frac 就不再处理
                    f'\\frac{{{numerator}}}{{{next1}}}',
                    line
                )
                if '\\frac{' not in line:
                    line = f'\\frac{{{numerator}}}{{{next1}}}'
                i += 3  # 跳过被合并的 2 行
                result.append(line)
                continue

        # ─────────────────────────────────────────
        # 4. 修复 ∑ 求和式: "∑\ni=1\nN" → "\sum_{i=1}^{N}"
        # ─────────────────────────────────────────
        if '∑' in line and i + 2 < len(lines):
            next1 = lines[i + 1].strip()
            next2 = lines[i + 2].strip()
            if re.match(r'^[ijkn]=\d+$', next1) and next2.isdigit():
                line = re.sub(r'∑', f'\\sum_{{{next1}}}^{{{next2}}}', line)
                i += 3
                result.append(line)
                continue

        # ─────────────────────────────────────────
        # 5. 修复下标: Ti → T_i (在公式上下文中)
        #    匹配公式变量如: FPR, HR, FNHR, Mocha 等后面跟小写字母
        # ─────────────────────────────────────────
        formula_vars = ['FPR', 'HR', 'FNHR', 'Mocha', 'Recall', 'Precision',
                        'Accuracy', 'F1', 'T', 'N', 'M', 'K', 'D', 'B']
        for var in formula_vars:
            # 匹配 var 后紧跟小写字母（如下标）
            line = re.sub(
                rf'\b({var})([a-z])\b',
                rf'\1_\2',
                line
            )

        # ─────────────────────────────────────────
        # 6. 修复集合成员: ∈Hhal → ∈ H_{hal}
        # ─────────────────────────────────────────
        line = re.sub(r'∈([A-Z][a-z]+)', r'\\in H_{\\text{\1}}', line)

        # ─────────────────────────────────────────
        # 7. 修复括弧中的编号: "(1)\n(2)" → "(1)(2)"
        # ─────────────────────────────────────────
        line = re.sub(r'\)\s*\n\s*\(', ')(', line)

        result.append(line)
        i += 1

    text = '\n'.join(result)

    # ─────────────────────────────────────────
    # 8. 全局行内修复：编号括弧 \n(1) → \tag{1}
    # ─────────────────────────────────────────
    text = re.sub(r'\n\(\s*(\d+)\s*\)\s*\n', r'\n\\tag{\1}\n', text)
    text = re.sub(r'\\tag\{(\d+)\}\s*\\tag\{(\d+)\}', r'\\tag{\1} \\tag{\2}', text)

    # ─────────────────────────────────────────
    # 9. 清理连续空行为单一空行
    # ─────────────────────────────────────────
    text = re.sub(r'\n{3,}', r'\n\n', text)

    return text


def main():
    parser = argparse.ArgumentParser(
        description='修复 pymupdf 提取的破碎 LaTeX 公式'
    )
    parser.add_argument('input', help='输入 Markdown 文件路径')
    parser.add_argument(
        'output', nargs='?', help='输出 Markdown 文件路径（默认覆盖输入）'
    )
    args = parser.parse_args()

    with open(args.input, 'r', encoding='utf-8') as f:
        content = f.read()

    fixed = fix_math_formulas(content)
    out_path = args.output or args.input

    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(fixed)

    print(f"✅ 公式修复完成: {out_path}")


if __name__ == '__main__':
    main()
