"""Cross-process exclusive Whisper task lock and SQLite job state store (S2 Pre-Gate A4).

Provides:
1. ``WhisperProcessLock``: OS kernel file byte-range lock (``msvcrt.locking`` on Windows,
   ``fcntl.flock`` on POSIX) ensuring at most ONE Whisper video-processing task executes
   machine-wide across independent Python processes at any time. Kernel handle locks are
   automatically released by the OS if a worker process crashes or is killed.
2. ``SqliteJobRegistry``: WAL-mode SQLite task registry (``data/jobs_state.sqlite3``) that
   atomically records ``pending``, ``processing``, ``completed``, ``failed``, and ``blocked``
   job states, non-destructively imports legacy ``data/s1_jobs_index.json`` entries, and
   recovers orphaned ``processing`` jobs from dead PIDs without touching user source videos.
"""

from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .paths import is_reparse_point

VALID_JOB_STATES: frozenset[str] = frozenset(
    {"pending", "processing", "completed", "failed", "blocked"}
)


class TaskLockTimeoutError(TimeoutError):
    """Raised when another OS process holds the Whisper pipeline lock past timeout."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_pid_alive(pid: int | None) -> bool:
    """Return True if an OS process with ``pid`` currently exists and has not terminated."""
    if pid is None or pid <= 0:
        return False
    if pid == os.getpid():
        return True

    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # ERROR_ACCESS_DENIED (5) means the process exists under another security context
            err = ctypes.GetLastError()
            return err == 5
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            if not ok:
                return True
            return int(exit_code.value) == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class WhisperProcessLock:
    """Cross-process exclusive lock backed by an OS file lock on ``data/whisper_task.lock``."""

    def __init__(
        self,
        lock_file: Path,
        *,
        timeout_s: float = 300.0,
        poll_interval_s: float = 0.05,
    ) -> None:
        self.lock_file = Path(lock_file)
        self.timeout_s = max(0.0, float(timeout_s))
        self.poll_interval_s = max(0.01, float(poll_interval_s))
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        if self.lock_file.exists() and is_reparse_point(self.lock_file):
            raise RuntimeError(f"Lock file cannot be a symlink or reparse point: {self.lock_file}")

        fd = os.open(str(self.lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        # Ensure at least 64 bytes exist so byte-range lock on byte 0 is always well-defined
        try:
            if os.fstat(fd).st_size < 64:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b" " * 64)
        except OSError:
            os.close(fd)
            raise

        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                self._write_owner_diagnostics()
                return
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise TaskLockTimeoutError(
                        f"Timed out after {self.timeout_s:.2f}s waiting for cross-process Whisper lock: {self.lock_file}"
                    ) from None
                time.sleep(self.poll_interval_s)

    def _write_owner_diagnostics(self) -> None:
        """Write advisory owner PID/timestamp at offset 1 (outside locked byte 0)."""
        if self._fd is None:
            return
        try:
            info = json.dumps({"pid": os.getpid(), "acquired_at": _utc_now_iso()}).encode("utf-8")
            padded = (info[:120] + b"\n").ljust(128, b" ")
            os.lseek(self._fd, 1, os.SEEK_SET)
            os.write(self._fd, padded)
        except OSError:
            pass

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> WhisperProcessLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


class SqliteJobRegistry:
    """Concurrency-safe SQLite task index with automatic legacy S1 JSON import & crash recovery."""

    def __init__(
        self,
        db_path: Path,
        *,
        legacy_json_path: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if legacy_json_path is not None:
            self.legacy_json_path = Path(legacy_json_path)
        elif self.db_path.suffix.lower() == ".json":
            # Backward-compatible mode when S1 tests pass '.../s1_jobs_index.json' directly!
            self.legacy_json_path = self.db_path
            self.db_path = self.db_path.with_name("jobs_state.sqlite3")
        else:
            self.legacy_json_path = self.db_path.with_name("s1_jobs_index.json")

        self._init_db()
        self._import_legacy_json_once()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists() and is_reparse_point(self.db_path):
            raise RuntimeError(f"SQLite job registry cannot be a reparse point: {self.db_path}")
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    dedup_key TEXT,
                    media_sha256 TEXT,
                    external_subtitle_sha256 TEXT,
                    bundle_dir TEXT NOT NULL,
                    quality_status TEXT,
                    error_code TEXT,
                    owner_pid INTEGER,
                    schema_version INTEGER DEFAULT 2,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_dedup_key ON jobs(dedup_key);")

    def _import_legacy_json_once(self) -> None:
        """Import historical jobs from ``s1_jobs_index.json`` without modifying or deleting it."""
        if not self.legacy_json_path.is_file():
            return
        try:
            raw = json.loads(self.legacy_json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        jobs_map = raw.get("jobs")
        if not isinstance(jobs_map, dict) or not jobs_map:
            return

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                for jid, rec in jobs_map.items():
                    if not isinstance(rec, dict):
                        continue
                    status = str(rec.get("status") or "failed")
                    if status not in VALID_JOB_STATES:
                        status = "failed"
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO jobs (
                            job_id, status, dedup_key, media_sha256, external_subtitle_sha256,
                            bundle_dir, quality_status, error_code, owner_pid, schema_version,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(rec.get("job_id") or jid),
                            status,
                            rec.get("dedup_key"),
                            rec.get("media_sha256"),
                            None,
                            str(rec.get("bundle_dir") or ""),
                            rec.get("quality_status"),
                            rec.get("error_code"),
                            None,
                            1,
                            str(rec.get("created_at") or _utc_now_iso()),
                            str(rec.get("updated_at") or _utc_now_iso()),
                        ),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def record_state(
        self,
        job_id: str,
        *,
        status: str,
        dedup_key: str | None,
        bundle_dir: Path,
        media_sha256: str | None = None,
        external_subtitle_sha256: str | None = None,
        quality_status: str | None = None,
        error_code: str | None = None,
        owner_pid: int | None = None,
        schema_version: int = 2,
    ) -> None:
        if status not in VALID_JOB_STATES:
            raise ValueError(f"Invalid job status: {status!r}")
        now = _utc_now_iso()
        eff_pid = os.getpid() if owner_pid is None else owner_pid

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                row = conn.execute("SELECT created_at FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                created_at = str(row["created_at"]) if row else now
                conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, status, dedup_key, media_sha256, external_subtitle_sha256,
                        bundle_dir, quality_status, error_code, owner_pid, schema_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id) DO UPDATE SET
                        status = excluded.status,
                        dedup_key = excluded.dedup_key,
                        media_sha256 = COALESCE(excluded.media_sha256, jobs.media_sha256),
                        external_subtitle_sha256 = COALESCE(excluded.external_subtitle_sha256, jobs.external_subtitle_sha256),
                        bundle_dir = excluded.bundle_dir,
                        quality_status = excluded.quality_status,
                        error_code = excluded.error_code,
                        owner_pid = excluded.owner_pid,
                        schema_version = excluded.schema_version,
                        updated_at = excluded.updated_at
                    """,
                    (
                        job_id,
                        status,
                        dedup_key,
                        media_sha256,
                        external_subtitle_sha256,
                        str(bundle_dir),
                        quality_status,
                        error_code,
                        eff_pid,
                        schema_version,
                        created_at,
                        now,
                    ),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        self._sync_json_index_snapshot()

    def remove_record(self, job_id: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        self._sync_json_index_snapshot()

    def get_job(self, job_id: str) -> dict[str, object] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list_jobs(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at ASC, job_id ASC").fetchall()
            return [dict(r) for r in rows]

    def recover_interrupted_jobs(self) -> list[str]:
        """Mark stale ``pending``/``processing`` jobs from dead PIDs as ``failed``.

        Must be called while holding ``WhisperProcessLock`` so no active pipeline process
        is mid-transition. Never deletes historical directories or original videos.
        """
        recovered: list[str] = []
        now = _utc_now_iso()
        current_pid = os.getpid()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                rows = conn.execute(
                    "SELECT job_id, owner_pid FROM jobs WHERE status IN ('pending', 'processing')"
                ).fetchall()
                for row in rows:
                    jid = str(row["job_id"])
                    pid = row["owner_pid"]
                    if pid is not None and int(pid) == current_pid:
                        continue
                    if pid is None or not is_pid_alive(int(pid)):
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status = 'failed',
                                error_code = 'InterruptedProcessRecovery',
                                updated_at = ?
                            WHERE job_id = ?
                            """,
                            (now, jid),
                        )
                        recovered.append(jid)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        if recovered:
            self._sync_json_index_snapshot()
        return recovered

    def _sync_json_index_snapshot(self) -> None:
        """Maintain backward-compatible JSON mirror at ``s1_jobs_index.json`` from authoritative SQLite."""
        rows = self.list_jobs()
        jobs_dict: dict[str, dict[str, object]] = {}
        for r in rows:
            jid = str(r["job_id"])
            jobs_dict[jid] = {
                "job_id": jid,
                "status": r["status"],
                "dedup_key": r["dedup_key"],
                "media_sha256": r["media_sha256"],
                "external_subtitle_sha256": r.get("external_subtitle_sha256"),
                "bundle_dir": r["bundle_dir"],
                "quality_status": r["quality_status"],
                "error_code": r["error_code"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        self.legacy_json_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.legacy_json_path.parent / f"._tmp_idx_{uuid.uuid4().hex}.json"
        try:
            tmp.write_text(
                json.dumps({"schema_version": 2, "updated_at": _utc_now_iso(), "jobs": jobs_dict}, ensure_ascii=False, indent=2)
                + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, self.legacy_json_path)
        except OSError:
            pass
        finally:
            tmp.unlink(missing_ok=True)

    def find_reusable_completed_job(
        self,
        dedup_key: str,
        *,
        validator_fn: Callable[[Path], tuple[bool, str]],
    ) -> tuple[str, Path, str] | None:
        """Return ``(job_id, bundle_dir, quality_status)`` ONLY if a prior completed bundle passes validation."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_id, bundle_dir
                FROM jobs
                WHERE dedup_key = ? AND status = 'completed'
                ORDER BY updated_at DESC
                """,
                (dedup_key,),
            ).fetchall()

        for row in rows:
            jid = str(row["job_id"])
            bdir = Path(str(row["bundle_dir"] or ""))
            ok, q_status = validator_fn(bdir)
            if ok:
                return jid, bdir, q_status
        return None
