"""打一个能直接拷到 Linux / 机器人上跑的干净包。

    python scripts/build-linux-package.py            # 生成 release-linux/
    python scripts/build-linux-package.py --clean    # 顺便清掉项目里的一次性产物

为什么要有这个脚本：
项目根目录攒了一堆跑任务时留下的一次性脚本（_task_dispatch*.py、_verify*.py）、
备份（*.bak-r2）、编译缓存（__pycache__），还有 data/ 里的 API Key、浏览器登录态、
253MB 的 Windows 二进制。直接 `cp -r` 拷到机器人上，既慢又把密钥搬走了。
这里按白名单复制，只带源码和界面，配置到新机器上重新填。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "release-linux"
PKG_NAME = "AIselfagent-linux"

# 白名单：顶层直接带过去的文件
TOP_FILES = ["run.py", "start.sh", "install.sh", "requirements.txt",
             "requirements-training.txt", "README.md"]

# 这些目录整个复制，但按下面的规则过滤内容
TOP_DIRS = ["app", "web", "skills"]

# 明确不带的
SKIP_DIR_NAMES = {"__pycache__", "node_modules", ".git", ".venv", "reference",
                  "tests", "tools", "out", "runtime", "backups", "browser",
                  "browser-profiles", "moli", "output"}
SKIP_SUFFIX = {"pyc", "pyo", "bak", "log", "db", "db-wal", "db-shm", "exe", "dll",
               "so", "dylib", "zip", "7z", "tar", "gz", "png", "jpg", "jpeg",
               "webp", "mp4", "mp3", "wav", "onnx", "bin", "safetensors", "pt",
               "ckpt", "csv", "parquet", "arrow"}
SKIP_NAME_HINTS = ("bak-r", "bak-", ".bak", ".tmp", "~")

# 空目录：新机器上要有的（首次启动会往里写）
EMPTY_DIRS = ["data", "workspace", "logs", "out"]


def skip_file(p: Path) -> bool:
    name = p.name
    if name.startswith(".") and name not in (".gitkeep",):
        return True
    if any(h in name for h in SKIP_NAME_HINTS):
        return True
    if p.suffix.lower().lstrip(".") in SKIP_SUFFIX:
        # locales 里的 json、web 里的 svg 要留
        if p.suffix.lower() in (".json", ".svg", ".png", ".jpg"):
            return False
        return True
    return False


def skip_dir(p: Path) -> bool:
    return p.name in SKIP_DIR_NAMES


def copy_tree(src: Path, dst: Path, keep=("*.py", "*.html", "*.js", "*.css", "*.svg",
                                         "*.json", "*.md", "*.txt", "*.toml", "*.yaml",
                                         "*.yml", "*.ico", "*.woff2", "*.ttf")) -> int:
    n = 0
    for dirpath, dirnames, filenames in os.walk(src):
        d = Path(dirpath)
        dirnames[:] = [x for x in dirnames if not skip_dir(d / x)]
        rel = d.relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for f in filenames:
            fp = d / f
            if skip_file(fp):
                continue
            if not any(fp.match(k) for k in keep):
                continue
            shutil.copy2(fp, target_dir / f)
            n += 1
    return n


def write_lf(path: Path) -> None:
    """Linux 上跑 .sh 必须是 LF，否则报 bad interpreter: /bin/bash^M。"""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    path.write_bytes(data)


def clean_project(verbose: bool = True) -> list[str]:
    """删掉项目里的一次性产物。只删明确属于垃圾的东西，配置备份一律保留。"""
    removed: list[str] = []
    patterns = ["_task_dispatch*.py", "_verify*.py",
                "python_missing.txt", "app/*.bak-r*",
                "app/*.bak", "training/*.bak-r*"]
    for pat in patterns:
        for p in ROOT.glob(pat):
            if p.is_file():
                removed.append(p.name)
                p.unlink()
    for p in ROOT.rglob("__pycache__"):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(str(p.relative_to(ROOT)) + "/")
    if verbose:
        for r in removed:
            print("  删除", r)
    return removed


def build(clean_first: bool = False) -> Path:
    if clean_first:
        print("① 清理一次性产物")
        clean_project()
    else:
        print("① 跳过清理（要清理加 --clean）")

    print("② 准备目录")
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    pkg = OUT_DIR / PKG_NAME
    pkg.mkdir(parents=True)

    n_files = 0
    for f in TOP_FILES:
        src = ROOT / f
        if src.exists():
            shutil.copy2(src, pkg / f)
            if f.endswith(".sh"):
                write_lf(pkg / f)
                os.chmod(pkg / f, 0o755)
            n_files += 1
        else:
            print("  缺少", f)

    for d in TOP_DIRS:
        src = ROOT / d
        if not src.exists():
            continue
        cnt = copy_tree(src, pkg / d)
        n_files += cnt
        print(f"  {d}/  {cnt} 个文件")

    # training 只要脚本，不要数据集和权重
    tr_src = ROOT / "training"
    if tr_src.exists():
        (pkg / "training").mkdir(exist_ok=True)
        cnt = 0
        for p in tr_src.glob("*.py"):
            shutil.copy2(p, pkg / "training" / p.name)
            cnt += 1
        n_files += cnt
        if cnt:
            print(f"  training/  {cnt} 个脚本（不含 data/output）")

    for d in EMPTY_DIRS:
        (pkg / d).mkdir(exist_ok=True)
        (pkg / d / ".gitkeep").write_text("", encoding="utf-8")

    # 文档与自检（放在 scripts/ 下，是长期资产，不是一次性产物）
    readme = ROOT / "scripts" / "README-LINUX.md"
    if readme.exists():
        shutil.copy2(readme, pkg / "README-LINUX.md")
        n_files += 1
    check = ROOT / "scripts" / "linux-check.sh"
    if check.exists():
        dst = pkg / "linux-check.sh"
        shutil.copy2(check, dst)
        write_lf(dst)
        os.chmod(dst, 0o755)
        n_files += 1

    print("③ 打包压缩")
    stamp = time.strftime("%Y%m%d")
    tar_path = OUT_DIR / f"{PKG_NAME}-{stamp}.tar.gz"
    zip_path = OUT_DIR / f"{PKG_NAME}-{stamp}.zip"
    _make_tar(pkg, tar_path)
    _make_zip(pkg, zip_path)

    size_tar = tar_path.stat().st_size / 1024 / 1024
    size_zip = zip_path.stat().st_size / 1024 / 1024
    print(f"\n完成：{n_files} 个文件")
    print(f"  目录  {pkg}")
    print(f"  tar   {tar_path.name}  {size_tar:.1f} MB")
    print(f"  zip   {zip_path.name}  {size_zip:.1f} MB")
    return pkg


def _iter(pkg: Path):
    for dirpath, dirnames, filenames in os.walk(pkg):
        dirnames.sort()
        for f in sorted(filenames):
            p = Path(dirpath) / f
            yield p


def _mode(p: Path) -> int:
    return 0o755 if p.suffix == ".sh" else 0o644


def _make_tar(pkg: Path, out: Path) -> None:
    import tarfile
    with tarfile.open(out, "w:gz") as tar:
        # 只加目录自身这一个条目；不 recursive，否则等下逐个 addfile 会出现重复条目
        tar.add(pkg, arcname=PKG_NAME, recursive=False)
        for p in _iter(pkg):
            arc = Path(PKG_NAME) / p.relative_to(pkg)
            ti = tar.gettarinfo(str(p), str(arc))
            ti.mode = _mode(p)
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            with open(p, "rb") as fh:
                tar.addfile(ti, fh)


def _make_zip(pkg: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in _iter(pkg):
            info = zipfile.ZipInfo(str(Path(PKG_NAME) / p.relative_to(pkg)))
            info.external_attr = (_mode(p) & 0xFFFF) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true", help="顺便删掉项目里的一次性产物")
    args = ap.parse_args()
    sys.exit(0 if build(args.clean) else 1)
