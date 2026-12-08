# Shared PID-safe atomic locks, lineage resolution, SQLite ?mode=ro helpers, and auto-vault sync.
from __future__ import annotations

import contextlib
import ctypes
import datetime
import gzip
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
import zipfile
from typing import Any

FAST_HASH_MAX_BYTES = 32 * 1024 * 1024
ZIP_BASED_EXTS = (".docx", ".xlsx", ".pptx", ".zip", ".aar", ".apk")


def hermes_home() -> pathlib.Path:
    if env := os.environ.get("HERMES_HOME"):
        return pathlib.Path(env).expanduser()
    if sys.platform == "win32" and (la := os.environ.get("LOCALAPPDATA")):
        win_dir = pathlib.Path(la) / "hermes"
        if win_dir.exists():
            return win_dir
    return pathlib.Path.home() / ".hermes"


def _env_file_value(key: str) -> str | None:
    p = hermes_home() / ".env"
    if not p.exists():
        return None
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'") or None
    except OSError:
        return None
    return None


def brain_root() -> pathlib.Path:
    """Hermes Brain root: $HERMES_BRAIN_ROOT -> HERMES_HOME/.env -> ~/Downloads/Hermes Agent Brain.

    Path.home() only: no username is ever hardcoded.
    """
    for cand in (os.environ.get("HERMES_BRAIN_ROOT"), _env_file_value("HERMES_BRAIN_ROOT")):
        if cand:
            return pathlib.Path(cand).expanduser()
    return pathlib.Path.home() / "Downloads" / "Hermes Agent Brain"


def sessions_root() -> pathlib.Path:
    """Default capsule base: <brain>/sessions (CAPSULE_BASE overrides)."""
    for cand in (os.environ.get("CAPSULE_BASE"), _env_file_value("CAPSULE_BASE")):
        if cand:
            return pathlib.Path(cand).expanduser()
    return brain_root() / "sessions"


def brain_map_root() -> pathlib.Path:
    return brain_root() / "_brain"


def sibling_capsule(dir_path: str | pathlib.Path) -> str | None:
    """Comparison key for a sibling folder, or None when it is not a capsule.

    Owner key = 'sid:<root_session_id>' when the manifest carries one, else
    'name:<project>' (legacy manifests predate root_session_id). audit.py compares
    its own key against this, so every sibling capsule owned by a different session
    - legacy or not - is auto-recognised as foreign without manual `foreign[]` entries.
    """
    mp = pathlib.Path(dir_path) / "_manifest.json"
    if not mp.is_file():
        return None
    try:
        m = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"name:{pathlib.Path(dir_path).name}"
    # Identity is the PROJECT, not the owner session: one session can legitimately own
    # several capsules (splits, multi-project sessions). A duplicate of the same project
    # still compares equal and is still flagged.
    return f"name:{m.get('project') or pathlib.Path(dir_path).name}"


def skill_version() -> str:
    try:
        txt = (pathlib.Path(__file__).resolve().parent.parent / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return "?"
    m = re.search(r"(?m)^version:\s*(\S+)", txt)
    return m.group(1).strip() if m else "?"


def recall_guard_chars(session_id: str | None) -> int:
    """Rendered chars of the LIVE recall_guard section, read from the real plugin file."""
    p = hermes_home() / "plugins" / "recall_guard" / "__init__.py"
    if not p.exists():
        return 0
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_recall_guard_probe", p)
        if spec is None or spec.loader is None:
            return 0
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        old = os.environ.get("HERMES_SESSION_ID")
        try:
            if session_id:
                os.environ["HERMES_SESSION_ID"] = str(session_id)
            else:
                os.environ.pop("HERMES_SESSION_ID", None)
            return len(mod._render_section(None))
        finally:
            if old is None:
                os.environ.pop("HERMES_SESSION_ID", None)
            else:
                os.environ["HERMES_SESSION_ID"] = old
    except Exception:
        return 0


_VAULT_README_RE = re.compile(r"Embedded Million Vault \(`(\d+)` volume\(s\), `(\d+)` turns")


def vault_stats_light(root: pathlib.Path | None) -> tuple[int, int]:
    """(turns, volumes) parsed from 00_README.md; falls back to counting volume files."""
    if root is None:
        return 0, 0
    root = pathlib.Path(root)
    vols = 0
    vbase = root / "_notes" / "vault"
    if vbase.is_dir():
        try:
            vols = sum(1 for p in vbase.rglob("*") if p.is_file() and is_vault_volume_file(p.name))
        except OSError:
            vols = 0
    try:
        readme = (root / "00_README.md").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        readme = ""
    m = _VAULT_README_RE.search(readme)
    if m:
        return int(m.group(2)), int(m.group(1))
    return 0, vols


def index_session_count() -> int:
    d = brain_map_root() / "capsules"
    try:
        return len([p for p in d.glob("*.md") if p.is_file()])
    except OSError:
        return 0


HANDOFF_NAME = "00_HANDOFF.md"
AUTO_BEGIN = "<!-- AUTO:BEGIN -->"
AUTO_END = "<!-- AUTO:END -->"
HANDOFF_HUMAN_SECTIONS = (
    ("## Goal", "_(one paragraph: what this capsule must produce, for whom, and what \"done\" looks like)_"),
    ("## Key Decisions", "- _(decision — and why; name the file it shaped)_"),
    ("## Mistakes & Rules", "- [tag: domain] _(rule learned the hard way, stated as an instruction)_"),
    ("## Next Steps", "- [ ] _(next concrete action)_"),
)


def _marker_count(path: pathlib.Path) -> int:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0
    m = re.search(r"<!--\s*count:\s*(\d+)\s*-->", text)
    if m:
        return int(m.group(1))
    return sum(1 for ln in text.splitlines() if ln.startswith("- "))


def context_counts(root: pathlib.Path | None) -> dict:
    """(out, in, links, skills) - deliverables, user inputs, links, skills invoked."""
    if root is None:
        return {"out": 0, "in": 0, "links": 0, "skills": 0}
    root = pathlib.Path(root)
    try:
        m = json.loads((root / "_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        m = {}
    out = ins = 0
    for e in m.get("files", []):
        if not isinstance(e, dict) or e.get("missing"):
            continue
        p = str(e.get("path") or "")
        if p.startswith("00 - Inputs/"):
            ins += 1
        elif not p.startswith("_") and e.get("status", "live") == "live":
            out += 1
    if not ins:
        d = root / "00 - Inputs"
        if d.is_dir():
            ins = sum(1 for p in d.rglob("*") if p.is_file())
    return {
        "out": out,
        "in": ins,
        "links": _marker_count(root / "_context" / "links.md"),
        "skills": _marker_count(root / "_context" / "skills_used.md"),
    }


def agent_root_files(root: pathlib.Path) -> tuple[list[str], list[str], int]:
    """(deliverables, inputs, vault_turns) for the handoff auto block."""
    try:
        m = json.loads((root / "_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        m = {}
    delivers = [
        str(e["path"])
        for e in m.get("files", [])
        if isinstance(e, dict) and not e.get("missing") and e.get("status", "live") == "live"
        and not str(e.get("path", "")).startswith(("_", "00 - Inputs/"))
    ]
    idir = root / "00 - Inputs"
    inputs = sorted(p.name for p in idir.iterdir() if p.is_file()) if idir.is_dir() else []
    return sorted(delivers), inputs, vault_stats_light(root)[0]


def render_handoff_auto(root: pathlib.Path, m: dict | None = None) -> str:
    if m is None:
        try:
            m = json.loads((root / "_manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            m = {}
    c = context_counts(root)
    turns, vols = vault_stats_light(root)
    purposes = {str(e.get("path")): (e.get("purpose") or "") for e in m.get("files", []) if isinstance(e, dict)}
    delivers, inputs, _ = agent_root_files(root)
    lines = [
        AUTO_BEGIN,
        "## Auto Status",
        "",
        "_Regenerated by `brain_sync`/`mine_session` on every sync — edit human sections only._",
        "",
        f"- Project: **{m.get('project') or root.name}** | created {(m.get('created') or '')[:10]} | updated {(m.get('updated') or '')[:10]}",
        f"- Capsule: `{root.as_posix()}` | owner session: `{m.get('root_session_id') or '(legacy)'}`",
        f"- Counts: {c['out']} deliverable(s) · {c['in']} input(s) · {c['links']} link(s) · {c['skills']} skill(s) · {turns} vault turn(s) in {vols} volume(s)",
        "",
        "### Active Deliverables",
        "",
    ]
    for rel in delivers[:15]:
        lines.append(f"- `{rel}` — {purposes.get(rel) or '(no purpose yet)'}")
    if len(delivers) > 15:
        lines.append(f"- … {len(delivers) - 15} more in `_manifest.json`")
    if not delivers:
        lines.append("- _(none yet)_")
    orig = {}
    for e in m.get("files", []):
        q = str(e.get("path") or "")
        if q.startswith("00 - Inputs/") and isinstance(e, dict) and e.get("original_name"):
            orig[q.split("/", 1)[1]] = e["original_name"]
    lines += ["", f"### 00 - Inputs/ ({len(inputs)})", ""]
    for name in inputs[:15]:
        was = orig.get(name)
        lines.append(f"- `{name}`" + (f"  _(was `{was}`, renamed on intake)_" if was and was != name else ""))
    if len(inputs) > 15:
        lines.append(f"- … {len(inputs) - 15} more")
    if not inputs:
        lines.append("- _(none — user-shared files land here automatically)_")
    lines += [
        "",
        "### _context/",
        "",
        f"- `_context/links.md` — {c['links']} link(s) with turn provenance",
        f"- `_context/skills_used.md` — {c['skills']} skill(s) invoked",
        f"- `_context/transcript.md` — clean transcript of {turns} vault turn(s)",
        "",
        AUTO_END,
    ]
    return "\n".join(lines)


def refresh_handoff(root_path: str | pathlib.Path, m: dict | None = None, write: bool = True) -> pathlib.Path:
    """Create or refresh 00_HANDOFF.md, preserving every human-authored section verbatim."""
    root = pathlib.Path(root_path)
    target = root / HANDOFF_NAME
    block = render_handoff_auto(root, m)
    try:
        existing = target.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    if not existing.strip():
        project = (m or {}).get("project") or root.name
        out = [f"# 00_HANDOFF — {project}", "", block, ""]
        for title, placeholder in HANDOFF_HUMAN_SECTIONS:
            out += [title, "", placeholder, ""]
        text = "\n".join(out)
    elif AUTO_BEGIN in existing and AUTO_END in existing:
        before, rest = existing.split(AUTO_BEGIN, 1)
        _, after = rest.split(AUTO_END, 1)
        text = before + block + after
    else:
        lines = existing.splitlines()
        idx = next((i for i, ln in enumerate(lines) if ln.startswith("## ")), None)
        if idx is None:
            idx = next((i for i, ln in enumerate(lines) if ln.startswith("# ")), -1) + 1
        text = "\n".join(lines[:idx] + ["", block, ""] + lines[idx:])
    if write and text != existing:
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        os.replace(tmp, target)
    return target


def slugify(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(text).lower())) or "capsule"


def resolve_capsule_ref(ref: str) -> pathlib.Path | None:
    """Resolve a capsule by absolute path, folder name, or slug (for --continue-from)."""
    raw = str(ref).strip().strip('"').strip("'")
    if not raw:
        return None
    p = pathlib.Path(raw).expanduser()
    if p.is_dir() and (p / "_manifest.json").is_file():
        return p
    base = sessions_root()
    if not base.is_dir():
        return None
    cand = base / raw
    if (cand / "_manifest.json").is_file():
        return cand
    slug = slugify(raw)
    for c in sorted(base.iterdir()):
        if c.is_dir() and (c / "_manifest.json").is_file():
            if c.name.lower() == raw.lower() or slugify(c.name) == slug:
                return c
    return None


def reflect_state() -> dict:
    """Last reflection metadata written by reflect.py ({} when never run)."""
    p = brain_map_root() / "reflect_state.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def index_counts() -> dict:
    """(docs, lessons) from the FTS5 index metadata; zeros when the index is absent."""
    db = brain_map_root() / "brain_index.db"
    if not db.is_file():
        return {"docs": 0, "lessons": 0}
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=0.5)
        try:
            rows = dict(conn.execute("SELECT k, v FROM meta").fetchall())
        finally:
            conn.close()
        return {"docs": int(rows.get("docs", 0)), "lessons": int(rows.get("lessons", 0))}
    except Exception:
        return {"docs": 0, "lessons": 0}


def top_lessons(task: str, limit: int = 3) -> list[dict]:
    """Best-matching `[tag: …]` rules for a project topic, straight from the FTS index."""
    db = brain_map_root() / "brain_index.db"
    if not db.is_file() or not (task or "").strip():
        return []
    toks = [t for t in re.split(r"[^\w]+", task.lower()) if len(t) >= 3]
    if not toks:
        return []
    q = " OR ".join(f'"{t}"' for t in toks[:8])
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=0.5)
        try:
            rows = conn.execute(
                "SELECT title, body FROM fts WHERE fts MATCH ? AND kind = 'lesson' "
                "ORDER BY bm25(fts, 1.0, 8.0, 0.0, 8.0, 1.0) LIMIT ?",
                (q, limit),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [{"tag": r[0], "rule": r[1]} for r in rows]


def print_badge(root_path: str | pathlib.Path | None = None, vsum: dict | None = None) -> None:
    """One-line live status badge shared by new_run.py / register.py / audit.py."""
    target: pathlib.Path | None = None
    try:
        entry = resolve_bound_entry()
        if entry and entry.get("state") == "bound" and entry.get("root"):
            target = pathlib.Path(entry["root"])
    except Exception:
        target = None
    if target is None and root_path is not None:
        target = pathlib.Path(root_path)
    name = "unbound"
    if target is not None and (target / "_manifest.json").exists():
        try:
            m = json.loads((target / "_manifest.json").read_text(encoding="utf-8"))
            name = str(m.get("project") or target.name)
        except Exception:
            name = target.name
    else:
        target = None
    c = context_counts(target)
    if vsum is not None:
        turns, vols = int(vsum.get("messages", 0)), int(vsum.get("volumes", 0))
    else:
        turns, vols = vault_stats_light(target)
    guard = recall_guard_chars(os.environ.get("HERMES_SESSION_ID"))
    ver = skill_version()
    tag = ver if ver and ver != "?" else "5"
    idx = index_counts()
    print(
        f"[Brain v{tag} | Capsule: {name} ({c['out']} out, {c['in']} in, {c['links']} links, {c['skills']} skills) "
        f"| Vault: {turns} turns ({vols} vols) "
        f"| Index: {index_session_count()} sessions / {idx['docs']:,} docs / {idx['lessons']} lessons "
        f"(reflected {(reflect_state().get('last_reflected') or 'never')[:10]}) "
        f"| Guard: {'ON' if guard else 'OFF'} ({guard}/4000)]"
    )


def connect_state_ro() -> sqlite3.Connection | None:
    db_path = hermes_home() / "state.db"
    if not db_path.exists():
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


class SessionIdRequired(RuntimeError):
    """No session id is available. Fail closed: guessing binds the wrong capsule."""


MESSAGING_SOURCES = {"telegram", "whatsapp", "discord", "slack", "signal"}


def _runs_map() -> dict:
    try:
        return json.loads(active_runs_path().read_text(encoding="utf-8")).get("runs", {})
    except Exception:
        return {}


def session_lineage(session_id: str | None = None, include_ancestors: bool = False,
                    max_depth: int = 8) -> list[str]:
    """Lineage of the logical session, oldest first.

    A parent edge is followed ONLY when it is a true same-session continuation:
      * subagent -> its delegating parent (one explicit hop);
      * desktop/local -> parent only when the child did NOT end in `session_reset`,
        the platform and chat match, and neither side is bound to a different capsule.
    Messaging sessions (Telegram/WhatsApp/...) are never walked by default: the gateway
    chains every `/new` reset into the same DM history, so walking it folds unrelated
    conversations into one capsule. Pass include_ancestors=True to opt in.

    Raises SessionIdRequired when no id is available - the old "newest row in state.db"
    fallback silently bound whatever session happened to be last.
    """
    sid = session_id or os.environ.get("HERMES_SESSION_ID")
    if not sid:
        raise SessionIdRequired(
            "no session id: set HERMES_SESSION_ID or pass --session/--session-id "
            "(refusing to guess the newest state.db row)"
        )
    sid = str(sid)
    conn = connect_state_ro()
    if conn is None:
        return [sid]
    try:
        with contextlib.closing(conn):
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
            if "parent_session_id" not in cols:
                return [sid]
            runs = _runs_map()
            chain, cur, seen = [sid], sid, {sid}
            while len(chain) < max_depth:
                row = conn.execute(
                    "SELECT parent_session_id, source, chat_id, end_reason FROM sessions WHERE id = ?", (cur,)
                ).fetchone()
                if not row:
                    break
                parent = str(row["parent_session_id"]) if row["parent_session_id"] else None
                if not parent or parent in seen:
                    break
                if not include_ancestors:
                    src = str(row["source"] or "")
                    if src == "subagent":
                        pass
                    elif src in MESSAGING_SOURCES:
                        break
                    else:
                        if str(row["end_reason"] or "") == "session_reset":
                            break
                        prow = conn.execute(
                            "SELECT source, chat_id FROM sessions WHERE id = ?", (parent,)
                        ).fetchone()
                        if prow is not None:
                            if str(prow["source"] or "") != src:
                                break
                            pc, cc = prow["chat_id"], row["chat_id"]
                            if pc and cc and str(pc) != str(cc):
                                break
                        ce, pe = runs.get(cur) or {}, runs.get(parent) or {}
                        if ce and pe and ce.get("root") != pe.get("root"):
                            break
                chain.append(parent)
                seen.add(parent)
                cur = parent
            chain.reverse()
            return chain
    except SessionIdRequired:
        raise
    except Exception:
        return [sid]


def _parse_ts(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if val < 1e12 else float(val) / 1000.0
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def session_started_ts(chain: list[str]) -> float | None:
    conn = connect_state_ro()
    if conn is None or not chain:
        return None
    try:
        with conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}
            ts_cols = [c for c in ("started_at", "created_at", "updated_at") if c in cols]
            first_sid = next(iter(chain))
            if ts_cols:
                row = conn.execute(f"SELECT {', '.join(ts_cols)} FROM sessions WHERE id = ?", (first_sid,)).fetchone()
                if row:
                    for c in ts_cols:
                        ts = _parse_ts(row[c])
                        if ts is not None:
                            return ts
            mcols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
            mts = [c for c in ("timestamp", "created_at") if c in mcols]
            if mts:
                first_col = next(iter(mts))
                placeholders = ",".join("?" for _ in chain)
                row = conn.execute(
                    f"SELECT {first_col} FROM messages WHERE session_id IN ({placeholders}) ORDER BY rowid ASC LIMIT 1",
                    (*chain,),
                ).fetchone()
                if row:
                    return _parse_ts(row[first_col])
    except Exception:
        pass
    return None


def session_written_basenames(chain: list[str]) -> set[str]:
    conn = connect_state_ro()
    if conn is None or not chain:
        return set()
    found: set[str] = set()
    token_re = re.compile(r"([A-Za-z0-9][A-Za-z0-9._\-() ]{0,120}\.(?:docx|xlsx|pptx|pdf|csv|png|jpg|jpeg|json|md|txt|zip|py|yaml|yml|xml|apk|aar|7z|gz))")
    try:
        with conn:
            placeholders = ",".join("?" for _ in chain)
            rows = conn.execute(
                f"SELECT role, content, tool_calls FROM messages WHERE session_id IN ({placeholders})",
                (*chain,),
            ).fetchall()
            read_only_tools = {"read_file", "search_files", "session_search", "grep", "rg", "find", "ls"}
            for r in rows:
                # tool_calls: keep only write-ish calls (a read_file mention is not authorship)
                calls_text = ""
                if r["tool_calls"]:
                    raw_calls = r["tool_calls"]
                    try:
                        parsed = json.loads(raw_calls) if isinstance(raw_calls, str) else raw_calls
                        items = parsed if isinstance(parsed, list) else [parsed]
                        keep = []
                        for c in items:
                            if not isinstance(c, dict):
                                continue
                            fn = c.get("function") if isinstance(c.get("function"), dict) else {}
                            name = str(fn.get("name") or c.get("name") or "")
                            if name in read_only_tools:
                                continue
                            keep.append(c)
                        if keep:
                            calls_text = json.dumps(keep, ensure_ascii=False, default=str)
                    except Exception:
                        calls_text = raw_calls if isinstance(raw_calls, str) else ""
                content_text = r["content"] if r["role"] == "assistant" else None
                for field in (calls_text, content_text):
                    if not field:
                        continue
                    for match in token_re.findall(field):
                        found.add(os.path.basename(match.strip()))
    except Exception:
        pass
    return found


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259
                return True
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return True
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


if sys.platform == "win32":
    import msvcrt

    def _lock_fd(fd) -> None:
        deadline = time.monotonic() + 15.0
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out acquiring kernel lock")
                time.sleep(0.04)

    def _unlock_fd(fd) -> None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _lock_fd(fd) -> None:
        deadline = time.monotonic() + 15.0
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out acquiring kernel lock")
                time.sleep(0.04)

    def _unlock_fd(fd) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


@contextlib.contextmanager
def file_lock(target: pathlib.Path, timeout: float = 10.0):
    # Kernel-locked persistent lockfile: never unlinked while held (no NTFS unlink race),
    # auto-released by the OS if the owner dies. timeout is advisory: the kernel lock
    # waits up to its own bound, then this layer raises.
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        _lock_fd(fd)
        try:
            yield
        finally:
            _unlock_fd(fd)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def atomic_write_json(target: pathlib.Path, data: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    raw = json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def atomic_write_gzip_json(target: pathlib.Path, data: Any) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp")
    raw = json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8")
    try:
        with open(tmp, "wb") as raw_f:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0) as gz:
                gz.write(raw)
            raw_f.flush()
            os.fsync(raw_f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_json_or_gz(path: pathlib.Path) -> dict:
    if path.name.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    return json.loads(path.read_text(encoding="utf-8"))


def is_vault_volume_file(name: str) -> bool:
    if name in ("aliases.json", "cursor.json", "active.json") or name.startswith(".") or name.endswith(".lock"):
        return False
    return name.endswith(".json") or name.endswith(".json.gz")


def active_runs_path() -> pathlib.Path:
    return hermes_home() / "ai_memory_vault" / "active_runs.json"


def resolve_bound_entry(session_id: str | None = None, chain: list[str] | None = None) -> dict | None:
    reg_path = active_runs_path()
    if not reg_path.exists():
        return None
    try:
        runs = json.loads(reg_path.read_text(encoding="utf-8")).get("runs", {})
    except Exception:
        return None
    lineage = chain if chain is not None else session_lineage(session_id)
    for sid in reversed(lineage):
        if str(sid) in runs:
            return runs[str(sid)]
    return None


def record_active_run(
    session_id: str,
    state: str,
    base: str,
    root: str | None = None,
    project: str | None = None,
    lineage: list[str] | None = None,
) -> dict:
    """Stamp the ONE requesting session id.

    Writing the same entry under every ancestor is what retro-bound whole Telegram DM
    histories to one capsule. Children resolve a parent's binding by walking the lineage,
    so a single key is enough - and the only safe thing to write.
    """
    reg_path = active_runs_path()
    root_sid = str(session_id)
    now_iso = datetime.datetime.now().isoformat(timespec="seconds")
    with file_lock(reg_path):
        reg = json.loads(reg_path.read_text(encoding="utf-8")) if reg_path.exists() else {"runs": {}}
        runs = reg.setdefault("runs", {})
        prev = runs.get(root_sid, {})
        entry = {
            "state": state,
            "root_session_id": root_sid,
            "lineage": [str(x) for x in (lineage or [root_sid])],
            "base": base,
            "root": root,
            "vault_root": os.path.join(root, "_notes", "vault") if root else None,
            "project": project,
            "armed_at": prev.get("armed_at") or now_iso,
            "updated_at": now_iso,
        }
        runs[root_sid] = entry
        atomic_write_json(reg_path, reg)
    return entry


def require_run_root(cli_root: str | None = None, session_id: str | None = None) -> pathlib.Path:
    if cli_root:
        p = pathlib.Path(cli_root).expanduser().resolve()
        if (p / "_manifest.json").exists():
            return p
        sys.exit(f"error: no _manifest.json at {p} - run new_run.py first")
    try:
        entry = resolve_bound_entry(session_id)
    except SessionIdRequired as e:
        sys.exit(f"error: {e}")
    if entry and entry.get("state") == "bound" and entry.get("root"):
        p = pathlib.Path(entry["root"]).resolve()
        if (p / "_manifest.json").exists():
            return p
    if entry and entry.get("state") == "armed":
        sys.exit(
            f"error: session is ARMED at base {entry.get('base')!r} - "
            'run `new_run.py "BASE" "PROJECT YYYYMMDD" --adopt` before writing Deliverable #1'
        )
    sys.exit("error: no bound run folder for this session - pass ROOT or run `new_run.py` first")


def fast_md5(path: str | pathlib.Path, max_bytes: int | None = None) -> str | None:
    size = os.path.getsize(path)
    if max_bytes is not None and size > max_bytes:
        return None
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_sid_slug(sid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(sid))


def default_vault_purpose(rel: str, name: str) -> str:
    if not rel.startswith("_notes/vault/"):
        return ""
    if name == "active.json":
        return "Session vault activation & lineage marker"
    if name == "cursor.json":
        return "Incremental SQLite rowid cursor for vault mining"
    if name == "aliases.json":
        return "Renamed or compacted volume alias map"
    if name.endswith(".json.gz"):
        return "Sealed gzip-compressed 1M-token session transcript volume"
    return "Verbatim 1M-token session transcript volume"


def verify_deliverable_integrity(full_path: str) -> str | None:
    try:
        sz = os.path.getsize(full_path)
    except OSError as e:
        return f"unreadable: {e}"
    low = full_path.lower()
    if sz == 0:
        return "0-byte empty file"
    if low.endswith(ZIP_BASED_EXTS):
        if not zipfile.is_zipfile(full_path):
            return "corrupt ZIP/Office container"
    elif low.endswith(".json"):
        try:
            with open(full_path, "r", encoding="utf-8") as f:
                json.load(f)
        except Exception as e:
            return f"invalid JSON ({e})"
    elif low.endswith(".json.gz"):
        try:
            with gzip.open(full_path, "rt", encoding="utf-8") as f:
                json.load(f)
        except Exception as e:
            return f"invalid gzip JSON ({e})"
    return None


def summarize_embedded_vault(run_root: pathlib.Path) -> dict:
    vbase = run_root / "_notes" / "vault"
    summary = {"enabled": vbase.exists(), "volumes": 0, "messages": 0, "tokens": 0, "items": []}
    if not vbase.exists():
        return summary
    for sdir in sorted(p for p in vbase.iterdir() if p.is_dir()):
        for vp in sorted(sdir.iterdir()):
            if not vp.is_file() or not is_vault_volume_file(vp.name):
                continue
            try:
                data = load_json_or_gz(vp)
                msgs = int(data.get("message_count", 0))
                toks = int(data.get("token_count", 0))
                summary["volumes"] += 1
                summary["messages"] += msgs
                summary["tokens"] += toks
                summary["items"].append({
                    "rel": vp.relative_to(run_root).as_posix(),
                    "file": vp.name,
                    "topic": data.get("topic", ""),
                    "messages": msgs,
                    "tokens": toks,
                    "sealed": bool(data.get("sealed_at_1m", False)),
                })
            except Exception:
                continue
    return summary


def rebuild_capsule_readme(root: str, m: dict) -> None:
    root_p = pathlib.Path(root)
    vsum = summarize_embedded_vault(root_p)
    lines = [
        f"# {m['project']}",
        "",
        "Sovereign Session Capsule: every deliverable, move, and 1M-token verbatim session volume",
        "lives inside this folder and is tracked atomically in `_manifest.json`.",
        "",
        "## Where everything lives",
        "",
        "| Folder | Files | Holds |",
        "|---|---|---|",
    ]
    counts: dict[str, int] = {}
    for e in m.get("files", []):
        top_folder, *_ = e["path"].split("/")
        counts[top_folder] = counts.get(top_folder, 0) + 1
    for folder in m.get("sections", []) + ["00 - Inputs", "_context", "_source", "_superseded", "_notes"]:
        if (root_p / folder).is_dir():
            holds = ""
            if folder == "_notes":
                holds = "includes `_notes/vault/` verbatim session transcripts"
            elif folder == "00 - Inputs":
                holds = "user-shared files, copied and deduped by `mine_session.py`"
            elif folder == "_context":
                holds = "links, skills used, clean transcript (tool-owned)"
            lines.append(f"| `{folder}/` | {counts.get(folder, 0)} | {holds} |")
    if (root_p / "_workspace").is_dir():
        builds = sum(len(f) for _, _, f in os.walk(root_p / "_workspace"))
        lines.append(f"| `_workspace/` | {builds} | scratch build tree — not deliverables, not indexed |")

    if vsum["volumes"] > 0:
        lines += [
            "",
            f"## Embedded Million Vault (`{vsum['volumes']}` volume(s), `{vsum['messages']}` turns, `{vsum['tokens']:,}` est. tokens)",
            "",
            "| Volume | Topic | Turns | Est. Tokens | State |",
            "|---|---|---|---|---|",
        ]
        for it in vsum["items"]:
            st = "sealed" if it["sealed"] else "active"
            lines.append(f"| `{it['file']}` | `{it['topic']}` | {it['messages']} | {it['tokens']:,} | {st} |")

    lines += ["", "## Every tracked file", "", "| File | Purpose | Provenance (`vault_ref`) | Status |", "|---|---|---|---|"]
    for e in sorted(m.get("files", []), key=lambda x: x["path"]):
        vref = f"`{e['vault_ref']}`" if e.get("vault_ref") else ""
        lines.append(f"| `{e['path']}` | {e.get('purpose') or ''} | {vref} | {e.get('status', 'live')} |")

    if m.get("events"):
        lines += ["", "## Recent capsule events", ""]
        for ev in m["events"][-15:]:
            reason = f" ({ev['reason']})" if ev.get("reason") else ""
            lines.append(f"- {ev['ts'][:19]} — **{ev['action']}**: `{ev.get('from', '')}` -> `{ev.get('to', '')}`{reason}")

    rpath = root_p / "00_README.md"
    tmp = rpath.with_name(f".00_README.md.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, rpath)


def auto_delta_mine_into_capsule(run_root: pathlib.Path, session_id: str | None = None) -> dict | None:
    mpath = run_root / "_manifest.json"
    if not mpath.exists() or connect_state_ro() is None:
        return None
    try:
        m = json.loads(mpath.read_text(encoding="utf-8"))
        chain = session_lineage(session_id)
        manifest_sid = m.get("root_session_id")
        if manifest_sid and str(manifest_sid) not in {str(x) for x in chain}:
            return None
        vbase = run_root / "_notes" / "vault"
        if not vbase.exists():
            return None
        import vault_tool

        target_dir = vbase / safe_sid_slug(manifest_sid or next(iter(chain)))
        return vault_tool.mine_into_directory(target_dir, chain, run_root=run_root, sync_manifest=False)
    except Exception:
        return None
