"""内置 MCP server —— 零依赖，`python -m app.mcpserver <kind>`。

## 为什么自己要带一套

这不是「重复造轮子」，是被现实逼出来的三个具体问题：

1. `@modelcontextprotocol/server-fetch` / `server-time` / `server-sqlite`
   在 npm 上**根本不存在**（官方从来没发过 npm 版），照着抄名字就一定 404。
   用户看到的就是 `npm error 404 ... is not in this registry`。

2. 官方 Python 版（`uvx mcp-server-fetch`）能用，但首次要拉 40+ 个包
   （含 lxml 3.8MB），国内网络下经常超过 40 秒握手超时 —— 表现是「连不上」，
   而不是「正在下载」，用户无从判断。

3. `uvx mcp-server-sqlite` 已经和最新 mcp SDK **不兼容**：启动即
   `AttributeError: 'Server' object has no attribute 'list_resources'`，
   装好也是当场崩。

4. 开发板 / Android / Termux 上不一定有 node，也不一定有 uv。

所以这三个轻量 server 用标准库自己实现：启动 <1 秒、不吃网络、不挑平台。
协议只实现必需的那几个方法，够用就好。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

PROTOCOL = "2025-06-18"
SERVER_VERSION = "1.24.0"

# 常见时区兜底：没有 tzdata 的 Windows / 精简 Linux 上 zoneinfo 会抛异常，
# 这时退化成固定偏移，至少「现在几点」永远算得对。
FALLBACK_TZ = {
    "UTC": 0, "Etc/UTC": 0, "GMT": 0,
    "Asia/Shanghai": 8, "Asia/Chongqing": 8, "Asia/Hong_Kong": 8,
    "Asia/Taipei": 8, "Asia/Singapore": 8, "Asia/Macau": 8,
    "Asia/Tokyo": 9, "Asia/Seoul": 9,
    "Asia/Kolkata": 5.5, "Asia/Dubai": 4, "Asia/Bangkok": 7,
    "Europe/London": 0, "Europe/Paris": 1, "Europe/Berlin": 1,
    "Europe/Moscow": 3,
    "America/New_York": -5, "America/Chicago": -6,
    "America/Denver": -7, "America/Los_Angeles": -8,
    "America/Sao_Paulo": -3, "Australia/Sydney": 10,
}


# ---------------------------------------------------------------------------
# 协议外壳
# ---------------------------------------------------------------------------
def _write(obj: dict) -> None:
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    out = sys.stdout.buffer
    out.write(data)
    out.flush()


def _text(s: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": bool(is_error)}


class ToolError(Exception):
    pass


class Server:
    """一行一条 JSON-RPC。stdout 只许写协议，日志一律走 stderr。"""

    def __init__(self, name: str, tools: dict[str, tuple[dict, callable]]):
        self.name = name
        self.tools = tools          # name -> (spec, fn)
        self.initialized = False

    # -- 方法分发 ----------------------------------------------------------
    def handle(self, msg: dict) -> dict | None:
        mid = msg.get("id")
        method = msg.get("method") or ""
        params = msg.get("params") or {}
        # 通知没有 id，不用回
        if method == "notifications/initialized":
            self.initialized = True
            return None
        if method in ("notifications/cancelled", "notifications/roots/list_changed"):
            return None
        if mid is None:
            return None

        try:
            if method == "initialize":
                return self._ok(mid, {
                    "protocolVersion": params.get("protocolVersion") or PROTOCOL,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": SERVER_VERSION},
                })
            if method == "ping":
                return self._ok(mid, {})
            if method == "tools/list":
                return self._ok(mid, {"tools": [spec for spec, _ in self.tools.values()]})
            if method == "tools/call":
                return self._call(mid, params)
            if method in ("resources/list",):
                return self._ok(mid, {"resources": []})
            if method in ("prompts/list",):
                return self._ok(mid, {"prompts": []})
            return self._err(mid, -32601, f"method not found: {method}")
        except ToolError as e:
            return self._err(mid, -32602, str(e))
        except Exception as e:                      # noqa: BLE001
            return self._err(mid, -32603, f"{type(e).__name__}: {e}")

    def _call(self, mid, params: dict) -> dict:
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        item = self.tools.get(name)
        if not item:
            return self._err(mid, -32602, f"没有叫 {name} 的工具")
        try:
            result = item[1](args)
        except ToolError as e:
            return self._ok(mid, _text(str(e), True))
        except Exception as e:                      # noqa: BLE001
            return self._ok(mid, _text(f"{type(e).__name__}: {e}", True))
        if isinstance(result, dict) and "content" in result:
            return self._ok(mid, result)
        return self._ok(mid, _text(str(result)))

    @staticmethod
    def _ok(mid, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    @staticmethod
    def _err(mid, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def serve(self) -> None:
        src = sys.stdin.buffer
        for raw in src:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                print(f"[mcpserver] 不是 JSON，忽略：{line[:120]}", file=sys.stderr)
                continue
            if isinstance(msg, list):               # 批量请求
                out = [r for r in (self.handle(m) for m in msg) if r]
                if out:
                    _write(out)
                continue
            res = self.handle(msg)
            if res is not None:
                _write(res)


# ---------------------------------------------------------------------------
# fetch：网页 → 干净的文本
# ---------------------------------------------------------------------------
class _Textify(HTMLParser):
    """把 HTML 压成「像人写的」文本。

    不引 readability：那类库依赖一堆 C 扩展，正是我们想躲开的东西。
    这里只做最有价值的几件事：丢掉脚本样式、保留标题层级、链接保留地址、
    列表保留项目符号、正文按块换行。
    """

    SKIP = {"script", "style", "noscript", "svg", "head", "iframe", "template"}
    BLOCK = {"p", "div", "section", "article", "br", "tr", "ul", "ol",
             "blockquote", "pre", "table", "hr"}
    HEAD = {"h1": "#", "h2": "##", "h3": "###", "h4": "####", "h5": "#####", "h6": "######"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.head = ""
        self.href = ""
        self.in_a = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "title":
            self._in_title = True
        elif tag in self.HEAD:
            self.head = self.HEAD[tag]
            self.parts.append("\n\n" + self.head + " ")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "a":
            self.in_a += 1
            self.href = dict(attrs).get("href") or ""
            self.parts.append("[")
        elif tag == "img":
            alt = (dict(attrs).get("alt") or "").strip()
            if alt:
                self.parts.append(f"![{alt}]")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag == "title":
            self._in_title = False
        elif tag in self.HEAD:
            self.head = ""
            self.parts.append("\n")
        elif tag == "a" and self.in_a:
            self.in_a -= 1
            if self.href and not self.href.startswith(("javascript:", "#")):
                self.parts.append(f"]({self.href})")
            else:
                self.parts.append("]")
                self.href = ""

    def handle_data(self, data):
        if self._in_title:
            self.title += data.strip() + " "
            return
        if self.skip:
            return
        text = re.sub(r"[ \t\r\f\v]+", " ", data)
        self.parts.append(text)

    def result(self) -> str:
        text = "".join(self.parts)
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        return text.strip()


def _decode(raw: bytes, content_type: str) -> str:
    charset = ""
    m = re.search(r"charset=([\w\-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    if not charset:
        m = re.search(rb'charset=["\']?([\w\-]+)', raw[:4000], re.I)
        if m:
            charset = m.group(1).decode("ascii", "ignore")
    for enc in [charset, "utf-8", "gb18030"]:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _ssl_contexts() -> list:
    """按「可信 → 兜底」排好 TLS 上下文。

    独立发行版的 Python（嵌入版、部分 Linux 精简镜像）经常没带 CA 证书，
    表现为 `CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`。
    这时不是网络问题，但用户只会看到「抓取失败」。所以先找 certifi，
    再退到系统证书，最后才允许一次不校验的重试（并在正文里标明）。
    """
    import ssl
    ctxs = []
    try:
        import certifi
        ctxs.append(ssl.create_default_context(cafile=certifi.where()))
    except Exception:                           # noqa: BLE001
        pass
    try:
        ctxs.append(ssl.create_default_context())
    except Exception:                           # noqa: BLE001
        pass
    return ctxs


def _check_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ToolError("url 不能为空")
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^[\w\-]+(\.[\w\-]+)+", url):
            url = "https://" + url              # 允许直接写 example.com
        else:
            raise ToolError("只支持 http/https 地址")
    host = urllib.parse.urlparse(url).hostname or ""
    # 明显的内网地址挡一下，避免被当成内网扫描器
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "[::1]") or host.endswith(".local"):
        raise ToolError(f"拒绝访问本机地址：{host}")
    return url


def fetch_tool(args: dict) -> dict:
    url = _check_url(str(args.get("url") or args.get("link") or ""))
    limit = int(args.get("max_length") or 8000)
    limit = max(800, min(limit, 60000))
    raw_html = bool(args.get("raw"))

    req = urllib.request.Request(url, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0 Safari/537.36"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",          # 不接 gzip，省掉解压依赖
    })
    timeout = float(args.get("timeout") or 25)
    ctxs = _ssl_contexts()
    try:
        import ssl
        ctxs.append(ssl._create_unverified_context())   # 最后的兜底，会在正文里标注
    except Exception:                                   # noqa: BLE001
        pass

    ctype = ""
    blob = b""
    final = url
    code = 0
    insecure = False
    last_err: Exception | None = None
    for ctx in ctxs:
        try:
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx))
            with opener.open(req, timeout=timeout) as r:
                ctype = r.headers.get("Content-Type") or ""
                blob = r.read(3_000_000)
                final = r.geturl()
                code = r.status
            try:
                insecure = (ctx.verify_mode == 0)       # ssl.CERT_NONE
            except Exception:                           # noqa: BLE001
                insecure = False
            last_err = None
            break
        except urllib.error.HTTPError as e:
            raise ToolError(f"HTTP {e.code}：{e.reason}（{url}）") from None
        except urllib.error.URLError as e:
            last_err = e
            reason = str(getattr(e, "reason", e))
            # 只有证书问题才值得换上下文重试，真正的网络错误直接报
            if "CERTIFICATE" not in reason.upper() and "SSL" not in reason.upper():
                raise ToolError(f"连不上 {url}：{reason}") from None
        except Exception as e:                      # noqa: BLE001
            last_err = e
            break
    if last_err is not None:
        raise ToolError(f"抓取失败：{type(last_err).__name__}: {last_err}") from None

    text = _decode(blob, ctype)
    if raw_html or "html" not in ctype.lower():
        body = text
    else:
        p = _Textify()
        try:
            p.feed(text)
        except Exception:                       # noqa: BLE001
            pass
        body = p.result()
        title = p.title.strip()
        if title:
            body = f"# {title}\n\n{body}"

    truncated = len(body) > limit
    body = body[:limit]
    head = f"来源：{final}\n状态：{code}\n\n"
    if insecure:
        head += "（本机缺少 CA 证书，本次未校验证书；要修复可执行 pip install certifi）\n\n"
    if truncated:
        head += f"（正文过长，已截断到 {limit} 字）\n\n"
    return {"content": [{"type": "text", "text": head + body}],
            "structuredContent": {"url": final, "status": code,
                                  "length": len(body), "truncated": truncated,
                                  "insecure": insecure}}


# ---------------------------------------------------------------------------
# time：现在几点 / 时区换算
# ---------------------------------------------------------------------------
def _tz(name: str):
    name = (name or "").strip()
    if not name:
        return datetime.now().astimezone().tzinfo
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                           # noqa: BLE001
        if name in FALLBACK_TZ:
            from datetime import timedelta
            return timezone(timedelta(hours=FALLBACK_TZ[name]))
        raise ToolError(f"不认识的时区：{name}（可用 UTC / Asia/Shanghai / "
                        "America/New_York 这类 IANA 名称，或 +08:00）") from None


def time_now(args: dict) -> str:
    tzname = str(args.get("timezone") or args.get("tz") or "").strip()
    tz = _tz(tzname)
    now = datetime.now(tz)
    local = datetime.now().astimezone()
    off = now.utcoffset().total_seconds() / 3600
    lines = [
        f"{now.strftime('%Y-%m-%d %H:%M:%S')}  {tzname or '本机时区'}",
        f"UTC 偏移：UTC{'+' if off >= 0 else ''}{off:g}",
        f"星期：{'一二三四五六日'[now.weekday()]}",
        f"时间戳：{int(now.timestamp())}",
    ]
    if tzname:
        lines.append(f"本机现在：{local.strftime('%Y-%m-%d %H:%M')}")
    return "\n".join(lines)


def time_convert(args: dict) -> str:
    stamp = str(args.get("time") or args.get("timestamp") or "").strip()
    src = str(args.get("from_timezone") or args.get("from_tz") or "UTC")
    dst = str(args.get("to_timezone") or args.get("to_tz") or "Asia/Shanghai")
    tz_from, tz_to = _tz(src), _tz(dst)
    dt = None
    if stamp.replace(".", "", 1).isdigit():
        dt = datetime.fromtimestamp(float(stamp), tz_from)
    else:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                    "%Y/%m/%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(stamp, fmt).replace(tzinfo=tz_from)
                break
            except ValueError:
                continue
    if dt is None:
        raise ToolError(f"看不懂的时间：{stamp}（试试 2026-11-06 15:30:00 或 unix 时间戳）")
    out = dt.astimezone(tz_to)
    return f"{stamp}（{src}） = {out.strftime('%Y-%m-%d %H:%M:%S')}（{dst}）"


# ---------------------------------------------------------------------------
# sqlite：只读查询（写操作要显式开）
# ---------------------------------------------------------------------------
_READ_ONLY = re.compile(r"^\s*(select|with|pragma|explain)\b", re.I)


class Db:
    def __init__(self, path: str, allow_write: bool = False):
        self.path = path
        self.allow_write = allow_write
        if not path:
            raise ToolError("没有指定 --db 数据库路径")
        # 文件不存在时 sqlite3.connect 会建一个空库，只读场景下这是意外行为
        import os
        if not os.path.exists(path):
            raise ToolError(f"数据库不存在：{path}")

    def conn(self) -> sqlite3.Connection:
        if self.allow_write:
            c = sqlite3.connect(self.path, timeout=10)
        else:
            # as_uri() 给出 file:///C:/... —— Windows 盘符必须走 URI 形式，
            # 否则 mode=ro 会被当成文件名的一部分
            from pathlib import Path
            uri = Path(self.path).resolve().as_uri() + "?mode=ro"
            c = sqlite3.connect(uri, uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def query(self, args: dict) -> str:
        sql = str(args.get("sql") or "").strip().rstrip(";")
        if not sql:
            raise ToolError("sql 不能为空")
        if not self.allow_write and not _READ_ONLY.match(sql):
            raise ToolError("这个库是只读的：只允许 SELECT / PRAGMA / EXPLAIN。"
                            "要写入请用 --allow-write 重新接入。")
        limit = int(args.get("limit") or 200)
        limit = max(1, min(limit, 2000))
        with self.conn() as c:
            cur = c.execute(sql)
            if cur.description:
                cols = [d[0] for d in cur.description]
                rows = cur.fetchmany(limit)
                table = ["| " + " | ".join(cols) + " |",
                         "| " + " | ".join("---" for _ in cols) + " |"]
                for r in rows:
                    table.append("| " + " | ".join(
                        "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")
                        for v in tuple(r)) + " |")
                more = ""
                if len(rows) == limit:
                    more = f"\n（只取前 {limit} 行）"
                return "\n".join(table) + more
            c.commit()
            return f"执行成功，影响 {cur.rowcount} 行"

    def list_tables(self, _args: dict) -> str:
        with self.conn() as c:
            cur = c.execute("SELECT name, type FROM sqlite_master "
                            "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
                            "ORDER BY name")
            rows = cur.fetchall()
        if not rows:
            return "这个数据库是空的（没有表）"
        lines = []
        with self.conn() as c:
            for name, kind in rows:
                try:
                    n = c.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                except Exception:               # noqa: BLE001
                    n = "?"
                lines.append(f"- {name}（{kind}，{n} 行）")
        return f"{self.path}\n" + "\n".join(lines)

    def describe(self, args: dict) -> str:
        table = str(args.get("table") or "").strip()
        if not table:
            raise ToolError("table 不能为空")
        with self.conn() as c:
            cur = c.execute(f'PRAGMA table_info("{table}")')
            rows = cur.fetchall()
            if not rows:
                raise ToolError(f"没有这张表：{table}")
            idx = c.execute(f'PRAGMA index_list("{table}")').fetchall()
        lines = [f"表 {table}："]
        for r in rows:
            pk = " 主键" if r["pk"] else ""
            nn = " NOT NULL" if r["notnull"] else ""
            dflt = f" 默认 {r['dflt_value']}" if r["dflt_value"] is not None else ""
            lines.append(f"- {r['name']} {r['type']}{pk}{nn}{dflt}")
        if idx:
            lines.append("索引：" + ", ".join(x[1] for x in idx))
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# 组装
# ---------------------------------------------------------------------------
def build(kind: str, args: argparse.Namespace) -> Server:
    if kind == "fetch":
        tools = {
            "fetch": ({
                "name": "fetch",
                "description": "抓取网页并转成干净文本（去广告/脚本，保留标题、列表、链接）",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "要抓的网址"},
                        "max_length": {"type": "integer", "default": 8000,
                                       "description": "最多返回多少字符"},
                        "raw": {"type": "boolean", "default": False,
                                "description": "true 则返回原始 HTML 而不是抽出的文本"},
                    },
                    "required": ["url"],
                },
            }, fetch_tool),
        }
        return Server("aise-fetch", tools)

    if kind == "time":
        tools = {
            "now": ({
                "name": "now",
                "description": "获取某个时区的当前时间（不传就是本机时区）",
                "inputSchema": {
                    "type": "object",
                    "properties": {"timezone": {"type": "string",
                                                "description": "IANA 时区名，如 Asia/Shanghai"}},
                },
            }, time_now),
            "convert": ({
                "name": "convert",
                "description": "把某个时区的时间换算到另一个时区",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "time": {"type": "string", "description": "时间，或 unix 时间戳"},
                        "from_timezone": {"type": "string", "default": "UTC"},
                        "to_timezone": {"type": "string", "default": "Asia/Shanghai"},
                    },
                    "required": ["time"],
                },
            }, time_convert),
        }
        return Server("aise-time", tools)

    if kind == "sqlite":
        db = Db(args.db or "", allow_write=bool(args.allow_write))
        tools = {
            "list_tables": ({
                "name": "list_tables",
                "description": "列出库里的表和视图，带行数",
                "inputSchema": {"type": "object", "properties": {}},
            }, db.list_tables),
            "describe": ({
                "name": "describe",
                "description": "看某张表的字段、类型、主键、索引",
                "inputSchema": {
                    "type": "object",
                    "properties": {"table": {"type": "string"}},
                    "required": ["table"],
                },
            }, db.describe),
            "query": ({
                "name": "query",
                "description": "执行只读 SQL（SELECT/WITH/PRAGMA/EXPLAIN），结果按表格返回",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sql": {"type": "string"},
                        "limit": {"type": "integer", "default": 200},
                    },
                    "required": ["sql"],
                },
            }, db.query),
        }
        return Server("aise-sqlite", tools)

    raise SystemExit(f"不知道要起哪个 server：{kind}（可选 fetch / time / sqlite）")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="app.mcpserver",
                                 description="AIselfagent 内置 MCP server")
    ap.add_argument("kind", choices=["fetch", "time", "sqlite"])
    ap.add_argument("--db", default="", help="sqlite 数据库路径")
    ap.add_argument("--allow-write", action="store_true", help="允许 sqlite 写操作")
    ns = ap.parse_args(argv)
    build(ns.kind, ns).serve()


if __name__ == "__main__":
    main()
