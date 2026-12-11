"""Managed per-user cache. Only this application's named index files are removed."""
import os
import errno
import re
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 3
MAX_BYTES = 10 * 1024**3
MAX_AGE_SECONDS = 30 * 86400
NAME = re.compile(r"(?:index-v2-[0-9a-f]{64}\.sqlite|audit-v1-[0-9a-f]{64}\.json)$")


def cache_root() -> Path:
    custom = os.environ.get("GTFS_VALIDATOR_CACHE_DIR")
    if custom:
        return Path(custom).expanduser().resolve()
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")))
    return base / "GTFS Merge Auditor" / "cache"


def entries() -> list[dict]:
    root = cache_root()
    if not root.exists():
        return []
    result = []
    try:
        for path in root.iterdir():
            try:
                if NAME.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                    info = path.stat()
                    result.append({'name':path.name,'bytes':info.st_size,'last_used':info.st_mtime})
            except OSError:
                continue  # Another instance may have just offloaded this entry.
    except OSError:
        pass
    return result


@contextmanager
def metadata_lock(timeout=10):
    """Serialize short manifest updates across processes; the OS releases on exit.

    The lock file is deliberately never unlinked: removing it while another
    process holds it would create two independent locks for the same manifest.
    """
    root = cache_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root/'source-paths.lock').open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'\0');stream.flush()
        if os.name == 'nt':
            import msvcrt
            def lock():
                stream.seek(0);msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            def unlock():
                stream.seek(0);msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            def lock():fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            def unlock():fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        deadline = time.monotonic() + timeout
        while True:
            try:
                lock();break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError('Another validator instance is updating saved export paths') from exc
                time.sleep(.05)
        try:yield
        finally:unlock()


def prune(active: set[Path], *, remove_all: bool = False, reserve: int = 0) -> dict:
    items = sorted(entries(), key=lambda item: item["last_used"])
    total = sum(item["bytes"] for item in items)
    removed, skipped = [], []
    for item in items:
        path = cache_root() / item["name"]
        if not (remove_all or time.time() - item["last_used"] > MAX_AGE_SECONDS or total + reserve > MAX_BYTES):
            continue
        if path in active:
            skipped.append(item["name"])
            continue
        try:
            path.unlink()
            total -= item["bytes"]
            removed.append(item["name"])
        except OSError:
            skipped.append(item["name"])
    return {"removed": removed, "skipped": skipped, "bytes": total}
