"""Single-worker queue for CPU-heavy correspondence OCR."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q

from app.services.correspondence_processing import process_correspondence_source
from app.services.word_documents import is_word_document, remove_word_preview
from migration_portal.models import Correspondence

logger = logging.getLogger(__name__)


def _remove_temporary_source(letter, path: Path | None, media_root: Path) -> None:
    if path is None or path.parent != media_root:
        return
    is_persisted_local_original = (
        not letter.drive_file_id
        and letter.processing_source_filename
        and letter.processing_source_filename == letter.stored_filename
    )
    if is_persisted_local_original:
        return
    if is_word_document(path):
        remove_word_preview(path)
    path.unlink(missing_ok=True)


def run_pending_correspondence_jobs(limit: int = 1) -> int:
    completed = 0
    for _ in range(limit):
        now = datetime.now(timezone.utc)
        token = uuid.uuid4().hex
        with transaction.atomic():
            letter = Correspondence.objects.select_for_update(skip_locked=True).filter(
                Q(status="queued")
                | Q(status="processing", processing_lease_until__lt=now)
                | Q(status="processing", processing_lease_until__isnull=True)
            ).order_by("id").first()
            if letter is None:
                break
            letter.status = "processing"
            letter.processing_token = token
            letter.processing_lease_until = now + timedelta(minutes=10)
            letter.save(update_fields=["status", "processing_token", "processing_lease_until"])

        stop = threading.Event()

        def heartbeat(letter_id=letter.id, ownership=token, stopped=stop):
            try:
                while not stopped.wait(30):
                    close_old_connections()
                    if not Correspondence.objects.filter(
                        pk=letter_id, status="processing", processing_token=ownership,
                    ).update(processing_lease_until=datetime.now(timezone.utc) + timedelta(minutes=10)):
                        break
            except Exception:
                logger.exception("Correspondence heartbeat failed for id=%s", letter.id)
            finally:
                close_old_connections()

        keeper = threading.Thread(target=heartbeat, daemon=True)
        keeper.start()
        source_path = None
        media_root = Path(settings.MEDIA_ROOT).resolve()
        try:
            source_name = letter.processing_source_filename or letter.stored_filename
            candidate = Path(source_name)
            if candidate.is_absolute() or candidate.name != source_name:
                raise ValueError("Недопустимый путь к временному файлу письма.")
            local_path = media_root / candidate
            if local_path.is_file():
                source_path = local_path
            elif letter.drive_file_id:
                from app.services.google_drive import materialize_file
                source_path = materialize_file(
                    letter.drive_file_id, letter.original_filename or letter.stored_filename,
                )
            else:
                raise FileNotFoundError("Файл письма не найден в локальном хранилище или Google Drive.")

            result = process_correspondence_source(
                source_path, letter.original_filename, letter.direction, letter.record_type,
            )
            with transaction.atomic():
                owned = Correspondence.objects.select_for_update().filter(
                    pk=letter.id, status="processing", processing_token=token,
                ).first()
                if owned is None:
                    continue
                for key, value in result["values"].items():
                    setattr(owned, key, value)
                owned.raw_text = result["raw_text"]
                owned.status = result["status"]
                owned.error = result["error"]
                owned.processing_source_filename = ""
                owned.processing_token = ""
                owned.processing_lease_until = None
                owned.save(update_fields=[
                    *result["values"].keys(), "raw_text", "status", "error",
                    "processing_source_filename", "processing_token", "processing_lease_until",
                ])
                from app.services.correspondence_relations import auto_link_explicit_reply
                auto_link_explicit_reply(owned.id)
            _remove_temporary_source(letter, source_path, media_root)
            if letter.drive_file_id:
                from app.services.google_drive import remove_cached_file
                remove_cached_file(letter.drive_file_id)
            completed += 1
        except Exception as exc:
            logger.exception("Correspondence processing failed for id=%s", letter.id)
            Correspondence.objects.filter(
                pk=letter.id, status="processing", processing_token=token,
            ).update(
                status="error", error=str(exc)[:2000], processing_source_filename="",
                processing_token="", processing_lease_until=None,
            )
            _remove_temporary_source(letter, source_path, media_root)
            completed += 1
        finally:
            stop.set()
            keeper.join(timeout=5)
    return completed
