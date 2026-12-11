"""Optional copy of the job history in a Cloudflare R2 bucket (S3 API).

On Cloudflare Containers the disk is wiped every time the container sleeps, so ``var/jobs`` alone
would lose the job history, result files and saved inputs ("rerun live" needs them). When the four
HUB_R2_* variables are set, every saved job folder is uploaded to R2 and the whole history is
downloaded again at start-up. When they are not set (local use) nothing here does anything.

Layer: beside settings; used only by jobs.py. boto3 is imported only when R2 is configured, so local
installs don't need it (it is in requirements-cloudflare.txt).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from .settings import env

log = logging.getLogger("erecruit_hub.storage")

PREFIX = "jobs/"
# Temp files written while job.json is replaced; never uploaded.
_SKIP_SUFFIXES = (".tmp",)


class JobStore:
    """Mirror of ``jobs_dir`` in R2: ``<jobs_dir>/<id>/<file>`` <-> ``jobs/<id>/<file>``."""

    def __init__(self, client, bucket: str) -> None:
        self.client = client
        self.bucket = bucket
        # Size + mtime of each file already uploaded, so a re-save only sends what changed
        # (the input file is uploaded once, not on every status save).
        self._sent: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def sync_dir(self, job_dir: Path) -> None:
        """Upload new or changed files of one job folder. Errors are logged, never raised."""
        for f in sorted(job_dir.iterdir()):
            if not f.is_file() or f.name.endswith(_SKIP_SUFFIXES):
                continue
            key = f"{PREFIX}{job_dir.name}/{f.name}"
            try:
                st = f.stat()
                stamp = (st.st_size, st.st_mtime_ns)
                with self._lock:
                    if self._sent.get(key) == stamp:
                        continue
                self.client.upload_file(str(f), self.bucket, key)
                with self._lock:
                    self._sent[key] = stamp
            except Exception as e:  # noqa: BLE001 - a storage hiccup must not fail the job
                log.warning("R2 upload of %s failed: %s", key, e)

    def restore(self, jobs_dir: Path) -> int:
        """Download every job file from R2 into ``jobs_dir`` (files already there are kept). Returns count."""
        n = 0
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=PREFIX):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                rel = key[len(PREFIX):]
                parts = rel.split("/")
                # Only <id>/<file>; anything else (or a name with path tricks) is ignored.
                if len(parts) != 2 or not all(parts) or any(p in (".", "..") for p in parts):
                    continue
                dest = jobs_dir / parts[0] / parts[1]
                if dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                self.client.download_file(self.bucket, key, str(dest))
                st = dest.stat()
                with self._lock:
                    self._sent[key] = (st.st_size, st.st_mtime_ns)
                n += 1
        return n


def r2_configured() -> bool:
    return all(env(k) for k in ("HUB_R2_ENDPOINT", "HUB_R2_BUCKET",
                                "HUB_R2_ACCESS_KEY_ID", "HUB_R2_SECRET_ACCESS_KEY"))


def job_store() -> JobStore | None:
    """A JobStore when HUB_R2_* is set, else None (local mode)."""
    if not r2_configured():
        return None
    import boto3  # only needed in the cloud image

    client = boto3.client(
        "s3",
        endpoint_url=env("HUB_R2_ENDPOINT"),          # https://<account id>.r2.cloudflarestorage.com
        aws_access_key_id=env("HUB_R2_ACCESS_KEY_ID"),
        aws_secret_access_key=env("HUB_R2_SECRET_ACCESS_KEY"),
        region_name="auto",
    )
    return JobStore(client, env("HUB_R2_BUCKET"))
