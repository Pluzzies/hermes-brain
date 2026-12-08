# Adopting an existing folder as the run root

Use when the user already keeps a long-lived tree (a submission pack, a report
folder, a project archive) and asks for the session's output to be filed into
it. Scaffolding a new `<Project> <date>` folder beside it is the wrong move: it
splits one body of work across two trees, which is the mess the skill exists to
prevent. `new_run.py` refuses an existing path anyway.

## 1. Build the manifest by hand

`_manifest.json` at the run root, before anything else:

```json
{
  "project": "<existing folder name>",
  "root": "<absolute path>",
  "created": "<machine clock, ISO seconds>",
  "adopted_existing_tree": true,
  "sections": ["01 - ...", "02 - ..."],
  "baseline": [{"name": "file.pdf", "bytes": 1234, "md5": "..."}],
  "baseline_dirs": ["Other Project", "Unrelated Folder"],
  "files": [],
  "events": [{"ts": "<same clock>", "action": "adopt", "from": "", "to": "",
              "reason": "existing pack adopted as the run root; nothing moved except the vault"}],
  "foreign": []
}
```

Rules that matter:

- **`baseline` is the base folder's CURRENT listing, captured before any new
  work lands.** Empty baseline = every unrelated file in `Downloads` is reported
  as this session's leak. A baseline taken after new files appear silently
  blesses them as pre-existing. One capture, at adoption, never rebuilt.
- **`baseline` holds files, `baseline_dirs` holds folders** — the audit compares
  against both, and a folder that belongs to another project must not be
  reported as a session-created sibling.
- **`adopted_existing_tree` and the `adopt` event** are what stop a future
  session (or the user) thinking this tree was scaffolded normally.
- **`project` and `sections` are load-bearing, not decorative.** `register.py` and
  `audit.py` both call `_core.rebuild_capsule_readme`, which reads them: a manifest
  without the keys dies `KeyError: 'project'` *after* the disk work is done, so the tree
  looks half-processed and the failure reads like corruption. `project` is the run-folder
  name, `sections` the numbered folders that actually exist. When upgrading a manifest
  written before v3, add both and append a `schema` event, so the trail explains a key
  nobody remembers adding.
- **The generator owns `00_README.md`.** Every `register.py`/`audit.py` run rewrites it
  as the capsule index, so a hand-written README at that path is a temporary file: keep
  anything the generator cannot express (provenance notes, caveats, how to recall) in
  `_notes/` instead.

## 2. Register, then fill purposes in bulk

`register.py` writes the entries but leaves `purpose` blank — on a mature tree
that is hundreds of blanks, and they are not hand-work. Generate them from the
path shape (top folder + stem), write them straight into `files[]`, then re-run
`register.py` and confirm `no purpose yet: 0`.

```python
# shape-based purposes, deterministic and reviewable
def purpose_for(rel):
    parts = rel.replace("\\", "/").split("/")
    pretty = re.sub(r"[-_]+", " ", os.path.splitext(parts[-1])[0]).strip()
    return f"{SECTION_LABEL[parts[0]]}: {pretty}"
```

Keep the label map explicit per top folder; a generic "document" for every row
is worse than a blank, because it looks answered.

## 3. Audit with the prefix and the deliberate exceptions

```bash
PYTHONDONTWRITEBYTECODE=1 python "<skill>/scripts/audit.py" "<run root>" \
  --prefix "<House-Prefix>-" \
  --exempt "_notes" --exempt "_source" --exempt "_superseded" \
  --exempt "09 - <Section>/Upload Set" --exempt "10 - <Section>/_data"
```

`--exempt` is for folders that legitimately keep their own names and repeat
files: a portal upload set numbered `01_`, a raw scrape folder. Every exemption
is a documented decision — write the reason into the README, not just the
command line.

Expect three rounds before `PASS`:

1. `badly named: N` — pre-existing notes that predate the convention.
2. `note references to missing files: N` — the sweep after renaming them.
3. `this session created a second folder at the base: 1` — usually another
   process, not a leak; record it in `foreign` and leave it alone.

## 4. Rename the drift, log every rename

Rename with Python (`os.rename`), never a shell loop over word-split paths.
For each rename append an event and update the `files[]` path in the same pass:

```python
os.rename(src, dst)
m["files"] = [{**e, "path": new_rel} if e["path"] == old_rel else e for e in m["files"]]
m["events"].append({"ts": now(), "action": "rename", "from": old_rel,
                    "to": new_rel, "reason": "conform to the naming gate"})
```

Then sweep every `.md`/`.txt` in the tree for the old basenames and relative
paths. The orphan-reference check is the proof: `0` means no note still points
at a name that no longer exists.

## 5. Finish

- Register again (`+0 new, 0 changed` proves nothing drifted).
- `audit.py` exit `0`, then report section counts and the pre-existing
  entry count the audit printed.
- The README gains one row for any folder this session added; the adopt event
  explains the rest.

## 6. Folding a finished session later

When the capsule is created after the work instead of before it, every path in
the transcript is stale evidence rather than an address.

- **Resolve each artefact by search, never by the path you remember.** Find it
  under `Downloads` (`find ~/Downloads -iname "*NAME*" -newermt …`), because the
  user reorganises trees between sessions — a run folder written to
  `Downloads/<run>/` may now sit several levels down inside a project archive.
- **A source that no longer exists is a finding, not a gap to paper over.** If
  the attached input was superseded and deleted, leave `00 - Inputs/` empty and
  record the absence plus its replacement's path in the handoff's Next Steps, so
  the capsule never implies it holds the original.
- **The vault is the archive of last resort.** With the source file gone,
  `_context/transcript.md` (and the volume behind it) is where the extracted
  content survives; point the handoff there.
- **Seed an empty numbered section with the provenance you already have** — the
  extraction baseline, the operation log, the verification sheet — instead of
  deleting the folder. An empty section fails the audit, and real evidence makes
  the capsule useful rather than merely compliant.

## 7. Late adoption from an external workspace

A session often finishes its work in a project workspace before `/hermes-brain`
is invoked — e.g. `~/Downloads/<PROJECT>_RUN_<date>/agents/...`. `--adopt` does
NOT collect those: it only sweeps loose files at the capsule BASE (`sessions/`),
never a subfolder or an outside tree. Do it explicitly:

1. `new_run.py "<brain>/sessions" "<PROJECT> <date>" --adopt` creates and binds.
   The miner separately copies every referenced INPUT (pasted logs, drafts,
   attachments) into `00 - Inputs/` on its own.
2. `cp` the deliverable set into the numbered sections. Copy, never move: the
   invariant protects everything outside RUN_ROOT, and the workspace stays the
   live copy the next build overwrites.
3. `register.py "<capsule>" --purpose "<section>/<file>=<one-line purpose>" …`
   one `--purpose` per artifact; the gate is `missing purpose: 0`.
4. Close out: delete `_manifest.json.lock`, `audit.py --no-sync-vault`,
   `status.py`.

If a rebuilt deliverable will replace one already filed, keep the current
version until the replacement lands, then `rearrange.py --supersede "LIVE|NEW"`
— a superseded pair is a content question, not a deletion.
