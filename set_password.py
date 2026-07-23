"""Set or change the dashboard login. Run:  python3 set_password.py"""
import getpass
import hashlib
import json
import secrets
from pathlib import Path

AUTH_FILE = Path(__file__).resolve().parent / "auth.json"


def write_auth(username, password):
    salt = secrets.token_hex(16)
    AUTH_FILE.write_text(json.dumps({
        "username": username,
        "salt": salt,
        "hash": hashlib.sha256((salt + password).encode()).hexdigest(),
    }, indent=1))
    AUTH_FILE.chmod(0o600)


if __name__ == "__main__":
    user = input("Username: ").strip()
    pw = getpass.getpass("New password: ")
    if pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    write_auth(user, pw)
    print(f"Saved to {AUTH_FILE}. Restart the server (or wait — sessions stay valid until restart).")
