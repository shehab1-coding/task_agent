# -*- coding: utf-8 -*-
"""Automatic backup for the Smart Academic Advisor (note 41).

Usage:  python backup.py
Reads DATABASE_URL from the environment (same default as app.py).
- SQLite: consistent copy via the sqlite3 backup API (safe while the
  server is running).
- PostgreSQL: pg_dump (must be installed on the server).

Output goes to BACKUP_DIR (default ./backups) as
backup-YYYYmmdd-HHMMSS.<db|sql> plus a .json manifest (size + SHA-256).
Only the newest BACKUP_KEEP files (default 14) are kept.

Schedule it on the server, e.g. cron:  15 3 * * *  cd /path/to/Advisor-Final && /usr/bin/python3 backup.py
Restore with:  python restore.py backups/backup-YYYYmmdd-HHMMSS.db
"""
import hashlib, json, os, re, sqlite3, subprocess, sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{os.path.join(BASE_DIR, 'instance', 'database.db')}")
# pg_dump cannot parse a SQLAlchemy driver suffix (postgresql+psycopg2://)
# — strip it, whoever supplied the URL (app.py's _take_backup already does
# the same on its side; this keeps the standalone/cron path safe too).
DB_URL = re.sub(r"^([a-zA-Z0-9]+)\+[a-zA-Z0-9_]+://", r"\1://", DB_URL)
BACKUP_DIR = os.environ.get("BACKUP_DIR", os.path.join(BASE_DIR, "backups"))
KEEP = int(os.environ.get("BACKUP_KEEP", "14"))


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _prune():
    files = sorted(f for f in os.listdir(BACKUP_DIR)
                   if f.startswith("backup-") and not f.endswith(".json"))
    for old in files[:-KEEP] if KEEP > 0 else files:
        for suffix in ("", ".json"):
            p = os.path.join(BACKUP_DIR, old + suffix)
            if os.path.exists(p):
                os.remove(p)
        print(f"pruned old backup: {old}")


def main():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if DB_URL.startswith("sqlite:///"):
        src_path = DB_URL[len("sqlite:///"):]
        if not os.path.exists(src_path):
            print(f"ERROR: database file not found: {src_path}")
            return 1
        dest = os.path.join(BACKUP_DIR, f"backup-{stamp}.db")
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()
        kind = "sqlite"
    elif DB_URL.startswith("postgresql"):
        dest = os.path.join(BACKUP_DIR, f"backup-{stamp}.sql")
        if not _which("pg_dump"):
            print("ERROR: pg_dump is not installed on this server — "
                  "install postgresql-client to back up PostgreSQL.")
            return 1
        with open(dest, "wb") as f:
            r = subprocess.run(["pg_dump", DB_URL], stdout=f)
        if r.returncode != 0:
            print("ERROR: pg_dump failed")
            return 1
        kind = "postgres"
    else:
        print(f"ERROR: unsupported DATABASE_URL scheme: {DB_URL[:30]}...")
        return 1
    manifest = {"file": os.path.basename(dest), "kind": kind,
                "source": "sqlite-file" if kind == "sqlite" else "postgresql",
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "size": os.path.getsize(dest), "sha256": _sha256(dest)}
    with open(dest + ".json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"backup written: {dest} ({manifest['size']} bytes, "
          f"sha256 {manifest['sha256'][:12]}...)")
    _prune()
    return 0


def _which(cmd):
    import shutil
    return shutil.which(cmd)


if __name__ == "__main__":
    sys.exit(main())
