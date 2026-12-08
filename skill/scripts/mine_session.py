#!/usr/bin/env python3
"""mine_session.py — Total Session Miner (pure stdlib, idempotent, atomic).

Mines four context buckets from Turn #1 onward, for new and old sessions alike:
  00 - Inputs/                user-shared / referenced local files, copied (never moved), deduped by MD5
  _context/links.md           http(s) URLs with turn provenance, noise filtered
  _context/skills_used.md     every skill / slash command invoked, with turn numbers
  _context/transcript.md      clean Markdown transcript rendered from _notes/vault/
and finally refreshes 00_HANDOFF.md (marker-protected; human sections untouched).

Safety: secrets are never copied, directories / drive roots / symlink loops are skipped,
free disk space is checked before any file > 500 MB, and nothing inside the capsule is re-copied.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

INPUT_DIR = "00 - Inputs"
DOWNLOADS = pathlib.Path.home() / "Downloads"
CTX_DIR = "_context"
MAX_INPUT_BYTES = 500 * 1024 * 1024          # ask the filesystem before copying anything big
DISK_HEADROOM = 512 * 1024 * 1024
FILE_EXTS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".csv", ".tsv", ".json", ".jsonl",
    ".md", ".txt", ".rtf", ".html", ".htm", ".xml", ".yaml", ".yml", ".toml", ".ini", ".log",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff",
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".apk", ".idsig", ".aar", ".jar",
    ".py", ".js", ".ts", ".tsx", ".java", ".sql", ".sh", ".ps1", ".cmd", ".bat", ".vbs",
}
SECRET_NAMES = {
    ".env", ".env.local", "config.yaml", "config.json", "auth.json", "credentials.json",
    "state.db", "state.db-wal", "state.db-shm", "accounts.json", "creds.json", ".netrc",
    "id_rsa", "id_ed25519", ".git-credentials",
}
SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
RUN_WORKSPACE_RE = re.compile(r"(-run-|^zipsrc)", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"'`\)\]\},]+")
SLASH_SKILL_RE = re.compile(r"(?:^|[\s(\[])/([a-z][a-z0-9][a-z0-9_-]{1,40})\b")
WINDOWS_PATH_RE = re.compile(
    r"(?P<p>(?:[A-Za-z]:[\\/]|/c/|~/|@file:|MEDIA:)[^\n\r\"'<>|*?]+?"
    r"\.(?:pdf|docx|doc|xlsx|xls|pptx|ppt|csv|tsv|json|jsonl|md|txt|rtf|html|htm|xml|yaml|yml|"
    r"toml|ini|log|png|jpg|jpeg|gif|webp|svg|bmp|tif|tiff|zip|7z|rar|tar|gz|tgz|apk|idsig|aar|jar|"
    r"py|js|ts|tsx|java|sql|sh|ps1|cmd|bat|vbs))",
    re.I,
)
URL_NOISE_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]",
    "schema.org", "www.w3.org", "w3.org", "ns.adobe.com", "purl.org",
    "openxmlformats.org", "schemas.microsoft.com", "schemas.openxmlformats.org",
}


# ---------------------------------------------------------------- message streams

def _clean(v) -> str:
    return str(v or "")


def state_messages(chain: list[str], min_rowid: int = 0) -> list[dict]:
    conn = _core.connect_state_ro()
    if conn is None or not chain:
        return []
    try:
        placeholders = ",".join("?" for _ in chain)
        rows = conn.execute(
            f"SELECT rowid AS _rowid, session_id, role, content, tool_name, tool_calls, timestamp, api_content "
            f"FROM messages WHERE session_id IN ({placeholders}) AND rowid > ? ORDER BY rowid ASC",
            (*chain, int(min_rowid)),
        ).fetchall()
    except Exception:
        return []
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        out.append({
            "rowid": int(d.pop("_rowid")),
            "role": _clean(d.get("role")),
            "content": _clean(d.get("content")),
            "tool": _clean(d.get("tool_name")),
            "tool_calls": d.get("tool_calls"),
            "ts": d.get("timestamp"),
            "api_content": _clean(d.get("api_content")),
        })
    return out


def vault_messages(root: pathlib.Path) -> list[dict]:
    vbase = root / "_notes" / "vault"
    if not vbase.is_dir():
        return []
    out = []
    for sdir in sorted(p for p in vbase.iterdir() if p.is_dir()):
        for vp in sorted(sdir.iterdir()):
            if not vp.is_file() or not _core.is_vault_volume_file(vp.name):
                continue
            try:
                data = _core.load_json_or_gz(vp)
            except Exception:
                continue
            for idx, msg in enumerate(data.get("messages", [])):
                out.append({
                    "volume": vp.name,
                    "index": idx,
                    "rowid": msg.get("_source_rowid"),
                    "role": _clean(msg.get("role")),
                    "content": _clean(msg.get("content")),
                    "tool": _clean(msg.get("tool_name")),
                    "tool_calls": msg.get("tool_calls"),
                })
    return out


def assign_turns(msgs: list[dict]) -> tuple[dict[int, int], int]:
    """rowid -> user-turn number (1-based); assistant/tool inherit the current turn."""
    mapping: dict[int, int] = {}
    turn = 0
    for m in msgs:
        if m["role"] == "user":
            turn += 1
        m["turn"] = turn or 1
        mapping[m["rowid"]] = m["turn"]
    return mapping, turn


def _tool_names(msg: dict) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    raw = msg.get("tool_calls")
    if not raw:
        return out
    try:
        calls = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return out
    if isinstance(calls, dict):
        calls = [calls]
    for c in calls or []:
        fn = (c or {}).get("function") if isinstance(c, dict) else None
        if not isinstance(fn, dict):
            continue
        name = _clean(fn.get("name"))
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"_raw": args[:400]}
        out.append((name, args if isinstance(args, dict) else {}))
    return out


# ---------------------------------------------------------------- 00 - Inputs

def _is_run_workspace(path: pathlib.Path) -> bool:
    """Completed run workspaces and cold storage never become capsule inputs."""
    try:
        parts = path.resolve().parts
    except OSError:
        return False
    if "_quarantine" in parts:
        return True
    return any(RUN_WORKSPACE_RE.search(part) for part in parts[-3:])


def _is_secret(path: pathlib.Path) -> bool:
    if path.name.lower() in SECRET_NAMES:
        return True
    if path.suffix.lower() in SECRET_SUFFIXES:
        return True
    low = path.name.lower()
    return low.endswith(".env") or "credential" in low or "secret" in low


def _under(path: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except Exception:
        return False


def _normalise_candidate(raw: str) -> pathlib.Path | None:
    s = raw.strip().strip("\"'`<>")
    s = s.rstrip(").,;:")
    if not s:
        return None
    s = re.sub(r"^(?:@file:|MEDIA:)", "", s).strip()
    s = s.strip("\"'`")                       # the attach marker is usually followed by a backtick
    if not s:
        return None
    if re.search(r"\\[ntr](?![A-Za-z0-9])", s):
        return None                            # JSON escape noise ("p:\n..."), not a path
    if s.startswith("/c/"):
        s = "C:/" + s[3:]
    elif s.startswith("/mnt/c/"):
        s = "C:/" + s[7:]
    if s.startswith("~"):
        return pathlib.Path(os.path.expanduser(s))
    p = pathlib.Path(s)
    if p.is_absolute():
        return p
    for base in (_core.hermes_home(), pathlib.Path.home()):
        cand = base / s
        if cand.exists():
            return cand
    return None


def extract_input_candidates(text: str) -> list[str]:
    return [m.group("p") for m in WINDOWS_PATH_RE.finditer(text or "")]


def _slugify(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", (text or "").strip()).strip("-").lower()
    s = re.sub(r"-{2,}", "-", s)
    return s[:limit].strip("-")


def _head_text(path: pathlib.Path, limit: int = 4000) -> str:
    raw = path.read_text(encoding="utf-8", errors="ignore")[:limit]
    for line in raw.splitlines():
        s = line.strip().lstrip("#").strip()
        if s and not s.startswith(("---", "```", "|", "![", "[!")):
            return s
    return ""


def _json_title(path: pathlib.Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore")[:400000])
    except ValueError:
        return ""
    def dig(o, depth=0):
        if depth > 3:
            return ""
        if isinstance(o, dict):
            for k in ("title", "name", "subject", "heading"):
                v = o.get(k)
                if isinstance(v, str) and v.strip():
                    return v
            for k in ("chat", "session", "meta", "metadata", "data", "conversation"):
                if k in o and isinstance(o[k], (dict, list)):
                    r = dig(o[k], depth + 1)
                    if r:
                        return r
        if isinstance(o, list) and o:
            return dig(o[0], depth + 1)
        return ""
    return dig(data)


def _csv_header(path: pathlib.Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            line = f.readline().strip()
    except OSError:
        return ""
    cells = [c.strip().strip('"') for c in re.split(r"[,\t;]", line)][:4]
    return " ".join(c for c in cells if c)


def _docx_title(path: pathlib.Path) -> str:
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return ""
    for m in re.finditer(r"<w:p[ >].*?</w:p>", xml, re.S):
        text = re.sub(r"<[^>]+>", "", m.group(0)).strip()
        if text:
            return text
    return ""


def _content_slug(path: pathlib.Path, limit: int = 60) -> str:
    """Readable slug from the file's own content; falls back to the original stem."""
    ext = path.suffix.lower()
    text = ""
    try:
        if ext in {".md", ".txt"}:
            text = _head_text(path)
        elif ext == ".json":
            text = _json_title(path)
        elif ext in {".csv", ".tsv"}:
            text = _csv_header(path)
        elif ext == ".docx":
            text = _docx_title(path)
    except Exception:
        text = ""
    return _slugify(text, limit) or _slugify(path.stem, limit)


def _smart_name(path: pathlib.Path) -> str:
    """<YYYYMMDD>_<content-slug>.<ext> for files sitting loose in ~/Downloads."""
    try:
        stamp = datetime.date.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d")
    except OSError:
        stamp = datetime.date.today().strftime("%Y%m%d")
    return f"{stamp}_{_content_slug(path)}{path.suffix.lower()}"


def _remove_original(path: pathlib.Path, skipped: list, raw: str) -> bool:
    try:
        path.unlink()
        return True
    except OSError as e:
        skipped.append((raw, f"copied but could not remove original: {e}"))
        return False


def collect_inputs(state_msgs: list[dict], root: pathlib.Path, max_files: int = 200,
                   smart_intake: bool = True) -> dict:
    idir = root / INPUT_DIR
    idir.mkdir(exist_ok=True)
    existing_md5: dict[str, str] = {}
    for p in idir.rglob("*"):
        if p.is_file():
            d = _core.fast_md5(p)
            if d:
                existing_md5.setdefault(d, p.name)

    seen: set[str] = set()
    copied, deduped, skipped = [], [], []
    for m in state_msgs:
        if m["role"] != "user":
            continue
        for raw in extract_input_candidates(m["content"]):
            cand = _normalise_candidate(raw)
            if cand is None:
                continue
            key = str(cand)
            if key in seen:
                continue
            seen.add(key)
            try:
                rp = cand.resolve()
                if not rp.is_file() or rp.is_symlink():
                    skipped.append((raw, "not a regular file"))
                    continue
                if _under(rp, root):
                    skipped.append((raw, "already inside the capsule"))
                    continue
                if _under(rp, _core.brain_root()):
                    skipped.append((raw, "inside the Brain"))
                    continue
                home = _core.hermes_home()
                # Inbound user content lives under attachments/ and cache/documents/
                # (Telegram/WhatsApp attachments are staged there). Everything else
                # under the Hermes home is runtime state and must stay out.
                inbound = (home / "attachments", home / "cache" / "documents")
                if _under(rp, home) and not any(_under(rp, d) for d in inbound):
                    skipped.append((raw, "Hermes runtime file (secrets/state)"))
                    continue
                if _is_run_workspace(rp):
                    skipped.append((raw, "completed run workspace / quarantine"))
                    continue
                if _is_secret(rp):
                    skipped.append((raw, "secret denylist"))
                    continue
                if rp.suffix.lower() not in FILE_EXTS:
                    skipped.append((raw, "extension not in the input set"))
                    continue
                size = rp.stat().st_size
                if size == 0:
                    skipped.append((raw, "0-byte file"))
                    continue
                if size > MAX_INPUT_BYTES:
                    free = shutil.disk_usage(root).free
                    if free < size + DISK_HEADROOM:
                        skipped.append((raw, f"{size/1e9:.2f} GB but only {free/1e9:.2f} GB free"))
                        continue
                digest = _core.fast_md5(rp)
                loose = (rp.parent == DOWNLOADS and not _under(rp, _core.brain_root()))
                if digest and digest in existing_md5:
                    removed = _remove_original(rp, skipped, raw) if (loose and smart_intake) else False
                    skipped.append((raw, f"duplicate of {existing_md5[digest]}"
                                          + (" — original removed" if removed else "")))
                    deduped.append({"name": existing_md5[digest], "from": str(rp), "bytes": size,
                                    "md5": digest, "original_name": rp.name,
                                    "original_path": str(rp), "renamed": False,
                                    "original_removed": removed})
                    continue
                if len(copied) >= max_files:
                    skipped.append((raw, f"max {max_files} inputs per run"))
                    continue
                target = rp.name
                renamed = False
                if loose and smart_intake:
                    target = _smart_name(rp)
                    renamed = target != rp.name
                dest = idir / target
                n = 2
                while dest.exists():
                    dest = idir / f"{pathlib.Path(target).stem} ({n}){pathlib.Path(target).suffix}"
                    n += 1
                shutil.copy2(rp, dest)
                if _core.fast_md5(dest) != digest:
                    dest.unlink(missing_ok=True)
                    skipped.append((raw, "copy failed MD5 parity — original kept"))
                    continue
                existing_md5[digest] = dest.name
                removed = _remove_original(rp, skipped, raw) if (loose and smart_intake) else False
                copied.append({"name": dest.name, "from": str(rp), "bytes": size, "md5": digest,
                               "original_name": rp.name, "original_path": str(rp),
                               "renamed": renamed, "original_removed": removed})
            except OSError as e:
                skipped.append((raw, f"os error: {e}"))
    return {"copied": copied, "deduped": deduped, "skipped": skipped}


# ---------------------------------------------------------------- _context

def _url_ok(url: str) -> bool:
    low = url.lower()
    if low.startswith(("data:", "javascript:", "file:")):
        return False
    host = re.sub(r"^https?://", "", low).split("/", 1)[0].split(":", 1)[0]
    return host not in URL_NOISE_HOSTS


def _label(text: str, pos: int, width: int = 70) -> str:
    start = max(0, pos - width // 2)
    snip = re.sub(r"\s+", " ", text[start:start + width]).strip()
    return snip[:width]


def render_links(state_msgs: list[dict]) -> tuple[str, int]:
    rows: list[tuple[int, str, str, str]] = []
    seen: set[str] = set()
    for m in state_msgs:
        turn = m["turn"]
        blobs: list[tuple[str, str]] = []
        if m["role"] in ("user", "assistant") and m["content"]:
            blobs.append((m["role"], m["content"]))
        for name, args in _tool_names(m):
            if name in {"web_search", "web_extract", "browser_exec", "web_fetch", "fetch"}:
                payload = " ".join(str(v) for v in args.values() if isinstance(v, str))
                if payload:
                    blobs.append((f"tool:{name}", payload))
        for label, text in blobs:
            for match in URL_RE.finditer(text):
                url = match.group(0).rstrip(".,;:!?)]}\u2019\u201d")
                if not _url_ok(url) or url in seen:
                    continue
                seen.add(url)
                rows.append((turn, label, url, _label(text, match.start())))
    rows.sort(key=lambda r: (r[0], r[2]))
    lines = [
        "# Links",
        "",
        f"<!-- count: {len(rows)} -->",
        "",
        "Every http(s) URL that appeared in a user prompt, an assistant reply, or a web/search tool call.",
        "Turn numbers are capsule-relative (Turn 1 = the capsule's first user message).",
        "",
    ]
    if not rows:
        lines.append("_(no external links in this session)_")
    for turn, label, url, ctx in rows:
        lines.append(f"- **[Turn {turn}]** <{url}> — `{label}`: {ctx}")
    return "\n".join(lines) + "\n", len(rows)


def known_skill_names() -> set[str]:
    names: set[str] = set()
    skills_dir = _core.hermes_home() / "skills"
    if skills_dir.is_dir():
        for sp in skills_dir.rglob("SKILL.md"):
            names.add(sp.parent.name)
    return names


def render_skills(state_msgs: list[dict]) -> tuple[str, int]:
    known = known_skill_names()
    usage: dict[str, set[int]] = {}
    source: dict[str, set[str]] = {}
    for m in state_msgs:
        turn = m["turn"]
        for name, args in _tool_names(m):
            if name in {"skill_view", "skill_manage"}:
                target = args.get("name") or args.get("skill")
                if isinstance(target, str) and target.strip():
                    key = target.strip().split(":")[-1]
                    usage.setdefault(key, set()).add(turn)
                    source.setdefault(key, set()).add("skill_view" if name == "skill_view" else "skill_manage")
        if m["role"] == "user" and m["content"]:
            for match in SLASH_SKILL_RE.finditer(m["content"]):
                cand = match.group(1)
                if cand in known or cand.replace("-", "") in {k.replace("-", "") for k in known}:
                    usage.setdefault(cand, set()).add(turn)
                    source.setdefault(cand, set()).add("slash")
    total = len(usage)
    lines = [
        "# Skills invoked",
        "",
        f"<!-- count: {total} -->",
        "",
        "Skills loaded or invoked in this capsule's session(s), with the turns that used them.",
        "",
        "| Skill | Turns | How |",
        "|---|---|---|",
    ]
    if not usage:
        lines.append("| _(none)_ | | |")
    for key in sorted(usage, key=lambda k: (min(usage[k]), k)):
        turns = ", ".join(str(t) for t in sorted(usage[key]))
        how = ", ".join(sorted(source.get(key, set())))
        lines.append(f"| `{key}` | {turns} | {how} |")
    return "\n".join(lines) + "\n", total


TRANSCRIPT_SKIP_ROLES = {"tool", "system"}
MAX_TURN_CHARS = 8000


def render_transcript(vault_msgs: list[dict], turn_by_rowid: dict[int, int], root: pathlib.Path) -> tuple[str, int]:
    lines = [
        f"# Transcript — {root.name}",
        "",
        "Clean rendering of `_notes/vault/` (raw tool payloads stripped, prompts and answers intact).",
        "Turn numbers are capsule-relative and match `_context/links.md` and `_context/skills_used.md`.",
        "",
    ]
    turns_seen: set[int] = set()
    current = None
    emitted = 0
    for m in vault_msgs:
        role = m["role"]
        if role in TRANSCRIPT_SKIP_ROLES:
            continue
        if role not in ("user", "assistant"):
            continue
        body = (m["content"] or "").strip()
        if not body:
            continue
        rid = m.get("rowid")
        turn = turn_by_rowid.get(rid) if rid is not None else None
        if turn is None:
            turn = (current or 1)
        current = turn
        label = "User" if role == "user" else "Assistant"
        if len(body) > MAX_TURN_CHARS:
            body = body[:MAX_TURN_CHARS] + f"\n\n… _[truncated {len(body) - MAX_TURN_CHARS:,} chars — full text in `_notes/vault/`]_"
        lines.append(f"### Turn {turn} — {label}")
        lines.append("")
        lines.append(body)
        lines.append("")
        turns_seen.add(turn)
        emitted += 1
    if not emitted:
        lines.append("_(vault is empty — run `register.py` to delta-mine the session first)_")
        lines.append("")
    return "\n".join(lines), len(turns_seen)


# ---------------------------------------------------------------- manifest

def register_artifacts(root: pathlib.Path, extra_purposes: dict[str, str] | None = None,
                       extras: dict[str, dict] | None = None) -> dict:
    mpath = root / "_manifest.json"
    if not mpath.is_file():
        return {"added": 0, "changed": 0}
    purposes = {
        "00_HANDOFF.md": "Universal handoff: goal, decisions, rules, next steps + auto status",
        "_context/links.md": "Every external link in the session, with turn provenance",
        "_context/skills_used.md": "Skills and slash commands invoked, with turn numbers",
        "_context/transcript.md": "Clean session transcript rendered from _notes/vault/",
    }
    purposes.update(extra_purposes or {})
    extras = extras or {}
    added = changed = 0
    with _core.file_lock(mpath):
        m = json.loads(mpath.read_text(encoding="utf-8"))
        known = {e["path"]: e for e in m.get("files", [])}
        now = __import__("datetime").datetime.now().isoformat(timespec="seconds")
        for dirname in (INPUT_DIR, CTX_DIR):
            d = root / dirname
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*")):
                if not p.is_file() or p.name.endswith(".lock"):
                    continue
                rel = p.relative_to(root).as_posix()
                st = p.stat()
                entry = known.get(rel)
                if entry is None:
                    new_entry = {
                        "path": rel,
                        "md5": _core.fast_md5(p),
                        "bytes": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "added": now,
                        "purpose": purposes.get(rel) or (f"User input copied from session: {p.name}" if dirname == INPUT_DIR else f"Session context: {p.name}"),
                        "status": "live",
                        "origin": "mine_session",
                    }
                    new_entry.update(extras.get(rel) or {})
                    m.setdefault("files", []).append(new_entry)
                    added += 1
                elif entry.get("bytes") != st.st_size or entry.get("mtime_ns") != st.st_mtime_ns:
                    entry["md5"] = _core.fast_md5(p)
                    entry["bytes"] = st.st_size
                    entry["mtime_ns"] = st.st_mtime_ns
                    if not entry.get("purpose"):
                        entry["purpose"] = purposes.get(rel) or f"Session context: {p.name}"
                    if rel in extras:
                        entry.update(extras[rel])
                    changed += 1
        if added or changed:
            m["files"].sort(key=lambda e: e.get("path", ""))
            m["updated"] = now
            _core.atomic_write_json(mpath, m)
            _core.rebuild_capsule_readme(str(root), m)
    return {"added": added, "changed": changed}


# ---------------------------------------------------------------- main

def owner_chain(root: pathlib.Path, session_id: str | None = None,
                include_ancestors: bool = False) -> list[str]:
    """Lineage of the capsule's OWNER session - never the current session for a foreign capsule."""
    sid = session_id
    if not sid:
        try:
            sid = json.loads((root / "_manifest.json").read_text(encoding="utf-8")).get("root_session_id")
        except (OSError, ValueError):
            sid = None
    if not sid:
        sid = os.environ.get("HERMES_SESSION_ID")
    return _core.session_lineage(sid, include_ancestors=include_ancestors)


def mine(root: pathlib.Path, session_id: str | None = None, max_inputs: int = 200,
         handoff: bool = True, smart_intake: bool = True,
         include_ancestors: bool = False) -> dict:
    chain = owner_chain(root, session_id, include_ancestors=include_ancestors)
    vmsgs = vault_messages(root)
    # All four buckets run from Turn #1 of the session, not from the vault cursor: a retro-mine
    # must recover inputs/links/skills that predate the capsule. The vault is only the transcript.
    smsgs = state_messages(chain, min_rowid=0)
    if not smsgs:
        smsgs = [dict(m) for m in vmsgs]
    turn_by_rowid, turns = assign_turns(smsgs)

    inputs = collect_inputs(smsgs, root, max_files=max_inputs, smart_intake=smart_intake)

    ctx = root / CTX_DIR
    ctx.mkdir(exist_ok=True)
    links_text, n_links = render_links(smsgs)
    skills_text, n_skills = render_skills(smsgs)
    transcript_text, n_turns = render_transcript(vmsgs, turn_by_rowid, root)

    written = []
    for name, text in (("links.md", links_text), ("skills_used.md", skills_text), ("transcript.md", transcript_text)):
        target = ctx / name
        try:
            if target.is_file() and target.read_text(encoding="utf-8") == text:
                written.append(name)
                continue          # byte-identical: leave mtime alone so the manifest stays stable
        except OSError:
            pass
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
        written.append(name)

    extras: dict[str, dict] = {}
    for c in inputs["copied"] + inputs.get("deduped", []):
        key = f"{INPUT_DIR}/{c['name']}"
        if c.get("original_name") and c["original_name"] != c["name"] and key not in extras:
            extras[key] = {
                "original_name": c["original_name"],
                "original_path": c.get("original_path"),
            }
    reg = register_artifacts(root, extras=extras)
    handoff_path = None
    if handoff:
        handoff_path = _core.refresh_handoff(root)
    return {
        "inputs_copied": inputs["copied"],
        "inputs_deduped": inputs.get("deduped", []),
        "inputs_skipped": inputs["skipped"],
        "links": n_links,
        "skills": n_skills,
        "turns": n_turns,
        "messages": len(smsgs),
        "vault_messages": len(vmsgs),
        "registered": reg,
        "handoff": str(handoff_path) if handoff_path else None,
        "context_files": written,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Total Session Miner: inputs, links, skills, transcript, handoff")
    ap.add_argument("root", nargs="?", default=None, help="capsule path (default: the bound capsule)")
    ap.add_argument("--session", default=None)
    ap.add_argument("--max-inputs", type=int, default=200)
    ap.add_argument("--no-handoff", action="store_true")
    ap.add_argument("--include-ancestors", action="store_true",
                    help="also walk parent sessions across platform reset chains (default: off)")
    ap.add_argument("--no-intake", action="store_true",
                    help="copy-only: never rename or delete the original in ~/Downloads")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    root = _core.require_run_root(args.root, args.session)
    res = mine(root, args.session, max_inputs=args.max_inputs, handoff=not args.no_handoff,
               smart_intake=not args.no_intake, include_ancestors=args.include_ancestors)
    if not args.quiet:
        print(f"mine: {res['messages']} message(s), {res['vault_messages']} vault turn(s), {res['turns']} numbered turn(s)")
        removed = sum(1 for c in res["inputs_copied"] + res.get("inputs_deduped", []) if c.get("original_removed"))
        print(f"  00 - Inputs: {len(res['inputs_copied'])} copied, {len(res.get('inputs_deduped', []))} deduped, "
              f"{len(res['inputs_skipped'])} skipped | originals cleared from Downloads: {removed}")
        for c in res["inputs_copied"][:10]:
            print(f"    + {c['name']}  ({c['bytes']:,} bytes)  <- {c['from']}")
        print(f"  _context: {res['links']} link(s), {res['skills']} skill(s), transcript written")
        print(f"  manifest: +{res['registered']['added']} new, {res['registered']['changed']} changed")
        if res["handoff"]:
            print(f"  00_HANDOFF.md: {res['handoff']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
