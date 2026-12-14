import multiprocessing
import time
from pathlib import Path

import pytest

from graph_wiki.locks import (
    FileLock,
    LockError,
    LockTimeout,
    page_lock,
    vault_lock,
)

CTX = multiprocessing.get_context("fork") if hasattr(multiprocessing, "get_context") else None


def _hold_lock(path: str, ready, release, shared: bool = False) -> None:
    with FileLock(path, timeout=5, shared=shared):
        ready.set()
        release.wait(5)


def test_lock_excludes_a_second_acquirer(tmp_path: Path) -> None:
    if CTX is None or not hasattr(CTX, "Process"):
        pytest.skip("multiprocessing not available")
    path = tmp_path / "test.lock"
    ready = CTX.Event()
    release = CTX.Event()
    process = CTX.Process(target=_hold_lock, args=(str(path), ready, release))
    process.start()
    try:
        assert ready.wait(5)
        with pytest.raises(LockTimeout):
            with FileLock(path, timeout=0.1):
                pass
    finally:
        release.set()
        process.join(5)
    assert process.exitcode == 0


def test_lock_is_released_after_use(tmp_path: Path) -> None:
    path = tmp_path / "test.lock"
    with FileLock(path):
        pass
    with FileLock(path, timeout=0.1):
        pass


def test_double_acquire_in_one_process_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "test.lock"
    lock = FileLock(path)
    lock.acquire()
    try:
        with pytest.raises(LockError):
            lock.acquire()
    finally:
        lock.release()


def test_vault_and_page_locks_are_stable_and_distinct(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault_lock(vault).acquire()
    vault_lock(vault).release()
    left = page_lock(vault, "concepts/left.md")
    right = page_lock(vault, "concepts/right.md")
    assert left.path != right.path
    assert left.path.parent == right.path.parent
    with left:
        with right:
            pass


def test_shared_locks_coexist_and_block_writers(tmp_path: Path) -> None:
    if CTX is None or not hasattr(CTX, "Process"):
        pytest.skip("multiprocessing not available")
    path = tmp_path / "shared.lock"
    ready = CTX.Event()
    release = CTX.Event()
    process = CTX.Process(
        target=_hold_lock, args=(str(path), ready, release, True)
    )
    process.start()
    try:
        assert ready.wait(5)
        # A second reader is allowed while the first holds a shared lock.
        with FileLock(path, timeout=0.5, shared=True):
            pass
        # A writer is not.
        with pytest.raises(LockTimeout):
            with FileLock(path, timeout=0.1):
                pass
    finally:
        release.set()
        process.join(5)
    assert process.exitcode == 0


def test_writer_blocks_readers(tmp_path: Path) -> None:
    if CTX is None or not hasattr(CTX, "Process"):
        pytest.skip("multiprocessing not available")
    path = tmp_path / "exclusive.lock"
    ready = CTX.Event()
    release = CTX.Event()
    process = CTX.Process(target=_hold_lock, args=(str(path), ready, release))
    process.start()
    try:
        assert ready.wait(5)
        with pytest.raises(LockTimeout):
            with FileLock(path, timeout=0.1, shared=True):
                pass
    finally:
        release.set()
        process.join(5)
    assert process.exitcode == 0
