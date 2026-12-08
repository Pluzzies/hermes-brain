#!/usr/bin/env python3
"""install.py — one-command installer for hermes-brain v1.0.0 (pure stdlib, Windows/macOS/Linux).

    python install.py                 # install into the standard Hermes home
    python install.py --hermes-home D:\\sandbox\\hermes --brain-root D:\\sandbox\\brain

It backs up any existing skill/plugin, copies the skill + recall_guard plugin, pins the
skill, sets HERMES_BRAIN_ROOT in .env, creates the Brain skeleton, then runs
`audit.py --self-check` and `status.py`. Never touches sessions, state.db or secrets.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys

SKILL_NAME = "hermes-brain"
SKILL_REL = pathlib.Path("skills") / "productivity" / SKILL_NAME
PLUGIN_REL = pathlib.Path("plugins") / "recall_guard"


def default_hermes_home() -> pathlib.Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return pathlib.Path(env).expanduser()
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return pathlib.Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return pathlib.Path.home() / ".hermes"


def default_brain_root() -> pathlib.Path:
    env = os.environ.get("HERMES_BRAIN_ROOT")
    if env:
        return pathlib.Path(env).expanduser()
    return pathlib.Path.home() / "Downloads" / "Hermes Agent Brain"


def backup_target(target: pathlib.Path, backup_root: pathlib.Path) -> None:
    if not target.exists():
        return
    dest = backup_root / target.name
    n = 2
    while dest.exists():
        dest = backup_root / f"{target.name}.{n}"
        n += 1
    backup_root.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        shutil.copytree(target, dest)
    else:
        shutil.copy2(target, dest)
    print(f"  backed up {target} -> {dest}")


def set_env_value(env_path: pathlib.Path, key: str, value: str) -> None:
    line = f"{key}={value}"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    lines = text.splitlines()
    out, done = [], False
    for ln in lines:
        if ln.strip().startswith(f"{key}="):
            out.append(line)
            done = True
        else:
            out.append(ln)
    if not done:
        out.append(line)
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")


def set_pinned(usage_path: pathlib.Path) -> None:
    data = {}
    if usage_path.exists():
        try:
            data = json.loads(usage_path.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
    entry = data.get(SKILL_NAME) or {}
    entry["pinned"] = True
    entry.setdefault("state", "active")
    entry.setdefault("created_by", "install")
    data[SKILL_NAME] = entry
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    usage_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes-home", default=str(default_hermes_home()))
    ap.add_argument("--brain-root", default=str(default_brain_root()))
    ap.add_argument("--no-run", action="store_true", help="skip the self-check/status run")
    args = ap.parse_args()

    pack = pathlib.Path(__file__).resolve().parent
    src_skill = pack / "skill"
    src_plugin = pack / "recall_guard" / "__init__.py"
    if not src_skill.is_dir() or not src_plugin.is_file():
        print("error: install.py must sit beside 'skill/' and 'recall_guard/' (unzip the pack first)", file=sys.stderr)
        return 2

    hermes = pathlib.Path(args.hermes_home).expanduser().resolve()
    brain = pathlib.Path(args.brain_root).expanduser().resolve()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = hermes / "backups" / f"pre-hermes-brain-v1.0.0-{stamp}"

    print(f"hermes home : {hermes}")
    print(f"brain root  : {brain}")
    hermes.mkdir(parents=True, exist_ok=True)
    backup_root.mkdir(parents=True, exist_ok=True)

    # 1. back up + copy the skill
    dst_skill = hermes / SKILL_REL
    backup_target(dst_skill, backup_root / "skill")
    if dst_skill.exists():
        shutil.rmtree(dst_skill)
    shutil.copytree(src_skill, dst_skill)
    print(f"  skill  -> {dst_skill}")

    # 2. back up + copy the plugin
    dst_plugin = hermes / PLUGIN_REL
    backup_target(dst_plugin, backup_root / "plugin")
    dst_plugin.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_plugin, dst_plugin / "__init__.py")
    yaml_path = dst_plugin / "plugin.yaml"
    if not yaml_path.exists():
        yaml_path.write_text(
            "name: recall_guard\nversion: 1.0.0\n"
            "description: Two-tier FTS5 verbatim recall + hermes-brain capsule lock + brain-map discovery.\n"
            "license: MIT\n",
            encoding="utf-8",
        )
    print(f"  plugin -> {dst_plugin / '__init__.py'}")

    # 3. pin the skill
    set_pinned(hermes / "skills" / ".usage.json")
    print("  pinned -> hermes-brain")

    # 4. .env
    set_env_value(hermes / ".env", "HERMES_BRAIN_ROOT", str(brain))
    print(f"  .env   -> HERMES_BRAIN_ROOT={brain}")

    # 5. brain skeleton
    for d in ("sessions", "_brain/capsules", "_brain/hermes_memory/skills"):
        (brain / d).mkdir(parents=True, exist_ok=True)
    seed = brain / "_brain" / "lessons_seed.md"
    if not seed.exists():
        seed.write_text(
            "# Lessons seed — add `- [tag: domain] rule` lines; they survive every rebuild.\n",
            encoding="utf-8",
        )
    print(f"  brain  -> {brain}/sessions + {brain}/_brain")

    if args.no_run:
        return 0

    # 6. prove it
    scripts = dst_skill / "scripts"
    env = {**os.environ, "HERMES_HOME": str(hermes), "HERMES_BRAIN_ROOT": str(brain),
           "PYTHONDONTWRITEBYTECODE": "1"}
    rc = 0
    for args_list in ([sys.executable, str(scripts / "audit.py"), "--self-check"],
                      [sys.executable, str(scripts / "brain_sync.py"), "--quiet"],
                      [sys.executable, str(scripts / "status.py")]):
        proc = subprocess.run(args_list, capture_output=True, text=True, env=env, cwd=str(scripts))
        out = (proc.stdout or "").strip()
        if out:
            print(out)
        if proc.returncode != 0:
            rc = proc.returncode
            if proc.stderr:
                print(proc.stderr.strip(), file=sys.stderr)

    print("\nInstalled. Restart the Hermes gateway so recall_guard v1.0.0 loads, then try:")
    print('  brain_search.py "test" --limit 3')
    print('  skill_sync.py --dry-run          # see your skills plan into _brain/hermes_memory/skills/')
    return rc


if __name__ == "__main__":
    sys.exit(main())
