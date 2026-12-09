"""Google Drive API client for durable project document storage.

The application stores only Drive file IDs in PostgreSQL. File contents are
streamed to and from Drive; callers choose a short-lived local file only when
an existing OCR or preview library requires a filesystem path.
"""

from __future__ import annotations

import threading
import hashlib
import os
import time
from pathlib import Path

from django.conf import settings


FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
# Imported documents are initially uploaded through the connected Google Drive
# account and must remain accessible to the later server OAuth client.
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive"
_service = None
_service_lock = threading.Lock()
_file_locks: dict[str, threading.Lock] = {}
_file_locks_guard = threading.Lock()


class GoogleDriveNotConfigured(RuntimeError):
    pass


def _credentials():
    from google.oauth2.credentials import Credentials

    client_id = getattr(settings, "GOOGLE_DRIVE_CLIENT_ID", "")
    client_secret = getattr(settings, "GOOGLE_DRIVE_CLIENT_SECRET", "")
    refresh_token = getattr(settings, "GOOGLE_DRIVE_REFRESH_TOKEN", "")
    if not all((client_id, client_secret, refresh_token)):
        raise GoogleDriveNotConfigured(
            "Google Drive не настроен: задайте GOOGLE_DRIVE_CLIENT_ID, "
            "GOOGLE_DRIVE_CLIENT_SECRET и GOOGLE_DRIVE_REFRESH_TOKEN."
        )
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=[DRIVE_FILE_SCOPE],
    )


def drive_service():
    """Return a lazily-created, process-local Drive API v3 client."""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                from googleapiclient.discovery import build

                _service = build(
                    "drive", "v3", credentials=_credentials(), cache_discovery=False,
                )
    return _service


def project_folder_id() -> str:
    """Return the configured app folder, creating it once when necessary."""
    folder_id = getattr(settings, "GOOGLE_DRIVE_FOLDER_ID", "")
    if folder_id:
        return folder_id

    service = drive_service()
    query = (
        f"mimeType = '{FOLDER_MIME_TYPE}' and trashed = false "
        "and appProperties has { key='nhp_ird' and value='project_documents' }"
    )
    rows = service.files().list(
        q=query, pageSize=10, fields="files(id,name)", spaces="drive",
    ).execute().get("files", [])
    if rows:
        return rows[0]["id"]
    created = service.files().create(
        body={
            "name": "NHP_IRD",
            "mimeType": FOLDER_MIME_TYPE,
            "appProperties": {"nhp_ird": "project_documents"},
        },
        fields="id",
    ).execute()
    return created["id"]


def get_or_create_subfolder(name: str, *, property_value: str) -> str:
    """Find or create a tagged subfolder inside the configured NHP_IRD folder."""
    parent_id = project_folder_id()
    query = (
        f"'{parent_id}' in parents and mimeType = '{FOLDER_MIME_TYPE}' and trashed = false "
        f"and appProperties has {{ key='nhp_ird' and value='{property_value}' }}"
    )
    rows = drive_service().files().list(
        q=query, pageSize=10, fields="files(id,name)", spaces="drive",
    ).execute().get("files", [])
    if rows:
        return rows[0]["id"]
    created = drive_service().files().create(
        body={
            "name": name,
            "mimeType": FOLDER_MIME_TYPE,
            "parents": [parent_id],
            "appProperties": {"nhp_ird": property_value},
        },
        fields="id",
    ).execute()
    return created["id"]


def upload_file(source, filename: str, mime_type: str, *, project_id=None, parent_folder_id=None) -> str:
    """Resumably upload a seekable binary stream and return its Drive file ID."""
    from googleapiclient.http import MediaIoBaseUpload

    source.seek(0)
    source_digest = hashlib.md5(usedforsecurity=False)
    source_size = 0
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        source_size += len(chunk)
        source_digest.update(chunk)
    source.seek(0)
    identity = f"{project_id or 0}:{filename}:{source_digest.hexdigest()}"
    if parent_folder_id:
        identity = f"{parent_folder_id}:{identity}"
    base_record_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    with _file_locks_guard:
        lock = _file_locks.setdefault(f"upload:{base_record_key}", threading.Lock())
    with lock:
        source.seek(0)
        media = MediaIoBaseUpload(source, mimetype=mime_type or "application/octet-stream", chunksize=4 * 1024 * 1024, resumable=True)
        record_key = base_record_key
        for collision_attempt in range(32):
            query = (
                "trashed = false and appProperties has "
                f"{{ key='nhp_ird_record_key' and value='{record_key}' }}"
            )
            existing = drive_service().files().list(
                q=query, pageSize=100, fields="files(id,size,md5Checksum)", spaces="drive",
            ).execute().get("files", [])
            for item in existing:
                if (
                    int(item.get("size", -1)) == source_size
                    and item.get("md5Checksum") == source_digest.hexdigest()
                ):
                    source.seek(0)
                    return item["id"]
            if not existing:
                break
            record_key = hashlib.sha256(
                f"{base_record_key}:{collision_attempt + 1}".encode("utf-8"),
            ).hexdigest()
        else:
            raise RuntimeError("Не удалось подобрать уникальную запись для файла Google Drive.")
        metadata = {"name": filename, "parents": [parent_folder_id or project_folder_id()]}
        properties = {"nhp_ird_record_key": record_key}
        if project_id is not None:
            properties["nhp_ird_project_id"] = str(project_id)
        metadata["appProperties"] = properties
        result = drive_service().files().create(
            body=metadata, media_body=media, fields="id,name,mimeType,size,md5Checksum",
        ).execute()
        return result["id"]


def download_to_path(file_id: str, destination: Path) -> None:
    """Download one Drive object in bounded chunks to a caller-owned temp path."""
    from googleapiclient.http import MediaIoBaseDownload

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = drive_service().files().get_media(fileId=file_id, supportsAllDrives=True)
    with destination.open("wb") as output:
        downloader = MediaIoBaseDownload(output, request, chunksize=4 * 1024 * 1024)
        done = False
        while not done:
            _status, done = downloader.next_chunk()


def materialize_file(file_id: str, filename: str = "") -> Path:
    """Return a local path from a bounded LRU cache for path-based OCR tools."""
    import tempfile

    cache_root = Path(getattr(
        settings, "GOOGLE_DRIVE_CACHE_DIR", str(Path(tempfile.gettempdir()) / "nhp-ird-drive-cache"),
    ))
    cache_root.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix[:16]
    key = hashlib.sha256(file_id.encode("utf-8")).hexdigest()
    path = cache_root / f"{key}{suffix}"
    with _file_locks_guard:
        lock = _file_locks.setdefault(file_id, threading.Lock())
    with lock:
        if not path.is_file():
            staged = cache_root / f".{key}.{threading.get_ident()}.download"
            try:
                download_to_path(file_id, staged)
                os.replace(staged, path)
            finally:
                staged.unlink(missing_ok=True)
        # Keep access-recency useful for cache trimming without changing the
        # source mtime on every request. PDF preview caches use that mtime as
        # their stable version key, so touching it for every page invalidates
        # the previous page renders during a viewer session.
        if time.time() - path.stat().st_mtime >= 60:
            os.utime(path, None)
    trim_cache(keep=path)
    return path


def trim_cache(*, keep: Path | None = None) -> None:
    import tempfile

    cache_root = Path(getattr(
        settings, "GOOGLE_DRIVE_CACHE_DIR", str(Path(tempfile.gettempdir()) / "nhp-ird-drive-cache"),
    ))
    if not cache_root.exists():
        return
    limit = int(getattr(settings, "GOOGLE_DRIVE_CACHE_MAX_BYTES", 64 * 1024 * 1024))
    if limit <= 0:
        return
    files = []
    for path in cache_root.rglob("*"):
        try:
            if path.is_file():
                stat = path.stat()
                files.append((path, stat.st_size, stat.st_mtime))
        except OSError:
            # A concurrent cache trim or renderer may remove a file here.
            continue
    total = sum(size for _path, size, _mtime in files)
    for path, cached_size, _mtime in sorted(files, key=lambda item: item[2]):
        if total <= limit:
            break
        if keep is not None and path == keep:
            continue
        try:
            size = cached_size
            path.unlink(missing_ok=True)
            total -= size
        except OSError:
            continue
    for directory in sorted((p for p in cache_root.rglob("*") if p.is_dir()), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            pass


def remove_cached_file(file_id: str) -> None:
    """Remove this object's ephemeral source copy from the local cache."""
    cache_root = Path(getattr(settings, "GOOGLE_DRIVE_CACHE_DIR", "/tmp/nhp-ird-drive-cache"))
    key = hashlib.sha256(file_id.encode("utf-8")).hexdigest()
    for path in cache_root.glob(f"{key}.*"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def upload_path(path: Path, filename: str, mime_type: str, *, project_id=None, parent_folder_id=None) -> str:
    with Path(path).open("rb") as source:
        return upload_file(
            source, filename, mime_type, project_id=project_id,
            parent_folder_id=parent_folder_id,
        )


def replace_file_content(file_id: str, source, mime_type: str) -> None:
    """Replace the bytes of an existing Drive file while keeping its ID."""
    from googleapiclient.http import MediaIoBaseUpload

    source.seek(0)
    media = MediaIoBaseUpload(source, mimetype=mime_type or "application/octet-stream", resumable=True)
    drive_service().files().update(
        fileId=file_id, media_body=media, supportsAllDrives=True,
    ).execute(num_retries=5)


def persist_path(path: Path, filename: str, mime_type: str, *, project_id=None) -> str:
    """Upload when Drive is enabled; an empty ID denotes legacy local storage."""
    if not getattr(settings, "GOOGLE_DRIVE_ENABLED", False):
        return ""
    return upload_path(path, filename, mime_type, project_id=project_id)


def file_metadata(file_id: str) -> dict:
    return drive_service().files().get(
        fileId=file_id, fields="id,name,mimeType,size,md5Checksum,webViewLink",
        supportsAllDrives=True,
    ).execute()


def trash_file(file_id: str) -> None:
    """Move an individually removed document to Drive Trash."""
    drive_service().files().update(
        fileId=file_id, body={"trashed": True}, supportsAllDrives=True,
    ).execute()


def restore_file(file_id: str) -> None:
    """Restore a file moved to Drive Trash during a rolled-back project delete."""
    drive_service().files().update(
        fileId=file_id, body={"trashed": False}, supportsAllDrives=True,
    ).execute()
