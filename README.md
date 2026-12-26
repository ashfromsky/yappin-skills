# Yappin Skills

Public agent skills for [Yappin](https://github.com/ashfromsky/yappin-skills) compatible with `npx skills` (Claude Code, Codex, Cursor, and other `SKILL.md` agents).

## Available Skills

### `yappin-duet-import`

Discover project documentation and import it into a new or existing Yappin Duet workspace with clear zones and **one consolidated user approval** (`dry_run` -> `confirm_plan_hash`). Stores stable `source_key`, `source_repo`, `source_path`, and `content_hash` metadata.

### `yappin-duet-sync`

Update **only already-linked** documentation files in Yappin Duet (`mode="update_only"`), matching by stable `source_key` and skipping unchanged files via `sha256`. Uses adaptive routing:

1. **Tier 0 (REST CLI script):** `scripts/duet_sync.py` — local `sha256` cache, 0 HTTP calls when unchanged, near-zero LLM transport tokens.
2. **Tier 1 (MCP batch tool):** `duet_sync_batch` — single round-trip (`patch` / `append` / `upsert` / `mark_stale`) with `plan_hash` confirmation.
3. **Tier 2 (MCP granular tools):** `duet_patch_file`, `duet_upsert_file`, `duet_append_file`, `duet_mark_stale`.
4. **Read-only fallback:** concise markdown diff summary when writes are disabled.

### `yappin-duet-autosync`

Toggle (`on` | `off` | `status`) automatic low-token mirroring of edits to **linked `.md` files** by managing a rule block in `AGENTS.md` (or `CLAUDE.md` / `.cursor/rules/yappin.mdc`) and the `autosync` flag in `.yappin-duet.json`.

## Install

```bash
npx skills add ashfromsky/yappin-skills --skill yappin-duet-import yappin-duet-sync yappin-duet-autosync
```

List available skills without installing:

```bash
npx skills add ashfromsky/yappin-skills --list
```

## Quick Setup

1. Pair via browser device flow (stores token outside the repo at `~/.config/yappin/credentials.json` with mode `0600`):

```bash
python3 path/to/yappin-duet-sync/scripts/duet_sync.py --connect
```

2. Or initialize manually with `YAPPIN_MCP_TOKEN` set in your environment:

```bash
python3 path/to/yappin-duet-sync/scripts/duet_sync.py --init \
  --world-id "<your-world-uuid>" \
  --endpoint "https://api.yappin.studio" \
  --zone "personal"
```

3. Add `.yappin-duet.json` to your project's `.gitignore` (or pass `--global-link` to store it under `~/.config/yappin/projects/`).

## Security

See [SECURITY.md](SECURITY.md).
