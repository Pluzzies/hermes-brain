# Arm or scaffold a Sovereign Session Capsule: sections, surgical adopt, auto-mined vault, active_runs.json.
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

DEFAULT_FOLDERS = [
    "01 - Documents",
    "02 - Supporting Files",
]


def snapshot_files(base: str, full_hash: bool = False) -> list[dict]:
    # v4.1: stat-only baseline (name/bytes/mtime_ns) via os.scandir - zero file reads,
    # <5 ms on a 643-file base. audit.py hashes lazily only for loose candidates
    # whose (name, bytes) do not match a baseline entry. full_hash keeps the old behaviour.
    out = []
    if full_hash:
        limit = None
        try:
            for name in sorted(os.listdir(base)):
                p = os.path.join(base, name)
                if os.path.isfile(p):
                    try:
                        out.append({"name": name, "bytes": os.path.getsize(p), "md5": _core.fast_md5(p, max_bytes=limit)})
                    except OSError:
                        continue
        except OSError as e:
            print(f"warning: cannot list base folder: {e}", file=sys.stderr)
        return out
    try:
        with os.scandir(base) as it:
            for entry in it:
                if entry.is_file():
                    try:
                        st = entry.stat()
                        out.append({"name": entry.name, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "md5": None})
                    except OSError:
                        continue
    except OSError as e:
        print(f"warning: cannot list base folder: {e}", file=sys.stderr)
    return out


def snapshot_dirs(base: str, exclude_root: str | None = None) -> list[str]:
    out = []
    abs_ex = os.path.abspath(exclude_root) if exclude_root else None
    try:
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if os.path.isdir(p) and (abs_ex is None or os.path.abspath(p) != abs_ex):
                out.append(name)
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default=None,
                    help="parent folder for the run (default: <brain>/sessions, i.e. ~/Downloads/Hermes Agent Brain/sessions)")
    ap.add_argument("name", nargs="?", default=None, help="run folder name, e.g. 'Project 20261118' (omit with --arm)")
    ap.add_argument("--arm", action="store_true", help="arm hermes-brain on Turn 1 before topic/deliverables exist")
    ap.add_argument("--no-badge", action="store_true", help="suppress the one-line Brain status badge")
    ap.add_argument("--adopt", action="store_true", help="sweep base files created & tool-referenced earlier in THIS session")
    ap.add_argument("--folders", help="comma-separated section names; overrides defaults")
    ap.add_argument("--session", default=None, help="optional explicit session_id override")
    ap.add_argument("--continue-from", default=None, metavar="SLUG_OR_PATH",
                    help="inherit context from an existing capsule: records continued_from and prints its 00_HANDOFF.md")
    ap.add_argument("--no-vault", action="store_true", help="skip embedded _notes/vault/ initialization")
    ap.add_argument("--full-baseline-hash", action="store_true", help="MD5 base files over 32 MB too")
    args = ap.parse_args()

    base = os.path.abspath(os.path.expanduser(args.base or str(_core.sessions_root())))
    os.makedirs(base, exist_ok=True)
    chain = _core.session_lineage(args.session)
    root_sid = str(next(iter(chain)))
    prev_entry = _core.resolve_bound_entry(args.session, chain=chain)

    if args.arm and not args.name:
        entry = _core.record_active_run(root_sid, state="armed", base=base, root=None, project=None, lineage=chain)
        entry["armed_baseline"] = [b["name"] for b in snapshot_files(base, full_hash=False)]
        reg_p = _core.active_runs_path()
        with _core.file_lock(reg_p):
            reg = json.loads(reg_p.read_text(encoding="utf-8"))
            for sid in chain:
                reg["runs"][str(sid)] = entry
            _core.atomic_write_json(reg_p, reg)
        print(json.dumps({"status": "armed", **entry}, indent=2, ensure_ascii=False))
        if not args.no_badge:
            _core.print_badge(None)
        return 0

    if not args.name:
        print("error: NAME is required unless --arm is passed", file=sys.stderr)
        return 2

    if args.name and (".." in pathlib.PurePosixPath(args.name.replace("\\", "/")).parts):
        sys.exit(f"error: NAME escapes the base folder: {args.name!r}")
    root = os.path.join(base, args.name)
    root_path = pathlib.Path(root)
    mpath = root_path / "_manifest.json"
    if root_path.exists():
        if mpath.exists():
            try:
                existing = json.loads(mpath.read_text(encoding="utf-8"))
                if existing.get("root_session_id") in (None, root_sid):
                    if not existing.get("root_session_id"):
                        # v4.1.1: backfill the owner on a legacy manifest so auto-delta-mine
                        # can never adopt another session's turns into this capsule.
                        existing["root_session_id"] = root_sid
                        _core.atomic_write_json(mpath, existing)
                        print(f"backfilled root_session_id={root_sid}")
                    _core.record_active_run(root_sid, state="bound", base=base, root=root, project=args.name, lineage=chain)
                    print(f"bound existing {root}")
                    if not args.no_badge:
                        _core.print_badge(root_path)
                    return 0
            except Exception:
                pass
        print(f"error: {root} already exists", file=sys.stderr)
        return 2

    adopted_candidates: list[str] = []
    should_adopt = args.adopt or (prev_entry is not None and prev_entry.get("state") == "armed")
    if should_adopt:
        armed_names = set((prev_entry or {}).get("armed_baseline") or [])
        sess_ts = _core.session_started_ts(chain)
        written_names = _core.session_written_basenames(chain)
        for fname in sorted(os.listdir(base)):
            fpath = os.path.join(base, fname)
            if not os.path.isfile(fpath) or fname in armed_names:
                continue
            try:
                mtime = os.path.getmtime(fpath)
            except OSError:
                continue
            if sess_ts is not None and mtime >= (sess_ts - 5.0) and fname in written_names:
                adopted_candidates.append(fname)

    folders = [f.strip() for f in args.folders.split(",") if f.strip()] if args.folders else list(DEFAULT_FOLDERS)
    if any(".." in pathlib.PurePosixPath(f.replace("\\", "/")).parts for f in folders):
        sys.exit("error: --folders section escapes the run root")
    root_path.mkdir(parents=True)
    for f in folders + ["_source", "_superseded", "_notes"]:
        (root_path / f).mkdir(parents=True, exist_ok=True)

    now_iso = datetime.datetime.now().isoformat(timespec="seconds")
    continued_from = None
    prior_path = None
    if args.continue_from:
        prior_path = _core.resolve_capsule_ref(args.continue_from)
        if prior_path is None:
            print(f"warning: --continue-from {args.continue_from!r} not found; continuing without it", file=sys.stderr)
        else:
            try:
                pm = json.loads((prior_path / "_manifest.json").read_text(encoding="utf-8"))
            except Exception:
                pm = {}
            continued_from = {
                "root": str(prior_path),
                "project": pm.get("project"),
                "root_session_id": pm.get("root_session_id"),
                "continued_at": now_iso,
            }
    files_list: list[dict] = []
    events_list: list[dict] = []

    # 1. Seed & immediately delta-mine the session's Million Vault straight into _notes/vault/ROOT_SID/
    latest_vref = None
    latest_rowid = None
    safe_sid = _core.safe_sid_slug(root_sid)
    if not args.no_vault:
        vault_dir = root_path / "_notes" / "vault" / safe_sid
        default_vault = _core.hermes_home() / "ai_memory_vault" / safe_sid
        vault_dir.parent.mkdir(parents=True, exist_ok=True)
        relocated = 0
        if default_vault.exists() and default_vault.resolve() != vault_dir.resolve() and any(default_vault.iterdir()):
            shutil.copytree(default_vault, vault_dir, dirs_exist_ok=True)
            relocated = sum(1 for p in vault_dir.iterdir() if p.is_file())
        else:
            vault_dir.mkdir(parents=True, exist_ok=True)

        if _core.connect_state_ro() is not None:
            import vault_tool

            mine_info = vault_tool.mine_into_directory(vault_dir, chain, run_root=root_path, sync_manifest=False)
            latest_vref = mine_info.get("latest_vault_ref")
            latest_rowid = mine_info.get("last_rowid")
        else:
            _core.atomic_write_json(vault_dir / "active.json", {"activated_at": now_iso, "lineage": chain, "run_root": root})

        for p in sorted(vault_dir.iterdir()):
            if not p.is_file() or p.name.endswith(".lock") or p.name.startswith("."):
                continue
            rel = p.resolve().relative_to(root_path.resolve()).as_posix()
            st = p.stat()
            files_list.append({
                "path": rel,
                "md5": _core.fast_md5(p),
                "bytes": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "added": now_iso,
                "purpose": _core.default_vault_purpose(rel, p.name),
                "status": "live",
            })
        if relocated:
            events_list.append({
                "ts": now_iso,
                "action": "relocate_vault",
                "from": str(default_vault),
                "to": f"_notes/vault/{safe_sid}",
                "reason": f"Adopted {relocated} existing session vault file(s) into capsule",
            })

    # 2. Sweep verified earlier-turn outputs of THIS session into first deliverable section
    target_doc_dir = next(iter(folders), "01 - Documents")
    for fname in adopted_candidates:
        src_p = os.path.join(base, fname)
        dst_rel = f"{target_doc_dir}/{fname}".replace("\\", "/")
        dst_p = os.path.join(root, target_doc_dir, fname)
        if os.path.exists(src_p) and not os.path.exists(dst_p):
            os.replace(src_p, dst_p)
            st = os.stat(dst_p)
            entry = {
                "path": dst_rel,
                "md5": _core.fast_md5(dst_p),
                "bytes": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "added": now_iso,
                "purpose": "Adopted session deliverable created earlier in this chat",
                "status": "live",
            }
            if latest_vref:
                entry["vault_ref"] = latest_vref
            if latest_rowid is not None:
                entry["produced_at_rowid"] = latest_rowid
            files_list.append(entry)
            events_list.append({
                "ts": now_iso,
                "action": "adopt",
                "from": f"(base)/{fname}",
                "to": dst_rel,
                "reason": "Swept verified output from earlier turn of current session",
            })

    manifest = {
        "project": args.name,
        "root": root,
        "root_session_id": root_sid,
        "continued_from": continued_from,
        "created": now_iso,
        "updated": now_iso,
        "sections": folders,
        "baseline": snapshot_files(base, full_hash=args.full_baseline_hash),
        "baseline_dirs": snapshot_dirs(base, exclude_root=root),
        "files": sorted(files_list, key=lambda e: e["path"]),
        "events": events_list,
    }

    with _core.file_lock(mpath):
        _core.atomic_write_json(mpath, manifest)
        _core.rebuild_capsule_readme(root, manifest)

    _core.record_active_run(root_sid, state="bound", base=base, root=root, project=args.name, lineage=chain)
    print(f"created {root}")
    print(f"  session bound: {root_sid} -> {root}")
    if latest_vref:
        print(f"  embedded vault synced: {latest_vref}")
    if adopted_candidates:
        print(f"  adopted from current session: {len(adopted_candidates)} file(s)")
    try:
        import skill_sync
        skill_sync.auto()
    except Exception:
        pass
    try:
        import brain_sync
        brain_sync.main_quiet()
    except Exception:
        pass
    try:
        import mine_session
        mine_session.mine(root_path, handoff=True)
    except Exception:
        try:
            _core.refresh_handoff(root_path, manifest)
        except Exception:
            pass
    print(f"  baseline untouched in {base}: {len(manifest['baseline'])} file(s)")
    try:
        lessons = _core.top_lessons(args.name, limit=3)
        if lessons:
            print("  lessons for this project type:")
            for lesson in lessons:
                print(f"    - [tag: {lesson['tag']}] {lesson['rule'][:150]}")
    except Exception:
        pass
    if prior_path is not None:
        try:
            hp = prior_path / "00_HANDOFF.md"
            if not hp.is_file():
                _core.refresh_handoff(prior_path)
            print(f"\n--- continued from: {prior_path.name} ({prior_path}) ---")
            print((hp.read_text(encoding="utf-8") if hp.is_file() else "").strip() or "_(no handoff written yet)_")
            print("--- end of prior handoff ---\n")
        except Exception as e:
            print(f"warning: could not read prior handoff: {e}", file=sys.stderr)
    if not args.no_badge:
        _core.print_badge(root_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
