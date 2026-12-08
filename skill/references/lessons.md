# Lessons — format and maintenance

Every capsule carries `00_HANDOFF.md` with a `## Mistakes & Rules` section. One rule per line:

```
- [tag: docx-layout] Verify page metrics before shipping a DOCX: A4 is 21.0 x 29.7 cm.
```

`brain_sync.py` merges three sources into `_brain/LESSONS.md`, deduplicated and grouped by tag,
each rule linking its source capsule:

1. `_brain/lessons_seed.md` — hand-written, survives every rebuild;
2. `_brain/lessons_reflected.md` — written by `reflect.py --apply`;
3. every capsule's `00_HANDOFF.md` → `## Mistakes & Rules`.

`brain_search.py --lessons "<task>"` returns the best-matching rules for a new task.

## Reflecting on a session

```bash
python scripts/reflect.py --prepare            # packet: updates, corrections, existing rules
python scripts/reflect.py --apply -            # validate + dedupe + append to lessons_reflected.md
```

No network, no API call. Rules of thumb: one instruction per line, tag the domain not the project,
project-specific rules stay in that capsule's handoff, and never edit `LESSONS.md` by hand.
