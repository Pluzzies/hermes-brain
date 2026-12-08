#!/usr/bin/env python3
# Embedded Million Vault Engine (v4.0.0): auto-routed 1M volumes, FTS5 Porter recall, .json.gz sealing & status.
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

BUCKET_LIMIT = 1_000_000
GENERIC_OPENERS = {
    "here", "analyse", "analyze", "ok", "okay", "go", "yes", "continue",
    "what you think", "what do you think", "test", "hi", "hello",
}
TAG_STRIP_RE = re.compile(r"\x3c[^\x3e]{1,200}\x3e")


def vault_root(chain: list[str] | None = None) -> pathlib.Path:
    if env := os.environ.get("MILLION_VAULT_ROOT"):
        return pathlib.Path(env).expanduser()
    if chain:
        entry = _core.resolve_bound_entry(chain=chain)
        if entry and entry.get("state") == "bound" and entry.get("root"):
            rdir = pathlib.Path(entry["root"])
            if (rdir / "_manifest.json").exists():
                return rdir / "_notes" / "vault"
    return _core.hermes_home() / "ai_memory_vault"


INCLUDE_ANCESTORS = False


def _lineage(session_id: str | None = None) -> list[str]:
    """Session lineage honouring --include-ancestors (off: never walk reset chains)."""
    return _core.session_lineage(session_id, include_ancestors=INCLUDE_ANCESTORS)


def session_vault_dir(session_id: str | None = None, create: bool = True) -> tuple[pathlib.Path, list[str]]:
    conn = _core.connect_state_ro()
    if not create and conn is None:
        sid = session_id or os.environ.get("HERMES_SESSION_ID")
        vroot = vault_root([sid] if sid else None)
        if sid and (vroot / _core.safe_sid_slug(sid)).exists():
            return vroot / _core.safe_sid_slug(sid), [sid]
        if vroot.exists():
            if any(_core.is_vault_volume_file(p.name) for p in vroot.iterdir() if p.is_file()):
                return vroot, [vroot.name]
            subs = sorted(
                [p for p in vroot.iterdir() if p.is_dir() and any(_core.is_vault_volume_file(f.name) for f in p.iterdir() if f.is_file())],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if subs:
                top_sub = next(iter(subs))
                return top_sub, [top_sub.name]
        return vroot / (sid or "offline-session"), []
    if conn is not None:
        conn.close()
    chain = _lineage(session_id)
    root_sid = str(next(iter(chain)))
    d = vault_root(chain) / _core.safe_sid_slug(root_sid)
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d, chain


def est_tokens(obj: object) -> int:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    ascii_n = sum(1 for ch in s if ord(ch) < 128)
    return max(1, int(ascii_n * 0.25 + (len(s) - ascii_n) * 0.70))


def slugify_text(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1 or w.isdigit()]
    return "-".join(words[:7]) or "session-discussion"


def derive_smart_slug(msgs: list[dict]) -> str:
    # Skip generic 1-2 word opener prompts ('here', 'analyse') to extract a meaningful topic slug.
    for m in msgs:
        if m.get("role") != "user" or not isinstance(m.get("content"), str):
            continue
        cleaned = TAG_STRIP_RE.sub(" ", m["content"])
        cleaned = " ".join(cleaned.split()).strip(" ?!.,/\\")
        if not cleaned or cleaned.lower() in GENERIC_OPENERS or len(cleaned) < 6:
            continue
        return slugify_text(cleaned)
    for m in msgs:
        if m.get("role") == "assistant" and isinstance(m.get("content"), str) and len(m["content"]) > 20:
            return slugify_text(m["content"][:160])
    return "session-discussion"


def build_digest(msgs: list[dict], existing_digest: dict | None = None) -> dict:
    samples = [
        " ".join(m["content"][:160].splitlines())
        for m in msgs
        if m.get("role") == "user" and isinstance(m.get("content"), str)
    ]
    tools = sorted({str(m.get("tool_name")) for m in msgs if m.get("tool_name")})
    rowids = [int(m["_source_rowid"]) for m in msgs if m.get("_source_rowid") is not None]
    dig = {
        "first_prompts": samples[:5],
        "recent_prompts": samples[-5:],
        "tools_used": tools[:20],
        "deliverables_touched": list((existing_digest or {}).get("deliverables_touched") or []),
    }
    if rowids:
        dig["rowid_span"] = [min(rowids), max(rowids)]
    return dig


def _detect_run_root(session_dir: pathlib.Path) -> pathlib.Path | None:
    vroot = session_dir.resolve().parent
    cand = vroot.parent.parent if (vroot.name == "vault" and vroot.parent.name == "_notes") else vroot.parent
    return cand.resolve() if (cand / "_manifest.json").exists() else None


def _sync_manifest_via_scripts(session_dir: pathlib.Path, renamed_pairs: list[tuple[str, str]] | None = None) -> str | None:
    run_root = _detect_run_root(session_dir)
    if not run_root:
        return None
    mpath = run_root / "_manifest.json"
    if renamed_pairs:
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        with _core.file_lock(mpath):
            m = json.loads(mpath.read_text(encoding="utf-8"))
            for old_n, new_n in renamed_pairs:
                rel_old = (session_dir.resolve() / old_n).relative_to(run_root).as_posix()
                rel_new = (session_dir.resolve() / new_n).relative_to(run_root).as_posix()
                for e in m.get("files", []):
                    if e.get("path") == rel_old:
                        e["path"] = rel_new
                        e["purpose"] = _core.default_vault_purpose(rel_new, new_n)
                        e.pop("missing", None)
                m.setdefault("events", []).append({
                    "ts": now_iso,
                    "action": "rename_vault",
                    "from": rel_old,
                    "to": rel_new,
                    "reason": "vault_tool rename/compact",
                })
            m["updated"] = now_iso
            _core.atomic_write_json(mpath, m)

    scripts_dir = pathlib.Path(__file__).resolve().parent
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for _sc, _sargs in (("register.py", [str(run_root), "--no-auto-mine"]), ("rearrange.py", [str(run_root), "--noop", "--no-auto-mine"])):
        _sp = scripts_dir / _sc
        if sys.executable:
            subprocess.run([sys.executable, str(_sp), *_sargs], env=env, capture_output=True)
        else:
            import contextlib as _cl, io as _io
            _old_av = sys.argv[:]
            try:
                sys.argv = [str(_sp), *_sargs]
                with _cl.redirect_stdout(_io.StringIO()), _cl.redirect_stderr(_io.StringIO()):
                    try:
                        exec(compile(_sp.read_text(encoding="utf-8"), str(_sp), "exec"), {"__name__": "__main__", "__file__": str(_sp)})
                    except SystemExit:
                        pass
            finally:
                sys.argv = _old_av
    return str(run_root)


def save_volume(
    d: pathlib.Path,
    vol_num: int,
    msgs: list[dict],
    tokens: int,
    sealed: bool,
    existing_name: str | None = None,
) -> tuple[str, dict]:
    prev_dig = None
    custom_topic = None
    if existing_name and (d / existing_name).exists():
        try:
            old_data = _core.load_json_or_gz(d / existing_name)
            prev_dig = old_data.get("digest")
            old_t = old_data.get("topic")
            if old_t and old_t not in ("session-discussion", "here", "analyse", "analyze"):
                custom_topic = old_t
        except Exception:
            pass
    slug = custom_topic or derive_smart_slug(msgs)
    digest = build_digest(msgs, existing_digest=prev_dig)
    pending_unlink = None
    if existing_name:
        # Upgrade auto-slugged open volume filename when a generic opener later gains a real topic!
        m_pre = re.match(r"^(vol_\d{4}_\d{4}-\d{2}-\d{2})_(.+)\.json$", existing_name)
        if m_pre and custom_topic is None and m_pre.group(2) in ("session-discussion", "here", "analyse", "analyze") and slug != m_pre.group(2):
            new_fname = f"{m_pre.group(1)}_{slug}.json"
            if not (d / new_fname).exists() and (d / existing_name).exists():
                # write-through rename: the new volume is written by the caller below under
                # the NEW name; only after a successful write does the old one go away.
                alias_p = d / "aliases.json"
                aliases = json.loads(alias_p.read_text(encoding="utf-8")) if alias_p.exists() else {}
                aliases[existing_name] = new_fname
                _core.atomic_write_json(alias_p, aliases)
                cursor_p = d / "cursor.json"
                if cursor_p.exists():
                    try:
                        cur = json.loads(cursor_p.read_text(encoding="utf-8"))
                        if cur.get("open_file") == existing_name:
                            cur["open_file"] = new_fname
                            _core.atomic_write_json(cursor_p, cur)
                    except Exception:
                        pass
                pending_unlink = d / existing_name
                existing_name = new_fname
            else:
                pending_unlink = None
        else:
            pending_unlink = None
        fname = existing_name
    else:
        fname = f"vol_{vol_num:04d}_{time.strftime('%Y-%m-%d')}_{slug}.json"
        while (d / fname).exists():
            vol_num += 1
            fname = f"vol_{vol_num:04d}_{time.strftime('%Y-%m-%d')}_{slug}.json"

    payload = {
        "volume": vol_num,
        "sealed_at_1m": sealed,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "topic": slug,
        "token_count": tokens,
        "message_count": len(msgs),
        "digest": digest,
        "messages": msgs,
    }
    if fname.endswith(".gz"):
        _core.atomic_write_gzip_json(d / fname, payload)
    else:
        _core.atomic_write_json(d / fname, payload)
    if pending_unlink is not None and pending_unlink.exists() and pending_unlink.name != fname:
        try:
            pending_unlink.unlink()
        except OSError:
            pass
    return fname, {"file": fname, "volume": vol_num, "topic": slug, "tokens": tokens, "messages": len(msgs), "sealed": sealed, "digest": digest}


def mine_into_directory(
    d: pathlib.Path,
    chain: list[str],
    run_root: pathlib.Path | None = None,
    sync_manifest: bool = True,
) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    detected_root = run_root or _detect_run_root(d)
    act = {"activated_at": time.time(), "lineage": chain}
    if detected_root:
        act["run_root"] = str(detected_root)
    _core.atomic_write_json(d / "active.json", act)

    cpath = d / "cursor.json"
    cursor = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else {"last_rowid": 0, "vol_num": 1, "open_file": None}

    cur_msgs: list[dict] = []
    cur_tokens = 0
    open_name = cursor.get("open_file")
    if open_name and (d / open_name).exists():
        prev = _core.load_json_or_gz(d / open_name)
        cur_msgs = prev.get("messages", [])
        cur_tokens = prev.get("token_count", sum(est_tokens(m) for m in cur_msgs))

    conn = _core.connect_state_ro()
    if conn is None:
        raise SystemExit("state.db not found")
    placeholders = ",".join("?" for _ in chain)
    max_rowid = int(cursor.get("last_rowid") or 0)
    stream: list[dict] = []
    with conn:
        rows = conn.execute(
            f"SELECT m.rowid AS _rowid, m.* FROM messages m WHERE m.session_id IN ({placeholders}) AND m.rowid > ? ORDER BY m.rowid ASC",
            (*chain, max_rowid),
        ).fetchall()
        for r in rows:
            item = dict(r)
            rid = int(item.pop("_rowid"))
            item["_source_rowid"] = rid
            max_rowid = max(max_rowid, rid)
            stream.append(item)

    touched = []
    vol_num = int(cursor.get("vol_num") or 1)
    for msg in stream:
        mt = est_tokens(msg)
        if cur_msgs and (cur_tokens + mt > BUCKET_LIMIT):
            _, info = save_volume(d, vol_num, cur_msgs, cur_tokens, sealed=True, existing_name=open_name)
            touched.append(info)
            vol_num += 1
            open_name, cur_msgs, cur_tokens = None, [], 0
        cur_msgs.append(msg)
        cur_tokens += mt

    latest_vref = None
    open_vol_path = None
    if cur_msgs and stream:
        sealed_now = cur_tokens >= BUCKET_LIMIT
        fname, info = save_volume(d, vol_num, cur_msgs, cur_tokens, sealed=sealed_now, existing_name=open_name)
        touched.append(info)
        latest_vref = f"{fname}#turn-{len(cur_msgs) - 1}"
        open_vol_path = str(d / fname)
        if sealed_now:
            vol_num += 1
            open_name = None
        else:
            open_name = fname
    elif open_name and (d / open_name).exists() and cur_msgs:
        latest_vref = f"{open_name}#turn-{len(cur_msgs) - 1}"
        open_vol_path = str(d / open_name)

    cursor.update({"last_rowid": max_rowid, "vol_num": vol_num, "open_file": open_name})
    _core.atomic_write_json(cpath, cursor)
    synced = _sync_manifest_via_scripts(d) if sync_manifest else None
    res = {
        "session_folder": str(d),
        "session_lineage": chain,
        "new_messages_mined": len(stream),
        "last_rowid": max_rowid,
        "latest_vault_ref": latest_vref,
        "open_volume_path": open_vol_path,
        "volumes_updated": touched,
    }
    if synced:
        res["auto_registered_run"] = synced
    return res


def mine_current_session(session_id: str | None = None) -> dict:
    d, chain = session_vault_dir(session_id, create=True)
    return mine_into_directory(d, chain, sync_manifest=True)


def resolve_vault(d: pathlib.Path, filename: str) -> pathlib.Path:
    clean = pathlib.Path(filename).name
    if (d / clean).exists():
        return d / clean
    if (d / (clean + ".gz")).exists():
        return d / (clean + ".gz")
    alias_p = d / "aliases.json"
    if alias_p.exists():
        aliases = json.loads(alias_p.read_text(encoding="utf-8"))
        seen: set[str] = set()
        while clean in aliases and clean not in seen:
            seen.add(clean)
            clean = aliases[clean]
        if (d / clean).exists():
            return d / clean
        if (d / (clean + ".gz")).exists():
            return d / (clean + ".gz")
    raise FileNotFoundError(f"Vault volume not found in {d}: {filename}")


def rename_vault(old_name: str, new_topic: str, session_id: str | None = None) -> str:
    d, _ = session_vault_dir(session_id, create=False)
    src = resolve_vault(d, old_name)
    old_actual = src.name
    is_gz = old_actual.endswith(".gz")
    slug = slugify_text(new_topic)
    m = re.match(r"^(vol_\d{4}_\d{4}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}_\d{4})", old_actual)
    prefix = m.group(1) if m else time.strftime("%Y-%m-%d_%H%M")
    ext = ".json.gz" if is_gz else ".json"
    dst = d / f"{prefix}_{slug}{ext}"
    if dst != src and dst.exists():
        dst = d / f"{prefix}_{slug}_{int(time.time()) % 10000}{ext}"

    data = _core.load_json_or_gz(src)
    data["topic"] = slug
    if is_gz:
        _core.atomic_write_gzip_json(dst, data)
    else:
        _core.atomic_write_json(dst, data)

    renamed_pairs: list[tuple[str, str]] = []
    if dst != src:
        src.unlink()
        renamed_pairs.append((old_actual, dst.name))
        alias_p = d / "aliases.json"
        aliases = json.loads(alias_p.read_text(encoding="utf-8")) if alias_p.exists() else {}
        aliases[old_actual] = dst.name
        _core.atomic_write_json(alias_p, aliases)

        cpath = d / "cursor.json"
        if cpath.exists():
            cur = json.loads(cpath.read_text(encoding="utf-8"))
            if cur.get("open_file") == old_actual:
                cur["open_file"] = dst.name
                _core.atomic_write_json(cpath, cur)
    _sync_manifest_via_scripts(d, renamed_pairs=renamed_pairs)
    return dst.name


def compact_sealed_volumes(session_id: str | None = None, force_all: bool = False) -> dict:
    # Gzip-compress sealed 1M volumes (.json -> .json.gz) transparently while updating aliases & manifest.
    d, _ = session_vault_dir(session_id, create=False)
    if not d.exists():
        return {"compacted": [], "bytes_saved": 0}
    cpath = d / "cursor.json"
    open_file = json.loads(cpath.read_text(encoding="utf-8")).get("open_file") if cpath.exists() else None
    alias_p = d / "aliases.json"
    aliases = json.loads(alias_p.read_text(encoding="utf-8")) if alias_p.exists() else {}

    compacted = []
    renamed_pairs: list[tuple[str, str]] = []
    bytes_saved = 0
    for p in sorted(d.glob("*.json")):
        if not _core.is_vault_volume_file(p.name) or p.name.endswith(".gz"):
            continue
        data = _core.load_json_or_gz(p)
        if not force_all and (not data.get("sealed_at_1m") or p.name == open_file):
            continue
        raw_sz = p.stat().st_size
        gz_path = d / (p.name + ".gz")
        _core.atomic_write_gzip_json(gz_path, data)
        gz_sz = gz_path.stat().st_size
        p.unlink()
        aliases[p.name] = gz_path.name
        if force_all and p.name == open_file and cpath.exists():
            cur = json.loads(cpath.read_text(encoding="utf-8"))
            cur["open_file"] = gz_path.name
            _core.atomic_write_json(cpath, cur)
        renamed_pairs.append((p.name, gz_path.name))
        bytes_saved += max(0, raw_sz - gz_sz)
        compacted.append({"from": p.name, "to": gz_path.name, "raw_bytes": raw_sz, "gz_bytes": gz_sz})

    if compacted:
        _core.atomic_write_json(alias_p, aliases)
        _sync_manifest_via_scripts(d, renamed_pairs=renamed_pairs)
    return {"compacted": compacted, "bytes_saved": bytes_saved}


def list_vaults(session_id: str | None = None) -> list[dict]:
    d, _ = session_vault_dir(session_id, create=False)
    if not d.exists():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or not _core.is_vault_volume_file(p.name):
            continue
        try:
            data = _core.load_json_or_gz(p)
        except Exception:
            continue
        out.append({
            "file": p.name,
            "topic": data.get("topic", ""),
            "tokens": data.get("token_count", 0),
            "messages": data.get("message_count", 0),
            "sealed": data.get("sealed_at_1m", False),
            "compressed": p.name.endswith(".gz"),
            "deliverables_touched": (data.get("digest") or {}).get("deliverables_touched", []),
        })
    return out


def vault_status(session_id: str | None = None) -> dict:
    d, chain = session_vault_dir(session_id, create=False)
    vols = list_vaults(session_id)
    unmined = 0
    conn = _core.connect_state_ro()
    last_rowid = 0
    if (d / "cursor.json").exists():
        last_rowid = int(json.loads((d / "cursor.json").read_text(encoding="utf-8")).get("last_rowid") or 0)
    if conn is not None and chain:
        try:
            with conn:
                placeholders = ",".join("?" for _ in chain)
                row = conn.execute(
                    f"SELECT COUNT(*) FROM messages WHERE session_id IN ({placeholders}) AND rowid > ?",
                    (*chain, last_rowid),
                ).fetchone()
                unmined = int(next(iter(row)) if row else 0)
        finally:
            conn.close()
    return {
        "vault_dir": str(d),
        "exists": d.exists(),
        "run_root": str(_detect_run_root(d)) if d.exists() and _detect_run_root(d) else None,
        "lineage": chain,
        "volumes": len(vols),
        "archived_messages": sum(v["messages"] for v in vols),
        "archived_tokens": sum(v["tokens"] for v in vols),
        "unmined_db_messages": unmined,
        "volume_list": vols,
    }


def _searchable_blob(msg: dict) -> str:
    parts = [str(msg.get("role") or ""), str(msg.get("tool_name") or ""), str(msg.get("content") or "")]
    tc = msg.get("tool_calls")
    if tc:
        parts.append(tc if isinstance(tc, str) else json.dumps(tc, ensure_ascii=False, default=str))
    return "\n".join(p for p in parts if p)


def _rank_corpus(
    records: list[dict],
    query: str,
    literal: bool = False,
    regex: bool = False,
    raw_fts: bool = False,
) -> list[tuple[float, int]]:
    # Rank records via SQLite :memory: FTS5 Porter + BM25, with regex/literal/Python fallback.
    q = query.strip()
    if not q or not records:
        return []

    if regex:
        pat = re.compile(q, flags=re.I)
        out = []
        for i, rec in enumerate(records):
            cnt = len(pat.findall(rec["blob"]))
            if cnt > 0:
                out.append((float(cnt), i))
        out.sort(reverse=True)
        return out

    if not literal:
        try:
            mem = sqlite3.connect(":memory:")
            mem.execute("CREATE VIRTUAL TABLE docs USING fts5(role, tool, body, tokenize='porter unicode61')")
            mem.executemany(
                "INSERT INTO docs(rowid, role, tool, body) VALUES (?, ?, ?, ?)",
                [(i + 1, r.get("role", ""), r.get("tool", ""), r["blob"]) for i, r in enumerate(records)],
            )
            if raw_fts:
                fts_q = q
            else:
                words = re.findall(r"[A-Za-z0-9_]+", q)
                fts_q = " AND ".join(f'"{w}"*' for w in words) if words else ""
            if fts_q:
                rows = mem.execute(
                    "SELECT rowid - 1 AS idx, -bm25(docs, 0.5, 1.5, 1.0) AS sc FROM docs WHERE docs MATCH ? ORDER BY sc DESC",
                    (fts_q,),
                ).fetchall()
                if rows:
                    q_low = q.lower()
                    ranked = []
                    for row_idx, base_sc in rows:
                        idx_int = int(row_idx)
                        bonus = 3.0 if q_low in records[idx_int]["blob"].lower() else 0.0
                        ranked.append((float(base_sc) + bonus, idx_int))
                    ranked.sort(reverse=True)
                    mem.close()
                    return ranked
            mem.close()
        except sqlite3.OperationalError:
            pass

    q_low = q.lower()
    tokens = [q_low] if literal else [t for t in q_low.split() if t]
    scored = []
    for i, rec in enumerate(records):
        low = rec["blob"].lower()
        if tokens and all(t in low for t in tokens):
            sc = sum(1.0 + math.log1p(low.count(t)) for t in tokens)
            if q_low in low and len(tokens) > 1:
                sc += 2.5
            scored.append((sc, i))
    scored.sort(reverse=True)
    return scored


def _clip_msg(msg: dict, max_chars: int | None) -> dict:
    out = dict(msg)
    if max_chars and max_chars > 0:
        for field in ("content", "tool_calls"):
            c = out.get(field)
            if isinstance(c, str) and len(c) > max_chars:
                out[field] = c[:max_chars] + f"\n...[clipped at {max_chars} chars; omit --max-chars for full {len(c)} chars]"
    return out


def unified_recall(
    query: str,
    top: int = 3,
    around: int = 1,
    session_id: str | None = None,
    literal: bool = False,
    regex: bool = False,
    raw_fts: bool = False,
    max_chars: int | None = 16000,
) -> dict:
    # Unified 1-shot FTS5 recall over embedded _notes/vault/ volumes + any unmined state.db tail.
    d, chain = session_vault_dir(session_id, create=False)
    stream: list[dict] = []
    max_archived_rowid = 0

    if d.exists():
        seen_basenames: set[str] = set()
        for vp in sorted(d.iterdir()):
            if not vp.is_file() or not _core.is_vault_volume_file(vp.name):
                continue
            stem = vp.name[:-3] if vp.name.endswith(".gz") else vp.name
            if stem in seen_basenames:
                continue  # .json.gz twin of an already-loaded .json (interrupted compact)
            seen_basenames.add(stem)
            try:
                vdata = _core.load_json_or_gz(vp)
            except Exception:
                continue  # one corrupt volume must not make the whole archive unreachable
            vstem_full, *_ = vp.name.split(".json", 1)
            vstem = vstem_full[:8]
            for tidx, msg in enumerate(vdata.get("messages", [])):
                s_rid = msg.get("_source_rowid")
                if s_rid is not None:
                    max_archived_rowid = max(max_archived_rowid, int(s_rid))
                receipt = f"[recalled: rowid {s_rid}]" if s_rid is not None else f"[recalled: {vstem} turn {tidx}]"
                stream.append({
                    "source": vp.name,
                    "turn": tidx,
                    "rowid": s_rid,
                    "receipt": receipt,
                    "role": str(msg.get("role") or ""),
                    "tool": str(msg.get("tool_name") or ""),
                    "blob": _searchable_blob(msg),
                    "msg": msg,
                })

    conn = _core.connect_state_ro()
    if conn is not None and chain:
        with conn:
            placeholders = ",".join("?" for _ in chain)
            rows = conn.execute(
                f"SELECT m.rowid AS _rowid, m.* FROM messages m WHERE m.session_id IN ({placeholders}) AND m.rowid > ? ORDER BY m.rowid ASC",
                (*chain, max_archived_rowid),
            ).fetchall()
            for r in rows:
                item = dict(r)
                rid = int(item.pop("_rowid"))
                stream.append({
                    "source": "state.db",
                    "turn": None,
                    "rowid": rid,
                    "receipt": f"[recalled: rowid {rid}]",
                    "role": str(item.get("role") or ""),
                    "tool": str(item.get("tool_name") or ""),
                    "blob": _searchable_blob(item),
                    "msg": item,
                })

    ranked = _rank_corpus(stream, query, literal=literal, regex=regex, raw_fts=raw_fts)
    chosen = ranked[: max(1, top)]
    windows: list[tuple[int, int, list[str]]] = []
    for _, center in sorted(chosen, key=lambda pair: pair[-1]):
        lo = max(0, center - around)
        hi = min(len(stream) - 1, center + around)
        rcpt = stream[center]["receipt"]
        prev_lo, prev_hi, prev_rcpts = windows[-1] if windows else (-99, -99, [])
        if windows and lo <= prev_hi + 1:
            if rcpt not in prev_rcpts:
                prev_rcpts.append(rcpt)
            windows[-1] = (prev_lo, max(prev_hi, hi), prev_rcpts)
        else:
            windows.append((lo, hi, [rcpt]))

    blocks = []
    for lo, hi, rcpts in windows:
        turns_out = []
        for idx in range(lo, hi + 1):
            rec = stream[idx]
            turns_out.append({
                "receipt": rec["receipt"],
                "source": rec["source"],
                "turn": rec["turn"],
                "rowid": rec["rowid"],
                **_clip_msg(rec["msg"], max_chars),
            })
        blocks.append({"matched_receipts": rcpts, "turns": turns_out})

    return {
        "query": query,
        "engine": "fts5_porter_bm25" if not (literal or regex) else ("regex" if regex else "literal"),
        "corpus_turns_scanned": len(stream),
        "total_matches": len(ranked),
        "windows": blocks,
    }


def search_vaults(query: str, limit: int = 10, session_id: str | None = None, literal: bool = False, regex: bool = False) -> list[dict]:
    d, _ = session_vault_dir(session_id, create=False)
    if not d.exists():
        return []
    recs = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or not _core.is_vault_volume_file(p.name):
            continue
        data = _core.load_json_or_gz(p)
        for idx, msg in enumerate(data.get("messages", [])):
            recs.append({
                "file": p.name,
                "topic": data.get("topic", ""),
                "turn": idx,
                "role": str(msg.get("role") or ""),
                "tool": str(msg.get("tool_name") or ""),
                "blob": _searchable_blob(msg),
            })
    ranked = _rank_corpus(recs, query, literal=literal, regex=regex)
    out = []
    for score, i in ranked[:limit]:
        r = recs[i]
        out.append({
            "score": round(score, 3),
            "file": r["file"],
            "topic": r["topic"],
            "turn": r["turn"],
            "role": r["role"],
            "chars": len(r["blob"]),
            "excerpt": r["blob"][:600],
        })
    return out


def read_turn(filename: str, turn_spec: str, session_id: str | None = None, around: int = 0, max_chars: int | None = None) -> dict | list[dict]:
    d, _ = session_vault_dir(session_id, create=False)
    msgs = _core.load_json_or_gz(resolve_vault(d, filename)).get("messages", [])
    if not msgs:
        raise IndexError("Volume has 0 messages")
    s = str(turn_spec).strip()
    if "-" in s and not s.startswith("-"):
        a_s, b_s = s.split("-", 1)
        lo, hi = max(0, int(a_s)), min(len(msgs) - 1, int(b_s))
        is_single = False
    else:
        idx = int(s)
        lo, hi = max(0, idx - around), min(len(msgs) - 1, idx + around)
        is_single = around == 0
    if is_single:
        return _clip_msg(msgs[lo], max_chars)
    return [{"turn": i, **_clip_msg(msgs[i], max_chars)} for i in range(lo, hi + 1)]


def db_search_lineage(query: str, limit: int = 10, session_id: str | None = None, literal: bool = False, regex: bool = False) -> list[dict]:
    conn = _core.connect_state_ro()
    if conn is None:
        raise SystemExit("state.db not found")
    chain = _lineage(session_id)
    placeholders = ",".join("?" for _ in chain)
    recs = []
    with conn:
        for r in conn.execute(
            f"SELECT m.rowid AS _rowid, m.* FROM messages m WHERE m.session_id IN ({placeholders}) ORDER BY m.rowid ASC",
            (*chain,),
        ).fetchall():
            msg = dict(r)
            rid = int(msg.pop("_rowid"))
            recs.append({
                "rowid": rid,
                "id": msg.get("id"),
                "role": str(msg.get("role") or ""),
                "tool": str(msg.get("tool_name") or ""),
                "blob": _searchable_blob(msg),
            })
    ranked = _rank_corpus(recs, query, literal=literal, regex=regex)
    return [
        {
            "score": round(sc, 3),
            "rowid": recs[i]["rowid"],
            "receipt": f"[recalled: rowid {recs[i]['rowid']}]",
            "role": recs[i]["role"],
            "tool_name": recs[i]["tool"],
            "chars": len(recs[i]["blob"]),
            "excerpt": recs[i]["blob"][:600],
        }
        for sc, i in ranked[:limit]
    ]


def db_read_lineage(rowid_spec: str, session_id: str | None = None, around: int = 0, max_chars: int | None = None) -> dict | list[dict]:
    conn = _core.connect_state_ro()
    if conn is None:
        raise SystemExit("state.db not found")
    chain = _lineage(session_id)
    placeholders = ",".join("?" for _ in chain)
    with conn:
        rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT m.rowid AS _rowid, m.* FROM messages m WHERE m.session_id IN ({placeholders}) ORDER BY m.rowid ASC",
                (*chain,),
            ).fetchall()
        ]
    if not rows:
        raise FileNotFoundError("No messages in state.db for current lineage")
    rid_map = {int(r["_rowid"]): i for i, r in enumerate(rows)}
    s = str(rowid_spec).strip()
    if "-" in s and not s.startswith("-"):
        r_a, r_b = (int(x) for x in s.split("-", 1))
        idxs = [i for i, r in enumerate(rows) if r_a <= int(r["_rowid"]) <= r_b]
        if not idxs:
            raise KeyError(f"No rowids in {s}")
        lo, hi, single = min(idxs), max(idxs), False
    else:
        t = int(s)
        if t not in rid_map:
            raise KeyError(f"rowid {t} not in current session lineage")
        c = rid_map[t]
        lo, hi, single = max(0, c - around), min(len(rows) - 1, c + around), around == 0
    if single:
        return _clip_msg(rows[lo], max_chars)
    return [_clip_msg(rows[i], max_chars) for i in range(lo, hi + 1)]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Embedded Million Vault & FTS5 Recall Engine (v4.0.0)")
    p.add_argument("--session", default=None)
    p.add_argument("--include-ancestors", action="store_true",
                   help="walk parent sessions across platform reset chains (default: off)")
    p.add_argument("--root", default=None, help="Vault root override (auto-detects bound RUN_ROOT/_notes/vault)")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("mine")
    sub.add_parser("list")
    sub.add_parser("status")

    cmp_p = sub.add_parser("compact-sealed", help="Gzip-compress sealed 1M volumes (.json -> .json.gz)")
    cmp_p.add_argument("--all", action="store_true", help="Compress open volume too when archiving a finished run")

    ren = sub.add_parser("rename")
    ren.add_argument("--file", required=True)
    ren.add_argument("--topic", required=True)

    srch = sub.add_parser("search")
    srch.add_argument("--query", required=True)
    srch.add_argument("--limit", type=int, default=10)
    srch.add_argument("--literal", action="store_true")
    srch.add_argument("--regex", action="store_true")

    rd = sub.add_parser("read")
    rd.add_argument("--file", required=True)
    rd.add_argument("--turn", required=True)
    rd.add_argument("--around", type=int, default=0)
    rd.add_argument("--max-chars", type=int, default=None)

    for alias_cmd in ("recall", "db-recall"):
        rc = sub.add_parser(alias_cmd, help="1-shot FTS5 Porter/BM25 verbatim recall over embedded vault + state.db")
        rc.add_argument("--query", required=True)
        rc.add_argument("--top", type=int, default=3)
        rc.add_argument("--around", type=int, default=1)
        rc.add_argument("--literal", action="store_true")
        rc.add_argument("--regex", action="store_true")
        rc.add_argument("--fts", action="store_true", help="Treat --query as raw FTS5 syntax (OR, NEAR, NOT)")
        rc.add_argument("--max-chars", type=int, default=16000)

    dbs = sub.add_parser("db-search")
    dbs.add_argument("--query", required=True)
    dbs.add_argument("--limit", type=int, default=10)
    dbs.add_argument("--literal", action="store_true")
    dbs.add_argument("--regex", action="store_true")

    dbr = sub.add_parser("db-read")
    dbr.add_argument("--rowid", required=True)
    dbr.add_argument("--around", type=int, default=0)
    dbr.add_argument("--max-chars", type=int, default=None)

    a = p.parse_args()
    INCLUDE_ANCESTORS = bool(getattr(a, "include_ancestors", False))
    if getattr(a, "root", None):
        os.environ["MILLION_VAULT_ROOT"] = a.root
    if a.cmd == "list":
        print(json.dumps(list_vaults(a.session), indent=2, ensure_ascii=False))
    elif a.cmd == "status":
        print(json.dumps(vault_status(a.session), indent=2, ensure_ascii=False))
    elif a.cmd == "compact-sealed":
        print(json.dumps(compact_sealed_volumes(a.session, force_all=a.all), indent=2, ensure_ascii=False))
    elif a.cmd == "rename":
        print(rename_vault(a.file, a.topic, a.session))
    elif a.cmd == "search":
        print(json.dumps(search_vaults(a.query, a.limit, a.session, literal=a.literal, regex=a.regex), indent=2, ensure_ascii=False))
    elif a.cmd == "read":
        print(json.dumps(read_turn(a.file, a.turn, a.session, around=a.around, max_chars=a.max_chars), indent=2, ensure_ascii=False))
    elif a.cmd == "db-search":
        print(json.dumps(db_search_lineage(a.query, a.limit, a.session, literal=a.literal, regex=a.regex), indent=2, ensure_ascii=False))
    elif a.cmd == "db-read":
        print(json.dumps(db_read_lineage(a.rowid, a.session, around=a.around, max_chars=a.max_chars), indent=2, ensure_ascii=False))
    elif a.cmd in ("recall", "db-recall"):
        print(json.dumps(unified_recall(a.query, top=a.top, around=a.around, session_id=a.session, literal=a.literal, regex=a.regex, raw_fts=a.fts, max_chars=a.max_chars), indent=2, ensure_ascii=False, default=str))
    else:
        print(json.dumps(mine_current_session(a.session), indent=2, ensure_ascii=False))
