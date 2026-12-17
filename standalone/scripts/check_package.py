"""GW4.4 打包核验脚本 —— 检查打包分发与产品化要素。

断言：
  1. `.gitignore` 含 `dist/` 与 `build/`（PyInstaller 产物不入库）
  2. `python -m ai_shadowbot --version` 输出含版本号
  3. `/api/version` 端点可被静态扫描发现（gen_api_types.py 风格正则）

输出：全部通过时打印 `PACKAGE_OK` 并以退出码 0 退出；否则打印失败项退出码 1。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GITIGNORE = os.path.join(BASE, ".gitignore")
GATEWAY = os.path.join(BASE, "ai_shadowbot", "l5_gateway.py")

# 与 gen_api_types.py 一致的路由扫描正则
DECO_RE = re.compile(r"@app\.(get|post|put|delete|patch)\(\s*[\"']([^\"']+)[\"']")


def check_gitignore() -> bool:
    """.gitignore 含 dist/ 与 build/。"""
    try:
        text = open(GITIGNORE, encoding="utf-8").read()
    except OSError as e:
        print(f"[FAIL] 无法读取 .gitignore: {e}")
        return False
    ok = re.search(r"^dist/\s*$", text, re.M) is not None
    ok = ok and re.search(r"^build/\s*$", text, re.M) is not None
    if not ok:
        print("[FAIL] .gitignore 缺少 dist/ 或 build/")
    else:
        print("[OK] .gitignore 含 dist/ 与 build/")
    return ok


def check_cli_version() -> bool:
    """python -m ai_shadowbot --version 输出含版本号。"""
    try:
        out = subprocess.run(
            [sys.executable, "-m", "ai_shadowbot", "--version"],
            capture_output=True, text=True, cwd=BASE, timeout=30,
        )
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] --version 执行异常: {e}")
        return False
    ver = out.stdout.strip()
    if out.returncode != 0 or not ver or not re.search(r"\d+\.\d+\.\d+", ver):
        print(f"[FAIL] --version 输出无效: rc={out.returncode} out={ver!r} err={out.stderr.strip()!r}")
        return False
    print(f"[OK] python -m ai_shadowbot --version -> {ver}")
    return True


def check_api_version_endpoint() -> bool:
    """静态扫描 /api/version 端点存在。"""
    try:
        text = open(GATEWAY, encoding="utf-8").read()
    except OSError as e:
        print(f"[FAIL] 无法读取 l5_gateway.py: {e}")
        return False
    found = [p for m, p in DECO_RE.findall(text) if p == "/api/version"]
    if not found:
        print("[FAIL] 未发现 /api/version 端点（静态扫描）")
        return False
    print("[OK] /api/version 端点存在")
    return True


def main() -> int:
    checks = [
        ("gitignore", check_gitignore),
        ("cli_version", check_cli_version),
        ("api_version_endpoint", check_api_version_endpoint),
    ]
    failed = [name for name, fn in checks if not fn()]
    if failed:
        print(f"[FAIL] 打包核验未通过: {', '.join(failed)}")
        return 1
    print("PACKAGE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
