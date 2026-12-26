# Yappin Duet Sync Protocol Reference

Load this file only when resolving conflicts, debugging errors, or constructing raw `duet_sync_batch` / REST payloads.

## Manifest Schema (`.yappin-duet.json`)

```json
{
  "version": 2,
  "worldId": "<uuid>",
  "endpoint": "https://api.example.com",
  "defaultZone": "personal",
  "sourceRepo": "my-repo",
  "preferredTier": "auto",
  "mode": "update_only",
  "autosync": {
    "enabled": false,
    "scope": "linked_md_only",
    "rulesFile": "AGENTS.md"
  },
  "include": ["docs/**/*.md", "README.md", "AGENTS.md"],
  "exclude": [".git/**", "node_modules/**", ".env*", "**/*.pem", "**/*.key", "**/id_rsa*"],
  "zones": [],
  "state": {
    "versions": {},
    "hashes": {},
    "nodeIds": {},
    "sourceKeys": {}
  }
}
```

## File Identity (`source_key` vs `content_hash`)

- `source_key`: `sha256(f"{normalized_source_repo}:{normalized_posix_path}")[:16]` — **stable across edits**, used to find the exact Duet node even for long (>64 char) paths.
- `content_hash`: `sha256(file_text)` — changes on every edit; used to skip unchanged files (~0 tokens) and surface rename candidates (`rename_candidate_id`).
- Resolution order: `node_id` -> `source_key` -> `source_path` -> legacy `path:` alias -> `file_name`.

## Approval Gate (`plan_hash` / `confirm_plan_hash`)

- All mutating MCP calls (`duet_create_space`, `duet_manage_zones`, `duet_upsert_collage_items`, `duet_promote_collage_item`, `duet_sync_batch`) preview first and return `plan_hash`.
- Show one consolidated summary plan to the user, wait for approval, then re-call with `confirm_plan_hash`.
- Exception: `autosync: true` strictly allows non-destructive updates (`patch`/`append`/`upsert`) to **already-linked** nodes (never creates new files, never runs `mark_stale`).

## Device Authorization (Browser One-Link Connect)

- `POST /api/v1/mcp/oauth/device/code` -> returns `device_code`, `user_code`, `verification_uri_complete`, `expires_in`, `interval`.
- `POST /api/v1/mcp/oauth/device/token` -> returns `access_token`, `scope`, `endpoint`, and optional `duet`.
- CLI stores the token outside the project at `~/.config/yappin/credentials.json` (`0600`).

## REST Endpoints (MCP Bearer Token)

- `GET /api/v1/mcp/duet/spaces` — list owned Duet workspaces for multi-repo linking.
- `GET /api/v1/mcp/duet/{world_id}/sync/capabilities?has_shell=true` — inspect write status, limits, and zones.
- `POST /api/v1/mcp/duet/{world_id}/sync` — body: `{ "ops": [...], "defaultZone": "...", "sourceRepo": "...", "mode": "sync"|"update_only", "dryRun": false, "confirmPlanHash": "...", "autosync": false, "knownVersions": {}, "hasShell": true }`.

## Operation Kinds (`ops[]`)

| `op` | Required fields | Behavior |
|---|---|---|
| `patch` | `nodeId`/`sourceKey`/`key`, `oldStr`, `newStr` | Unique substring replace (`ifVersion` checked). Cheapest for small edits. |
| `upsert` | `key`/`sourceKey`/`nodeId`, `content` | Creates (only in `mode="sync"`) or replaces node; auto-skips if `sha256` matches stored `contentHash`. |
| `append` | `nodeId`/`sourceKey`/`key`, `content` | Appends text to the end of the node. |
| `mark_stale` | `nodeId`/`sourceKey`/`key` | Sets `status="stale"` instead of deleting (blocked in `autosync`). |

## CLI Script Exit Codes (`scripts/duet_sync.py`)

| Code | Meaning | Action |
|---|---|---|
| `0` | Sync succeeded (or nothing changed locally) | Report compact `SYNC` line |
| `1` | Partial error/conflict or invalid manifest | Inspect `results`, resolve conflicts |
| `2` | Transport/env fallback (missing token, network, 5xx) | Fall back to Tier 1 (`duet_sync_batch`) |
| `3` | Auth or read-only (`401`, `403`, `writeEnabled: false`) | Stop writes; use Read-Only Fallback |

## Common Error Codes

- `DUET_READ_ONLY` — Workspace setting **Allow external agent writes** is OFF.
- `DUET_SYNC_GLOBALLY_DISABLED` — Server administrator disabled external Duet sync.
- `CONFIRMATION_REQUIRED` — Present returned plan and re-call with `confirm_plan_hash`.
- `UPDATE_ONLY_NEW_FILE` — Target doc does not exist in Duet; use `yappin-duet-import`.
- `AUTOSYNC_FORBIDS_STALE` — Autosync cannot mark nodes stale; ask user first.
- `NO_LLM` / `NODE_ERROR` — Node is protected or errored; never retry syncing it.
- `MATCH_NOT_FOUND` / `AMBIGUOUS_MATCH` — Provide more surrounding lines in `oldStr`.
- `PAYLOAD_TOO_LARGE` / `TOO_MANY_OPS` — Chunk operations or switch to Tier 0 CLI script.
