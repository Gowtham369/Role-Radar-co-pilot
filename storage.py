"""Small JSON file helpers shared by the server, scraper, applier and agent.

Every data file in Role Radar is a JSON document on local disk. Two things go
wrong with naive `path.write_text(json.dumps(...))`:

- A reader (the dashboard) can catch the file half-written while the scraper
  or the applier is still writing it, and fail to parse it.
- Two request threads doing read-modify-write on the same file (the tracker)
  can drop each other's change.

`write_json` writes to a temp file and renames it into place, which is atomic
on every OS we run on, and `lock_for` hands out one lock per file so callers
can serialise read-modify-write cycles inside one process.

Zero dependencies — stdlib only.
"""
import json
import os
import tempfile
import threading
from pathlib import Path

_locks = {}
_locks_guard = threading.Lock()


def lock_for(path):
    """Process-wide lock for one file path (created on first use)."""
    key = str(Path(path).resolve())
    with _locks_guard:
        if key not in _locks:
            _locks[key] = threading.RLock()
        return _locks[key]


def read_json(path, default=None):
    """Parse a JSON file, or return `default` if it is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def write_json(path, data, mode=None):
    """Atomically replace `path` with `data` as indented JSON.

    `mode` (e.g. 0o600) is applied before the file becomes visible, so a
    secret never exists on disk with looser permissions.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def append_json_list(path, entry, keep=None):
    """Append one item to a JSON list file, optionally keeping only the last `keep`."""
    with lock_for(path):
        items = read_json(path, [])
        if not isinstance(items, list):
            items = []
        items.append(entry)
        if keep:
            items = items[-keep:]
        write_json(path, items)
