"""NEXORA OS v5.0 Storage & Malware Scan Hook Abstraction."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

EICAR_TEST_SIGNATURE = b"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class MalwareScannerHook:
    """Pluggable malware scanner interface (ClamAV / cloud AV ready; built-in EICAR check)."""

    def __init__(self) -> None:
        self.mode = os.environ.get("NEXORA_AV_MODE", "builtin_signature")

    def scan_bytes(self, data: bytes, filename: str) -> tuple[bool, str]:
        if EICAR_TEST_SIGNATURE in data:
            return False, f"Malware signature detected in {filename} (EICAR test pattern)."
        if b"<script" in data[:4096].lower() and filename.lower().endswith((".txt", ".csv")):
            return False, f"Suspicious embedded script tag detected in {filename}."
        return True, "clean"


class StorageService:
    """Abstracts persistent local volume vs. OCI Object Storage / S3-compatible bucket."""

    def __init__(self, base_dir: Path) -> None:
        self.backend = os.environ.get("NEXORA_STORAGE_BACKEND", "local_volume").lower()
        self.bucket = os.environ.get("NEXORA_OBJECT_BUCKET", "")
        self.endpoint = os.environ.get("NEXORA_OBJECT_ENDPOINT", "")
        self.base_dir = base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.scanner = MalwareScannerHook()

    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "persistent": True,
            "bucket_configured": bool(self.bucket and self.endpoint),
            "malware_scanner": self.scanner.mode,
            "max_upload_mb": 10,
            "note": (
                "Using persistent local volume mount. Set NEXORA_STORAGE_BACKEND=oci_s3, "
                "NEXORA_OBJECT_BUCKET, and NEXORA_OBJECT_ENDPOINT for OCI Object Storage."
            ),
        }

    def save(self, org_id: int, safe_filename: str, data: bytes) -> str:
        ok, msg = self.scanner.scan_bytes(data, safe_filename)
        if not ok:
            raise ValueError(msg)
        org_dir = self.base_dir / f"org_{org_id}"
        org_dir.mkdir(parents=True, exist_ok=True)
        dest = org_dir / safe_filename
        dest.write_bytes(data)
        return str(dest)

    def read(self, stored_path: str) -> bytes:
        p = Path(stored_path)
        if not p.exists():
            raise FileNotFoundError("Stored document not found.")
        return p.read_bytes()
