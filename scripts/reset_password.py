"""Safe local password reset script for ExpirySense AI.
Run directly via CLI with getpass to ensure password is not logged or exposed.
Usage:
    .venv\\Scripts\\python.exe scripts/reset_password.py
    .venv\\Scripts\\python.exe scripts/reset_password.py --email user@example.com --password "NewSecret1!"
"""
import argparse
import getpass
import sys
import os

sys.path.insert(0, os.path.abspath("."))

from backend.database import SessionLocal
from backend.models import User, ActivityLog
from backend.security import hash_password, validate_password, revoke_all_sessions

def main():
    parser = argparse.ArgumentParser(description="Safely reset an ExpirySense AI account password.")
    parser.add_argument("--email", help="Account email address")
    parser.add_argument("--password", help="New password (optional; if omitted, you will be prompted securely)")
    args = parser.parse_args()

    email = (args.email or input("Account email to reset: ")).strip().lower()
    if not email:
        print("Error: Email cannot be empty.")
        sys.exit(1)

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        if not user:
            print(f"Error: No account found with email '{email}'.")
            sys.exit(1)

        print(f"Found account: ID={user.id}, Name='{user.full_name}', Email='{user.email}'")

        if args.password:
            new_pw = args.password
        else:
            new_pw = getpass.getpass("Enter new password (min 8 chars, 1 uppercase or number): ")
            confirm_pw = getpass.getpass("Confirm new password: ")
            if new_pw != confirm_pw:
                print("Error: Passwords do not match.")
                sys.exit(1)

        problems = validate_password(new_pw)
        if problems:
            print("Password validation failed:")
            for p in problems:
                print(f" - {p}")
            sys.exit(1)

        # Hash with Argon2id and save
        user.password_hash = hash_password(new_pw)
        revoke_all_sessions(db, user.id)
        db.add(ActivityLog(
            user_id=user.id,
            action="password_reset_cli",
            entity_type="user",
            entity_id=str(user.id),
            detail="Password safely reset via CLI script"
        ))
        db.commit()
        print(f"Success! Password for '{user.email}' has been safely updated.")
        print("All previous sessions have been revoked. You can now log in.")
    finally:
        db.close()

if __name__ == "__main__":
    main()
