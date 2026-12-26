# Yappin Duet Sync Protocol Reference

Load this file only when resolving conflicts, debugging errors, or constructing raw `duet_sync_batch` / REST payloads.

## Manifest Schema (`.yappin-duet.json`)

```json
{
  "version": 1,
  "worldId": "<uuid>",
  "endpoint": "https://api.example.com",
  "defaultZone": "personal",
  "preferredTier": "auto",
  "include": ["docs/**/*.md", "README.md", "AGENTS.md"],
  "exclude": [".git/**", "node_modules/**", ".env*", "**/*.pem", "**/*.key", "**/id_rsa*"],
  "zones": [],
  "state": {
    "versions": {},
    "hashes": {},
    "nodeIds": {}
  }
}
```

## Device Authorization (Browser One-Link Connect)

- `POST /api/v1/mcp/oauth/device/code`
  - Body: `{ "client_name": "Yappin Duet Sync CLI", "scope": "mcp:read mcp:write", "project_hint": "<folder>" }`.
  - Returns `device_code` (secret, kept locally), `user_code` (short code shown to user), `verification_uri_complete`, `expires_in`, `interval`.
- `POST /api/v1/mcp/oauth/device/token`
  - Body: `{ "device_code": "...", "grant_type": "urn:ietf:params:oauth:grant-type:device_code" }`.
  - Returns `authorization_pending`, `slow_down`, `expired_token`, `access_denied`, or `200` with `access_token`, `scope`, `endpoint`, and optional `duet` (`worldId`, `worldName`, `defaultZone`, `zones`, `mcpWriteEnabled`).
  - CLI stores the token outside the project at `~/.config/yappin/credentials.json` (`0600`) and writes `.yappin-duet.json` with zero secrets.

## REST Endpoints (MCP Bearer Token)

- `GET /api/v1/mcp/duet/{world_id}/sync/capabilities?has_shell=true`
  - Returns `writeEnabled`, `toolProfile` (`batch` | `full` | `granular`), `maxOpsMcp`, `maxOpsRest`, `maxBytesMcp`, `recommendedTier`, and `zones`.
- `POST /api/v1/mcp/duet/{world_id}/sync`
  - Body: `{ "ops": [...], "defaultZone": "...", "dryRun": false, "knownVersions": {}, "hasShell": true }`.
  - Requires `mcp:write` scope unless `dryRun: true`.

## Operation Kinds (`ops[]`)

| `op` | Required fields | Behavior |
|---|---|---|
| `patch` | `nodeId` or `key`, `oldStr`, `newStr` | Unique substring replace (`ifVersion` checked). Cheapest for small edits. |
| `upsert` | `key` or `nodeId`, `content` | Creates or replaces node; auto-skips if `sha256` matches stored `contentHash`. |
| `append` | `nodeId` or `key`, `content` | Appends text to the end of the node. |
| `mark_stale` | `nodeId` or `key` | Sets `status="stale"` instead of deleting. |

Optional fields: `zone`, `title`, `description`, `aliases`, `ifVersion`, `contentHash`.

## Conflict Resolution (`VERSION_CONFLICT`)

1. Do not overwrite blindly.
2. Read `currentContent` and `currentVersion` returned for the conflicting item.
3. Merge local changes with `currentContent`.
4. Retry only that conflicting node with `ifVersion: currentVersion`.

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
- `FORBIDDEN` — Token lacks `mcp:write` scope (use `dryRun: true` or issue a write token).
- `NO_LLM` / `NODE_ERROR` — Node is protected or errored; never retry syncing it.
- `MATCH_NOT_FOUND` / `AMBIGUOUS_MATCH` — Provide more surrounding lines in `oldStr`.
- `PAYLOAD_TOO_LARGE` / `TOO_MANY_OPS` — Chunk operations or switch to Tier 0 CLI script.
