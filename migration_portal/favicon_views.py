from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.http import FileResponse, Http404
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe


@login_not_required
@require_safe
@cache_control(public=True, max_age=86400)
def favicon(request):
    favicon_path = Path(settings.STATIC_ROOT) / "favicon.ico"
    if not favicon_path.is_file():
        raise Http404("Favicon is not available")
    return FileResponse(favicon_path.open("rb"), content_type="image/x-icon")
