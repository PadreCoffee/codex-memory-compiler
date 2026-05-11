# AGENTS.md - Codex Memory Compiler Schema

Standalone schema and operating rules for `codex-memory-compiler`.

## Authority and Trust Boundary

Generated memory is non-authoritative recall/navigation context.

Authority order:
1. Source code, tests, fixtures, migrations, and actual runtime behavior.
2. README, docs, configuration, and explicit owner decisions.
3. Human-written design notes.
4. Generated memory under `daily/`, `knowledge/`, and `.codex-memory/state/`.

Generated memory must never override code, tests, docs, configuration, or owner decisions.

---

## Compiler Analogy

```text
daily/          = source code    (append-only session memory)
LLM             = compiler       (extracts and organizes knowledge)
knowledge/      = executable     (structured, queryable KB)
lint            = test suite     (consistency checks)
query           = runtime        (answering questions)
```

---

## Core Knowledge Schema

### Layer 1: `daily/` (Immutable Source)

Append-only daily logs of real user/assistant work.

```text
daily/
├── 2026-04-01.md
├── 2026-04-02.md
└── ...
```

Each daily file format:

```markdown
# Daily Log: YYYY-MM-DD

## Sessions

### Session (HH:MM) - Brief Title

**Context:** ...
**Key Exchanges:**
- ...
**Decisions Made:**
- ...
**Lessons Learned:**
- ...
**Action Items:**
- [ ] ...
```

### Layer 2: `knowledge/` (Compiled Knowledge)

```text
knowledge/
├── index.md
├── log.md
├── concepts/
├── connections/
└── qa/
```

### Layer 3: `AGENTS.md`

This file is the compiler spec and operational contract.

---

## Structural Files

### `knowledge/index.md` (Master Catalog)

Primary retrieval entrypoint. Query flow reads this first.

```markdown
# Knowledge Base Index

| Article | Summary | Compiled From | Updated |
|---------|---------|---------------|---------|
| [[concepts/example]] | ... | daily/2026-04-01.md | 2026-04-01 |
```

### `knowledge/log.md` (Append-Only Build Log)

Tracks compile/query/lint operations and outcomes.

```markdown
# Build Log

## [2026-04-01T14:30:00] compile | Daily Log 2026-04-01
- Source: daily/2026-04-01.md
- Articles created: [[concepts/a]]
- Articles updated: [[concepts/b]]

## [2026-04-01T15:00:00] query | "How do I handle X?"
- Consulted: [[concepts/a]], [[connections/c]]
- Filed to: [[qa/handle-x]]
```

---

## Article Formats

### Concept: `knowledge/concepts/*.md`

```markdown
---
title: "Concept Name"
aliases: [alt-name]
tags: [domain, topic]
sources:
  - "daily/2026-04-01.md"
created: 2026-04-01
updated: 2026-04-03
---

# Concept Name
...
## Related Concepts
- [[concepts/related]]
## Sources
- [[daily/2026-04-01]]
```

### Connection: `knowledge/connections/*.md`

```markdown
---
title: "Connection: X and Y"
connects:
  - "concepts/x"
  - "concepts/y"
sources:
  - "daily/2026-04-04.md"
created: 2026-04-04
updated: 2026-04-04
---
```

### Q&A: `knowledge/qa/*.md`

```markdown
---
title: "Q: Original Question"
question: "..."
consulted:
  - "concepts/a"
filed: 2026-04-05
---
```

Conventions:
- Obsidian-style wikilinks: `[[path/to/article]]` without `.md`
- ISO dates
- Lowercase hyphen filenames
- YAML frontmatter required for all knowledge articles

---

## Core Operations

### 1) Compile (`daily/ -> knowledge/`)

1. Read daily log.
2. Read `knowledge/index.md`.
3. Update existing concepts or create new ones.
4. Create connections when cross-concept insight appears.
5. Update `knowledge/index.md`.
6. Append to `knowledge/log.md`.

Rules:
- Prefer updating existing articles over near-duplicates.
- Always add source daily logs.
- Keep articles factual and self-contained.

### 2) Query (Index-Guided)

1. Read `knowledge/index.md`.
2. Select relevant articles.
3. Read full selected articles.
4. Answer with wikilink citations.
5. Optional `--file-back`: write `knowledge/qa/*`, update index and log.

### 3) Lint (Health Checks)

Required checks:
1. Broken links
2. Orphan pages
3. Orphan sources
4. Stale articles
5. Contradictions
6. Missing backlinks
7. Sparse articles

---

## Generated-Memory Feedback Loop Rules

SessionStart-injected memory must be wrapped exactly with:

```text
BEGIN GENERATED CODEX MEMORY CONTEXT
...
END GENERATED CODEX MEMORY CONTEXT
```

Hard rules:
- Transcript parsing and summarization must ignore those generated-memory blocks.
- Developer/system injected memory context must not be captured as new project facts.
- Daily logs must capture actual user/assistant work, not prior generated memory re-ingestion.

---

## Staleness and Missing-Compile Rules

SessionStart context must surface status clearly:
- If `knowledge/index.md` is missing: say `compiled memory is missing`.
- If compile state is missing: say `memory has never been successfully compiled`.
- If last compile failed: include a concise failure warning.
- If daily logs are newer than last successful compile: label recent daily memory as uncompiled.
- Missing compiled knowledge is not fatal; hooks must fail open.

---

## Safe Hook Rules

All hooks must:
- Fail open for normal Codex work.
- Avoid debug noise on stdout (stdout only valid hook JSON).
- Write debug output to `.codex-memory/debug.log`.
- Use atomic writes or lock protection for mutable files.
- Redact secrets before writing memory.
- Make compiler failures observable (not silently discarded).

---

## Standalone Codex Project Structure

```text
codex-memory-compiler/
|-- .codex/
|   |-- hooks.json
|   |-- config.toml
|-- .codex-memory/
|   |-- hooks/
|   |   |-- session_start.py
|   |   |-- user_prompt_submit.py
|   |   |-- stop.py
|   |-- scripts/
|   |-- state/
|   |   |-- compile_status.json
|   |-- debug.log
|-- daily/
|-- knowledge/
|   |-- index.md
|   |-- log.md
|   |-- concepts/
|   |-- connections/
|   |-- qa/
|-- scripts/
|   |-- compile.py
|   |-- query.py
|   |-- lint.py
|-- tests/
|-- AGENTS.md
|-- README.md
|-- pyproject.toml
```

Notes:
- `CODEX_MEMORY_ROOT` can override memory root.
- Default memory root is git repository root.
- `.codex/config.toml` is optional but recommended:

```toml
[features]
codex_hooks = true
```

---

## Codex Hook Lifecycle

Hooks are configured in `.codex/hooks.json` and receive JSON via stdin.

### `SessionStart`
- Reads `knowledge/index.md`, compile status, and recent daily logs.
- Emits valid JSON with `hookSpecificOutput.additionalContext`.
- Adds stale/missing warnings.
- Wraps injected context in generated-memory markers.

### `UserPromptSubmit`
- Reads Codex hook JSON from stdin.
- May store lightweight prompt/session snapshots.
- Must not block normal Codex work.

### `Stop`
- Reads Codex hook JSON from stdin.
- Uses fields such as `session_id`, `cwd`, `model`, `transcript_path`, `last_assistant_message`, and prompt snapshots when available.
- Writes durable daily memory.
- Redacts secrets.
- Triggers compile best-effort.
- Records compile status.

---

## Runtime Status (Current Repository)

### Implemented now
- Codex hook entrypoints exist in `.codex-memory/hooks/`.
- Hook input is parsed from stdin JSON.
- `SessionStart` emits `hookSpecificOutput.additionalContext`.
- `UserPromptSubmit` stores lightweight prompt snapshots.
- `Stop` writes daily memory and triggers best-effort compile spawn.
- Secret redaction exists in summarization path.
- Atomic write + lock protection exists for daily/snapshot writes.
- Debug logging goes to `.codex-memory/debug.log`.

### Not fully implemented yet (must not be assumed)
- `SessionStart` generated-memory boundary markers are not guaranteed.
- Staleness warnings (missing index/never-compiled/failed compile/uncompiled daily) are not fully surfaced.
- Durable compile result tracking file `.codex-memory/state/compile_status.json` is not yet authoritative.
- Compile subprocess stdout/stderr are currently discarded in spawn path, so compile failures are not fully observable.

---

## Compiler Path and Dependencies

The top-level `scripts/compile.py`, `scripts/query.py`, and parts of `scripts/lint.py` are still Claude SDK-dependent in this repository state.

Therefore:
- Claude-based compile/query/lint path is **legacy Claude-dependent**.
- Do not assume Codex-only environments can refresh compiled knowledge today.
- Daily memory capture via Codex hooks can still work even if compiled refresh is unavailable.
- `SessionStart` should warn when compiled knowledge is missing/stale/failed, rather than treating this as fatal.

---

## Manual Test Commands (Standalone Paths)

```bash
python3 -m unittest discover -s tests -p 'test_*.py'

python3 .codex-memory/hooks/session_start.py <<'EOF'
{"cwd":"REPO_ROOT_ABSOLUTE_PATH","hook_event_name":"SessionStart"}
EOF

python3 .codex-memory/hooks/user_prompt_submit.py <<'EOF'
{"cwd":"REPO_ROOT_ABSOLUTE_PATH","session_id":"demo","turn_id":"turn-1","prompt":"Track memory updates","hook_event_name":"UserPromptSubmit"}
EOF

python3 .codex-memory/hooks/stop.py <<'EOF'
{"cwd":"REPO_ROOT_ABSOLUTE_PATH","session_id":"demo","hook_event_name":"Stop","model":"codex-mini-latest","last_assistant_message":"Memory note check"}
EOF
```

