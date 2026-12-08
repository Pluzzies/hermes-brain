# `_quarantine/` — cold storage for finished Hermes work

A completed run workspace is not a deliverable. When `~/Downloads` fills up with agent
work products (run harnesses, patch bundles, session exports, verification crops), they
leave the hot folder for cold storage instead of being deleted or folded into a capsule.

```text
~/Downloads/Hermes Agent Brain/_quarantine/
  hermes-YYYYMMDD/
    _MANIFEST.json     every item: name, category, original path, files, bytes, mtime, destination
    _MOVED.md          human-readable list of what moved and where it came from
    _README.md         the contract, in one screen
    runners/  tooling/  exports/  misc/  deliverables/
```

## The contract

1. **Move, never delete.** There is no delete path in `quarantine.py`. A restore puts an item
   back at its recorded original path.
2. **Write before moving.** `_MANIFEST.json`, `_MOVED.md` and `_README.md` are written *before*
   the first `shutil.move`, so an interrupted run still leaves a complete record.
3. **Never under `sessions/`.** Quarantine lives beside the capsule base, never inside it, so
   `audit.py` and `brain_sync.py` never mistake a run workspace for a capsule.
4. **Never a capsule's own files.** `quarantine.py --from` refuses a folder that contains a
   `_manifest.json` or sits inside `sessions/`.
5. **Never auto-move deliverables.** `--category deliverables` is refused unless
   `--allow-deliverables` is passed, and even then the item list must be reviewed first.
6. **Cold storage is not memory.** `brain_search.py` excludes `_quarantine/` by default;
   `--quarantine` searches batch manifests explicitly.

## Classification

| bucket | matches (case-insensitive, on the item name) |
|---|---|
| `runners` | `*-run-*`, `*_R2*`/`*_R3*`/`*_R4*`, `*canary*`, `*acceptance*`, `zipsrc*`, `session-review`, `refl_check` |
| `tooling` | `*.patch`, protocol/brief docs, MCP stubs, `__pycache__`, skills bundles, overnight reports |
| `exports` | `hermes_session*`, `*.export.json`, `SKILLFIX_*`, `SKILL_TREE_*`, `MASTER_ACTION_*`, `ENGINE_*` |
| `misc` | verification crops (`chk_*`, `arr_*`, `refl_*`, `rot_*`), generated docs, APK decompile output |
| `deliverables` | **ask first** — never classified automatically, never moved without `--allow-deliverables` |
| *(unclassified)* | anything else — reported, never moved |

## Commands

```bash
S=~/AppData/Local/hermes/skills/productivity/hermes-brain/scripts

# look first: no writes, no moves
python "$S/quarantine.py" --from ~/Downloads --category all --dry-run

# move one bucket (manifest is written before the first move)
python "$S/quarantine.py" --from ~/Downloads --category runners --apply

# inspect what is in cold storage
python "$S/quarantine.py" --list

# one-command restore of a single item back to its recorded original path
python "$S/quarantine.py" --restore pdf-merge-run-20261004
python "$S/quarantine.py" --restore CHEAP_TOKENS_R3_20260927 --batch hermes-20261126
```

Restore refuses to overwrite an existing path at the destination, and refuses when the
quarantined copy is missing. Nothing is ever lost to a half-finished restore.

## Rescan and the single-ledger contract

`quarantine.py --rescan [--batch <name>]` reconciles a batch from disk. It is **metadata-only**:
nothing is moved or deleted. It recomputes `files` and `bytes` for every item, adds out-of-band
items dropped straight into a category folder (`provenance: "unknown"`, `pass: null`, no invented
original path), and drops entries whose path vanished. Reparse points and junctions are skipped so
a rescan can neither double-count nor escape the batch. It writes `_MANIFEST.json.bak-<ts>` first,
then replaces the ledger atomically (`temp` + `os.replace`) under the same lock `--apply` uses, and
two consecutive runs produce identical counts.

**The ledger-ignore is a name allowlist, not an underscore rule.** Skip exactly `_MANIFEST.json`
(and its `.bak-*`), `_MOVED.md`, `_README.md` and `_PASS<n>.json` at the category root. Items whose
own name starts with an underscore (`_probe_fullpage.png`, `_REVERSAL_LOG.json`, `_p.xlsx`) are
real quarantined items: an `startswith("_")` filter silently drops them and the totals shrink
without anyone noticing.

**Only active items are stock.** A restored or relocated item stays in `items[]` with
`state: "restored"` or `state: "moved_to_provenance"` so the history explains itself, but it is
excluded from `counts`. Every consumer must compare `counts.items` against the count of *active*
items, never against `len(items)`: comparing against the raw list makes correct counts look stale,
and recomputing over all entries re-inflates the total by every restored item.

There is exactly **one** ledger per batch: `_MANIFEST.json`, carrying a `counts` block
(`items`, `files`, `bytes`, `by_category`). `--apply` merges into it and stamps every item with a
`pass` number; no `_PASS2.json` / `_PASS3.json` side-ledgers are left behind. If an older pass
ledger exists, it belongs in `_provenance/` with `superseded_by` pointing at the manifest — on NTFS
`chmod` is advisory, so the directory, not the file mode, is what marks it as history.

When more than one batch exists, `--batch` is mandatory: `--rescan` and `--restore` both fail
closed rather than guessing the newest batch.

## Third-party installers are not Hermes artifacts

`.exe`, `.msi`, `.msix`, `.dmg`, `.pkg`, `.deb` and `.AppImage` files are never classified or
moved unless `--allow-installers` is passed. Only Hermes' own `hermes-setup*` installer is allowed
by default. A 267 MB app installer is not a run workspace.
