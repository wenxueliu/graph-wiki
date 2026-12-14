"""Cross-process advisory locks for the deterministic write boundaries.

Atomic replacement protects a single file from being observed half-written;
it does not protect a read-modify-write transaction from losing a concurrent
update. ``index.md``, ``log.md``, ``hot.md``, ``.manifest.json``, and
``job.json`` are all read, modified, and replaced, so two ingests that touch
them at the same time can silently drop one another's work.

The locks here are intentionally narrow:

* :func:`vault_lock` serializes the special-file/manifest transaction. Page
  bodies are not covered; they are ordinary atomic replacements.
* :func:`page_lock` serializes two writers that chose the same canonical page.
  Disjoint pages never contend.
* :func:`job_lock` serializes one Job's state transition.
* :func:`plan_lock` serializes Job planning for one source root, so two
  planners cannot create duplicate Jobs.

They are advisory OS locks (``flock`` on POSIX, ``msvcrt`` on Windows), which
means they disappear automatically when a process dies — no stale-lock
reclaim is needed. Lock files live under the vault's system area
(``_meta/.locks/`` and a Job's own state lock) and carry diagnostic metadata.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import socket
import time
from pathlib import Path

DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_POLL_SECONDS = 0.05
LOCK_TIMEOUT_ENV = "GRAPH_WIKI_LOCK_TIMEOUT_SECONDS"

_BUSY_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    errno.EDEADLK,
    errno.EBUSY,
}


class LockError(OSError):
    """A lock could not be acquired or released."""


class LockTimeout(LockError):
    """Another process held the lock past the configured deadline."""


def _configured_timeout() -> float:
    raw = os.environ.get(LOCK_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    return value if value >= 0 else DEFAULT_TIMEOUT_SECONDS


def _try_lock(fd: int, *, shared: bool = False) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows only
        import msvcrt

        # msvcrt has no shared mode; fall back to exclusive for correctness.
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    fcntl.flock(fd, mode | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows only
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _is_busy(exc: OSError) -> bool:
    if exc.errno in _BUSY_ERRNOS:
        return True
    # Windows reports lock contention as 33/36 rather than a POSIX errno.
    return getattr(exc, "winerror", None) in {33, 36}


class FileLock:
    """An exclusive, cross-process lock on one small lock file."""

    def __init__(
        self,
        path: str | Path,
        *,
        timeout: float | None = None,
        poll: float = DEFAULT_POLL_SECONDS,
        purpose: str = "",
        shared: bool = False,
    ) -> None:
        self.path = Path(path)
        self.timeout = _configured_timeout() if timeout is None else max(0.0, timeout)
        self.poll = max(0.01, poll)
        self.purpose = purpose
        self.shared = shared
        self._fd: int | None = None

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()

    def acquire(self) -> "FileLock":
        if self._fd is not None:
            raise LockError(f"lock is already held: {self.path}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.timeout
        try:
            while True:
                try:
                    _try_lock(fd, shared=self.shared)
                    break
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        continue
                    if not _is_busy(exc):
                        raise
                    if time.monotonic() >= deadline:
                        holder = self._holder()
                        raise LockTimeout(
                            f"timed out after {self.timeout:g}s waiting for {self.path}"
                            + (f" (held by {holder})" if holder else "")
                        ) from exc
                    time.sleep(self.poll)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        if not self.shared:
            self._write_metadata()
        return self

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            _unlock(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None

    def _write_metadata(self) -> None:
        """Record who holds the lock; metadata is never used for exclusion."""
        assert self._fd is not None
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "purpose": self.purpose,
                "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
            ensure_ascii=False,
        )
        try:
            os.ftruncate(self._fd, 0)
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, (payload + "\n").encode("utf-8"))
        except OSError:
            # Diagnostics must never fail the transaction that owns the lock.
            pass

    def _holder(self) -> str:
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
            value = json.loads(raw)
        except (OSError, ValueError):
            return ""
        if not isinstance(value, dict):
            return ""
        pid = value.get("pid")
        host = value.get("host")
        purpose = value.get("purpose")
        parts = [part for part in (f"pid={pid}" if pid else "", host, purpose) if part]
        return ", ".join(str(part) for part in parts)


def vault_lock(
    vault: str | Path,
    *,
    scope: str = "write",
    timeout: float | None = None,
    purpose: str = "",
    shared: bool = False,
) -> FileLock:
    """Lock one vault-wide write domain.

    The default ``write`` scope is the single-writer lock for the special files
    and the permanent manifest. Page writers take the same lock in shared mode:
    disjoint pages still run concurrently, while finalize/delete/log-append
    cannot observe or interrupt a half-finished page transaction. Separate
    scopes exist only if a future writer can prove it never touches those files.
    """
    root = Path(vault).expanduser().resolve()
    return FileLock(
        root / "_meta" / ".locks" / f"{scope}.lock",
        timeout=timeout,
        purpose=purpose,
        shared=shared,
    )


def page_lock(
    vault: str | Path,
    relative_path: str,
    *,
    timeout: float | None = None,
    purpose: str = "",
) -> FileLock:
    """Lock one canonical page path; different pages use different files."""
    root = Path(vault).expanduser().resolve()
    normalised = os.path.normcase(str(Path(relative_path).as_posix()))
    digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:24]
    return FileLock(
        root / "_meta" / ".locks" / "pages" / f"{digest}.lock",
        timeout=timeout,
        purpose=purpose or relative_path,
    )


def job_lock(
    job_dir: str | Path,
    *,
    timeout: float | None = None,
    purpose: str = "",
) -> FileLock:
    """Lock one Job's ``job.json`` read-modify-write transaction."""
    return FileLock(
        Path(job_dir).expanduser().resolve() / ".job-state.lock",
        timeout=timeout,
        purpose=purpose,
    )


def plan_lock(
    vault: str | Path,
    source_root: str | Path,
    *,
    timeout: float | None = None,
    purpose: str = "",
) -> FileLock:
    """Lock Job planning for one canonical source root within one vault."""
    root = Path(vault).expanduser().resolve()
    canonical = str(Path(source_root).expanduser().resolve())
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return FileLock(
        root / "_meta" / ".locks" / "plans" / f"{digest}.lock",
        timeout=timeout,
        purpose=purpose or canonical,
    )
