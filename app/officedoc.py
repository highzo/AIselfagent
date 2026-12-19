"""Office 文档的可视化预览与就地修改 —— 只用标准库。

聊天窗里点开一个文件，要能看到它「长什么样」，还要能改。做法不是调 Office、
不是装 LibreOffice、也不是上 OnlyOffice（那要 Docker 和 2GB 内存），而是：

    .docx / .xlsx / .pptx 本质就是 zip + 一堆 XML
        读 → 解析成前端能画的 JSON（段落/表格/单元格/形状）
        写 → 改对应的那段 XML，重新打包回 zip

好处是零依赖、全平台（Windows / Linux / 麒麟 / RK3588 都一样）、离线可用，
文件还是原生的 Office 文件，改完用 Word/WPS 打开完全正常。

  view(path)             → 结构化视图（前端据此渲染）
  save(path, edits)      → 就地改（先备份，再写临时文件，最后原子替换）
  asset(path, part)      → 文档内嵌的图片等资源字节
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

MAX_BYTES = 200 * 1024 * 1024      # 再大就别在浏览器里渲染了
MAX_CELLS = 30_000                 # 一次最多画这么多单元格
MAX_ROWS = 4_000
MAX_SLIDES = 200
MAX_BLOCKS = 4_000
BACKUP_KEEP = 30

OOXML = {".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"}
LEGACY = {".doc", ".xls", ".ppt"}
PDF = {".pdf"}
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg", ".ico", ".avif"}
TEXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".xml", ".html",
    ".htm", ".css", ".scss", ".js", ".jsx", ".ts", ".tsx", ".vue", ".py", ".rb",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".php",
    ".swift", ".sql", ".sh", ".bat", ".ps1", ".lua", ".r", ".m", ".tex",
}

IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
              ".svg": "image/svg+xml", ".ico": "image/x-icon", ".avif": "image/avif"}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def _unesc(s: str) -> str:
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
             .replace("&apos;", "'").replace("&amp;", "&"))


def _attr(tag: str, name: str, default: str = "") -> str:
    m = re.search(r'\b%s\s*=\s*"([^"]*)"' % re.escape(name), tag or "")
    return m.group(1) if m else default


def _text_of(xml: str) -> str:
    """把一段 OOXML 里的文字抠出来（保留段落/换行边界）。"""
    xml = re.sub(r"(?is)<w:tab[^>]*/>|<a:tab[^>]*/>", "\t", xml)
    xml = re.sub(r"(?is)<w:br[^>]*/>|<a:br[^>]*/>", "\n", xml)
    xml = re.sub(r"(?is)</w:p>|</a:p>", "\n", xml)
    xml = re.sub(r"(?s)<[^>]+>", "", xml)
    return re.sub(r"\n{3,}", "\n\n", _unesc(xml)).strip()


def _mime(path: Path) -> str:
    return IMAGE_MIME.get(path.suffix.lower(), "application/octet-stream")


def _col_index(ref: str) -> int:
    m = re.match(r"([A-Z]+)", (ref or "").upper())
    if not m:
        return 0
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _col_name(idx: int) -> str:
    s = ""
    idx += 1
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def _num(v: str) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# zip 读写
# ---------------------------------------------------------------------------
def _zip(path: Path) -> zipfile.ZipFile:
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB，不在浏览器里渲染")
    z = zipfile.ZipFile(path)
    if "[Content_Types].xml" not in z.namelist():
        z.close()
        raise ValueError("不是有效的 Office 文件（缺少 [Content_Types].xml）")
    return z


def _read(z: zipfile.ZipFile, name: str) -> str:
    try:
        return z.read(name).decode("utf-8", "replace")
    except KeyError:
        return ""


def _rezip(src: Path, changes: dict[str, bytes]) -> None:
    """把 changes 里的部件替换掉，其余原样搬过去；先写 .tmp 再原子替换。"""
    tmp = src.with_name(src.name + ".ai-tmp")
    try:
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp, "w") as zout:
            for item in zin.infolist():
                data = changes.get(item.filename)
                if data is None:
                    data = zin.read(item.filename)
                zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                zi.compress_type = item.compress_type
                zi.external_attr = item.external_attr
                zi.internal_attr = item.internal_attr
                zi.create_system = item.create_system
                zout.writestr(zi, data)
        os.replace(tmp, src)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _backup(path: Path) -> str:
    """改之前存一份到 data/backups。工作区可能被用户指到任何盘，所以锚在项目目录上，
    不能靠 path.parent 往上数。"""
    try:
        from . import config
        root = config.DATA_DIR / "backups"
        root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = root / f"{path.stem}.{stamp}{path.suffix}"
        shutil.copy2(path, target)
        olds = sorted(root.glob(f"{path.stem}.*{path.suffix}"), key=lambda p: p.stat().st_mtime)
        for old in olds[:-BACKUP_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        return str(target)
    except Exception:
        return ""


def _rels(z: zipfile.ZipFile, part: str) -> dict[str, str]:
    """部件的关系表：rId → 绝对部件名（相对文档根）。"""
    head, _, tail = part.rpartition("/")
    rel_name = f"{head}/_rels/{tail}.rels" if head else f"_rels/{tail}.rels"
    xml = _read(z, rel_name)
    out: dict[str, str] = {}
    for m in re.finditer(r"<Relationship\b[^>]*>", xml):
        tag = m.group(0)
        rid, target = _attr(tag, "Id"), _attr(tag, "Target")
        if not rid or not target:
            continue
        if _attr(tag, "TargetMode") == "External":
            out[rid] = target
            continue
        if target.startswith("/"):
            out[rid] = target.lstrip("/")
        else:
            base = head
            parts = (base + "/" + target).split("/") if base else target.split("/")
            stack: list[str] = []
            for p in parts:
                if p in ("", "."):
                    continue
                if p == "..":
                    if stack:
                        stack.pop()
                    continue
                stack.append(p)
            out[rid] = "/".join(stack)
    return out


# ---------------------------------------------------------------------------
# 对外：视图
# ---------------------------------------------------------------------------
def kind_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".docx", ".docm"):
        return "docx"
    if ext in (".xlsx", ".xlsm"):
        return "xlsx"
    if ext in (".pptx", ".pptm"):
        return "pptx"
    if ext in PDF:
        return "pdf"
    if ext in IMAGE:
        return "image"
    if ext in LEGACY:
        return "legacy"
    if ext in (".csv", ".tsv"):
        return "csv"
    if ext in TEXT:
        return "text"
    return "binary"


def view(path: str | Path, *, force: bool = False) -> dict:
    p = Path(path)
    base = {
        "ok": True, "name": p.name, "path": str(p), "ext": p.suffix.lower(),
        "size": 0, "kind": "binary", "editable": False, "warning": "",
        "mtime": 0, "meta": {},
    }
    if not p.exists() or not p.is_file():
        return {**base, "ok": False, "warning": f"文件不存在：{p}"}
    base["size"] = p.stat().st_size
    base["mtime"] = p.stat().st_mtime
    kind = kind_of(p)
    base["kind"] = kind

    try:
        if kind == "docx":
            out = _docx_view(p)
        elif kind == "xlsx":
            out = _xlsx_view(p)
        elif kind == "pptx":
            out = _pptx_view(p)
        elif kind == "csv":
            out = _csv_view(p)
        elif kind == "text":
            out = _text_view(p)
        elif kind == "image":
            out = _image_view(p)
        elif kind == "pdf":
            out = _pdf_view(p)
        elif kind == "legacy":
            out = {"editable": False,
                   "warning": f"{p.suffix} 是 97-2003 的老二进制格式，浏览器里没法还原排版。"
                              "用 WPS/Office 另存为 .docx / .xlsx / .pptx 就能看和改。"}
        else:
            out = {"editable": False, "warning": "这个类型没有内置预览。"}
    except Exception as e:                       # 坏文件不能把面板打黑
        return {**base, "ok": False,
                "warning": f"解析失败（{type(e).__name__}: {e}）"}

    base.update(out)
    return base


def asset(path: str | Path, part: str) -> tuple[bytes, str]:
    """取 OOXML 里内嵌的媒体（图片/字体）。part 必须是包内真实存在的成员。"""
    p = Path(path)
    if p.suffix.lower() not in OOXML:
        raise ValueError("只有 Office 文件才按部件取资源")
    with _zip(p) as z:
        names = set(z.namelist())
        if part not in names:
            raise KeyError(part)
        ext = Path(part).suffix.lower()
        return z.read(part), IMAGE_MIME.get(ext, "application/octet-stream")


# ---------------------------------------------------------------------------
# docx
# ---------------------------------------------------------------------------
# 段落不能嵌套，所以「先匹配整张表、再匹配段落」的交替正则不会切错；
# w:pPr / w:tblPr 这类标签因为 \b 后面紧跟字母，不会被误认成 w:p / w:tbl。
_RE_BLOCK = re.compile(r"<w:tbl\b[^>]*>.*?</w:tbl>|<w:p\b[^>]*/>|<w:p\b[^>]*>.*?</w:p>", re.S)
_RE_P = re.compile(r"<w:p\b[^>]*/>|<w:p\b[^>]*>.*?</w:p>", re.S)
_RE_TBL = re.compile(r"<w:tbl\b[^>]*>.*?</w:tbl>", re.S)

_HEADING = {"heading1": 1, "heading2": 2, "heading3": 3, "heading4": 4,
            "heading5": 5, "heading6": 6,
            "标题1": 1, "标题2": 2, "标题3": 3, "标题4": 4, "标题5": 5, "标题6": 6}
_TITLE = {"title", "标题", "subtitle", "副标题"}


def _docx_view(p: Path) -> dict:
    with _zip(p) as z:
        xml = _read(z, "word/document.xml")
        rels = _rels(z, "word/document.xml")
        page = _docx_page(xml)
        blocks: list[dict] = []
        pi = 0
        ti = 0
        truncated = False

        for m in _RE_BLOCK.finditer(xml):
            raw = m.group(0)
            if raw.startswith("<w:tbl"):
                ti += 1
                if len(blocks) >= MAX_BLOCKS:
                    truncated = True
                    continue
                table = _docx_table(raw, rels)
                if table:
                    table["tn"] = ti - 1      # 第几张表，改单元格时按这个定位
                    blocks.append(table)
                continue
            if len(blocks) >= MAX_BLOCKS:
                truncated = True
                pi += 1
                continue
            blocks.append(_docx_para(raw, pi, rels))
            pi += 1

    warn = ""
    if truncated:
        warn = f"文档很长，只画了前 {MAX_BLOCKS} 块。"
    elif not blocks:
        warn = "文档是空的（或者内容全在文本框里，暂不支持）。"
    return {"blocks": blocks, "page": page, "editable": True, "warning": warn,
            "meta": {"blocks": len(blocks), "paragraphs": pi}}


def _docx_page(xml: str) -> dict:
    # 有些生成器（md→docx、程序化导出）根本不写 <w:sectPr>，那就按 A4 算 ——
    # 否则页面宽度是 0，正文会被挤成一列竖排的字。
    w, h = 11906, 16838
    m = re.search(r"<w:pgSz\b[^>]*/>", xml)
    if m:
        w = int(_num(_attr(m.group(0), "w:w", "11906")) or 11906)
        h = int(_num(_attr(m.group(0), "w:h", "16838")) or 16838)
    mar = re.search(r"<w:pgMar\b[^>]*/>", xml)
    margins = {"t": 1440, "r": 1440, "b": 1440, "l": 1440}
    if mar:
        tag = mar.group(0)
        margins = {"t": int(_num(_attr(tag, "w:top", "1440")) or 1440),
                   "r": int(_num(_attr(tag, "w:right", "1440")) or 1440),
                   "b": int(_num(_attr(tag, "w:bottom", "1440")) or 1440),
                   "l": int(_num(_attr(tag, "w:left", "1440")) or 1440)}
    # twips → CSS px（1px = 15 twips）
    return {"w": round(w / 15), "h": round(h / 15),
            "m": {k: round(v / 15) for k, v in margins.items()}}


def _run_style(rpr: str) -> dict:
    st: dict = {}
    if not rpr:
        return st
    if re.search(r"<w:b\b(?!\s*w:val\s*=\s*[\"'](?:0|false))", rpr):
        st["b"] = 1
    if re.search(r"<w:i\b(?!\s*w:val\s*=\s*[\"'](?:0|false))", rpr):
        st["i"] = 1
    u = re.search(r"<w:u\b[^>]*/>", rpr)
    if u and _attr(u.group(0), "w:val", "single") != "none":
        st["u"] = 1
    if re.search(r"<w:strike\b", rpr):
        st["s"] = 1
    sz = re.search(r"<w:sz\b[^>]*/>", rpr)
    if sz:
        v = _num(_attr(sz.group(0), "w:val"))
        if v:
            st["sz"] = round(v / 2, 1)          # 半磅 → 磅
    color = re.search(r"<w:color\b[^>]*/>", rpr)
    if color:
        v = _attr(color.group(0), "w:val")
        if v and v.lower() not in ("auto", "000000"):
            st["c"] = "#" + v[-6:]
    hl = re.search(r"<w:highlight\b[^>]*/>", rpr)
    if hl:
        st["hl"] = _attr(hl.group(0), "w:val", "yellow")
    return st


def _docx_runs(p_xml: str, rels: dict[str, str]) -> list[dict]:
    runs: list[dict] = []
    for rm in re.finditer(r"<w:r\b[^>]*>(.*?)</w:r>", p_xml, re.S):
        body = rm.group(1)
        rpr = re.search(r"<w:rPr>(.*?)</w:rPr>", body, re.S)
        style = _run_style(rpr.group(1) if rpr else "")

        for dm in re.finditer(r"<w:drawing\b.*?</w:drawing>", body, re.S):
            drawing = dm.group(0)
            emb = re.search(r'r:embed="([^"]+)"|r:link="([^"]+)"', drawing)
            if not emb:
                continue
            rid = emb.group(1) or emb.group(2)
            target = rels.get(rid, "")
            if not target:
                continue
            ext = re.search(r"<wp:extent\b[^>]*/>", drawing)
            w = h = 0
            if ext:
                w = round((_num(_attr(ext.group(0), "cx", "0")) or 0) / 9525)
                h = round((_num(_attr(ext.group(0), "cy", "0")) or 0) / 9525)
            runs.append({"t": "img", "part": target, "w": w, "h": h})

        txt = []
        for tm in re.finditer(r"<w:t\b[^>]*>(.*?)</w:t>|<w:tab\b[^>]*/>|<w:br\b[^>]*/>", body, re.S):
            chunk = tm.group(0)
            if chunk.startswith("<w:t"):
                txt.append(_unesc(tm.group(1) or ""))
            elif chunk.startswith("<w:tab"):
                txt.append("\t")
            else:
                txt.append("\n")
        if txt:
            runs.append({"t": "text", "x": "".join(txt), **style})
    return runs


def _docx_para(p_xml: str, index: int, rels: dict[str, str]) -> dict:
    ppr_m = re.search(r"<w:pPr>(.*?)</w:pPr>", p_xml, re.S)
    ppr = ppr_m.group(1) if ppr_m else ""

    style_id = ""
    ps = re.search(r"<w:pStyle\b[^>]*/>", ppr)
    if ps:
        style_id = _attr(ps.group(0), "w:val")

    key = (style_id or "").lower().replace(" ", "").replace("-", "")
    is_title = key in _TITLE
    level = _HEADING.get(key, 0)
    if is_title:
        level = 1
    if not level:
        ol = re.search(r"<w:outlineLvl\b[^>]*/>", ppr)
        if ol:
            v = _num(_attr(ol.group(0), "w:val"))
            if v is not None and 0 <= v <= 8:
                level = int(v) + 1

    align = ""
    jc = re.search(r"<w:jc\b[^>]*/>", ppr)
    if jc:
        align = {"both": "justify", "distribute": "justify"}.get(
            _attr(jc.group(0), "w:val"), _attr(jc.group(0), "w:val"))

    bullet = ""
    num = re.search(r"<w:numPr>(.*?)</w:numPr>", ppr, re.S)
    if num:
        ilvl = re.search(r"<w:ilvl\b[^>]*/>", num.group(1))
        bullet = "list"
        if ilvl:
            bullet = int(_num(_attr(ilvl.group(0), "w:val", "0")) or 0)

    ind = 0
    im = re.search(r"<w:ind\b[^>]*/>", ppr)
    if im:
        ind = round((_num(_attr(im.group(0), "w:left", "0")) or 0) / 15)

    shd = ""
    sm = re.search(r"<w:shd\b[^>]*/>", ppr)
    if sm:
        fill = _attr(sm.group(0), "w:fill")
        if fill and fill.lower() not in ("auto", "ffffff"):
            shd = "#" + fill[-6:]

    runs = _docx_runs(p_xml, rels)
    text = "".join(r.get("x", "") for r in runs if r.get("t") == "text")
    return {
        "t": "p", "id": index, "lv": level, "tt": "title" if is_title else "",
        "al": align, "li": bullet, "ind": ind, "bg": shd, "runs": runs, "text": text,
    }


def _docx_table(tbl_xml: str, rels: dict[str, str]) -> dict | None:
    widths = [round((_num(_attr(m.group(0), "w:w", "0")) or 0) / 15)
              for m in re.finditer(r"<w:gridCol\b[^>]*/>", tbl_xml)]
    rows: list[list[dict]] = []
    for rm in re.finditer(r"<w:tr\b[^>]*>.*?</w:tr>", tbl_xml, re.S):
        row: list[dict] = []
        for cm in re.finditer(r"<w:tc\b[^>]*>.*?</w:tc>", rm.group(0), re.S):
            cell = cm.group(0)
            tcpr = re.search(r"<w:tcPr>(.*?)</w:tcPr>", cell, re.S)
            span, vmerge, fill = 1, "", ""
            if tcpr:
                p = tcpr.group(1)
                gs = re.search(r"<w:gridSpan\b[^>]*/>", p)
                if gs:
                    span = int(_num(_attr(gs.group(0), "w:val", "1")) or 1)
                vm = re.search(r"<w:vMerge\b[^>]*/?>", p)
                if vm:
                    vmerge = _attr(vm.group(0), "w:val") or "continue"
                sd = re.search(r"<w:shd\b[^>]*/>", p)
                if sd:
                    f = _attr(sd.group(0), "w:fill")
                    if f and f.lower() not in ("auto", "ffffff"):
                        fill = "#" + f[-6:]
            paras = [_docx_para(x.group(0), 0, rels) for x in _RE_P.finditer(cell)]
            text = "\n".join(x["text"] for x in paras).strip("\n")
            row.append({"span": span, "vm": vmerge, "bg": fill,
                        "text": text, "runs": paras[0]["runs"] if paras else [],
                        "al": paras[0]["al"] if paras else "",
                        "lv": paras[0]["lv"] if paras else 0})
        if row:
            rows.append(row)
    if not rows:
        return None
    return {"t": "table", "cols": widths, "rows": rows}


# ---------------------------------------------------------------------------
# xlsx
# ---------------------------------------------------------------------------
def _xlsx_shared(z: zipfile.ZipFile) -> tuple[list[str], list[str]]:
    """共享字符串表 + 富文本的纯文本版本（保留 <t> 顺序）。"""
    xml = _read(z, "xl/sharedStrings.xml")
    out = []
    for si in re.finditer(r"(?s)<si>(.*?)</si>", xml):
        out.append("".join(_unesc(t.group(1)) for t in re.finditer(r"(?s)<t\b[^>]*>(.*?)</t>", si.group(1))))
    return out, out


def _xlsx_sheets(z: zipfile.ZipFile) -> list[dict]:
    """按工作簿里的真实顺序返回 [{name, part}]。"""
    wb = _read(z, "xl/workbook.xml")
    rels = _rels(z, "xl/workbook.xml")
    names = set(z.namelist())
    out: list[dict] = []
    for m in re.finditer(r"<sheet\b[^>]*/>", wb):
        tag = m.group(0)
        rid = _attr(tag, "r:id")
        part = rels.get(rid, "")
        if not part or part not in names:
            continue
        out.append({"name": _unesc(_attr(tag, "name", "Sheet")), "part": part,
                    "state": _attr(tag, "state", "visible")})
    if not out:                                   # 兜底：按文件名排
        for n in sorted(x for x in names if re.match(r"xl/worksheets/sheet\d+\.xml$", x)):
            out.append({"name": Path(n).stem, "part": n, "state": "visible"})
    return out


def _xlsx_styles(z: zipfile.ZipFile) -> dict:
    xml = _read(z, "xl/styles.xml")
    numfmts: dict[int, str] = {}
    for m in re.finditer(r'<numFmt\b[^>]*/>', xml):
        nid = _num(_attr(m.group(0), "numFmtId"))
        if nid is not None:
            numfmts[int(nid)] = _unesc(_attr(m.group(0), "formatCode"))

    fonts = []
    fm = re.search(r"(?s)<fonts\b[^>]*>(.*?)</fonts>", xml)
    if fm:
        for f in re.finditer(r"(?s)<font>(.*?)</font>", fm.group(1)):
            body = f.group(1)
            color = re.search(r"<color\b[^>]*/>", body)
            c = ""
            if color:
                rgb = _attr(color.group(0), "rgb")
                themed = _attr(color.group(0), "theme")
                if rgb:
                    c = "#" + rgb[-6:]
                elif themed:
                    c = ""      # 主题色算不出来就不涂，比涂错强
            sz = re.search(r"<sz\b[^>]*/>", body)
            fonts.append({
                "b": 1 if re.search(r"<b\b", body) else 0,
                "i": 1 if re.search(r"<i\b", body) else 0,
                "u": 1 if re.search(r"<u\b", body) else 0,
                "c": c,
                "sz": (_num(_attr(sz.group(0), "val")) if sz else None) or 0,
            })

    fills = []
    flm = re.search(r"(?s)<fills\b[^>]*>(.*?)</fills>", xml)
    if flm:
        for f in re.finditer(r"(?s)<fill>(.*?)</fill>", flm.group(1)):
            body = f.group(1)
            if "gradientFill" in body:
                fills.append("")
                continue
            fg = re.search(r"<fgColor\b[^>]*/>", body)
            fills.append("#" + _attr(fg.group(0), "rgb")[-6:]
                         if fg and _attr(fg.group(0), "rgb") else "")

    xfs = []
    xm = re.search(r"(?s)<cellXfs\b[^>]*>(.*?)</cellXfs>", xml)
    if xm:
        for xf in re.finditer(r"(?s)<xf\b[^>]*?(?:/>|>(.*?)</xf>)", xm.group(1)):
            tag = xf.group(0)
            al = re.search(r'<alignment\b[^>]*/>', tag)
            xfs.append({
                "numFmtId": int(_num(_attr(tag, "numFmtId", "0")) or 0),
                "fontId": int(_num(_attr(tag, "fontId", "0")) or 0),
                "fillId": int(_num(_attr(tag, "fillId", "0")) or 0),
                "h": _attr(al.group(0), "horizontal") if al else "",
                "v": _attr(al.group(0), "vertical") if al else "",
                "wrap": 1 if al and _attr(al.group(0), "wrapText") in ("1", "true") else 0,
            })
    return {"numfmts": numfmts, "fonts": fonts, "fills": fills, "xfs": xfs}


_DATE_FMT_IDS = set(range(14, 23)) | {45, 46, 47}
_DATE_RE = re.compile(r"(?<!\\)[ymdhs]", re.I)


def _is_date_fmt(nid: int, numfmts: dict[int, str]) -> bool:
    if nid in _DATE_FMT_IDS:
        return True
    fmt = numfmts.get(nid, "")
    if not fmt:
        return False
    # 去掉引号里的字面量和颜色段，剩下的才是格式位
    cleaned = re.sub(r'"[^"]*"|\[[^\]]*\]', "", fmt)
    return bool(_DATE_RE.search(cleaned)) and "0" not in cleaned.replace("#", "")


def _serial_date(v: float) -> str:
    """Excel 的 1900 基准（含那个著名的 1900-02-29 bug）。"""
    try:
        base = _dt.datetime(1899, 12, 30)
        d = base + _dt.timedelta(days=v)
    except (OverflowError, ValueError):
        return str(v)
    if abs(v - int(v)) < 1e-6:
        return d.strftime("%Y-%m-%d")
    if v < 1:
        return d.strftime("%H:%M:%S")
    return d.strftime("%Y-%m-%d %H:%M")


def _fmt_number(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.10g}"


def _xlsx_view(p: Path) -> dict:
    with _zip(p) as z:
        shared, _ = _xlsx_shared(z)
        styles = _xlsx_styles(z)
        sheets_meta = _xlsx_sheets(z)
        sheets = []
        budget = MAX_CELLS
        for sm in sheets_meta:
            if sm["state"] != "visible":
                continue
            if len(sheets) >= 12:
                break
            parsed = _xlsx_sheet(z, sm, shared, styles, budget)
            budget -= parsed.pop("_cells", 0)
            sheets.append(parsed)
            if budget <= 0:
                break

    warn = ""
    if not sheets:
        warn = "工作簿里没有可见的工作表。"
    return {"sheets": sheets, "editable": True, "warning": warn,
            "meta": {"sheets": len(sheets)}}


def _xlsx_sheet(z: zipfile.ZipFile, sm: dict, shared: list[str],
                styles: dict, budget: int) -> dict:
    xml = _read(z, sm["part"])
    dim = {"r1": 0, "c1": 0, "r2": 0, "c2": 0}
    dm = re.search(r'<dimension\b[^>]*ref="([^"]+)"', xml)
    if dm:
        ref = dm.group(1)
        if ":" in ref:
            a, b = ref.split(":", 1)
            dim = {"r1": int(re.search(r"\d+", a).group()) - 1 if re.search(r"\d+", a) else 0,
                   "c1": _col_index(a), "r2": int(re.search(r"\d+", b).group()),
                   "c2": _col_index(b) + 1}

    cols: list[dict] = []
    for cm in re.finditer(r"<col\b[^>]*/>", xml):
        tag = cm.group(0)
        mn = _num(_attr(tag, "min", "1")) or 1
        mx = _num(_attr(tag, "max", "1")) or 1
        w = _num(_attr(tag, "width")) or 0
        if not w:
            continue
        cols.append({"i": int(mn) - 1, "n": int(mx - mn + 1),
                     "w": round(w * 7 + 5)})     # Excel 列宽 → px 的经验系数

    merges = [_unesc(m.group(1)) for m in re.finditer(r'<mergeCell\b[^>]*ref="([^"]+)"', xml)]

    rows: list[dict] = []
    used = 0
    for rm in re.finditer(r"(?s)<row\b(?![^>]*/>)([^>]*)>(.*?)</row>|<row\b([^>]*?)/>", xml):
        attrs = rm.group(1) or rm.group(3) or ""
        body = rm.group(2) or ""
        rnum = _num(_attr(attrs, "r"))
        if rnum is None:
            rnum = len(rows) + 1
        rnum = int(rnum)
        if rnum > MAX_ROWS:
            break
        cells: dict[int, dict] = {}
        # (?![^>]*/>) 用来把自闭合的 <c r="B5"/> 排除在「成对标签」分支之外，
        # 否则它会一路吃到后面那个 </c>，把两个单元格并成一个。
        for cm in re.finditer(r"(?s)<c\b(?![^>]*/>)([^>]*)>(.*?)</c>|<c\b([^>]*?)/>", body):
            cattrs = cm.group(1) or cm.group(3) or ""
            cbody = cm.group(2) or ""
            ref = _attr(cattrs, "r")
            ci = _col_index(ref) if ref else len(cells)
            cell = _xlsx_cell(cattrs, cbody, shared, styles)
            if cell is not None:
                cells[ci] = cell
                used += 1
        if budget <= 0 and used > budget:
            break
        height = _num(_attr(attrs, "ht"))
        if cells:
            rows.append({"r": rnum, "h": round(height * 4 / 3) if height else 0,
                         "c": cells})
        if used >= budget:
            break

    max_col = max((max(r["c"]) + 1 for r in rows if r["c"]), default=0)
    max_row = max((r["r"] for r in rows), default=0)
    dim["r2"] = max(dim["r2"], max_row)
    dim["c2"] = max(dim["c2"], max_col)

    fmts = []
    for r in rows:
        for c in r["c"].values():
            if c.get("fmt") and c["fmt"] not in fmts:
                fmts.append(c["fmt"])

    return {"name": sm["name"], "part": sm["part"], "cols": cols, "merges": merges,
            "rows": rows, "dim": dim, "freeze": _freeze(xml),
            "_cells": used}


def _freeze(xml: str) -> str:
    m = re.search(r'<pane\b[^>]*topLeftCell="([A-Z]+\d+)"', xml)
    return m.group(1) if m else ""


def _xlsx_cell(cattrs: str, body: str, shared: list[str], styles: dict) -> dict | None:
    t = _attr(cattrs, "t")
    s_idx = int(_num(_attr(cattrs, "s", "0")) or 0)
    v = re.search(r"(?s)<v>(.*?)</v>", body)
    raw = _unesc(v.group(1)) if v else ""
    formula = re.search(r"(?s)<f[^>]*>(.*?)</f>", body)

    out: dict = {}
    if t == "s":
        try:
            out["v"] = shared[int(raw)]
        except (ValueError, IndexError):
            out["v"] = ""
    elif t == "inlineStr":
        out["v"] = "".join(_unesc(x.group(1)) for x in
                           re.finditer(r"(?s)<t\b[^>]*>(.*?)</t>", body))
    elif t == "b":
        out["v"] = "TRUE" if raw == "1" else "FALSE"
    elif t == "str":
        out["v"] = raw
    elif t == "e":
        out["v"] = raw
        out["err"] = 1
    else:
        num = _num(raw)
        if num is None:
            out["v"] = raw
        else:
            xf = styles["xfs"][s_idx] if s_idx < len(styles["xfs"]) else None
            nid = xf["numFmtId"] if xf else 0
            if _is_date_fmt(nid, styles["numfmts"]) and num > 0:
                out["v"] = _serial_date(num)
            else:
                out["v"] = _fmt_number(num)
            out["n"] = num

    if formula:
        out["f"] = _unesc(formula.group(1))
    if not out.get("v") and "n" not in out:
        return None

    xf = styles["xfs"][s_idx] if s_idx < len(styles["xfs"]) else None
    if xf:
        font = styles["fonts"][xf["fontId"]] if xf["fontId"] < len(styles["fonts"]) else None
        fill = styles["fills"][xf["fillId"]] if xf["fillId"] < len(styles["fills"]) else ""
        st: dict = {}
        if font:
            for k in ("b", "i", "u"):
                if font[k]:
                    st[k] = 1
            if font["c"]:
                st["c"] = font["c"]
            if font["sz"]:
                st["sz"] = font["sz"]
        if fill:
            st["bg"] = fill
        if xf["h"]:
            st["al"] = {"center": "center", "right": "right",
                        "left": "left", "justify": "justify"}.get(xf["h"], xf["h"])
        if xf["wrap"]:
            st["wrap"] = 1
        if st:
            out["s"] = st
    return out or None


# ---------------------------------------------------------------------------
# pptx
# ---------------------------------------------------------------------------
_EMU = 9525          # 1 px = 9525 EMU @96dpi


def _pptx_view(p: Path) -> dict:
    with _zip(p) as z:
        pres = _read(z, "ppt/presentation.xml")
        size = re.search(r"<p:sldSz\b[^>]*/>", pres)
        cw, ch = 12192000, 6858000
        if size:
            cw = _num(_attr(size.group(0), "cx", "12192000")) or cw
            ch = _num(_attr(size.group(0), "cy", "6858000")) or ch

        pres_rels = _rels(z, "ppt/presentation.xml")
        order: list[str] = []
        for m in re.finditer(r'<p:sldId\b[^>]*r:id="([^"]+)"', pres):
            part = pres_rels.get(m.group(1), "")
            if part:
                order.append(part)
        if not order:
            order = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                           key=lambda s: int(re.search(r"(\d+)", s.rsplit("/", 1)[-1]).group(1)))

        slides = []
        for idx, part in enumerate(order[:MAX_SLIDES]):
            slides.append(_pptx_slide(z, part, idx))
    warn = "" if slides else "这份 PPT 里没有幻灯片。"
    return {"slides": slides, "page": {"w": round(cw / _EMU), "h": round(ch / _EMU)},
            "editable": True, "warning": warn, "meta": {"slides": len(slides)}}


def _pptx_slide(z: zipfile.ZipFile, part: str, idx: int) -> dict:
    xml = _read(z, part)
    rels = _rels(z, part)
    bg = ""
    bgm = re.search(r"<p:bg>.*?</p:bg>", xml, re.S)
    if bgm:
        clr = re.search(r'<a:srgbClr\b[^>]*val="([0-9A-Fa-f]{6})"', bgm.group(0))
        if clr:
            bg = "#" + clr.group(1)

    shapes = []
    for sm in re.finditer(r"<p:(sp|pic|graphicFrame|cxnSp)\b.*?</p:\1>", xml, re.S):
        kind = sm.group(1)
        body = sm.group(0)
        shape = _pptx_shape(kind, body, rels)
        if shape:
            shapes.append(shape)

    title = ""
    for s in shapes:
        if s.get("ph") in ("title", "ctrTitle") and s.get("text"):
            title = s["text"].split("\n")[0][:60]
            break
    return {"i": idx, "part": part, "bg": bg, "shapes": shapes, "title": title}


def _pptx_xfrm(body: str) -> dict | None:
    m = re.search(r"<a:xfrm\b[^>]*>.*?</a:xfrm>|<a:xfrm\b[^>]*/>", body, re.S)
    if not m:
        return None
    tag = m.group(0)
    off = re.search(r"<a:off\b[^>]*/>", tag)
    ext = re.search(r"<a:ext\b[^>]*/>", tag)
    if not off or not ext:
        return None
    x = (_num(_attr(off.group(0), "x", "0")) or 0) / _EMU
    y = (_num(_attr(off.group(0), "y", "0")) or 0) / _EMU
    w = (_num(_attr(ext.group(0), "cx", "0")) or 0) / _EMU
    h = (_num(_attr(ext.group(0), "cy", "0")) or 0) / _EMU
    rot = _num(_attr(tag, "rot", "0")) or 0
    return {"x": round(x), "y": round(y), "w": round(max(w, 1)), "h": round(max(h, 1)),
            "rot": round(rot / 60000, 2) if rot else 0}


def _pptx_fill(body: str) -> tuple[str, str]:
    """(填充色, 描边色)。渐变只取第一站，够看个大概。"""
    fill, line = "", ""
    sp = re.search(r"<p:spPr\b[^>]*>.*?</p:spPr>", body, re.S)
    scope = sp.group(0) if sp else body
    if re.search(r"<a:noFill\b", scope):
        fill = ""
    m = re.search(r'<a:solidFill>\s*(?:<a:srgbClr\b[^>]*val="([0-9A-Fa-f]{6})"|<a:schemeClr\b[^>]*val="(\w+)")', scope)
    if m:
        fill = "#" + m.group(1) if m.group(1) else ""
    g = re.search(r'<a:gradFill\b.*?</a:gradFill>', scope, re.S)
    if g and not fill:
        gs = re.search(r'<a:gs\b[^>]*>\s*<a:srgbClr\b[^>]*val="([0-9A-Fa-f]{6})"', g.group(0))
        if gs:
            fill = "#" + gs.group(1)
    lm = re.search(r"<a:ln\b[^>]*>.*?</a:ln>", scope, re.S)
    if lm:
        lc = re.search(r'<a:srgbClr\b[^>]*val="([0-9A-Fa-f]{6})"', lm.group(0))
        if lc:
            line = "#" + lc.group(1)
    return fill, line


def _pptx_paras(body: str) -> list[dict]:
    out = []
    for pm in re.finditer(r"<a:p\b[^>]*/>|<a:p\b(?![^>]*/>)[^>]*>.*?</a:p>", body, re.S):
        p = pm.group(0)
        ppr = re.search(r"<a:pPr\b[^>]*/>|<a:pPr\b[^>]*>.*?</a:pPr>", p, re.S)
        # 项目符号只在段落自己声明了才算。多数 PPT 把符号定义在版式/母版里，
        # 这里猜不出来 —— 宁可少画一个点，也不能往正文里塞一个假的。
        al, lvl, bullet = "", 0, ""
        if ppr:
            tag = ppr.group(0)
            al = _attr(tag, "algn")
            lvl = int(_num(_attr(tag, "lvl", "0")) or 0)
            if re.search(r"<a:buNone\b", tag):
                bullet = ""
            else:
                bc = re.search(r'<a:buChar\b[^>]*char="([^"]*)"', tag)
                if bc:
                    bullet = bc.group(1) or "•"
                elif re.search(r"<a:buAutoNum\b", tag):
                    bullet = "1."
        runs = []
        for rm in re.finditer(r"<a:r\b[^>]*>.*?</a:r>", p, re.S):
            r = rm.group(0)
            rpr = re.search(r"<a:rPr\b[^>]*/>|<a:rPr\b[^>]*>.*?</a:rPr>", r, re.S)
            st: dict = {}
            if rpr:
                tag = rpr.group(0)
                sz = _num(_attr(tag, "sz"))
                if sz:
                    st["sz"] = round(sz / 100, 1)
                if _attr(tag, "b") in ("1", "true"):
                    st["b"] = 1
                if _attr(tag, "i") in ("1", "true"):
                    st["i"] = 1
                if _attr(tag, "u") in ("sng", "dbl", "heavy"):
                    st["u"] = 1
                c = re.search(r'<a:solidFill>\s*<a:srgbClr\b[^>]*val="([0-9A-Fa-f]{6})"', tag)
                if c:
                    st["c"] = "#" + c.group(1)
            t = "".join(_unesc(x.group(1)) for x in
                        re.finditer(r"(?s)<a:t\b[^>]*>(.*?)</a:t>", r))
            if t:
                runs.append({"t": "text", "x": t, **st})
        text = "".join(r.get("x", "") for r in runs)
        out.append({"al": al, "lv": lvl, "bu": bullet, "runs": runs, "text": text})
    return out


def _pptx_shape(kind: str, body: str, rels: dict[str, str]) -> dict | None:
    if kind == "pic":
        blip = re.search(r'r:embed="([^"]+)"', body)
        xf = _pptx_xfrm(body)
        if not blip or not xf:
            return None
        return {"t": "img", "part": rels.get(blip.group(1), ""), **xf}

    if kind == "graphicFrame":
        xf = _pptx_xfrm(body)
        rows = []
        for tr in re.finditer(r"(?s)<a:tr\b[^>]*>(.*?)</a:tr>", body):
            cells = []
            for tc in re.finditer(r"(?s)<a:tc\b[^>]*>(.*?)</a:tc>", tr.group(1)):
                cells.append(_text_of(tc.group(1)))
            if cells:
                rows.append(cells)
        if not rows or not xf:
            return None
        return {"t": "table", "rows": rows, **xf}

    if kind == "cxnSp":
        xf = _pptx_xfrm(body)
        _, line = _pptx_fill(body)
        if not xf:
            return None
        return {"t": "line", "c": line or "#8a8a8a", **xf}

    # sp
    xf = _pptx_xfrm(body)
    ph = ""
    phm = re.search(r'<p:ph\b[^>]*/>', body)
    if phm:
        ph = _attr(phm.group(0), "type", "body")
    if not xf:
        # 没有 xfrm 的占位符靠版式定位，这里给一个「标题在顶上」的兜底
        if ph in ("title", "ctrTitle"):
            xf = {"x": 60, "y": 40, "w": 840, "h": 90, "rot": 0}
        else:
            return None
    fill, line = _pptx_fill(body)
    paras = _pptx_paras(body)
    if not paras and not fill:
        return None
    va = ""
    vam = re.search(r'<a:bodyPr\b[^>]*anchor="(\w+)"', body)
    if vam:
        va = vam.group(1)
    return {"t": "shape", "fill": fill, "line": line, "paras": paras, "ph": ph,
            "va": va, "text": "\n".join(x["text"] for x in paras), **xf}


# ---------------------------------------------------------------------------
# csv / text / image / pdf
# ---------------------------------------------------------------------------
def _csv_view(p: Path) -> dict:
    import csv as _csv
    raw = p.read_bytes()
    enc = "utf-8-sig"
    for cand in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            raw.decode(cand)
            enc = cand
            break
        except UnicodeDecodeError:
            continue
    text = raw.decode(enc, "replace")
    delim = "\t" if p.suffix.lower() == ".tsv" else ","
    if delim == ",":
        try:
            delim = _csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
        except Exception:
            pass
    rows = []
    for i, row in enumerate(_csv.reader(text.splitlines(), delimiter=delim)):
        if i >= MAX_ROWS:
            break
        if not rows and row:
            rows.append({"r": 1, "h": 0, "c": {j: {"v": c, "s": {"b": 1}} for j, c in enumerate(row)}})
            continue
        rows.append({"r": i + 1, "h": 0,
                     "c": {j: {"v": c} for j, c in enumerate(row) if c != ""}})
    cols = max((max(r["c"]) + 1 for r in rows if r["c"]), default=0)
    sheet = {"name": p.name, "part": "", "cols": [], "merges": [], "rows": rows,
             "dim": {"r1": 0, "c1": 0, "r2": len(rows), "c2": cols}, "freeze": ""}
    return {"sheets": [sheet], "editable": True, "delimiter": delim,
            "meta": {"rows": len(rows), "encoding": enc},
            "warning": "" if rows else "这个表格是空的。"}


def _text_view(p: Path) -> dict:
    raw = p.read_bytes()
    enc = "utf-8"
    for cand in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            raw.decode(cand)
            enc = cand
            break
        except UnicodeDecodeError:
            continue
    text = raw.decode(enc, "replace")
    if len(text) > 400_000:
        text = text[:400_000] + "\n…（文件较长，只显示了前 40 万字符）"
    return {"text": text, "editable": True, "encoding": enc,
            "meta": {"encoding": enc, "lines": text.count("\n") + 1}}


def _image_view(p: Path) -> dict:
    from . import docs
    info = docs.extract(p)
    meta = info.get("meta") or {}
    return {"editable": False, "w": meta.get("width", 0), "h": meta.get("height", 0),
            "warning": ""}


def _pdf_view(p: Path) -> dict:
    from . import docs
    info = docs.extract(p)
    meta = info.get("meta") or {}
    return {"editable": False, "pages": meta.get("pages", 0),
            "text_preview": (info.get("text") or "")[:2000],
            "warning": info.get("warning", "")}


# ---------------------------------------------------------------------------
# 对外：修改
# ---------------------------------------------------------------------------
def save(path: str | Path, edits: list[dict]) -> dict:
    """把一批改动写回原文件。

    edits 按类型分工：
      docx  {"block": 12, "text": "新段落"}            按 view 里的 blocks.id
      xlsx  {"sheet": 0|"名称", "cell": "B3", "value": "x"}
      pptx  {"slide": 0, "shape": 2, "para": 0, "text": "x"}
      csv   {"sheet": 0, "cell": "B3", "value": "x"}
      text  {"text": "全文"} 或 {"find": "a", "replace": "b"} 或 {"text": 追加}
    """
    p = Path(path)
    if not p.exists():
        raise ValueError(f"文件不存在：{p}")
    if not edits:
        return {"ok": True, "changed": 0, "backup": ""}

    kind = kind_of(p)
    backup = _backup(p)
    changed = 0

    if kind == "docx":
        changed = _docx_save(p, edits)
    elif kind == "xlsx":
        changed = _xlsx_save(p, edits)
    elif kind == "pptx":
        changed = _pptx_save(p, edits)
    elif kind == "csv":
        changed = _csv_save(p, edits)
    elif kind == "text":
        changed = _text_save(p, edits)
    else:
        raise ValueError(f"{p.suffix} 不支持就地编辑")

    return {"ok": True, "changed": changed, "backup": backup,
            "mtime": p.stat().st_mtime}


def _docx_save(p: Path, edits: list[dict]) -> int:
    # 读句柄必须先关掉：Windows 上文件还开着时 os.replace 会被拒绝
    with _zip(p) as z:
        xml = _read(z, "word/document.xml")
    if not xml:
        raise ValueError("这个 docx 没有正文部件")

    para_index = 0
    tbl_index = 0
    applied = 0
    changes: list[tuple[int, int, str]] = []
    for m in _RE_BLOCK.finditer(xml):
        raw = m.group(0)
        if raw.startswith("<w:tbl"):
            cells = [e for e in edits
                     if e.get("table") is not None and e.get("text") is not None
                     and _int(e.get("table"), -1) == tbl_index]
            if cells:
                new = _docx_rewrite_cells(raw, cells)
                if new != raw:
                    changes.append((m.start(), m.end(), new))
                    applied += len(cells)
            tbl_index += 1
            continue
        for e in edits:
            if int(e.get("block", -1)) != para_index:
                continue
            new = _docx_rewrite_para(raw, _unesc(str(e.get("text", "") or "")))
            changes.append((m.start(), m.end(), new))
            applied += 1
        para_index += 1
    if not changes:
        return 0
    for start, end, new in reversed(changes):
        xml = xml[:start] + new + xml[end:]
    _rezip(p, {"word/document.xml": xml.encode("utf-8")})
    return applied or len(changes)


def _int(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


_RE_TR = re.compile(r"(?s)<w:tr\b[^>]*>.*?</w:tr>")
_RE_TC = re.compile(r"(?s)<w:tc\b[^>]*>.*?</w:tc>")


def _docx_rewrite_cells(tbl_xml: str, edits: list[dict]) -> str:
    """改表格里的某几个单元格：按 view 里的行号/列号来，从后往前替换。"""
    rows = list(_RE_TR.finditer(tbl_xml))
    by_row: dict[int, dict[int, str]] = {}
    for e in edits:
        by_row.setdefault(_int(e.get("row"), -1), {})[_int(e.get("col"), -1)] = \
            str(e.get("text", "") or "")
    out = tbl_xml
    for ri in sorted(by_row, reverse=True):
        if ri < 0 or ri >= len(rows):
            continue
        rm = rows[ri]
        row_xml = rm.group(0)
        cells = list(_RE_TC.finditer(row_xml))
        new_row = row_xml
        for ci in sorted(by_row[ri], reverse=True):
            if ci < 0 or ci >= len(cells):
                continue
            cm = cells[ci]
            new_row = (new_row[:cm.start()]
                       + _docx_cell_text(cm.group(0), by_row[ri][ci])
                       + new_row[cm.end():])
        out = out[:rm.start()] + new_row + out[rm.end():]
    return out


def _docx_cell_text(cell_xml: str, text: str) -> str:
    """把单元格内容换成 text（\\n 分段）；沿用原来的段落/字符格式。"""
    paras = list(_RE_P.finditer(cell_xml))
    if not paras:
        run = "".join(
            f'<w:p><w:r><w:t xml:space="preserve">{_esc(line)}</w:t></w:r></w:p>'
            for line in text.split("\n"))
        m = re.search(r"(?s)</w:tcPr>", cell_xml)
        if m:
            return cell_xml[:m.end()] + run + cell_xml[m.end():]
        m = re.match(r"(<w:tc\b[^>]*>)", cell_xml)
        return (cell_xml[:m.end()] + run + cell_xml[m.end():]) if m else cell_xml

    first = paras[0].group(0)
    ppr = re.search(r"(?s)<w:pPr>.*?</w:pPr>", first)
    rpr = re.search(r"(?s)<w:rPr>.*?</w:rPr>", first)
    ppr_xml = ppr.group(0) if ppr else ""
    rpr_xml = rpr.group(0) if rpr else ""
    built = "".join(
        f'<w:p>{ppr_xml}<w:r>{rpr_xml}<w:t xml:space="preserve">{_esc(line)}</w:t></w:r></w:p>'
        for line in text.split("\n"))
    return cell_xml[:paras[0].start()] + built + cell_xml[paras[-1].end():]


def _docx_rewrite_para(p_xml: str, text: str) -> str:
    """只改文字，不动格式：第一个 <w:t> 写新值，其余清空。"""
    hits = list(re.finditer(r"(?s)(<w:t\b[^>]*>)(.*?)(</w:t>)", p_xml))
    if not hits:
        if not text:
            return p_xml
        run = f'<w:r><w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'
        ppr = re.search(r"(?s)<w:pPr>.*?</w:pPr>", p_xml)
        if ppr:
            return p_xml[:ppr.end()] + run + p_xml[ppr.end():]
        m = re.match(r"(<w:p\b[^>]*>)", p_xml)
        if m:
            return p_xml[:m.end()] + run + p_xml[m.end():]
        return p_xml
    out = p_xml
    for i, m in enumerate(reversed(hits)):
        first = (i == len(hits) - 1)
        head = m.group(1)
        if "xml:space" not in head:
            head = head[:-1] + ' xml:space="preserve">'
        out = out[:m.start()] + head + _esc(text if first else "") + m.group(3) + out[m.end():]
    return out


def _xlsx_save(p: Path, edits: list[dict]) -> int:
    with _zip(p) as z:
        sheets = _xlsx_sheets(z)
        if not sheets:
            raise ValueError("这个 xlsx 里没有工作表")
        by_name = {s["name"]: s["part"] for s in sheets}
        parts = sorted({by_name.get(str(e.get("sheet", 0)), sheets[0]["part"])
                        for e in edits if e.get("cell")})
        changes: dict[str, bytes] = {}
        changed = 0

        for part in parts:
            xml = _read(z, part)
            for e in edits:
                if not e.get("cell"):
                    continue
                part_for_e = by_name.get(str(e.get("sheet", 0)), sheets[0]["part"])
                if part_for_e != part:
                    continue
                xml, ok = _xlsx_set_cell(xml, str(e["cell"]), str(e.get("value", "")))
                if ok.get("changed"):
                    changed += 1
            changes[part] = xml.encode("utf-8")
    if changes:
        _rezip(p, changes)
    return changed


_RE_ROW = re.compile(r"(?s)<row\b([^>]*?)>(.*?)</row>|<row\b([^>]*?)/>")


def _xlsx_set_cell(xml: str, ref: str, value: str) -> tuple[str, dict]:
    ref = ref.upper().replace("$", "")
    m = re.match(r"([A-Z]+)(\d+)", ref)
    if not m:
        raise ValueError(f"单元格坐标不对：{ref}")
    col, row_no = m.group(1), int(m.group(2))
    ci = _col_index(col)

    row_match = None
    for rm in _RE_ROW.finditer(xml):
        attrs = rm.group(1) or rm.group(3) or ""
        if int(_num(_attr(attrs, "r", "0")) or 0) == row_no:
            row_match = rm
            break

    if row_match is None:
        # 行不存在 → 在 sheetData 里按行号插入
        new_cell = _cell_xml(col, row_no, value, None)
        new_row = f'<row r="{row_no}">{new_cell}</row>'
        inside = list(re.finditer(r"(?s)<row\b[^>]*>.*?</row>|<row\b[^>]*/>", xml))
        pos = None
        for rm in inside:
            attrs = rm.group(0)[:rm.group(0).find(">") + 1]
            rnum = int(_num(_attr(attrs, "r", "0")) or 0)
            if rnum > row_no:
                pos = rm.start()
                break
        if pos is None:
            pos = xml.find("</sheetData>")
        if pos < 0:
            raise ValueError("工作表结构异常，找不到 sheetData")
        return xml[:pos] + new_row + xml[pos:], {"changed": True}

    attrs = row_match.group(1) or row_match.group(3) or ""
    body = row_match.group(2) or ""
    cells = list(re.finditer(r"(?s)<c\b([^>]*?)>(.*?)</c>|<c\b([^>]*?)/>", body))
    target = None
    insert_at = len(body)
    for cm in cells:
        cattrs = cm.group(1) or cm.group(3) or ""
        cref = _attr(cattrs, "r")
        if cref and _col_index(cref) == ci:
            target = cm
            break
        if cref and _col_index(cref) > ci:
            insert_at = cm.start()
            break

    if target is not None:
        cattrs = target.group(1) or target.group(3) or ""
        style = _attr(cattrs, "s")
        new_cell = _cell_xml(col, row_no, value, style)
        new_body = body[:target.start()] + new_cell + body[target.end():]
        changed = new_cell != target.group(0)
    else:
        new_cell = _cell_xml(col, row_no, value, None)
        new_body = body[:insert_at] + new_cell + body[insert_at:]
        changed = True

    if not changed:
        return xml, {"changed": False}
    if row_match.group(2) is None:                       # 自闭合的 row
        new_row = f'<row{attrs}>{new_body}</row>'
    else:
        new_row = f"<row{attrs}>{new_body}</row>"
    return xml[:row_match.start()] + new_row + xml[row_match.end():], {"changed": True}


def _cell_xml(col: str, row_no: int, value: str, style: str | None) -> str:
    ref = f"{col}{row_no}"
    s = f' s="{style}"' if style else ""
    if value == "":
        return f'<c r="{ref}"{s}/>'
    if re.fullmatch(r"-?\d+(\.\d+)?", value.strip()):
        return f'<c r="{ref}"{s}><v>{value.strip()}</v></c>'
    if value.strip().upper() in ("TRUE", "FALSE"):
        return f'<c r="{ref}"{s} t="b"><v>{1 if value.strip().upper() == "TRUE" else 0}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{_esc(value)}</t></is></c>'


def _pptx_save(p: Path, edits: list[dict]) -> int:
    changes: dict[str, bytes] = {}
    changed = 0
    with _zip(p) as z:
        pres = _read(z, "ppt/presentation.xml")
        rels = _rels(z, "ppt/presentation.xml")
        order = [rels.get(m.group(1), "") for m in
                 re.finditer(r'<p:sldId\b[^>]*r:id="([^"]+)"', pres)]
        order = [x for x in order if x] or sorted(
            (n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)))
        for si, part in enumerate(order):
            todo = [e for e in edits if int(e.get("slide", -1)) == si and e.get("text") is not None]
            if not todo:
                continue
            xml = _read(z, part)
            shapes = list(re.finditer(r"<p:(sp|pic|graphicFrame|cxnSp)\b.*?</p:\1>", xml, re.S))
            for e in todo:
                idx = int(e.get("shape", 0))
                if not (0 <= idx < len(shapes)):
                    continue
                sm = shapes[idx]
                shape_xml = sm.group(0)
                para_idx = int(e.get("para", 0))
                new_shape = _pptx_rewrite_para(shape_xml, para_idx, str(e.get("text", "") or ""))
                if new_shape == shape_xml:
                    continue
                xml = xml[:sm.start()] + new_shape + xml[sm.end():]
                changed += 1
                shapes = list(re.finditer(r"<p:(sp|pic|graphicFrame|cxnSp)\b.*?</p:\1>", xml, re.S))
            changes[part] = xml.encode("utf-8")
    if changes:
        _rezip(p, changes)
    return changed


def _pptx_rewrite_para(shape_xml: str, para_idx: int, text: str) -> str:
    paras = list(re.finditer(r"<a:p\b[^>]*/>|<a:p\b(?![^>]*/>)[^>]*>.*?</a:p>", shape_xml, re.S))
    if not paras:
        return shape_xml
    idx = min(max(para_idx, 0), len(paras) - 1)
    pm = paras[idx]
    p_xml = pm.group(0)
    hits = list(re.finditer(r"(?s)(<a:t\b[^>]*>)(.*?)(</a:t>)", p_xml))
    if not hits:
        if not text:
            return shape_xml
        run = f"<a:r><a:t>{_esc(text)}</a:t></a:r>"
        if p_xml.endswith("/>"):
            p_new = p_xml[:-2] + ">" + run + "</a:p>"
        else:
            p_new = p_xml.replace("</a:p>", run + "</a:p>")
        return shape_xml[:pm.start()] + p_new + shape_xml[pm.end():]
    out = p_xml
    for i, m in enumerate(reversed(hits)):
        first = (i == len(hits) - 1)
        out = out[:m.start()] + m.group(1) + _esc(text if first else "") + m.group(3) + out[m.end():]
    return shape_xml[:pm.start()] + out + shape_xml[pm.end():]


def _csv_save(p: Path, edits: list[dict]) -> int:
    import csv as _csv
    info = _csv_view(p)
    sheet = info["sheets"][0]
    delim = info.get("delimiter") or ","
    grid: list[list[str]] = []
    for row in sheet["rows"]:
        width = (max(row["c"]) + 1) if row["c"] else 0
        grid.append([str(row["c"].get(i, {}).get("v", "")) for i in range(width)])

    changed = 0
    for e in edits:
        ref = str(e.get("cell", "")).upper()
        m = re.match(r"([A-Z]+)(\d+)", ref)
        if not m:
            continue
        ci, ri = _col_index(m.group(1)), int(m.group(2)) - 1
        while len(grid) <= ri:
            grid.append([])
        while len(grid[ri]) <= ci:
            grid[ri].append("")
        grid[ri][ci] = str(e.get("value", ""))
        changed += 1
    if not changed:
        return 0
    buf = []
    writer = _csv.writer(_Sink(buf), delimiter=delim, lineterminator="\n")
    for row in grid:
        writer.writerow(row)
    enc = info.get("meta", {}).get("encoding", "utf-8")
    p.write_bytes("".join(buf).encode(enc if enc != "utf-8-sig" else "utf-8-sig", "replace"))
    return changed


class _Sink:
    """csv.writer 只要求一个 write 方法。"""
    def __init__(self, buf: list[str]):
        self.buf = buf

    def write(self, s: str):
        self.buf.append(s)


def _text_save(p: Path, edits: list[dict]) -> int:
    raw = p.read_bytes()
    enc = "utf-8"
    for cand in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            raw.decode(cand)
            enc = cand
            break
        except UnicodeDecodeError:
            continue
    text = raw.decode(enc, "replace")
    original = text
    changed = 0
    for e in edits:
        if "find" in e and "replace" in e:
            find = str(e.get("find", ""))
            if find and find in text:
                text = text.replace(find, str(e.get("replace", "")))
                changed += 1
        elif "text" in e:
            mode = str(e.get("mode", "replace"))
            if mode == "append":
                text = text + ("\n" if text and not text.endswith("\n") else "") + str(e["text"])
            else:
                text = str(e["text"])
            changed += 1
    if changed and text != original:
        p.write_bytes(text.encode(enc if enc != "utf-8-sig" else "utf-8-sig", "replace"))
    return changed
