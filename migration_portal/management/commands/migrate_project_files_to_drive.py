"""Copy existing project attachments to Drive and record verified file IDs."""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from app.services.google_drive import file_metadata, get_or_create_subfolder, upload_path
from migration_portal.models import Correspondence, Document, HandoverAct


def _digest(path: Path) -> tuple[int, str]:
    digest = hashlib.md5(usedforsecurity=False)
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _record_path(model, row, media_root: Path, acts_root: Path) -> Path | None:
    stored = row.stored_filename or ""
    candidate = Path(stored)
    if model is HandoverAct:
        project_root = (acts_root / str(row.project_id)).resolve()
        path = (project_root / candidate).resolve()
        valid_parent = project_root.parent == acts_root and path.parent == project_root
    else:
        path = (media_root / candidate).resolve()
        valid_parent = path.parent == media_root
    if not stored or candidate.is_absolute() or candidate.name != stored or not valid_parent:
        return None
    return path


class Command(BaseCommand):
    help = "Copy local project documents to Google Drive and save verified Drive IDs."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="List eligible files without uploading.")
        parser.add_argument(
            "--delete-local", action="store_true",
            help="Remove local copies only after their Drive size and checksum have been verified.",
        )
        parser.add_argument(
            "--repair-mismatched", action="store_true",
            help="With --delete-local, upload a mismatched source as a new Drive file and update its unique database reference.",
        )
        parser.add_argument(
            "--include-unlinked", action="store_true",
            help="Also upload local files without database records into a separate Drive folder.",
        )
        parser.add_argument("--limit", type=int, default=0, help="Limit the number of files processed (0 means all).")

    def handle(self, *args, **options):
        if not settings.GOOGLE_DRIVE_ENABLED and not options["dry_run"]:
            raise CommandError("Set GOOGLE_DRIVE_ENABLED=true after OAuth credentials are configured.")
        if options["repair_mismatched"] and not options["delete_local"]:
            raise CommandError("--repair-mismatched requires --delete-local.")

        media_root = Path(settings.MEDIA_ROOT).resolve()
        failures = []
        rows = []
        for model in (Document, Correspondence):
            rows.extend((model, row, media_root, row.mime_type or "application/octet-stream") for row in model.objects.filter(drive_file_id="").iterator())
        rows.extend((HandoverAct, row, Path(settings.ACTS_DIR).resolve(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document") for row in HandoverAct.objects.filter(drive_file_id="").iterator())
        if options["limit"] > 0:
            rows = rows[:options["limit"]]

        acts_root = Path(settings.ACTS_DIR).resolve()
        unlinked_sources = []
        sidecars_to_remove = []
        if options["include_unlinked"]:
            referenced_paths = set()
            linked_stored_names = set()
            for model, root in (
                (Document, media_root),
                (Correspondence, media_root),
                (HandoverAct, acts_root),
            ):
                for row in model.objects.all().only(
                    "stored_filename", "drive_file_id", "project_id",
                ).iterator():
                    path = _record_path(model, row, media_root, acts_root)
                    if path is not None:
                        referenced_paths.add(path)
                    if row.drive_file_id and row.stored_filename:
                        linked_stored_names.add(row.stored_filename)

            for root in (media_root, acts_root):
                for path in root.rglob("*"):
                    if not path.is_file():
                        continue
                    if path.is_symlink() or not path.resolve().is_relative_to(root):
                        failures.append(f"Локальный путь вне хранилища пропущен: {path.name}")
                        continue
                    if path.name == ".DS_Store":
                        sidecars_to_remove.append(path)
                        continue
                    if ".word-previews" in path.relative_to(root).parts:
                        source_name = path.name[:-4] if path.name.lower().endswith(".pdf") else ""
                        if source_name in linked_stored_names:
                            sidecars_to_remove.append(path)
                            continue
                    if path.resolve() not in referenced_paths:
                        unlinked_sources.append((path, "acts" if root == acts_root else "uploads"))

        if options["dry_run"]:
            self.stdout.write(f"Найдено файлов для переноса: {len(rows)}")
            self.stdout.write(f"Найдено непривязанных локальных файлов: {len(unlinked_sources)}")
            return

        copied = 0
        for model, row, root, mime_type in rows:
            stored = row.stored_filename or ""
            path = _record_path(model, row, media_root, acts_root)
            if not stored or path is None or not path.is_file():
                failures.append(f"{model.__name__} {row.pk}: локальный файл отсутствует или путь небезопасен")
                continue
            try:
                source_size, source_md5 = _digest(path)
                if not getattr(settings, "GOOGLE_DRIVE_ENABLED", False):
                    raise RuntimeError("Google Drive отключён в настройках.")
                file_id = upload_path(path, stored, mime_type, project_id=row.project_id)
                metadata = file_metadata(file_id)
                if int(metadata.get("size", -1)) != source_size or metadata.get("md5Checksum") != source_md5:
                    failures.append(f"{model.__name__} {row.pk}: проверка размера/MD5 не прошла")
                    continue
                row.drive_file_id = file_id
                row.save(update_fields=["drive_file_id"])
                if options["delete_local"]:
                    # Remove legacy derived previews tied to the local Word file.
                    try:
                        from app.services.word_documents import is_word_document, remove_word_preview
                        if is_word_document(path):
                            remove_word_preview(path)
                    except Exception:
                        pass
                    path.unlink(missing_ok=True)
                copied += 1
            except Exception as exc:
                failures.append(f"{model.__name__} {row.pk}: {exc}")
                self.stderr.write(f"Ошибка переноса {model.__name__} {row.pk}: {exc}")

        unlinked_uploaded = 0
        unlinked_deleted = 0
        if options["include_unlinked"] and unlinked_sources:
            folder_id = get_or_create_subfolder(
                "Непривязанные локальные файлы", property_value="unlinked_local_files",
            )
            for path, source_root in unlinked_sources:
                source_size, source_md5 = _digest(path)
                mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                drive_name = f"acts_{path.name}" if source_root == "acts" else path.name
                try:
                    file_id = upload_path(
                        path, drive_name, mime_type, parent_folder_id=folder_id,
                    )
                    metadata = file_metadata(file_id)
                    if (
                        int(metadata.get("size", -1)) != source_size
                        or metadata.get("md5Checksum") != source_md5
                    ):
                        raise RuntimeError("Проверка размера/MD5 не прошла.")
                    unlinked_uploaded += 1
                    if options["delete_local"]:
                        path.unlink(missing_ok=True)
                        unlinked_deleted += 1
                except Exception as exc:
                    failures.append(f"Непривязанный файл {path.name}: {exc}")
                    self.stderr.write(f"Не перенесён файл {path.name}; локальный оригинал сохранён.")

        if options["delete_local"]:
            for path in sidecars_to_remove:
                path.unlink(missing_ok=True)
            for root in (media_root, acts_root):
                for directory in sorted(
                    (item for item in root.rglob("*") if item.is_dir()),
                    key=lambda item: len(item.parts), reverse=True,
                ):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass

        deleted_local = 0
        repaired_links = 0
        if options["delete_local"]:
            unlinked_paths = set()
            linked_by_path = {}
            model_roots = (
                (Document, media_root),
                (Correspondence, media_root),
                (HandoverAct, acts_root),
            )
            for model, _root in model_roots:
                for row in model.objects.filter(drive_file_id="").only(
                    "stored_filename", "project_id",
                ).iterator():
                    path = _record_path(model, row, media_root, acts_root)
                    if path is not None:
                        unlinked_paths.add(path)

                for row in model.objects.exclude(drive_file_id="").only(
                    "stored_filename", "drive_file_id", "project_id",
                ).iterator():
                    path = _record_path(model, row, media_root, acts_root)
                    if path is not None and path.is_file():
                        linked_by_path.setdefault(path, []).append((model, row))

            cleanup_failures = []
            for path, references in linked_by_path.items():
                # Preserve a file if any legacy record still depends on it.
                if path in unlinked_paths:
                    continue
                source_size, source_md5 = _digest(path)
                verified = True
                for model, row in references:
                    old_file_id = row.drive_file_id
                    try:
                        metadata = file_metadata(row.drive_file_id)
                    except Exception as exc:
                        cleanup_failures.append(
                            f"{model.__name__} {row.pk}: не удалось проверить копию в Drive ({exc})",
                        )
                        verified = False
                        continue
                    if (
                        int(metadata.get("size", -1)) != source_size
                        or metadata.get("md5Checksum") != source_md5
                    ):
                        if options["repair_mismatched"]:
                            references_count = sum(
                                related_model.objects.filter(drive_file_id=old_file_id).count()
                                for related_model, _root in model_roots
                            )
                            if references_count != 1:
                                cleanup_failures.append(
                                    f"{model.__name__} {row.pk}: несовпадающий файл Drive связан с несколькими записями; копия сохранена",
                                )
                                verified = False
                                continue
                            mime_type = getattr(row, "mime_type", "") or (
                                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                                if model is HandoverAct else "application/octet-stream"
                            )
                            try:
                                replacement_id = upload_path(
                                    path, row.stored_filename, mime_type,
                                    project_id=row.project_id,
                                )
                                replacement = file_metadata(replacement_id)
                                if (
                                    int(replacement.get("size", -1)) != source_size
                                    or replacement.get("md5Checksum") != source_md5
                                ):
                                    raise RuntimeError("Проверка размера/MD5 новой копии не прошла.")
                                row.drive_file_id = replacement_id
                                row.save(update_fields=["drive_file_id"])
                                repaired_links += 1
                                try:
                                    from app.services.google_drive import remove_cached_file
                                    remove_cached_file(old_file_id)
                                except Exception:
                                    pass
                                metadata = replacement
                            except Exception as exc:
                                cleanup_failures.append(
                                    f"{model.__name__} {row.pk}: не удалось заменить ошибочную ссылку Drive ({exc})",
                                )
                                verified = False
                                continue
                        else:
                            cleanup_failures.append(
                                f"{model.__name__} {row.pk}: размер/MD5 не совпадает с файлом в Drive",
                            )
                            verified = False
                            continue
                if not verified:
                    continue
                try:
                    from app.services.word_documents import is_word_document, remove_word_preview
                    if is_word_document(path):
                        remove_word_preview(path)
                except Exception:
                    pass
                path.unlink(missing_ok=True)
                deleted_local += 1
            failures.extend(cleanup_failures)
            self.stdout.write(f"Исправлено ссылок Drive по проверенной копии: {repaired_links}")
            self.stdout.write(f"Удалено локальных копий после проверки Drive: {deleted_local}")

        if options["include_unlinked"]:
            self.stdout.write(f"Непривязанных файлов загружено и проверено: {unlinked_uploaded}")
            self.stdout.write(f"Непривязанных локальных оригиналов удалено: {unlinked_deleted}")

        self.stdout.write(f"Проверено и привязано файлов: {copied} из {len(rows)}")
        if failures:
            self.stderr.write(f"Проблемы: {len(failures)}. Исходники для них сохранены.")
            for failure in failures:
                self.stderr.write(f"Не выполнено: {failure}")
            raise CommandError("Не все файлы удалось проверить или перенести; указанные исходники сохранены.")
