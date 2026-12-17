"""文档可读性核验（GW8 检测总命令）。

断言：
  1. AGENTS.md 功能矩阵行数 >= 30
  2. README.md 有 8 个 "## " 二级标题
  3. docs/shadowbot-parity-matrix.md 存在
  4. CHANGELOG.md 存在
  5. docs/release-process.md 存在
  6. data/examples/ 下至少 1 个可解析 json

输出含 `DOCS_OK` 且退出码 0 才通过。

用法: python scripts/check_docs.py
"""
import glob
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    failures = []

    # 1. 功能矩阵行数
    ag = open(os.path.join(BASE, "AGENTS.md"), encoding="utf-8").read()
    n_feat = len(re.findall(r"^\| F\d{3} ", ag, re.M))
    if n_feat < 30:
        failures.append(f"AGENTS.md 功能矩阵行数 {n_feat} < 30")

    # 2. README 二级标题数
    readme_path = os.path.join(BASE, "README.md")
    if os.path.isfile(readme_path):
        rd = open(readme_path, encoding="utf-8").read()
        n_h2 = len(re.findall(r"^## ", rd, re.M))
        if n_h2 != 8:
            failures.append(f"README.md 二级标题数 {n_h2} != 8")
    else:
        failures.append("README.md 不存在")

    # 3. 对标矩阵
    if not os.path.isfile(os.path.join(BASE, "docs", "shadowbot-parity-matrix.md")):
        failures.append("docs/shadowbot-parity-matrix.md 不存在")

    # 4. CHANGELOG
    if not os.path.isfile(os.path.join(BASE, "CHANGELOG.md")):
        failures.append("CHANGELOG.md 不存在")

    # 5. 发布流程文档
    if not os.path.isfile(os.path.join(BASE, "docs", "release-process.md")):
        failures.append("docs/release-process.md 不存在")

    # 6. 示例流程库
    exs = glob.glob(os.path.join(BASE, "data", "examples", "*.json"))
    if not exs:
        failures.append("data/examples/*.json 为空")
    else:
        for p in exs:
            try:
                json.load(open(p, encoding="utf-8"))
            except Exception as e:
                failures.append(f"{os.path.basename(p)} 解析失败: {e}")

    if failures:
        print("FAILED:")
        for f in failures:
            print("  -", f)
        sys.exit(1)

    print("DOCS_OK")


if __name__ == "__main__":
    main()
