# -*- coding: utf-8 -*-
"""Restore a backup made by backup.py (note 41).

Usage:  python restore.py backups/backup-YYYYmmdd-HHMMSS.db

Safety rules:
- The backup's SHA-256 is verified against its .json manifest when one
  exists; a mismatch aborts the restore.
- The CURRENT database is first copied to backups/pre-restore-<time>.db
  so a bad restore can itself be undone.
- Stop the application server before restoring a SQLite database.
- PostgreSQL restores replay a .sql dump with psql (must be installed).
"""
import hashlib, json, os, sqlite3, subprocess, sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{os.path.join(BASE_DIR, 'instance', 'database.db')}")
BACKUP_DIR = os.environ.get("BACKUP_DIR", os.path.join(BASE_DIR, "backups"))


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    if len(sys.argv) != 2:
        print("usage: python restore.py <backup-file>")
        return 2
    backup = sys.argv[1]
    if not os.path.exists(backup):
        print(f"ERROR: backup file not found: {backup}")
        return 1
    manifest_path = backup + ".json"
    if os.path.exists(manifest_path):
        manifest = json.load(open(manifest_path, encoding="utf-8"))
        actual = _sha256(backup)
        if actual != manifest.get("sha256"):
            print("ERROR: backup file does not match its manifest SHA-256 — "
                  "refusing to restore a possibly corrupt file.")
            return 1
        print(f"manifest verified ({manifest.get('created_at')}, "
              f"{manifest.get('size')} bytes)")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if DB_URL.startswith("sqlite:///"):
        target = DB_URL[len("sqlite:///"):]
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        if os.path.exists(target):
            safety = os.path.join(BACKUP_DIR, f"pre-restore-{stamp}.db")
            os.makedirs(BACKUP_DIR, exist_ok=True)
            cur = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
            saf = sqlite3.connect(safety)
            with saf:
                cur.backup(saf)
            saf.close()
            cur.close()
            print(f"current database saved to: {safety}")
        src = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        dst = sqlite3.connect(target)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()
        print(f"restored {backup} -> {target}")
        return 0
    if DB_URL.startswith("postgresql"):
        import shutil
        if not shutil.which("psql"):
            print("ERROR: psql is not installed on this server.")
            return 1
        with open(backup, "rb") as f:
            r = subprocess.run(["psql", DB_URL], stdin=f)
        print("psql restore finished" if r.returncode == 0
              else "ERROR: psql restore failed")
        return r.returncode
    print("ERROR: unsupported DATABASE_URL scheme")
    return 1


if __name__ == "__main__":
    sys.exit(main())
