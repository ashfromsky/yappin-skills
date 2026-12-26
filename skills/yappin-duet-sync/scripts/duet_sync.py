#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import sys
import tempfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MAX_FILE_BYTES = 4_000_000
DEFAULT_INCLUDE = ["docs/**/*.md", "README.md", "AGENTS.md"]
DEFAULT_EXCLUDE = [
    ".git/**",
    "node_modules/**",
    ".env*",
    "**/*.pem",
    "**/*.key",
    "**/*.p12",
    "**/*.pfx",
    "**/*.crt",
    "**/id_rsa*",
    "**/id_ed25519*",
    "dist/**",
    "build/**",
    ".yappin-duet.json",
    ".yappin-duet.json.*",
]
SECRET_DENY_PATTERNS = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.crt",
    "*.kdbx",
    "id_rsa*",
    "id_ed25519*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    ".yappin-duet.json",
    ".yappin-duet.json.*",
    ".git/*",
    "*/.git/*",
    "node_modules/*",
    "*/node_modules/*",
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({msg})", headers, fp)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_safe_endpoint(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "https":
        return bool(parsed.hostname) and not parsed.username and not parsed.password
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"):
        return not parsed.username and not parsed.password
    return False


def _matches_any(rel_posix: str, patterns: List[str]) -> bool:
    name = rel_posix.rsplit("/", 1)[-1]
    for raw in patterns:
        pat = str(raw).replace("\\", "/").strip()
        if not pat:
            continue
        if fnmatch.fnmatch(rel_posix, pat) or fnmatch.fnmatch(name, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel_posix, pat[3:]):
            return True
        if pat.endswith("/**"):
            prefix = pat[:-3].rstrip("/")
            if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
                return True
        if "/**/" in pat:
            left, right = pat.split("/**/", 1)
            if rel_posix.startswith(left.rstrip("/") + "/") and fnmatch.fnmatch(name, right):
                return True
            if rel_posix == right or fnmatch.fnmatch(rel_posix, f"{left}/{right}"):
                return True
    return False


def _is_secret_or_unsafe(rel_posix: str) -> bool:
    if rel_posix.startswith("/") or ".." in rel_posix.split("/"):
        return True
    return _matches_any(rel_posix, list(SECRET_DENY_PATTERNS))


def _collect_files(
    root: Path,
    include: List[str],
    exclude: List[str],
) -> Dict[str, Tuple[str, str]]:
    found: Dict[str, Tuple[str, str]] = {}
    root_resolved = root.resolve()
    for path in sorted(root_resolved.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            resolved = path.resolve(strict=True)
            rel = resolved.relative_to(root_resolved).as_posix()
            stat_size = resolved.stat().st_size
        except (OSError, ValueError):
            continue
        if stat_size > MAX_FILE_BYTES:
            continue
        if _is_secret_or_unsafe(rel):
            continue
        if exclude and _matches_any(rel, exclude):
            continue
        if include and not _matches_any(rel, include):
            continue
        try:
            raw = resolved.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        found[rel] = (text, _sha256_text(text))
    return found


def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".yappin-sync-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _config_dir() -> Path:
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "yappin"


def _credentials_path() -> Path:
    return _config_dir() / "credentials.json"


def _pending_device_path() -> Path:
    return _config_dir() / "pending-device.json"


def _write_secret_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".yappin-sec-", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_saved_token(endpoint: str) -> str:
    cred_path = _credentials_path()
    if not cred_path.exists():
        return ""
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    entry = data.get(endpoint.rstrip("/"))
    if isinstance(entry, dict):
        return str(entry.get("token") or "").strip()
    return ""


def _save_token(endpoint: str, token: str, scope: str = "") -> None:
    cred_path = _credentials_path()
    existing: Dict[str, Any] = {}
    if cred_path.exists():
        try:
            loaded = json.loads(cred_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    existing[endpoint.rstrip("/")] = {
        "token": token,
        "scope": scope,
        "savedAt": int(time.time()),
    }
    _write_secret_json_atomic(cred_path, existing)


def _resolve_token(endpoint: str, token_env: str) -> str:
    env_tok = (os.environ.get(token_env) or "").strip()
    if env_tok:
        return env_tok
    return _load_saved_token(endpoint)


def _http_json_public(
    url: str,
    payload: Dict[str, Any],
    *,
    timeout: float = 30.0,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"error": f"http_{exc.code}", "error_description": raw[:200]}
        return int(exc.code), body if isinstance(body, dict) else {}


def _write_manifest_from_duet(manifest_path: Path, endpoint: str, duet: Dict[str, Any]) -> None:
    existing: Dict[str, Any] = {}
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    manifest: Dict[str, Any] = {
        "version": 1,
        "worldId": str(duet.get("worldId") or existing.get("worldId") or ""),
        "endpoint": endpoint.rstrip("/"),
        "defaultZone": str(duet.get("defaultZone") or existing.get("defaultZone") or "personal"),
        "preferredTier": str(existing.get("preferredTier") or "auto"),
        "include": list(existing.get("include") or DEFAULT_INCLUDE),
        "exclude": list(existing.get("exclude") or DEFAULT_EXCLUDE),
        "zones": list(duet.get("zones") or existing.get("zones") or []),
        "state": dict(existing.get("state") or {"versions": {}, "hashes": {}, "nodeIds": {}}),
    }
    _write_json_atomic(manifest_path, manifest)


def connect_start(
    endpoint: str,
    *,
    client_name: str = "Yappin Duet Sync CLI",
    project_hint: str = "",
    scope: str = "mcp:read mcp:write",
    as_json: bool = False,
    public_caller: Any = None,
) -> int:
    clean_ep = endpoint.strip().rstrip("/")
    if not clean_ep or not _is_safe_endpoint(clean_ep):
        print("ERROR valid HTTPS --endpoint is required (localhost HTTP allowed)", file=sys.stderr)
        return 1
    caller = public_caller or _http_json_public
    hint = (project_hint or Path.cwd().name).strip()[:120]
    try:
        code, body = caller(
            f"{clean_ep}/api/v1/mcp/oauth/device/code",
            {"client_name": client_name, "scope": scope, "project_hint": hint},
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"ERROR network: {exc}", file=sys.stderr)
        return 2
    if code != 200 or not body.get("device_code") or not body.get("verification_uri_complete"):
        print(f"ERROR device auth failed: {body.get('error_description') or body.get('error') or code}", file=sys.stderr)
        return 1

    expires_in = int(body.get("expires_in") or 600)
    pending = {
        "endpoint": clean_ep,
        "device_code": str(body["device_code"]),
        "user_code": str(body.get("user_code") or ""),
        "verification_uri_complete": str(body["verification_uri_complete"]),
        "interval": max(1, int(body.get("interval") or 3)),
        "expires_at": int(time.time()) + expires_in,
    }
    _write_secret_json_atomic(_pending_device_path(), pending)
    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "pending",
                    "user_code": pending["user_code"],
                    "verification_uri_complete": pending["verification_uri_complete"],
                    "expires_in": expires_in,
                    "interval": pending["interval"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    else:
        print(f"OPEN {pending['verification_uri_complete']}", flush=True)
        print(f"CODE {pending['user_code']}", flush=True)
    return 0


def connect_finish(
    manifest_path: Path,
    *,
    wait_seconds: int = 120,
    as_json: bool = False,
    public_caller: Any = None,
    sleep_fn: Any = None,
) -> int:
    pending_path = _pending_device_path()
    if not pending_path.exists():
        print("ERROR no pending connection found; run --connect-start first", file=sys.stderr)
        return 1
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("ERROR corrupt pending connection state", file=sys.stderr)
        return 1

    endpoint = str(pending.get("endpoint") or "").rstrip("/")
    device_code = str(pending.get("device_code") or "")
    interval = max(1, int(pending.get("interval") or 3))
    expires_at = int(pending.get("expires_at") or 0)
    if not endpoint or not _is_safe_endpoint(endpoint) or not device_code:
        print("ERROR invalid pending connection state", file=sys.stderr)
        return 1

    caller = public_caller or _http_json_public
    sleeper = sleep_fn or time.sleep
    deadline = min(expires_at, int(time.time()) + max(0, int(wait_seconds)))

    while True:
        try:
            code, body = caller(
                f"{endpoint}/api/v1/mcp/oauth/device/token",
                {
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
            )
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"ERROR network: {exc}", file=sys.stderr)
            return 2

        if code == 200 and body.get("access_token"):
            _save_token(endpoint, str(body["access_token"]), str(body.get("scope") or ""))
            duet_info = body.get("duet") if isinstance(body.get("duet"), dict) else None
            if duet_info and duet_info.get("worldId"):
                _write_manifest_from_duet(manifest_path, endpoint, duet_info)
            try:
                pending_path.unlink()
            except OSError:
                pass
            result = {
                "ok": True,
                "status": "connected",
                "endpoint": endpoint,
                "scope": str(body.get("scope") or ""),
                "credentialsPath": str(_credentials_path()),
                "worldId": str(duet_info.get("worldId")) if duet_info and duet_info.get("worldId") else None,
                "worldName": str(duet_info.get("worldName")) if duet_info and duet_info.get("worldName") else None,
                "defaultZone": str(duet_info.get("defaultZone")) if duet_info and duet_info.get("defaultZone") else None,
            }
            if as_json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                target = f" world={result['worldId']} zone={result['defaultZone']}" if result["worldId"] else ""
                print(f"CONNECTED endpoint={endpoint}{target}")
            return 0

        err = str(body.get("error") or "")
        if err == "slow_down":
            interval += 2
        elif err == "authorization_pending":
            pass
        elif err in ("access_denied", "expired_token", "invalid_grant"):
            try:
                pending_path.unlink()
            except OSError:
                pass
            print(f"ERROR authorization {err}", file=sys.stderr)
            return 3
        else:
            print(f"ERROR token exchange failed: {body.get('error_description') or err or code}", file=sys.stderr)
            return 1

        if int(time.time()) >= deadline:
            if as_json:
                print(json.dumps({"ok": False, "status": "pending", "reason": "timeout"}, ensure_ascii=False))
            else:
                print("PENDING run --connect-finish after approving in browser")
            return 2
        sleeper(interval)


def connect_interactive(
    manifest_path: Path,
    endpoint: str,
    *,
    client_name: str = "Yappin Duet Sync CLI",
    project_hint: str = "",
    scope: str = "mcp:read mcp:write",
    wait_seconds: int = 300,
    as_json: bool = False,
    public_caller: Any = None,
    sleep_fn: Any = None,
) -> int:
    rc = connect_start(
        endpoint,
        client_name=client_name,
        project_hint=project_hint,
        scope=scope,
        as_json=as_json,
        public_caller=public_caller,
    )
    if rc != 0:
        return rc
    return connect_finish(
        manifest_path,
        wait_seconds=wait_seconds,
        as_json=as_json,
        public_caller=public_caller,
        sleep_fn=sleep_fn,
    )


def _http_json(
    url: str,
    token: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _emit_fallback(reason: str, recommended_tier: str, *, as_json: bool) -> int:
    payload = {
        "ok": False,
        "fallback": True,
        "recommendedTier": recommended_tier,
        "reason": reason,
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"FALLBACK tier={recommended_tier} reason={reason}")
    return 2 if recommended_tier != "read_only" else 3


def _chunk_ops(ops: List[Dict[str, Any]], max_ops: int, max_bytes: int) -> List[List[Dict[str, Any]]]:
    chunks: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    cur_bytes = 0
    for op in ops:
        size = len(json.dumps(op, ensure_ascii=False).encode("utf-8"))
        if cur and (len(cur) >= max_ops or cur_bytes + size > max_bytes):
            chunks.append(cur)
            cur = []
            cur_bytes = 0
        cur.append(op)
        cur_bytes += size
    if cur:
        chunks.append(cur)
    return chunks


def init_manifest(
    manifest_path: Path,
    *,
    world_id: str,
    endpoint: str,
    zone: str,
    include: Optional[List[str]] = None,
    force: bool = False,
) -> int:
    clean_wid = world_id.strip()
    clean_ep = endpoint.strip().rstrip("/")
    clean_zone = zone.strip() or "personal"
    if not clean_wid or not clean_ep:
        print("ERROR --world-id and --endpoint are required with --init", file=sys.stderr)
        return 1
    if not _is_safe_endpoint(clean_ep):
        print("ERROR endpoint must use HTTPS without embedded credentials (except localhost/127.0.0.1)", file=sys.stderr)
        return 1
    if manifest_path.exists() and not force:
        print(f"ERROR manifest already exists: {manifest_path} (use --force to overwrite)", file=sys.stderr)
        return 1
    manifest: Dict[str, Any] = {
        "version": 1,
        "worldId": clean_wid,
        "endpoint": clean_ep,
        "defaultZone": clean_zone,
        "preferredTier": "auto",
        "include": include or list(DEFAULT_INCLUDE),
        "exclude": list(DEFAULT_EXCLUDE),
        "zones": [],
        "state": {"versions": {}, "hashes": {}, "nodeIds": {}},
    }
    _write_json_atomic(manifest_path, manifest)
    print(f"INIT manifest={manifest_path} world={clean_wid} zone={clean_zone}")
    return 0


def run_sync(
    manifest_path: Path,
    *,
    dry_run: bool = False,
    mark_stale_missing: bool = False,
    as_json: bool = False,
    fallback_hint: bool = False,
    token_env: str = "YAPPIN_MCP_TOKEN",
    opener: Any = None,
) -> int:
    if not manifest_path.exists():
        if fallback_hint:
            return _emit_fallback(f"missing manifest {manifest_path}", "mcp_batch", as_json=as_json)
        print(f"ERROR manifest not found: {manifest_path}", file=sys.stderr)
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    world_id = str(manifest.get("worldId") or "").strip()
    endpoint = str(manifest.get("endpoint") or "").rstrip("/")
    default_zone = str(manifest.get("defaultZone") or "personal")
    include = list(manifest.get("include") or DEFAULT_INCLUDE)
    exclude = list(manifest.get("exclude") or DEFAULT_EXCLUDE)
    state = manifest.setdefault("state", {})
    hashes: Dict[str, str] = state.setdefault("hashes", {})
    versions: Dict[str, int] = state.setdefault("versions", {})
    node_ids: Dict[str, str] = state.setdefault("nodeIds", {})

    if not world_id or not endpoint:
        print("ERROR manifest missing worldId or endpoint", file=sys.stderr)
        return 1
    if not _is_safe_endpoint(endpoint):
        print("ERROR endpoint must use HTTPS without embedded credentials (except localhost/127.0.0.1)", file=sys.stderr)
        return 1

    root = manifest_path.parent.resolve()
    files = _collect_files(root, include, exclude)
    ops: List[Dict[str, Any]] = []
    local_skipped = 0
    for rel, (text, digest) in files.items():
        if hashes.get(rel) == digest:
            local_skipped += 1
            continue
        op: Dict[str, Any] = {
            "op": "upsert",
            "key": rel,
            "zone": default_zone,
            "content": text,
            "contentHash": digest,
        }
        if rel in node_ids:
            op["nodeId"] = node_ids[rel]
        if rel in versions:
            op["ifVersion"] = versions[rel]
        ops.append(op)

    if mark_stale_missing:
        for tracked_rel in sorted(set(hashes.keys()) - set(files.keys())):
            op_stale: Dict[str, Any] = {
                "op": "mark_stale",
                "key": tracked_rel,
                "zone": default_zone,
            }
            if tracked_rel in node_ids:
                op_stale["nodeId"] = node_ids[tracked_rel]
            if tracked_rel in versions:
                op_stale["ifVersion"] = versions[tracked_rel]
            ops.append(op_stale)

    if not ops:
        summary = {
            "ok": True,
            "revision": None,
            "okCount": 0,
            "skippedLocal": local_skipped,
            "conflictCount": 0,
            "staleCount": 0,
            "tier": "rest_script",
        }
        if as_json:
            print(json.dumps(summary, ensure_ascii=False))
        else:
            print(f"SYNC ok=0 skip_local={local_skipped} conflict=0 stale=0 tier=rest_script")
        return 0

    token = _resolve_token(endpoint, token_env)
    if not token:
        if fallback_hint:
            return _emit_fallback(
                f"missing env {token_env} and saved credentials (run --connect)",
                "mcp_batch",
                as_json=as_json,
            )
        print(f"ERROR missing env {token_env} and saved credentials (run --connect)", file=sys.stderr)
        return 2

    http_call = opener or _http_json
    sync_url = f"{endpoint}/api/v1/mcp/duet/{urllib.parse.quote(world_id)}/sync"
    max_ops = max(1, min(100, int(manifest.get("maxOps") or 50)))
    max_bytes = max(4096, min(4_000_000, int(manifest.get("maxBytes") or 1_000_000)))

    total_ok = total_skip = total_conflict = total_stale = total_err = 0
    last_rev: Optional[int] = None
    all_results: List[Dict[str, Any]] = []

    for chunk in _chunk_ops(ops, max_ops, max_bytes):
        try:
            resp = http_call(
                sync_url,
                token,
                method="POST",
                payload={
                    "ops": chunk,
                    "defaultZone": default_zone,
                    "dryRun": dry_run,
                    "hasShell": True,
                },
            )
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return _emit_fallback(f"HTTP {exc.code}", "read_only", as_json=as_json) if fallback_hint else 3
            if fallback_hint:
                return _emit_fallback(f"HTTP {exc.code}", "mcp_batch", as_json=as_json)
            print(f"ERROR HTTP {exc.code}", file=sys.stderr)
            return 2
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if fallback_hint:
                return _emit_fallback(str(exc), "mcp_batch", as_json=as_json)
            print(f"ERROR network: {exc}", file=sys.stderr)
            return 2

        if not resp.get("writeEnabled", True) and not dry_run:
            return _emit_fallback("workspace read-only", "read_only", as_json=as_json) if fallback_hint else 3

        last_rev = resp.get("revision", last_rev)
        total_ok += int(resp.get("okCount") or 0)
        total_skip += int(resp.get("skippedCount") or 0)
        total_conflict += int(resp.get("conflictCount") or 0)
        total_stale += int(resp.get("staleCount") or 0)
        total_err += int(resp.get("errorCount") or 0)
        for item in resp.get("results") or []:
            all_results.append(item)
            if dry_run:
                continue
            key = item.get("key")
            st = item.get("status")
            if key and st in ("ok", "skipped"):
                if item.get("nodeId"):
                    node_ids[key] = str(item["nodeId"])
                if item.get("version") is not None:
                    versions[key] = int(item["version"])
                if item.get("op") == "mark_stale" and st == "ok":
                    hashes.pop(key, None)
                elif item.get("contentHash"):
                    hashes[key] = str(item["contentHash"])

    if not dry_run and (total_ok > 0 or total_skip > 0):
        _write_json_atomic(manifest_path, manifest)

    summary_out = {
        "ok": total_conflict == 0 and total_err == 0,
        "revision": last_rev,
        "dryRun": dry_run,
        "okCount": total_ok,
        "skippedCount": total_skip,
        "skippedLocal": local_skipped,
        "conflictCount": total_conflict,
        "staleCount": total_stale,
        "errorCount": total_err,
        "tier": "rest_script",
        "results": all_results,
    }
    if as_json:
        print(json.dumps(summary_out, ensure_ascii=False))
    else:
        print(
            f"SYNC rev={last_rev} ok={total_ok} skip={total_skip} skip_local={local_skipped} "
            f"conflict={total_conflict} stale={total_stale} err={total_err} tier=rest_script"
            + (" dry_run=1" if dry_run else "")
        )
    return 0 if summary_out["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronize local docs to Yappin Duet via REST (Tier 0).")
    parser.add_argument("--manifest", default=".yappin-duet.json", help="Path to .yappin-duet.json")
    parser.add_argument("--init", action="store_true", help="Create a starter .yappin-duet.json manifest")
    parser.add_argument("--world-id", default="", help="Duet workspace UUID (used with --init)")
    parser.add_argument("--endpoint", default="", help="Yappin backend HTTPS URL (used with --init)")
    parser.add_argument("--zone", default="personal", help="Default Duet zone ID or @prefix (used with --init)")
    parser.add_argument("--include", action="append", default=None, help="Include glob pattern (repeatable, used with --init)")
    parser.add_argument("--connect", action="store_true", help="Connect via browser approval link (starts and waits)")
    parser.add_argument("--connect-start", action="store_true", help="Start browser approval flow and print one-time link")
    parser.add_argument("--connect-finish", action="store_true", help="Finish a pending browser approval flow")
    parser.add_argument("--client-name", default="Yappin Duet Sync CLI", help="Client label shown on approval page")
    parser.add_argument("--project-hint", default="", help="Project name shown on approval page")
    parser.add_argument("--wait-seconds", type=int, default=120, help="Max wait seconds for --connect/--connect-finish")
    parser.add_argument("--force", action="store_true", help="Overwrite existing manifest when using --init")
    parser.add_argument("--dry-run", action="store_true", help="Preview sync plan without writing")
    parser.add_argument("--mark-stale-missing", action="store_true", help="Mark removed files as stale")
    parser.add_argument("--json", action="store_true", help="Output JSON summary")
    parser.add_argument("--fallback-hint", action="store_true", help="Emit fallback hint JSON on transport error")
    parser.add_argument("--token-env", default="YAPPIN_MCP_TOKEN", help="Env var holding MCP bearer token")
    args = parser.parse_args()
    if args.connect_start:
        return connect_start(
            args.endpoint,
            client_name=args.client_name,
            project_hint=args.project_hint,
            as_json=args.json,
        )
    if args.connect_finish:
        return connect_finish(
            Path(args.manifest),
            wait_seconds=args.wait_seconds,
            as_json=args.json,
        )
    if args.connect:
        return connect_interactive(
            Path(args.manifest),
            args.endpoint,
            client_name=args.client_name,
            project_hint=args.project_hint,
            wait_seconds=args.wait_seconds,
            as_json=args.json,
        )
    if args.init:
        return init_manifest(
            Path(args.manifest),
            world_id=args.world_id,
            endpoint=args.endpoint,
            zone=args.zone,
            include=args.include,
            force=args.force,
        )
    return run_sync(
        Path(args.manifest),
        dry_run=args.dry_run,
        mark_stale_missing=args.mark_stale_missing,
        as_json=args.json,
        fallback_hint=args.fallback_hint,
        token_env=args.token_env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
