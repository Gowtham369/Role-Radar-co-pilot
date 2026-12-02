"""Tests for auth.py: hashing, legacy upgrade, sessions and throttling."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

import auth


class Passwords(unittest.TestCase):
    def test_round_trip(self):
        rec = auth.make_record("gowtham", "correct horse battery")
        self.assertEqual(rec["algo"], "pbkdf2_sha256")
        self.assertTrue(auth.verify(rec, "gowtham", "correct horse battery"))
        self.assertFalse(auth.verify(rec, "gowtham", "wrong password"))
        self.assertFalse(auth.verify(rec, "someone", "correct horse battery"))
        self.assertFalse(auth.verify(None, "gowtham", "x"))

    def test_legacy_hash_upgrades_on_sign_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auth.json"
            salt = "abcd"
            path.write_text(json.dumps({
                "username": "g", "salt": salt,
                "hash": hashlib.sha256((salt + "old-password").encode()).hexdigest()}))
            self.assertFalse(auth.check_login("g", "nope", path))
            self.assertTrue(auth.check_login("g", "old-password", path))
            upgraded = json.loads(path.read_text())
            self.assertEqual(upgraded["algo"], "pbkdf2_sha256")
            self.assertTrue(auth.check_login("g", "old-password", path))
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class SessionsAndThrottle(unittest.TestCase):
    def test_sessions_expire_and_revoke(self):
        s = auth.Sessions(ttl=-1)
        self.assertFalse(s.valid(s.create()))
        s = auth.Sessions()
        tok = s.create()
        self.assertTrue(s.valid(tok))
        s.revoke(tok)
        self.assertFalse(s.valid(tok))
        self.assertFalse(s.valid(None))

    def test_throttle(self):
        t = auth.Throttle(limit=2, window=60)
        t.fail("ip")
        self.assertFalse(t.blocked("ip"))
        t.fail("ip")
        self.assertTrue(t.blocked("ip"))
        t.reset("ip")
        self.assertFalse(t.blocked("ip"))


if __name__ == "__main__":
    unittest.main()
