# Locate session binding (--session), file history (--history), or exact vault birth turns (--why).
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _core  # noqa: E402


def resolve_provenance_turns(root_path: pathlib.Path, vault_ref: str, around: int = 1) -> list[dict]:
    # Resolve vol_0001...json#turn-14 directly from RUN_ROOT/_notes/vault/ (works 100% offline!).
    if "#turn-" not in vault_ref:
        return []
    vol_name, turn_s = vault_ref.split("#turn-", 1)
    try:
        center = int(turn_s)
    except ValueError:
        return []
    vbase = root_path / "_notes" / "vault"
    if not vbase.exists():
        return []
    for sdir in sorted(p for p in vbase.iterdir() if p.is_dir()):
        cand = sdir / vol_name
        if not cand.exists() and (sdir / (vol_name + ".gz")).exists():
            cand = sdir / (vol_name + ".gz")
        if not cand.exists() and (sdir / "aliases.json").exists():
            aliases = json.loads((sdir / "aliases.json").read_text(encoding="utf-8"))
            seen: set[str] = set()
            cur = vol_name
            while cur in aliases and cur not in seen:
                seen.add(cur)
                cur = aliases[cur]
            if (sdir / cur).exists():
                cand = sdir / cur
            elif (sdir / (cur + ".gz")).exists():
                cand = sdir / (cur + ".gz")
        if cand.exists():
            msgs = _core.load_json_or_gz(cand).get("messages", [])
            if not msgs:
                return []
            lo = max(0, center - around)
            hi = min(len(msgs) - 1, center + around)
            out = []
            for idx in range(lo, hi + 1):
                msg = msgs[idx]
                raw_txt = str(msg.get("content") or msg.get("tool_calls") or "")
                snippet = raw_txt[:320].replace("\n", " ")
                out.append({"volume": cand.name, "turn": idx, "role": msg.get("role"), "excerpt": snippet})
            return out
    return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", default=None, help="run folder path (optional when session is bound)")
    ap.add_argument("query", nargs="?", default=None, help="filename fragment; omit to list all")
    ap.add_argument("--session", nargs="?", const="", default=None, help="print bound/armed session JSON")
    ap.add_argument("--history", action="store_true", help="show move/supersede history")
    ap.add_argument("--why", action="store_true", help="also open embedded _notes/vault/ to show turns that produced the file")
    args = ap.parse_args()

    explicit_sid = args.session if (args.session is not None and args.session != "") else None

    if args.session is not None and args.root is None and args.query is None:
        try:
            chain = _core.session_lineage(explicit_sid)
        except _core.SessionIdRequired as e:
            print(json.dumps({"state": "error", "error": str(e)}, indent=2))
            return 2
        root_sid = str(next(iter(chain)))
        entry = _core.resolve_bound_entry(explicit_sid, chain=chain)
        if not entry:
            print(json.dumps({"state": "unbound", "root_session_id": root_sid, "lineage": chain, "root": None}, indent=2))
            return 0
        out = dict(entry)
        if out.get("root"):
            out["exists_on_disk"] = os.path.isdir(out["root"])
            if out["exists_on_disk"]:
                out["embedded_vault"] = _core.summarize_embedded_vault(pathlib.Path(out["root"]))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    root_arg, query_arg = args.root, args.query
    if root_arg and not os.path.isdir(os.path.expanduser(root_arg)) and query_arg is None:
        query_arg, root_arg = root_arg, None

    root_path = _core.require_run_root(root_arg, explicit_sid)
    m = json.loads((root_path / "_manifest.json").read_text(encoding="utf-8"))

    q = (query_arg or "").lower()
    matches = [e for e in m.get("files", []) if q in e["path"].lower()]
    if not matches:
        print(f"no file in the manifest matches {query_arg!r}")
        moving = [ev for ev in m.get("events", []) if q and q in (ev.get("from", "") + ev.get("to", "")).lower()]
        for ev in moving:
            ts_head = str(ev.get("ts", ""))[:19]
            print(f"   {ts_head}  {ev.get('from')} -> {ev.get('to')}")
        return 1

    for e in matches:
        on_disk = (root_path / e["path"]).exists()
        vref = e.get("vault_ref") or "(unlinked)"
        print(e["path"])
        print(f"   status: {e.get('status', 'live')} | {e.get('bytes', '?')} bytes | vault_ref: {vref}")
        print(f"   purpose: {e.get('purpose') or '(none)'} | on disk: {'yes' if on_disk else 'NO'}")
        chain_ev, cur = [], e["path"]
        for ev in reversed(m.get("events", [])):
            if ev.get("to") == cur:
                chain_ev.append(ev)
                cur = ev.get("from")
            elif ev.get("action") == "supersede" and ev.get("from") == e["path"]:
                chain_ev.append(ev)
        if chain_ev or args.history or args.why:
            for ev in reversed(chain_ev):
                reason = f" ({ev['reason']})" if ev.get("reason") else ""
                ts_head = str(ev.get("ts", ""))[:19]
                print(f"   event: {ts_head} ({ev['action']}) {ev.get('from')} -> {ev.get('to')}{reason}")
        if args.why and e.get("vault_ref"):
            turns = resolve_provenance_turns(root_path, e["vault_ref"], around=1)
            if turns:
                print(f"   provenance from embedded vault ({e['vault_ref']}):")
                for t in turns:
                    print(f"      ({t['volume']} turn {t['turn']} | {t['role']}) {t['excerpt']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
