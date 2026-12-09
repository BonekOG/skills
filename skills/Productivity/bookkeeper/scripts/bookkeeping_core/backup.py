"""Encrypted, verifiable backups of the bookkeeping database.

``backup`` takes a consistent SQLite snapshot with the online backup API,
verifies it (integrity, schema, audit hash chain), packs it with a manifest
(and optionally the referenced document files) into a tar archive and
encrypts that archive with the ``openssl`` binary already on macOS:
AES-256-CBC with a PBKDF2-SHA256 derived key and a random salt. The archive
carries SHA-256 digests of every member inside the encrypted manifest, so a
restore detects tampering or corruption. The passphrase comes from an
environment variable or the macOS Keychain and is handed to openssl through
an inherited pipe, never on a command line, in the environment or printed.

``restore`` decrypts into a private temporary directory, checks every digest,
re-runs the integrity, schema and hash-chain checks and only then copies the
database to a target path that must not exist yet.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .db import (
    BookkeepingError,
    audit_chain_issues,
    database_summary,
    validate_schema,
)


CIPHER_ARGS = ("-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-md", "sha256", "-salt")
DEFAULT_PASSPHRASE_ENV = "BOOKKEEPER_BACKUP_PASSPHRASE"
MIN_PASSPHRASE_LENGTH = 16
ARCHIVE_DB_NAME = "bookkeeping.sqlite3"
MANIFEST_NAME = "manifest.json"


def read_passphrase(*, env_name: str | None, keychain_service: str | None) -> str:
    """Return the passphrase from the Keychain or an env var (never logged)."""

    secret = ""
    if keychain_service:
        try:
            completed = subprocess.run(
                ["security", "find-generic-password", "-s", keychain_service, "-w"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise BookkeepingError("keychain_unavailable", 2) from exc
        if completed.returncode != 0:
            raise BookkeepingError("keychain_item_not_found", 2)
        secret = completed.stdout.rstrip("\n")
    else:
        secret = os.environ.get(env_name or DEFAULT_PASSPHRASE_ENV, "")
    if not secret:
        raise BookkeepingError("backup_passphrase_missing", 2)
    if len(secret) < MIN_PASSPHRASE_LENGTH:
        raise BookkeepingError("backup_passphrase_too_short", 2)
    return secret


def _openssl(arguments: list[str], passphrase: str) -> None:
    binary = shutil.which("openssl")
    if binary is None:
        raise BookkeepingError("openssl_not_found", 2)
    # Hand the passphrase over through an inherited pipe: not in argv, not in
    # the environment, not on disk.
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, passphrase.encode("utf-8") + b"\n")
    finally:
        os.close(write_fd)
    try:
        completed = subprocess.run(
            [binary, "enc", *arguments, *CIPHER_ARGS, "-pass", f"fd:{read_fd}"],
            capture_output=True,
            pass_fds=(read_fd,),
            check=False,
        )
    finally:
        os.close(read_fd)
    if completed.returncode != 0:
        raise BookkeepingError("decryption_failed" if "-d" in arguments else "encryption_failed", 3)


def _ro_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_database(path: Path) -> dict[str, Any]:
    connection = sqlite3.connect(_ro_uri(path), uri=True)
    connection.row_factory = sqlite3.Row
    try:
        validate_schema(connection)
        chain = audit_chain_issues(connection)
        if chain:
            raise BookkeepingError("audit_chain_invalid", 3)
        summary = database_summary(connection)
        head = connection.execute(
            "SELECT row_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        summary["audit_head"] = str(head[0]) if head else ""
        return summary
    finally:
        connection.close()


def _private_tempdir() -> Path:
    path = Path(tempfile.mkdtemp(prefix="bookkeeper-backup-"))
    path.chmod(0o700)
    return path


def create_backup(
    database: Path,
    output_dir: Path,
    *,
    passphrase: str,
    include_documents: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Write ``bookkeeping-<UTC>.tar.enc`` plus a non-secret ``.json`` sidecar."""

    if not database.is_file():
        raise BookkeepingError("database_not_found", 2)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"bookkeeping-{stamp}.tar.enc"
    if target.exists():
        raise BookkeepingError("backup_output_exists", 2)
    work = _private_tempdir()
    try:
        snapshot = work / ARCHIVE_DB_NAME
        source = sqlite3.connect(_ro_uri(database), uri=True)
        destination = sqlite3.connect(snapshot)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        summary = _verify_database(snapshot)
        members: dict[str, str] = {ARCHIVE_DB_NAME: _sha256_file(snapshot)}
        documents_missing = 0
        document_files: list[tuple[str, Path]] = []
        if include_documents:
            connection = sqlite3.connect(_ro_uri(snapshot), uri=True)
            try:
                rows = connection.execute(
                    "SELECT id, original_path, sha256 FROM documents ORDER BY id"
                ).fetchall()
            finally:
                connection.close()
            for document_id, original, expected in rows:
                path = Path(str(original))
                name = f"documents/{document_id}-{path.name}"
                try:
                    if not path.is_file() or _sha256_file(path) != str(expected):
                        documents_missing += 1
                        continue
                except OSError:
                    documents_missing += 1
                    continue
                members[name] = str(expected)
                document_files.append((name, path))
        manifest = {
            "format": "bookkeeper-backup-v1",
            "created_at": stamp,
            "members": members,
            "summary": summary,
            "documents_missing": documents_missing,
        }
        plain = work / "backup.tar"
        with tarfile.open(plain, "w") as archive:
            archive.add(snapshot, arcname=ARCHIVE_DB_NAME)
            for name, path in document_files:
                archive.add(path, arcname=name)
            data = json.dumps(manifest, sort_keys=True, indent=2).encode("utf-8")
            info = tarfile.TarInfo(MANIFEST_NAME)
            info.size = len(data)
            info.mtime = int(datetime.now(timezone.utc).timestamp())
            archive.addfile(info, io.BytesIO(data))
        partial = target.with_suffix(".enc.partial")
        _openssl(["-e", "-in", str(plain), "-out", str(partial)], passphrase)
        os.chmod(partial, 0o600)
        os.replace(partial, target)
        sidecar = {
            "format": "bookkeeper-backup-v1",
            "file": target.name,
            "sha256": _sha256_file(target),
            "cipher": "openssl enc " + " ".join(CIPHER_ARGS),
            "created_at": stamp,
            "events": summary["events"],
            "audit_rows": summary["audit_rows"],
        }
        sidecar_path = target.with_name(target.name + ".json")
        sidecar_path.write_text(json.dumps(sidecar, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return {
            "ok": True,
            "status": "written",
            "output": str(target),
            "sha256": sidecar["sha256"],
            "events": summary["events"],
            "audit_rows": summary["audit_rows"],
            "documents_included": len(document_files),
            "documents_missing": documents_missing,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _safe_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = []
    for member in archive.getmembers():
        name = Path(member.name)
        if name.is_absolute() or ".." in name.parts or not member.isfile():
            raise BookkeepingError("backup_archive_unsafe", 3)
        members.append(member)
    return members


def restore_backup(
    backup_file: Path,
    target: Path,
    *,
    passphrase: str,
    documents_dir: Path | None = None,
) -> dict[str, Any]:
    """Decrypt, verify and restore a backup to a new database path."""

    if target.exists():
        raise BookkeepingError("restore_target_exists", 2)
    if not backup_file.is_file():
        raise BookkeepingError("backup_not_found", 2)
    sidecar = backup_file.with_name(backup_file.name + ".json")
    if sidecar.is_file():
        try:
            expected = json.loads(sidecar.read_text(encoding="utf-8")).get("sha256")
        except (OSError, ValueError):
            expected = None
        if expected and expected != _sha256_file(backup_file):
            raise BookkeepingError("backup_checksum_mismatch", 3)
    work = _private_tempdir()
    try:
        plain = work / "backup.tar"
        _openssl(["-d", "-in", str(backup_file), "-out", str(plain)], passphrase)
        extract = work / "x"
        extract.mkdir(mode=0o700)
        try:
            with tarfile.open(plain, "r") as archive:
                members = _safe_members(archive)
                for member in members:
                    destination = extract / member.name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source = archive.extractfile(member)
                    if source is None:
                        raise BookkeepingError("backup_archive_unsafe", 3)
                    with source, destination.open("wb") as handle:
                        shutil.copyfileobj(source, handle)
        except tarfile.TarError as exc:
            raise BookkeepingError("backup_archive_invalid", 3) from exc
        try:
            manifest = json.loads((extract / MANIFEST_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BookkeepingError("backup_manifest_invalid", 3) from exc
        for name, digest in manifest.get("members", {}).items():
            path = extract / name
            if not path.is_file() or _sha256_file(path) != digest:
                raise BookkeepingError("backup_member_mismatch", 3)
        summary = _verify_database(extract / ARCHIVE_DB_NAME)
        if summary.get("audit_head") != manifest.get("summary", {}).get("audit_head"):
            raise BookkeepingError("backup_audit_head_mismatch", 3)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".restoring")
        shutil.copyfile(extract / ARCHIVE_DB_NAME, partial)
        os.chmod(partial, 0o600)
        os.replace(partial, target)
        restored_documents = 0
        if documents_dir is not None:
            for name in manifest.get("members", {}):
                if name.startswith("documents/"):
                    destination = documents_dir / Path(name).name
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(extract / name, destination)
                        restored_documents += 1
        return {
            "ok": True,
            "status": "restored",
            "target": str(target),
            "events": summary["events"],
            "audit_rows": summary["audit_rows"],
            "audit_chain": "ok",
            "documents_restored": restored_documents,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
