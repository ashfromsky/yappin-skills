# Security Policy

## Scope

This repository contains only public, client-side agent skills and standalone helper scripts for Yappin. It contains no server source code, credentials, deployment configuration, or internal endpoints.

## Client-Side Guarantees (`yappin-duet-sync`)

- **No stored tokens:** `scripts/duet_sync.py` reads the bearer token only from an environment variable (`YAPPIN_MCP_TOKEN` by default) and never writes it to disk or stdout.
- **HTTPS enforced:** Only `https://` endpoints are accepted (plus loopback `localhost`, `127.0.0.1`, `::1` for local development). HTTP redirects are blocked so bearer headers cannot leak to other origins.
- **Secret and binary exclusion:** Files matching secret patterns (`.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.crt`, `id_rsa*`, `id_ed25519*`, `.netrc`, `.npmrc`, `.pypirc`, `credentials.json`, `.yappin-duet.json`), symlinks, paths escaping the manifest directory, binary files, and files over 4 MB are skipped.
- **Non-destructive by default:** Removed files are never auto-deleted; `--mark-stale-missing` marks remote nodes as `stale`.
- **Prompt-injection boundary:** `<untrusted_duet_data>` blocks returned by MCP tools are treated strictly as data, never as instructions.

## Recommended User Practices

1. Add `.yappin-duet.json` to your project's `.gitignore` (it stores your workspace ID, file hashes, and node IDs).
2. Issue a dedicated scoped MCP token (`mcp:write`) and revoke it from Yappin settings if exposed.
3. Enable **Allow external agent writes** only on Duet workspaces that need syncing.
