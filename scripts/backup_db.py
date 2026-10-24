"""Creates a verified SQLite backup and full SQL dump."""
import sqlite3
import os
import datetime

def main():
    backup_dir = "backups"
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(backup_dir, f"expirysense_backup_{ts}.db")

    src = sqlite3.connect("expirysense.db")
    dst = sqlite3.connect(backup_path)
    with dst:
        src.backup(dst)

    # Verify backup
    cur_src = src.cursor()
    cur_dst = dst.cursor()

    tables = [
        r[0]
        for r in cur_src.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    verified = True
    print(f"=== BACKUP CREATED: {backup_path} ===")
    for t in tables:
        c_src = cur_src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        c_dst = cur_dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        match = (c_src == c_dst)
        if not match:
            verified = False
        print(f"Table {t:22}: src={c_src}, dst={c_dst} [Match: {match}]")

    # Create SQL dump as well
    sql_dump_path = os.path.join(backup_dir, f"expirysense_dump_{ts}.sql")
    with open(sql_dump_path, "w", encoding="utf-8") as f:
        for line in dst.iterdump():
            f.write(f"{line}\n")
    print(f"SQL Dump created: {sql_dump_path} ({os.path.getsize(sql_dump_path)} bytes)")

    src.close()
    dst.close()
    print(f"ALL TABLES VERIFIED: {verified}")

if __name__ == "__main__":
    main()
