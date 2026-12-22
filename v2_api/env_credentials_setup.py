"""
Per-environment setup of the HashiCorp Vault provider and HashiCorp-type BigID credentials.

Naming and shapes follow the e2e-automation reference project:
  - Vault provider: connection name from HASHICORP_CONNECTION_NAME (the e2e value is "Hashicorp_E2EAutomation").
    POST /api/v1/credentials-providers with body {"data": "<provider JSON>"}, then
    POST /api/v1/credentials-providers/connection/test.
  - Secrets are NOT written by this module. The e2e automation never writes Vault secrets; it points at
    secrets that already exist under the Loadmill source names, e.g. secret/data/loadmillSmbV2,
    secret/data/loadmillPostgreSqlV2 (both exist in the Vault configured for this app).
  - HashiCorp credential ID: "Hashicorp_<loadmill name>" (e2e convention, BigIDConnectorsAPIHelper
    `Hashicorp_${verifyDsName}`), type "HashiCorp", subType "basic", secret_engine "Key/Value",
    url "v1/secret/data/<loadmill name>", scopes ["root"].
  - Gate: POST /api/v1/credentials/credentials-providers/test must return operationStatus SUCCESS.
  - DS reference: authStrategy "bigIDCredentialAuthentication" with credentialID entries.

Gated by WORKFLOW_USE_STORED_CREDENTIALS for the workflow fallback; Add Environment always runs it.
Every step checks what already exists first, so repeated runs are safe.
"""

import json
import os
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests

from v2_api.bigid_auth import _get_ssl_verify_for_url

HTTP_TIMEOUT_SECONDS = 60

STORED_CREDENTIALS_FLAG = "WORKFLOW_USE_STORED_CREDENTIALS"

# Loadmill source names whose secrets already exist in the Vault (verified read-only).
SMB_VAULT_NAME = "loadmillSmbV2"
POSTGRES_VAULT_NAME = "loadmillPostgreSqlV2"
# S3 secret is provisioned in Vault as secret/data/loadmillS3 (credential Hashicorp_loadmillS3).
S3_VAULT_NAME = "loadmillS3"

# Env keys read by the workflow / setup (os.environ first, then .env). Secret values are never logged.
ENV_KEYS: List[str] = [
    "HASHICORP_CONNECTION_NAME",
    "HASHICORP_VAULT_URL",
    "HASHICORP_ROLE_ID",
    "HASHICORP_SECRET_ID",
    "SMB_CREDENTIAL_ID",
    "S3_CREDENTIAL_ID",
    "POSTGRES_CREDENTIAL_ID",
]

# DS connector type (after workflow_runner._credential_kind_secret_namespace) -> stored credential kind.
_CRED_KIND_TO_STORED = {
    "smb": "smb",
    "smb_v2": "smb",
    "s3": "s3",
    "s3-v2": "s3",
    "postgres": "postgres",
    "postgresql-v2": "postgres",
    "rdb-postgresql": "postgres",
    "rds-postgresql": "postgres",
}


def stored_credentials_enabled(flag_value: str) -> bool:
    return str(flag_value or "").strip().lower() in {"1", "true", "yes", "on"}


def _call(method: str, base_url: str, path: str, token: str, body: Any = None) -> requests.Response:
    url = base_url.rstrip("/") + path
    return requests.request(
        method, url,
        headers={"authorization": token, "content-type": "application/json"},
        json=body, timeout=HTTP_TIMEOUT_SECONDS, verify=_get_ssl_verify_for_url(url),
    )


def _list_credential_ids(base_url: str, token: str) -> List[str]:
    res = _call("GET", base_url, "/api/v1/credentials", token)
    res.raise_for_status()
    body = res.json()
    rows = body if isinstance(body, list) else (body.get("results") or body.get("data") or [])
    return [str(r.get("credential_id") or "") for r in rows if isinstance(r, dict)]


def _list_provider_names(base_url: str, token: str) -> List[str]:
    res = _call("GET", base_url, "/api/v1/credentials-providers", token)
    res.raise_for_status()
    body = res.json()
    rows = body.get("results", []) if isinstance(body, dict) else body
    return [str(r.get("name") or "") for r in rows if isinstance(r, dict)]


ProgressFn = Callable[[str, str, str], None]  # (step label, state, detail); state: running | done | skipped | failed


def _noop_progress(label: str, state: str, detail: str = "") -> None:
    return None


def ensure_vault_provider(base_url: str, token: str, values: Dict[str, str], log) -> str:
    """Create the HashiCorp Vault provider if missing, then require its connection test to pass."""
    name = values.get("HASHICORP_CONNECTION_NAME", "")
    url = values.get("HASHICORP_VAULT_URL", "")
    role_id = values.get("HASHICORP_ROLE_ID", "")
    secret_id = values.get("HASHICORP_SECRET_ID", "")
    if not (name and url and role_id):
        raise RuntimeError("HashiCorp Vault not configured: set HASHICORP_CONNECTION_NAME, HASHICORP_VAULT_URL, HASHICORP_ROLE_ID")

    provider = {
        "name": name,
        "type": "HashiCorp",
        "auth_method": "appRole",
        "url": url,
        "role_id": role_id,
        "secret_id": secret_id,
        "bind_secret_id": bool(secret_id),
    }
    payload = {"data": json.dumps(provider)}

    if name in _list_provider_names(base_url, token):
        status = "exists"
    else:
        res = _call("POST", base_url, "/api/v1/credentials-providers", token, payload)
        if res.status_code >= 400:
            raise RuntimeError(f"create Vault provider '{name}' failed [{res.status_code}]: {res.text[:300]}")
        status = "created"

    test = _call("POST", base_url, "/api/v1/credentials-providers/connection/test", token, payload)
    if not test.ok:
        raise RuntimeError(f"Vault provider '{name}' connection test failed [{test.status_code}]: {test.text[:300]}")
    log.info("ENV_CREDENTIALS vault_provider=%s status=%s connection_test=ok", name, status)
    return status


def _vault_origin(vault_url: str) -> str:
    parts = urlsplit(vault_url)
    return f"{parts.scheme}://{parts.netloc}"


def vault_secret_present(values: Dict[str, str], vault_name: str, required_keys: Tuple[str, ...] = ("username", "password")) -> bool:
    """
    Read-only check: secret/data/<vault_name> exists and holds the required keys
    (SMB/Postgres: username, password; S3: accessKey, secret_key_enc).
    Values are read only to confirm the keys; they are never returned or logged.
    """
    origin = _vault_origin(values["HASHICORP_VAULT_URL"])
    login = requests.post(
        f"{origin}/v1/auth/approle/login",
        json={"role_id": values["HASHICORP_ROLE_ID"], "secret_id": values.get("HASHICORP_SECRET_ID", "")},
        timeout=HTTP_TIMEOUT_SECONDS,
    )
    if not login.ok:
        raise RuntimeError(f"Vault AppRole login failed [{login.status_code}]")
    vault_token = login.json()["auth"]["client_token"]
    res = requests.get(f"{origin}/v1/secret/data/{vault_name}", headers={"X-Vault-Token": vault_token}, timeout=HTTP_TIMEOUT_SECONDS)
    if not res.ok:
        return False
    stored = (res.json().get("data") or {}).get("data") or {}
    return all(k in stored for k in required_keys)


def _credential_types(base_url: str, token: str) -> Dict[str, str]:
    res = _call("GET", base_url, "/api/v1/credentials", token)
    res.raise_for_status()
    body = res.json()
    rows = body if isinstance(body, list) else (body.get("results") or body.get("data") or [])
    return {str(r.get("credential_id") or ""): str(r.get("type") or "") for r in rows if isinstance(r, dict)}


# Connectors managed by HashiCorp credentials. The credential ID is created by this code (not typed by a user).
# subType follows the BigID UI / e2e automation: S3 uses "credential" (Credential Authentication); SMB and
# Postgres use "basic" (same as the e2e helper's default). Identifiers stay empty: BigID reads the Vault secret keys.
PROVISION_CREDENTIALS = (
    # (label, Vault secret name, refs key, BigID credential ID, subType)
    ("SMB", SMB_VAULT_NAME, "SMB_CREDENTIAL_ID", f"Hashicorp_{SMB_VAULT_NAME}", "basic"),
    ("Postgres", POSTGRES_VAULT_NAME, "POSTGRES_CREDENTIAL_ID", f"Hashicorp_{POSTGRES_VAULT_NAME}", "basic"),
    ("S3", S3_VAULT_NAME, "S3_CREDENTIAL_ID", f"Hashicorp_{S3_VAULT_NAME}", "credential"),
)


def _credential_payload(credential_id: str, vault_path: str, sub_type: str) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "credential_id": credential_id,
        "type": "HashiCorp",
        "subType": sub_type,
        "url": vault_path,
        "secret_engine": "Key/Value",
        "credentialsIdentifiers": {},
    }
    if sub_type == "basic":
        payload.update({"apps": [], "actions": [], "customQuery": "", "scopes": ["root"]})
    return payload


def _ensure_hashicorp_credential(base_url: str, token: str, existing: Dict[str, str], credential_id: str,
                                 vault_path: str, sub_type: str, log) -> str:
    """Create the HashiCorp credential if missing, then require BigID's credential test to pass."""
    if credential_id in existing:
        if existing[credential_id].strip().lower() != "hashicorp":
            raise RuntimeError(f"BigID credential '{credential_id}' exists with type '{existing[credential_id]}', expected HashiCorp")
        status = "exists"
    else:
        res = _call("POST", base_url, "/api/v1/credentials", token, _credential_payload(credential_id, vault_path, sub_type))
        if res.status_code >= 400:
            raise RuntimeError(f"create HashiCorp credential '{credential_id}' failed [{res.status_code}]: {res.text[:300]}")
        status = "created"
    test = _call("POST", base_url, "/api/v1/credentials/credentials-providers/test", token, _credential_payload(credential_id, vault_path, sub_type))
    if not test.ok or test.json().get("operationStatus") != "SUCCESS":
        raise RuntimeError(f"HashiCorp credential '{credential_id}' test failed [{test.status_code}]: {test.text[:300]}")
    log.info("ENV_CREDENTIALS credential=%s subType=%s status=%s test=ok", credential_id, sub_type, status)
    return status


def provision_env_credentials(
    base_url: str,
    token: str,
    values: Dict[str, str],
    log,
    progress: Optional[ProgressFn] = None,
) -> Dict[str, str]:
    """
    Add Environment step after license and version sync: configure the HashiCorp Vault provider, then create
    (if missing) and test the SMB, Postgres and S3 HashiCorp credentials through BigID's API.
    Any failure raises RuntimeError. Returns refs keyed like the .env variables they replace.
    """
    report = progress or _noop_progress
    refs: Dict[str, str] = {}

    report("Configure HashiCorp Vault provider", "running", values.get("HASHICORP_CONNECTION_NAME", ""))
    try:
        status = ensure_vault_provider(base_url, token, values, log)
        report("Configure HashiCorp Vault provider", "done", status)
    except Exception as ex:
        report("Configure HashiCorp Vault provider", "failed", str(ex)[:300])
        raise
    refs["HASHICORP_CONNECTION_NAME"] = values["HASHICORP_CONNECTION_NAME"]

    existing = _credential_types(base_url, token)
    for label, vault_name, id_key, credential_id, sub_type in PROVISION_CREDENTIALS:
        step = f"Create {label} credential"
        report(step, "running", f"{credential_id} -> secret/data/{vault_name}")
        try:
            status = _ensure_hashicorp_credential(base_url, token, existing, credential_id, f"v1/secret/data/{vault_name}", sub_type, log)
            report(step, "done", f"{credential_id} ({status}, test ok)")
        except Exception as ex:
            report(step, "failed", str(ex)[:300])
            raise
        existing[credential_id] = "HashiCorp"
        refs[id_key] = credential_id

    return refs


def load_setup_values(env_file: str) -> Dict[str, str]:
    """
    Read ENV_KEYS from the process environment, falling back to the .env file (process env wins).
    Values are returned in memory only and must not be logged.
    """
    file_values: Dict[str, str] = {}
    try:
        with open(env_file, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                file_values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return {k: (os.environ.get(k) or file_values.get(k, "")).strip() for k in ENV_KEYS}


def stored_credential_id_for(cred_kind: str, refs: Dict[str, str]) -> Optional[str]:
    """
    `refs` is the map returned by provision_env_credentials: only credentials that were actually
    created/verified appear in it. Returns None when this connector's credential was not set up
    (e.g. S3 while its Vault secret is not provisioned), so the DS keeps its inline auth.
    """
    kind = _CRED_KIND_TO_STORED.get(str(cred_kind or "").strip().lower())
    if not kind:
        return None
    if kind == "smb":
        return refs.get("SMB_CREDENTIAL_ID") or None
    if kind == "s3":
        return refs.get("S3_CREDENTIAL_ID") or None
    return refs.get("POSTGRES_CREDENTIAL_ID") or None


def apply_stored_credential(cred_kind: str, ds_payload: Dict[str, Any], refs: Dict[str, str]) -> Dict[str, Any]:
    """
    Replace the DS's inline authentication with a reference to the stored credential.
    Handles both a root-level payload and a payload nested under "ds_connection".
    Returns the payload unchanged for connectors HashiCorp does not manage (mssql, mysql).
    Raises for SMB/S3/Postgres when their HashiCorp credential was not provisioned, so the DS is
    never created with inline credentials.
    """
    if not isinstance(ds_payload, dict):
        return ds_payload
    if str(cred_kind or "").strip().lower() not in _CRED_KIND_TO_STORED:
        return ds_payload
    cred_id = stored_credential_id_for(cred_kind, refs)
    if not cred_id:
        raise RuntimeError(f"No HashiCorp credential provisioned for DS type '{cred_kind}'")
    target = ds_payload.get("ds_connection") if isinstance(ds_payload.get("ds_connection"), dict) else ds_payload
    # Drop inline login values at the connection level too (e.g. Postgres template top-level username/password).
    for inline_key in ("username", "password", "password_enc", "secret_key", "secret_key_enc", "accessKey"):
        target.pop(inline_key, None)
    if _CRED_KIND_TO_STORED.get(str(cred_kind or "").strip().lower()) == "postgres":
        # Shape the BigID UI sends for a HashiCorp-backed Postgres DS (authStrategy "credentials",
        # top-level credential_id, is_credential true).
        target.pop("authenticationProperties", None)
        target["authStrategy"] = "credentials"
        target["is_credential"] = True
        target["credential_id"] = cred_id
        return ds_payload
    target["authStrategy"] = "bigIDCredentialAuthentication"
    target["authenticationProperties"] = {
        "@authenticationType": "bigIDCredentialAuthentication",
        "credentialID": [{"id": cred_id, "value": cred_id, "label": f"{cred_id} (HashiCorp)"}],
    }
    return ds_payload
