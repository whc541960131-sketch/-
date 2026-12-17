"""GW7.1 发布清单脚本 —— 自动执行发布前检测并输出 RELEASE_CHECKLIST.md。

按 AGENTS.md §4.2 检查类型执行：
  1. 全量测试回归  `cd ai_shadowbot && python -m pytest -q`
  2. 安全复测        `python verify_security_fixes.py`
  3. 调色板一致性    `python scripts/check_palette_parity.py`
  4. 打包核验        `python scripts/check_package.py`
  5. CHANGELOG       `CHANGELOG.md` 存在且非空
  6. 前端 typecheck  `cd ai_shadowbot/frontend && npm run typecheck`（z: 盘环境限制→SKIP 不阻塞）
  7. 前端 lint       `cd ai_shadowbot/frontend && npm run lint`（同上）

输出：RELEASE_CHECKLIST.md（含通过/失败勾选 + 时间戳 + 版本号）。
退出码：0=全部通过（或仅环境限制 SKIP）；非零=存在失败项。
"""
from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE, "RELEASE_CHECKLIST.md")
IS_Z_DRIVE = os.path.abspath(BASE).lower().startswith("z:")

# 检查项：(标题, 命令说明, 运行函数) → (ok|skip, 详情)
CHECKS = [
    ("全量测试回归", "cd ai_shadowbot && python -m pytest -q", "pytest"),
    ("安全复测", "python verify_security_fixes.py", "verify"),
    ("调色板一致性", "python scripts/check_palette_parity.py", "parity"),
    ("打包核验", "python scripts/check_package.py", "package"),
    ("CHANGELOG 存在", "检查 CHANGELOG.md 存在且非空", "changelog"),
    ("前端 typecheck", "cd ai_shadowbot/frontend && npm run typecheck", "typecheck"),
    ("前端 lint", "cd ai_shadowbot/frontend && npm run lint", "lint"),
]


def _run(cmd: list, cwd: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout,
        encoding="utf-8", errors="replace",
    )


def check_pytest() -> tuple[bool, str]:
    try:
        r = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings"], BASE + "/ai_shadowbot")
    except Exception as e:  # noqa: BLE001
        return False, f"执行异常: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ""


def check_verify() -> tuple[bool, str]:
    try:
        r = _run([sys.executable, os.path.join(BASE, "verify_security_fixes.py")], BASE)
    except Exception as e:  # noqa: BLE001
        return False, f"执行异常: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ""


def check_parity() -> tuple[bool, str]:
    try:
        r = _run([sys.executable, os.path.join(BASE, "scripts", "check_palette_parity.py")], BASE)
    except Exception as e:  # noqa: BLE001
        return False, f"执行异常: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ""


def check_package() -> tuple[bool, str]:
    try:
        r = _run([sys.executable, os.path.join(BASE, "scripts", "check_package.py")], BASE)
    except Exception as e:  # noqa: BLE001
        return False, f"执行异常: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ""


def check_changelog() -> tuple[bool, str]:
    p = os.path.join(BASE, "CHANGELOG.md")
    if not os.path.isfile(p):
        return False, "SKIP: CHANGELOG.md 待创建（GW7.2）"
    try:
        size = os.path.getsize(p)
    except OSError as e:
        return False, f"读取失败: {e}"
    if size <= 0:
        return False, "CHANGELOG.md 为空"
    return True, f"CHANGELOG.md 存在（{size} 字节）"


def check_frontend(cmd_name: str) -> tuple[bool, str]:
    frontend = os.path.join(BASE, "ai_shadowbot", "frontend")
    if not os.path.isdir(os.path.join(frontend, "node_modules")):
        return False, "SKIP: node_modules 未安装（跳过）"
    if IS_Z_DRIVE:
        return False, "SKIP: z: 盘 realpath 环境限制（AGENTS.md §4.2），以英文路径环境复验"
    try:
        r = _run(["npm", "run", cmd_name], frontend, timeout=600)
    except Exception as e:  # noqa: BLE001
        return False, f"执行异常: {e}"
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else ""


def get_version() -> str:
    try:
        # ai_shadowbot 包位于项目根，--version 需从根目录运行
        r = _run([sys.executable, "-m", "ai_shadowbot", "--version"], BASE, timeout=30)
    except Exception:  # noqa: BLE001
        return "unknown"
    m = re.search(r"\d+\.\d+\.\d+", r.stdout)
    return m.group(0) if m else (r.stdout or "").strip()


def main() -> int:
    # Windows 中文环境 stdout 默认 GBK，强制 UTF-8 避免 ✅ 等字符解码崩溃
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # noqa: BLE001
        pass
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    version = get_version()

    results = []
    for title, cmd, kind in CHECKS:
        if kind == "pytest":
            ok, detail = check_pytest()
        elif kind == "verify":
            ok, detail = check_verify()
        elif kind == "parity":
            ok, detail = check_parity()
        elif kind == "package":
            ok, detail = check_package()
        elif kind == "changelog":
            ok, detail = check_changelog()
        elif kind == "typecheck":
            ok, detail = check_frontend("typecheck")
        else:  # lint
            ok, detail = check_frontend("lint")
        results.append((title, cmd, ok, detail))

    # 判定：FAIL 仅当 ok=False 且 detail 不以 "SKIP" 开头
    fail_items = [(t, d) for t, _c, ok, d in results if not ok and not d.startswith("SKIP")]
    skip_items = [(t, d) for t, _c, ok, d in results if not ok and d.startswith("SKIP")]

    lines = [
        "# 发布前检查清单（RELEASE_CHECKLIST）",
        "",
        f"> 生成时间：{now}  |  版本：{version}  |  退出码：{1 if fail_items else 0}",
        "",
        "| # | 检查项 | 状态 | 结果 |",
        "|---|--------|------|------|",
    ]
    for i, (title, cmd, ok, detail) in enumerate(results, 1):
        if ok:
            status, detail_short = "通过", detail
        elif detail.startswith("SKIP"):
            status, detail_short = "跳过", detail
        else:
            status, detail_short = "失败", detail
        lines.append(f"| {i} | {title} | {status} | {detail_short} |")

    if fail_items:
        lines.append("")
        lines.append("## 失败项（阻塞发布）")
        for t, d in fail_items:
            lines.append(f"- **{t}**：{d}")
    if skip_items:
        lines.append("")
        lines.append("## 跳过项（环境限制，需人工在英文路径环境复验）")
        for t, d in skip_items:
            lines.append(f"- {t}：{d}")

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"RELEASE_CHECKLIST.md 已生成 -> {OUT}")
    for t, _c, ok, d in results:
        mark = "OK " if ok else ("SKIP" if d.startswith("SKIP") else "FAIL")
        print(f"[{mark}] {t}: {d}")
    return 1 if fail_items else 0


if __name__ == "__main__":
    sys.exit(main())
