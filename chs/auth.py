"""Sign-in and roles for the HTTP service: bearer tokens, each tied to one named person and one role.

CHS_API_TOKENS lists them, comma-separated, as name:role:token, for example
    asha:dispatcher:<random>,ravi:reviewer:<random>,ops:admin:<random>,whatsapp:channel:<random>
Roles and what each may call:
    channel     the WhatsApp integration: /chat
    dispatcher  the ticket queue, approvals and the outbox
    reviewer    Part B work orders and review decisions
    admin       everything, plus ingest, triage runs and metrics
With no tokens set, every protected endpoint refuses (fail closed). The name recorded on an
approval or a review comes from the caller's token, never from the request body.
shortcut: static tokens from the environment. Production signs staff in with SSO (OIDC) and MFA
(SYSTEM_DESIGN.md section 11); only the token check below changes.
"""
import hashlib
import hmac
import os
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ROLES = ("channel", "dispatcher", "reviewer", "admin")
MIN_TOKEN_CHARS = 16


@dataclass(frozen=True)
class User:
    """A signed-in caller.

    Args:
        name: the person or system, as recorded on approvals and reviews.
        role: one of ROLES.
    """
    name: str
    role: str


def users() -> dict[bytes, User]:
    """Read CHS_API_TOKENS.

    Returns:
        sha256 of each token -> its User. Only hashes are kept in memory.
    Raises:
        RuntimeError: an entry is not name:role:token, names an unknown role, or has a short token.
    """
    out = {}
    for entry in filter(None, (e.strip() for e in os.getenv("CHS_API_TOKENS", "").split(","))):
        name, _, rest = entry.partition(":")
        role, _, token = rest.partition(":")
        if not name or role not in ROLES or len(token) < MIN_TOKEN_CHARS:
            raise RuntimeError(f"CHS_API_TOKENS entry {name or '?'!r}: need name:role:token, a role from "
                               f"{list(ROLES)} and a token of at least {MIN_TOKEN_CHARS} characters")
        out[hashlib.sha256(token.encode()).digest()] = User(name, role)
    return out


_bearer = HTTPBearer(auto_error=False)


def require(*roles: str):
    """A FastAPI dependency that lets in admins and the given roles.

    Args:
        roles: the roles, besides admin, allowed to call the endpoint.
    Returns:
        The dependency; it returns the caller's User.
    Raises:
        HTTPException: 401 for a missing or unknown token, 403 for a role that may not call it.
    """
    def check(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> User:
        digest = hashlib.sha256(cred.credentials.encode()).digest() if cred else b""
        # each comparison is constant-time, so timing does not reveal how close a guess was
        user = next((u for d, u in users().items() if hmac.compare_digest(d, digest)), None)
        if user is None:
            raise HTTPException(401, "sign in with: Authorization: Bearer <token>", headers={"WWW-Authenticate": "Bearer"})
        if user.role != "admin" and user.role not in roles:
            raise HTTPException(403, f"the {user.role} role may not do this")
        request.state.user = user  # for the access log
        return user
    return check
