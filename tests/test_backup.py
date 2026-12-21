"""Tests for consistent, checksummed database + media backups."""
import importlib.util
import os
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("backup_tools", ROOT / "backup_tools.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def main():
    with tempfile.TemporaryDirectory(prefix="syndicate-backup-test-") as tmp:
        root = Path(tmp)
        db = root / "messenger.db"
        conn = sqlite3.connect(db)
        conn.executescript("CREATE TABLE messages(id INTEGER PRIMARY KEY, text TEXT); INSERT INTO messages(text) VALUES ('hello');")
        conn.close()
        media, avatars, data = root / "media", root / "avatars", root / "data"
        media.mkdir(); avatars.mkdir(); data.mkdir()
        (media / "pic.bin").write_bytes(b"image bytes")
        (avatars / "user-1.jpg").write_bytes(b"avatar bytes")
        (data / ".secret").write_text("secret-key", encoding="utf-8")
        out = root / "backups"
        first = backup.create_backup(db, out, avatars, media, data / ".secret", retain=14,
                                     now=datetime(2026, 12, 21, tzinfo=timezone.utc))
        manifest = backup.verify_backup(first)
        assert manifest["database_integrity"] == "ok"
        assert "media/pic.bin" in {x["path"] for x in manifest["files"]}
        assert "avatars/user-1.jpg" in {x["path"] for x in manifest["files"]}
        assert "runtime.secret" in {x["path"] for x in manifest["files"]}
        assert zipfile.is_zipfile(first)
        assert first.with_suffix(".zip.sha256").exists()
        # Corrupted archive must fail validation.
        damaged = out / "damaged.zip"
        damaged.write_bytes(first.read_bytes()[:-8])
        try:
            backup.verify_backup(damaged)
            raise AssertionError("truncated archive unexpectedly verified")
        except (zipfile.BadZipFile, ValueError):
            pass
        print("BACKUP TESTS PASSED: integrity, assets, secret, checksum, corruption")


if __name__ == "__main__":
    main()
