#!/usr/bin/env python3
"""brain_search.py — full-Brain FTS5 index (pure stdlib sqlite3) + search CLI.

Indexes every capsule under <brain>/sessions/ across:
  00_HANDOFF.md, 00_README.md, _manifest.json (deliverables + purposes + lineage),
  00 - Inputs/* (name, extension, size + text preview: md/txt/json/csv/py/… and .docx via zipfile),
  _context/links.md, _context/skills_used.md, and every rule in _brain/LESSONS.md.

CLI:
  brain_search.py "<query>" [--limit 5] [--type all|input|deliverable|link|skill|lesson]
  brain_search.py --lessons "<task>" [--limit 8]
  brain_search.py --build
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _core  # noqa: E402

DB_NAME = "brain_index.db"
TEXT_EXTS = {".md", ".txt", ".json", ".jsonl", ".csv", ".tsv", ".py", ".sh", ".ps1", ".cmd", ".bat",
             ".html", ".htm", ".xml", ".yaml", ".yml", ".toml", ".ini", ".log", ".sql", ".js", ".ts"}
INPUT_MAX_BYTES = 64 * 1024
DOC_MAX_CHARS = 120_000
LESSON_RE = re.compile(r"^\s*-\s*\[tag:\s*([^\]]+)\]\s*(.+?)\s*$")


def db_path(brain=None) -> pathlib.Path:
    return (brain or _core.brain_root()) / "_brain" / DB_NAME


def _read(p, limit=INPUT_MAX_BYTES) -> str:
    try:
        with open(p, "rb") as f:
            data = f.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", "ignore")


def _docx_text(p, limit=INPUT_MAX_BYTES) -> str:
    try:
        with zipfile.ZipFile(p) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return ""
    xml = re.sub(r"</w:p>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    return text[:limit]


def _input_body(p) -> str:
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    ext = p.suffix.lower()
    head = f"{p.name} | type {ext or '(none)'} | {size:,} bytes"
    if ext in TEXT_EXTS:
        return head + "\n" + _read(p)
    if ext == ".docx":
        return head + "\n" + _docx_text(p)
    return head


def _manifest_body(m: dict) -> str:
    lines = [f"project: {m.get('project')}", f"created: {m.get('created')}", f"updated: {m.get('updated')}",
             f"owner session: {m.get('root_session_id')}"]
    cf = m.get("continued_from")
    if cf:
        lines.append(f"continued from: {cf.get('project')} ({cf.get('root')}) at {cf.get('continued_at')}")
    lines.append("sections: " + ", ".join(m.get("sections") or []))
    for e in m.get("files", []):
        if not isinstance(e, dict):
            continue
        lines.append(f"{e.get('path')} | {e.get('status', 'live')} | {e.get('purpose') or ''}")
    for ev in (m.get("events") or [])[-20:]:
        lines.append(f"event {ev.get('action')} {ev.get('from')} -> {ev.get('to')} {ev.get('reason') or ''}")
    return "\n".join(lines)


def iter_docs(brain: pathlib.Path):
    sessions = brain / "sessions"
    if sessions.is_dir():
        for cap in sorted(p for p in sessions.iterdir() if p.is_dir() and (p / "_manifest.json").is_file()):
            name = cap.name
            for fname, kind in (("00_HANDOFF.md", "handoff"), ("00_README.md", "readme")):
                fp = cap / fname
                if fp.is_file():
                    yield name, fname, kind, fname, _read(fp, DOC_MAX_CHARS)
            mp = cap / "_manifest.json"
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                m = {}
            yield name, "_manifest.json", "manifest", str(m.get("project") or name), _manifest_body(m)
            idir = cap / "00 - Inputs"
            orig = {}
            for e in m.get("files", []):
                q = str(e.get("path") or "")
                if isinstance(e, dict) and q.startswith("00 - Inputs/") and e.get("original_name"):
                    orig[q.split("/", 1)[1]] = e["original_name"]
            if idir.is_dir():
                for p in sorted(idir.rglob("*")):
                    if p.is_file():
                        rel = p.relative_to(cap).as_posix()
                        body = _input_body(p)
                        was = orig.get(p.name)
                        if was and was != p.name:
                            body = f"original name before intake rename: {was}\n" + body
                        yield name, rel, "input", (f"{p.name} (was {was})" if was else p.name), body
            for fname, kind in (("links.md", "link"), ("skills_used.md", "skill")):
                fp = cap / "_context" / fname
                if fp.is_file():
                    yield name, f"_context/{fname}", kind, fname, _read(fp, DOC_MAX_CHARS)
    lessons = brain / "_brain" / "LESSONS.md"
    if lessons.is_file():
        for chunk in _read(lessons, DOC_MAX_CHARS).split("\n"):
            mm = LESSON_RE.match(chunk)
            if mm:
                yield "_brain", "_brain/LESSONS.md", "lesson", mm.group(1).strip(), mm.group(2).strip()
    mirror = brain / "_brain" / "hermes_memory" / "skills"
    if mirror.is_dir():
        for sp in sorted(mirror.rglob("SKILL.md")):
            parts = sp.relative_to(mirror).parts
            if any(p in ("__pycache__", ".git", "node_modules", ".venv") for p in parts):
                continue
            skill_name = parts[-2] if len(parts) >= 2 else sp.parent.name
            yield "_skills", sp.relative_to(brain).as_posix(), "skill", f"{skill_name} SKILL.md", \
                _read(sp, DOC_MAX_CHARS)
            refdir = sp.parent / "references"
            if refdir.is_dir():
                for rp in sorted(refdir.rglob("*.md")):
                    yield "_skills", rp.relative_to(brain).as_posix(), "skill", \
                        f"{skill_name} references/{rp.stem}", _read(rp, DOC_MAX_CHARS)


def connect(db: pathlib.Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    return conn


def build(brain: pathlib.Path | None = None, quiet: bool = True) -> dict:
    brain = pathlib.Path(brain) if brain else _core.brain_root()
    db = db_path(brain)
    tmp = db.with_name(db.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    t0 = time.time()
    conn = connect(tmp)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE docs (id INTEGER PRIMARY KEY, capsule TEXT, path TEXT, kind TEXT, title TEXT, body TEXT)")
        conn.execute(
            "CREATE VIRTUAL TABLE fts USING fts5(capsule, path, kind, title, body, "
            "content='docs', content_rowid='id', tokenize='porter unicode61')"
        )
        rows = []
        counts: dict[str, int] = {}
        for capsule, path, kind, title, body in iter_docs(brain):
            rows.append((capsule, path, kind, title, (body or "")[:DOC_MAX_CHARS]))
            counts[kind] = counts.get(kind, 0) + 1
        conn.executemany("INSERT INTO docs(capsule, path, kind, title, body) VALUES (?,?,?,?,?)", rows)
        conn.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        conn.commit()
        lessons = counts.get("lesson", 0)
        conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        conn.executemany("INSERT INTO meta(k, v) VALUES (?, ?)", [
            ("built", time.strftime("%Y-%m-%dT%H:%M:%S")),
            ("docs", str(len(rows))),
            ("lessons", str(lessons)),
        ])
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, db)
    res = {"docs": len(rows), "lessons": counts.get("lesson", 0), "by_kind": counts,
           "seconds": round(time.time() - t0, 2), "db": str(db), "bytes": db.stat().st_size}
    if not quiet:
        print(f"[brain-index] {res['docs']} docs ({res['lessons']} lessons) in {res['seconds']}s -> {db} ({res['bytes']:,} bytes)")
    return res


def _ensure(brain: pathlib.Path) -> sqlite3.Connection:
    db = db_path(brain)
    if not db.is_file():
        build(brain, quiet=True)
    return connect(db)


def _fts_query(text: str) -> str:
    tokens = [t for t in re.split(r"[^\w\u00C0-\uFFFF]+", text) if len(t) >= 2]
    if not tokens:
        return '""'
    return " AND ".join(f'"{t}"' for t in tokens[:12])


def search(query: str, limit: int = 5, kind: str = "all", brain: pathlib.Path | None = None) -> list[dict]:
    brain = brain or _core.brain_root()
    conn = _ensure(brain)
    t0 = time.perf_counter()
    kinds = None if kind in (None, "all") else [kind]
    q = _fts_query(query)
    _toks = [x for x in re.split(r"[^\wÀ-￿]+", query.lower()) if len(x) >= 2]
    like = "%" + "%".join(_toks) + "%" if _toks else "%"
    sql = ("SELECT capsule, path, kind, title, snippet(fts, 4, '<<', '>>', ' … ', 14) AS snip, "
           "bm25(fts, 1.0, 8.0, 0.0, 8.0, 1.0) AS score, "
           "CASE WHEN lower(path) LIKE ? THEN 0 ELSE 1 END AS path_hit FROM fts WHERE fts MATCH ?")
    params: list = [like, q]
    if kinds:
        sql += " AND kind = ?"
        params.append(kinds[0])
    sql += " ORDER BY path_hit, score LIMIT ?"
    params.append(limit)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows and " AND " in q:
        sql = sql.replace("ORDER BY score", "ORDER BY score")  # OR fallback below
        conn.close()
        return _search_or(query, limit, kind, brain, t0)
    out = [dict(r) for r in rows]
    conn.close()
    for r in out:
        r["query_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return out


def _search_or(query: str, limit: int, kind: str, brain: pathlib.Path, t0: float) -> list[dict]:
    conn = _ensure(brain)
    tokens = [t for t in re.split(r"[^\w\u00C0-\uFFFF]+", query) if len(t) >= 2]
    q = " OR ".join(f'"{t}"' for t in tokens[:12]) or '""'
    _toks = [x.lower() for x in tokens[:12]]
    like = "%" + "%".join(_toks) + "%" if _toks else "%"
    sql = ("SELECT capsule, path, kind, title, snippet(fts, 4, '<<', '>>', ' … ', 14) AS snip, "
           "bm25(fts, 1.0, 8.0, 0.0, 8.0, 1.0) AS score, "
           "CASE WHEN lower(path) LIKE ? THEN 0 ELSE 1 END AS path_hit FROM fts WHERE fts MATCH ?")
    params: list = [like, q]
    if kind not in (None, "all"):
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY path_hit, score LIMIT ?"
    params.append(limit)
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    out = [dict(r) for r in rows]
    for r in out:
        r["query_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return out


def search_quarantine(query: str, limit: int = 5, brain: pathlib.Path | None = None) -> list[dict]:
    """Search only the cold-storage batch manifests. Never part of the default index."""
    brain = brain or _core.brain_root()
    q = brain / "_quarantine"
    toks = [t for t in re.split(r"[^\w\u00C0-\uFFFF]+", query.lower()) if len(t) >= 2]
    if not q.is_dir() or not toks:
        return []
    rows = []
    for mp in sorted(q.glob("*/_MANIFEST.json")):
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for it in m.get("items", []):
            blob = f"{it.get('name')} {it.get('category')} {it.get('src')}".lower()
            if all(t in blob for t in toks):
                rows.append({
                    "capsule": f"_quarantine/{mp.parent.name}", "path": f"{it.get('category')}/{it.get('name')}",
                    "kind": "quarantine", "title": str(it.get("name")),
                    "snip": f"{int(it.get('files') or 0):,} files · {int(it.get('bytes') or 0)/1e6:.1f} MB · from {it.get('src')}",
                    "score": 0.0,
                })
    return rows[:limit]


def lesson_search(task: str, limit: int = 8, brain: pathlib.Path | None = None) -> list[dict]:
    return search(task, limit=limit, kind="lesson", brain=brain)


def main() -> int:
    ap = argparse.ArgumentParser(description="Full-Brain FTS5 search")
    ap.add_argument("query", nargs="?", default=None)
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--type", default="all", choices=["all", "input", "deliverable", "link", "skill", "lesson",
                                                      "handoff", "readme", "manifest"])
    ap.add_argument("--lessons", default=None, metavar="TASK")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--quarantine", action="store_true",
                    help="search cold-storage batch manifests (excluded from the default index)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.build:
        print(json.dumps(build(_core.brain_root(), quiet=False), indent=2))
        return 0

    if args.quarantine:
        if not args.query:
            ap.error("--quarantine needs a query")
        rows = search_quarantine(args.query, limit=args.limit)
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0
        print(f'quarantine query {args.query!r} — {len(rows)} hit(s)')
        for i, r in enumerate(rows, 1):
            print(f"[{i}] {r['capsule']} :: {r['path']}")
            print(f"     {r['snip']}")
        return 0 if rows else 1

    if args.lessons:
        t0 = time.perf_counter()
        rows = lesson_search(args.lessons, limit=args.limit)
        ms = (time.perf_counter() - t0) * 1000
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0
        print(f"lessons for {args.lessons!r} — {len(rows)} hit(s) in {ms:.1f} ms")
        for i, r in enumerate(rows, 1):
            print(f"[{i}] [tag: {r['title']}] {re.sub(r'<<|>>', '', r['snip'])}")
            print(f"     source: {r['path']}")
        return 0 if rows else 1

    if not args.query:
        ap.print_help()
        return 2
    t0 = time.perf_counter()
    rows = search(args.query, limit=args.limit, kind=args.type)
    ms = (time.perf_counter() - t0) * 1000
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    print(f'query {args.query!r} — {len(rows)} hit(s) in {ms:.1f} ms')
    for i, r in enumerate(rows, 1):
        print(f"[{i}] {r['capsule']} :: {r['path']}  ({r['kind']})  score={r['score']:.2f}")
        snip = re.sub(r"\s+", " ", r["snip"]).strip()[:300]
        print(f"     {snip}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
