# Re-pointing a session at an existing capsule

## When to use

When the user restarts Hermes and wants the new session to inherit an old brain:
"point this new session into that old one", "this old session becomes this session's brain",
"continue where that capsule left off". The capsule already exists; nothing is scaffolded,
nothing is copied.

## Rebind, continue-from and new are three different moves

| Ask | Move |
|---|---|
| "this old capsule is this session's brain" | **rebind**: attach this session id to the existing capsule |
| "start a new capsule that inherits that context" | `new_run.py "NEW YYYYMMDD" --continue-from <slug>` — creates a NEW capsule, records `continued_from` |
| fresh work | `new_run.py … --adopt` |

On a rebind never call `new_run.py`: creating a capsule the user did not ask for splits the
brain they were pointing at.

## Binding lives in a registry, not in the capsule

`<hermes home>/ai_memory_vault/active_runs.json` — one key per *requesting* session id
(`{state: bound|armed, root, project, lineage[]}`). Children resolve a parent's binding by
walking `lineage`, so write exactly ONE key: the current session. Stamping every ancestor
retro-binds unrelated history (whole Telegram DM runs once landed in one capsule that way).

`scripts/rebind_session.py "<capsule name or path>"` does the whole move: reads the capsule's
`_manifest.json` for `project`, writes the entry through `_core.record_active_run`, then
re-runs `where.py --session` and exits non-zero unless `state == bound`, `exists_on_disk` is
true and the resolved root matches. By hand the call is
`_core.record_active_run(sid, "bound", base, root=<capsule>, project=<manifest project>, lineage=[sid])`.
Never hand-edit the registry JSON.

## Identify the capsule from evidence, not from the prompt

The user often points at the whole `sessions/` folder and expects you to know which one.

1. `where.py --session` — if it already resolves, that is the bind. Its `root_session_id` is
   also the id to pass when the registry has no entry.
2. Registry: newest `updated_at` entries in `active_runs.json` carry `project` — the last
   capsule anything was bound to.
3. `state.db` read-only: newest `sessions` rows (`id, title, last_activity_at`) give the
   immediately preceding session; its user messages name the capsule. Cross-check by matching
   a capsule's `_manifest.json.root_session_id` against that session id.

Do not infer from folder mtimes alone: watchdogs and watchers write into their own capsule
every few minutes, so the most recently touched folder is often not the one the user means.
Ask rather than bind the wrong brain — deliverables filed there are painful to unpick.

## Repair what the killed session left

A session ended by a restart dies mid-close-out, so `audit.py` reports `unregistered: N` and
`missing purpose: N` for everything written after its last register run. Repair, do not
rebuild:

1. `audit.py <capsule>`; collect the `unregistered` + `missing purpose` paths.
2. ONE `register.py <capsule> --no-auto-mine --no-badge` call carrying a `--purpose PATH=TEXT`
   per file. Derive each purpose from the document's first `# ` heading (truncate ~150 chars);
   bytecode and helper scripts get a shape-based line. Repeat until `missing purpose: 0`.
3. Expect `stale manifest hash` on an append-only log (a watcher's `.log` grows between
   register and audit) — drift by design, not damage.
4. Report the residual as cosmetic: `badly named` (`__pycache__/*.pyc`), `empty folders`, and
   `live version/stem collisions` (`build_*_v2/v3/v4`, all live). Deleting them is the user's
   call — name them, do not clean up unasked.

## Mark the continuation in the handoff

Append a human-owned `## Session continuation — <date>` section to `00_HANDOFF.md`: that this
capsule is now the brain of a new session id, the cold-start reading order (the authoritative
correction document first — superseded docs ahead of it are traps), where the work stopped and
what the next decisive step is. The `AUTO:` block is regenerated; only human sections survive.

## Pitfalls

- `_manifest.json.lock` sitting at 0 bytes for days is normal: the file persists after an
  advisory lock releases. Presence is not a stuck lock, and deleting it is not the fix.
- A stray empty `<Other Project> <date>/` directory inside a capsule means an earlier run
  created a sibling in the wrong place; it fails the audit as `empty folders`. Surface it,
  remove only with permission.
- A rebind is only real when both `where.py --session` and the badge show the project name;
  a bind you merely remember performing is not a bind.
