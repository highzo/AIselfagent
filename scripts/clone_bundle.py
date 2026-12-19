#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一个分身打包，拷到 Termux / 另一台 Linux 上跑。

    python scripts/clone_bundle.py scout
    python scripts/clone_bundle.py scout -o dist/scout-android.tar.gz

目标机器上：

    tar -xzf scout-android.tar.gz -C ~
    cd ~/scout && sh termux_setup.sh

**包里带着这个分身自己的 data/settings.json（含它那把 key）**，所以：
不要发到公开群、不要传公开网盘。只想带代码就在包里删掉那个文件，
到目标机器上再填 key。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import clones  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="打包分身")
    ap.add_argument("name", help="分身名字")
    ap.add_argument("-o", "--out", default="", help="输出路径（默认 workspace/clone-<名字>.tar.gz）")
    a = ap.parse_args()
    try:
        info = clones.bundle(a.name, a.out)
    except clones.CloneError as e:
        print(f"打不了包：{e}")
        return 2
    print(json.dumps(info, ensure_ascii=False, indent=2))
    print("\n拿到手机上：")
    print(f"  tar -xzf {Path(info['path']).name} -C ~")
    print(f"  cd ~/{info['name']} && sh termux_setup.sh")
    if info.get("contains_key"):
        print("\n注意：包里含这个分身的 data/settings.json（带它那把 key），别公开发出去。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
