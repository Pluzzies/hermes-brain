# Atomically move, rename, or --supersede deliverables, sync vault, and rebuild 00_README.md.
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402


def inside(root: str, path: str) -> bool:
    r = os.path.abspath(root)
    p = os.path.abspath(path)
    return os.path.commonpath([r, p]) == r and p != r


def next_superseded_rel(root_path: pathlib.Path, live_rel: str) -> str:
    p = pathlib.PurePosixPath(live_rel)
    stem, suffix = p.stem, p.suffix
    ver = 1
    while True:
        cand = f"_superseded/{stem}__superseded_v{ver}{suffix}"
        if not (root_path / cand).exists():
            return cand
        ver += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=None, help="run folder path (optional when session is bound)")
    ap.add_argument("--move", action="append", default=[], metavar="OLD|NEW", help="move/rename inside run root")
    ap.add_argument(
        "--supersede",
        action="append",
        default=[],
        metavar="LIVE_REL|NEW_REL",
        help="archive LIVE_REL into _superseded/ and promote NEW_REL into LIVE_REL atomically",
    )
    ap.add_argument("--plan", help="JSON file of move rows (old, new, optional reason)")
    ap.add_argument("--reason", default="")
    ap.add_argument("--noop", action="store_true", help="rebuild 00_README.md only")
    ap.add_argument("--no-auto-mine", action="store_true")
    ap.add_argument("--session", default=None)
    args = ap.parse_args()

    root_path = _core.require_run_root(args.root, args.session)
    root = str(root_path)
    mpath = root_path / "_manifest.json"

    mine_info = None if args.no_auto_mine else _core.auto_delta_mine_into_capsule(root_path, args.session)
    latest_vref = (mine_info or {}).get("latest_vault_ref")
    latest_rowid = (mine_info or {}).get("last_rowid")

    moves: list[tuple[str, str, str]] = []
    for item in args.move:
        if "|" not in item:
            sys.exit(f"error: --move needs OLD|NEW, got {item!r}")
        old_s, new_s = item.split("|", 1)
        moves.append((old_s.strip(), new_s.strip(), args.reason))
    if args.plan:
        for row in json.loads(pathlib.Path(args.plan).read_text(encoding="utf-8")):
            r_old, r_new, *r_rest = row
            r_why = next(iter(r_rest), args.reason)
            moves.append((r_old, r_new, r_why))

    supersedes: list[tuple[str, str, str]] = []
    for item in args.supersede:
        if "|" not in item:
            sys.exit(f"error: --supersede needs LIVE_REL|NEW_REL, got {item!r}")
        live_s, repl_s = item.split("|", 1)
        supersedes.append((live_s.strip(), repl_s.strip(), args.reason or "superseded by newer revision"))

    if not moves and not supersedes and not args.noop:
        sys.exit("error: pass --move, --supersede, --plan, or --noop")

    now_iso = datetime.datetime.now().isoformat(timespec="seconds")
    with _core.file_lock(mpath):
        m = json.loads(mpath.read_text(encoding="utf-8"))

        # Sync any newly auto-mined _notes/vault/ files into manifest
        vbase = root_path / "_notes" / "vault"
        if vbase.exists():
            known_map = {e["path"]: e for e in m.get("files", [])}
            for vp in sorted(vbase.rglob("*")):
                if not vp.is_file() or vp.name.endswith(".lock") or vp.name.startswith("."):
                    continue
                rel_v = vp.resolve().relative_to(root_path).as_posix()
                st_v = vp.stat()
                if rel_v not in known_map:
                    m["files"].append({
                        "path": rel_v,
                        "md5": _core.fast_md5(vp),
                        "bytes": st_v.st_size,
                        "mtime_ns": st_v.st_mtime_ns,
                        "added": now_iso,
                        "purpose": _core.default_vault_purpose(rel_v, vp.name),
                        "status": "live",
                    })
                else:
                    ev_entry = known_map[rel_v]
                    if ev_entry.get("bytes") != st_v.st_size or ev_entry.get("mtime_ns") != st_v.st_mtime_ns:
                        ev_entry["md5"] = _core.fast_md5(vp)
                        ev_entry["bytes"] = st_v.st_size
                        ev_entry["mtime_ns"] = st_v.st_mtime_ns

        # 1. Execute atomic --supersede operations first
        for live_rel, repl_rel, reason in supersedes:
            r_live = live_rel.replace("\\", "/")
            r_repl = repl_rel.replace("\\", "/")
            p_live = os.path.join(root, r_live)
            p_repl = os.path.join(root, r_repl)
            if not inside(root, p_live) or not inside(root, p_repl):
                sys.exit(f"error: --supersede path escapes run root: {live_rel} | {repl_rel}")
            if not os.path.exists(p_live):
                sys.exit(f"error: live file to supersede does not exist: {r_live}")
            if not os.path.exists(p_repl):
                sys.exit(f"error: replacement file does not exist: {r_repl}")
            if os.path.abspath(p_live) == os.path.abspath(p_repl):
                sys.exit("error: --supersede LIVE and NEW are the same path")
            if not os.path.isfile(p_repl):
                sys.exit(f"error: replacement is not a regular file: {r_repl}")

            arch_rel = next_superseded_rel(root_path, r_live)
            p_arch = os.path.join(root, arch_rel)
            os.makedirs(os.path.dirname(p_arch), exist_ok=True)
            os.replace(p_live, p_arch)
            os.replace(p_repl, p_live)

            inherited_purpose = ""
            files_by_path = {e["path"]: e for e in m.get("files", [])}
            if r_live in files_by_path:
                old_e = files_by_path[r_live]
                inherited_purpose = old_e.get("purpose") or ""
                old_e["path"] = arch_rel
                old_e["status"] = "superseded"

            st_new = os.stat(p_live)
            if r_repl in files_by_path:
                new_e = files_by_path[r_repl]
                new_e["path"] = r_live
                new_e["status"] = "live"
                new_e["md5"] = _core.fast_md5(p_live)
                new_e["bytes"] = st_new.st_size
                new_e["mtime_ns"] = st_new.st_mtime_ns
                if not new_e.get("purpose") and inherited_purpose:
                    new_e["purpose"] = inherited_purpose
                if latest_vref:
                    new_e["vault_ref"] = latest_vref
                if latest_rowid is not None:
                    new_e["produced_at_rowid"] = latest_rowid
            else:
                entry = {
                    "path": r_live,
                    "md5": _core.fast_md5(p_live),
                    "bytes": st_new.st_size,
                    "mtime_ns": st_new.st_mtime_ns,
                    "added": now_iso,
                    "purpose": inherited_purpose or "Updated deliverable",
                    "status": "live",
                }
                if latest_vref:
                    entry["vault_ref"] = latest_vref
                if latest_rowid is not None:
                    entry["produced_at_rowid"] = latest_rowid
                m["files"].append(entry)

            m.setdefault("events", []).append({
                "ts": now_iso,
                "action": "supersede",
                "from": r_live,
                "to": arch_rel,
                "reason": f"{reason} (replaced by {r_repl})",
            })

        # 2. Validate & execute standard --move operations
        seen_dst: set[str] = set()
        for src, dst, _ in moves:
            sp, dp = os.path.join(root, src), os.path.join(root, dst)
            if not inside(root, sp) or not inside(root, dp):
                sys.exit(f"error: path escapes run root: {src} -> {dst}")
            if not os.path.exists(sp):
                sys.exit(f"error: missing source {src}")
            if os.path.exists(dp) or os.path.abspath(dp) in seen_dst:
                sys.exit(f"error: destination exists or collides in batch: {dst}")
            seen_dst.add(os.path.abspath(dp))

        for src, dst, reason in moves:
            sp, dp = os.path.join(root, src), os.path.join(root, dst)
            os.makedirs(os.path.dirname(dp), exist_ok=True)
            os.replace(sp, dp)
            r_src, r_dst = src.replace("\\", "/"), dst.replace("\\", "/")
            for e in m.get("files", []):
                if e["path"] == r_src:
                    e["path"] = r_dst
                    e["status"] = "superseded" if r_dst.startswith("_superseded/") else "live"
            m.setdefault("events", []).append({
                "ts": now_iso,
                "action": "move" if os.path.dirname(r_src) != os.path.dirname(r_dst) else "rename",
                "from": r_src,
                "to": r_dst,
                "reason": reason,
            })

        m["files"].sort(key=lambda e: e["path"])
        m["updated"] = now_iso
        _core.atomic_write_json(mpath, m)
        _core.rebuild_capsule_readme(root, m)

    print(f"{len(supersedes)} supersede(s), {len(moves)} move(s) logged; README rebuilt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
