# Sweep session exports, delta-mine embedded vault, register files, and stamp vault_ref provenance.
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

def _brain_sync_after_register() -> None:
    """Fail-open: refresh the Hermes Brain map after a clean register; never breaks it."""
    try:
        import subprocess
        script = pathlib.Path(__file__).resolve().parent / "brain_sync.py"
        if not script.exists():
            return
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run(
            [sys.executable or "python", str(script), "--quiet"],
            env=env, capture_output=True, text=True, timeout=60,
        )
    except Exception:
        pass


def _mine_after_register(root_path: pathlib.Path) -> None:
    """Fail-open: refresh 00 - Inputs/, _context/ and 00_HANDOFF.md after a clean register."""
    try:
        import mine_session
        mine_session.mine(root_path)
    except Exception:
        try:
            _core.refresh_handoff(root_path)
        except Exception:
            pass



SKIP = {"_manifest.json", "00_README.md", "00_HANDOFF.md"}
EXCLUDE_DIRS = {"_workspace"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=None, help="run folder path (optional when session is bound)")
    ap.add_argument("--purpose", action="append", default=[], metavar="PATH=TEXT", help="one-line purpose (repeatable)")
    ap.add_argument("--sweep", default=None, metavar="SECTION_DIR", help="safely move tool-verified session files from base into SECTION_DIR")
    ap.add_argument("--rehash", action="store_true", help="recompute MD5 even when bytes+mtime_ns match")
    ap.add_argument("--no-auto-mine", action="store_true", help="skip automatic state.db -> _notes/vault delta mine")
    ap.add_argument("--session", default=None)
    ap.add_argument("--no-badge", action="store_true", help="suppress the one-line Brain status badge")
    args = ap.parse_args()

    root_path = _core.require_run_root(args.root, args.session)
    root = str(root_path)
    mpath = root_path / "_manifest.json"

    mine_info = None if args.no_auto_mine else _core.auto_delta_mine_into_capsule(root_path, args.session)
    latest_vref = (mine_info or {}).get("latest_vault_ref")
    latest_rowid = (mine_info or {}).get("last_rowid")

    purposes: dict[str, str] = {}
    for item in args.purpose:
        if "=" not in item:
            sys.exit(f"error: --purpose needs PATH=TEXT, got {item!r}")
        k, v = item.split("=", 1)
        purposes[k.replace("\\", "/").lstrip("/")] = v.strip()

    swept_count = 0
    with _core.file_lock(mpath):
        m = json.loads(mpath.read_text(encoding="utf-8"))
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")

        # Optional surgical --sweep from parent base directory
        if args.sweep:
            sec = args.sweep.strip().strip("/\\")
            if not sec or sec.split("/")[0] == ".." or ".." in pathlib.PurePosixPath(sec).parts:
                sys.exit(f"error: --sweep section escapes the run root: {args.sweep!r}")
            sec_dir = root_path / sec
            sec_dir.mkdir(parents=True, exist_ok=True)
            base_dir = root_path.parent
            baseline_names = {b["name"] for b in m.get("baseline", [])}
            foreign_names = set(m.get("foreign", []))
            chain = _core.session_lineage(args.session)
            sess_ts = _core.session_started_ts(chain)
            written_names = _core.session_written_basenames(chain)

            for fname in sorted(os.listdir(base_dir)):
                fp = base_dir / fname
                if not fp.is_file() or fname in baseline_names or fname in foreign_names:
                    continue
                try:
                    mtime = fp.stat().st_mtime
                except OSError:
                    continue
                if sess_ts is not None and mtime >= (sess_ts - 5.0) and fname in written_names:
                    dst = sec_dir / fname
                    if not dst.exists():
                        os.replace(fp, dst)
                        swept_count += 1
                        m.setdefault("events", []).append({
                            "ts": now_iso,
                            "action": "sweep",
                            "from": f"(base)/{fname}",
                            "to": f"{sec}/{fname}".replace("\\", "/"),
                            "reason": "Swept verified session export into capsule section",
                        })

        known = {e["path"]: e for e in m.get("files", [])}
        seen: set[str] = set()
        added = changed = 0
        touched_deliverables: list[str] = []

        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in EXCLUDE_DIRS]
            for name in fn:
                if name in SKIP or name.endswith(".lock") or (name.startswith(".") and name.endswith(".tmp")):
                    continue
                full = os.path.join(dp, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rel = os.path.relpath(full, root).replace("\\", "/")
                seen.add(rel)
                is_vault = rel.startswith("_notes/vault/")
                entry = known.get(rel)
                if entry is None:
                    digest = _core.fast_md5(full)
                    purp = purposes.get(rel) or _core.default_vault_purpose(rel, name)
                    entry = {
                        "path": rel,
                        "md5": digest,
                        "bytes": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "added": now_iso,
                        "purpose": purp,
                        "status": "superseded" if rel.startswith("_superseded/") else "live",
                    }
                    if not is_vault and latest_vref:
                        entry["vault_ref"] = latest_vref
                        touched_deliverables.append(rel)
                    if not is_vault and latest_rowid is not None:
                        entry["produced_at_rowid"] = latest_rowid
                    m["files"].append(entry)
                    known[rel] = entry
                    added += 1
                else:
                    same = (
                        not args.rehash
                        and entry.get("md5")
                        and entry.get("bytes") == st.st_size
                        and entry.get("mtime_ns") == st.st_mtime_ns
                    )
                    digest = entry["md5"] if same else _core.fast_md5(full)
                    if entry.get("md5") != digest or entry.get("bytes") != st.st_size:
                        entry["md5"] = digest
                        entry["bytes"] = st.st_size
                        changed += 1
                        if not is_vault and latest_vref:
                            entry["vault_ref"] = latest_vref
                            touched_deliverables.append(rel)
                        if not is_vault and latest_rowid is not None:
                            entry["produced_at_rowid"] = latest_rowid
                    entry["mtime_ns"] = st.st_mtime_ns
                    if rel in purposes:
                        entry["purpose"] = purposes[rel]
                    elif not entry.get("purpose"):
                        vp = _core.default_vault_purpose(rel, name)
                        if vp:
                            entry["purpose"] = vp
                    entry.pop("missing", None)

        missing = []
        for rel, entry in known.items():
            if rel not in seen:
                entry["missing"] = True
                missing.append(rel)

        m["files"].sort(key=lambda e: e["path"])
        m["updated"] = now_iso
        _core.atomic_write_json(mpath, m)
        _core.rebuild_capsule_readme(root, m)

    # Record deliverables_touched back into the open Million Vault volume digest for bidirectional lookup!
    if touched_deliverables and mine_info and mine_info.get("open_volume_path"):
        vp = pathlib.Path(mine_info["open_volume_path"])
        if vp.exists():
            try:
                vdata = _core.load_json_or_gz(vp)
                dig = vdata.setdefault("digest", {})
                existing_d = list(dig.get("deliverables_touched") or [])
                for rel_d in touched_deliverables:
                    if rel_d not in existing_d:
                        existing_d.append(rel_d)
                dig["deliverables_touched"] = existing_d
                if vp.name.endswith(".gz"):
                    _core.atomic_write_gzip_json(vp, vdata)
                else:
                    _core.atomic_write_json(vp, vdata)
                rel_vp = vp.resolve().relative_to(root_path.resolve()).as_posix()
                with _core.file_lock(mpath):
                    m2 = json.loads(mpath.read_text(encoding="utf-8"))
                    for e in m2.get("files", []):
                        if e["path"] == rel_vp:
                            st_v = vp.stat()
                            e["md5"] = _core.fast_md5(vp)
                            e["bytes"] = st_v.st_size
                            e["mtime_ns"] = st_v.st_mtime_ns
                    _core.atomic_write_json(mpath, m2)
            except Exception:
                pass

    blank = [
        e["path"]
        for e in m["files"]
        if not e.get("purpose") and not e["path"].startswith(("_notes/vault/", "_superseded/")) and not e.get("missing")
    ]
    print(f"registered: {len(m['files'])} files (+{added} new, {changed} changed, {swept_count} swept)")
    if missing:
        print(f"missing on disk: {len(missing)}")
    if blank:
        print(f"no purpose yet: {len(blank)}")
    if not missing:
        _brain_sync_after_register()
        _mine_after_register(root_path)
    if not args.no_badge:
        _core.print_badge(root_path)
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
