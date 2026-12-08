#!/usr/bin/env python3
"""skill_sync.py — 3-way, hash-tracked, lock-guarded Hermes <-> Brain skill mirror.

Mirror: <HERMES_HOME>/skills/  <->  <HERMES_BRAIN_ROOT>/_brain/hermes_memory/skills/

Contract
--------
* `_SYNC_MANIFEST.json` (written atomically) stores, per relative path, the last-synced
  baseline for BOTH sides as {md5, size, mtime_ns}. A stat pair that still matches the
  cached baseline short-circuits everything before any hashing, so a warm no-op run is
  a walk + stat pass (measured in milliseconds), never a re-hash.
* `_SYNC.lock` is a kernel lock (`_core.file_lock`: msvcrt on Windows, fcntl on POSIX)
  held around every read and every update of the manifest, so parallel Hermes sessions
  can never interleave writes to `_SYNC_MANIFEST.json`.
* Reconciliation is three-way (baseline vs Hermes vs Brain):
    1. changed only in Hermes  -> atomic copy Hermes -> Brain.
    2. changed only in Brain   -> validation gate -> backup -> atomic push Brain -> Hermes.
    3. both sides changed      -> fail closed: Hermes stays untouched, the Brain copy is
                                  preserved beside itself as `<file>.conflict-<ts>`, and the
                                  conflict is recorded + surfaced by status.py.
    4. deletions: Hermes-deleted -> the Brain mirror mirrors the delete. Brain-deleted ->
       live Hermes files are PRESERVED and re-mirrored unless `--prune-live` is passed.
* Pre-push validation gate (fail closed, per skill folder, before ANY write reaches Hermes):
  non-empty SKILL.md, YAML frontmatter carrying `name:`, every `.py` compiles, and for
  `hermes-brain` the body must stay <= 7,600 CRLF chars while `skills/.usage.json` keeps it pinned.
* Exclusions, both directions: __pycache__/.git/.venv/node_modules dirs; *.pyc, .DS_Store,
  Thumbs.db, *.bak*, *.tmp, *.conflict-*, .env*, *secret*, *token*, *credential* files.

CLI
---
  skill_sync.py [--dry-run] [--direction both|to-brain|to-hermes] [--prune-live]
                [--resolve-conflicts keep-hermes|keep-brain] [--quiet] [--json]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import py_compile
import re
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

MANIFEST_NAME = "_SYNC_MANIFEST.json"
LOCK_STEM = "_SYNC"            # _core.file_lock(<stem>) locks "<stem>.lock"
BRAIN_MD_BUDGET = 7600
_TMP = pathlib.Path(os.environ.get("TMPDIR") or tempfile.gettempdir())

EXCLUDED_DIR_NAMES = {"__pycache__", ".git", ".venv", "node_modules",
                      ".pytest_cache", ".mypy_cache", ".ruff_cache"}
EXCLUDED_FILE_NAMES = {".DS_Store", "Thumbs.db", ".usage.json"}
EXCLUDED_FILE_SUBSTR = (".bak", ".tmp", ".conflict-", ".pyc")
_EXCLUDED_NAME_RE = re.compile(r"(\.env|secret|token|credential)", re.IGNORECASE)

FRONTMATTER_NAME_RE = re.compile(r"(?m)^name:\s*\S+")


# ---------------------------------------------------------------- trees

def mirror_root(brain=None) -> pathlib.Path:
    root = pathlib.Path(brain) if brain else _core.brain_root()
    return root / "_brain" / "hermes_memory" / "skills"


def hermes_skills_root() -> pathlib.Path:
    return _core.hermes_home() / "skills"


def excluded_file(name: str) -> bool:
    if name in EXCLUDED_FILE_NAMES or name.startswith(LOCK_STEM):
        return True
    low = name.lower()
    if any(s in low for s in EXCLUDED_FILE_SUBSTR):
        return True
    return bool(_EXCLUDED_NAME_RE.search(low))


def _scandir_tree(root: pathlib.Path) -> tuple[dict[str, tuple[int, int]], set[str]]:
    """One os.scandir pass: ({rel: (size, mtime_ns)}, {dirs holding SKILL.md}).

    DirEntry.stat() is cached by the Windows directory scan, so this is materially faster
    than a per-file pathlib stat; dotted dirs and junk dirs are pruned before descending.
    """
    files: dict[str, tuple[int, int]] = {}
    skdirs: set[str] = set()

    def scan(dir_path: pathlib.Path, rel: str) -> None:
        try:
            entries = list(os.scandir(dir_path))
        except OSError:
            return
        for e in entries:
            name = e.name
            try:
                if e.is_dir(follow_symlinks=False):
                    if name in EXCLUDED_DIR_NAMES or name.startswith("."):
                        continue
                    scan(pathlib.Path(e.path), (rel + "/" + name) if rel else name)
                else:
                    if excluded_file(name):
                        continue
                    st = e.stat(follow_symlinks=False)
                    files[(rel + "/" + name) if rel else name] = (st.st_size, st.st_mtime_ns)
                    if name == "SKILL.md":
                        skdirs.add(rel)
            except OSError:
                continue

    if root.is_dir():
        scan(root, "")
    return files, skdirs


def walk_tree(root: pathlib.Path) -> dict[str, tuple[int, int]]:
    """rel posix path -> (size, mtime_ns), restricted to real skill subtrees.

    A path is mirrored only when one of its ancestor folders holds a SKILL.md, so Hermes
    bookkeeping (.hub caches, .locks, .archive, .usage.json, .curator_ledger.jsonl) never
    enters the Brain. Unreadable files are skipped.
    """
    files, skdirs = _scandir_tree(root)
    if "" in skdirs:
        return files
    out: dict[str, tuple[int, int]] = {}
    for rel, stat_pair in files.items():
        cur = ""
        for part in rel.split("/")[:-1]:
            cur = part if not cur else cur + "/" + part
            if cur in skdirs:
                out[rel] = stat_pair
                break
    return out


def skill_dirs(root: pathlib.Path) -> set[str]:
    """Relative posix dirs holding SKILL.md ('' when SKILL.md sits at the root)."""
    out: set[str] = set()
    if not root.is_dir():
        return out

    def scan(dir_path: pathlib.Path, rel: str) -> None:
        try:
            entries = list(os.scandir(dir_path))
        except OSError:
            return
        if any(e.name == "SKILL.md" for e in entries):
            out.add(rel)
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False) and \
                        e.name not in EXCLUDED_DIR_NAMES and not e.name.startswith("."):
                    scan(pathlib.Path(e.path), (rel + "/" + e.name) if rel else e.name)
            except OSError:
                continue

    scan(root, "")
    return out


def skill_dir_for(rel: str, root: pathlib.Path) -> str | None:
    """Nearest ancestor folder of `rel` that holds a SKILL.md, or None."""
    parts = rel.split("/")[:-1]
    while parts:
        cand = "/".join(parts)
        if (root / cand / "SKILL.md").is_file():
            return cand
        parts.pop()
    if (root / "SKILL.md").is_file():
        return ""
    return None


# ---------------------------------------------------------------- manifest

def empty_manifest() -> dict:
    return {"version": 1, "synced_at": None, "files": {}, "conflicts": {}, "last_run": None}


def load_manifest(path: pathlib.Path) -> dict:
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_manifest()
    if not isinstance(m, dict) or not isinstance(m.get("files"), dict):
        return empty_manifest()
    m.setdefault("conflicts", {})
    if not isinstance(m["conflicts"], dict):
        m["conflicts"] = {}
    m.setdefault("synced_at", None)
    m.setdefault("last_run", None)
    return m


def stat_eq(stat_tuple, rec) -> bool:
    if stat_tuple is None or not isinstance(rec, dict):
        return False
    return rec.get("size") == stat_tuple[0] and rec.get("mtime_ns") == stat_tuple[1]


def side_md5(root: pathlib.Path, rel: str, stat_tuple, rec_side) -> str | None:
    """md5 of one side; cached baseline reused when the stat pair still matches."""
    if stat_tuple is None:
        return None
    if isinstance(rec_side, dict) and rec_side.get("md5") and stat_eq(stat_tuple, rec_side):
        return str(rec_side["md5"])
    try:
        return _core.fast_md5(root / rel)
    except OSError:
        return None


def rec_for(root: pathlib.Path, rel: str, md5: str | None) -> dict | None:
    if md5 is None:
        return None
    try:
        st = (root / rel).stat()
    except OSError:
        return None
    return {"md5": md5, "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _fast_clean(man: dict, htree: dict, btree: dict) -> bool:
    files = man["files"]
    if set(files) != set(htree) | set(btree):
        return False
    for rel, rec in files.items():
        if not isinstance(rec, dict):
            return False
        if not stat_eq(htree.get(rel), rec.get("h")):
            return False
        if not stat_eq(btree.get(rel), rec.get("b")):
            return False
    return True


# ---------------------------------------------------------------- writes

def atomic_copy(src: pathlib.Path, dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def remove_file(path: pathlib.Path, stop: pathlib.Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    parent = path.parent
    while parent != stop and stop in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


# ---------------------------------------------------------------- validation gate

def _frontmatter(text: str) -> str | None:
    stripped = text.lstrip()
    if not stripped.startswith("---"):
        return None
    parts = stripped.split("---", 2)
    if len(parts) < 3:
        return None
    return parts[1]


def validate_skill(brain_skills: pathlib.Path, skill_rel: str, hermes_home: pathlib.Path) -> list[str]:
    """Fail-closed pre-push validation of one skill folder in the Brain mirror."""
    sdir = (brain_skills / skill_rel) if skill_rel else brain_skills
    label = skill_rel or "(skills root)"
    md = sdir / "SKILL.md"
    if not md.is_file():
        return [f"{label}: no SKILL.md in the skill folder"]
    try:
        raw = md.read_text(encoding="utf-8")
    except OSError as e:
        return [f"{label}: SKILL.md unreadable ({e})"]
    if not raw.strip():
        return [f"{label}: SKILL.md is empty"]

    errs: list[str] = []
    fm = _frontmatter(raw)
    if fm is None:
        errs.append(f"{label}: SKILL.md has no valid YAML frontmatter")
    elif not FRONTMATTER_NAME_RE.search(fm):
        errs.append(f"{label}: SKILL.md frontmatter has no `name:`")

    name = sdir.name or "hermes-brain"
    if fm is not None:
        m = re.search(r"(?m)^name:\s*(\S+)", fm)
        if m:
            name = m.group(1).strip()
    if name == "hermes-brain":
        parts = raw.split("---", 2)
        body = parts[2].lstrip("\r\n") if len(parts) >= 3 else raw
        crlf = len(body.replace("\r\n", "\n").replace("\n", "\r\n"))
        if crlf > BRAIN_MD_BUDGET:
            errs.append(f"hermes-brain: SKILL.md body is {crlf} CRLF chars (budget {BRAIN_MD_BUDGET})")
        usage = hermes_home / "skills" / ".usage.json"
        try:
            data = json.loads(usage.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        ent = data.get("hermes-brain")
        if isinstance(ent, dict) and not ent.get("pinned"):
            errs.append("hermes-brain: skills/.usage.json has it UNPINNED (pinned must stay true)")

    for py in sorted(sdir.rglob("*.py")):
        if any(part in EXCLUDED_DIR_NAMES for part in py.parts):
            continue
        cfile = _TMP / f"ssync-{os.getpid()}-{abs(hash(str(py))) % 10**9}.pyc"
        try:
            py_compile.compile(str(py), cfile=str(cfile), doraise=True)
        except py_compile.PyCompileError as e:
            first = (str(e).strip().splitlines() or ["compile error"])[0]
            errs.append(f"{label}: {py.name} does not compile: {first}")
        finally:
            if cfile.exists():
                try:
                    cfile.unlink()
                except OSError:
                    pass
    return errs


# ---------------------------------------------------------------- read state (status.py)

def read_state(brain=None) -> dict:
    broot = mirror_root(brain)
    initialized = (broot / MANIFEST_NAME).is_file()
    man = load_manifest(broot / MANIFEST_NAME) if initialized else empty_manifest()
    return {
        "initialized": initialized,
        "mirror": str(broot),
        "skills": len(skill_dirs(broot)),
        "files": len(walk_tree(broot)),
        "synced_at": man.get("synced_at"),
        "conflicts": len(man.get("conflicts") or {}),
    }


# ---------------------------------------------------------------- engine

def run(brain=None, hermes_skills=None, hermes_home=None, dry_run: bool = False,
        direction: str = "both", prune_live: bool = False, resolve_conflicts: str | None = None,
        quiet: bool = False) -> dict:
    t0 = time.perf_counter()
    brain_root = pathlib.Path(brain) if brain else _core.brain_root()
    hroot = pathlib.Path(hermes_skills) if hermes_skills else _core.hermes_home() / "skills"
    hhome = pathlib.Path(hermes_home) if hermes_home else _core.hermes_home()
    broot = brain_root / "_brain" / "hermes_memory" / "skills"
    broot.mkdir(parents=True, exist_ok=True)
    mpath = broot / MANIFEST_NAME
    ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    ts_slug = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = hhome / "backups" / f"skill-sync-{ts_slug}"

    actions: list[dict] = []
    errors: list[str] = []
    valid_cache: dict[str, list[str]] = {}
    state = {"changes": 0, "dirty": False, "backed_up": 0}

    def ensure_valid(rel: str) -> bool:
        srel = skill_dir_for(rel, broot)
        if srel is None:
            errors.append(f"{rel}: not inside a skill folder (no SKILL.md ancestor) - push refused")
            return False
        if srel not in valid_cache:
            errs = validate_skill(broot, srel, hhome)
            valid_cache[srel] = errs
            errors.extend(errs)
        return not valid_cache[srel]

    def backup_target(rel: str) -> None:
        tgt = hroot / rel
        if not tgt.is_file():
            return
        bk = backup_dir / rel
        bk.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tgt, bk)
        state["backed_up"] += 1

    with _core.file_lock(broot / LOCK_STEM):
        man = load_manifest(mpath)
        htree = walk_tree(hroot)
        btree = walk_tree(broot)

        if resolve_conflicts is None and not dry_run and direction == "both" and _fast_clean(man, htree, btree):
            res = _result(broot, man, actions, errors, t0, noop=True)
            res["skills"] = sum(1 for rel in htree if rel.endswith("SKILL.md"))
            return res

        # ---- explicit conflict resolution (runs before the normal pass)
        if resolve_conflicts:
            for rel in sorted(list(man["conflicts"])):
                rec = man["files"].get(rel) or {}
                h_md5 = side_md5(hroot, rel, htree.get(rel), rec.get("h"))
                b_md5 = side_md5(broot, rel, btree.get(rel), rec.get("b"))
                if resolve_conflicts == "keep-hermes":
                    if dry_run:
                        actions.append({"op": "resolve-keep-hermes", "rel": rel})
                        continue
                    if h_md5 is None:
                        remove_file(broot / rel, broot)
                        man["files"].pop(rel, None)
                    else:
                        atomic_copy(hroot / rel, broot / rel)
                        man["files"][rel] = {"h": rec_for(hroot, rel, h_md5),
                                             "b": rec_for(broot, rel, h_md5), "synced_at": ts}
                    man["conflicts"].pop(rel, None)
                    state["changes"] += 1
                    state["dirty"] = True
                    actions.append({"op": "resolve-keep-hermes", "rel": rel})
                else:  # keep-brain
                    if b_md5 is None:
                        man["conflicts"].pop(rel, None)
                        man["files"][rel] = {"h": rec_for(hroot, rel, h_md5),
                                             "b": None, "synced_at": ts} if h_md5 else None
                        if man["files"][rel] is None:
                            man["files"].pop(rel, None)
                        state["dirty"] = True
                        continue
                    if not ensure_valid(rel):
                        actions.append({"op": "resolve-keep-brain-REJECTED", "rel": rel})
                        continue
                    if dry_run:
                        actions.append({"op": "resolve-keep-brain", "rel": rel})
                        continue
                    backup_target(rel)
                    atomic_copy(broot / rel, hroot / rel)
                    man["files"][rel] = {"h": rec_for(hroot, rel, b_md5),
                                         "b": rec_for(broot, rel, b_md5), "synced_at": ts}
                    man["conflicts"].pop(rel, None)
                    state["changes"] += 1
                    state["dirty"] = True
                    actions.append({"op": "resolve-keep-brain", "rel": rel})
            htree = walk_tree(hroot)
            btree = walk_tree(broot)

        # ---- three-way reconciliation
        for rel in sorted(set(htree) | set(btree) | set(man["files"])):
            hstat, bstat = htree.get(rel), btree.get(rel)
            rec = man["files"].get(rel)
            hbase = rec.get("h") if isinstance(rec, dict) else None
            bbase = rec.get("b") if isinstance(rec, dict) else None
            h_md5 = side_md5(hroot, rel, hstat, hbase)
            b_md5 = side_md5(broot, rel, bstat, bbase)
            if (hstat is not None and h_md5 is None) or (bstat is not None and b_md5 is None):
                errors.append(f"{rel}: unreadable during sync - skipped")
                continue

            h_changed = (h_md5 != (hbase or {}).get("md5")) if h_md5 is not None else (hbase is not None)
            b_changed = (b_md5 != (bbase or {}).get("md5")) if b_md5 is not None else (bbase is not None)

            def set_rec(h=h_md5, b=b_md5) -> None:
                if h is None and b is None:
                    man["files"].pop(rel, None)
                else:
                    man["files"][rel] = {"h": rec_for(hroot, rel, h),
                                         "b": rec_for(broot, rel, b), "synced_at": ts}
                state["dirty"] = True

            def copy_h2b() -> None:
                if dry_run:
                    actions.append({"op": "copy-to-brain", "rel": rel})
                    state["changes"] += 1
                    return
                atomic_copy(hroot / rel, broot / rel)
                set_rec(h=h_md5, b=h_md5)
                state["changes"] += 1
                actions.append({"op": "copy-to-brain", "rel": rel})

            def delete_b(note: str) -> None:
                if dry_run:
                    actions.append({"op": f"delete-brain ({note})", "rel": rel})
                    state["changes"] += 1
                    return
                remove_file(broot / rel, broot)
                set_rec(h=h_md5, b=None)
                state["changes"] += 1
                actions.append({"op": f"delete-brain ({note})", "rel": rel})

            def push_b2h() -> None:
                if not ensure_valid(rel):
                    actions.append({"op": "push-REJECTED", "rel": rel})
                    return
                if dry_run:
                    actions.append({"op": "push-to-hermes", "rel": rel})
                    state["changes"] += 1
                    return
                backup_target(rel)
                atomic_copy(broot / rel, hroot / rel)
                set_rec(h=b_md5, b=b_md5)
                state["changes"] += 1
                actions.append({"op": "push-to-hermes", "rel": rel})

            def delete_h() -> None:
                if dry_run:
                    actions.append({"op": "delete-hermes (--prune-live)", "rel": rel})
                    state["changes"] += 1
                    return
                backup_target(rel)
                remove_file(hroot / rel, hroot)
                set_rec(h=None, b=b_md5)
                state["changes"] += 1
                actions.append({"op": "delete-hermes (--prune-live)", "rel": rel})

            def conflict(reason: str) -> None:
                if dry_run:
                    actions.append({"op": f"CONFLICT ({reason})", "rel": rel})
                    state["changes"] += 1
                    return
                if b_md5 is not None:
                    src = broot / rel
                    if src.is_file():
                        shutil.copy2(src, src.with_name(f"{src.name}.conflict-{ts_slug}"))
                man["conflicts"][rel] = {"ts": ts, "reason": reason,
                                         "hermes_md5": h_md5, "brain_md5": b_md5}
                set_rec()
                state["changes"] += 1
                actions.append({"op": f"CONFLICT ({reason}) - Hermes untouched", "rel": rel})

            # explicit one-way modes -------------------------------------------------
            if direction == "to-brain":
                if h_md5 is not None:
                    if b_md5 != h_md5:
                        copy_h2b()
                    elif rec is None or not stat_eq(hstat, hbase) or not stat_eq(bstat, bbase):
                        set_rec()
                elif b_md5 is not None:
                    delete_b("hermes-deleted")
                elif rec is not None:
                    set_rec(h=None, b=None)
                continue
            if direction == "to-hermes":
                if b_md5 is not None:
                    if h_md5 != b_md5:
                        push_b2h()
                    elif rec is None:
                        set_rec()
                elif h_md5 is not None:
                    if prune_live:
                        delete_h()
                    else:
                        actions.append({"op": "preserved (brain deleted, Hermes kept)", "rel": rel})
                        set_rec()
                elif rec is not None:
                    set_rec(h=None, b=None)
                continue

            # default: both directions, three-way ------------------------------------
            if rec is None:
                if h_md5 is not None and b_md5 is not None:
                    if h_md5 == b_md5:
                        set_rec()
                    else:
                        conflict("both-new-diverged")
                elif h_md5 is not None:
                    copy_h2b()
                elif b_md5 is not None:
                    push_b2h()
                continue

            if not h_changed and not b_changed:
                if (h_md5 is not None and not stat_eq(hstat, hbase)) or \
                   (b_md5 is not None and not stat_eq(bstat, bbase)):
                    set_rec()      # content identical, stats refreshed (touch/rename)
                continue

            if h_changed and not b_changed:
                if h_md5 is None:
                    delete_b("hermes-deleted")
                else:
                    copy_h2b()
                continue

            if b_changed and not h_changed:
                if b_md5 is None:
                    if prune_live:
                        delete_h()
                    else:
                        # Brain deletion never propagates to live skills: restore the mirror.
                        if dry_run:
                            actions.append({"op": "restore-to-brain (brain deleted, Hermes preserved)", "rel": rel})
                            state["changes"] += 1
                        elif h_md5 is not None:
                            atomic_copy(hroot / rel, broot / rel)
                            set_rec(h=h_md5, b=h_md5)
                            state["changes"] += 1
                            actions.append({"op": "restore-to-brain (brain deleted, Hermes preserved)", "rel": rel})
                else:
                    push_b2h()
                continue

            # both sides changed
            if h_md5 == b_md5:
                set_rec()
            elif h_md5 is None or b_md5 is None:
                conflict("delete-vs-modify")
            else:
                conflict("both-modified")

        if not dry_run:
            if state["dirty"]:
                man["synced_at"] = ts
                man["last_run"] = {"ts": ts, "changes": state["changes"],
                                   "direction": direction, "prune_live": prune_live}
                _core.atomic_write_json(mpath, man)
            elif man.get("synced_at") is None and any(r.get("b") for r in man["files"].values()):
                man["synced_at"] = ts          # one-time heal of a manifest written without a stamp
                _core.atomic_write_json(mpath, man)

    res = _result(broot, man, actions, errors, t0, noop=False, changes=state["changes"])
    if not quiet:
        for a in actions:
            print(f"  {a['op']:<42} {a['rel']}")
        print(f"[skill-sync] {res['skills']} skill(s) · {res['files']} file(s) · "
              f"{res['changes']} change(s) · {res['conflicts']} conflict(s) · "
              f"{res['backed_up']} backup(s) in {res['seconds']}s")
    if errors:
        for e in errors:
            print(f"[skill-sync] error: {e}", file=sys.stderr)
    if res["conflicts"] and (quiet or not actions):
        print(f"[skill-sync] WARNING: {res['conflicts']} unresolved conflict(s) - run skill_sync.py to inspect",
              file=sys.stderr)
    res["backed_up"] = state["backed_up"]
    return res


def _result(broot: pathlib.Path, man: dict, actions: list, errors: list, t0: float,
            noop: bool, changes: int = 0) -> dict:
    files = sum(1 for r in man["files"].values() if isinstance(r, dict) and r.get("b"))
    skills = sum(1 for rel, r in man["files"].items()
                 if rel.split("/")[-1] == "SKILL.md" and isinstance(r, dict) and r.get("b"))
    if not man["files"] and broot.is_dir():
        skills = len(skill_dirs(broot))
    return {
        "mirror": str(broot),
        "skills": skills,
        "files": files,
        "changes": 0 if noop else changes,
        "conflicts": len(man.get("conflicts") or {}),
        "errors": errors,
        "actions": actions,
        "seconds": round(time.perf_counter() - t0, 3),
        "noop": noop,
        "backed_up": 0,
    }


def auto(brain=None) -> dict | None:
    """Fail-open hook for brain_sync / new_run / audit. Never raises, never blocks work."""
    try:
        return run(brain=brain, quiet=True)
    except Exception as e:  # noqa: BLE001 - a sync failure must never kill the caller
        print(f"[skill-sync] warning: {e}", file=sys.stderr)
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="3-way Hermes <-> Brain skill mirror")
    ap.add_argument("--dry-run", action="store_true", help="plan only, zero writes")
    ap.add_argument("--direction", choices=["both", "to-brain", "to-hermes"], default="both")
    ap.add_argument("--prune-live", action="store_true",
                    help="allow Brain deletions to delete live HERMES_HOME/skills files (backed up)")
    ap.add_argument("--resolve-conflicts", choices=["keep-hermes", "keep-brain"], default=None)
    ap.add_argument("--brain", default=None, help="brain root (default HERMES_BRAIN_ROOT)")
    ap.add_argument("--hermes-skills", default=None, help="override <HERMES_HOME>/skills (tests)")
    ap.add_argument("--hermes-home", default=None, help="override HERMES_HOME (tests)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    res = run(brain=args.brain, hermes_skills=args.hermes_skills, hermes_home=args.hermes_home,
              dry_run=args.dry_run, direction=args.direction, prune_live=args.prune_live,
              resolve_conflicts=args.resolve_conflicts, quiet=args.quiet or args.json)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    if res["errors"]:
        return 1
    return 2 if res["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
