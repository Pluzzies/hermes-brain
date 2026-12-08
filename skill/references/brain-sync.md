# Skill mirror — `skill_sync.py` contract (hermes-brain v1.0.0)

## When to use

Load this when a skill exists on one machine but not the Brain, when `status.py` shows
`skills mirror ... [CONFLICT: n]`, when you are about to edit a skill in the Brain mirror instead of
`HERMES_HOME/skills/`, or when you need to move skills between two Hermes installs.

## What it is

A three-way, hash-tracked mirror between the live skill tree and the Brain:

```text
<HERMES_HOME>/skills/                              (live, authoritative for Hermes)
        <->  atomic copy / validated push  <->
<HERMES_BRAIN_ROOT>/_brain/hermes_memory/skills/   (mirror, travels with the Brain)
```

`_SYNC_MANIFEST.json` and `_SYNC.lock` live inside the mirror root and are never synced.
Pure Python stdlib; no network, no model, no database.

## Manifest schema

```json
{
  "version": 1,
  "synced_at": "YYYY-MM-DDTHH:MM:SS",
  "files": {
    "<relative/posix/path>": {
      "h": {"md5": "...", "size": 1234, "mtime_ns": 1700000000000000000},
      "b": {"md5": "...", "size": 1234, "mtime_ns": 1700000000000000000},
      "synced_at": "YYYY-MM-DDTHH:MM:SS"
    }
  },
  "conflicts": {"<rel>": {"ts": "...", "reason": "both-modified|delete-vs-modify|both-new-diverged",
                           "hermes_md5": "...", "brain_md5": "..."}},
  "last_run": {"ts": "...", "changes": 0, "direction": "both", "prune_live": false}
}
```

`h`/`b` are the last-synced baselines, one per side (`null` = absent at baseline time). A stat pair
that still equals the cached baseline is trusted without re-hashing; any mismatch re-hashes only
that one file. This is what makes a warm no-op run a walk + stat pass instead of a full re-hash.

## Locking and writes

- Every read and every update of `_SYNC_MANIFEST.json` happens under a kernel lock on `_SYNC.lock`
  (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX, via `_core.file_lock`). Parallel Hermes
  sessions cannot interleave writes; the OS releases the lock if the owner dies.
- The manifest is written with `.tmp` + `os.replace()`; every file copy writes a `.tmp` in the
  destination directory and `os.replace()`s it, so a crash never leaves half-written skills —
  including when the file being replaced is `skill_sync.py` itself.

## Reconciliation rules (default `--direction both`)

| Baseline | Hermes | Brain | Action |
|---|---|---|---|
| any | changed | unchanged | copy Hermes -> Brain (rule 1) |
| any | unchanged | changed | validation gate -> backup -> push Brain -> Hermes (rule 2) |
| any | changed | changed (different content) | **conflict**: Hermes untouched, Brain copy kept beside itself as `<file>.conflict-<ts>`, recorded in the manifest (rule 3) |
| any | changed | changed (same content) | baselines refreshed, no write |
| exists | deleted | unchanged | file removed from the mirror |
| exists | unchanged | deleted | live file PRESERVED and re-mirrored (unless `--prune-live`) |
| exists | deleted | changed | conflict `delete-vs-modify`, nothing overwritten |
| none | present | present, same md5 | adopted into the manifest (first run on an existing pair) |

A conflict is recorded once and acknowledged: the manifest baselines both sides, so the next run
does not re-warn. `status.py` keeps showing the count until `--resolve-conflicts` clears it.

## Pre-push validation gate (Brain -> Hermes only)

Any failure rejects the whole skill folder (fail closed) and Hermes stays untouched:

1. the folder holds a non-empty `SKILL.md`;
2. `SKILL.md` starts with `---` and the frontmatter carries `name:`;
3. every `.py` in the folder compiles (`py_compile.compile(..., doraise=True)`);
4. for `hermes-brain` only: body `<= 7,600` CRLF chars **and** `skills/.usage.json` must not have it
   unpinned (the pin must survive every push).

Before overwriting an existing Hermes file it is copied to
`<HERMES_HOME>/backups/skill-sync-<YYYYmmdd-HHMMSS>/<rel>`; new files need no backup.

## Exclusions (both directions, file basenames and directory names)

`__pycache__/`, `.git/`, `.venv/`, `node_modules/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`;
`*.pyc`, `.DS_Store`, `Thumbs.db`, `.usage.json`, `*.bak*`, `*.tmp`, `*.conflict-*`, `.env*`,
`*secret*`, `*token*`, `*credential*`, and every `_SYNC*` state file.

Directory names are not name-filtered beyond the list above, so a skill whose folder is named e.g.
`token-cost-reconciliation` still mirrors; only its files are subject to the basename rules.

## CLI

```bash
python skill_sync.py                          # safe 3-way sync
python skill_sync.py --dry-run                # plan only, zero writes
python skill_sync.py --direction to-brain     # Hermes -> Brain only
python skill_sync.py --direction to-hermes    # Brain -> Hermes only
python skill_sync.py --prune-live             # allow Brain deletions to delete live skills (backed up)
python skill_sync.py --resolve-conflicts keep-hermes
python skill_sync.py --resolve-conflicts keep-brain   # still validated + backed up
python test_skill_sync.py                     # isolated 7-case sandbox (SANDBOX: PASS)
```

Exit codes: `0` clean, `1` validation/read errors, `2` unresolved conflicts. `--quiet` suppresses the
action list but still prints conflicts and errors (that is the non-blocking warning used by the
auto-hooks). `brain_sync.py --no-skill-sync` skips the mirror for one run.

## Wiring

- `brain_sync.py` runs the mirror before the memory mirror and the FTS5 rebuild, so the generated
  `skills_inventory.md` and the index see the post-sync tree. Mirrored `SKILL.md` and
  `references/*.md` are indexed (`kind = skill`).
- `new_run.py` and `audit.py` call `skill_sync.auto()` — fail-open, non-fatal, never blocks a task;
  the stat fast-path makes the common case a no-op walk.
- `status.py` prints
  `skills mirror : <N> skill(s) · <M> file(s) · synced <YYYY-MM-DD HH:MM>  [OK | CONFLICT: <K>]`.

## Recovery

- **Both sides edited by mistake** -> `--resolve-conflicts keep-hermes` (or `keep-brain`), then
  `brain_sync.py`.
- **Manifest deleted** -> next run adopts identical files silently and raises `both-new-diverged`
  conflicts for files that differ; resolve them explicitly, never by hand-copying over Hermes.
- **Brain moved** -> nothing to repoint: the mirror is resolved from `HERMES_BRAIN_ROOT` on every run.
- **Mirror polluted** -> delete `_brain/hermes_memory/skills/` and run `brain_sync.py`: every Hermes
  skill is re-copied (rule 1) and the manifest starts clean.
