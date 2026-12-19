"""Document content extraction — stdlib only.

Handles the formats users actually drag into a chat window:
  - Office Open XML: .docx / .xlsx / .pptx  (zip + xml)
  - PDF: built-in Flate stream parser, with optional pypdf upgrade
  - Plain text family: .txt .md .csv .json .log .yaml + source code
  - Images: .png .jpg .jpeg .webp .gif .bmp  (metadata + optional vision parts)

Design rules:
  * never import a third-party package at module import time
  * never raise on a malformed file — return text + a human warning instead
  * always cap the amount of text handed back to the model
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import zipfile
import zlib
from pathlib import Path

MAX_TEXT_CHARS = 60_000        # per document, after extraction
MAX_SHEET_ROWS = 400           # xlsx rows per sheet
MAX_SHEET_COLS = 30            # xlsx columns kept per row
MAX_PDF_BYTES = 40 * 1024 * 1024

TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".xml", ".html",
    ".htm", ".css", ".scss", ".js", ".jsx", ".ts", ".tsx", ".vue", ".py", ".rb",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".php",
    ".swift", ".sql", ".sh", ".bat", ".ps1", ".lua", ".r", ".m", ".tex",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
OFFICE_EXTS = {".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"}

# a vision-capable model can look at the picture directly; everyone else gets
# a text stub, so we must be honest about what happened
VISION_HINTS = ("-vl", "vision", "glm-4.5v", "glm-4.6v", "gpt-4o", "gpt-5", "o4",
                "gemini", "claude", "qwen-vl", "llava", "minicpm-v", "pixtral")


def supported() -> dict:
    return {
        "office": sorted(OFFICE_EXTS),
        "pdf": [".pdf"],
        "text": sorted(TEXT_EXTS),
        "image": sorted(IMAGE_EXTS),
        "pdf_engine": _pdf_engine(),
    }


def _pdf_engine() -> str:
    for mod in ("pypdf", "PyPDF2"):
        try:
            __import__(mod)
            return mod
        except Exception:
            continue
    return "builtin"


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
def extract(path: str | Path, max_chars: int = MAX_TEXT_CHARS) -> dict:
    p = Path(path)
    out = {
        "name": p.name, "path": str(p), "ext": p.suffix.lower(),
        "size": 0, "kind": "unknown", "text": "", "chars": 0,
        "meta": {}, "warning": "", "ok": True,
    }
    if not p.exists():
        return {**out, "ok": False, "warning": "文件不存在"}
    out["size"] = p.stat().st_size
    ext = out["ext"]

    try:
        if ext in OFFICE_EXTS:
            out["kind"] = "office"
            text, meta, warn = _office(p)
        elif ext == ".pdf":
            out["kind"] = "pdf"
            text, meta, warn = _pdf(p)
        elif ext in IMAGE_EXTS:
            out["kind"] = "image"
            text, meta, warn = _image(p)
        elif ext in TEXT_EXTS or out["size"] <= 2_000_000:
            out["kind"] = "text"
            text, meta, warn = _plain(p)
        else:
            out["kind"] = "binary"
            text, meta, warn = "", {}, f"不认识的文件类型 {ext or '(无扩展名)'}，没有读取内容。"
    except Exception as e:  # never let a bad file kill the chat
        text, meta, warn = "", {}, f"解析失败（{type(e).__name__}: {e}）"

    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n…（已截断，原文共 {len(text)} 字符）"
    out.update(text=text, chars=len(text), meta=meta, warning=warn)
    return out


def is_vision_model(model: str) -> bool:
    m = (model or "").lower()
    # auto / hybrid 是「还没定哪一家」的占位：这时候先按能看图处理，
    # 真发过去遇到不支持的模型会由混合模式自动接力换一家，而不是把图直接丢掉。
    if m in ("auto", "hybrid", ""):
        return True
    return any(h in m for h in VISION_HINTS)


def as_data_url(path: str | Path, mime: str | None = None, limit: int = 8 * 1024 * 1024) -> str | None:
    """Base64 data URL for vision-capable models."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size > limit:
        return None
    import base64
    mime = mime or _mime(p.suffix.lower())
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def _mime(ext: str) -> str:
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
            ".tif": "image/tiff", ".tiff": "image/tiff"}.get(ext, "application/octet-stream")


# ---------------------------------------------------------------------------
# plain text
# ---------------------------------------------------------------------------
def _plain(p: Path) -> tuple[str, dict, str]:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(enc), {"encoding": enc}, ""
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), {"encoding": "utf-8(replace)"}, "编码无法识别，按替换字符读取。"


# ---------------------------------------------------------------------------
# office open xml
# ---------------------------------------------------------------------------
def _office(p: Path) -> tuple[str, dict, str]:
    ext = p.suffix.lower()
    if p.stat().st_size > 120 * 1024 * 1024:
        return "", {}, "文件超过 120MB，没有读取。"
    with zipfile.ZipFile(p) as z:
        names = set(z.namelist())
        if ext in (".docx", ".docm"):
            return _docx(z, names)
        if ext in (".xlsx", ".xlsm"):
            return _xlsx(z, names)
        if ext in (".pptx", ".pptm"):
            return _pptx(z, names)
    return "", {}, "未知的 Office 变体"


def _xml_text(xml: str) -> str:
    """Strip OOXML tags, keeping paragraph and tab boundaries."""
    xml = re.sub(r"(?is)<w:tab[^>]*/>", "\t", xml)
    xml = re.sub(r"(?is)<w:br[^>]*/>", "\n", xml)
    xml = re.sub(r"(?is)</w:p>", "\n", xml)
    xml = re.sub(r"(?is)</a:p>", "\n", xml)
    xml = re.sub(r"(?is)<[^>]+>", "", xml)
    xml = (xml.replace("&lt;", "<").replace("&gt;", ">")
              .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))
    xml = re.sub(r"[ \t]+\n", "\n", xml)
    xml = re.sub(r"\n{3,}", "\n\n", xml)
    return xml.strip()


def _docx(z: zipfile.ZipFile, names: set[str]) -> tuple[str, dict, str]:
    parts = ["word/document.xml"] + sorted(n for n in names
                                            if re.match(r"word/(header|footer)\d*\.xml$", n))
    chunks, warn = [], ""
    for part in parts:
        if part not in names:
            continue
        t = _xml_text(z.read(part).decode("utf-8", "replace"))
        if t:
            chunks.append(t)
    text = "\n\n".join(chunks)
    meta = {"paragraphs": text.count("\n") + 1 if text else 0}
    if not text:
        warn = "文档里没读到文字，可能是纯图片排版。"
    return text, meta, warn


def _col_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref or "")
    if not letters:
        return 0
    n = 0
    for ch in letters.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _xlsx(z: zipfile.ZipFile, names: set[str]) -> tuple[str, dict, str]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        raw = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        for si in re.findall(r"(?s)<si>(.*?)</si>", raw):
            shared.append(_xml_text(si).replace("\n", " "))

    sheet_names: dict[str, str] = {}
    if "xl/workbook.xml" in names:
        wb = z.read("xl/workbook.xml").decode("utf-8", "replace")
        for m in re.finditer(r'<sheet[^>]*name="([^"]*)"[^>]*r:id="rId(\d+)"', wb):
            sheet_names[m.group(2)] = m.group(1)

    sheets = sorted((n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
                    key=lambda s: int(re.search(r"(\d+)", s.rsplit("/", 1)[-1]).group(1)))
    out, total_rows = [], 0
    for idx, name in enumerate(sheets, start=1):
        xml = z.read(name).decode("utf-8", "replace")
        title = sheet_names.get(str(idx)) or f"Sheet{idx}"
        rows = _sheet_rows(xml, shared)
        total_rows += len(rows)
        if not rows:
            continue
        out.append(f"### {title}")
        out.append("\n".join(rows[:MAX_SHEET_ROWS]))
        if len(rows) > MAX_SHEET_ROWS:
            out.append(f"…（本表共 {len(rows)} 行，只取前 {MAX_SHEET_ROWS} 行）")
    meta = {"sheets": len(sheets), "rows": total_rows}
    warn = "" if out else "表格是空的，或只有格式没有值。"
    return "\n".join(out), meta, warn


def _sheet_rows(xml: str, shared: list[str]) -> list[str]:
    rows = []
    for row_xml in re.findall(r"(?s)<row[^>]*>(.*?)</row>", xml):
        cells: dict[int, str] = {}
        for c in re.finditer(r'(?s)<c\b([^>]*)>(.*?)</c>|<c\b([^>]*)/>', row_xml):
            attrs = c.group(1) or c.group(3) or ""
            body = c.group(2) or ""
            ref = re.search(r'r="([A-Z]+\d+)"', attrs)
            col = _col_index(ref.group(1)) if ref else len(cells)
            if col >= MAX_SHEET_COLS:
                continue
            t = re.search(r't="([^"]+)"', attrs)
            v = re.search(r"(?s)<v>(.*?)</v>", body)
            if t and t.group(1) == "s" and v:
                try:
                    val = shared[int(v.group(1))]
                except (ValueError, IndexError):
                    val = ""
            elif t and t.group(1) == "inlineStr":
                val = _xml_text(body).replace("\n", " ")
            elif v:
                val = v.group(1)
            else:
                val = ""
            cells[col] = val.replace("\n", " ").strip()
        if not cells:
            continue
        width = max(cells) + 1
        line = " | ".join(cells.get(i, "") for i in range(width)).rstrip(" |")
        if line.strip(" |"):
            rows.append(line)
    return rows


def _pptx(z: zipfile.ZipFile, names: set[str]) -> tuple[str, dict, str]:
    slides = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                    key=lambda s: int(re.search(r"(\d+)", s.rsplit("/", 1)[-1]).group(1)))
    chunks = []
    for i, name in enumerate(slides, start=1):
        t = _xml_text(z.read(name).decode("utf-8", "replace"))
        if t:
            chunks.append(f"### 第 {i} 页\n{t}")
    return "\n\n".join(chunks), {"slides": len(slides)}, ("" if chunks else "幻灯片里没有可读文字。")


# ---------------------------------------------------------------------------
# pdf
# ---------------------------------------------------------------------------
def _pdf(p: Path) -> tuple[str, dict, str]:
    if p.stat().st_size > MAX_PDF_BYTES:
        return "", {}, "PDF 超过 40MB，没有读取。"
    data = p.read_bytes()

    text, engine = "", "builtin"
    for mod in ("pypdf", "PyPDF2"):
        try:
            module = __import__(mod)
            Reader = getattr(module, "PdfReader")
            reader = Reader(io.BytesIO(data))
            pages = []
            for page in reader.pages:
                try:
                    pages.append(page.extract_text() or "")
                except Exception:
                    pages.append("")
            text = "\n\n".join(pages).strip()
            engine = mod
            break
        except ImportError:
            continue
        except Exception:
            break

    if not text:
        text = _pdf_builtin(data)
        engine = "builtin"

    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    pages_n = len(re.findall(rb"/Type\s*/Page[^s]", data)) or 0
    meta = {"engine": engine, "pages": pages_n}
    warn = ""
    if len(text) < 40:
        warn = ("这份 PDF 没抽出文字：可能是扫描件/图片版，需要 OCR 或视觉模型；"
                "装了 pypdf 会更好（pip install pypdf）。")
    return text, meta, warn


_OBJ_STR = re.compile(rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>", re.S)


def _pdf_builtin(data: bytes) -> str:
    """Best-effort text recovery: inflate content streams, then read text ops."""
    pieces: list[str] = []
    for m in re.finditer(rb"stream\r?\n?(.*?)endstream", data, re.S):
        raw = m.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            try:
                raw = zlib.decompressobj().decompress(raw)
            except zlib.error:
                pass
        if b"BT" not in raw and b"Tj" not in raw and b"TJ" not in raw:
            continue
        pieces.append(_pdf_stream_text(raw))
    return "\n".join(x for x in pieces if x).strip()


def _pdf_stream_text(raw: bytes) -> str:
    out: list[str] = []
    for block in re.findall(rb"BT(.*?)ET", raw, re.S):
        line: list[str] = []
        for tok in re.finditer(rb"(\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]+>)\s*(Tj|TJ|'|\")|"
                               rb"(T\*|Td|TD)", block, re.S):
            if tok.group(3):
                if line:
                    out.append("".join(line))
                    line = []
                continue
            s = _pdf_string(tok.group(1))
            if s:
                line.append(s)
        if line:
            out.append("".join(line))
    return "\n".join(out)


def _pdf_string(tok: bytes) -> str:
    if tok.startswith(b"<"):
        hexs = re.sub(rb"\s+", b"", tok[1:-1])
        if len(hexs) % 2:
            hexs += b"0"
        try:
            raw = bytes.fromhex(hexs.decode("ascii"))
            return raw.decode("utf-16-be", "ignore") if raw[:1] == b"\x00" else raw.decode("latin-1", "ignore")
        except Exception:
            return ""
    body = tok[1:-1]
    body = re.sub(rb"\\n", b"\n", body)
    body = re.sub(rb"\\r", b"\r", body)
    body = re.sub(rb"\\t", b"\t", body)
    body = re.sub(rb"\\([()\\])", rb"\1", body)
    body = re.sub(rb"\\[0-7]{1,3}", lambda m: bytes([int(m.group(0)[1:], 8) & 0xFF]), body)
    return body.decode("latin-1", "ignore")


# ---------------------------------------------------------------------------
# images
# ---------------------------------------------------------------------------
def _image(p: Path) -> tuple[str, dict, str]:
    raw = p.read_bytes()
    ext = p.suffix.lower()
    w = h = 0
    try:
        if ext == ".png" and raw[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", raw[16:24])
        elif ext in (".jpg", ".jpeg"):
            w, h = _jpeg_size(raw)
        elif ext == ".gif":
            w, h = struct.unpack("<HH", raw[6:10])
        elif ext == ".bmp":
            w, h = struct.unpack("<ii", raw[18:26])
            w, h = abs(w), abs(h)
        elif ext == ".webp" and raw[:4] == b"RIFF":
            if raw[12:16] == b"VP8X":
                w = int.from_bytes(raw[24:27], "little") + 1
                h = int.from_bytes(raw[27:30], "little") + 1
            elif raw[12:16] == b"VP8 ":
                w = int.from_bytes(raw[26:28], "little") & 0x3FFF
                h = int.from_bytes(raw[28:30], "little") & 0x3FFF
    except Exception:
        pass
    meta = {"width": w, "height": h, "mime": _mime(ext)}
    text = (f"[图片] {p.name} · {w}×{h}px · {raw and round(len(raw) / 1024, 1)}KB\n"
            "（图片本身会在支持视觉的模型里直接传入；纯文本模型读不到画面内容。）")
    return text, meta, ""


def _jpeg_size(raw: bytes) -> tuple[int, int]:
    i = 2
    while i < len(raw) - 9:
        if raw[i] != 0xFF:
            i += 1
            continue
        marker = raw[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h, w = struct.unpack(">HH", raw[i + 5:i + 9])
            return w, h
        length = struct.unpack(">H", raw[i + 2:i + 4])[0]
        i += 2 + length
    return 0, 0


def image_size(p: Path) -> tuple[int, int]:
    """只读文件头拿宽高 —— 列目录时不需要把 1.5MB 的图整个读进来。"""
    ext = p.suffix.lower()
    if ext not in IMAGE_EXTS:
        return 0, 0
    try:
        with p.open("rb") as f:
            head = f.read(512 * 1024 if ext in (".jpg", ".jpeg") else 4096)
    except OSError:
        return 0, 0
    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
        if ext in (".jpg", ".jpeg"):
            return _jpeg_size(head)
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:2] == b"BM":
            w, h = struct.unpack("<ii", head[18:26])
            return abs(w), abs(h)
        if head[:4] == b"RIFF" and head[12:16] == b"VP8X":
            return (int.from_bytes(head[24:27], "little") + 1,
                    int.from_bytes(head[27:30], "little") + 1)
    except Exception:
        pass
    return 0, 0


# ---------------------------------------------------------------------------
# prompt rendering
# ---------------------------------------------------------------------------
def render_for_prompt(doc: dict, budget: int = 24_000) -> str:
    """Wrap an extracted document as a block the model can cite."""
    name = doc.get("name") or "file"
    text = (doc.get("text") or "").strip()
    if len(text) > budget:
        text = text[:budget] + f"\n…（文档较长，这里只给了前 {budget} 字符）"
    head = f'<file name="{name}" kind="{doc.get("kind")}">'
    tail = "</file>"
    if not text:
        text = doc.get("warning") or "（无文本内容）"
    return f"{head}\n{text}\n{tail}"
