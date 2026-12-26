# Yappin Skills

Public agent skills for [Yappin](https://github.com/ashfromsky/yappin-skills) compatible with `npx skills` (Claude Code, Codex, Cursor, and other `SKILL.md` agents).

## Available Skills

### `yappin-duet-sync`

Token-efficient synchronization of project documentation and notes into a Yappin Duet workspace with adaptive routing:

1. **Tier 0 (REST CLI script):** `scripts/duet_sync.py` — local `sha256` cache, 0 HTTP calls when unchanged, near-zero LLM transport tokens.
2. **Tier 1 (MCP batch tool):** `duet_sync_batch` — single round-trip for cloud chats or targeted edits (`patch` / `append` / `upsert` / `mark_stale`).
3. **Tier 2 (MCP granular tools):** `duet_patch_file`, `duet_upsert_file`, `duet_append_file`, `duet_mark_stale` — fallback when enabled by server profile.
4. **Read-only fallback:** outputs a concise markdown diff summary when writes are disabled or scoped read-only.

## Install

```bash
npx skills add ashfromsky/yappin-skills --skill yappin-duet-sync
```

List available skills without installing:

```bash
npx skills add ashfromsky/yappin-skills --list
```

## Quick Setup

1. In your Yappin Duet workspace, open **Agent sync & skill** and enable **Allow external agent writes**.
2. Either download `.yappin-duet.json` from that modal or initialize it locally:

```bash
python3 path/to/yappin-duet-sync/scripts/duet_sync.py --init \
  --world-id "<your-world-uuid>" \
  --endpoint "https://api.example.com" \
  --zone "personal"
```

3. Set your scoped MCP bearer token in the environment (never commit it):

```bash
export YAPPIN_MCP_TOKEN="<your-mcp-write-token>"
```

4. Add `.yappin-duet.json` to your project's `.gitignore`.

## Security

See [SECURITY.md](SECURITY.md).
