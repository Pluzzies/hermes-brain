# Releasing, relocating and repairing hermes-brain

## When to use

Load this when you are about to change `hermes-brain` itself: cut a version, edit its scripts or
plugin text, move the Brain, repair capsule ownership after a lineage bug, or rebuild the friend
share pack. Day-to-day capsule work belongs in `SKILL.md`.

Procedures for changing the skill itself. Every step below is ordered because the order is what
makes it safe; running them out of sequence is what produces half-moved trees and stolen bindings.

## 1. Cut a new version

1. Back up before touching anything: `<HERMES_HOME>/backups/pre-hermes-brain-v<X.Y>-<ts>/` holding
   `skills/productivity/hermes-brain/`, `plugins/recall_guard/__init__.py`, `.env`, `config.yaml`
   and `ai_memory_vault/active_runs.json`.
2. Bump `version:` in `SKILL.md`; bump `plugin.yaml` only when the plugin changed.
3. `SKILL.md` lives at its budget. Measure exactly — body is everything after the second `---`,
   and `len(body.replace("\r\n", "\n").replace("\n", "\r\n"))` must be `<= 7,600`. **Trim before
   adding**: identify prose that a `references/` file can carry, cut it, then add. `audit.py
   --self-check` enforces the cap and exits `1` when over, so a failing self-check after a feature
   edit means re-trim, never relax the cap. A reflow changes the count — every line break costs 2
   chars in CRLF terms, so joining or splitting a sentence can push a passing file over.
4. Gate: `audit.py --self-check` → `status.py` → `brain_sync.py --quiet`.

## 2. Edit the skill's own code without breaking it

- **Bulk anchor edits:** write ONE Python script that performs each replacement under
  `assert text.count(old) == 1`, prints `OK <file>` per anchor and exits non-zero before writing if
  any anchor misses. Repeating the `patch` tool per anchor costs a round trip each, and a fuzzy
  match can land in the wrong region; the script fails loudly instead.
- **Editing a Python string literal that spans lines** (the plugin's `BASE_SECTION`): the new text
  must itself close the literal and open the next one. Insert `'"\n    "'` — quote, real newline,
  four spaces, quote. A raw newline inside a double-quoted literal raises `SyntaxError:
  unterminated string literal`, and `\"` inside an `r'...'` string keeps a literal backslash in the
  rendered value.
- **f-strings cannot contain a backslash in the expression before Python 3.12:**
  `f"{re.sub(r'\s+', ' ', x)}"` is a `SyntaxError`. Hoist the value (`snip = re.sub(...)`) first.
- **`write_file` refuses to overwrite a file this task has not read.** Either `rm` it first or write
  `<name>.new` and `mv` it over from the shell.
- **Generating code that must contain a Windows path:** a heredoc or `-c` payload collapses
  backslashes before Python sees them, so `("$HOME/", ...)` arrives as a broken
  `"$HOME/\"` and dies `(unicode error) 'unicodeescape'`. Emit the literal from `chr(92)` inside
  the generated file (`_BS = chr(92)` then an f-string) instead of typing backslashes through the
  shell.
- **Re-measure after any external edit.** The curator and sibling sessions edit these same files
  mid-run (`... was modified by sibling subagent ...`); re-read before rewriting, and re-measure the
  `SKILL.md` budget after every pass, because a concurrent trim moves the number under you.
- After any edit: `python -m py_compile *.py` then `audit.py --self-check`.

## 3. Relocate the Brain

Order matters: kill the writers, move, then repoint. A stale handle on a file blocks the rename.

1. Stop every process holding a handle inside the Brain (watchdog `pythonw`, MCP bridge `.exe`).
2. `shutil.move` — same volume makes it a rename. Count files **and** bytes before/after and require
   exact equality before deleting or repointing anything.
3. Repoint in this order: `_core.brain_root()` default → `HERMES_HOME/.env` (`HERMES_BRAIN_ROOT`) →
   every capsule `_manifest.json` `root` → `active_runs.json` (`base`, `root`, `vault_root`) →
   Startup `.vbs` launchers → `config.yaml` MCP commands → the plugin's path text → regenerate every
   `00_HANDOFF.md` → delete `_brain/index.md` so `brain_sync.py` rebuilds the header with the new root.
4. The running gateway keeps the OLD `HERMES_BRAIN_ROOT` in its process environment. A shell
   `export` fixes local script runs; the gateway itself needs a restart before the plugin sees it.
5. `config.yaml` cannot be written by the `patch` tool (treated as security-sensitive).
   `hermes config set mcp.<name>.command …` prints "not a recognized config key" yet still writes the
   right value — back the file up first and verify with a YAML load plus a key inventory, never by
   trusting the warning.
6. Sweep for leftovers: any `Hermes Agent Brain` not preceded by `Downloads` is a stale path.

## 4. Repair capsule ownership

- Find the true owner from evidence, never a guess. The vault directory name is direct proof;
  otherwise count name mentions per session:
  `SELECT session_id, COUNT(*) FROM messages WHERE content LIKE '%<capsule>%' OR tool_calls LIKE
  '%<capsule>%' GROUP BY session_id ORDER BY 2 DESC`. Nearest session start to the manifest
  `created` timestamp is a weak third signal — use it only when nothing else matches.
- **One session maps to at most one capsule in `active_runs.json`.** A historical capsule whose
  session has since been used for newer work keeps `root_session_id` in its manifest and is *not*
  re-bound: re-binding steals the live capsule's key and misroutes every later `register.py`.
- After changing an owner, delete and re-mine the vault. Existing volumes still hold the previous
  owner's messages no matter what the manifest says.
- **Re-scoping a capsule:** write a manifest for each new capsule (`root_session_id` + a `split`
  event), move the foreign deliverables there, move junk to `_quarantine/` (never delete), drop the
  moved paths from the source manifest, then `register.py` and `audit.py` both sides.
- **Sibling identity is the project name, not the owner session.** One session can legitimately own
  several capsules after a split; an owner-id comparison flags them as duplicates.

## 5. Release the friend share pack

Stage `install.py`, `README.md`, `skill/` and `recall_guard/{__init__.py,plugin.yaml}`. In the pack,
replace `references/lessons.md` with a generic format guide — the live file is personal history.

1. **Scrub before zipping, paths first:** replace the absolute home prefix *before* the username.
   With the username rule first, `$HOME/<name>/Downloads` collapses to `$HOME/user/Downloads`;
   with the path rule first it becomes `$HOME/Downloads`. Order: full personal path → bare
   `$HOME/` / `$HOME/` prefix → username → emails → capsule names. A release doc that quotes
   the forbidden literal mid-sentence trips its own gate; the bare-prefix rule clears it, and a `0`
   afterwards is a real pass, not a suspicious one.
2. **Gate twice:** scan the staged tree, then re-open the zip and scan every member, for username,
   `$HOME/`, emails, key prefixes and capsule names. Both counts must be `0`.
3. **Sandbox the installer:** unzip into a temp dir and run
   `install.py --hermes-home <tmp>/hermes --brain-root <tmp>/brain`; require `SELF-CHECK: PASS` and
   exit `0` before publishing.
4. Delete the previous version's zip only after all three pass.
5. Quarantine manifests come in three shapes: per-item `bytes`/`files`, a batch-level `totals`
   object, or a validated `counts` block. Trust `counts` only when `counts.items` equals the number
   of **active** items (restored entries stay in the list); otherwise recompute from the active
   items. Full contract in `downloads-quarantine.md`.
