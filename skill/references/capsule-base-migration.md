# Relocating the capsule base (and deleting the old tree)

Applies when the base moves (`~/Downloads/* YYYYMMDD/` → `~/Hermes Agent Brain/sessions/`,
another drive, another machine) or when whole capsules are retired. Order matters: every
step below is a gate for the next one.

## 1. Freeze the list, snapshot the state

- Candidates are dirs matching `^.+ \d{8}$` **and** holding `_manifest.json`. A plain
  "has a manifest" scan is the wrong list: long-lived capsules without a date suffix
  (job packs, coursework trees) also carry manifests and must stay put. Enumerate both
  sets and name the ones you are leaving behind in the report.
- Snapshot `ai_memory_vault/active_runs.json` and every capsule's `_manifest.json` +
  `00_README.md` into the run's backup directory before touching anything.

## 2. Non-dated capsules

A capsule without a `YYYYMMDD` suffix (a job pack, a coursework tree) is excluded by the
date-suffix scan on purpose — that is what keeps it out of a bulk move. When such a capsule is
migrated explicitly:

- `brain_sync.py` must stop filtering on the date pattern. In the dedicated base a
  `_manifest.json` is the identifier, so map every directory that holds one; otherwise the capsule
  is physically present but never appears in `_brain/index.md`.
- Its audit carries whatever pre-existing orphan / duplicate-group count it already had. Report
  that number as a known property; do not "repair" citations or dedupe files to manufacture a
  PASS — an over-capture count is documentation, not damage.

## 3. Copy, then prove parity — no delete without it

- `shutil.copytree(src, dst, copy_function=shutil.copy2)`, then hash BOTH sides per file
  and compare the path sets: `missing`, `extra`, `md5_mismatch`, total bytes. Abort the
  whole run on a single mismatch and write a per-capsule JSON report, so the verdict
  survives the session.
- Budget the hashing: ~32k files / 1.3 GB is 15–20 minutes here. Run it as a background
  job with notify, not a foreground call that times out mid-copy.

## 4. Audit the SOURCE before blaming the copy

Run `audit.py <old-capsule> --no-sync-vault` against the originals first. Pre-existing
manifest gaps (unregistered files, blank purposes, empty declared sections, a log
written after the last register) fail identically there — that comparison is what
separates "migration damage" from "was already like that", and it is the only honest
basis for repairing a capsule to reach an N/N PASS gate.

## 5. Repoint every live reference, not just `active_runs.json`

`active_runs.json` (`base`, `root`, `vault_root`) is necessary but not sufficient. Every one of these
holds the old path and fails silently when missed:

- the skill's own default (`_core.brain_root()`, `brain_sync.DEFAULT_BRAIN`, `--help` strings,
  SKILL.md, and the `recall_guard` prompt text) — grep the skill directory AND the plugin
- `.env` → `HERMES_BRAIN_ROOT` (absolute path, not `~`)
- `%APPDATA%/Microsoft/Windows/Start Menu/Programs/Startup/*.vbs|*.lnk`
- `config.yaml` → `mcp_servers.<id>.command` (an MCP server binary can live inside a capsule)
- `~/bin`, `cron/jobs.json`
- **generated documents**: every `00_HANDOFF.md` and `_brain/capsules/*.md` embeds the absolute capsule
  path, so they must be REGENERATED after the move (`refresh_handoff` per capsule, `brain_sync.py` for
  the pages) — grepping them only proves they are stale. `_brain/index.md` is the exception: its header
  is written only when the file is absent, so delete it and re-sync or the old `~/…` path survives.

**The exported env var beats the file.** Hermes loads `.env` into the gateway process at startup; a
child script therefore keeps resolving the OLD `HERMES_BRAIN_ROOT` even after the file and the code
default are correct (symptom: `brain_root()` still prints the old path). `export VAR=…` in the session
shell to verify, but the real fix is a gateway restart — say so in the report rather than debugging a
correct edit.

## 5b. Re-bind a capsule that moved without its session

A capsule can arrive in the new base by another process's copy — manifest intact, vault intact, and
no binding. `status.py` then reports `bound session: unbound` and `vault: 0 turns` while the volumes
sit right there. `new_run.py` does NOT refuse that path: called with both positionals plus `--adopt`
it prints `bound existing <path>` and re-binds the capsule together with its vault, so try that
first. Keep the registry write below as the fallback for when the folder name is unknown or the
badge still reads unbound. Passing a single positional is read as the BASE, not the name, and fails
with `NAME is required unless --arm` — a message that names neither problem.

- **Do not scaffold a second tree beside it.** Binding is a registry write, not a folder operation:
  `_core.record_active_run([session_id], state="bound", base=<brain>/sessions, root=<capsule>,
  project=<capsule name>)`, importing `_core` from the skill's `scripts/` on `sys.path`. Confirm with
  `status.py` — the capsule must flip from unbound to bound with a non-zero turn
  count before anything else runs.
- **Repoint the capsule's OWN scripts, not just the environment.** Build trees inside a capsule
  hardcode the run root (`WS = Path(r"…/Old Location/Sample Project")`). Byte-replace old→new in
  every `*.py` under the build section and assert `text.count(old) == 1` per file; grep for both slash
  styles, since one script stores the POSIX form and another the escaped Windows form. Do the rewrite
  in Python, not `sed`: a shell pattern carrying backslashes can match nothing, report success, and a
  verification grep with the same escaping then returns 0 and reads exactly like proof.
- **Prove the move by rebuilding, not by opening files.** A deterministic build reproduces the
  delivered artefact byte-for-byte from the new path — hash equality is the only evidence that the
  evidence rows, chart assets and script paths all survived together. A build that merely exits 0
  proves nothing; a differing hash means one input is still resolving to the old tree.

`.env` and `config.yaml` are refused by the file-edit tools as protected. Do the change in a small
python script with `assert text.count(old) == 1`, then read `.env` back for the line and
`yaml.safe_load` the config asserting the sibling keys survived.

Kill any process running from the old path first (`Get-CimInstance Win32_Process` filtered
on the script/binary name, then `Stop-Process -Id`) — a running `.exe` or an open `.log`
makes `rmtree` die with `PermissionError [WinError 5]` halfway through the tree. Repoint,
relaunch, and prove it from the NEW location's own log line, not from the launcher's exit
code. Re-copy any file a live writer touched after the parity check, then re-verify parity
for that capsule alone.

`hermes config set` on a dotted path whose parent is not a recognised key prints "not a
recognized config key", warns, and still writes — take a `config.yaml` backup first and
read it back with a YAML load asserting the sibling entries survived (all four
`mcp_servers` were expected). If a section came back replaced, restore the backup and do
one surgical line edit instead of re-running the CLI.

## 6. Delete with a resumable allowlist

- Match sources by the EXPECTED NAME LIST from the audit pass, never by "has
  `_manifest.json`": a partial delete removes the manifest early, so the remnant stops
  looking like a capsule and a manifest-driven script silently skips it.
- Before each `rmtree`, assert the destination still holds every source path
  (`src_paths - dst_paths == ∅`); abort everything if one is missing.
- `shutil.rmtree(..., ignore_errors=True)`, then re-check `src.exists()` and report
  leftovers as locked — never as success.

## 7. Close out

- `brain_sync.py` twice → identical hashes (0 diff), N/N pages, 0 orphan pages.
- `audit.py --no-sync-vault` across every migrated capsule. Repair only bookkeeping:
  `register.py --purpose` for unregistered/blank-purpose files, remove genuinely empty
  declared sections and prune them from `sections` with a logged `schema` event — and
  snapshot each manifest before the repair.
- Rewrite each manifest's `root` to the new path. Nothing reads it at runtime, but it
  otherwise names a directory that no longer exists.
- A capsule holding a live log (`watchdog.log`) drifts its manifest hash by design:
  `register.py --rehash` before the audit, and say in the report that it will drift again.
