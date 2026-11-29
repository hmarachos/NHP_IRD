from django.conf import settings


def yandex_metrika(request):
    return {
        "yandex_metrika_counter_id": settings.YANDEX_METRIKA_COUNTER_ID,
        "metrika_noscript_enabled": (
            "X-Turbo-Request-Id" not in request.headers
            and request.headers.get("Sec-Fetch-Dest", "document") == "document"
        ),
    }
