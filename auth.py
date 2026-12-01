"""Dashboard login: password hashing, sessions and sign-in throttling.

Passwords are hashed with PBKDF2-HMAC-SHA256 (stdlib `hashlib`), 600,000
iterations, a random 16-byte salt. Older `auth.json` files that hold a single
salted SHA-256 (the format before this module existed) still verify, and are
upgraded to PBKDF2 the next time that password signs in successfully.

Zero dependencies — stdlib only.
"""
import hashlib
import secrets
import threading
import time
from pathlib import Path

import storage

AUTH_FILE = Path(__file__).resolve().parent / "auth.json"

PBKDF2_ITERATIONS = 600_000
SESSION_TTL = 30 * 24 * 3600          # matches the cookie's Max-Age
MAX_FAILURES = 5                      # failed sign-ins allowed per window, per client
FAILURE_WINDOW = 15 * 60


def _pbkdf2(password, salt, iterations):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), iterations).hex()


def make_record(username, password):
    salt = secrets.token_hex(16)
    return {
        "username": username,
        "algo": "pbkdf2_sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt,
        "hash": _pbkdf2(password, salt, PBKDF2_ITERATIONS),
    }


def write_auth(username, password, path=AUTH_FILE):
    storage.write_json(path, make_record(username, password), mode=0o600)


def verify(record, username, password):
    """True if `username`/`password` match `record`. Constant-time compares."""
    if not record or "hash" not in record or "salt" not in record:
        return False
    if record.get("algo") == "pbkdf2_sha256":
        digest = _pbkdf2(password, record["salt"], int(record.get("iterations", PBKDF2_ITERATIONS)))
    else:  # legacy: sha256(salt + password)
        digest = hashlib.sha256((record["salt"] + password).encode("utf-8")).hexdigest()
    user_ok = secrets.compare_digest(username.encode("utf-8"), str(record.get("username", "")).encode("utf-8"))
    pass_ok = secrets.compare_digest(digest, record["hash"])
    return user_ok and pass_ok


def check_login(username, password, path=AUTH_FILE):
    """Verify against auth.json, upgrading a legacy hash on success."""
    record = storage.read_json(path)
    if not verify(record, username, password):
        return False
    if record.get("algo") != "pbkdf2_sha256":
        try:
            write_auth(username, password, path)
        except OSError:
            pass  # still signed in; the upgrade is retried next time
    return True


class Sessions:
    """In-memory session tokens with a server-side expiry."""

    def __init__(self, ttl=SESSION_TTL):
        self.ttl = ttl
        self._tokens = {}
        self._lock = threading.Lock()

    def create(self):
        token = secrets.token_hex(32)
        with self._lock:
            self._tokens[token] = time.time() + self.ttl
        return token

    def valid(self, token):
        if not token:
            return False
        with self._lock:
            expiry = self._tokens.get(token)
            if expiry is None:
                return False
            if expiry < time.time():
                del self._tokens[token]
                return False
            return True

    def revoke(self, token):
        with self._lock:
            self._tokens.pop(token, None)


class Throttle:
    """Refuse sign-in attempts from a client after too many recent failures."""

    def __init__(self, limit=MAX_FAILURES, window=FAILURE_WINDOW):
        self.limit, self.window = limit, window
        self._fails = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        return [t for t in self._fails.get(key, []) if now - t < self.window]

    def blocked(self, key):
        with self._lock:
            return len(self._recent(key, time.time())) >= self.limit

    def fail(self, key):
        now = time.time()
        with self._lock:
            self._fails[key] = self._recent(key, now) + [now]

    def reset(self, key):
        with self._lock:
            self._fails.pop(key, None)
