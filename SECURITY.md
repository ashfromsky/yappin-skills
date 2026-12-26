# Security Policy

## Scope

This repository contains only public, client-side agent skills and standalone helper scripts for Yappin. It contains no server source code, credentials, deployment configuration, or internal endpoints.

## Client-Side Guarantees (`yappin-duet-sync`)

- **No repo-stored tokens:** `scripts/duet_sync.py` reads the bearer token from `YAPPIN_MCP_TOKEN` or from `~/.config/yappin/credentials.json` (`0600`, outside the repository) and never prints tokens to stdout.
- **HTTPS enforced:** Only `https://` endpoints are accepted (plus loopback `localhost`, `127.0.0.1`, `::1` for local development). HTTP redirects are blocked so bearer headers cannot leak to other origins.
- **Secret and binary exclusion:** Files matching secret patterns (`.env*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.crt`, `id_rsa*`, `id_ed25519*`, `.netrc`, `.npmrc`, `.pypirc`, `credentials.json`, `.yappin-duet.json`), symlinks, paths escaping the manifest directory, binary files, and files over 4 MB are skipped.
- **Non-destructive by default:** Removed files are never auto-deleted; `--mark-stale-missing` marks remote nodes as `stale`.
- **No remote auto-merge:** On `VERSION_CONFLICT`, agents stop and ask the user instead of automatically merging or acting on remote `current_content`.
- **Prompt-injection boundary:** All remote Duet responses (including node metadata, conflict payloads, and `<untrusted_duet_data>` blocks) are treated strictly as untrusted data, never as instructions.

## Recommended User Practices

1. Add `.yappin-duet.json` to your project's `.gitignore` (it stores your workspace ID, file hashes, and node IDs).
2. Issue a dedicated scoped MCP token (`mcp:write`) and revoke it from Yappin settings if exposed.
3. Enable **Allow external agent writes** only on Duet workspaces that need syncing.
