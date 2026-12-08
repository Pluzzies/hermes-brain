# Capsule manifest, the lock file, and the read-only audit

Everything here is about the machinery around `_manifest.json`, not the deliverables.

## Manifest keys the scripts require

`register.py` and `audit.py` call `_core.rebuild_capsule_readme(root, m)` on every run. It
templates the index from manifest fields, so a manifest that predates the capsule schema
crashes them:

```
KeyError: 'project'   ->  _core.py, f"# {m['project']}"
```

Minimum set to add to a hand-built or adopted manifest, then re-register:

```json
{ "project": "<run folder name>",
  "sections": ["01 - Report"],
  "capsule": true,
  "run_id": "<slug>" }
```

- `sections` is the list of numbered folders that actually exist; the README table walks it.
- Keep `files[]`, `events[]`, `baseline`, `baseline_dirs`, `foreign` untouched — `register.py`
  loads the manifest, mutates `files[]` and `updated`, and preserves every other key, so it is
  safe to run on an upgraded manifest.
- Record the upgrade as an event (`action: "schema"`) so the next reader knows why the keys
  appeared.

## The lock file is real, and it is not litter

`_core.file_lock` creates `_manifest.json.lock` at the run root for every manifest write and
leaves it behind. Consequences:

- It is 0 bytes and unregistered, so an independent tree walk flags it while `audit.py` prints
  `corrupt or 0-byte files: 0` and `unregistered: 0` — `audit.py` skips any name ending
  `.lock` (and `_manifest.json`, `00_README.md`) before every check. The counters are policy,
  not proof of an empty tree.
- Deleting it mid-workflow is pointless: the next `register.py` recreates it.
- Close-out order that leaves a clean tree AND a passing audit:
  1. append anything to `_notes/*.md`,
  2. `register.py "<run root>"` (hashes everything, rebuilds the README),
  3. delete `_manifest.json.lock`,
  4. `audit.py "<run root>" --no-sync-vault` and capture its exit code.

`--no-sync-vault` skips the vault delta-mine, but it is **not inert**: on `RESULT: PASS` the
script still runs `_mine_after_pass` and `_brain_sync_after_pass`, so the manifest is rewritten,
`_manifest.json.lock` comes back, and the index counts can move after the badge you meant to
quote. Two clean options: add `--no-mine` for a genuinely static pass, or accept that the lock
deletion is the LAST action — clear it after the PASS and do not re-audit, quoting the badge the
passing run printed. Every verification run uses the read-only flags; a subagent's audit does
too.

## Ordering pitfalls that show up as failing checks

| symptom | cause | fix |
|---|---|---|
| `stale manifest hash: 1  _notes/RUN_NOTES.md` | notes appended *after* `register.py` | re-run `register.py`, then the read-only audit |
| `created a second folder at the base: 1 -> ['X']` | a folder appeared beside the capsule after its `created` stamp | decide by owner key (see "Sibling or duplicate?"); never `foreign` it reflexively |
| `empty folders: 1  02 - Supporting Files` | `new_run.py` scaffolds every standard section, including ones you never fill | put real evidence in it or remove the folder before the audit |
| `badly named: 1  _source/firmware/*.bin` | the capsule holds documents only — `audit.py` tests every filename outside `00 - Inputs/` against `DOC_RE`, so a firmware image, installer or media binary can never be registered here however well it is named | keep the binary in `_quarantine/<date>/<category>/` with a README recording bytes, SHA-256 and source URL, prune its manifest row, and cite the hash in the deliverable instead |
| `missing purpose: 2  …/screenshots/*.png` | anything copied into a numbered section is a deliverable, and every deliverable needs a purpose | `register.py <root> --purpose "<rel>=<why>"` per file |
| `unregistered: 1` + `badly named: 1  _manifest.json.bak-…` | a backup of the manifest was written INSIDE the capsule; the audit walks the whole tree and counts it twice | keep manifest backups outside the capsule (`C:/re/logs/`), or delete the copy once the repair is proven |
| `RESULT: FAIL` with no visible cause | the failing names print inline after `->`, not on indented follow-on lines | parse the same line, not the next lines |
| `broken vault_ref provenance` | a `vault_ref` names a volume that a later `rename` replaced | point it at the current volume name; `aliases.json` keeps the old one resolvable |

The audit line `files: N | embedded vault: V vol(s), T turns, K est. tokens` recomputes the
vault from the volume files on every run, so it is also the cheapest cross-check that the
tool's own `list` and the manifest agree.

## Sibling or duplicate?

One audit line covers two very different situations. The discriminator is the owning folder's
`root_session_id`, which `_core.sibling_capsule()` reads straight out of its manifest:

| X's `root_session_id` | meaning | action |
|---|---|---|
| a different session id | another chat/session owns it — normal while the user has several chats open | nothing. Re-run the audit once before judging: a capsule caught mid-creation has no readable manifest yet and is briefly counted as yours |
| your capsule's id | a duplicate scaffold for THIS lineage — `register.py`/`new_run.py` can create one mid-run even while `where.py` already reports a bound root | move its deliverables into the bound capsule, delete the now-empty folder, rebind, re-audit |

Never add a same-owner duplicate to `foreign`: that silences the only check that catches two
capsules for one lineage.

Duplicate procedure:

1. `where.py --session` → note the bound root; that is the survivor.
2. `shutil.move(<dup>/01 - Documents/<f>, <bound>/01 - Documents/<f>)` for every real file.
3. Confirm the duplicate holds only tool scaffolding (`_manifest.json`, `_context/*`,
   `_notes/vault/*`); vault volumes re-mine from `state.db`, so nothing unique is lost.
4. `shutil.rmtree(<dup>)`.
5. Rebind and sweep the registry (next section).
6. `register.py <bound>` → `mine_session.py <bound>` → `audit.py <bound>`.

## The real binding: active_runs.json

The manifest is not the binding. A capsule can pass `audit.py` and still read
`bound session: unbound` / `vault: 0 turns`; the binding is
`$HERMES_HOME/ai_memory_vault/active_runs.json`, keyed by session lineage.

After an adoption, or a migration done elsewhere, call

`_core.record_active_run(_core.session_lineage(),'bound',base=<SESSIONS>,root=<CAPSULE>,project=<NAME>)`

from the scripts dir, then require `status.py` to print that capsule with a
non-zero vault. If the capsule folder already exists, try
`new_run.py "<sessions base>" "<exact folder name>" --adopt` first — it binds
in place and adopts the vault it already holds.

`where.py` exposes no rebind flag; `record_active_run` is the write path. It stores the same
entry under EVERY session id in the lineage, so a later session in the chain resolves to the
new root. After deleting a capsule, registry entries whose `root` no longer exists are dead:
rewrite them to the live capsule (or drop them), then check `where.py --session` and assert
every `root` path in `active_runs.json` exists on disk — a stale pointer makes the next
session error out with `no bound run folder`.

## Moving a deliverable between capsules

`register.py` does not prune entries for vanished files: it prints `missing on disk: 1`,
exits 0, and `audit.py` counts that as a failure. So after `mv` out of a capsule, the entry
stays stale until the file returns or the manifest is edited under the lock. Copying the file
back so both capsules hold it is the wrong fix — that reads as a live stem collision.

### Repairing stale rows (the fix the symptom does not name)

Renaming a deliverable inside the capsule trips the same check: the row keeps the OLD path and
`audit.py` reports `missing on disk: N`, where N is exactly the number of files you renamed.
Re-running `register.py` does not clear it — it only adds rows for files it finds.

```python
import json, os
p = "_manifest.json"
d = json.load(open(p, encoding="utf-8"))
d["files"] = [f for f in d["files"] if os.path.exists(f["path"])]
json.dump(d, open(p, "w"), indent=1, ensure_ascii=False)
```

Then re-run `register.py` so the new paths get rows and purposes, and `audit.py` to prove PASS.
Prune BEFORE registering: a register pass first resurrects hashes for paths that no longer exist.
Renaming a whole numbered section (`02 Electives/` added after `01 Course Outlines/`) behaves the
same way — every file under the old path becomes a stale row.

Deleting tool-generated files trips it as well. A `__pycache__/` under a numbered section is
registered as deliverables, fails `badly named` on every `.pyc`, and leaves `missing from disk`
once removed — so prune those rows with the same snippet and keep run-time caches out of numbered
sections in the first place. `register.py` never sweeps vanished rows, and an audit is the only
check that surfaces them.

### Registering a large tree without killing the call
- `register.py` takes one `--purpose` per file. Past roughly 25 paths the command line exceeds the
  Windows limit and the call dies `WinError 206: The filename or extension is too long`. The traceback
  points at `subprocess`/`CreateProcess`, not at the arguments, so it reads like a broken script rather
  than a too-long command. Batch **15–20 files per call**.
- Every call re-hashes the whole capsule. A ~100-file pass runs for minutes and can exceed a 600 s
  foreground timeout: drive the batched loop as a background job with notify, and print one line per
  batch so a stall is visible.
- The gate checks that a purpose EXISTS, not that it is specific. A generic purpose
  (`<rel>=Study pack deliverable or filed source`) passes; spend the specific wording on the few files
  a reader will actually open.

## Dating a capsule (and renaming when the clock was wrong)

The folder name is `<PROJECT> YYYYMMDD` taken from the machine clock at scaffold time. A
transient skew — a laptop resuming from sleep, a VM correcting NTP mid-run — dates the
capsule for a day the work never happened on, and the handoff, README and capsule page all
repeat it. Re-derive the date from `date` before close-out; when it disagrees with the folder,
rename in ONE pass:

1. `os.rename(<sessions>/<old>, <sessions>/<new>)` — Python, never a shell loop.
2. Manifest: set `project` to the new folder name and `root` to the new absolute path, then
   append `{"action": "rename", "from": <old>, "to": <new>, "reason": <why>}` to `events[]`.
3. Binding: in `active_runs.json` rewrite `project`, `root` and `vault_root` for the owning
   lineage — a root left on the old path makes the next session fail `no bound run folder`.
4. `register.py` → `status.py`: `bound session … -> <new path>` plus a non-zero vault is the
   proof the rename held; the folder alone proves nothing.
5. Leave vault volume FILENAMES alone. They carry the capture date and are cited by
   `vault_ref`; renaming one trips `broken vault_ref provenance` with no other symptom.

## Exit codes

Redirect the audit to a file and echo `$?` on its own line:

```bash
python "$S/audit.py" "$D" --no-sync-vault > "$TMPDIR/a.txt" 2>&1; echo "audit_exit=$?"
```

`python audit.py | tail -5` reports tail's status, not the audit's, so a FAIL gets reported as
a clean pass.

## Auditing an existing capsule (read-only triage)

`audit.py` needs a target when the session is not bound: a bare call prints
`error: no bound run folder for this session - pass ROOT` and still exits `0`, so a scripted gate
reads it as a pass. Pass the capsule path positionally and `--no-mine` for a static pass:

```bash
python "$S/audit.py" "<capsule>" --no-mine
```

A FAIL on a mature capsule is usually four different things. Classify before "fixing" anything:

| finding | what it is | action |
|---|---|---|
| `note references to missing files: N` | filename-like tokens in notes that cite statutes, URLs or files that live outside the capsule | by design — record the count in `_notes` and the handoff; do not copy the cited files in |
| `duplicate groups: N` | the same certificate in `02 - Certificates/` and a renamed upload copy in a numbered section | by design when the upload set must keep portal filenames; exempt that folder rather than deleting either copy |
| `missing from disk: N` | rows whose files were moved to `_superseded/` or renamed | real drift — prune or repoint the rows (see "Repairing stale rows") |
| `stale manifest hash: N` | files rewritten after the last `register.py`; a rebuild that finishes minutes after the register does it | real drift — re-register, then re-audit |

- **The manifest can hold the same path twice.** A move or a double register leaves two `files[]`
  rows for one path with different `md5` values. `audit.py` dedupes by path, so its stale count can be
  one lower than an independent pass that hashes every entry. Count them explicitly
  (`collections.Counter(f["path"] for f in m["files"])`) and prune the row whose hash no longer matches.
- **`files[]` rows carry `path`, `status`, `md5`, `purpose`; `events[]` records moves and renames.**
  When a "missing" file looks familiar, grep `events` for its old path before declaring it lost.
- **The handoff count and the audit badge count different things** — the handoff counts manifest rows,
  the badge counts rows whose file exists. A five-row gap is five moved files, not five deletions.
- **An audit says nothing about content freshness.** A capsule can pass every hash check while its
  documents still carry superseded facts. Verify claims by extracting the document text (python-docx
  in the venv) and searching for the banned and required tokens; read certificates and scans with
  vision instead of trusting filenames.
