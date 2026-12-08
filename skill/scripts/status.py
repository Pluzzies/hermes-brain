#!/usr/bin/env python3
"""status.py — Hermes Brain health dashboard.

Prints skill version + SKILL.md char budget, pin state, live recall_guard rendered
chars (unbound and bound), brain root, capsule base, bound session, embedded-vault
turns/volumes, brain-index coverage, and the one-line badge.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

BUDGET = 7600
GUARD_CAP = 4000


def skill_md_stats() -> tuple[str, int, int]:
    p = pathlib.Path(__file__).resolve().parent.parent / "SKILL.md"
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return "?", 0, 0
    parts = raw.split("---", 2)
    body = parts[2].lstrip("\r\n") if len(parts) >= 3 else raw
    crlf = len(body.replace("\r\n", "\n").replace("\n", "\r\n"))
    m = re.search(r"(?m)^version:\s*(\S+)", raw)
    return (m.group(1).strip() if m else "?"), crlf, len(raw)


def pinned_state() -> str:
    p = _core.hermes_home() / "skills" / ".usage.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "missing"
    e = d.get("hermes-brain")
    if not e:
        return "absent"
    return "true" if e.get("pinned") else "false"


def any_bound_session() -> str | None:
    try:
        runs = json.loads(_core.active_runs_path().read_text(encoding="utf-8")).get("runs", {})
    except Exception:
        return None
    for sid, e in runs.items():
        if isinstance(e, dict) and e.get("state") == "bound" and e.get("root"):
            return str(sid)
    return None


def quarantine_stats(brain: pathlib.Path) -> dict:
    q = brain / "_quarantine"
    out = {"batches": 0, "items": 0, "files": 0, "bytes": 0, "stale": 0, "path": str(q)}
    if not q.is_dir():
        return out
    for b in sorted(p for p in q.iterdir() if p.is_dir()):
        mp = b / "_MANIFEST.json"
        if not mp.is_file():
            continue
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = m.get("items", [])
        out["batches"] += 1
        counts = m.get("counts") or {}
        # Carried entries (restored / moved to provenance) stay in the ledger but are not stock.
        active = [i for i in items
                  if i.get("state") not in {"restored", "moved_to_provenance"} and not i.get("restored")]
        out["items"] += len(active)
        # Trust the stored counts only when they describe exactly the active items.
        if counts.get("items") == len(active) and "bytes" in counts and "files" in counts:
            out["files"] += int(counts.get("files") or 0)
            out["bytes"] += int(counts.get("bytes") or 0)
        else:
            out["files"] += sum(int(i.get("files") or 0) for i in active)
            out["bytes"] += sum(int(i.get("bytes") or 0) for i in active)
            if counts:
                out["stale"] += 1
    return out


def capsule_count(base: pathlib.Path) -> int:
    try:
        return sum(1 for c in base.iterdir() if c.is_dir() and (c / "_manifest.json").is_file())
    except OSError:
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes Brain status dashboard")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--session", default=None)
    args = ap.parse_args()

    ver, crlf, raw = skill_md_stats()
    brain = _core.brain_root()
    sessions = _core.sessions_root()
    bmap = _core.brain_map_root()
    indexed = _core.index_session_count()
    index_md = bmap / "index.md"

    try:
        entry = _core.resolve_bound_entry(args.session) or {}
    except _core.SessionIdRequired as e:
        print(f"status: no session bound ({e})")
        entry = {}
    bound = entry.get("state") == "bound" and bool(entry.get("root"))
    root = pathlib.Path(entry["root"]) if bound else None
    turns, vols = _core.vault_stats_light(root)

    guard_unbound = _core.recall_guard_chars(None)
    probe_sid = os.environ.get("HERMES_SESSION_ID") if bound else any_bound_session()
    guard_bound = _core.recall_guard_chars(probe_sid) if probe_sid else guard_unbound

    ok_skill = crlf <= BUDGET
    ok_guard = max(guard_unbound, guard_bound) < GUARD_CAP
    try:
        import skill_sync
        sm = skill_sync.read_state(brain)
    except Exception:
        sm = {"initialized": False, "skills": 0, "files": 0, "synced_at": None, "conflicts": 0}

    data = {
        "skill": {"name": "hermes-brain", "version": ver, "skill_md_crlf_chars": crlf,
                  "budget": BUDGET, "ok": ok_skill, "raw_chars": raw},
        "pinned": pinned_state(),
        "recall_guard": {"unbound_chars": guard_unbound, "bound_chars": guard_bound,
                         "cap": GUARD_CAP, "ok": ok_guard},
        "brain_root": str(brain),
        "capsule_base": str(sessions),
        "capsules": capsule_count(sessions),
        "bound": {"state": "bound" if bound else "unbound", "session": os.environ.get("HERMES_SESSION_ID"),
                  "root": str(root) if root else None, "project": entry.get("project")},
        "vault": {"turns": turns, "volumes": vols},
        "index": {"capsule_pages": indexed, "index_md": index_md.is_file(), "path": str(index_md)},
        "skills_mirror": sm,
    }

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    def mark(flag: bool) -> str:
        return "OK" if flag else "FAIL"

    print(f"Hermes Brain v{ver} — status")
    print(f"  skill          : hermes-brain  SKILL.md {crlf:,} CRLF chars / budget {BUDGET:,}  [{mark(ok_skill)}]")
    print(f"  pinned         : {pinned_state()}")
    print(f"  recall_guard   : unbound {guard_unbound:,} chars | bound {guard_bound:,} chars / cap {GUARD_CAP:,}  [{mark(ok_guard)}]")
    print(f"  brain root     : {brain}")
    print(f"  capsule base   : {sessions}  ({data['capsules']} capsule(s) with _manifest.json)")
    if bound:
        print(f"  bound session  : {data['bound']['session']} -> {root}")
    else:
        print(f"  bound session  : unbound ({data['bound']['session'] or 'no session id'})")
    print(f"  vault          : {turns:,} turns ({vols} vol(s))")
    print(f"  brain index    : {indexed} capsule page(s), index.md {'present' if index_md.is_file() else 'MISSING'}")
    idx = _core.index_counts()
    dbp = bmap / "brain_index.db"
    db_kb = round(dbp.stat().st_size / 1024) if dbp.is_file() else 0
    print(f"  fts5 index     : {idx['docs']:,} docs · {idx['lessons']} lessons · {db_kb:,} KB")
    if sm["initialized"]:
        stamp02 = (sm.get("synced_at") or "never").replace("T", " ")[:16]
        smark = f"CONFLICT: {sm['conflicts']}" if sm["conflicts"] else "OK"
        print(f"  skills mirror  : {sm['skills']} skill(s) · {sm['files']:,} file(s) · synced {stamp02}  [{smark}]")
    else:
        print("  skills mirror  : not initialized (run brain_sync.py)")
    qs = quarantine_stats(brain)
    stale = " · counts stale, recomputed" if qs.get("stale") else ""
    print(f"  quarantine     : {qs['batches']} batch(es) · {qs['items']} item(s) · "
          f"{qs['files']:,} file(s) · {qs['bytes']/1e9:.2f} GB{stale}  ({qs['path']})")
    rs = _core.reflect_state()
    refl = rs.get("last_reflected") or "never"
    print(f"  reflect        : last {refl} · {rs.get('total_reflections', 0)} run(s) · "
          f"{sum(1 for _ in (bmap / 'lessons_reflected.md').read_text(encoding='utf-8', errors='ignore').splitlines() if _.strip().startswith('- [tag:')) if (bmap / 'lessons_reflected.md').is_file() else 0} reflected rule(s)")
    _core.print_badge(root)
    return 0 if (ok_skill and ok_guard) else 1


if __name__ == "__main__":
    sys.exit(main())
