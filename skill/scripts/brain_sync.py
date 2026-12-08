#!/usr/bin/env python3
"""brain_sync.py — map Hermes Brain capsules into the brain map (read-only on capsules).

Scans `~/Downloads/Hermes Agent Brain/sessions/` (or $HERMES_BRAIN_ROOT/sessions, or --base) and writes:
  <brain>/capsules/<slug>.md   one page per capsule
  <brain>/index.md             "## Capsules" section upserted, every other section kept

Per capsule it reads ONLY: 00_README.md, _manifest.json, _notes/vault/*/cursor.json.
It never opens a volume, never copies capsule files anywhere, and never writes inside a
capsule. Stdlib only. Deterministic: identical capsules + manifests -> identical bytes
(no clock timestamps; dates come from the manifest).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

CAPSULE_NAME_RE = re.compile(r"^(?P<name>.+?)\s+(?P<date>\d{8})$")
VOLUME_RE = re.compile(r"^vol_\d{4}_.*\.(json|json\.gz)$")

DEFAULT_BRAIN = pathlib.Path.home() / "Downloads" / "Hermes Agent Brain"


def hermes_home() -> pathlib.Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return pathlib.Path(env).expanduser()
    la = os.environ.get("LOCALAPPDATA")
    if sys.platform == "win32" and la and (pathlib.Path(la) / "hermes").exists():
        return pathlib.Path(la) / "hermes"
    return pathlib.Path.home() / ".hermes"


def env_file_value(key: str) -> str | None:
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


def resolve_brain(cli: str | None) -> pathlib.Path:
    for cand in (cli, os.environ.get("HERMES_BRAIN_ROOT"), env_file_value("HERMES_BRAIN_ROOT")):
        if cand:
            return pathlib.Path(cand).expanduser()
    return DEFAULT_BRAIN


def resolve_base(cli: str | None) -> pathlib.Path:
    for cand in (cli, os.environ.get("CAPSULE_BASE"), env_file_value("CAPSULE_BASE")):
        if cand:
            return pathlib.Path(cand).expanduser()
    return resolve_brain(None) / "sessions"


def slugify(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words) or "capsule"


def read_text(path: pathlib.Path, limit: int = 4000) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def extract_summary(text: str, limit: int = 180) -> str:
    """One-line project summary from 00_README.md: first real prose paragraph, else folder counts."""
    boiler = (
        "everything this run produced",
        "sovereign session capsule",
        "recorded atomically",
        "file and every move",
        "lives inside this folder",
        "manifest records every",
    )
    intro = text
    m = re.search(r"(?m)^## ", text)
    if m:
        intro = text[: m.start()]
    lines = text.splitlines()
    paras: list[list[str]] = []
    cur: list[str] = []
    for line in intro.splitlines():
        s = line.strip()
        if not s:
            if cur:
                paras.append(cur)
                cur = []
            continue
        if s.startswith("#") or s.startswith("|") or s.startswith("<!--") or s.startswith(">"):
            continue
        cur.append(s)
    if cur:
        paras.append(cur)
    for para in paras:
        joined = " ".join(para).strip()
        low = joined.lower()
        if any(b in low for b in boiler):
            continue
        return _trim(joined, limit)
    # fallback: "Where everything lives" table rows: | `01 - Documents/` | 2 | ... |
    parts: list[str] = []
    for line in lines:
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[1].isdigit() and int(cells[1]) > 0:
            label = cells[0].strip("`").rstrip("/")
            if label.startswith("_"):
                continue
            parts.append(f"{label} ({cells[1]})")
    if parts:
        return _trim("files by section: " + ", ".join(parts[:4]), limit)
    return ""


def _trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "; ", ", "):
        if sep in cut:
            cut = cut[: cut.rfind(sep) + 1]
            break
    else:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;") + "…"


def extract_sections(text: str) -> list[tuple[str, str]]:
    """Copy Key Decisions / Lessons sections from 00_README.md (verbatim, read-only)."""
    out: list[tuple[str, str]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("## "):
            title = line[3:].strip()
            low = title.lower()
            if "key decision" in low or "lesson" in low:
                body: list[str] = []
                j = i + 1
                while j < len(lines) and not lines[j].startswith("## "):
                    body.append(lines[j])
                    j += 1
                text_body = "\n".join(body).strip()
                if text_body:
                    label = "Key Decisions" if "key decision" in low else "Lessons"
                    out.append((label, text_body))
                i = j
                continue
        i += 1
    return out


def read_manifest(capsule: pathlib.Path) -> dict | None:
    mp = capsule / "_manifest.json"
    try:
        return json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def vault_summary(capsule: pathlib.Path, manifest: dict) -> dict:
    """Volume count from the manifest; cursor fields from cursor.json. No volume is opened."""
    vols = [e for e in manifest.get("files", [])
            if str(e.get("path", "")).startswith("_notes/vault/")
            and VOLUME_RE.match(pathlib.PurePosixPath(str(e.get("path", ""))).name)]
    last_rowid, open_file = None, None
    vroot = capsule / "_notes" / "vault"
    if vroot.is_dir():
        for cursor in sorted(vroot.glob("*/cursor.json")):
            try:
                cur = json.loads(cursor.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            last_rowid = cur.get("last_rowid", last_rowid)
            open_file = cur.get("open_file", open_file)
    return {"volumes": len(vols), "last_rowid": last_rowid, "open_file": open_file}


def md_link(label: str, target: pathlib.Path) -> str:
    return f"[{label}]({target.as_posix()})"


def page_for(capsule: pathlib.Path, manifest: dict) -> str:
    name = str(manifest.get("project") or capsule.name)
    created = str(manifest.get("created") or "")[:10]
    updated = str(manifest.get("updated") or created)[:10]
    files = [e for e in manifest.get("files", []) if isinstance(e, dict)]
    live = [e for e in files if e.get("status", "live") == "live"]
    sup = [e for e in files if e.get("status") == "superseded"]
    v = vault_summary(capsule, manifest)
    readme = read_text(capsule / "00_README.md", limit=8000)
    summary = extract_summary(readme)
    copied = extract_sections(readme)

    lines = [
        f"# {name}",
        "",
        f"Capsule path: `{capsule.as_posix()}`",
        f"Created: {created} | Updated: {updated} | Tracked files: {len(files)} ({len(live)} live, {len(sup)} superseded)",
        f"Owner session: `{manifest.get('root_session_id') or '(legacy, unowned)'}`",
        "",
    ]
    if summary:
        lines += [f"**Summary:** {summary}", ""]
    for label, body in copied:
        lines += [f"## {label}", "", body, ""]
    lines += [
        "## Files",
        "",
        "| File | Purpose | Status |",
        "|---|---|---|",
    ]
    for e in sorted(files, key=lambda x: str(x.get("path", "")))[:40]:
        path = str(e.get("path", ""))
        purpose = str(e.get("purpose") or "").replace("|", "/")
        lines.append(f"| `{path}` | {purpose} | {e.get('status', 'live')} |")
    if len(files) > 40:
        lines.append(f"| … | {len(files) - 40} more (see manifest) | |")

    lines += ["", "## Vault", ""]
    lines.append(f"- volume files: {v['volumes']}")
    if v["last_rowid"] is not None:
        lines.append(f"- last mined rowid: {v['last_rowid']}")
    if v["open_file"]:
        lines.append(f"- open volume: `{v['open_file']}`")
    lines.append("- volumes are never opened by the brain map; exact turns via `vault_tool.py recall`")

    lines += ["", "## Links", ""]
    lines.append(f"- {md_link('00_README.md', capsule / '00_README.md')}")
    lines.append(f"- {md_link('_manifest.json', capsule / '_manifest.json')}")
    lines.append("")
    return "\n".join(lines)


def render_index_section(entries: list[dict]) -> str:
    """Compact map: active capsules + the latest 30, with the total archive count."""
    import datetime
    total = len(entries)
    cutoff = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()

    def cdate(e: dict) -> str:
        return str(e.get("created") or "")[:10]

    active = [e for e in entries if cdate(e) >= cutoff]
    latest = sorted(entries, key=cdate, reverse=True)[:30]
    show, seen = [], set()
    for e in sorted(active + latest, key=lambda x: (cdate(x), x["name"].lower()), reverse=True):
        if e["slug"] in seen:
            continue
        seen.add(e["slug"])
        show.append(e)
    show = show[:30]

    lines = [
        "## Capsules",
        "",
        f"Total archive: **{total}** capsule(s) · showing **{len(show)}** (active + latest 30).",
        "Full text search: `brain_search.py \"<query>\"` · exact facts: `vault_tool.py recall`.",
        "",
    ]
    for e in show:
        summary = f" — {e['summary']}" if e.get("summary") else ""
        lines.append(
            f"- [{e['name']}](capsules/{e['slug']}.md) — {e['files']} files, created {e['created']}{summary}"
        )
    if total > len(show):
        lines.append(f"- … {total - len(show)} older capsule(s) still searchable via `brain_search.py`")
    lines.append("")
    return "\n".join(lines)


def upsert_index(index_path: pathlib.Path, section: str) -> None:
    header = (
        "# Hermes Brain Index\n\n"
        "> Read-only map of every session capsule under `~/Downloads/Hermes Agent Brain/sessions/`.\n"
        "> Read this first to pick the capsule for any prior-session question, then verify\n"
        "> exact facts with `vault_tool.py recall`. The map is not the truth; the capsule is.\n"
    )
    text = read_text(index_path, limit=1_000_000) if index_path.exists() else ""
    if not text.strip():
        text = header
    if "## Capsules" in text:
        before, rest = text.split("## Capsules", 1)
        m = re.search(r"^## ", rest, re.M)
        after = rest[m.start():] if m else ""
        text = before.rstrip("\n") + "\n\n" + section + ("\n" + after if after else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    index_path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Map Hermes Brain capsules into the brain map (read-only on capsules)")
    ap.add_argument("--brain", default=None, help="brain root (default HERMES_BRAIN_ROOT / ~/Downloads/Hermes Agent Brain)")
    ap.add_argument("--base", default=None, help="capsule base (default <brain>/sessions)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--no-skill-sync", action="store_true",
                    help="skip the Hermes <-> Brain skill mirror for this run")
    args = ap.parse_args()

    brain = resolve_brain(args.brain).resolve()
    base = resolve_base(args.base).resolve()
    bmap = brain / "_brain"
    caps_dir = bmap / "capsules"

    # The map must live outside the capsule base: `_brain/` is a SIBLING of `sessions/`,
    # so a base nested inside the brain root is the intended layout.
    if bmap == base or base in bmap.parents:
        print(f"refusing: brain root {brain} is inside the capsule base {base}", file=sys.stderr)
        return 1

    if not base.is_dir():
        if not args.quiet:
            print(f"no capsule base at {base}; nothing to map")
        return 0

    entries: list[dict] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or not (child / "_manifest.json").exists():
            continue
        # The base is dedicated to capsules: a _manifest.json is the identifier. Long-lived
        # capsules without a YYYYMMDD suffix (e.g. "<capsule>") count too.
        manifest = read_manifest(child)
        if manifest is None:
            continue
        if brain == child or child in brain.parents:
            continue
        entries.append({
            "name": str(manifest.get("project") or child.name),
            "slug": slugify(str(manifest.get("project") or child.name)),
            "created": str(manifest.get("created") or "")[:10],
            "files": len([e for e in manifest.get("files", []) if isinstance(e, dict)]),
            "summary": extract_summary(read_text(child / "00_README.md", limit=8000)),
            "path": child,
            "manifest": manifest,
        })

    caps_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for e in entries:
        page = page_for(e["path"], e["manifest"])
        target = caps_dir / f"{e['slug']}.md"
        target.write_text(page, encoding="utf-8")
        written.append(target)

    keep = {t.name for t in written}
    for stale in caps_dir.glob("*.md"):
        if stale.name not in keep:
            stale.unlink()

    upsert_index(bmap / "index.md", render_index_section(entries))
    if not args.no_skill_sync:
        try:
            import skill_sync
            sres = skill_sync.run(brain=brain, quiet=True)
            if not args.quiet:
                print(f"[brain] skills mirror: {sres['skills']} skill(s) · {sres['files']} file(s) · "
                      f"{sres['changes']} change(s) · {sres['conflicts']} conflict(s) in {sres['seconds']}s")
        except Exception as e:
            if not args.quiet:
                print(f"[brain] skills mirror skipped: {e}")
    try:
        import memory_mirror
        mirrored = memory_mirror.sync(brain)
        if mirrored and not args.quiet:
            print(f"[brain] hermes_memory mirrored: {', '.join(mirrored)}")
    except Exception:
        pass
    try:
        import lessons
        les = lessons.collect(brain, quiet=args.quiet)
        if not args.quiet and les.get("changed"):
            print(f"[brain] lessons: {les['rules']} rule(s) in {les['tags']} tag(s)")
    except Exception:
        pass
    try:
        import brain_search
        idx = brain_search.build(brain, quiet=True)
        if not args.quiet:
            print(f"[brain] FTS5 index: {idx['docs']} docs ({idx['lessons']} lessons) in {idx['seconds']}s")
    except Exception:
        pass
    if not args.quiet:
        print(f"[brain] mapped {len(entries)} capsule(s) -> {caps_dir}")
        for e in entries:
            print(f"  {e['name']}  ({e['files']} files)")
    return 0


def main_quiet() -> None:
    """Fail-open hook used by new_run.py: refresh the brain map, never raise."""
    try:
        argv = sys.argv
        try:
            sys.argv = [argv[0], "--quiet"]
            main()
        finally:
            sys.argv = argv
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
