# LLM Personal Knowledge Base

**Your AI conversations compile themselves into a searchable knowledge base.**

Adapted from [Karpathy's LLM Knowledge Base](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) architecture, but instead of clipping web articles, the raw data is your own conversations with Claude Code. When a session ends (or auto-compacts mid-session), Claude Code hooks capture the conversation transcript and spawn a background process that uses the [Claude Agent SDK](https://github.com/anthropics/claude-agent-sdk) to extract the important stuff - decisions, lessons learned, patterns, gotchas - and appends it to a daily log. You then compile those daily logs into structured, cross-referenced knowledge articles organized by concept. Retrieval uses a simple index file instead of RAG - no vector database, no embeddings, just markdown.

Anthropic has clarified that personal use of the Claude Agent SDK is covered under your existing Claude subscription (Max, Team, or Enterprise) - no separate API credits needed. Unlike OpenClaw, which requires API billing for its memory flush, this runs on your subscription.

## Quick Start

Tell your AI coding agent:

> "Clone https://github.com/coleam00/claude-memory-compiler into this project. Set up the Claude Code hooks so my conversations automatically get captured into daily logs, compiled into a knowledge base, and injected back into future sessions. Read the AGENTS.md for the full technical reference on how everything works."

The agent will:
1. Clone the repo and run `uv sync` to install dependencies
2. Copy `.claude/settings.json` into your project (or merge the hooks into your existing settings)
3. The hooks activate automatically next time you open Claude Code

From there, your conversations start accumulating. After 6 PM local time, the next session flush automatically triggers compilation of that day's logs into knowledge articles. You can also run `uv run python scripts/compile.py` manually at any time.

## How It Works

```
Conversation -> SessionEnd/PreCompact hooks -> flush.py extracts knowledge
    -> daily/YYYY-MM-DD.md -> compile.py -> knowledge/concepts/, connections/, qa/
        -> SessionStart hook injects index into next session -> cycle repeats
```

- **Hooks** capture conversations automatically (session end + pre-compaction safety net)
- **flush.py** calls the Claude Agent SDK to decide what's worth saving, and after 6 PM triggers end-of-day compilation automatically
- **compile.py** turns daily logs into organized concept articles with cross-references (triggered automatically or run manually)
- **query.py** answers questions using index-guided retrieval (no RAG needed at personal scale)
- **lint.py** runs 7 health checks (broken links, orphans, contradictions, staleness)

## Key Commands

```bash
uv run python scripts/compile.py                    # compile new daily logs
uv run python scripts/query.py "question"            # ask the knowledge base
uv run python scripts/query.py "question" --file-back # ask + save answer back
uv run python scripts/lint.py                        # run health checks
uv run python scripts/lint.py --structural-only      # free structural checks only
```

## Why No RAG?

Karpathy's insight: at personal scale (50-500 articles), the LLM reading a structured `index.md` outperforms vector similarity. The LLM understands what you're really asking; cosine similarity just finds similar words. RAG becomes necessary at ~2,000+ articles when the index exceeds the context window.

## Technical Reference

See **[AGENTS.md](AGENTS.md)** for the complete technical reference: article formats, hook architecture, script internals, cross-platform details, costs, and customization options. AGENTS.md is designed to give an AI agent everything it needs to understand, modify, or rebuild the system.

## Current Repository Architecture

- `hooks/` contains the original Claude Code lifecycle hooks:
  - `session-start.py` injects `knowledge/index.md` plus recent daily memory.
  - `session-end.py` and `pre-compact.py` extract transcript context and spawn `scripts/flush.py`.
- `scripts/flush.py` is the Claude-specific memory extractor. It uses the Claude Agent SDK to turn raw transcript excerpts into structured `daily/YYYY-MM-DD.md` entries, then triggers compilation after the configured hour.
- `scripts/compile.py`, `scripts/query.py`, and `scripts/lint.py` operate on the shared knowledge-base layout:
  - `daily/`
  - `knowledge/index.md`
  - `knowledge/concepts/`
  - `knowledge/connections/`
  - `knowledge/qa/`
  - `knowledge/log.md`
- `scripts/utils.py` and `scripts/config.py` provide the existing Claude-side path/state helpers.

In other words: the storage format and knowledge workflow were already reusable; the Claude-specific parts were the hook runtime and the `flush.py` extraction path built on the Claude Agent SDK.

## Codex Support

This repository now also includes a Codex-compatible capture/injection layer:

- `.codex/hooks.json` wires Codex lifecycle hooks.
- `.codex-memory/hooks/session_start.py` injects compiled memory back into the session via `additionalContext`.
- `.codex-memory/hooks/user_prompt_submit.py` stores a lightweight prompt snapshot for resilience when transcript data is sparse.
- `.codex-memory/hooks/stop.py` writes a concise structured entry into `daily/YYYY-MM-DD.md` and triggers background compilation.
- `.codex-memory/scripts/` is stdlib-only and focuses on:
  - git-root path resolution
  - safe JSON stdin parsing
  - atomic daily-log writes
  - simple deduplication by session id
  - lightweight secret redaction
  - local debug logging to `.codex-memory/debug.log`

### What Is Reused vs. New

- Reused as-is:
  - knowledge layout
  - `scripts/compile.py`
  - `scripts/query.py`
  - `scripts/lint.py`
  - the original Claude hooks and Claude flush flow
- New for Codex:
  - hook runtime integration
  - transcript parsing for Codex-style session logs
  - heuristic memory extraction for `Stop`

### Important Limitation

The Codex hook layer is fully local and Python-stdlib based. This slice adds a Codex-native compiler skeleton, but the legacy Claude compiler in `scripts/compile.py` still remains the established path for existing behavior. The new Codex path is intentionally conservative: it focuses on safe orchestration, validation, and observability first, rather than claiming a fully proven end-to-end replacement yet.

### Codex-Native Compiler Slice

This repository now also includes a conservative Codex-native compiler skeleton in `scripts/compile_codex.py`.

- The child `codex exec` process is intended to run read-only and return structured JSON only.
- The Python wrapper validates that JSON, rejects unsafe paths, and applies only whitelisted `knowledge/` writes atomically.
- Compile observability now lives in `.codex-memory/state/compile_status.json` with per-run stdout/stderr logs under `.codex-memory/state/compile-runs/`.
- Codex hooks prefer the Codex-native compiler path by default via `CODEX_MEMORY_COMPILER=codex`.
- The legacy Claude compiler remains available via `CODEX_MEMORY_COMPILER=claude` and `scripts/compile.py`.

This is still a skeleton path, not a claim of production readiness. The safe wrapper, status tracking, hook guards, and dry-run flow are implemented and tested, but a real end-to-end `codex exec` compile smoke run still requires explicit approval.

## Codex Setup

1. Make sure the repository has `uv` available if you want automatic background compilation from the Codex `Stop` hook.
2. Enable Codex hooks in your project config:

```toml
[features]
codex_hooks = true
```

3. Keep the project-local hook file at `.codex/hooks.json`.
4. Start Codex from anywhere inside the repo. The hooks resolve paths from the git root, so subdirectory launches are supported.

You can also copy the example config from [.codex/config.toml.example](.codex/config.toml.example).

## Codex Hook Lifecycle

### SessionStart

- Reads `knowledge/index.md`
- Wraps injected memory exactly with `BEGIN GENERATED CODEX MEMORY CONTEXT` / `END GENERATED CODEX MEMORY CONTEXT`
- Surfaces non-fatal warnings when compiled memory is missing, never successfully compiled, last compile failed, or recent daily logs are still uncompiled
- Optionally appends a short tail of the most recent daily log
- Returns `hookSpecificOutput.additionalContext`

### UserPromptSubmit

- Stores a tiny prompt snapshot by `session_id`
- Does not block normal Codex use
- Returns `{ "continue": true }`

### Stop

- Reads Codex hook input from `stdin`
- Uses `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`, and `last_assistant_message` when present
- Extracts concise durable notes
- Appends them to `daily/YYYY-MM-DD.md`
- Triggers a best-effort background compile for that daily log
- Records authoritative compile status even when compile is skipped, unavailable, or spawn fails

### Compiler Switches

`CODEX_MEMORY_COMPILER` controls which background compiler the Codex hooks try to spawn:

- `codex` (default): prefer `scripts/compile_codex.py`
- `claude`: use the legacy `scripts/compile.py`
- `none`: skip compile but record explicit unavailable status

### Codex Compiler Dry Run

Use dry-run to inspect the planned Codex-native compile without invoking `codex exec`:

```bash
python3 scripts/compile_codex.py --dry-run --file daily/2026-05-11.md
```

Dry-run prints:

- selected daily files
- planned `codex exec` command shape
- output schema path
- planned result file path
- authoritative compile status file path

The real child compile path is designed so that Codex returns structured JSON and the Python wrapper applies validated knowledge changes locally. Query/lint rewrites are still out of scope for this slice.

## Manual Testing for Codex

Run the unit tests:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

Smoke-test the hooks directly:

```bash
python3 .codex-memory/hooks/session_start.py <<'EOF'
{"cwd":"/absolute/path/to/repo","hook_event_name":"SessionStart"}
EOF

python3 .codex-memory/hooks/user_prompt_submit.py <<'EOF'
{"cwd":"/absolute/path/to/repo","session_id":"demo","turn_id":"turn-1","prompt":"Track memory updates","hook_event_name":"UserPromptSubmit"}
EOF

python3 .codex-memory/hooks/stop.py <<'EOF'
{"cwd":"/absolute/path/to/repo","session_id":"demo","hook_event_name":"Stop","model":"codex-mini-latest","last_assistant_message":"Keep the compiler behavior shared where possible."}
EOF

python3 scripts/compile_codex.py --dry-run --file daily/2026-05-11.md
```
