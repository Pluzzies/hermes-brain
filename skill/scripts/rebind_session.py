#!/usr/bin/env python3
"""Bind THIS session to an existing capsule. Creates nothing.

Usage:
  python rebind_session.py "<capsule>"
  python rebind_session.py "C:/.../sessions/<capsule>" --session <id>

Re-points the session that is already running at a capsule that already exists.
For a NEW capsule that inherits context use: new_run.py ... --continue-from <slug>.
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _core  # noqa: E402


def default_base():
    env = os.environ.get("HERMES_BRAIN_ROOT")
    if env:
        return pathlib.Path(env) / "sessions"
    cand = pathlib.Path.home() / "Downloads" / "Hermes Agent Brain" / "sessions"
    if cand.is_dir():
        return cand
    raise SystemExit("error: brain root not found - pass --base")


def where_session(sid=None):
    cmd = [sys.executable, str(HERE / "where.py"), "--session"]
    if sid:
        cmd.append(sid)
    out = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return {}


def current_session_id():
    sid = where_session().get("root_session_id")
    if not sid:
        raise SystemExit("error: could not read the current session id; pass --session")
    return sid


def resolve_capsule(arg, base):
    p = pathlib.Path(os.path.expanduser(arg))
    if not p.is_dir():
        p = base / arg
    p = p.resolve()
    if not (p / "_manifest.json").exists():
        raise SystemExit("error: no _manifest.json at %s - not a capsule" % p)
    return p


def main():
    ap = argparse.ArgumentParser(description="Bind this session to an existing capsule.")
    ap.add_argument("capsule", help="capsule folder name under sessions/ or an absolute path")
    ap.add_argument("--session", default=None, help="session id (default: this session)")
    ap.add_argument("--base", default=None, help="sessions/ parent (default: brain root)")
    a = ap.parse_args()

    base = pathlib.Path(a.base).resolve() if a.base else default_base()
    root = resolve_capsule(a.capsule, base)
    manifest = json.loads((root / "_manifest.json").read_text(encoding="utf-8"))
    project = manifest.get("project")
    if not project:
        raise SystemExit("error: %s has no 'project'" % (root / "_manifest.json"))
    sid = a.session or current_session_id()

    entry = _core.record_active_run(sid, "bound", str(base), root=str(root),
                                    project=project, lineage=[sid])
    print(json.dumps(entry, indent=1))

    state = where_session(sid)
    print("state:", state.get("state"), "| root:", state.get("root"),
          "| exists:", state.get("exists_on_disk"))
    ok = (state.get("state") == "bound" and state.get("exists_on_disk")
          and os.path.normcase(str(state.get("root") or "")) == os.path.normcase(str(root)))
    print("RESULT:", "BOUND" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
