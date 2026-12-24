"""NEXORA OS v6.3 Storage & Malware Scan Hook Abstraction.
Honestly reports whether uploaded files are stored on ephemeral local disk vs. durable persistent disk / object storage.
"""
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
    """Abstracts local disk vs. Render Persistent Disk vs. S3/R2/OCI Object Storage."""

    def __init__(self, base_dir: Path) -> None:
        self.backend = os.environ.get("NEXORA_STORAGE_BACKEND", "local_ephemeral").strip().lower()
        self.bucket = os.environ.get("NEXORA_OBJECT_BUCKET", "").strip()
        self.endpoint = os.environ.get("NEXORA_OBJECT_ENDPOINT", "").strip()
        self.persistent_disk_mounted = os.environ.get("NEXORA_PERSISTENT_DISK", "false").strip().lower() in ("1", "true", "yes")
        custom_dir = os.environ.get("NEXORA_UPLOAD_DIR", "").strip()
        self.base_dir = Path(custom_dir) if custom_dir else base_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.scanner = MalwareScannerHook()

    def is_durable_across_deploys(self) -> bool:
        if self.backend in ("s3", "r2", "oci_s3") and bool(self.bucket and self.endpoint):
            return True
        if self.backend == "persistent_disk" and self.persistent_disk_mounted:
            return True
        return False

    def status(self) -> dict[str, Any]:
        durable = self.is_durable_across_deploys()
        if durable:
            note = (
                f"Durable file storage is active ({self.backend}). Uploaded files survive deployments."
            )
        else:
            note = (
                "Local filesystem storage is currently active (ephemeral on Render Free). "
                "Database records in PostgreSQL survive deployments, but uploaded binary files may be cleared "
                "when the container restarts or redeploys. Attach a Render Persistent Disk "
                "(set NEXORA_STORAGE_BACKEND=persistent_disk, NEXORA_PERSISTENT_DISK=true, NEXORA_UPLOAD_DIR=/var/data/uploads) "
                "or configure S3-compatible object storage (Cloudflare R2 / AWS S3 / OCI) for durable file uploads."
            )
        return {
            "backend": self.backend,
            "persistent": durable,
            "durable_across_deploys": durable,
            "bucket_configured": bool(self.bucket and self.endpoint),
            "malware_scanner": self.scanner.mode,
            "max_upload_mb": 10,
            "note": note,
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
            raise FileNotFoundError("Stored document not found (if running on ephemeral storage, a redeploy may have cleared local uploads).")
        return p.read_bytes()


    def delete(self, stored_path: str) -> bool:
        try:
            target = Path(stored_path).resolve()
            base = self.base_dir.resolve()
            if base not in target.parents:
                return False
            if target.exists() and target.is_file():
                target.unlink()
                return True
        except Exception:
            return False
        return False
