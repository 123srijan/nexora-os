"""Security & RBAC module for PRAVYA SYSTEMS OS.
- RFC 7914 memory-hard scrypt password hashing (random 16-byte salt, constant-time verify)
- Signed HS256 JWT with jti revocation support
- Sliding-window rate limiting
- XSS HTML escaping & safe filename sanitization
- Role-based permission matrix (owner, admin, manager, member)
"""
import base64
from collections import defaultdict, deque
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
from typing import Any

JWT_SECRET = (
    os.environ.get("NEXORA_JWT_SECRET")
    or os.environ.get("PRAVYA_JWT_SECRET")
    or secrets.token_hex(32)
)
ACCESS_TOKEN_TTL_SECONDS = int(
    os.environ.get("NEXORA_TOKEN_TTL")
    or os.environ.get("PRAVYA_TOKEN_TTL")
    or "7200"
)
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": {
        "dashboard:read", "crm:read", "crm:write", "leads:read", "leads:write",
        "projects:read", "projects:write", "automation:read", "automation:write",
        "finance:read", "finance:write", "analytics:read", "marketing:read", "marketing:write",
        "team:read", "team:write", "products:read", "products:write",
        "documents:read", "documents:write", "notifications:read", "support:read", "settings:write",
        "ai:execute", "support:read", "support:write", "audit:read", "support:read", "support:write",
    },
    "admin": {
        "dashboard:read", "crm:read", "crm:write", "leads:read", "leads:write",
        "projects:read", "projects:write", "automation:read", "automation:write",
        "finance:read", "finance:write", "analytics:read", "marketing:read", "marketing:write",
        "team:read", "team:write", "products:read", "products:write",
        "documents:read", "documents:write", "notifications:read", "support:read", "settings:write",
        "ai:execute", "support:read", "support:write", "audit:read", "support:read", "support:write",
    },
    "manager": {
        "dashboard:read", "crm:read", "crm:write", "leads:read", "leads:write",
        "projects:read", "projects:write", "automation:read", "finance:read",
        "analytics:read", "marketing:read", "marketing:write", "team:read",
        "products:read", "documents:read", "documents:write", "notifications:read", "support:read", "ai:execute", "support:read", "support:write",
    },
    "member": {
        "dashboard:read", "crm:read", "leads:read", "leads:write",
        "projects:read", "projects:write", "documents:read", "notifications:read", "support:read",
    },
}


def has_permission(role: str, perm: str) -> bool:
    return perm in ROLE_PERMISSIONS.get(role, set())


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${base64.urlsafe_b64encode(salt).decode()}${base64.urlsafe_b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, n_s, r_s, p_s, salt_b64, dk_b64 = stored_hash.split("$")
        if algo != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode())
        expected = base64.urlsafe_b64decode(dk_b64.encode())
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n_s), r=int(r_s), p=int(p_s), dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def create_access_token(
    user_id: int,
    org_id: int,
    email: str,
    role: str,
    ttl_seconds: int | None = None,
    session_version: int = 1,
) -> tuple[str, str, int]:
    now = int(time.time())
    exp = now + (ttl_seconds if ttl_seconds is not None else ACCESS_TOKEN_TTL_SECONDS)
    jti = secrets.token_hex(16)
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url_encode(json.dumps({
        "sub": str(user_id), "oid": org_id, "email": email, "role": role,
        "sv": int(session_version), "jti": jti, "iat": now, "exp": exp,
    }, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url_encode(hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}", jti, exp


def decode_access_token(token: str) -> dict[str, Any] | None:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = _b64url_encode(hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest())
        if not hmac.compare_digest(sig_b64, expected_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def sanitize_text(val: str | None) -> str:
    if val is None:
        return ""
    return html.escape(val.strip(), quote=True)


def sanitize_filename(name: str) -> str:
    base = os.path.basename(name or "document.bin")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:120] or "document.bin"


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 180, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.time()
        q = self._hits[key]
        while q and q[0] <= now - self.window_seconds:
            q.popleft()
        if len(q) >= self.max_requests:
            return False
        q.append(now)
        return True


# ── RFC 6238 TOTP Two-Factor Authentication (Pure Python stdlib) ─────────────
import struct


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def compute_totp(secret_b32: str, for_time: int | None = None, step: int = 30) -> str:
    pad = "=" * (-len(secret_b32) % 8)
    key = base64.b32decode((secret_b32 + pad).upper().encode("ascii"))
    counter = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def verify_totp(secret_b32: str, code: str, window: int = 1) -> bool:
    clean = re.sub(r"\s+", "", code or "")
    if not clean.isdigit() or len(clean) != 6:
        return False
    now = int(time.time())
    for delta in range(-window, window + 1):
        if hmac.compare_digest(compute_totp(secret_b32, now + delta * 30), clean):
            return True
    return False


# --- NEXORA OS v5.0 Security Extensions ---
ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp",
    ".csv", ".xlsx", ".xls", ".docx", ".doc",
    ".txt", ".md", ".json"
}
BLOCKED_UPLOAD_EXTENSIONS = {
    ".exe", ".sh", ".bat", ".cmd", ".js", ".mjs", ".html", ".htm",
    ".php", ".py", ".rb", ".pl", ".svg", ".dll", ".msi", ".ps1"
}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def generate_recovery_codes(count: int = 8) -> list[str]:
    """Generate human-readable one-time 2FA recovery codes (e.g., XXXX-XXXX)."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    codes: list[str] = []
    for _ in range(count):
        part1 = "".join(secrets.choice(alphabet) for _ in range(4))
        part2 = "".join(secrets.choice(alphabet) for _ in range(4))
        codes.append(f"{part1}-{part2}")
    return codes


def hash_token(raw_value: str) -> str:
    return hashlib.sha256(raw_value.strip().encode("utf-8")).hexdigest()


def generate_csrf_token(session_jti: str) -> str:
    secret = os.environ.get("PRAVYA_JWT_SECRET") or os.environ.get("NEXORA_JWT_SECRET") or JWT_SECRET
    return hmac.new(secret.encode("utf-8"), f"csrf:{session_jti}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def validate_file_upload(filename: str, content_bytes: bytes) -> tuple[bool, str]:
    """Validate uploaded filename extension and size against strict allowlist."""
    if not filename or "." not in filename:
        return False, "File must include a valid extension."
    ext = "." + filename.rsplit(".", 1)[-1].lower()
    if ext in BLOCKED_UPLOAD_EXTENSIONS or ext not in ALLOWED_UPLOAD_EXTENSIONS:
        return False, f"File type '{ext}' is not permitted. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}"
    if len(content_bytes) == 0:
        return False, "Empty files cannot be uploaded."
    if len(content_bytes) > MAX_UPLOAD_BYTES:
        return False, f"File exceeds maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
    return True, "ok"


# --- NEXORA OS v6.0 Extended RBAC Roles (Employee & Viewer) ---
ROLE_PERMISSIONS.setdefault("employee", {
    "dashboard:read", "crm:read", "leads:read", "leads:write",
    "projects:read", "projects:write", "support:read", "support:write",
    "documents:read", "documents:write", "notifications:read", "ai:execute"
})
ROLE_PERMISSIONS.setdefault("viewer", {
    "dashboard:read", "crm:read", "leads:read", "projects:read",
    "support:read", "documents:read", "notifications:read", "analytics:read"
})
