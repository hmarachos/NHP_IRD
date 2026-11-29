"""Cache successful structured responses and record token usage outside the database."""
import fcntl
import hashlib
import json
import logging
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from django.conf import settings

logger = logging.getLogger(__name__)
_last_cache_cleanup = 0.0


def prune_ai_response_cache() -> None:
    root = Path(settings.MEDIA_ROOT).parent / "ai-response-cache"
    if root.exists():
        try:
            _prune_cache(root)
        except OSError:
            logger.warning("Cannot prune AI response cache", exc_info=True)


def _prune_cache(root: Path) -> None:
    """Keep response data bounded and remove stale per-request lock files."""
    global _last_cache_cleanup
    now = time.monotonic()
    if now - _last_cache_cleanup < 60:
        return
    _last_cache_cleanup = now
    max_age = max(1, int(getattr(settings, "AI_RESPONSE_CACHE_MAX_AGE_DAYS", 30)))
    max_bytes = max(0, int(getattr(settings, "AI_RESPONSE_CACHE_MAX_BYTES", 256 * 1024 * 1024)))
    try:
        maintenance = (root / ".maintenance.lock").open("a")
    except OSError:
        logger.warning("Cannot open AI cache maintenance lock", exc_info=True)
        return
    try:
        # Every caller holds a shared lock for the full cache lookup/API call.
        # This exclusive lock means no digest lock can have active waiters.
        fcntl.flock(maintenance.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        maintenance.close()
        return
    try:
        cutoff = datetime.now(timezone.utc).timestamp() - max_age * 86400
        entries = []
        total = 0
        for path in root.iterdir():
            try:
                stat = path.stat()
            except OSError:
                continue
            if path.name.endswith(".lock") and path.name != ".maintenance.lock":
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
            elif path.suffix == ".json":
                if stat.st_mtime < cutoff:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        continue
                else:
                    entries.append((path, stat.st_mtime, stat.st_size))
                    total += stat.st_size
            elif path.name.startswith("tmp") and stat.st_mtime < cutoff:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
        for path, _mtime, size in sorted(entries, key=lambda item: item[1]):
            if total <= max_bytes:
                break
            try:
                path.unlink(missing_ok=True)
                total -= size
            except OSError:
                continue
    finally:
        fcntl.flock(maintenance.fileno(), fcntl.LOCK_UN)
        maintenance.close()


def _valid_output(output, request):
    data = json.loads(output)
    schema = request.get('text', {}).get('format', {}).get('schema')
    if schema:
        if not isinstance(data, dict) or any(key not in data for key in schema.get('required', [])):
            raise ValueError('Incomplete structured response')
        for key, definition in schema.get('properties', {}).items():
            if key in data:
                kind = definition.get('type')
                if kind == 'string' and not isinstance(data[key], str):
                    raise ValueError('Invalid string field')
                if kind == 'boolean' and not isinstance(data[key], bool):
                    raise ValueError('Invalid boolean field')
    return data


class CachedResponses:
    def __init__(self, client, namespace):
        self.client = client
        self.namespace = namespace

    def create(self, **request):
        root = Path(settings.MEDIA_ROOT).parent / 'ai-response-cache'
        digest = hashlib.sha256((self.namespace + json.dumps(request, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
        maintenance = None
        lock = None
        try:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            maintenance = (root / ".maintenance.lock").open("a")
            fcntl.flock(maintenance.fileno(), fcntl.LOCK_SH)
            lock = (root / (digest + '.lock')).open('a')
        except OSError:
            logger.warning('AI cache lock unavailable', exc_info=True)
            if maintenance is not None:
                fcntl.flock(maintenance.fileno(), fcntl.LOCK_UN)
                maintenance.close()
            if lock is not None:
                lock.close()
            return self._create(**request)
        # Shared by web threads, worker processes and containers on this volume.
        with lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                os.utime(lock.name, None)
                return self._create(**request)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                lock.close()
                fcntl.flock(maintenance.fileno(), fcntl.LOCK_UN)
                maintenance.close()
                prune_ai_response_cache()

    def retrieve(self, response_id, **params):
        return self.client.responses.retrieve(response_id, **params)

    def cancel(self, response_id):
        return self.client.responses.cancel(response_id)

    def _create(self, **request):
        root = Path(settings.MEDIA_ROOT).parent / 'ai-response-cache'
        # Separate credentials without ever persisting the credential itself.
        digest = hashlib.sha256((self.namespace + json.dumps(request, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
        path = root / (digest + '.json')
        try:
            data = json.loads(path.read_text())
            _valid_output(data['output_text'], request)
            logger.info('AI cache hit model=%s', request.get('model'))
            return SimpleNamespace(output_text=data['output_text'])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        response = self.client.responses.create(**request)
        if request.get('stream'):
            return response
        usage = response.usage.model_dump() if getattr(response, 'usage', None) else {}
        logger.info('AI usage model=%s usage=%s', request.get('model'), json.dumps(usage))
        if getattr(response, 'status', None) != 'completed' or not response.output_text:
            return response
        try:
            _valid_output(response.output_text, request)
        except ValueError:
            return response
        try:
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(mode='w', dir=root, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({'output_text': response.output_text, 'usage': usage}, stream, ensure_ascii=False)
            os.replace(temporary, path)
        except OSError:
            logger.warning('Cannot persist AI response cache', exc_info=True)
        return response


def ai_client(api_key, timeout=None):
    from openai import OpenAI
    client_options = {"api_key": api_key}
    if timeout is not None:
        client_options.update(timeout=timeout, max_retries=0)
    client = OpenAI(**client_options)
    return SimpleNamespace(responses=CachedResponses(client, hashlib.sha256(api_key.encode()).hexdigest()))
