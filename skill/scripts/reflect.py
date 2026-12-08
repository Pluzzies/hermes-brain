#!/usr/bin/env python3
"""reflect.py — local cross-session reflection (Hindsight-style, stdlib only, $0 API).

Two steps, deliberately split so the model does the synthesis and this tool does the bookkeeping:

  reflect.py --prepare [--since-last | --all]   print a compact Reflection Packet for the
                                                active session to turn into `- [tag: x] rule` lines
  reflect.py --apply <file|->                   validate + dedupe + append those rules to
                                                _brain/lessons_reflected.md, update
                                                _brain/reflect_state.json, refresh the playbook

Nothing leaves the machine and no model is called by this script.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _core  # noqa: E402

STATE_NAME = "reflect_state.json"
REFLECTED_NAME = "lessons_reflected.md"
SEED_NAME = "lessons_seed.md"
LESSONS_NAME = "LESSONS.md"
RULE_RE = re.compile(r"^\s*-\s*\[tag:\s*([^\]]+)\]\s*(.+?)\s*$")
TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
CORRECTION_HINTS = (
    "no,", "no ", "nope", "wrong", "don't", "dont", "instead", "actually", "stop ", "not what",
    "i said", "i told", "fix ", "must ", "should ", "never ", "always ", "why did", "again",
)


def bmap() -> pathlib.Path:
    return _core.brain_map_root()


def load_state() -> dict:
    p = bmap() / STATE_NAME
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(data: dict) -> None:
    p = bmap() / STATE_NAME
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def clean_rule(text: str) -> str:
    return re.sub(r"\s+", " ", COMMENT_RE.sub("", text)).strip()


def parse_rules(text: str):
    for line in text.splitlines():
        m = RULE_RE.match(line)
        if m:
            rule = clean_rule(m.group(2))
            if rule and not rule.startswith("_("):
                yield m.group(1).strip(), rule


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", clean_rule(text).lower()).strip()[:160]


def known_rules() -> dict[tuple[str, str], str]:
    """(tag, normalised rule) -> source label, across every rule the Brain already holds."""
    out: dict[tuple[str, str], str] = {}
    for name, label in ((SEED_NAME, "seed"), (REFLECTED_NAME, "reflected"), (LESSONS_NAME, "lessons")):
        p = bmap() / name
        if p.is_file():
            try:
                for tag, rule in parse_rules(p.read_text(encoding="utf-8", errors="ignore")):
                    out.setdefault((tag.lower(), norm(rule)), label)
            except OSError:
                pass
    sessions = _core.sessions_root()
    if sessions.is_dir():
        for cap in sorted(p for p in sessions.iterdir() if p.is_dir()):
            hp = cap / "00_HANDOFF.md"
            if not hp.is_file():
                continue
            try:
                text = hp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m = re.search(r"(?ms)^##\s+Mistakes\s*&\s*Rules\s*$(.*?)(?=^##\s|\Z)", text)
            if not m:
                continue
            for tag, rule in parse_rules(m.group(1)):
                out.setdefault((tag.lower(), norm(rule)), cap.name)
    return out


def _user_turns(transcript: str):
    """Yield (turn_label, text) for each `### Turn N — User` block."""
    current, label, buf = None, None, []
    for line in transcript.splitlines():
        m = re.match(r"^### Turn (\d+) — User\s*$", line)
        if m:
            if current is not None and buf:
                yield label, "\n".join(buf).strip()
            label, current, buf = f"Turn {m.group(1)}", True, []
            continue
        if re.match(r"^### Turn \d+ — (\w+)\s*$", line):
            if current is not None and buf:
                yield label, "\n".join(buf).strip()
            current, label, buf = None, None, []
            continue
        if current:
            buf.append(line)
    if current is not None and buf:
        yield label, "\n".join(buf).strip()


def prepare(since_last: bool = True, max_corrections: int = 4) -> str:
    state = load_state()
    cutoff = state.get("last_reflected") if since_last else None
    sessions = _core.sessions_root()
    caps = sorted(p for p in sessions.iterdir() if p.is_dir() and (p / "_manifest.json").is_file()) if sessions.is_dir() else []
    known = known_rules()
    known_norms = {k[1] for k in known}

    picked = []
    for cap in caps:
        try:
            m = json.loads((cap / "_manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        updated = str(m.get("updated") or m.get("created") or "")
        if cutoff and updated and updated <= cutoff:
            continue
        picked.append((cap, m, updated))

    lines = [
        "=== REFLECTION PACKET ===",
        f"generated : {datetime.datetime.now().isoformat(timespec='seconds')}",
        f"window    : {'since ' + cutoff if cutoff else 'ALL capsules'}",
        f"capsules  : {len(picked)} considered / {len(caps)} total",
        f"known     : {len(known)} rule(s) already in the Brain (seed + reflected + capsules)",
        "",
        "TASK: read each capsule's evidence below and output ONLY new rules, one per line, in the form",
        "      - [tag: <domain>] <rule stated as an instruction>",
        "      Tags: lowercase, hyphens, 2-40 chars (example: docx-layout, sqlite-safety, supplier-quotes).",
        "      Do not restate a rule that already exists. Then run: reflect.py --apply -",
        "",
    ]
    total_corr = 0
    for cap, m, updated in picked:
        existing = []
        hp = cap / "00_HANDOFF.md"
        if hp.is_file():
            try:
                text = hp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            mm = re.search(r"(?ms)^##\s+Mistakes\s*&\s*Rules\s*$(.*?)(?=^##\s|\Z)", text)
            if mm:
                existing = [clean_rule(r) for _, r in parse_rules(mm.group(1))]
        corrections = []
        tp = cap / "_context" / "transcript.md"
        if tp.is_file():
            try:
                transcript = tp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                transcript = ""
            for label, body in _user_turns(transcript):
                low = body.lower()
                if any(h in low for h in CORRECTION_HINTS) and len(body) > 12:
                    snippet = re.sub(r"\s+", " ", body)[:220]
                    if norm(snippet) not in known_norms:
                        corrections.append(f"{label}: {snippet}")
                if len(corrections) >= max_corrections:
                    break
        total_corr += len(corrections)
        lines.append(f"--- capsule: {cap.name}")
        lines.append(f"    updated: {updated or '(unknown)'} | files: {len(m.get('files') or [])} | owner: {m.get('root_session_id') or '(legacy)'}")
        if m.get("continued_from"):
            lines.append(f"    continued from: {m['continued_from'].get('project')}")
        if existing:
            lines.append(f"    rules already recorded ({len(existing)}):")
            for r in existing[:5]:
                lines.append(f"      · {r[:150]}")
        if corrections:
            lines.append(f"    correction signals ({len(corrections)}):")
            for c in corrections:
                lines.append(f"      ! {c}")
        else:
            lines.append("    correction signals: none in transcript.md")
        lines.append("")

    lines += [
        "=== PACKET END ===",
        f"capsules with signals: {len([1 for c in picked if c])} | correction snippets: {total_corr}",
        "Next: synthesize the rules, then `reflect.py --apply <file-or-stdin>`.",
    ]
    return "\n".join(lines)


def _merge_into_reflected(new_rules: list[tuple[str, str]], stamp: str) -> tuple[int, int]:
    """Append rules to lessons_reflected.md grouped by tag. Returns (added, skipped)."""
    p = bmap() / REFLECTED_NAME
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        text = "# Reflected lessons\n\n"

    sections: dict[str, list[str]] = {}
    order: list[str] = []
    current = None
    for line in text.splitlines():
        m = re.match(r"^##\s+(\S+)\s*$", line)
        if m:
            current = m.group(1).lower()
            order.append(current)
            sections.setdefault(current, [])
            continue
        if current and RULE_RE.match(line):
            sections[current].append(line.rstrip())

    added = skipped = 0
    for tag, rule in new_rules:
        bucket = sections.setdefault(tag.lower(), [])
        if tag.lower() not in order:
            order.append(tag.lower())
        line = f"- [tag: {tag.lower()}] {rule}  <!-- reflected: {stamp[:10]} -->"
        if any(norm(clean_rule(x)) == norm(rule) for x in bucket):
            skipped += 1
            continue
        bucket.append(line)
        added += 1

    out = ["# Reflected lessons", "",
           "Written by `reflect.py --apply`. Merged into `LESSONS.md` by `brain_sync.py`; edit rules here,",
           "never in the generated playbook.", ""]
    for tag in order:
        if not sections.get(tag):
            continue
        out.append(f"## {tag}")
        out.append("")
        out.extend(sections[tag])
        out.append("")
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return added, skipped


def apply_rules(source: str) -> dict:
    raw = sys.stdin.read() if source in ("-", "stdin") else pathlib.Path(source).read_text(encoding="utf-8")
    candidates = list(parse_rules(raw))
    valid, invalid = [], []
    for tag, rule in candidates:
        if not TAG_RE.match(tag):
            invalid.append((tag, rule, "tag must be lowercase letters/digits/hyphens, 2-40 chars"))
        elif len(rule) < 12:
            invalid.append((tag, rule, "rule too short"))
        else:
            valid.append((tag.lower(), rule))

    known = known_rules()
    fresh, dupes = [], []
    for tag, rule in valid:
        if (tag, norm(rule)) in known:
            dupes.append((tag, rule))
        else:
            fresh.append((tag, rule))

    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    added, skipped = _merge_into_reflected(fresh, stamp) if fresh else (0, 0)

    state = load_state()
    state.update({
        "last_reflected": stamp,
        "last_applied": stamp,
        "last_added": added,
        "last_skipped": skipped + len(dupes),
        "total_reflections": int(state.get("total_reflections", 0)) + 1,
    })
    save_state(state)

    if added:
        try:
            import brain_sync
            argv = sys.argv
            try:
                sys.argv = [argv[0], "--quiet"]
                brain_sync.main()
            finally:
                sys.argv = argv
        except Exception:
            pass
    return {"seen": len(candidates), "added": added, "duplicates": len(dupes) + skipped,
            "invalid": len(invalid), "invalid_detail": invalid[:5], "state": str(bmap() / STATE_NAME)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Local cross-session reflection for hermes-brain")
    ap.add_argument("--prepare", action="store_true", help="print a Reflection Packet")
    ap.add_argument("--apply", metavar="FILE_OR_DASH", default=None, help="apply `- [tag: x] rule` lines")
    ap.add_argument("--all", action="store_true", help="with --prepare: ignore the last-reflected cutoff")
    ap.add_argument("--max-corrections", type=int, default=4)
    args = ap.parse_args()

    if args.apply:
        res = apply_rules(args.apply)
        print(f"reflect --apply: {res['seen']} candidate(s) -> {res['added']} added, "
              f"{res['duplicates']} duplicate(s), {res['invalid']} invalid")
        for tag, rule, why in res["invalid_detail"]:
            print(f"  rejected [{tag}] {rule[:80]} — {why}")
        if res["added"]:
            print("  lessons_reflected.md + LESSONS.md + brain_index.db refreshed")
        return 0
    if args.prepare:
        print(prepare(since_last=not args.all, max_corrections=args.max_corrections))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
