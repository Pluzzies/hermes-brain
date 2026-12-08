#!/usr/bin/env python3
"""memory_mirror.py — read-only mirror of global Hermes memory into the Brain.

HARD RULE: an allowlist of exactly three artefacts (MEMORY.md, USER.md, skills_inventory.md).
`.env`, `config.yaml`, API keys, tokens, auth files and `state.db` are NEVER copied - there is
no code path that can name them.
"""
from __future__ import annotations

import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402

ALLOWED = ("MEMORY.md", "USER.md")
GENERATED = "skills_inventory.md"
FORBIDDEN_NAMES = {
    ".env", ".env.local", "config.yaml", "config.yml", "state.db", "state.db-wal", "state.db-shm",
    "auth.json", "accounts.json", "credentials.json", "creds.json", ".netrc", "id_rsa",
}
FORBIDDEN_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore", ".db", ".sqlite"}


def _skill_front_matter(path: pathlib.Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if not raw.startswith("---"):
        return {}
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}
    out: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" not in line or line.startswith((" ", "\t", "#")):
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def render_skills_inventory() -> str:
    root = _core.hermes_home() / "skills"
    rows: list[tuple[str, str, str, str]] = []
    if root.is_dir():
        for sp in sorted(root.rglob("SKILL.md")):
            fm = _skill_front_matter(sp)
            name = fm.get("name") or sp.parent.name
            rel = sp.parent.relative_to(root).parts
            category = rel[0] if len(rel) >= 2 else "uncategorized"
            desc = (fm.get("description") or "").replace("|", "/").strip()
            rows.append((category, name, fm.get("version") or "", desc))
    lines = [
        "# Installed skills",
        "",
        f"<!-- count: {len(rows)} -->",
        "",
        "Read-only mirror written by `brain_sync.py`: names, categories and descriptions only.",
        "No secrets, no configuration, no session data.",
        "",
        "| Skill | Category | Version | Description |",
        "|---|---|---|---|",
    ]
    for cat, name, ver, desc in sorted(rows):
        lines.append(f"| `{name}` | {cat} | {ver} | {desc} |")
    if not rows:
        lines.append("| _(none)_ | | | |")
    return "\n".join(lines) + "\n"


def _forbidden(path: pathlib.Path) -> bool:
    if path.name.lower() in FORBIDDEN_NAMES:
        return True
    return path.suffix.lower() in FORBIDDEN_SUFFIXES


def sync(brain: pathlib.Path) -> list[str]:
    """Copy the three allowed artefacts into <brain>/_brain/hermes_memory/. Returns changed names."""
    dst = pathlib.Path(brain) / "_brain" / "hermes_memory"
    dst.mkdir(parents=True, exist_ok=True)
    src_dir = _core.hermes_home() / "memories"

    payloads: dict[str, bytes] = {}
    for name in ALLOWED:                      # allowlist, not a denylist
        if name not in ALLOWED or _forbidden(pathlib.Path(name)):
            continue
        src = src_dir / name
        if not src.is_file() or src.name not in ALLOWED or _forbidden(src):
            continue
        try:
            payloads[name] = src.read_bytes()
        except OSError:
            continue
    payloads[GENERATED] = render_skills_inventory().encode("utf-8")

    written: list[str] = []
    for name, data in payloads.items():
        if name not in (*ALLOWED, GENERATED):
            continue
        target = dst / name
        try:
            if target.is_file() and target.read_bytes() == data:
                continue
        except OSError:
            pass
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        written.append(name)
    return written


def main() -> int:
    written = sync(_core.brain_root())
    print("hermes_memory:", ", ".join(written) if written else "(already up to date)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
