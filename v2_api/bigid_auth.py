import os
import re
from pathlib import Path
from urllib.parse import urlsplit
import requests

ENV_FILE_PATH = Path(__file__).resolve().parent.parent / ".env"

def _extract_token(payload):
    if isinstance(payload, str):
        return payload.strip()
    if not isinstance(payload, dict):
        return ""

    for key in ["access_token", "token", "auth_token", "jwt", "id_token", "authorization"]:
        val = payload.get(key)
        if val:
            return str(val).strip()

    for outer in ["data", "result", "response"]:
        nested = payload.get(outer)
        if isinstance(nested, dict):
            for key in ["access_token", "token", "auth_token", "jwt", "id_token", "authorization"]:
                val = nested.get(key)
                if val:
                    return str(val).strip()
        elif isinstance(nested, str) and nested.strip():
            return nested.strip()
    return ""


def normalize_bigid_base_url(base_url: str) -> str:
    """
    Canonical base URL for storage and API calls:
    - collapse http://http://...
    - ensure scheme
    - no trailing slash (never store http://host/)
    """
    raw = str(base_url or "").strip()
    if not raw:
        return ""
    while True:
        fixed = re.sub(r"^(https?://)(?:https?://)+", r"\1", raw, flags=re.IGNORECASE)
        if fixed == raw:
            break
        raw = fixed
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "http://" + raw.lstrip("/")
    # Keep only scheme://host[:port]; drop UI paths/fragments pasted from the browser (e.g. /#/general-settings/licenses).
    parts = urlsplit(raw)
    if parts.netloc:
        raw = f"{parts.scheme}://{parts.netloc}"
    while raw.endswith("/"):
        raw = raw[:-1]
    return raw.strip()


def _build_url(base_url, path):
    base = normalize_bigid_base_url(base_url)
    p = str(path or "").strip()
    if p.startswith("http://") or p.startswith("https://"):
        return p
    if not p.startswith("/"):
        p = "/" + p
    return f"{base}{p}"


def _sanitize_env_name(env_name):
    raw = str(env_name or "").strip().upper()
    cleaned = re.sub(r"[^A-Z0-9]+", "_", raw).strip("_")
    return cleaned


def _read_dotenv_map():
    values = {}
    if not ENV_FILE_PATH.exists():
        return values
    try:
        text = ENV_FILE_PATH.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return values
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _upsert_dotenv_values(updates):
    ENV_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = []
    if ENV_FILE_PATH.exists():
        try:
            existing_lines = ENV_FILE_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            existing_lines = []

    pending = dict(updates)
    out = []
    key_regex = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
    for line in existing_lines:
        m = key_regex.match(line)
        if not m:
            out.append(line)
            continue
        key = m.group(1)
        if key in pending:
            out.append(f"{key}={pending[key]}")
            pending.pop(key, None)
        else:
            out.append(line)

    if pending:
        if out and out[-1].strip():
            out.append("")
        out.append("# Auto-managed environment credentials")
        for key in sorted(pending.keys()):
            out.append(f"{key}={pending[key]}")

    ENV_FILE_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")


def _env_keys_for_environment(env_name):
    slug = _sanitize_env_name(env_name)
    if not slug:
        return None, None
    return f"BIGID_{slug}_USERNAME", f"BIGID_{slug}_PASSWORD"


def get_saved_environment_credentials(env_name):
    """
    Legacy helper for the Streamlit form. Credentials are stored only in the DB
    (test_environments.bigid_username / bigid_password_enc, set from the Environments page),
    so this no longer reads .env and returns blanks.
    """
    return "", ""


def save_environment_credentials(env_name, username, password):
    """
    Credentials are no longer written to .env. Set them on the Environments page (saved to the DB).
    Blank values are a no-op; typed values raise so the caller shows an error instead of dropping them.
    """
    if str(username or "").strip() or str(password or "").strip():
        raise RuntimeError(
            "BigID credentials are stored in the database only. "
            "Set the username/password for this environment on the Environments page."
        )


def _resolve_credentials(env_name, env_row=None):
    """
    DB-only: the username and encrypted password saved on the environment row.
    No .env lookup, no shared/global account, no hardcoded default.
    """
    db_user = str((env_row or {}).get("bigid_username") or "").strip() if isinstance(env_row, dict) else ""
    db_pass_enc = str((env_row or {}).get("bigid_password_enc") or "").strip() if isinstance(env_row, dict) else ""
    if not (db_user and db_pass_enc):
        raise RuntimeError(
            f"No BigID credentials saved in the database for environment '{env_name or '?'}'. "
            f"Set the username/password on the Environments page."
        )
    try:
        from v2_api.credentials_crypto import decrypt_password
        db_pass = decrypt_password(db_pass_enc)
    except Exception as ex:
        raise RuntimeError(f"Could not decrypt the saved BigID password for environment '{env_name or '?'}': {ex}")
    if not db_pass:
        raise RuntimeError(f"Saved BigID password for environment '{env_name or '?'}' is empty.")
    return db_user, db_pass, "db_encrypted"


def _get_ssl_verify_for_url(url: str) -> bool:
    """
    Determine SSL verification setting based on URL protocol.
    - HTTP: always verify=True (no SSL involved)
    - HTTPS: respect BIGID_SSL_VERIFY env var (default False for self-signed certs)
    """
    url_lower = str(url or "").lower().strip()
    if url_lower.startswith("http://"):
        return True
    if url_lower.startswith("https://"):
        return str(os.getenv("BIGID_SSL_VERIFY", "0")).strip().lower() in ("1", "true", "yes")
    return False


def Get_auth_token(base_url, _env_row=None):
    """
    Project-local auth function used by dashboard.
    Credentials come only from the environment's DB record (bigid_username / bigid_password_enc).

    Supports both HTTP and HTTPS:
    - HTTP: standard requests
    - HTTPS: respects BIGID_SSL_VERIFY env var for self-signed certificates
    """
    env_name = ""
    if isinstance(_env_row, dict):
        env_name = str(_env_row.get("env_name") or "").strip()
    username, password, source = _resolve_credentials(env_name, env_row=_env_row)
    credential_candidates = [(username, password, source)]

    login_path = os.getenv("BIGID_AUTH_LOGIN_PATH", "/api/v1/sessions").strip() or "/api/v1/sessions"
    login_paths = [
        login_path,
        "/api/v1/sessions",
        "/api/v1/login",
        "/api/v1/auth/login",
        "/api/v1/authenticate",
        "/api/login",
    ]

    errors = []
    # 401/403 = credentials rejected, 429 = rate limited. Trying other paths or body shapes cannot
    # fix these, and each retry extends the lockout, so stop the whole fallback on them.
    stop_status = {401, 403, 429}
    stop_now = False
    for path in login_paths:
        if stop_now:
            break
        url = _build_url(base_url, path)
        ssl_verify = _get_ssl_verify_for_url(url)
        for username, password, source in credential_candidates:
            if stop_now:
                break
            payloads = [
                ("json", {"username": username, "password": password}),
                ("json", {"userName": username, "password": password}),
                ("json", {"email": username, "password": password}),
                ("form", {"username": username, "password": password, "grant_type": "password"}),
            ]
            for mode, body in payloads:
                try:
                    if mode == "json":
                        resp = requests.post(url, json=body, timeout=30, verify=ssl_verify)
                    else:
                        resp = requests.post(url, data=body, timeout=30, verify=ssl_verify)

                    if resp.status_code >= 400:
                        errors.append(f"{url} [{resp.status_code}] ({source})")
                        if resp.status_code in stop_status:
                            stop_now = True
                            break
                        continue

                    token = ""
                    try:
                        token = _extract_token(resp.json())
                    except Exception:
                        token = _extract_token(resp.text)
                    if token:
                        return token
                except Exception as ex:
                    errors.append(f"{url} [{ex}] ({source})")
                    # Unreachable host (DNS, refused, timeout): every path fails the same way, so stop.
                    if isinstance(ex, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
                        stop_now = True
                        break
                    continue
            if stop_now:
                break

    sample = "; ".join(errors[:3]) if errors else "No response from auth endpoints"
    raise RuntimeError(f"Auth token fetch failed. {sample}")
