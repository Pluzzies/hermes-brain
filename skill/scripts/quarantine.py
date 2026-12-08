#!/usr/bin/env python3
"""quarantine.py — cold storage for finished Hermes work (move only, never delete).

  quarantine.py --from <dir> [--category runners|tooling|exports|misc|all] --dry-run
  quarantine.py --from <dir> --category runners --apply
  quarantine.py --restore <item-name> [--batch hermes-YYYYMMDD]
  quarantine.py --list

The manifest, _MOVED.md and _README.md are written BEFORE the first move, so an interrupted
run still leaves a complete record of every item and its original path.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _core  # noqa: E402

CATEGORIES = ("runners", "tooling", "exports", "misc", "deliverables")
PATTERNS = {
    "runners": [r"-run-", r"[_-]R[234](?:\b|_)", r"canary", r"acceptance", r"^zipsrc",
                r"^session-review", r"^refl_check"],
    "exports": [r"^hermes_session", r"\.export\.json$", r"^skillfix_", r"^skill_tree_",
                r"^master_action_", r"^engine_"],
    "tooling": [r"\.patch$", r"protocol", r"mcp[-_]?stub", r"^__pycache__$", r"skills?[-_]?bundle",
                r"overnight", r"^tools?[-_]"],
    "misc": [r"^(chk|arr|refl|rot)_", r"decompil", r"jadx", r"generated", r"^debug"],
}
MANIFEST = "_MANIFEST.json"
INSTALLER_EXTS = {".exe", ".msi", ".msix", ".dmg", ".pkg", ".deb", ".appimage"}
HERMES_INSTALLER_RE = re.compile(r"^hermes[-_. ]?(setup|installer)", re.I)
# Ledger/metadata files only - NOT every underscore-prefixed item (_probe_x.png is a real item).
LEDGER_RE = re.compile(r"^_(manifest\.json|moved\.md|readme\.md|pass\d*\.json)(\.bak-.*)?$", re.I)
README = "_README.md"
MOVED = "_MOVED.md"


QROOT_OVERRIDE: pathlib.Path | None = None


def qroot() -> pathlib.Path:
    return QROOT_OVERRIDE or (_core.brain_root() / "_quarantine")


def batch_name(now: datetime.datetime | None = None) -> str:
    return f"hermes-{(now or datetime.datetime.now()).strftime('%Y%m%d')}"


def classify(name: str) -> str | None:
    for bucket in ("runners", "exports", "tooling", "misc"):
        for pat in PATTERNS[bucket]:
            if re.search(pat, name, re.I):      # case-insensitive: *_R3* must match R3, not only r3
                return bucket
    return None


def is_reparse(p: pathlib.Path) -> bool:
    """Symlink, junction or any other reparse point: never counted, never followed."""
    try:
        if p.is_symlink():
            return True
        if hasattr(p, "is_junction") and p.is_junction():
            return True
        st = p.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)   # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return True


def stat_item(p: pathlib.Path) -> tuple[int, int, float]:
    """Files/bytes/mtime of one item. Nested content counts into the item; junctions are pruned."""
    if p.is_file():
        st = p.stat()
        return 1, st.st_size, st.st_mtime
    files = size = 0
    mtime = 0.0
    for dp, dn, fn in os.walk(p, followlinks=False):
        base = pathlib.Path(dp)
        dn[:] = [d for d in dn if not is_reparse(base / d)]
        for n in fn:
            f = base / n
            try:
                if is_reparse(f):
                    continue
                st = f.stat()
            except OSError:
                continue
            files += 1
            size += st.st_size
            mtime = max(mtime, st.st_mtime)
    return files, size, mtime


def plan_apply(src_dir: pathlib.Path, category: str, allow_installers: bool = False) -> tuple[list[dict], list[str]]:
    plan: list[dict] = []
    installers_skipped: list[str] = []
    brain = _core.brain_root().resolve()
    q = qroot().resolve()
    for entry in sorted(src_dir.iterdir()):
        if entry.name.startswith("."):
            continue
        try:
            rp = entry.resolve()
        except OSError:
            continue
        if rp == brain or rp == q or q in rp.parents:
            continue                      # the Brain and cold storage are never items
        if entry.is_file() and entry.suffix.lower() in INSTALLER_EXTS and not HERMES_INSTALLER_RE.match(entry.name):
            if not allow_installers:
                installers_skipped.append(entry.name)   # third-party app installer: never auto-moved
                continue
        cat = classify(entry.name)
        if cat is None:
            continue
        if category != "all" and cat != category:
            continue
        files, size, mtime = stat_item(entry)
        plan.append({
            "name": entry.name, "category": cat, "src": str(entry),
            "files": files, "bytes": size, "mtime": mtime,
            "moved_to": None, "restored": False,
        })
    return plan, installers_skipped


def build_counts(items: list[dict]) -> dict:
    by_cat: dict[str, dict] = {}
    for it in items:
        c = by_cat.setdefault(it.get("category") or "unknown", {"items": 0, "files": 0, "bytes": 0})
        c["items"] += 1
        c["files"] += int(it.get("files") or 0)
        c["bytes"] += int(it.get("bytes") or 0)
    return {
        "items": len(items),
        "files": sum(int(i.get("files") or 0) for i in items),
        "bytes": sum(int(i.get("bytes") or 0) for i in items),
        "by_category": by_cat,
    }


def write_batch_docs(batch: pathlib.Path, source: str, items: list[dict], state: str) -> None:
    now = datetime.datetime.now().isoformat(timespec="seconds")
    mpath = batch / MANIFEST
    existing = {}
    if mpath.is_file():
        try:
            existing = json.loads(mpath.read_text(encoding="utf-8"))
        except ValueError:
            existing = {}
    merged = {i["name"]: i for i in existing.get("items", []) if "name" in i}
    for it in items:
        merged[it["name"]] = it
    all_items = sorted(merged.values(), key=lambda x: x["name"].lower())
    manifest = {
        "created": existing.get("created") or now,
        "updated": now,
        "state": state,
        "source": source,
        "items": all_items,
        "totals": {
            "items": len(all_items),
            "files": sum(int(i.get("files") or 0) for i in all_items),
            "bytes": sum(int(i.get("bytes") or 0) for i in all_items),
        },
        "counts": build_counts(all_items),
        "missing": existing.get("missing", []),
    }
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Moved Hermes items — {batch.name}", "",
             "Everything here was moved out of the source folder to keep the Brain's intake from",
             "re-mining completed work. Nothing was deleted. Original paths are in `_MANIFEST.json`.", ""]
    for it in all_items:
        lines.append(f"- `{it['category']}/{it['name']}`  ({int(it.get('files') or 0):,} files, "
                     f"{int(it.get('bytes') or 0)/1e6:.1f} MB)")
    (batch / MOVED).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (batch / README).write_text(
        "# Quarantine — Hermes run workspaces\n\n"
        f"Moved from `{source}` on {batch.name.replace('hermes-', '')[:4]}-"
        f"{batch.name.replace('hermes-', '')[4:6]}-{batch.name.replace('hermes-', '')[6:]} because they were\n"
        "agent work products, not deliverables. Kept out of `sessions/` so `audit.py` and\n"
        "`brain_sync.py` never treat them as capsules.\n\n"
        "Restore one item with:\n\n```bash\n"
        "python scripts/quarantine.py --restore <item-name> --batch " + batch.name + "\n```\n",
        encoding="utf-8")


def guard_source(src_dir: pathlib.Path, category: str, allow_deliverables: bool) -> None:
    brain = _core.brain_root().resolve()
    sessions = _core.sessions_root().resolve()
    try:
        src = src_dir.resolve()
    except OSError:
        sys.exit(f"error: cannot resolve {src_dir}")
    if src == brain or src == sessions or sessions in src.parents:
        sys.exit(f"error: refusing {src} — quarantine never sources from the Brain's sessions")
    if (src / "_manifest.json").exists():
        sys.exit(f"error: refusing {src} — it contains a capsule manifest")
    if category == "deliverables" and not allow_deliverables:
        sys.exit("error: --category deliverables needs --allow-deliverables (deliverables are never auto-moved)")
    q = qroot().resolve()
    if q in src.parents:
        sys.exit(f"error: refusing {src} — it is already inside the quarantine")


def cmd_dry(src_dir: pathlib.Path, category: str, allow_installers: bool = False) -> int:
    items, installers = plan_apply(src_dir, category, allow_installers)
    rows = {}
    for it in items:
        rows.setdefault(it["category"], [0, 0, 0])
        rows[it["category"]][0] += 1
        rows[it["category"]][1] += it["files"]
        rows[it["category"]][2] += it["bytes"]
    skipped = [e.name for e in src_dir.iterdir() if e.is_dir() and classify(e.name) is None]
    print(f"dry-run: {src_dir} | category={category}")
    print(f"{'bucket':12} {'items':>6} {'files':>8} {'MB':>10}")
    for cat in ("runners", "tooling", "exports", "misc"):
        if cat in rows:
            n, f, b = rows[cat]
            print(f"{cat:12} {n:6d} {f:8,d} {b/1e6:10.1f}")
    total_items = sum(v[0] for v in rows.values())
    total_bytes = sum(v[2] for v in rows.values())
    print(f"{'TOTAL':12} {total_items:6d} {sum(v[1] for v in rows.values()):8,d} {total_bytes/1e6:10.1f}")
    if installers:
        print(f"\nthird-party app installers skipped ({len(installers)}): {', '.join(installers[:5])}"
              f"{' …' if len(installers) > 5 else ''}  (--allow-installers to move)")
    if skipped:
        print(f"\nunclassified (never moved): {len(skipped)}")
        for s in skipped[:10]:
            print("   ", s)
    print("\nno files were moved")
    return 0


def cmd_apply(src_dir: pathlib.Path, category: str, allow_installers: bool = False) -> int:
    items, installers = plan_apply(src_dir, category, allow_installers)
    if installers:
        print(f"skipped {len(installers)} third-party installer(s): {', '.join(installers[:5])}")
    if not items:
        print("nothing to move")
        return 0
    batch = qroot() / batch_name()
    for cat in CATEGORIES:
        (batch / cat).mkdir(parents=True, exist_ok=True)
    existing_pass = 0
    mpath = batch / MANIFEST
    if mpath.is_file():
        try:
            prev = json.loads(mpath.read_text(encoding="utf-8"))
            existing_pass = max([int(i.get("pass") or 0) for i in prev.get("items", [])] or [0])
        except (OSError, ValueError):
            existing_pass = 0
    this_pass = existing_pass + 1
    for it in items:
        it["pass"] = this_pass
    write_batch_docs(batch, str(src_dir), items, state="planned")
    print(f"manifest written before any move: {batch / MANIFEST}")

    moved, failed = 0, []
    for it in items:
        src = pathlib.Path(it["src"])
        dest = batch / it["category"] / it["name"]
        try:
            if dest.exists():
                failed.append((it["name"], "destination exists"))
                continue
            shutil.move(str(src), str(dest))
            it["moved_to"] = str(dest)
            moved += 1
        except OSError as e:
            failed.append((it["name"], str(e)))
    write_batch_docs(batch, str(src_dir), items, state="complete")
    tot = sum(int(i.get("bytes") or 0) for i in items if i.get("moved_to"))
    print(f"moved {moved} item(s), {tot/1e9:.2f} GB -> {batch}")
    if failed:
        print(f"FAILED {len(failed)}:")
        for n, why in failed[:10]:
            print("   ", n, "|", why)
    return 0 if not failed else 1


def resolve_batch(name: str | None) -> pathlib.Path:
    """--batch, or the only batch that exists. More than one batch without --batch fails closed."""
    root = qroot()
    batches = sorted(p for p in root.iterdir() if p.is_dir() and (p / MANIFEST).is_file()) if root.is_dir() else []
    if name:
        p = root / name
        if not (p / MANIFEST).is_file():
            sys.exit(f"error: no batch named {name!r} under {root}")
        return p
    if not batches:
        sys.exit(f"error: no quarantine batch under {root}")
    if len(batches) > 1:
        names = ", ".join(b.name for b in batches)
        sys.exit(f"error: {len(batches)} batches exist ({names}) — pass --batch <name>; ambiguity is never resolved by guessing")
    return batches[0]


def rescan_batch(batch: pathlib.Path) -> dict:
    """Rebuild the ledger from disk: exact files/bytes, out-of-band items added, vanished ones dropped.

    Metadata only — nothing is moved or deleted. The manifest is replaced atomically after a
    timestamped backup, under the same file lock --apply uses.
    """
    mpath = batch / MANIFEST
    data = json.loads(mpath.read_text(encoding="utf-8"))
    known = {str(i.get("name")): i for i in data.get("items", []) if i.get("name")}

    active: list[dict] = []
    seen: set[str] = set()
    ledger_skipped = 0
    reparse_skipped = 0
    for cat in CATEGORIES:
        cdir = batch / cat
        if not cdir.is_dir():
            continue
        for entry in sorted(cdir.iterdir()):
            if LEDGER_RE.match(entry.name):
                ledger_skipped += 1          # _MANIFEST.json / _PASS*.json / _MOVED.md / _README.md only
                continue
            if is_reparse(entry):
                reparse_skipped += 1
                continue
            files, size, mtime = stat_item(entry)
            rec = dict(known.get(entry.name) or {})
            rec.update({
                "name": entry.name,
                "category": cat,
                "moved_to": str(entry),
                "files": files,
                "bytes": size,
                "mtime": mtime,
                "state": "quarantined",
            })
            rec["original_path"] = rec.get("original_path") or rec.get("src")
            rec.setdefault("src", rec.get("original_path"))
            if "pass" not in rec:
                rec["pass"] = None
                rec["provenance"] = rec.get("provenance") or "unknown"   # out-of-band: never invent a path
            active.append(rec)
            seen.add(entry.name)

    carried_restored = []
    dropped = []
    for name, rec in known.items():
        if name in seen:
            continue
        if rec.get("state") in {"restored", "moved_to_provenance"} or rec.get("restored"):
            rec["state"] = rec.get("state") or "restored"
            carried_restored.append(rec)
        else:
            dropped.append(name)

    all_items = active + carried_restored
    counts = build_counts(active)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = mpath.with_name(mpath.name + f".bak-{ts}")
    shutil.copy2(mpath, backup)
    data["items"] = sorted(all_items, key=lambda i: (str(i.get("category")), str(i.get("name")).lower()))
    data["counts"] = counts
    data["totals"] = {"items": counts["items"], "files": counts["files"], "bytes": counts["bytes"]}
    data["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
    data["rescan"] = {"at": data["updated"], "added": len(active) - len([i for i in active if i["name"] in known]),
                      "dropped": len(dropped), "restored_kept": len(carried_restored),
                      "ledger_files_skipped": ledger_skipped, "reparse_skipped": reparse_skipped}
    with _core.file_lock(mpath):
        tmp = mpath.with_name(mpath.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, mpath)
    return {"batch": batch.name, "counts": counts, "added": data["rescan"]["added"], "dropped": dropped,
            "restored_kept": len(carried_restored), "ledger_skipped": ledger_skipped,
            "reparse_skipped": reparse_skipped, "backup": str(backup)}


def cmd_rescan(batch_arg: str | None) -> int:
    batch = resolve_batch(batch_arg)
    res = rescan_batch(batch)
    c = res["counts"]
    print(f"rescan {res['batch']}: {c['items']} item(s), {c['files']:,} file(s), {c['bytes']/1e9:.2f} GB")
    for cat, v in sorted(c["by_category"].items()):
        print(f"  {cat:12} {v['items']:4d} items  {v['files']:8,d} files  {v['bytes']/1e9:7.2f} GB")
    print(f"  added out-of-band: {res['added']} | dropped vanished: {len(res['dropped'])} | "
          f"restored kept: {res['restored_kept']}")
    print(f"  ledger files counted: 0 (skipped {res['ledger_skipped']}) | reparse points skipped: {res['reparse_skipped']}")
    print(f"  ledger: {batch / MANIFEST}  (backup: {pathlib.Path(res['backup']).name})")
    if res["dropped"]:
        for d in res["dropped"][:5]:
            print("   dropped:", d)
    return 0


def load_batches() -> list[tuple[pathlib.Path, dict]]:
    out = []
    root = qroot()
    if not root.is_dir():
        return out
    for b in sorted(root.iterdir()):
        mp = b / MANIFEST
        if b.is_dir() and mp.is_file():
            try:
                out.append((b, json.loads(mp.read_text(encoding="utf-8"))))
            except ValueError:
                continue
    return out


def cmd_list() -> int:
    batches = load_batches()
    if not batches:
        print("quarantine is empty")
        return 0
    for b, m in batches:
        t = m.get("totals") or {}
        items = m.get("items", [])
        nb = t.get("bytes") or sum(int(i.get("bytes") or 0) for i in items)
        print(f"{b.name}: {len(items)} item(s), {sum(int(i.get('files') or 0) for i in items):,} file(s), "
              f"{nb/1e9:.2f} GB")
        for i in items[:10]:
            print(f"   {i.get('category','?'):10} {i.get('name')}")
        if len(items) > 10:
            print(f"   … {len(items)-10} more")
    return 0


def cmd_restore(name: str, batch_name_arg: str | None) -> int:
    batches = load_batches()
    if not batches:
        sys.exit("error: no quarantine batches")
    if batch_name_arg:
        batches = [(b, m) for b, m in batches if b.name == batch_name_arg]
        if not batches:
            sys.exit(f"error: no batch named {batch_name_arg!r}")
    elif len(batches) > 1:
        sys.exit(f"error: {len(batches)} batches — pass --batch <name> so the restore target is unambiguous")
    for b, m in batches:
        for it in m.get("items", []):
            if it.get("name") != name:
                continue
            dest = pathlib.Path(it.get("moved_to") or (b / it.get("category", "") / name))
            orig = pathlib.Path(it.get("src") or "")
            if not dest.exists():
                sys.exit(f"error: quarantined copy missing: {dest}")
            if not str(orig):
                sys.exit("error: manifest has no original path for this item")
            if orig.exists():
                sys.exit(f"error: refusing to overwrite existing path: {orig}")
            orig.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(orig))
            it["restored"] = True
            it["state"] = "restored"          # stays in the ledger so totals remain explainable
            it["restored_at"] = datetime.datetime.now().isoformat(timespec="seconds")
            (b / MANIFEST).write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"restored {name} -> {orig}")
            return 0
    sys.exit(f"error: no item named {name!r} in {batch_name_arg or 'any batch'}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Cold storage for finished Hermes work (move only)")
    ap.add_argument("--from", dest="src", default=None, help="folder to classify (usually ~/Downloads)")
    ap.add_argument("--category", default="all", choices=[*CATEGORIES, "all"])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", default=None, metavar="ITEM")
    ap.add_argument("--batch", default=None)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--allow-deliverables", action="store_true")
    ap.add_argument("--allow-installers", action="store_true",
                    help="move third-party app installers too (default: skipped, Hermes setup exes always allowed)")
    ap.add_argument("--rescan", action="store_true",
                    help="metadata-only: rebuild the batch ledger from disk (never moves or deletes)")
    ap.add_argument("--quarantine-root", default=None,
                    help="override the quarantine root (tests / alternate brains)")
    args = ap.parse_args()
    if args.quarantine_root:
        global QROOT_OVERRIDE
        QROOT_OVERRIDE = pathlib.Path(args.quarantine_root).expanduser().resolve()

    if args.rescan:
        return cmd_rescan(args.batch)
    if args.list:
        return cmd_list()
    if args.restore:
        return cmd_restore(args.restore, args.batch)
    if not args.src:
        ap.print_help()
        return 2
    src = pathlib.Path(args.src).expanduser().resolve()
    if not src.is_dir():
        sys.exit(f"error: not a directory: {src}")
    guard_source(src, args.category, args.allow_deliverables)
    if args.apply:
        return cmd_apply(src, args.category, args.allow_installers)
    return cmd_dry(src, args.category, args.allow_installers)


if __name__ == "__main__":
    sys.exit(main())
