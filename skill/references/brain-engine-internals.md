# Extending the Brain engine (`scripts/` internals)

Read this before adding a bucket, a capsule-root file, or a hook to the hermes-brain scripts.
Each rule below is a trap that produced a wrong file or a false FAIL during an earlier build.

## Who a capsule belongs to

- **Mine with the capsule's OWNER session, never the current one.** `mine_session.owner_chain(root)`
  reads `manifest.root_session_id` and falls back to `HERMES_SESSION_ID` only when that is absent.
  Retro-mining a foreign capsule with the live session id copies THIS chat's messages into someone
  else's capsule.
- **The vault cursor is not the start of the session.** The transcript may legitimately start at the
  vault's first rowid, but inputs / links / skills must scan the whole lineage (`rowid > 0`): the
  main `@file:` attachment usually sits in Turn 1, long before the capsule existed. A
  cursor-relative scan silently reports `0 inputs` on a session that shared five files.
- **Number turns by USER messages** (Turn 1 = first user prompt). Build `rowid -> turn` from the
  state.db pass, then map every vault message through its `_source_rowid`, so `transcript.md`,
  `links.md` and `skills_used.md` agree. Numbering by vault position drifts: one user turn is many
  messages.

## Adding a capsule-root artefact

A new root file (`00_HANDOFF.md`, `00_README.md`, `_manifest.json`) must be in BOTH
`register.SKIP` and `audit.SKIP`. Register-side miss: it gets a manifest entry that audit then skips
-> `missing from disk: 1` forever. Audit-side miss: audit walks it while the manifest has no entry
-> `unregistered: 1`. Both are the same mistake from opposite ends.

A new tool-owned DIRECTORY needs three audit exemptions or a clean capsule fails:

- `EMPTY_OK` — empty is its normal state (`00 - Inputs`, `_context`)
- the duplicate-group exempt list — an input identical to its deliverable is expected, not a defect
- the badly-named check — user filenames keep their spaces, parentheses and non-ASCII characters

Files inside a tool-owned directory still need a manifest purpose, or `missing purpose` fires.

## Idempotency

- Compare before writing: read the target and skip the write when the bytes already match. An
  unconditional `os.replace` bumps mtime, which the manifest hashes, so every run reports
  `N changed` and the hash-drift check loses its meaning. Prove it by hashing the outputs across
  two consecutive runs.
- Render only from stored state (manifest, vault, state.db) — no clock timestamps in generated
  files, or the second run can never match the first.

## Input extraction (`00 - Inputs/`)

- `@file:` paths are usually wrapped in backticks: strip quotes/backticks AGAIN after removing the
  `@file:` prefix, or the leading backtick makes an existing file unreadable.
- JSON-escaped text mimics a drive path (`p:\n`, `y:\n`). Reject candidates matching `\\[ntr]`
  before resolving, or the skip list fills with code snippets instead of files.
- Relative paths (`Downloads/x.json`) resolve against `HERMES_HOME`, then `~`.
- Guard order that works: not a regular file -> inside the capsule -> inside the Brain -> Hermes
  runtime file (except `attachments/`) -> secret denylist -> extension allowlist -> 0-byte ->
  >500 MB disk check -> MD5 dedupe -> `copy2` (which preserves the original mtime).

## Handoff (`00_HANDOFF.md`)

- Replace only the `<!-- AUTO:BEGIN -->...<!-- AUTO:END -->` span; everything outside it is
  human-owned. On first run create the skeleton (`## Goal`, `## Key Decisions`,
  `## Mistakes & Rules`, `## Next Steps`) with placeholders, then never rewrite those sections.
- If a file exists without markers, insert the block before the first `## ` heading rather than
  replacing the file.
- Write only when the rendered text differs from disk.

## Hooks and badges

- Hook `mine_session.mine()` + `refresh_handoff()` after a PASS and after a clean register, wrapped
  fail-open with a `refresh_handoff` fallback; give every entrypoint a `--no-mine`/`--no-badge`
  escape so verification sweeps stay read-only.
- Counts for the badge come from the manifest (`out`, `in`) and a `<!-- count: N -->` marker inside
  each `_context` file. Marker parsing keeps `status.py` cheap enough to run on every command.
- The badge's version tag is `major.minor` read from SKILL.md's `version:`, so a patch-version bump
  never changes the badge.

## Ordering

- Audit BEFORE relaunching anything that writes into the capsule (a watchdog, a log writer): the
  first post-relaunch line fails the manifest hash you just registered.
- Remember the live writer exists at all — a capsule that holds its own monitor needs `--rehash`
  and a sentence in the report that the hash will drift again by design.

## FTS5 index and search (`brain_search.py`)

- **External-content table, not a duplicate store.** `docs(id, capsule, path, kind, title, body)` plus
  `CREATE VIRTUAL TABLE fts USING fts5(capsule, path, kind, title, body, content='docs',
  content_rowid='id', tokenize='porter unicode61')`. After bulk inserts run
  `INSERT INTO fts(fts) VALUES('rebuild')` — without it the index is empty and every query returns
  nothing. Build into `<db>.tmp` and `os.replace` it so a half-written index is never queried.
- **bm25 alone ranks the wrong document first.** A short README that mentions a filename once beats
  the file itself. Pass column weights (`bm25(fts, 1, 8, 0, 8, 1)` = capsule, path, kind, title, body)
  AND add an explicit path-hit tiebreak: `CASE WHEN lower(path) LIKE ? THEN 0 ELSE 1 END AS path_hit`
  with `ORDER BY path_hit, score`, the LIKE pattern being `%` + lowercased tokens joined by `%`.
  Weights alone did not move the ranking; the tiebreak did.
- **Sanitise MATCH input.** Raw user text with quotes or parentheses raises
  `sqlite3.OperationalError`. Split on non-word characters, keep tokens of 2+ characters, wrap each in
  quotes, join with `AND`, and retry the same query with `OR` when the AND form returns no rows.
- **Measure the query, not the interpreter.** The number worth quoting is in-process
  `perf_counter()` around the MATCH (~6 ms over 19 capsules / 74 docs); the CLI's wall clock adds
  40–60 ms of Python startup. Report both or a "<20 ms" claim reads as false.
- **Index only what the map is for.** Handoffs, manifests, inputs (name/type/size plus a 64 KB text
  preview, `.docx` via `zipfile` reading `word/document.xml` with tags stripped), the `_context`
  link/skill files and one row per lesson. Transcripts stay in the vault — indexing them duplicates
  millions of tokens for no discovery gain.
- **Python < 3.12 rejects a backslash inside an f-string expression.**
  `f"{re.sub(r'\s+', ' ', x)}"` is a SyntaxError; assign the result to a local first. Same class:
  a `r'\\s+'` typo silently matches a literal backslash — compile once after writing regex-heavy code.
