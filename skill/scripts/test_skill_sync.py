#!/usr/bin/env python3
"""test_skill_sync.py — isolated 7-case sandbox suite for skill_sync.py.

Every case runs in its own temp directory: no real Hermes home and no real Brain is
touched. Prints one line per case and `SANDBOX: PASS` / `SANDBOX: FAIL`; exit 0/1.

Cases
  1  Hermes new/updated skill            -> mirrored to Brain
  2  Brain valid new/updated skill       -> backup + push to Hermes
  3  Brain broken skill                  -> validation gate rejects, Hermes untouched
  4  both sides edited                   -> conflict recorded, `.conflict-<ts>`, Hermes untouched
  5  Brain deletion without --prune-live -> live Hermes skill preserved (and re-mirrored)
  6  secret/junk filter                  -> .env, *token*, __pycache__/*.pyc skipped both ways
  7  idempotent second run               -> 0 writes, fast stat no-op path
"""
from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import skill_sync as ss  # noqa: E402

SKILL_TMPL = """---
name: {name}
description: "Sandbox fixture skill."
version: 1.0.0
---
# {name}

Fixture body for the sandbox suite.
"""

RESULTS: list[tuple[int, bool, str]] = []


def write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_skill(root: pathlib.Path, rel: str, name: str | None = None, body: str = "") -> pathlib.Path:
    sdir = root / rel
    write(sdir / "SKILL.md", SKILL_TMPL.format(name=name or sdir.name) + body)
    write(sdir / "references" / "guide.md", f"# {name or sdir.name} reference\n")
    return sdir


class Sandbox:
    def __init__(self, tag: str):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix=f"ssync-{tag}-"))
        self.hermes = self.root / "hermes"
        self.skills = self.hermes / "skills"
        self.brain = self.root / "brain"
        self.mirror = ss.mirror_root(self.brain)
        make_skill(self.skills, "demo", "demo")

    def sync(self, **kw):
        kw.setdefault("quiet", True)
        return ss.run(brain=self.brain, hermes_skills=self.skills, hermes_home=self.hermes, **kw)

    def manifest(self) -> dict:
        return ss.load_manifest(self.mirror / ss.MANIFEST_NAME)

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def check(n: int, ok: bool, label: str, detail: str = "") -> None:
    RESULTS.append((n, ok, label))
    print(f"[{n}] {'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))


def case1() -> None:
    sb = Sandbox("c1")
    try:
        sb.sync()                                    # baseline
        write(sb.skills / "demo" / "SKILL.md", SKILL_TMPL.format(name="demo") + "\nupdated in hermes\n")
        make_skill(sb.skills, "creative/brand-new", "brand-new")
        sb.sync()
        ok = (sb.mirror / "demo" / "SKILL.md").is_file() and \
             "updated in hermes" in (sb.mirror / "demo" / "SKILL.md").read_text(encoding="utf-8") and \
             (sb.mirror / "creative/brand-new" / "SKILL.md").is_file()
        check(1, ok, "Hermes new/updated skill mirrored to Brain")
    finally:
        sb.close()


def case2() -> None:
    sb = Sandbox("c2")
    try:
        sb.sync()
        make_skill(sb.mirror, "shared/newbie", "newbie")           # brand-new in Brain
        write(sb.mirror / "demo" / "SKILL.md", SKILL_TMPL.format(name="demo") + "\npushed from brain\n")
        res = sb.sync()
        backed = sorted((sb.hermes / "backups").glob("skill-sync-*/demo/SKILL.md"))
        ok = (sb.skills / "shared/newbie" / "SKILL.md").is_file() and \
             "pushed from brain" in (sb.skills / "demo" / "SKILL.md").read_text(encoding="utf-8") and \
             bool(backed) and res["changes"] >= 2
        check(2, ok, "Brain new/updated skill validated, backed up, pushed to Hermes",
              f"backups={len(backed)} changes={res['changes']}")
    finally:
        sb.close()


def case3() -> None:
    sb = Sandbox("c3")
    try:
        sb.sync()
        write(sb.mirror / "broken" / "SKILL.md", "no frontmatter at all\n")
        make_skill(sb.mirror, "badsyntax", "badsyntax")
        write(sb.mirror / "badsyntax" / "scripts" / "x.py", "def broken(:\n    pass\n")
        make_skill(sb.mirror, "productivity/hermes-brain", "hermes-brain",
                   body="\n" + ("x" * 8000) + "\n")
        res = sb.sync()
        ok = not (sb.skills / "broken").exists() and \
             not (sb.skills / "badsyntax").exists() and \
             not (sb.skills / "productivity/hrms-brain").exists() and \
             "pushed" not in str(res["actions"]).lower() and len(res["errors"]) >= 3
        check(3, ok, "broken skills rejected by the validation gate; Hermes untouched",
              f"errors={len(res['errors'])}")
    finally:
        sb.close()


def case4() -> None:
    sb = Sandbox("c4")
    try:
        sb.sync()
        write(sb.skills / "demo" / "SKILL.md", SKILL_TMPL.format(name="demo") + "\nhermes edit\n")
        write(sb.mirror / "demo" / "SKILL.md", SKILL_TMPL.format(name="demo") + "\nbrain edit\n")
        res = sb.sync()
        conflicts = list((sb.mirror / "demo").glob("SKILL.md.conflict-*"))
        hermes_txt = (sb.skills / "demo" / "SKILL.md").read_text(encoding="utf-8")
        m = sb.manifest()
        ok = "hermes edit" in hermes_txt and "brain edit" not in hermes_txt and \
             bool(conflicts) and res["conflicts"] == 1 and \
             any("CONFLICT" in a["op"] for a in res["actions"]) and \
             len(m.get("conflicts") or {}) == 1
        check(4, ok, "both-sides edit -> conflict recorded, .conflict-<ts> kept, Hermes untouched",
              f"conflicts={res['conflicts']} files={[p.name for p in conflicts]}")
    finally:
        sb.close()


def case5() -> None:
    sb = Sandbox("c5")
    try:
        sb.sync()
        (sb.mirror / "demo" / "SKILL.md").unlink()
        res = sb.sync()
        preserved = (sb.skills / "demo" / "SKILL.md").is_file()
        restored = (sb.mirror / "demo" / "SKILL.md").is_file()
        (sb.mirror / "demo" / "SKILL.md").unlink()
        res2 = sb.sync(prune_live=True)
        pruned = not (sb.skills / "demo" / "SKILL.md").exists()
        ok = preserved and restored and pruned and res2["changes"] >= 1
        check(5, ok, "Brain deletion: Hermes preserved + re-mirrored; --prune-live deletes live (backed up)",
              f"preserved={preserved} restored={restored} pruned={pruned}")
    finally:
        sb.close()


def case6() -> None:
    sb = Sandbox("c6")
    try:
        sb.sync()
        write(sb.skills / "demo" / ".env", "SECRET=1\n")
        write(sb.skills / "demo" / "token_store.txt", "abc\n")
        write(sb.skills / "demo" / "__pycache__" / "x.pyc", "junk")
        write(sb.skills / "demo" / "loose.pyc", "junk")
        make_skill(sb.skills, ".archive/old-skill", "old-skill")
        write(sb.skills / ".usage.json", "{}")
        write(sb.skills / "root-junk.txt", "x\n")
        write(sb.mirror / "demo" / "credentials.json", "{}\n")
        sb.sync()
        leaked_to_brain = any((sb.mirror / "demo" / n).exists()
                              for n in (".env", "token_store.txt", "loose.pyc")) or \
                          (sb.mirror / "demo" / "__pycache__").exists() or \
                          (sb.mirror / ".archive").exists() or \
                          (sb.mirror / ".usage.json").exists() or \
                          (sb.mirror / "root-junk.txt").exists()
        leaked_to_hermes = (sb.skills / "demo" / "credentials.json").exists()
        ok = not leaked_to_brain and not leaked_to_hermes
        check(6, ok, "secret/junk filter skips .env, *token*, *.pyc, __pycache__ both directions",
              f"brain_leak={leaked_to_brain} hermes_leak={leaked_to_hermes}")
    finally:
        sb.close()


def case7() -> None:
    sb = Sandbox("c7")
    try:
        sb.sync()
        mp = sb.mirror / ss.MANIFEST_NAME
        before = mp.stat().st_mtime_ns
        t0 = time.perf_counter()
        res = sb.sync()
        ms = (time.perf_counter() - t0) * 1000
        after = mp.stat().st_mtime_ns
        ok = res["noop"] and res["changes"] == 0 and before == after and \
             not any((sb.mirror / "demo").glob("*.conflict-*"))
        check(7, ok, f"idempotent second run: noop, 0 writes ({ms:.1f} ms warm)")
    finally:
        sb.close()


def main() -> int:
    for fn in (case1, case2, case3, case4, case5, case6, case7):
        fn()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print()
    print(f"SANDBOX: {'PASS' if passed == len(RESULTS) else 'FAIL'} ({passed}/{len(RESULTS)})")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
