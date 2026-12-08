# Hermes Brain v1.0.0 — share pack

One folder per session: deliverables, the verbatim vault and the session's context — plus a
full-text index over every capsule, a global lessons playbook, a local reflection loop and cold
storage for finished work.

## Install (one command)

```bash
python install.py
```

Options: `--hermes-home <path>` and `--brain-root <path>` (defaults: the standard Hermes home,
and `~/Downloads/Hermes Agent Brain`). The installer backs up anything it replaces under
`<hermes-home>/backups/`, pins the skill, sets `HERMES_BRAIN_ROOT`, creates the Brain skeleton,
then runs `audit.py --self-check` (must print `SELF-CHECK: PASS`) and `status.py`.

**Restart the Hermes gateway afterwards** — `recall_guard` is loaded at startup.

## Layout

```text
~/Downloads/Hermes Agent Brain/
  sessions/PROJECT YYYYMMDD/
    00_README.md  00_HANDOFF.md  _manifest.json
    01 - Documents/   00 - Inputs/   _source/  _superseded/  _workspace/
    _context/{links.md, skills_used.md, transcript.md}
    _notes/vault/ROOT_SESSION/      1M-token verbatim volumes
  _quarantine/hermes-YYYYMMDD/      cold storage (runners | tooling | exports | misc)
  _brain/index.md                   compact map (active + latest 30 + total)
  _brain/capsules/<slug>.md
  _brain/LESSONS.md                 playbook (seed + reflected + capsules)
  _brain/lessons_seed.md            hand-written rules
  _brain/lessons_reflected.md       written by reflect.py --apply
  _brain/brain_index.db             FTS5 index
  _brain/hermes_memory/             read-only mirror: MEMORY.md, USER.md, skills_inventory.md, skills/
```

## Status

`status.py` prints a one-line summary of the bound capsule and the Brain index.

## Daily use

```bash
python skill/scripts/new_run.py "Sample Project" --adopt   # bind a capsule before deliverable #1
python skill/scripts/mine_session.py                          # inputs, links, skills, transcript, handoff
python skill/scripts/register.py --purpose "01 - Documents/spec.docx=Final spec"
python skill/scripts/audit.py                                 # gate: exit 0
python skill/scripts/brain_search.py "supplier quote"          # search everything
python skill/scripts/brain_search.py --lessons "docx layout"   # ask the playbook
python skill/scripts/reflect.py --prepare                      # reflection packet
python skill/scripts/reflect.py --apply -                      # capture the new rules
python skill/scripts/skill_sync.py --dry-run                   # 3-way skill mirror, plan only
python skill/scripts/quarantine.py --from ~/Downloads --category runners --dry-run
```

## Skill mirror

`skill_sync.py` keeps your live skills and the Brain in three-way sync:

```text
<HERMES_HOME>/skills/  <->  <HERMES_BRAIN_ROOT>/_brain/hermes_memory/skills/
```

- **New or edited in Hermes** -> copied into the Brain automatically (every `brain_sync.py`,
  `new_run.py` and `audit.py` run triggers it; `--no-skill-sync` skips one run).
- **New or edited in the Brain** (e.g. a skill drafted by another agent) -> validated, backed up
  under `<HERMES_HOME>/backups/skill-sync-<ts>/`, then pushed atomically into Hermes.
  Validation is fail-closed: a non-empty `SKILL.md` with `name:` frontmatter, every `.py` must
  compile, and `hermes-brain` itself must stay `<= 7,600` CRLF body chars and pinned.
- **Both sides edited** -> conflict: your live skill is left untouched, the Brain copy is kept as
  `<file>.conflict-<ts>`, and `status.py` shows `[CONFLICT: n]`.
- **Deletions**: a Hermes deletion mirrors into the Brain; a Brain deletion never deletes a live
  skill unless you pass `--prune-live` (backed up first).
- `.env*`, `*secret*`, `*token*`, `*credential*`, `__pycache__`, `*.pyc`, `.hub`, `.locks` and
  `.archive` are excluded in both directions.

`_SYNC_MANIFEST.json` stores an md5 + size + mtime baseline for both sides; a run where nothing
changed only walks and stats the trees (no hashing, no writes). Full contract:
`skill/references/brain-sync.md`. The mirror holds **your** skills only — nothing personal ships
inside this pack.

Flush command: `python skill/scripts/skill_sync.py --resolve-conflicts keep-hermes` (or `keep-brain`).

## Quarantine — cold storage, never deletion

A finished run workspace is not a deliverable. `quarantine.py` classifies top-level items into
`runners`, `tooling`, `exports`, `misc` (and never touches `deliverables` without
`--allow-deliverables`), writes `_MANIFEST.json` + `_MOVED.md` + `_README.md` **before** the first
move, and moves them to `_quarantine/hermes-YYYYMMDD/<category>/`. It refuses to source from
`sessions/` or from any folder holding a capsule manifest, and it has no delete path.

```bash
python skill/scripts/quarantine.py --list
python skill/scripts/quarantine.py --restore <item-name> [--batch hermes-YYYYMMDD]
python skill/scripts/quarantine.py --rescan [--batch hermes-YYYYMMDD]   # metadata-only reconciliation
```

`--rescan` rebuilds the ledger from disk: exact files/bytes, out-of-band items added with
`provenance: "unknown"`, vanished entries dropped, restored ones kept as `state: "restored"`.
It ignores `_`-prefixed ledger files (`_MANIFEST.json`, `_PASS*.json`, `_MOVED.md`, `_README.md`),
skips junctions, writes a timestamped backup and replaces the ledger atomically. Third-party app
installers (`.exe`, `.msi`, `.dmg`, …) are never moved unless `--allow-installers` is passed;
`--batch` is mandatory once more than one batch exists.

Cold storage is excluded from `brain_search.py` by default; `brain_search.py --quarantine "<q>"`
searches the batch manifests when you ask for it.

## Reflection (local, $0)

`--prepare` reads `_brain/reflect_state.json` and only looks at capsules updated since the last
reflection (`--all` rescans everything). `--apply` rejects malformed tags, skips duplicates against
the seed, the reflected file and every capsule handoff, stamps each new rule with a date, and
refreshes `LESSONS.md` and `brain_index.db`.

## Zero-clutter `~/Downloads/`

When a shared input sits loose in `~/Downloads/`, `mine_session.py` reads its content, renames it
`<YYYYMMDD>_<content-slug>.<ext>`, copies it into `00 - Inputs/`, verifies MD5 parity and only then
deletes the original. Run workspaces matching `*-run-*` or `zipsrc*`, and anything inside
`_quarantine/`, are never taken as inputs. **Files anywhere else — Desktop, Documents, repos — are
copy-only.** `--no-intake` turns renaming and deletion off entirely.

## Session lineage

`session_lineage()` never walks Telegram/WhatsApp reset chains, so one capsule cannot absorb
another conversation's history; subagent and same-session compaction links are still followed. With
no session id available the CLI fails closed instead of guessing, and `record_active_run()` stamps
exactly one session key. `--include-ancestors` restores the old walk when you want it.

## Handoff to another agent (Antigravity, Claude Code, Codex, …)

1. Open the capsule and read `00_HANDOFF.md`: the `## Auto Status` block lists live deliverables,
   inputs and context counts; the human sections hold goal, decisions, rules and next steps.
2. Point the agent at the capsule root and tell it to write **inside** a numbered section, never at
   the base folder.
3. It can discover prior work with `brain_search.py "<query>"`; for exact quotes, prices, hashes or
   code it must use `vault_tool.py recall`, not the index.
4. After it writes a file: `register.py --purpose "<path>=<what it is>"` then `audit.py`.
5. Rules it must not break: never move pre-existing files outside the capsule, never copy
   `.env`/`state.db` into the Brain, never edit inside the `<!-- AUTO:BEGIN -->` block.

## One-line smoke test

```bash
python skill/scripts/brain_search.py "handoff" --limit 3
```

## What is deliberately absent

No `.env`, no `config.yaml`, no `state.db`, no session data, no capsule names, no API keys and no
personal paths. The pack contains only the skill, the plugin, the installer and this README.

## License

MIT — see `LICENSE`.
