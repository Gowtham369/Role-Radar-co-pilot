"""Set or change the dashboard login. Run:  python3 set_password.py"""
import getpass

import auth

MIN_LENGTH = 10


if __name__ == "__main__":
    user = input("Username: ").strip()
    if not user:
        raise SystemExit("Username can't be empty.")
    pw = getpass.getpass(f"New password (at least {MIN_LENGTH} characters): ")
    if len(pw) < MIN_LENGTH:
        raise SystemExit(f"Password must be at least {MIN_LENGTH} characters.")
    if pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    auth.write_auth(user, pw)
    print(f"Saved to {auth.AUTH_FILE}. Restart the server to sign out existing sessions.")
