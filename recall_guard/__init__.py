# recall_guard v1.0.0: Two-tier FTS5 verbatim recall + hermes-brain capsule lock + brain-map discovery.
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sqlite3
import sys

SECTION_ID = "recall_guard"

BASE_SECTION = (
    "Compaction summaries and pruned tool outputs are lossy and read confidently even when exact details were dropped.\n"
    "- NEVER reconstruct earlier prices, paths, CLI flags, hashes, IDs, code blocks, quotes, or user decisions from memory or a compaction summary.\n"
    "- Before answering any question about earlier specifics, or acting on an earlier constraint no longer visible verbatim in recent turns, execute two-tier recall FIRST:\n"
    "  1. Tier 1 (fast FTS5): call `session_search` over `state.db` for quick lookup.\n"
    "  2. Tier 2 (uncapped 1-shot capsule + DB recall): if `session_search` truncates a hit (~2,000-char cap) or omits raw tool outputs/args from this chat, load skill `hermes-brain` and run:\n"
    '     `python "${HERMES_SKILL_DIR}/scripts/vault_tool.py" recall --query "KEYWORDS" --around 1`\n'
    "- Provenance on request: when citing a recalled figure, path, quote, or snippet, copy the `receipt` field the tool returned verbatim (never invent a rowid, never reuse an example). If absent from both tiers, state plainly that it was not found.\n"
    "- Cross-session discovery (mandatory): for any question about prior sessions, past projects or earlier lessons, run `brain_search.py \"<query>\"` FIRST (FTS5 over every capsule, including `00 - Inputs/` and every `00_HANDOFF.md`), read the hit\'s `00_HANDOFF.md`, check `brain_search.py --lessons \"<task>\"` (the global playbook in `_brain/LESSONS.md`), then verify exact facts with `vault_tool.py recall` — still mandatory for verbatim quotes, prices, hashes and code. The index is the map, the capsule is the truth.\n"
    "- Capsule lock (DEFAULT, not opt-in): any session that will write a deliverable — even 1 file — scaffolds inside `~/Downloads/Hermes Agent Brain/sessions/<Project YYYYMMDD>/` BEFORE Deliverable #1: load `hermes-brain`, run `where.py --session`, then `new_run.py \"<PROJECT> YYYYMMDD\" --adopt` (0 files yet: `--arm` on Turn 1). `/hermes-brain`, \"hermes brain\" and legacy \"session foldering\" are explicit triggers for exactly the same rule. Obey a user-named output path instead; chat-only and read-only recall turns scaffold nothing."
    "- Every capsule carries `00_HANDOFF.md` (goal, decisions, rules, next steps + a regenerated auto block), `00 - Inputs/` (user files copied, never moved) and `_context/{links,skills_used,transcript}.md`; `mine_session.py` refreshes them (a file loose in `~/Downloads/` is renamed from its content and removed only after an MD5-verified copy), `brain_sync.py` mirrors MEMORY.md/USER.md/skills_inventory.md into `_brain/hermes_memory/` — never `.env`, `config.yaml`, keys or `state.db` — and `reflect.py --prepare` / `--apply` turns session corrections into new `[tag: …]` rules."
)


def _detect_live_capsule() -> str:
    try:
        sid = os.environ.get("HERMES_SESSION_ID")
        if not sid:
            return ""
        if os.environ.get("HERMES_HOME"):
            home = pathlib.Path(os.environ["HERMES_HOME"]).expanduser()
        elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA") and (pathlib.Path(os.environ["LOCALAPPDATA"]) / "hermes").exists():
            home = pathlib.Path(os.environ["LOCALAPPDATA"]) / "hermes"
        else:
            home = pathlib.Path.home() / ".hermes"
        reg_p = home / "ai_memory_vault" / "active_runs.json"
        if not reg_p.exists():
            return ""
        runs = json.loads(reg_p.read_text(encoding="utf-8")).get("runs", {})
        chain, cur, seen = [str(sid)], str(sid), {str(sid)}
        db_p = home / "state.db"
        if db_p.exists():
            uri = f"{db_p.resolve().as_uri()}?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as conn:
                while cur:
                    r = conn.execute("SELECT parent_session_id FROM sessions WHERE id = ?", (cur,)).fetchone()
                    parent_val = next(iter(r), None) if r else None
                    parent = str(parent_val) if parent_val else None
                    if parent and parent not in seen:
                        seen.add(parent)
                        chain.append(parent)
                        cur = parent
                    else:
                        break
        for candidate in chain:
            entry = runs.get(str(candidate))
            if entry and entry.get("state") == "bound" and entry.get("root"):
                return (
                    f"\n- LIVE BOUND CAPSULE FOR THIS SESSION LINEAGE: `{entry['root']}` "
                    f"(embedded vault: `{entry.get('vault_root')}`). Route 100% of deliverables inside this folder!"
                )
            if entry and entry.get("state") == "armed":
                return (
                    f"\n- LIVE ARMED SESSION AT BASE `{entry.get('base')}`: "
                    "run `new_run.py --adopt` BEFORE writing Deliverable #1!"
                )
    except Exception:
        return ""
    return ""


def _render_section(session_info=None, *args, **kwargs):
    try:
        sid = None
        if session_info is not None and hasattr(session_info, "get"):
            sid = session_info.get("session_id")
        if sid:
            old = os.environ.get("HERMES_SESSION_ID")
            os.environ["HERMES_SESSION_ID"] = str(sid)
            try:
                return BASE_SECTION + _detect_live_capsule()
            finally:
                if old is None:
                    os.environ.pop("HERMES_SESSION_ID", None)
                else:
                    os.environ["HERMES_SESSION_ID"] = old
    except Exception:
        pass
    return BASE_SECTION + _detect_live_capsule()


def register(ctx):
    ctx.register_system_prompt_section(SECTION_ID, _render_section)
