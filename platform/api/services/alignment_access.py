"""Alignment artifact access helpers (per-job capability cookies retired per Decision D2).

Alignment and NGS routes rely on standard BMS API authentication plus
root-confined artifact paths rather than per-job HttpOnly capability-cookie
CAS rotation in Job.provenance. Minimal compatibility helpers remain for
callers outside this module.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

from fastapi import Request, Response

PROVENANCE_DIGEST_KEY = "alignment_access_token_sha256"
PROVENANCE_SCHEME_KEY = "alignment_access_scheme"
SCHEME = "standard_bms_auth_v2"


def token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_alignment_access_token() -> tuple[str, str]:
    """Compatibility helper returning a valid digest pair for legacy job-creation callers."""
    token = secrets.token_urlsafe(32)
    return token, token_sha256(token)


def grant_alignment_access(
    job_id: str,
    provenance: dict[str, Any] | None,
    response: Response,
    request: Request,
) -> dict[str, Any]:
    """No-op compatibility wrapper: per-job capability cookies are retired (Decision D2)."""
    del job_id, response, request
    return dict(provenance) if isinstance(provenance, dict) else {}


def set_alignment_access_cookie(job_id: str, token: str, response: Response, request: Request) -> None:
    """No-op compatibility wrapper: per-job capability cookies are retired (Decision D2)."""
    del job_id, token, response, request


def expire_alignment_access_cookie(job_id: str, response: Response, request: Request) -> None:
    """No-op compatibility wrapper: per-job capability cookies are retired (Decision D2)."""
    del job_id, response, request


def request_is_authorized(request: Request, job_id: str, provenance: object) -> bool:
    """Alignment routes use standard BMS API authentication rather than per-job cookies."""
    del request, job_id, provenance
    return True
