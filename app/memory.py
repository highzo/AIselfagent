"""SQLite-backed memory: sessions, messages, notes, events."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  title TEXT,
  provider TEXT,
  model TEXT,
  created REAL,
  updated REAL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT,
  role TEXT,
  content TEXT,
  meta TEXT,
  created REAL
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT,
  value TEXT,
  tags TEXT,
  created REAL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT,
  payload TEXT,
  created REAL
);
CREATE TABLE IF NOT EXISTS groups (
  id TEXT PRIMARY KEY,
  name TEXT,
  topic TEXT,
  members TEXT,
  created REAL,
  updated REAL
);
CREATE INDEX IF NOT EXISTS idx_msg_session ON messages(session_id);
CREATE INDEX IF NOT EXISTS idx_notes_key ON notes(key);
"""

# 老库升级：sessions 后来多了「备注名」和「任务场景」两列。
# 用 ALTER 而不是重建表 —— 用户的历史对话一条都不能丢。
_EXTRA_COLUMNS = {
    "sessions": [("alias", "TEXT"), ("scene", "TEXT"), ("pinned", "INTEGER DEFAULT 0")],
}


def _ensure_columns(conn: sqlite3.Connection) -> None:
    for table, cols in _EXTRA_COLUMNS.items():
        try:
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.Error:
            continue
        for name, ctype in cols:
            if name not in have:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ctype}")
                except sqlite3.Error:
                    pass


@contextmanager
def _conn():
    conn = sqlite3.connect(config.DB_FILE, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SCHEMA)
        _ensure_columns(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> float:
    return time.time()


def create_session(title: str = "新对话", provider: str = "", model: str = "",
                   scene: str = "") -> dict:
    sid = uuid.uuid4().hex[:16]
    with _conn() as c:
        c.execute("INSERT INTO sessions(id,title,provider,model,created,updated,scene) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (sid, title, provider, model, _now(), _now(), scene))
    return {"id": sid, "title": title, "provider": provider, "model": model,
            "scene": scene, "alias": None, "created": _now(), "updated": _now()}


def list_sessions(limit: int = 200) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM sessions ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_session(sid: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    return dict(row) if row else None


def rename_session(sid: str, title: str) -> None:
    with _conn() as c:
        c.execute("UPDATE sessions SET title=?, updated=? WHERE id=?", (title, _now(), sid))


def set_session_meta(sid: str, alias: str | None = None, scene: str | None = None,
                     pinned: int | None = None) -> None:
    """备注名和场景是两件事：title 是自动起的，alias 是用户自己写的。
    界面上优先显示 alias，但搜索两边都认。"""
    sets, args = [], []
    if alias is not None:
        sets.append("alias=?")
        args.append(alias.strip()[:60])
    if scene is not None:
        sets.append("scene=?")
        args.append(scene.strip() or None)
    if pinned is not None:
        sets.append("pinned=?")
        args.append(1 if pinned else 0)
    if not sets:
        return
    with _conn() as c:
        c.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id=?", (*args, sid))


# --------------------------------------------------------------------- groups
def create_group(name: str, topic: str, members: list[dict]) -> dict:
    gid = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute("INSERT INTO groups(id,name,topic,members,created,updated) VALUES(?,?,?,?,?,?)",
                  (gid, name, topic, json.dumps(members, ensure_ascii=False), _now(), _now()))
    return {"id": gid, "name": name, "topic": topic, "members": members,
            "created": _now(), "updated": _now()}


def _group_row(row) -> dict:
    d = dict(row)
    try:
        d["members"] = json.loads(d.get("members") or "[]")
    except Exception:
        d["members"] = []
    return d


def list_groups() -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM groups ORDER BY updated DESC LIMIT 100").fetchall()
    return [_group_row(r) for r in rows]


def get_group(gid: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
    return _group_row(row) if row else None


def update_group(gid: str, **patch) -> dict | None:
    fields, args = [], []
    for k in ("name", "topic"):
        if patch.get(k) is not None:
            fields.append(f"{k}=?")
            args.append(str(patch[k])[:120])
    if patch.get("members") is not None:
        fields.append("members=?")
        args.append(json.dumps(patch["members"], ensure_ascii=False))
    if not fields:
        return get_group(gid)
    fields.append("updated=?")
    args.append(_now())
    with _conn() as c:
        c.execute(f"UPDATE groups SET {', '.join(fields)} WHERE id=?", (*args, gid))
    return get_group(gid)


def delete_group(gid: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM messages WHERE session_id=?", (f"g:{gid}",))
        c.execute("DELETE FROM groups WHERE id=?", (gid,))


def delete_session(sid: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))


def touch_session(sid: str, provider: str | None = None, model: str | None = None) -> None:
    with _conn() as c:
        if provider and model:
            c.execute("UPDATE sessions SET updated=?, provider=?, model=? WHERE id=?",
                      (_now(), provider, model, sid))
        else:
            c.execute("UPDATE sessions SET updated=? WHERE id=?", (_now(), sid))


def add_message(sid: str, role: str, content: str, meta: dict | None = None) -> dict:
    meta_json = json.dumps(meta or {}, ensure_ascii=False)
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO messages(session_id,role,content,meta,created) VALUES(?,?,?,?,?)",
            (sid, role, content, meta_json, _now()),
        )
        mid = cur.lastrowid
        c.execute("UPDATE sessions SET updated=? WHERE id=?", (_now(), sid))
    return {"id": mid, "session_id": sid, "role": role, "content": content,
            "meta": meta or {}, "created": _now()}


def get_messages(sid: str, limit: int = 400) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id ASC LIMIT ?", (sid, limit)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.get("meta") or "{}")
        except Exception:
            d["meta"] = {}
        out.append(d)
    return out


def add_note(key: str, value: str, tags: str = "") -> dict:
    with _conn() as c:
        cur = c.execute("INSERT INTO notes(key,value,tags,created) VALUES(?,?,?,?)",
                        (key, value, tags, _now()))
        nid = cur.lastrowid
    return {"id": nid, "key": key, "value": value, "tags": tags, "created": _now()}


def search_notes(query: str = "", limit: int = 50) -> list[dict]:
    with _conn() as c:
        if query:
            like = f"%{query}%"
            rows = c.execute(
                "SELECT * FROM notes WHERE key LIKE ? OR value LIKE ? OR tags LIKE ? ORDER BY id DESC LIMIT ?",
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def search_messages(query: str, limit: int = 40) -> list[dict]:
    like = f"%{query}%"
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM messages WHERE content LIKE ? ORDER BY id DESC LIMIT ?",
            (like, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_note(nid: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM notes WHERE id=?", (nid,))


def log_event(type_: str, payload: dict[str, Any]) -> None:
    with _conn() as c:
        c.execute("INSERT INTO events(type,payload,created) VALUES(?,?,?)",
                  (type_, json.dumps(payload, ensure_ascii=False), _now()))


def stats() -> dict:
    with _conn() as c:
        sessions = c.execute("SELECT COUNT(*) n FROM sessions").fetchone()["n"]
        messages = c.execute("SELECT COUNT(*) n FROM messages").fetchone()["n"]
        notes = c.execute("SELECT COUNT(*) n FROM notes").fetchone()["n"]
        events = c.execute("SELECT COUNT(*) n FROM events").fetchone()["n"]
    return {"sessions": sessions, "messages": messages, "notes": notes, "events": events}


def export_pairs() -> list[dict]:
    """Build instruction/response pairs from conversation history for training."""
    pairs: list[dict] = []
    with _conn() as c:
        sids = [r["id"] for r in c.execute("SELECT id FROM sessions").fetchall()]
    for sid in sids:
        msgs = get_messages(sid, limit=2000)
        last_user = None
        for m in msgs:
            if m["role"] == "user":
                last_user = m["content"]
            elif m["role"] == "assistant" and last_user and m["content"].strip():
                pairs.append({"instruction": last_user, "output": m["content"],
                              "session": sid, "created": m["created"]})
                last_user = None
    return pairs
