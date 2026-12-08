---
name: hermes-brain
description: "Bind session outputs + auto-synced vault in one capsule."
version: 1.0.0
author: Qaynul
co-author: DeepSeek v4.1 Flash 1017
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    category: productivity
    tags: [folders, manifest, deliverables, session-output, vault, memory, context, brain, handoff, search, reflection]
    related_skills: []
---

# Hermes Brain v1.0.0 — Cold Storage + Reflection
> **Budget**: body `<= 7,600` CRLF chars; recipes in `references/lessons.md`; lock/schema in `references/capsule-manifest-and-lock.md`; release/repair in `references/release-and-maintenance.md`; mirror in `references/brain-sync.md`.

Pure Python stdlib. `recall_guard` renders the lock. Triggers: `/hermes-brain`, "hermes brain" (legacy alias: "session foldering").

**Default home (binding)**: every deliverable — 1 file or 100 — is written INSIDE the capsule at `sessions/<Project YYYYMMDD>/01 - Documents/` *before Deliverable #1*. The Brain sits in `~/Downloads` for one-click access; a loose `~/Downloads/` file is intake, never output. Only an explicit user-named path overrides. Chat-only recall scaffolds nothing.

**Invariant**: one activated session = ONE bound capsule fusing deliverables + verbatim vault + session context. Nothing pre-existing outside `RUN_ROOT` is ever moved, renamed or deleted.

## Layout

```text
~/Downloads/Hermes Agent Brain/
  sessions/PROJECT YYYYMMDD/
    00_README.md 00_HANDOFF.md _manifest.json
    01 - Documents/  00 - Inputs/  _source/  _superseded/  _workspace/
    _context/{links.md, skills_used.md, transcript.md}
    _notes/vault/ROOT_SESSION/   mined volumes + cursor/aliases.json
  _brain/{index.md, capsules/, LESSONS.md, lessons_*.md, reflect_state.json,
          brain_index.db, hermes_memory/}
```

## Binding

1. **Any deliverable** (`/hermes-brain`, "hermes brain", legacy "session foldering", or any file the user keeps): `new_run.py "<BRAIN>/sessions" "<PROJECT> YYYYMMDD" --adopt` **before #1** — the parent folder is positional #1, so a single positional is parsed as `base` and dies `error: NAME is required unless --arm is passed`. 0 files yet: `--arm` on Turn 1.
2. **User named a path**: obey it; no capsule.
3. **Read-only recall**: `brain_search.py "<query>"` then `vault_tool.py recall` — no scaffolding.

Continuing: `new_run.py "NEW YYYYMMDD" --continue-from <slug>` records `continued_from` and prints the prior handoff + top lessons.

Re-pointing (a restart, and the old capsule becomes this session's brain): do **not** scaffold — bind the existing capsule to this session id with `scripts/rebind_session.py "<capsule>"`; identification, verification and post-kill repair in `references/session-rebind.md`.

## CLI

```bash
# scripts dir: HERMES_SKILL_DIR when set, else this literal path; pass it as a NATIVE C:/ path
BRAIN="$HOME/Downloads/Hermes Agent Brain"
S="${HERMES_SKILL_DIR:-$HOME/AppData/Local/hermes/skills/productivity/hermes-brain}/scripts"
python "$S/new_run.py" "$BRAIN/sessions" "PROJECT YYYYMMDD" --adopt [--continue-from SLUG]
python "$S/mine_session.py"                       # inputs + links + skills + transcript + handoff
python "$S/quarantine.py" --category runners --from ~/Downloads --dry-run [--rescan BATCH]
python "$S/register.py" --purpose "01 - Documents/spec.docx=Final spec"
python "$S/rearrange.py" --supersede "LIVE|NEW" --reason "v2"
python "$S/audit.py"                              # gate: exit 0
python "$S/brain_search.py" "supplier quote" --limit 5 [--type input|deliverable|link|skill|lesson]
python "$S/brain_search.py" --lessons "docx layout"
python "$S/reflect.py" --prepare [--since-last | --all]   # reflection packet for this session
python "$S/reflect.py" --apply -                          # apply `- [tag: x] rule` lines from stdin
python "$S/skill_sync.py" [--dry-run] [--direction D] [--prune-live]   # 3-way skill mirror
python "$S/brain_sync.py"; python "$S/status.py"
python "$S/vault_tool.py" recall --query "KEYWORDS" --around 1
```

## Skill mirror (v1.0.0)

`skill_sync.py` mirrors `HERMES_HOME/skills/` into `_brain/hermes_memory/skills/` three-way with
hash baselines, a fail-closed push gate (frontmatter, `py_compile`, hermes-brain `<= 7,600` CRLF +
pinned), backup + atomic replace, and `.conflict-<ts>` instead of overwrites; deletions need
`--prune-live`. Auto-runs via `brain_sync`/`new_run`/`audit` (`references/brain-sync.md`).

## Reflection (local, $0)

`reflect.py` is local Hindsight-style synthesis (no DB, no API): `--prepare` prints a packet;
`--apply` validates and dedupes `- [tag: <domain>] <rule>` lines into `_brain/lessons_reflected.md`
and refreshes `LESSONS.md` + `brain_index.db`.

## Miner behaviour (idempotent, atomic)

- **`00 - Inputs/`** — copied (never moved) unless loose in `Downloads/`; MD5-deduped; free-space checked before any file > 500 MB; secrets denylisted.
- **`_context/`** — `links.md` (http(s) with turn provenance; localhost/schema.org/w3.org/`data:` filtered), `skills_used.md`, `transcript.md` (tool payloads stripped).
- **`00_HANDOFF.md`** — auto block regenerated between the `AUTO:BEGIN/END` markers; Goal, Key Decisions, Mistakes & Rules, Next Steps are human-owned.

## Rules

- **A pre-existing mess is not an invitation**: never propose a whole-of-`Downloads` cleanup. In `sessions/`, any sibling with `_manifest.json` and a different project name is auto-recognised as foreign — never move or delete it.
- **Secrets never enter the Brain**: `_brain/hermes_memory/` mirrors only `MEMORY.md`, `USER.md`, the skills inventory and the filtered skill tree (`.env*`/`*token*`/`*secret*`/`*credential*`/`__pycache__` excluded); `config.yaml`, keys and `state.db` have no code path into it.
- **`_manifest.json.lock` is the tool's own lock**; close out: notes → `register.py` → delete the lock → `audit.py`.
- **Deliverables only in numbered sections**; `00 - Inputs/` and `_context/` are tool-owned.
- **Zero-clutter intake**: a loose `~/Downloads/` input is renamed from content, MD5-verified, copied, then deleted; everything else is copy-only (`--no-intake` disables renaming; `references/downloads-quarantine.md`).
- **Search first, read second**: `brain_search.py` is discovery, the capsule is the truth; verbatim facts (prices, hashes, code) need `vault_tool.py recall`.
- **A completed run workspace leaves Downloads for `_quarantine/<date>/<category>/` with a manifest — never `sessions/`, never deletion.**
- **Only loose `Downloads/` files are renamed and removed**; every other source is copy-only, and a copy that fails MD5 parity is deleted from the capsule while the original stays.
- **Moved-in files need a purpose each**: `register.py --purpose PATH=TEXT` is repeatable but single-file — after moving a tree into a numbered section, pass one flag per file in ONE call, or `audit.py` reports a missing purpose for every file and exits FAIL.
- **DB, ZIP & shell safety**: `state.db` read-only (`?mode=ro`), `os.replace` for renames, pinned ZIP timestamps.
- **Traps**: audit PASS ≠ bound; verifier reports go under `_workspace/<run>/audit/`; external citations flagged as orphans are not defects; give subagents absolute `RUN_ROOT/...` paths; **a remembered capsule path is not evidence** — trust `where.py --session` over memory. A template-empty `02 - Supporting Files/` counts as a problem — `rmdir` it before the gate.

## Verification

- [ ] `audit.py --self-check` exits `0`; `SKILL.md` `<= 7,600` CRLF chars; `status.py` prints its one-line badge.
- [ ] `skill_sync.py --dry-run` plans cleanly; `status.py` shows the `skills mirror` line `[OK]`.
- [ ] `reflect.py --prepare` prints a packet; `--apply -` accepts valid rules, rejects bad tags/dupes; `_brain/hermes_memory/` holds exactly 3 files and no secrets.
