"""Consistent, verifiable SQLite + media snapshots for Syndicate."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _add_tree(root: Path, folder: Path, archive: zipfile.ZipFile, label: str, files: list) -> None:
    if not folder.is_dir():
        return
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            rel = f"{label}/{path.relative_to(folder).as_posix()}"
            archive.write(path, rel)
            files.append({"path": rel, "size": path.stat().st_size, "sha256": _sha256(path)})


def verify_backup(path: str | os.PathLike) -> dict:
    """Validate archive structure, SHA-256 hashes, and SQLite integrity."""
    archive_path = Path(path)
    with zipfile.ZipFile(archive_path, "r") as archive:
        bad_member = archive.testzip()
        if bad_member:
            raise ValueError(f"Повреждён файл в архиве: {bad_member}")
        manifest = json.loads(archive.read("manifest.json"))
        seen = set(archive.namelist())
        for item in manifest.get("files", []):
            name = item["path"]
            if name not in seen:
                raise ValueError(f"В архиве отсутствует файл: {name}")
            digest = hashlib.sha256()
            size = 0
            with archive.open(name) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                    size += len(block)
            if size != item["size"] or digest.hexdigest() != item["sha256"]:
                raise ValueError(f"Не совпала контрольная сумма: {name}")
        db_bytes = archive.read("database.sqlite3")
    with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tmp:
        tmp.write(db_bytes)
        tmp.flush()
        conn = sqlite3.connect(tmp.name)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise ValueError(f"SQLite integrity_check: {result}")
            manifest["database_integrity"] = result
        finally:
            conn.close()
    return manifest


def create_backup(
    db_path: str | os.PathLike,
    output_dir: str | os.PathLike,
    avatar_dir: Optional[str | os.PathLike] = None,
    media_dir: Optional[str | os.PathLike] = None,
    secret_path: Optional[str | os.PathLike] = None,
    retain: int = 14,
    now: Optional[datetime] = None,
) -> Path:
    """Write one online-consistent, checksummed snapshot and rotate old archives.

    The SQLite backup API takes a transactionally consistent snapshot while the
    live app continues handling requests. The final archive is published atomically
    only after integrity and checksums have been verified.
    """
    source = Path(db_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"База данных не найдена: {source}")
    destination = Path(output_dir).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    moment = now or datetime.now(timezone.utc)
    stamp = moment.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    final_path = destination / f"messenger-{stamp}.zip"
    if final_path.exists():
        raise FileExistsError(final_path)

    with tempfile.TemporaryDirectory(prefix=".backup-tmp-", dir=destination) as temp_name:
        staging = Path(temp_name)
        snapshot_db = staging / "database.sqlite3"
        live = sqlite3.connect(str(source), timeout=30)
        target = sqlite3.connect(str(snapshot_db))
        try:
            live.backup(target, pages=256, sleep=0.05)
            integrity = target.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ValueError(f"SQLite integrity_check: {integrity}")
        finally:
            target.close()
            live.close()

        files = [{"path": "database.sqlite3", "size": snapshot_db.stat().st_size,
                  "sha256": _sha256(snapshot_db)}]
        staged_assets = []
        for label, source_dir in (("avatars", avatar_dir), ("media", media_dir)):
            if source_dir and Path(source_dir).is_dir():
                copied = staging / label
                shutil.copytree(source_dir, copied, symlinks=False)
                staged_assets.append((label, copied))
        if secret_path and Path(secret_path).is_file():
            secret_copy = staging / "runtime.secret"
            shutil.copy2(secret_path, secret_copy)
            os.chmod(secret_copy, 0o600)
            files.append({"path": "runtime.secret", "size": secret_copy.stat().st_size,
                          "sha256": _sha256(secret_copy)})

        manifest = {
            "format": "syndicate-backup-v1",
            "created_at": moment.astimezone(timezone.utc).isoformat(),
            "source_database": source.name,
            "database_integrity": integrity,
            "files": files,
            "notes": "Keep a copy outside the hosting volume for disaster recovery.",
        }
        archive_tmp = staging / "backup.zip"
        with zipfile.ZipFile(archive_tmp, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            archive.write(snapshot_db, "database.sqlite3")
            for label, copied in staged_assets:
                for path in sorted(copied.rglob("*")):
                    if path.is_file():
                        rel = f"{label}/{path.relative_to(copied).as_posix()}"
                        archive.write(path, rel)
                        files.append({"path": rel, "size": path.stat().st_size,
                                      "sha256": _sha256(path)})
            if secret_path and Path(secret_path).is_file():
                archive.write(staging / "runtime.secret", "runtime.secret")
            manifest["files"] = files
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False,
                                                          indent=2).encode("utf-8"))

        verify_backup(archive_tmp)
        os.replace(archive_tmp, final_path)
        os.chmod(final_path, 0o600)
        checksum_tmp = staging / "backup.sha256"
        checksum_tmp.write_text(f"{_sha256(final_path)}  {final_path.name}\n", encoding="ascii")
        os.replace(checksum_tmp, final_path.with_suffix(".zip.sha256"))
        os.chmod(final_path.with_suffix(".zip.sha256"), 0o600)

    archives = sorted(destination.glob("messenger-????????-??????.zip"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    for old in archives[max(1, int(retain)):]:
        old.unlink(missing_ok=True)
        old.with_suffix(".zip.sha256").unlink(missing_ok=True)
    return final_path
