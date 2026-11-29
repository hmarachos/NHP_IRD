from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.conf import settings

from app.services.storage import MAX_UPLOAD_FILE_SIZE


class PerFileSizeUploadHandler(FileUploadHandler):
    """Stop multipart parsing as soon as any individual file exceeds the limit."""

    def new_file(self, *args, **kwargs):
        super().new_file(*args, **kwargs)
        self.file_bytes_received = 0
        self.request.upload_file_count = getattr(self.request, "upload_file_count", 0) + 1
        if self.request.upload_file_count > settings.MAX_UPLOAD_FILE_COUNT:
            self.request.upload_batch_limit_exceeded = True
            raise StopUpload(connection_reset=False)

    def receive_data_chunk(self, raw_data, start):
        self.file_bytes_received += len(raw_data)
        self.request.upload_batch_bytes_received = (
            getattr(self.request, "upload_batch_bytes_received", 0) + len(raw_data)
        )
        if self.file_bytes_received > MAX_UPLOAD_FILE_SIZE:
            self.request.upload_file_too_large = True
            raise StopUpload(connection_reset=False)
        if self.request.upload_batch_bytes_received > settings.MAX_UPLOAD_BATCH_SIZE:
            self.request.upload_batch_limit_exceeded = True
            raise StopUpload(connection_reset=False)
        return raw_data

    def file_complete(self, file_size):
        return None
