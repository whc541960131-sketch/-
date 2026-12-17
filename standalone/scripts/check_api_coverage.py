"""
API 覆盖核验：比对后端路由（l5_gateway.py 装饰器）与前端的实际调用路径
（ai_shadowbot/frontend/src/api-service.ts 中 req(...) 的静态路径）。

输出：
  - 前端调用了但后端没有的端点（前端漂移，需排查）
  - 后端有但前端未调用的业务端点（可选登记，非阻断）

用法: python scripts/check_api_coverage.py
"""
import json
import os
import re

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GATEWAY = os.path.join(BASE, "ai_shadowbot", "l5_gateway.py")
API_SERVICE = os.path.join(BASE, "ai_shadowbot", "frontend", "src", "api-service.ts")

DECO_RE = re.compile(r"@app\.(get|post|put|delete|patch)\(\s*[\"']([^\"']+)[\"']")
# 匹配前端 req(...) 中的静态字符串字面量（不含 ${）
REQ_RE = re.compile(r"req<[^>]*>\(\s*[\"']([^\"'$]+)[\"']")


def main() -> None:
    gw_text = open(GATEWAY, encoding="utf-8").read()
    backend = {
        (m.upper(), p) for m, p in DECO_RE.findall(gw_text)
    }
    backend_paths = {p for _, p in backend if p.startswith(("/api", "/l5"))}

    svc_text = open(API_SERVICE, encoding="utf-8").read()
    frontend_static = set(REQ_RE.findall(svc_text))

    # 前端漂移：调用了但后端没这个静态路径
    drift = sorted(p for p in frontend_static if p not in backend_paths)

    print("=== API 覆盖核验 ===")
    print(f"后端业务端点: {len(backend_paths)}")
    print(f"前端静态调用路径: {len(frontend_static)}")
    if drift:
        print(f"未覆盖（前端调用但后端无此路由）: {len(drift)}")
        for p in drift:
            print(f"  [缺失] {p}")
        raise SystemExit(1)
    else:
        print("未覆盖: 0 个  前端静态调用路径全部命中后端口径")


if __name__ == "__main__":
    main()
