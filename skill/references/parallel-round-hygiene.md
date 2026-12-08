# Parallel rounds inside a capsule

A capsule that receives the output of a delegated fan-out picks up damage that no single agent
reports. These are the failure modes, and the checks that catch them.

## Agents invent their output paths

A brief that says “write to `03 - Drafts`” gets taken literally: the agent creates a **new
top-level** `03 - Drafts` beside the existing `03 - Interview and LinkedIn`. Two sections now share
a number, the README's section table disagrees with disk, and every later audit sees a folder it
cannot place.

- In the brief, give the **absolute** path *inside* an existing numbered section, and name the
  section number it must join. Never hand an agent a bare relative section name.
- After every wave, list top-level directories and compare with `_manifest.json` `sections`:
  anything not in that list is either a new section (needs an event + README rebuild) or a stray
  (move it in, log a `move` event, delete the empty directory).
- Check for numeric collisions specifically — `03 - Drafts` next to `03 - Interview and LinkedIn`
  passes a naming regex and fails a human glance.

## The orphan counter is a candidate list, not a defect count

`audit.py` resolves every filename-looking token in `.md`/`.txt` notes against the tree, so a round
that writes research briefs produces a large count that is almost entirely false positives:

| Looks like an orphan | Actually |
|---|---|
| `EA1955.pdf`, `CirAG2022_16.pdf` | an external statute or case cited by filename, never in the pack |
| `Downloads/Telegram Desktop/x.pdf` | a provenance citation to a file outside the run root |
| old names inside a changelog or an archived superseded note | history the note is *describing* |
| URL tails (`.../report.pdf`) | part of a link |

Read the items and classify before editing anything. Two real fixes exist: cite external documents
as **URLs** in the brief so the scanner does not treat them as pack paths, or accept the history in
`_superseded/` notes. Do not delete a citation to make a counter go to zero.

## Waves leave the manifest stale by design

`register.py` re-hashes only what changed since the last pass, and agents keep writing while it
runs — so a wave usually ends with `stale manifest hash: N` and `missing purpose: N`. That is the
signal to re-register, not a defect to investigate: run `register.py`, fill the new purposes, then
`audit.py`. Expect to repeat the cycle once per wave; the last run before reporting must be clean.

## A nested run folder's manifest dies when the parent adopts the tree

If a sub-project was itself a run root and later becomes a section of a bigger capsule, its own
`_manifest.json` still lists paths that the parent's reorganisation moved. Two manifests then
disagree and the stale one wins any argument a reader has. Archive it
(`_superseded/<...>-PREMERGE.json`) and record a `move` event; the parent manifest is the record.

## Verify the wave, not the transcript

An agent's report is a claim. Read back what it wrote: page counts from the produced PDF, row
counts from the produced JSON, the letter's own text from the exported file. Two of the most
confident reports in a single session were both wrong in opposite directions — one called two
workbooks “identical” that differed in bytes, another quoted a vault count four days stale.
