"""从零生成 docx / xlsx / pptx / csv / md —— 只用标准库。

为什么要有这个文件：用户说「发一个 Excel 表给我」，智能体会去装 openpyxl、
找 Excel COM、试 PowerShell 的 ImportExcel……一条条撞墙，因为它手上没有
「造文件」这个动作，只能去 borrow 外部工具。其实 xlsx 就是 zip + 几个 XML，
我们自己会写，就不该依赖任何外部东西。

  create(path, spec) → {"ok", "path", "kind", "bytes", "summary"}

spec 故意做得宽松（模型生成的 JSON 形态五花八门）：
  xlsx: {"sheets":[{"name","header":[...],"rows":[[...]]}]}
        也接受 {"header":[...], "rows":[...]} / {"rows":[...]}
  docx: {"blocks":[...]} 或 {"markdown":"# 标题\\n正文..."} 或 {"text":"..."}
  pptx: {"slides":[{"title","bullets":[...]}]} 或 {"slides":[{"title","body":"..."}]}
  md/txt: {"text":"..."} 或 {"markdown":"..."} 或 {"blocks":[...]}
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import struct
import zipfile
from pathlib import Path

from .officedoc import _backup, _esc

ACCENT = "C2603F"          # 和界面主色一致：深赭红
ACCENT_DARK = "A94F31"
HEAD_FONT = "微软雅黑"
BODY_FONT = "微软雅黑"
MONO_FONT = "Consolas"

XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
NS_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
NS_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def create(path: str | Path, spec: dict | str | None = None) -> dict:
    p = Path(path)
    if not p.suffix:
        p = p.with_suffix(".xlsx")
    ext = p.suffix.lower()
    if isinstance(spec, str):
        spec = {"text": spec}
    spec = dict(spec or {})

    if p.exists():
        _backup(p)                                  # 覆盖之前留一份
    p.parent.mkdir(parents=True, exist_ok=True)

    if ext in (".xlsx", ".xlsm"):
        parts, info = _xlsx_parts(spec)
    elif ext in (".docx", ".docm"):
        parts, info = _docx_parts(spec, p)
    elif ext in (".pptx", ".pptm"):
        parts, info = _pptx_parts(spec)
    elif ext in (".csv", ".tsv"):
        delim = "\t" if ext == ".tsv" else ","
        _, info = _csv_parts(spec, delim)
        _write_text(p, info["text"])
        return {"ok": True, "path": str(p), "kind": "csv", "bytes": p.stat().st_size,
                "summary": f"{info['rows']} 行 × {info['cols']} 列"}
    elif ext in (".md", ".markdown", ".txt", ".log", ".json", ".yml", ".yaml"):
        text = _text_of(spec)
        _write_text(p, text)
        return {"ok": True, "path": str(p), "kind": "text", "bytes": p.stat().st_size,
                "summary": f"{len(text.splitlines())} 行，{len(text)} 字符"}
    else:
        raise ValueError(f"{p.suffix} 不能凭空生成，支持 xlsx / docx / pptx / csv / md / txt")

    _write_zip(p, parts)
    return {"ok": True, "path": str(p), "kind": info["kind"],
            "bytes": p.stat().st_size, "summary": info["summary"], **info.get("extra", {})}


def _write_text(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".ai-tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def _write_zip(p: Path, parts: dict[str, bytes | str]) -> None:
    tmp = p.with_name(p.name + ".ai-tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in parts.items():
                z.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _as_list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, tuple):
        return list(v)
    return [v]


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else f"{v:.10g}"
    if isinstance(v, (list, tuple)):
        return "、".join(_cell_text(x) for x in v)
    if isinstance(v, dict):
        for k in ("text", "v", "value", "name", "title"):
            if k in v:
                return _cell_text(v[k])
        return ""
    return str(v)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _disp_width(s: str) -> int:
    n = 0
    for ch in s:
        n += 2 if ord(ch) > 0x2E80 else 1
    return n


def _img_size(raw: bytes, ext: str) -> tuple[int, int]:
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", raw[16:24])
        if ext in (".jpg", ".jpeg"):
            i = 2
            while i < len(raw) - 9:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                mk = raw[i + 1]
                if mk in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", raw[i + 5:i + 9])
                    return w, h
                i += 2 + (raw[i + 2] << 8 | raw[i + 3] if i + 3 < len(raw) else 0)
        if raw[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", raw[6:10])
        if raw[:4] == b"RIFF" and raw[12:16] == b"VP8X":
            return (int.from_bytes(raw[24:27], "little") + 1,
                    int.from_bytes(raw[27:30], "little") + 1)
    except Exception:
        pass
    return 0, 0


# ---------------------------------------------------------------------------
# xlsx
# ---------------------------------------------------------------------------
def _md_table(text: str) -> tuple[list[str], list[list[str]]]:
    """从 Markdown 里扒第一张表。模型有时候直接把表格当内容递过来。"""
    lines = str(text).replace("\r\n", "\n").split("\n")
    for i in range(len(lines) - 2):
        if (lines[i].strip().startswith("|")
                and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip())):
            split = lambda row: [x.strip() for x in row.strip().strip("|").split("|")]  # noqa: E731
            head = split(lines[i])
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(split(lines[j]))
                j += 1
            if rows:
                return head, rows
    return [], []


def _sheets_of(spec: dict) -> list[dict]:
    raw = spec.get("sheets")
    if not raw:
        raw = [{"name": spec.get("sheet_name") or spec.get("sheet") or "Sheet1",
                "header": spec.get("header") or spec.get("columns") or spec.get("fields"),
                "rows": spec.get("rows") or spec.get("data") or spec.get("items")}]
    # 模型有时候直接把一张 Markdown 表格当内容递过来，认下来，省得它返工
    first = raw[0] if isinstance(raw[0], dict) else {}
    if not first.get("rows"):
        md = spec.get("markdown") or spec.get("md") or spec.get("text") or spec.get("content")
        if isinstance(md, str) and "|" in md:
            head, rows = _md_table(md)
            if rows:
                raw = [{"name": first.get("name") or "Sheet1", "header": head, "rows": rows}]
    if isinstance(raw, dict):
        raw = [raw]
    out = []
    for i, s in enumerate(raw):
        if isinstance(s, list):
            s = {"rows": s}
        if not isinstance(s, dict):
            continue
        header = [_cell_text(x) for x in _as_list(s.get("header") or s.get("columns")
                                                  or s.get("fields"))]
        rows = _as_list(s.get("rows") or s.get("data") or s.get("items"))
        norm_rows: list[list] = []
        if rows and isinstance(rows[0], dict):
            keys = header or list(rows[0].keys())
            if not header:
                header = [str(k) for k in keys]
            for r in rows:
                if isinstance(r, dict):
                    norm_rows.append([r.get(k, "") for k in keys])
                else:
                    norm_rows.append(list(_as_list(r)))
        else:
            for r in rows:
                if isinstance(r, dict):
                    norm_rows.append([_cell_text(v) for v in r.values()])
                elif isinstance(r, (list, tuple)):
                    norm_rows.append(list(r))
                else:
                    norm_rows.append([r])
        name = str(s.get("name") or s.get("title") or f"Sheet{i + 1}")
        out.append({"name": _sheet_name(name), "header": header, "rows": norm_rows,
                    "widths": s.get("widths") or s.get("col_widths") or [],
                    "merges": _as_list(s.get("merges")),
                    "freeze": s.get("freeze", True),
                    "index": bool(s.get("index") or s.get("numbered"))})
    return out or [{"name": "Sheet1", "header": [], "rows": [], "widths": [],
                    "merges": [], "freeze": True, "index": False}]


def _sheet_name(name: str) -> str:
    name = re.sub(r"[\[\]\*\?/\\:]", " ", str(name or "Sheet")).strip() or "Sheet"
    return name[:31]


def _xlsx_parts(spec: dict) -> tuple[dict[str, bytes], dict]:
    sheets = _sheets_of(spec)
    shared: list[str] = []
    sidx: dict[str, int] = {}

    def sref(text: str) -> int:
        if text not in sidx:
            sidx[text] = len(shared)
            shared.append(text)
        return sidx[text]

    def cell_xml(ref: str, style: int, value) -> str:
        if value is None or value == "":
            return f'<c r="{ref}" s="{style}"/>'
        if _is_number(value):
            num = int(value) if float(value) == int(value) else float(value)
            return f'<c r="{ref}" s="{style}"><v>{num}</v></c>'
        if isinstance(value, bool):
            return f'<c r="{ref}" s="{style}" t="b"><v>{1 if value else 0}</v></c>'
        return f'<c r="{ref}" s="{style}" t="s"><v>{sref(_cell_text(value))}</v></c>'

    sheet_xmls = []
    info_sheets = []
    for si, sh in enumerate(sheets):
        header, rows = sh["header"], sh["rows"]
        ncols = max([len(header)] + [len(r) for r in rows] + [1])
        body_rows: list[list] = []
        if sh["index"]:
            body_rows = [[i + 1] + list(r) for i, r in enumerate(rows)]
            if header:
                header = ["序号"] + header
            ncols = max([ncols, len(header)] + [len(r) for r in body_rows])
        else:
            body_rows = [list(r) for r in rows]
        if header and len(header) < ncols:
            header = header + [""] * (ncols - len(header))
        for r in body_rows:
            if len(r) < ncols:
                r.extend([""] * (ncols - len(r)))

        # 列宽：按内容估，太窄会挤成 ###
        widths = []
        for c in range(ncols):
            w = _disp_width(header[c]) if c < len(header) else 0
            for r in body_rows:
                w = max(w, _disp_width(_cell_text(r[c])))
            widths.append(max(9, min(42, round(w * 1.15 + 3))))
        if sh["widths"]:
            for i, v in enumerate(_as_list(sh["widths"])):
                if i < ncols:
                    w = v
                    if isinstance(w, str) and w.isdigit():
                        w = int(w)
                    if isinstance(w, (int, float)) and w > 0:
                        widths[i] = max(6, min(80, int(w)))

        rows_xml = []
        r0 = 1
        if header:
            cells = "".join(cell_xml(f"{_col(c)}1", 1, header[c]) for c in range(ncols))
            rows_xml.append(f'<row r="1" ht="26" customHeight="1">{cells}</row>')
            r0 = 2
        for ri, r in enumerate(body_rows):
            rn = r0 + ri
            cells = []
            for c in range(ncols):
                v = r[c]
                style = 4 if _is_number(v) else 2
                cells.append(cell_xml(f"{_col(c)}{rn}", style, v))
            rows_xml.append(f'<row r="{rn}">{"".join(cells)}</row>')
        last_row = r0 + len(body_rows) - 1
        dim = f"A1:{_col(ncols - 1)}{max(last_row, 1)}"

        cols_xml = ""
        if widths:
            cols_xml = "<cols>" + "".join(
                f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
                for i, w in enumerate(widths)) + "</cols>"

        view = '<sheetView workbookViewId="0"'
        if header and sh["freeze"]:
            view = ('<sheetView workbookViewId="0" tabSelected="1">'
                    '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                    '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView>')
        else:
            view += "><selection activeCell=\"A1\" sqref=\"A1\"/></sheetView>"

        af = f'<autoFilter ref="{dim}"/>' if header and body_rows else ""
        merges = ""
        if sh["merges"]:
            ms = "".join(f'<mergeCell ref="{_esc(str(m))}"/>' for m in sh["merges"])
            merges = f'<mergeCells count="{len(sh["merges"])}">{ms}</mergeCells>'

        sheet_xmls.append(
            XML_HEAD
            + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
              'xmlns:r="%s">' % REL_NS
            + f'<dimension ref="{dim}"/>'
            + f"<sheetViews>{view}</sheetViews>"
            + '<sheetFormatPr defaultRowHeight="18"/>'
            + cols_xml
            + f'<sheetData>{"".join(rows_xml)}</sheetData>'
            + af + merges
            + '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
            + "</worksheet>"
        )
        info_sheets.append({"name": sh["name"], "rows": len(body_rows) + (1 if header else 0),
                            "cols": ncols})

    n = len(sheets)
    wb = (XML_HEAD
          + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="%s">' % REL_NS
          + '<workbookPr defaultThemeVersion="166925"/>'
          + "<sheets>" + "".join(
              f'<sheet name="{_esc(s["name"])}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
              for i, s in enumerate(sheets)) + "</sheets>"
          + '<calcPr calcId="171027"/></workbook>')

    wb_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
               + "".join(f'<Relationship Id="rId{i + 1}" Type="{REL_NS}/worksheet" '
                         f'Target="worksheets/sheet{i + 1}.xml"/>' for i in range(n))
               + f'<Relationship Id="rId{n + 1}" Type="{REL_NS}/styles" Target="styles.xml"/>'
               + f'<Relationship Id="rId{n + 2}" Type="{REL_NS}/sharedStrings" '
                 f'Target="sharedStrings.xml"/>'
               + "</Relationships>")

    ct = (XML_HEAD
          + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          + '<Default Extension="xml" ContentType="application/xml"/>'
          + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          + "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    for i in range(n))
          + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
          + '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
          + "</Types>")

    root_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                 f'<Relationship Id="rId1" Type="{REL_NS}/officeDocument" Target="xl/workbook.xml"/>'
                 "</Relationships>")

    sst = (XML_HEAD
           + '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
             f'count="{len(shared)}" uniqueCount="{len(shared)}">'
           + "".join(f'<si><t xml:space="preserve">{_esc(s)}</t></si>' for s in shared)
           + "</sst>")

    parts = {
        "[Content_Types].xml": ct,
        "_rels/.rels": root_rels,
        "xl/workbook.xml": wb,
        "xl/_rels/workbook.xml.rels": wb_rels,
        "xl/styles.xml": _xlsx_styles(),
        "xl/sharedStrings.xml": sst,
    }
    for i, xml in enumerate(sheet_xmls):
        parts[f"xl/worksheets/sheet{i + 1}.xml"] = xml

    summary = "；".join(f"「{s['name']}」{s['rows']} 行 × {s['cols']} 列" for s in info_sheets)
    return parts, {"kind": "xlsx", "summary": summary,
                   "extra": {"sheets": len(sheets)}}


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _xlsx_styles() -> str:
    return (XML_HEAD
            + '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + '<numFmts count="0"/>'
            + '<fonts count="3">'
              f'<font><sz val="11"/><color theme="1"/><name val="{HEAD_FONT}"/><charset val="134"/></font>'
              f'<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="{HEAD_FONT}"/><charset val="134"/></font>'
              f'<font><sz val="11"/><color rgb="FF1F1E1C"/><name val="{HEAD_FONT}"/><charset val="134"/></font>'
              "</fonts>"
            + '<fills count="3">'
              '<fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill>'
              f'<fill><patternFill patternType="solid"><fgColor rgb="FF{ACCENT}"/><bgColor indexed="64"/></patternFill></fill>'
              "</fills>"
            + '<borders count="2">'
              "<border><left/><right/><top/><bottom/><diagonal/></border>"
              '<border><left style="thin"><color rgb="FFD9D2C7"/></left>'
              '<right style="thin"><color rgb="FFD9D2C7"/></right>'
              '<top style="thin"><color rgb="FFD9D2C7"/></top>'
              '<bottom style="thin"><color rgb="FFD9D2C7"/></bottom><diagonal/></border>'
              "</borders>"
            + '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            + '<cellXfs count="6">'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" '
              'applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
              '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" '
              'applyAlignment="1"><alignment horizontal="left" vertical="center" wrapText="1"/></xf>'
              '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" '
              'applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>'
              '<xf numFmtId="0" fontId="2" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" '
              'applyAlignment="1"><alignment horizontal="right" vertical="center" wrapText="1"/></xf>'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1"/>'
              "</cellXfs>"
            + '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            + "</styleSheet>")


def _csv_parts(spec: dict, delim: str) -> dict:
    import csv as _csv
    import io

    rows: list[list] = []
    sheets = _sheets_of(spec)
    sh = sheets[0]
    if sh["header"]:
        rows.append(sh["header"])
    rows.extend(sh["rows"] if sh["rows"] else _as_list(spec.get("rows")))
    buf = io.StringIO()
    w = _csv.writer(buf, delimiter=delim, lineterminator="\n")
    for r in rows:
        w.writerow([_cell_text(x) for x in (r if isinstance(r, (list, tuple)) else [r])])
    return {}, {"text": buf.getvalue(), "rows": len(rows),
                "cols": max((len(r) for r in rows), default=0)}


# ---------------------------------------------------------------------------
# docx
# ---------------------------------------------------------------------------
def _text_of(spec: dict) -> str:
    for k in ("text", "content", "markdown", "md", "body"):
        v = spec.get(k)
        if isinstance(v, str):
            return v.replace("\r\n", "\n")
    blocks = _as_list(spec.get("blocks"))
    out = []
    for b in blocks:
        if isinstance(b, str):
            out.append(b)
        elif isinstance(b, dict):
            out.append(_cell_text(b.get("text") or b.get("content") or ""))
    return "\n\n".join(x for x in out if x)


def _docx_blocks(spec: dict) -> list[dict]:
    raw = spec.get("blocks") or spec.get("content") or spec.get("body")
    if isinstance(raw, str):
        return _md_blocks(raw)
    if isinstance(raw, dict):
        raw = [raw]
    if raw:
        out = []
        for b in raw:
            if isinstance(b, str):
                out.append({"type": "p", "text": b})
            elif isinstance(b, dict):
                t = str(b.get("type") or b.get("kind") or "").lower()
                if not t:
                    if b.get("rows") or b.get("table"):
                        t = "table"
                    elif b.get("text") or b.get("content"):
                        t = "p"
                out.append({**b, "type": t or "p"})
        return out
    md = spec.get("markdown") or spec.get("md")
    if isinstance(md, str):
        return _md_blocks(md)
    text = spec.get("text")
    if isinstance(text, str):
        return _md_blocks(text)
    rows = _as_list(spec.get("rows"))
    if rows:
        head = [_cell_text(x) for x in _as_list(spec.get("header") or spec.get("columns"))]
        return [{"type": "table", "header": head, "rows": rows}]
    return [{"type": "p", "text": ""}]


def _md_blocks(text: str) -> list[dict]:
    """够用的 Markdown 解析：标题 / 列表 / 表格 / 引用 / 代码块 / 正文。
    不追求完整规范，目的是「模型吐出来的 md 能变成像样的 Word」。"""
    lines = str(text).replace("\r\n", "\n").split("\n")
    blocks: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if s.startswith("```"):
            buf = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            blocks.append({"type": "code", "text": "\n".join(buf)})
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            lv = len(m.group(1))
            blocks.append({"type": "title" if lv == 1 and not blocks else f"h{lv}",
                           "text": m.group(2).strip()})
            i += 1
            continue

        if re.match(r"^([-*+]|\d+[.)])\s+", s):
            items = []
            while i < len(lines):
                mm = re.match(r"^\s*([-*+]|\d+[.)])\s+(.*)$", lines[i])
                if not mm:
                    break
                items.append(mm.group(2).strip())
                i += 1
            blocks.append({"type": "list", "items": items})
            continue

        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|", lines[i + 1].strip()):
            def cells(row: str) -> list[str]:
                return [x.strip() for x in row.strip().strip("|").split("|")]
            head = cells(lines[i])
            i += 2
            body = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                body.append(cells(lines[i]))
                i += 1
            blocks.append({"type": "table", "header": head, "rows": body})
            continue

        if s.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            blocks.append({"type": "quote", "text": " ".join(buf)})
            continue

        if re.match(r"^(-{3,}|\*{3,}|_{3,})$", s):
            blocks.append({"type": "hr"})
            i += 1
            continue

        if not s:
            i += 1
            continue

        buf = [s]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if (not nxt or nxt.startswith(("#", ">", "|", "```"))
                    or re.match(r"^([-*+]|\d+[.)])\s+", nxt)
                    or re.match(r"^(-{3,}|\*{3,}|_{3,})$", nxt)):
                break
            buf.append(nxt)
            i += 1
        blocks.append({"type": "p", "text": " ".join(buf)})
    return blocks or [{"type": "p", "text": ""}]


def _inline_runs(text: str, **base) -> list[dict]:
    """把 **粗体** *斜体* `代码` 切成 run。中文里的星号很少是干扰，简单切就够。"""
    runs: list[dict] = []
    pos = 0
    for m in re.finditer(r"\*\*(.+?)\*\*|(?<!\*)\*([^*\n]+?)\*(?!\*)|`([^`\n]+?)`", text):
        if m.start() > pos:
            runs.append({"text": text[pos:m.start()], **base})
        if m.group(1) is not None:
            runs.append({"text": m.group(1), **base, "bold": True})
        elif m.group(2) is not None:
            runs.append({"text": m.group(2), **base, "italic": True})
        else:
            runs.append({"text": m.group(3), **base, "code": True})
        pos = m.end()
    if pos < len(text):
        runs.append({"text": text[pos:], **base})
    return runs or [{"text": text, **base}]


def _run_xml(r: dict) -> str:
    props = []
    if r.get("code"):
        props.append(f'<w:rFonts w:ascii="{MONO_FONT}" w:hAnsi="{MONO_FONT}" w:eastAsia="{BODY_FONT}"/>')
    if r.get("bold"):
        props.append("<w:b/>")
    if r.get("italic"):
        props.append("<w:i/>")
    if r.get("color"):
        props.append(f'<w:color w:val="{r["color"]}"/>')
    if r.get("size"):
        half = int(float(r["size"]) * 2)
        props.append(f'<w:sz w:val="{half}"/><w:szCs w:val="{half}"/>')
    if r.get("shade"):
        props.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{r["shade"]}"/>')
    rpr = f"<w:rPr>{''.join(props)}</w:rPr>" if props else ""
    body = []
    for k, chunk in enumerate(str(r["text"]).split("\n")):
        if k:
            body.append("<w:br/>")
        if chunk:
            body.append(f'<w:t xml:space="preserve">{_esc(chunk)}</w:t>')
    return f"<w:r>{rpr}{''.join(body)}</w:r>"


def _p_xml(text: str = "", *, style: str = "", align: str = "", indent: int = 0,
           runs: list[dict] | None = None, shade: str = "", border: str = "",
           space_before: int = 0, space_after: int = 0, keep_next: bool = False) -> str:
    ppr = []
    if style:
        ppr.append(f'<w:pStyle w:val="{style}"/>')
    if keep_next:
        ppr.append("<w:keepNext/>")
    if space_before or space_after:
        ppr.append(f'<w:spacing w:before="{space_before}" w:after="{space_after}"/>')
    if indent:
        ppr.append(f'<w:ind w:left="{indent}" w:hanging="220"/>')
    if shade:
        ppr.append(f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>')
    if border:
        ppr.append(f'<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" '
                   f'w:color="{border}"/></w:pBdr>')
    if align:
        ppr.append(f'<w:jc w:val="{align}"/>')
    ppr_xml = f"<w:pPr>{''.join(ppr)}</w:pPr>" if ppr else ""
    body = "".join(_run_xml(r) for r in (runs or _inline_runs(text)))
    return f"<w:p>{ppr_xml}{body}</w:p>"


def _table_xml(rows: list[list], header: bool = True, widths: list[int] | None = None) -> str:
    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    total = 9026
    if widths:
        ws = [max(300, int(w)) for w in widths][:ncols]
        ws += [total // ncols] * (ncols - len(ws))
    else:
        ws = [total // ncols] * ncols

    border = ('<w:top w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>'
              '<w:left w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>'
              '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>'
              '<w:right w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>'
              '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>'
              '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="D9D2C7"/>')

    out = ['<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
           f'<w:tblBorders>{border}</w:tblBorders>'
           '<w:tblLayout w:type="fixed"/>'
           '<w:tblCellMar><w:top w:w="60" w:type="dxa"/><w:left w:w="108" w:type="dxa"/>'
           '<w:bottom w:w="60" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar>'
           "</w:tblPr><w:tblGrid>"
           + "".join(f'<w:gridCol w:w="{w}"/>' for w in ws)
           + "</w:tblGrid>"]
    for ri, row in enumerate(rows):
        cells = list(row) + [""] * (ncols - len(row))
        is_head = header and ri == 0
        trpr = "<w:trPr><w:tblHeader/></w:trPr>" if is_head else ""
        out.append(f"<w:tr>{trpr}")
        for ci, val in enumerate(cells):
            shade = ('<w:shd w:val="clear" w:color="auto" w:fill="F5EDE8"/>'
                     if is_head else "")
            text = _cell_text(val)
            if is_head:
                runs = [{"text": text, "bold": True, "size": 10.5, "color": ACCENT_DARK}]
            else:
                runs = _inline_runs(text, size=10.5)
            para = _p_xml(runs=runs, align="center" if is_head else "")
            out.append(f'<w:tc><w:tcPr><w:tcW w:w="{ws[ci]}" w:type="dxa"/>{shade}'
                       '<w:vAlign w:val="center"/></w:tcPr>' + para + "</w:tc>")
        out.append("</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def _drawing_xml(rid: str, n: int, cx: int, cy: int, name: str) -> str:
    return (
        '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f'<wp:docPr id="{n}" name="Picture {n}"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" noChangeAspect="1"/>'
        "</wp:cNvGraphicFramePr>"
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:nvPicPr><pic:cNvPr id="{n}" name="{_esc(name)}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>")


def _docx_parts(spec: dict, path: Path) -> tuple[dict[str, bytes], dict]:
    blocks = _docx_blocks(spec)
    body: list[str] = []
    media: dict[str, bytes] = {}
    rels: list[str] = []
    img_no = 0
    max_w = 9026 // 15 * 9525                   # 版心宽度（EMU）

    def add_image(src: str) -> str:
        nonlocal img_no
        q = Path(src)
        if not q.is_absolute():
            # 先按「跟目标文档放一起」找，再按进程当前目录找
            for base in (path.parent, Path.cwd()):
                if (base / q).is_file():
                    q = base / q
                    break
            else:
                q = path.parent / q
        if not q.is_file():
            return ""
        raw = q.read_bytes()
        ext = q.suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".gif", ".bmp"):
            return ""
        w, h = _img_size(raw, ext)
        if not w or not h:
            w, h = 600, 400
        cx, cy = w * 9525, h * 9525
        if cx > max_w:
            cy = int(cy * max_w / cx)
            cx = max_w
        img_no += 1
        part = f"word/media/image{img_no}{'.jpg' if ext in ('.jpg', '.jpeg') else ext}"
        rid = f"rId{img_no}"
        media[part] = raw
        rels.append(f'<Relationship Id="{rid}" Type="{REL_NS}/image" Target="media/image{img_no}'
                    f'{".jpg" if ext in (".jpg", ".jpeg") else ext}"/>')
        return _drawing_xml(rid, img_no, cx, cy, q.name)

    def context_dir(src: str) -> str:
        return str(Path(src).parent)

    for b in blocks:
        t = b["type"]
        if t in ("title",):
            body.append(_p_xml(b.get("text", ""), style="Title", align="center"))
        elif t in ("subtitle",):
            body.append(_p_xml(b.get("text", ""), align="center",
                               runs=_inline_runs(_cell_text(b.get("text")), size=12,
                                                 color="726E66")))
        elif re.fullmatch(r"h[1-6]", t or ""):
            lv = int(t[1])
            body.append(_p_xml(b.get("text", ""), style=f"Heading{lv}", keep_next=True))
        elif t in ("p", "para", "paragraph", "text"):
            body.append(_p_xml(b.get("text", ""), align=_jc(b.get("align")),
                               indent=int(b.get("indent") or 0)))
        elif t in ("quote", "blockquote"):
            body.append(_p_xml(b.get("text", ""), shade="F7F6F2", border=ACCENT,
                               runs=_inline_runs(_cell_text(b.get("text")), italic=True,
                                                 color="5A554C")))
        elif t in ("list", "bullets", "ul", "ol"):
            items = b.get("items") or b.get("rows") or []
            ordered = t == "ol" or str(b.get("style") or "") == "ordered"
            for k, item in enumerate(_as_list(items)):
                mark = f"{k + 1}. " if ordered else "• "
                body.append(_p_xml(runs=[{"text": mark, "color": ACCENT}] + _inline_runs(_cell_text(item)),
                                   indent=280))
        elif t == "code":
            for line in str(b.get("text", "")).split("\n"):
                body.append(_p_xml(runs=[{"text": line or " ", "code": True, "size": 9.5}],
                                   shade="F4F2EC"))
        elif t in ("table", "grid"):
            rows = b.get("rows") or b.get("data") or b.get("rows_data") or []
            head = b.get("header") or b.get("columns")
            all_rows: list[list] = []
            if head:
                all_rows.append([_cell_text(x) for x in _as_list(head)])
            for r in _as_list(rows):
                if isinstance(r, dict):
                    all_rows.append([_cell_text(v) for v in r.values()])
                else:
                    all_rows.append([_cell_text(x) for x in _as_list(r)])
            body.append(_table_xml(all_rows, header=bool(head or b.get("header", True))))
            body.append(_p_xml(""))
        elif t in ("img", "image", "picture"):
            src = str(b.get("path") or b.get("src") or b.get("file") or "")
            drawing = add_image(src) if src else ""
            if drawing:
                body.append(drawing)
                cap = b.get("caption")
                if cap:
                    body.append(_p_xml(str(cap), align="center",
                                       runs=[{"text": str(cap), "size": 9, "color": "9A958A"}]))
        elif t in ("hr", "divider"):
            body.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" '
                        'w:space="1" w:color="E0DCD3"/></w:pBdr></w:pPr></w:p>')
        elif t == "pagebreak":
            body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        elif b.get("text"):
            body.append(_p_xml(str(b.get("text"))))

    if not body:
        body.append(_p_xml(""))

    sect = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1440" w:right="1418" w:bottom="1440" w:left="1418" '
            'w:header="851" w:footer="992" w:gutter="0"/></w:sectPr>')

    doc = (XML_HEAD + f"<w:document {NS_W} {NS_R} "
           'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
           'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
           'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
           "<w:body>" + "".join(body) + sect + "</w:body></w:document>")

    exts = set()
    for name in media:
        exts.add(Path(name).suffix.lower().lstrip("."))

    ct = (XML_HEAD
          + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          + '<Default Extension="xml" ContentType="application/xml"/>'
          + "".join(f'<Default Extension="{e}" ContentType="image/{"jpeg" if e in ("jpg", "jpeg") else e}"/>'
                    for e in sorted(exts))
          + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          + '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
          + "</Types>")

    root_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                 f'<Relationship Id="rId1" Type="{REL_NS}/officeDocument" Target="word/document.xml"/>'
                 "</Relationships>")

    doc_rels = ""
    if rels:
        doc_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                    + "".join(rels)
                    + f'<Relationship Id="rId{len(rels) + 1}" Type="{REL_NS}/styles" '
                      'Target="styles.xml"/></Relationships>')
    else:
        doc_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                    f'<Relationship Id="rId1" Type="{REL_NS}/styles" Target="styles.xml"/>'
                    "</Relationships>")

    parts: dict[str, bytes | str] = {
        "[Content_Types].xml": ct,
        "_rels/.rels": root_rels,
        "word/document.xml": doc,
        "word/_rels/document.xml.rels": doc_rels,
        "word/styles.xml": _docx_styles(),
    }
    for k, v in media.items():
        parts[k] = v

    n_p = sum(1 for b in blocks if b["type"] in ("p", "para", "paragraph", "text"))
    return parts, {"kind": "docx",
                   "summary": f"{len(blocks)} 个内容块（其中正文段落 {n_p} 个）"
                              + (f"，{len(media)} 张图" if media else "")}


def _jc(align) -> str:
    return {"center": "center", "right": "right", "justify": "both",
            "both": "both", "left": ""}.get(str(align or "").lower(), "")


def _docx_styles() -> str:
    def heading(lv: int, size: float, before: int, after: int) -> str:
        return (f'<w:style w:type="paragraph" w:styleId="Heading{lv}">'
                f'<w:name w:val="heading {lv}"/><w:basedOn w:val="Normal"/>'
                '<w:next w:val="Normal"/><w:qFormat/>'
                f'<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="{before}" w:after="{after}"/>'
                f'<w:outlineLvl w:val="{lv - 1}"/></w:pPr>'
                f'<w:rPr><w:b/><w:color w:val="1F1E1C"/><w:sz w:val="{int(size * 2)}"/>'
                f'<w:szCs w:val="{int(size * 2)}"/></w:rPr></w:style>')

    return (XML_HEAD + f"<w:styles {NS_W}>"
            "<w:docDefaults><w:rPrDefault><w:rPr>"
            f'<w:rFonts w:ascii="{BODY_FONT}" w:eastAsia="{BODY_FONT}" '
            f'w:hAnsi="{BODY_FONT}" w:cs="{BODY_FONT}"/>'
            '<w:sz w:val="21"/><w:szCs w:val="21"/>'
            '<w:lang w:val="en-US" w:eastAsia="zh-CN"/>'
            "</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>"
            '<w:spacing w:after="120" w:line="324" w:lineRule="auto"/>'
            "</w:pPr></w:pPrDefault></w:docDefaults>"
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
            '<w:name w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="120" '
            'w:line="324" w:lineRule="auto"/></w:pPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Title">'
            '<w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
            '<w:qFormat/><w:pPr><w:jc w:val="center"/><w:spacing w:before="240" w:after="240"/>'
            '</w:pPr><w:rPr><w:b/><w:sz w:val="44"/><w:szCs w:val="44"/></w:rPr></w:style>'
            + heading(1, 17, 320, 160) + heading(2, 14.5, 280, 140)
            + heading(3, 12.5, 240, 120) + heading(4, 11.5, 200, 100)
            + heading(5, 11, 180, 80) + heading(6, 11, 160, 80)
            + "</w:styles>")


# ---------------------------------------------------------------------------
# pptx
# ---------------------------------------------------------------------------
def _slides_of(spec: dict) -> list[dict]:
    raw = spec.get("slides") or spec.get("pages")
    if isinstance(raw, dict):
        raw = [raw]
    out = []
    for i, s in enumerate(_as_list(raw)):
        if isinstance(s, str):
            out.append({"title": s, "bullets": []})
            continue
        if not isinstance(s, dict):
            continue
        title = s.get("title") or s.get("heading") or s.get("header") or ""
        bullets = _as_list(s.get("bullets") or s.get("points") or s.get("items"))
        body = s.get("body") or s.get("text") or s.get("content") or ""
        paras: list[str] = []
        if bullets:
            paras += [_cell_text(x) for x in bullets]
        if isinstance(body, str) and body.strip():
            paras += [x.strip() for x in re.split(r"\n{1,}", body) if x.strip()]
        elif isinstance(body, list):
            paras += [_cell_text(x) for x in body]
        out.append({"title": _cell_text(title), "paras": paras,
                    "subtitle": _cell_text(s.get("subtitle") or "")})
    if not out:
        t = spec.get("title") or "未命名演示"
        out = [{"title": _cell_text(t), "paras": [], "subtitle": ""}]
    return out


def _tx_body(paras: list[str], size: int = 20, bullet: bool = True,
             color: str = "3C3A35") -> str:
    ps = []
    bu = ('<a:buFont typeface="Arial"/><a:buChar char="•"/>' if bullet else "<a:buNone/>")
    for p in paras:
        ps.append(
            '<a:p><a:pPr marL="342900" indent="-342900">'
            '<a:spcBef><a:spcPts val="600"/></a:spcBef>'
            + bu
            + "</a:pPr>"
            + f'<a:r><a:rPr lang="zh-CN" sz="{int(size * 100)}" dirty="0">'
            + f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            + f'<a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/></a:rPr>'
            + f'<a:t xml:space="preserve">{_esc(p)}</a:t></a:r></a:p>')
    return ('<a:bodyPr lIns="83820" tIns="45720" rIns="83820" bIns="45720" '
            'anchor="t"/><a:lstStyle/>' + "".join(ps))


def _sp(idx: int, name: str, x: int, y: int, cx: int, cy: int, body: str) -> str:
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{idx}" name="{_esc(name)}"/><p:cNvSpPr txBox="1"/>'
        f'<p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
        f'<p:txBody>{body}</p:txBody></p:sp>')


def _pptx_parts(spec: dict) -> tuple[dict[str, bytes], dict]:
    slides = _slides_of(spec)
    W, H = 12192000, 6858000
    n = len(slides)

    slide_xmls = []
    for i, s in enumerate(slides):
        shapes = []
        has_title = bool(s["title"])
        top = 900000
        if has_title:
            title_body = (
                '<a:bodyPr anchor="t"><a:normAutofit/></a:bodyPr><a:lstStyle/>'
                '<a:p><a:pPr algn="l"/><a:r><a:rPr lang="zh-CN" sz="3600" b="1" dirty="0">'
                f'<a:solidFill><a:srgbClr val="1F1E1C"/></a:solidFill>'
                f'<a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/></a:rPr>'
                f'<a:t>{_esc(s["title"])}</a:t></a:r></a:p>')
            shapes.append(_sp(2, "标题", 838200, 500000, W - 1676400, 1000000, title_body))
            shapes.append(
                '<p:sp><p:nvSpPr><p:cNvPr id="3" name="装饰线"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
                f'<p:spPr><a:xfrm><a:off x="838200" y="1520000"/><a:ext cx="1200000" cy="60000"/></a:xfrm>'
                f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
                f'<a:solidFill><a:srgbClr val="{ACCENT}"/></a:solidFill><a:ln><a:noFill/></a:ln>'
                "</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>")
            top = 1900000
        if s["paras"]:
            body = _tx_body(s["paras"], 20 if len(s["paras"]) < 6 else 17)
            shapes.append(_sp(4, "正文", 838200, top, W - 1676400, H - top - 600000, body))
        elif s["subtitle"]:
            body = _tx_body([s["subtitle"]], 22, bullet=False, color="726E66")
            shapes.append(_sp(4, "副标题", 838200, top, W - 1676400, H - top - 600000, body))

        slide_xmls.append(
            XML_HEAD
            + '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            + f'xmlns:r="{REL_NS}" '
            + 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            + '<p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
            + "<a:effectLst/></p:bgPr></p:bg><p:spTree>"
            + '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            + '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            + '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            + "".join(shapes)
            + "</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>")

    pres = (XML_HEAD
            + '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            + f'xmlns:r="{REL_NS}" '
            + 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            + 'saveSubsetFonts="1">'
            + '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
            + "<p:sldIdLst>"
            + "".join(f'<p:sldId id="{255 + i + 1}" r:id="rId{i + 2}"/>' for i in range(n))
            + "</p:sldIdLst>"
            + f'<p:sldSz cx="{W}" cy="{H}"/><p:notesSz cx="6858000" cy="9144000"/>'
            + "</p:presentation>")

    pres_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                 f'<Relationship Id="rId1" Type="{REL_NS}/slideMaster" '
                 'Target="slideMasters/slideMaster1.xml"/>'
                 + "".join(f'<Relationship Id="rId{i + 2}" Type="{REL_NS}/slide" '
                           f'Target="slides/slide{i + 1}.xml"/>' for i in range(n))
                 + f'<Relationship Id="rId{n + 2}" Type="{REL_NS}/theme" Target="theme/theme1.xml"/>'
                 + f'<Relationship Id="rId{n + 3}" Type="{REL_NS}/presProps" Target="presProps.xml"/>'
                 + f'<Relationship Id="rId{n + 4}" Type="{REL_NS}/viewProps" Target="viewProps.xml"/>'
                 + f'<Relationship Id="rId{n + 5}" Type="{REL_NS}/tableStyles" Target="tableStyles.xml"/>'
                 + "</Relationships>")

    sp_tree = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
               '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
               '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>')

    master = (XML_HEAD
              + '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              + f'xmlns:r="{REL_NS}" '
              + 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
              + '<p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
              + "<a:effectLst/></p:bgPr></p:bg><p:spTree>" + sp_tree + "</p:spTree></p:cSld>"
              + '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" '
              + 'accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" '
              + 'accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
              + '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
              + "<p:txStyles>"
              + '<p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="3600" b="1">'
              + '<a:solidFill><a:srgbClr val="1F1E1C"/></a:solidFill>'
              + f'<a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/>'
              + "</a:defRPr></a:lvl1pPr></p:titleStyle>"
              + '<p:bodyStyle><a:lvl1pPr marL="342900" indent="-342900">'
              + '<a:defRPr sz="2000"><a:solidFill><a:srgbClr val="3C3A35"/></a:solidFill>'
              + f'<a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/>'
              + "</a:defRPr></a:lvl1pPr></p:bodyStyle>"
              + '<p:otherStyle><a:lvl1pPr><a:defRPr sz="1800"/></a:lvl1pPr></p:otherStyle>'
              + "</p:txStyles></p:sldMaster>")

    master_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                   f'<Relationship Id="rId1" Type="{REL_NS}/slideLayout" '
                   'Target="../slideLayouts/slideLayout1.xml"/>'
                   f'<Relationship Id="rId2" Type="{REL_NS}/theme" Target="../theme/theme1.xml"/>'
                   "</Relationships>")

    layout = (XML_HEAD
              + '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              + f'xmlns:r="{REL_NS}" '
              + 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
              + 'type="blank" preserve="1">'
              + '<p:cSld name="空白"><p:spTree>' + sp_tree + "</p:spTree></p:cSld>"
              + '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')

    layout_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                   f'<Relationship Id="rId1" Type="{REL_NS}/slideMaster" '
                   'Target="../slideMasters/slideMaster1.xml"/></Relationships>')

    slide_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                  f'<Relationship Id="rId1" Type="{REL_NS}/slideLayout" '
                  'Target="../slideLayouts/slideLayout1.xml"/></Relationships>')

    pres_props = (XML_HEAD + "<p:presentationPr "
                  + 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                  + f'xmlns:r="{REL_NS}" '
                  + 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>')
    view_props = (XML_HEAD + "<p:viewPr "
                  'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                  'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                  '<p:normalViewPr><p:restoredLeft sz="15620"/><p:restoredTop sz="94660"/>'
                  "</p:normalViewPr><p:gridSpacing cx=\"72008\" cy=\"72008\"/></p:viewPr>")
    table_styles = (XML_HEAD + '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/'
                    'drawingml/2006/main" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>')

    ct = (XML_HEAD
          + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          + '<Default Extension="xml" ContentType="application/xml"/>'
          + '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
          + '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
          + '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
          + "".join(f'<Override PartName="/ppt/slides/slide{i + 1}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
                    for i in range(n))
          + '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
          + '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>'
          + '<Override PartName="/ppt/viewProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"/>'
          + '<Override PartName="/ppt/tableStyles.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"/>'
          + "</Types>")

    root_rels = (XML_HEAD + f'<Relationships xmlns="{PKG_REL_NS}">'
                 f'<Relationship Id="rId1" Type="{REL_NS}/officeDocument" '
                 'Target="ppt/presentation.xml"/></Relationships>')

    parts: dict[str, bytes | str] = {
        "[Content_Types].xml": ct,
        "_rels/.rels": root_rels,
        "ppt/presentation.xml": pres,
        "ppt/_rels/presentation.xml.rels": pres_rels,
        "ppt/slideMasters/slideMaster1.xml": master,
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": master_rels,
        "ppt/slideLayouts/slideLayout1.xml": layout,
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": layout_rels,
        "ppt/theme/theme1.xml": _theme(),
        "ppt/presProps.xml": pres_props,
        "ppt/viewProps.xml": view_props,
        "ppt/tableStyles.xml": table_styles,
    }
    for i, xml in enumerate(slide_xmls):
        parts[f"ppt/slides/slide{i + 1}.xml"] = xml
        parts[f"ppt/slides/_rels/slide{i + 1}.xml.rels"] = slide_rels

    return parts, {"kind": "pptx", "summary": f"{n} 页幻灯片"}


def _theme() -> str:
    return (XML_HEAD
            + '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
              'name="AIselfagent">'
              "<a:themeElements>"
              '<a:clrScheme name="AIselfagent">'
              '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
              '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
              '<a:dk2><a:srgbClr val="1F1E1C"/></a:dk2>'
              '<a:lt2><a:srgbClr val="F7F6F2"/></a:lt2>'
              f'<a:accent1><a:srgbClr val="{ACCENT}"/></a:accent1>'
              '<a:accent2><a:srgbClr val="726E66"/></a:accent2>'
              '<a:accent3><a:srgbClr val="9A958A"/></a:accent3>'
              '<a:accent4><a:srgbClr val="3C3A35"/></a:accent4>'
              '<a:accent5><a:srgbClr val="C9A227"/></a:accent5>'
              '<a:accent6><a:srgbClr val="4A6B5A"/></a:accent6>'
              '<a:hlink><a:srgbClr val="A94F31"/></a:hlink>'
              '<a:folHlink><a:srgbClr val="726E66"/></a:folHlink>'
              "</a:clrScheme>"
              '<a:fontScheme name="AIselfagent">'
              f'<a:majorFont><a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/>'
              '<a:cs typeface=""/></a:majorFont>'
              f'<a:minorFont><a:latin typeface="{BODY_FONT}"/><a:ea typeface="{BODY_FONT}"/>'
              '<a:cs typeface=""/></a:minorFont>'
              "</a:fontScheme>"
              '<a:fmtScheme name="AIselfagent">'
              "<a:fillStyleLst>"
              '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
              '<a:solidFill><a:schemeClr val="phClr"><a:lumMod val="80000"/></a:schemeClr></a:solidFill>'
              '<a:solidFill><a:schemeClr val="phClr"><a:lumMod val="60000"/></a:schemeClr></a:solidFill>'
              "</a:fillStyleLst>"
              "<a:lnStyleLst>"
              '<a:ln w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
              '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
              '<a:ln w="12700" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
              '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
              '<a:ln w="19050" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
              '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
              "</a:lnStyleLst>"
              "<a:effectStyleLst>"
              '<a:effectStyle><a:effectLst/></a:effectStyle>'
              '<a:effectStyle><a:effectLst/></a:effectStyle>'
              '<a:effectStyle><a:effectLst/></a:effectStyle>'
              "</a:effectStyleLst>"
              "<a:bgFillStyleLst>"
              '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
              '<a:solidFill><a:schemeClr val="phClr"><a:tint val="95000"/></a:schemeClr></a:solidFill>'
              '<a:solidFill><a:schemeClr val="phClr"><a:shade val="90000"/></a:schemeClr></a:solidFill>'
              "</a:bgFillStyleLst>"
              "</a:fmtScheme></a:themeElements></a:theme>")
