"""调色板与动作表一致性核验（W5 检测总命令）。

比对：
  - ai_shadowbot/actions.py 的 ACTION_TYPES（动作全表）
  - ai_shadowbot/canvas_api.py 的 PALETTE_NODES（画布可拖拽节点）

输出「后端有但画布缺失」的动作清单；缺失数为 0 才通过。

用法: python scripts/check_palette_parity.py
"""
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    actions_src = open(os.path.join(BASE, "ai_shadowbot", "actions.py"), encoding="utf-8").read()
    canvas_src = open(os.path.join(BASE, "ai_shadowbot", "canvas_api.py"), encoding="utf-8").read()
    specs_src = open(os.path.join(BASE, "ai_shadowbot", "frontend", "src", "nodes", "specs.ts"), encoding="utf-8").read()

    action_types = set(re.findall(r'"type": "([a-z_0-9]+)"', actions_src))
    palette_types = set(re.findall(r'"type": "([a-z_0-9]+)"', canvas_src))
    spec_kinds = set(re.findall(r"kind: '([a-z_0-9]+)'", specs_src))

    # 画布可用 = 调色板登记 且 前端 spec 有定义
    usable = palette_types & spec_kinds
    # 后端已实现但画布不可用（缺失）
    missing = sorted(t for t in action_types if t not in usable and t not in {"function", "object"})

    print("=== 调色板/动作一致性核验 ===")
    print(f"actions.py 动作: {len(action_types)}")
    print(f"PALETTE_NODES: {len(palette_types)}")
    print(f"specs.ts 节点: {len(spec_kinds)}")
    print(f"画布可用节点: {len(usable)}")
    if missing:
        print(f"缺失（后端有但画布不可用）: {len(missing)}")
        for m in missing:
            print(f"  - {m}")
        sys.exit(1)
    else:
        print("缺失: 0 个，动作全表已暴露到画布")


if __name__ == "__main__":
    main()
