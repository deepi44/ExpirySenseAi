"""Diagnostic: check DB tables and users."""
import sqlite3

conn = sqlite3.connect('expirysense.db')
c = conn.cursor()

print("=== TABLES ===")
c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
tables = [r[0] for r in c.fetchall()]
for t in tables:
    print(t)

print("\n=== USERS ===")
try:
    c.execute("SELECT id, email, full_name, is_active, created_at, password_hash FROM users LIMIT 20")
    rows = c.fetchall()
    for r in rows:
        print(f"id={r[0]}, email={r[1]}, name={r[2]}, active={r[3]}, created={r[4]}, hash_prefix={r[5][:30]}...")
    if not rows:
        print("(no users)")
except Exception as e:
    print(f"Error reading users: {e}")

conn.close()
