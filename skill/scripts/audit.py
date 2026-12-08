# Sovereign Capsule Auditor: final vault delta-sync, archive integrity, stem collisions, provenance & cap check.
from __future__ import annotations

import argparse
import ast
import collections
import datetime
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

def _brain_sync_after_pass() -> None:
    """Fail-open: refresh the Hermes Brain map after a PASS; never break a capsule audit."""
    try:
        import subprocess
        script = pathlib.Path(__file__).resolve().parent / "brain_sync.py"
        if not script.exists():
            return
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable or "python", str(script), "--quiet"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        if proc.returncode == 0:
            print("[brain] capsule map refreshed (HERMES_BRAIN_ROOT/_brain/index.md)")
    except Exception:
        pass


def _mine_after_pass(root_path: pathlib.Path) -> None:
    """Fail-open: refresh 00 - Inputs/, _context/ and 00_HANDOFF.md after a clean audit."""
    try:
        import mine_session
        mine_session.mine(root_path)
    except Exception:
        try:
            _core.refresh_handoff(root_path)
        except Exception:
            pass



SKIP = {"_manifest.json", "00_README.md", "00_HANDOFF.md"}
SKIP_DIRS = {"_workspace"}
EMPTY_OK = {"_source", "_superseded", "_notes", "00 - Inputs", "_context"}
DOC_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._ \-–—(),+]*\."
    r"(pdf|docx|xlsx|pptx|md|txt|json|jsonl|yaml|yml|toml|ini|cfg|csv|tsv|png|jpg|jpeg|svg|webp|"
    r"html|css|py|java|ts|tsx|js|mjs|sql|apk|idsig|zip|7z|tar|gz|aar|sh|xml|cmd|bat|ps1|vbs|log|etl|patch|diff)$",
    re.I,
)
TEMP_LOCK_RE = re.compile(r"^(~\$|\.~).*|\.(tmp|part|crdownload|lock)$", re.I)
NOTE_EXT = (".txt", ".md")
NAME_IN_NOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]*\.(?:pdf|docx|xlsx|pptx|csv|png|jpg|jpeg)")
VERSION_SUFFIX_RE = re.compile(r"(?:[\s._\-]+(?:v\d+(?:\.\d+)*|rev\d+|final|draft|copy|\(\d+\)))+$", re.I)


def normalize_stem_key(rel_path: str) -> tuple[str, str]:
    base = os.path.basename(rel_path)
    stem, ext = os.path.splitext(base)
    cleaned = VERSION_SUFFIX_RE.sub("", stem).strip()
    norm = re.sub(r"[\s._\-]+", "", (cleaned or stem).lower())
    return norm, ext.lower()


def run_self_check() -> list[str]:
    issues: list[str] = []
    scripts_dir = pathlib.Path(__file__).resolve().parent
    skill_md = scripts_dir.parent / "SKILL.md"
    if skill_md.exists():
        raw = skill_md.read_text(encoding="utf-8")
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            _, _, third_part = parts
            body = third_part.lstrip("\r\n")
        else:
            body = raw
        crlf_len = len(body.replace("\r\n", "\n").replace("\n", "\r\n"))
        if crlf_len > 7600:
            issues.append(f"SKILL.md body exceeds the 7600-char budget ({crlf_len} CRLF chars)")
    else:
        issues.append(f"SKILL.md missing at {skill_md}")

    for py in sorted(scripts_dir.glob("*.py")):
        try:
            ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        except SyntaxError as e:
            issues.append(f"syntax error in {py.name}: {e}")

    plugin_init = _core.hermes_home() / "plugins" / "recall_guard" / "__init__.py"
    if plugin_init.exists():
        try:
            ast.parse(plugin_init.read_text(encoding="utf-8"), filename=str(plugin_init))
        except SyntaxError as e:
            issues.append(f"syntax error in recall_guard/__init__.py: {e}")
    return issues


def sync_vault_into_manifest_only(root_path: pathlib.Path, session_id: str | None = None) -> None:
    # Delta-mine new session turns into _notes/vault/ and update ONLY _notes/vault/ entries in manifest.
    mine_res = _core.auto_delta_mine_into_capsule(root_path, session_id)
    if not mine_res:
        return
    mpath = root_path / "_manifest.json"
    vbase = root_path / "_notes" / "vault"
    if not vbase.exists():
        return
    now_iso = datetime.datetime.now().isoformat(timespec="seconds")
    with _core.file_lock(mpath):
        m = json.loads(mpath.read_text(encoding="utf-8"))
        known = {e["path"]: e for e in m.get("files", [])}
        changed = False
        for vp in sorted(vbase.rglob("*")):
            if not vp.is_file() or vp.name.endswith(".lock") or vp.name.startswith("."):
                continue
            rel = vp.resolve().relative_to(root_path).as_posix()
            st = vp.stat()
            if rel not in known:
                m["files"].append({
                    "path": rel,
                    "md5": _core.fast_md5(vp),
                    "bytes": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "added": now_iso,
                    "purpose": _core.default_vault_purpose(rel, vp.name),
                    "status": "live",
                })
                changed = True
            else:
                e = known[rel]
                if e.get("bytes") != st.st_size or e.get("mtime_ns") != st.st_mtime_ns:
                    e["md5"] = _core.fast_md5(vp)
                    e["bytes"] = st.st_size
                    e["mtime_ns"] = st.st_mtime_ns
                    changed = True
        if changed:
            m["files"].sort(key=lambda x: x["path"])
            m["updated"] = now_iso
            _core.atomic_write_json(mpath, m)
            _core.rebuild_capsule_readme(str(root_path), m)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=None, help="run folder path (optional when session is bound)")
    ap.add_argument("--exempt", action="append", default=[], help="relative dir exempt from dup/prefix checks")
    ap.add_argument("--prefix", help="required filename prefix, e.g. 'PROJ-'")
    ap.add_argument("--strict", action="store_true", help="re-read every byte for MD5")
    ap.add_argument("--no-sync-vault", action="store_true", help="do not delta-mine final state.db turns before auditing")
    ap.add_argument("--self-check", action="store_true", help="verify SKILL.md <= 8000 cap & script compilation")
    ap.add_argument("--session", default=None)
    ap.add_argument("--no-badge", action="store_true", help="suppress the one-line Brain status badge")
    ap.add_argument("--no-mine", action="store_true", help="skip the post-audit mine_session + handoff refresh")
    args = ap.parse_args()

    self_issues = run_self_check() if args.self_check else []

    full_audit = False
    # --self-check is a skill-level gate: it never needs a capsule, in any binding state.
    if args.self_check and args.root is None:
        for msg in self_issues:
            print(f"self-check issue: {msg}")
        print("SELF-CHECK:", "PASS" if not self_issues else f"FAIL ({len(self_issues)} issues)")
        return 0 if not self_issues else 1

    full_audit = True
    try:
        import skill_sync
        skill_sync.auto()
    except Exception:
        pass
    root_path = _core.require_run_root(args.root, args.session)
    if not args.no_sync_vault:
        sync_vault_into_manifest_only(root_path, args.session)

    root = str(root_path)
    m = json.loads((root_path / "_manifest.json").read_text(encoding="utf-8"))

    known_by_path = {e["path"]: e for e in m.get("files", [])}
    files: list[str] = []
    by_rel: dict[str, str] = {}
    empty_dirs, bad_names, hash_drift, corrupt_files = [], [], [], []

    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        rel_dir = os.path.relpath(dp, root).replace("\\", "/")
        if rel_dir == ".":
            rel_dir = ""
        if not dn and not fn and rel_dir and rel_dir not in EMPTY_OK and not rel_dir.startswith("_notes/vault"):
            empty_dirs.append(rel_dir)
        for name in fn:
            if name in SKIP or name.endswith(".lock") or (name.startswith(".") and name.endswith(".tmp")):
                continue
            rel = f"{rel_dir}/{name}" if rel_dir else name
            files.append(rel)
            full_p = os.path.join(dp, name)
            by_rel[rel] = full_p
            if not rel.startswith("00 - Inputs/") and (TEMP_LOCK_RE.search(name) or not DOC_RE.match(name)):
                bad_names.append(rel)
            elif args.prefix and not name.startswith(args.prefix):
                exempt = rel.startswith("_notes/vault/") or any(rel.startswith(e.rstrip("/") + "/") for e in args.exempt)
                if not exempt and not name.startswith("_"):
                    bad_names.append(rel)
            integ_err = _core.verify_deliverable_integrity(full_p)
            if integ_err:
                corrupt_files.append(f"{rel} ({integ_err})")

    file_set = set(files)
    registered = {e["path"] for e in m.get("files", [])}
    unregistered = sorted(file_set - registered)
    missing = sorted(p for p in registered if p not in file_set)
    blank_purpose = sorted(
        e["path"]
        for e in m.get("files", [])
        if e["path"] in file_set
        and not (e.get("purpose") or "").strip()
        and not e["path"].startswith(("_notes/vault/", "_superseded/"))
    )

    groups: dict[str, list[str]] = collections.defaultdict(list)
    stem_groups: dict[tuple[str, str, str], list[str]] = collections.defaultdict(list)
    for rel in files:
        full_p = by_rel[rel]
        ke = known_by_path.get(rel)
        is_exempt = rel.startswith(("_notes/vault/", "_superseded/", "_source/", "00 - Inputs/")) or any(
            rel.startswith(e.rstrip("/") + "/") for e in args.exempt
        )
        try:
            st = os.stat(full_p)
            use_cached = (
                not args.strict
                and ke
                and ke.get("md5")
                and ke.get("bytes") == st.st_size
                and ke.get("mtime_ns") == st.st_mtime_ns
            )
            actual = ke["md5"] if use_cached else _core.fast_md5(full_p)
            if ke and ke.get("md5") and actual != ke["md5"]:
                hash_drift.append(rel)
            if actual and not is_exempt and not rel.startswith("_notes/"):
                groups[actual].append(rel)
                if "/" in rel:
                    sec_top, _ = rel.split("/", 1)
                else:
                    sec_top = ""
                n_stem, n_ext = normalize_stem_key(rel)
                stem_groups[(sec_top, n_stem, n_ext)].append(rel)
        except OSError:
            pass
    dups = {k: v for k, v in groups.items() if len(v) > 1}
    stem_collisions = [v for v in stem_groups.values() if len(v) > 1]

    # Verify vault_ref pointers resolve inside _notes/vault/
    broken_vrefs = []
    vbase = root_path / "_notes" / "vault"
    if vbase.exists():
        vault_index_names: set[str] = set()
        for sdir in (p for p in vbase.iterdir() if p.is_dir()):
            for f in sdir.iterdir():
                if f.is_file():
                    vault_index_names.add(f.name)
            if (sdir / "aliases.json").exists():
                try:
                    vault_index_names.update(json.loads((sdir / "aliases.json").read_text(encoding="utf-8")).keys())
                except Exception:
                    pass
        for e in m.get("files", []):
            vref = e.get("vault_ref")
            if vref and "#turn-" in vref:
                vfile, _ = vref.split("#turn-", 1)
                if vfile not in vault_index_names and (vfile + ".gz") not in vault_index_names:
                    broken_vrefs.append(f"{e['path']} -> {vref}")

    orphans = []
    basenames = {os.path.basename(f) for f in files}
    for rel in files:
        if not rel.lower().endswith(NOTE_EXT) or not rel.startswith("_notes/") or rel.startswith("_notes/vault/"):
            continue
        try:
            body = pathlib.Path(by_rel[rel]).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name in NAME_IN_NOTE.findall(body):
            name = name.strip()
            if name not in basenames and not any(name.endswith(b) for b in basenames):
                orphans.append((rel, name))

    base = os.path.dirname(root)
    baseline = {b["name"] for b in m.get("baseline", [])}
    baseline_bytes = {b["name"]: b.get("bytes") for b in m.get("baseline", []) if b.get("bytes") is not None}
    baseline_dirs = set(m.get("baseline_dirs", []))
    foreign = set(m.get("foreign", []))
    ours = {e.get("md5") for e in m.get("files", []) if e.get("md5")}
    created = None
    try:
        created = datetime.datetime.fromisoformat(m["created"]).timestamp() - 120
    except Exception:
        pass

    loose, extra_folders, ignored, siblings = [], [], 0, []
    own_key = f"name:{m.get('project') or root_path.name}"
    try:
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if os.path.isdir(p):
                if name not in baseline and name not in baseline_dirs and name not in foreign and os.path.abspath(p) != root:
                    sib = _core.sibling_capsule(p)
                    if sib is not None and sib != own_key:
                        siblings.append(name)
                        continue
                    fresh = created is not None and os.path.getmtime(p) >= created
                    if fresh:
                        extra_folders.append(name)
                    else:
                        ignored += 1
                continue
            if not os.path.isfile(p):
                continue
            if name in baseline or name in foreign:
                ignored += 1
                continue
            fresh = created is not None and os.path.getmtime(p) >= created
            if not fresh:
                ignored += 1
                continue
            base_bytes = baseline_bytes.get(name)
            if base_bytes is not None and base_bytes == os.path.getsize(p):
                ignored += 1  # stat-matched pre-existing file (v4.1 stat-only baseline)
                continue
            digest = _core.fast_md5(p, max_bytes=_core.FAST_HASH_MAX_BYTES)
            if digest and digest in ours:
                loose.append(name)
            else:
                ignored += 1
    except OSError:
        pass

    vsum = _core.summarize_embedded_vault(root_path)
    print(f"root: {root}")
    print(f"files: {len(files)} | embedded vault: {vsum['volumes']} vol(s), {vsum['messages']} turns, {vsum['tokens']:,} est. tokens")
    problems = len(self_issues)
    for msg in self_issues:
        print(f"self-check issue: {msg}")
    for label, items in (
        ("unregistered", unregistered),
        ("missing from disk", missing),
        ("stale manifest hash", hash_drift),
        ("missing purpose", blank_purpose),
        ("corrupt or 0-byte files", corrupt_files),
        ("badly named", bad_names),
        ("empty folders", empty_dirs),
        ("live version/stem collisions", [str(g) for g in stem_collisions]),
        ("broken vault_ref provenance", broken_vrefs),
    ):
        print(f"{label}: {len(items)}")
        for i in items[:15]:
            print(f"   {i}")
        problems += len(items)
    print(f"duplicate groups: {len(dups)}")
    problems += len(dups)
    print(f"note references to missing files: {len(orphans)}")
    problems += len(orphans)
    if loose:
        print(f"this session's files left loose beside the run folder: {len(loose)} -> {loose[:10]}")
        problems += len(loose)
    if extra_folders:
        print(f"this session created a second folder at the base: {len(extra_folders)} -> {extra_folders}")
        problems += len(extra_folders)
    if siblings:
        print(f"sibling capsules auto-recognised by _manifest.json owner: {len(siblings)}")
    if ignored:
        print(f"pre-existing entries beside the run folder, left untouched: {ignored}")

    print("\nRESULT:", "PASS" if problems == 0 else f"FAIL ({problems} problems)")
    if problems == 0 and full_audit:
        if not args.no_mine:
            _mine_after_pass(root_path)
        _brain_sync_after_pass()
    if not args.no_badge:
        _core.print_badge(root_path, vsum=vsum)
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
