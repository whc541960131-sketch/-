"""GW4.2 python -m ai_shadowbot 入口。

用法:
    python -m ai_shadowbot --version    # 输出版本号
    python -m ai_shadowbot              # 打印帮助并退出
"""
from __future__ import annotations

import sys


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv or "-V" in argv:
        from ai_shadowbot import get_version
        print(get_version())
        return 0
    # 帮助
    print("AI 版影刀 (ai-shadowbot)")
    print("用法: python -m ai_shadowbot --version")
    return 0


if __name__ == "__main__":
    sys.exit(main())
