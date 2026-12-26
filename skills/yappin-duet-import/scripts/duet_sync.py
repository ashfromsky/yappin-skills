#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_ENDPOINT = "https://api.yappin.studio"
FRONTEND_TO_API_HOSTS = {
    "yappin.studio": "api.yappin.studio",
    "www.yappin.studio": "api.yappin.studio",
}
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


def _normalize_endpoint_url(url: str) -> str:
    clean = (url or "").strip().rstrip("/")
    if not clean:
        return ""
    parsed = urllib.parse.urlsplit(clean)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host in FRONTEND_TO_API_HOSTS:
        api_host = FRONTEND_TO_API_HOSTS[host]
        return urllib.parse.urlunsplit(("https", api_host, "", "", "")).rstrip("/")
    return clean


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


def _projects_index_path() -> Path:
    return _config_dir() / "projects.json"


def _global_manifest_path(repo_root: Path) -> Path:
    digest = hashlib.sha256(str(repo_root.resolve()).encode("utf-8")).hexdigest()[:16]
    return _config_dir() / "projects" / f"{digest}.json"


def _load_projects_index() -> Dict[str, str]:
    idx_path = _projects_index_path()
    if not idx_path.exists():
        return {}
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def _save_global_project_link(repo_root: Path, manifest_path: Path) -> None:
    index = _load_projects_index()
    index[str(repo_root.resolve())] = str(manifest_path.resolve())
    _write_json_atomic(_projects_index_path(), index)


def _is_global_manifest(manifest_path: Path) -> bool:
    try:
        manifest_path.resolve().relative_to((_config_dir() / "projects").resolve())
        return True
    except ValueError:
        return False


def _resolve_manifest_path(manifest_arg: Optional[str], cwd: Optional[Path] = None) -> Path:
    base = (cwd or Path.cwd()).resolve()
    raw = (manifest_arg or ".yappin-duet.json").strip() or ".yappin-duet.json"
    if raw != ".yappin-duet.json":
        return Path(raw)
    local = base / ".yappin-duet.json"
    if local.exists():
        return local
    mapped = _load_projects_index().get(str(base))
    if mapped and Path(mapped).exists():
        return Path(mapped)
    return local


def _list_saved_endpoints() -> List[str]:
    cred_path = _credentials_path()
    if not cred_path.exists():
        return []
    try:
        data = json.loads(cred_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return [
        str(k).rstrip("/")
        for k, v in data.items()
        if isinstance(k, str) and isinstance(v, dict) and str(v.get("token") or "").strip()
    ]


def _resolve_endpoint(explicit: str = "", manifest_path: Optional[Path] = None) -> str:
    if explicit.strip():
        return _normalize_endpoint_url(explicit)
    if manifest_path is not None and manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and str(loaded.get("endpoint") or "").strip():
                return _normalize_endpoint_url(str(loaded["endpoint"]))
        except (OSError, ValueError):
            pass
    env_ep = (os.environ.get("YAPPIN_ENDPOINT") or "").strip()
    if env_ep:
        return _normalize_endpoint_url(env_ep)
    saved = _list_saved_endpoints()
    if len(saved) == 1:
        return _normalize_endpoint_url(saved[0])
    return DEFAULT_ENDPOINT


def _can_open_browser() -> bool:
    if os.environ.get("YAPPIN_NO_BROWSER") == "1":
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("CI") == "true":
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def _maybe_open_browser(url: str, *, allow_open: bool, browser_opener: Any = None) -> bool:
    if not allow_open or not url:
        return False
    try:
        if browser_opener is not None:
            return bool(browser_opener(url))
        if not _can_open_browser():
            return False
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def _match_space_score(space: Dict[str, Any], hint: str) -> int:
    clean_hint = (hint or "").strip().lower()
    name = str(space.get("name") or "").strip().lower()
    if not clean_hint or not name:
        return 0
    if name == clean_hint:
        return 3
    norm_hint = "".join(ch for ch in clean_hint if ch.isalnum())
    norm_name = "".join(ch for ch in name if ch.isalnum())
    if norm_hint and norm_name == norm_hint:
        return 2
    if norm_hint and (norm_hint in norm_name or norm_name in norm_hint):
        return 1
    return 0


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


def _write_manifest_from_duet(
    manifest_path: Path,
    endpoint: str,
    duet: Dict[str, Any],
    *,
    root_dir: Optional[Path] = None,
    global_link: bool = False,
) -> Path:
    target_path = _global_manifest_path(root_dir or Path.cwd()) if global_link else manifest_path
    existing: Dict[str, Any] = {}
    if target_path.exists():
        try:
            loaded = json.loads(target_path.read_text(encoding="utf-8"))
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
    if global_link:
        resolved_root = (root_dir or Path.cwd()).resolve()
        manifest["root"] = str(resolved_root)
        _write_json_atomic(target_path, manifest)
        _save_global_project_link(resolved_root, target_path)
    else:
        _write_json_atomic(target_path, manifest)
    return target_path


def show_status(
    manifest_path: Path,
    *,
    explicit_endpoint: str = "",
    token_env: str = "YAPPIN_MCP_TOKEN",
    as_json: bool = False,
) -> int:
    endpoint = _resolve_endpoint(explicit_endpoint, manifest_path if manifest_path.exists() else None)
    env_tok = (os.environ.get(token_env) or "").strip()
    saved_tok = _load_saved_token(endpoint)
    token_source = "env" if env_tok else ("credentials" if saved_tok else "none")
    manifest_exists = manifest_path.exists()
    manifest_mode = (
        ("global" if _is_global_manifest(manifest_path) else "local")
        if manifest_exists
        else "none"
    )
    world_id = None
    default_zone = None
    if manifest_exists:
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                world_id = str(loaded.get("worldId") or "").strip() or None
                default_zone = str(loaded.get("defaultZone") or "").strip() or None
        except (OSError, ValueError):
            pass
    pending_exists = _pending_device_path().exists()
    saved_endpoints = _list_saved_endpoints()
    info = {
        "ok": True,
        "endpoint": endpoint,
        "hasToken": bool(env_tok or saved_tok),
        "tokenSource": token_source,
        "savedEndpoints": saved_endpoints,
        "manifestPath": str(manifest_path),
        "manifestExists": manifest_exists,
        "manifestMode": manifest_mode,
        "worldId": world_id,
        "defaultZone": default_zone,
        "pendingAuth": pending_exists,
    }
    if as_json:
        print(json.dumps(info, ensure_ascii=False))
    else:
        print(
            f"STATUS endpoint={endpoint} token={token_source} manifest={manifest_mode} "
            f"world={world_id or '-'} zone={default_zone or '-'} pending={int(pending_exists)}"
        )
    return 0


def _fetch_duet_spaces(
    endpoint: str,
    token: str,
    *,
    opener: Any = None,
) -> List[Dict[str, Any]]:
    http_call = opener or _http_json
    resp = http_call(f"{endpoint.rstrip('/')}/api/v1/mcp/duet/spaces", token, method="GET")
    spaces = resp.get("duet_spaces") if isinstance(resp, dict) else None
    if not isinstance(spaces, list):
        return []
    return [item for item in spaces if isinstance(item, dict) and item.get("id")]


def list_worlds(
    endpoint: str = "",
    *,
    manifest_path: Optional[Path] = None,
    project_hint: str = "",
    token_env: str = "YAPPIN_MCP_TOKEN",
    as_json: bool = False,
    opener: Any = None,
) -> int:
    clean_ep = _resolve_endpoint(endpoint, manifest_path)
    if not clean_ep or not _is_safe_endpoint(clean_ep):
        print("ERROR valid HTTPS --endpoint is required (localhost HTTP allowed)", file=sys.stderr)
        return 1
    token = _resolve_token(clean_ep, token_env)
    if not token:
        print(f"ERROR missing env {token_env} and saved credentials (run --connect-start)", file=sys.stderr)
        return 2
    try:
        spaces = _fetch_duet_spaces(clean_ep, token, opener=opener)
    except urllib.error.HTTPError as exc:
        print(f"ERROR HTTP {exc.code}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"ERROR network: {exc}", file=sys.stderr)
        return 2
    hint = (project_hint or Path.cwd().name).strip()
    scored = [(idx, _match_space_score(sp, hint), sp) for idx, sp in enumerate(spaces)]
    best_score = max((s for _, s, _ in scored), default=0)
    best_idx = next((idx for idx, s, _ in scored if s == best_score and s > 0), 0 if len(spaces) == 1 else -1)
    enriched: List[Dict[str, Any]] = []
    for idx, _score, sp in scored:
        enriched.append({**sp, "recommended": idx == best_idx})
    if as_json:
        print(json.dumps({"ok": True, "endpoint": clean_ep, "projectHint": hint, "duet_spaces": enriched}, ensure_ascii=False))
    else:
        for sp in enriched:
            mark = " *" if sp.get("recommended") else ""
            zones = ",".join(str(z.get("id")) for z in (sp.get("zones") or []) if isinstance(z, dict) and z.get("id"))
            print(f"{sp['id']}  {sp.get('name', '')}  zones=[{zones}]{mark}")
    return 0


def link_world(
    world_id: str,
    manifest_path: Path,
    *,
    endpoint: str = "",
    zone: str = "",
    global_link: bool = False,
    token_env: str = "YAPPIN_MCP_TOKEN",
    as_json: bool = False,
    opener: Any = None,
) -> int:
    clean_wid = (world_id or "").strip()
    clean_ep = _resolve_endpoint(endpoint, manifest_path if manifest_path.exists() else None)
    if not clean_wid:
        print("ERROR --link-world requires a world ID", file=sys.stderr)
        return 1
    if not clean_ep or not _is_safe_endpoint(clean_ep):
        print("ERROR valid HTTPS --endpoint is required (localhost HTTP allowed)", file=sys.stderr)
        return 1
    token = _resolve_token(clean_ep, token_env)
    if not token:
        print(f"ERROR missing env {token_env} and saved credentials (run --connect-start)", file=sys.stderr)
        return 2
    try:
        spaces = _fetch_duet_spaces(clean_ep, token, opener=opener)
    except urllib.error.HTTPError as exc:
        print(f"ERROR HTTP {exc.code}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"ERROR network: {exc}", file=sys.stderr)
        return 2
    matched = next((sp for sp in spaces if str(sp.get("id")) == clean_wid), None)
    if matched is None:
        print(f"ERROR Duet workspace not found: {clean_wid}", file=sys.stderr)
        return 1
    zones = [z for z in (matched.get("zones") or []) if isinstance(z, dict) and z.get("id")]
    chosen_zone = zone.strip() or (str(zones[0]["id"]) if zones else "personal")
    duet_info = {
        "worldId": clean_wid,
        "worldName": str(matched.get("name") or ""),
        "defaultZone": chosen_zone,
        "zones": zones,
    }
    written_path = _write_manifest_from_duet(
        manifest_path,
        clean_ep,
        duet_info,
        root_dir=Path.cwd().resolve(),
        global_link=global_link,
    )
    payload = {
        "ok": True,
        "status": "linked",
        "endpoint": clean_ep,
        "worldId": clean_wid,
        "worldName": duet_info["worldName"],
        "defaultZone": chosen_zone,
        "manifestPath": str(written_path),
        "manifestMode": "global" if global_link else "local",
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"LINKED world={clean_wid} zone={chosen_zone} manifest={written_path}")
    return 0


def connect_start(
    endpoint: str = "",
    *,
    client_name: str = "Yappin Duet Sync CLI",
    project_hint: str = "",
    scope: str = "mcp:read mcp:write",
    open_browser: bool = True,
    as_json: bool = False,
    public_caller: Any = None,
    browser_opener: Any = None,
) -> int:
    clean_ep = _resolve_endpoint(endpoint)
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
    should_open = open_browser and (browser_opener is not None or public_caller is None)
    opened = _maybe_open_browser(
        pending["verification_uri_complete"],
        allow_open=should_open,
        browser_opener=browser_opener,
    )
    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "pending",
                    "endpoint": clean_ep,
                    "user_code": pending["user_code"],
                    "verification_uri_complete": pending["verification_uri_complete"],
                    "opened": opened,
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
        if opened:
            print("OPENED 1", flush=True)
    return 0


def connect_finish(
    manifest_path: Path,
    *,
    wait_seconds: int = 120,
    global_link: bool = False,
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
            written_manifest: Optional[Path] = None
            if duet_info and duet_info.get("worldId"):
                written_manifest = _write_manifest_from_duet(
                    manifest_path,
                    endpoint,
                    duet_info,
                    root_dir=Path.cwd().resolve(),
                    global_link=global_link,
                )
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
                "manifestPath": str(written_manifest) if written_manifest else None,
                "manifestMode": ("global" if global_link else "local") if written_manifest else "none",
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
    endpoint: str = "",
    *,
    client_name: str = "Yappin Duet Sync CLI",
    project_hint: str = "",
    scope: str = "mcp:read mcp:write",
    wait_seconds: int = 300,
    open_browser: bool = True,
    global_link: bool = False,
    as_json: bool = False,
    public_caller: Any = None,
    browser_opener: Any = None,
    sleep_fn: Any = None,
) -> int:
    rc = connect_start(
        endpoint,
        client_name=client_name,
        project_hint=project_hint,
        scope=scope,
        open_browser=open_browser,
        as_json=as_json,
        public_caller=public_caller,
        browser_opener=browser_opener,
    )
    if rc != 0:
        return rc
    return connect_finish(
        manifest_path,
        wait_seconds=wait_seconds,
        global_link=global_link,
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


def _compute_source_key(source_repo: str, rel_posix: str) -> str:
    norm_repo = " ".join(source_repo.replace("\\", "/").split()).strip().lower()
    return hashlib.sha256(f"{norm_repo}:{rel_posix}".encode("utf-8")).hexdigest()[:16]


_AUTOSYNC_START = "<!-- yappin:duet-autosync:start -->"
_AUTOSYNC_END = "<!-- yappin:duet-autosync:end -->"


def _strip_autosync_block(text: str) -> str:
    start = text.find(_AUTOSYNC_START)
    if start == -1:
        return text
    end = text.find(_AUTOSYNC_END, start)
    if end == -1:
        return text
    after = end + len(_AUTOSYNC_END)
    if after < len(text) and text[after : after + 1] == "\n":
        after += 1
    return (text[:start].rstrip() + "\n\n" + text[after:].lstrip()).strip() + "\n"


def _render_autosync_block(world_id: str, source_repo: str) -> str:
    repo_line = f"- Source repo: `{source_repo}`\n" if source_repo else ""
    return (
        f"{_AUTOSYNC_START}\n"
        "## Yappin Duet Auto-Sync (ON)\n"
        f"- Target Duet workspace: `{world_id}`\n"
        f"{repo_line}"
        "- Scope: **linked `.md` files only** (no new files, no `mark_stale`/deletes, no zone/collage edits).\n"
        "- Whenever you edit any `.md` file that already exists in this Duet workspace "
        "(matched by `source_key`, `source_path`, or `.yappin-duet.json` state), "
        "automatically mirror the delta with minimal tokens (`op='patch'`, `mode='update_only'`, `autosync=true`, `if_version=...`, "
        "or `python3 <skill-dir>/scripts/duet_sync.py --manifest .yappin-duet.json --update-only --autosync-run`).\n"
        "- Skip unchanged files (`sha256` match). Append one compact line when synced: `Duet: synced <path> -> v<n>`.\n"
        "- On `VERSION_CONFLICT`, `UPDATE_ONLY_NEW_FILE`, deletion, or any structural change, STOP and ask the user.\n"
        f"{_AUTOSYNC_END}\n"
    )


def toggle_autosync(
    manifest_path: Path,
    action: str,
    *,
    rules_file: Path,
    as_json: bool = False,
) -> int:
    if not manifest_path.exists():
        print(f"ERROR manifest not found: {manifest_path}", file=sys.stderr)
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    world_id = str(manifest.get("worldId") or "").strip()
    root = Path(str(manifest["root"])).resolve() if manifest.get("root") else manifest_path.parent.resolve()
    source_repo = str(manifest.get("sourceRepo") or root.name).strip()
    cfg = manifest.setdefault("autosync", {})
    mode = action.strip().lower()
    existing_rules = rules_file.read_text(encoding="utf-8") if rules_file.exists() else ""
    rule_active = _AUTOSYNC_START in existing_rules and _AUTOSYNC_END in existing_rules

    if mode == "status":
        enabled = bool(cfg.get("enabled")) and rule_active
        out = {
            "ok": True,
            "enabled": enabled,
            "manifestEnabled": bool(cfg.get("enabled")),
            "ruleActive": rule_active,
            "worldId": world_id,
            "sourceRepo": source_repo,
            "rulesFile": str(rules_file),
            "scope": str(cfg.get("scope") or "linked_md_only"),
        }
        print(json.dumps(out, ensure_ascii=False) if as_json else f"AUTOSYNC {'ON' if enabled else 'OFF'} world={world_id} rules={rules_file}")
        return 0

    if mode == "on":
        cleaned = _strip_autosync_block(existing_rules).rstrip()
        block = _render_autosync_block(world_id, source_repo)
        rules_file.parent.mkdir(parents=True, exist_ok=True)
        rules_file.write_text(f"{cleaned}\n\n{block}" if cleaned else block, encoding="utf-8")
        manifest["sourceRepo"] = source_repo
        manifest["autosync"] = {"enabled": True, "scope": "linked_md_only", "rulesFile": str(rules_file)}
        _write_json_atomic(manifest_path, manifest)
        out = {"ok": True, "enabled": True, "worldId": world_id, "sourceRepo": source_repo, "rulesFile": str(rules_file), "scope": "linked_md_only"}
        print(json.dumps(out, ensure_ascii=False) if as_json else f"AUTOSYNC ON world={world_id} rules={rules_file}")
        return 0

    if mode == "off":
        if rules_file.exists():
            cleaned = _strip_autosync_block(existing_rules).rstrip()
            rules_file.write_text((cleaned + "\n") if cleaned else "", encoding="utf-8")
        manifest["autosync"] = {"enabled": False, "scope": "linked_md_only", "rulesFile": str(rules_file)}
        _write_json_atomic(manifest_path, manifest)
        out = {"ok": True, "enabled": False, "worldId": world_id, "rulesFile": str(rules_file)}
        print(json.dumps(out, ensure_ascii=False) if as_json else f"AUTOSYNC OFF world={world_id} rules={rules_file}")
        return 0

    print(f"ERROR invalid --autosync action: {action} (expected on|off|status)", file=sys.stderr)
    return 1


def run_sync(
    manifest_path: Path,
    *,
    dry_run: bool = False,
    update_only: bool = False,
    confirm_plan_hash: str = "",
    autosync_run: bool = False,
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
    source_keys: Dict[str, str] = state.setdefault("sourceKeys", {})

    if not world_id or not endpoint:
        print("ERROR manifest missing worldId or endpoint", file=sys.stderr)
        return 1
    if not _is_safe_endpoint(endpoint):
        print("ERROR endpoint must use HTTPS without embedded credentials (except localhost/127.0.0.1)", file=sys.stderr)
        return 1

    root = Path(str(manifest["root"])).resolve() if manifest.get("root") else manifest_path.parent.resolve()
    source_repo = str(manifest.get("sourceRepo") or root.name).strip()
    effective_update_only = bool(update_only or autosync_run)
    files = _collect_files(root, include, exclude)
    ops: List[Dict[str, Any]] = []
    local_skipped = 0
    unlinked_new: List[str] = []
    for rel, (text, digest) in files.items():
        if effective_update_only and rel not in node_ids and rel not in hashes and rel not in source_keys:
            unlinked_new.append(rel)
            continue
        if hashes.get(rel) == digest:
            local_skipped += 1
            continue
        skey = source_keys.get(rel) or _compute_source_key(source_repo, rel)
        op: Dict[str, Any] = {
            "op": "upsert",
            "key": rel,
            "sourceKey": skey,
            "sourceRepo": source_repo,
            "zone": default_zone,
            "content": text,
            "contentHash": digest,
        }
        if rel in node_ids:
            op["nodeId"] = node_ids[rel]
        if rel in versions:
            op["ifVersion"] = versions[rel]
        ops.append(op)

    if mark_stale_missing and not autosync_run:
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
    last_plan_hash: Optional[str] = None
    all_results: List[Dict[str, Any]] = []

    for chunk in _chunk_ops(ops, max_ops, max_bytes):
        payload: Dict[str, Any] = {
            "ops": chunk,
            "defaultZone": default_zone,
            "sourceRepo": source_repo,
            "mode": "update_only" if effective_update_only else "sync",
            "dryRun": dry_run,
            "autosync": bool(autosync_run),
            "hasShell": True,
        }
        if confirm_plan_hash:
            payload["confirmPlanHash"] = confirm_plan_hash
        try:
            resp = http_call(
                sync_url,
                token,
                method="POST",
                payload=payload,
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
        if resp.get("planHash"):
            last_plan_hash = str(resp["planHash"])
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
                if item.get("sourceKey"):
                    source_keys[key] = str(item["sourceKey"])
                if item.get("version") is not None:
                    versions[key] = int(item["version"])
                if item.get("op") == "mark_stale" and st == "ok":
                    hashes.pop(key, None)
                elif item.get("contentHash"):
                    hashes[key] = str(item["contentHash"])

    if not dry_run and (total_ok > 0 or total_skip > 0):
        manifest["sourceRepo"] = source_repo
        _write_json_atomic(manifest_path, manifest)

    summary_out = {
        "ok": total_conflict == 0 and total_err == 0,
        "revision": last_rev,
        "dryRun": dry_run,
        "mode": "update_only" if effective_update_only else "sync",
        "planHash": last_plan_hash,
        "unlinkedNew": unlinked_new,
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
        extra = ""
        if dry_run:
            extra += " dry_run=1"
        if last_plan_hash:
            extra += f" plan_hash={last_plan_hash}"
        if unlinked_new:
            extra += f" unlinked_new={len(unlinked_new)}"
        print(
            f"SYNC rev={last_rev} ok={total_ok} skip={total_skip} skip_local={local_skipped} "
            f"conflict={total_conflict} stale={total_stale} err={total_err} tier=rest_script{extra}"
        )
    return 0 if summary_out["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronize local docs to Yappin Duet via REST (Tier 0).")
    parser.add_argument("--manifest", default=".yappin-duet.json", help="Path to .yappin-duet.json")
    parser.add_argument("--init", action="store_true", help="Create a starter .yappin-duet.json manifest")
    parser.add_argument("--world-id", default="", help="Duet workspace UUID (used with --init)")
    parser.add_argument("--endpoint", default="", help="Yappin backend HTTPS URL (used with --init)")
    parser.add_argument("--zone", default="", help="Default Duet zone ID or @prefix (used with --init/--link-world)")
    parser.add_argument("--include", action="append", default=None, help="Include glob pattern (repeatable, used with --init)")
    parser.add_argument("--connect", action="store_true", help="Connect via browser approval link (starts and waits)")
    parser.add_argument("--connect-start", action="store_true", help="Start browser approval flow and print one-time link")
    parser.add_argument("--connect-finish", action="store_true", help="Finish a pending browser approval flow")
    parser.add_argument("--status", action="store_true", help="Show local/global setup and auth status without printing secrets")
    parser.add_argument("--list-worlds", action="store_true", help="List Duet workspaces using saved credentials")
    parser.add_argument("--link-world", default="", help="Link current repo to an existing Duet workspace ID using saved credentials")
    parser.add_argument("--global-link", action="store_true", help="Store repo manifest under ~/.config/yappin/projects/ instead of inside repo")
    parser.add_argument("--no-open", action="store_true", help="Do not auto-open the browser during --connect/--connect-start")
    parser.add_argument("--client-name", default="Yappin Duet Sync CLI", help="Client label shown on approval page")
    parser.add_argument("--project-hint", default="", help="Project name shown on approval page")
    parser.add_argument("--wait-seconds", type=int, default=120, help="Max wait seconds for --connect/--connect-finish")
    parser.add_argument("--force", action="store_true", help="Overwrite existing manifest when using --init")
    parser.add_argument("--dry-run", action="store_true", help="Preview sync plan without writing")
    parser.add_argument("--update-only", action="store_true", help="Update only already-linked files (never create new nodes)")
    parser.add_argument("--confirm-plan-hash", default="", help="Plan hash approved by the user")
    parser.add_argument("--autosync", choices=("on", "off", "status"), default="", help="Toggle auto-sync rule block and manifest flag")
    parser.add_argument("--rules-file", default="AGENTS.md", help="Rules markdown file for --autosync toggle")
    parser.add_argument("--autosync-run", action="store_true", help="Run silent linked-only autosync update")
    parser.add_argument("--mark-stale-missing", action="store_true", help="Mark removed files as stale")
    parser.add_argument("--json", action="store_true", help="Output JSON summary")
    parser.add_argument("--fallback-hint", action="store_true", help="Emit fallback hint JSON on transport error")
    parser.add_argument("--token-env", default="YAPPIN_MCP_TOKEN", help="Env var holding MCP bearer token")
    args = parser.parse_args()
    manifest_path = _resolve_manifest_path(args.manifest)
    if args.status:
        return show_status(
            manifest_path,
            explicit_endpoint=args.endpoint,
            token_env=args.token_env,
            as_json=args.json,
        )
    if args.list_worlds:
        return list_worlds(
            args.endpoint,
            manifest_path=manifest_path if manifest_path.exists() else None,
            project_hint=args.project_hint,
            token_env=args.token_env,
            as_json=args.json,
        )
    if args.link_world:
        return link_world(
            args.link_world,
            manifest_path,
            endpoint=args.endpoint,
            zone=args.zone,
            global_link=args.global_link,
            token_env=args.token_env,
            as_json=args.json,
        )
    if args.connect_start:
        return connect_start(
            args.endpoint,
            client_name=args.client_name,
            project_hint=args.project_hint,
            open_browser=not args.no_open,
            as_json=args.json,
        )
    if args.connect_finish:
        return connect_finish(
            manifest_path,
            wait_seconds=args.wait_seconds,
            global_link=args.global_link,
            as_json=args.json,
        )
    if args.connect:
        return connect_interactive(
            manifest_path,
            args.endpoint,
            client_name=args.client_name,
            project_hint=args.project_hint,
            wait_seconds=args.wait_seconds,
            open_browser=not args.no_open,
            global_link=args.global_link,
            as_json=args.json,
        )
    if args.autosync:
        return toggle_autosync(
            manifest_path,
            args.autosync,
            rules_file=Path(args.rules_file),
            as_json=args.json,
        )
    if args.init:
        return init_manifest(
            manifest_path,
            world_id=args.world_id,
            endpoint=args.endpoint or DEFAULT_ENDPOINT,
            zone=args.zone or "personal",
            include=args.include,
            force=args.force,
        )
    return run_sync(
        manifest_path,
        dry_run=args.dry_run,
        update_only=args.update_only,
        confirm_plan_hash=args.confirm_plan_hash,
        autosync_run=args.autosync_run,
        mark_stale_missing=args.mark_stale_missing,
        as_json=args.json,
        fallback_hint=args.fallback_hint,
        token_env=args.token_env,
    )


if __name__ == "__main__":
    raise SystemExit(main())
