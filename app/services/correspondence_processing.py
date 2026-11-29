"""OCR and field extraction for a saved correspondence record."""

import logging
import re
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def process_correspondence_source(path: Path, filename: str, direction: str, record_type: str) -> dict:
    from app.services.correspondence_extractor import (
        _extract_correspondence_fields,
        _extract_correspondence_filename_fields,
        _normalize_letter_date,
        _strip_appended_letter_date,
    )
    from app.services.organization_names import normalize_organization_forms
    from app.services.pdf_text import PdfTextExtractor
    from app.services.word_documents import is_word_document, word_preview_path

    values = {
        "direction": direction,
        "number": "",
        "letter_date": "",
        "sender": "",
        "recipient": "",
        "subject": "",
        "summary": "",
    }
    filename_values = _extract_correspondence_filename_fields(filename)
    values.update(filename_values)
    raw_text = ""
    status, error = "processed", ""
    extraction_path = word_preview_path(path) if is_word_document(path) else path
    try:
        raw_text = PdfTextExtractor(
            tesseract_lang=settings.TESSERACT_LANG, dpi=settings.OCR_DPI,
        ).extract(extraction_path, correspondence=True)
        values.update(_extract_correspondence_fields(raw_text))
        for key in ("number", "letter_date"):
            if filename_values[key]:
                values[key] = filename_values[key]
        minskenergo_letter = bool(re.search(
            r"минск(?:ие|их|ими)?\s+электрическ\w+\s+сет|минскэнерго",
            raw_text,
            re.IGNORECASE,
        )) and record_type == "approval"
        if minskenergo_letter:
            values["number"] = ""
            values["letter_date"] = ""
            from app.services.ai_extractor import AiFieldExtractor
            from app.services.field_extractor import RegexFieldExtractor
            handwritten = AiFieldExtractor(RegexFieldExtractor()).extract_minskenergo_correspondence_header(
                extraction_path, raw_text,
            )
            handwritten_number = re.sub(
                r"^№\s*|\s+", "", handwritten.get("number", ""), flags=re.IGNORECASE,
            )
            if re.fullmatch(r"[A-ZА-ЯЁ0-9]+(?:[./-][A-ZА-ЯЁ0-9]+){0,5}", handwritten_number, re.IGNORECASE):
                values["number"] = handwritten_number
            handwritten_date = _normalize_letter_date(handwritten.get("letter_date", ""))
            if handwritten_date:
                values["letter_date"] = handwritten_date
            if not values["number"] or not values["letter_date"]:
                error = "Не удалось уверенно прочитать рукописные номер и дату письма. Проверьте реквизиты вручную."
        values["number"] = _strip_appended_letter_date(values["number"], values["letter_date"])
        if not raw_text.strip():
            status, error = "error", "Не удалось распознать текст письма. Заполните реквизиты вручную."
    except Exception as exc:
        status, error = "error", str(exc)[:2000]
        logger.exception("Correspondence OCR or extraction failed for %s", filename)
    values["sender"] = normalize_organization_forms(values["sender"])
    values["recipient"] = normalize_organization_forms(values["recipient"])
    return {"values": values, "raw_text": raw_text, "status": status, "error": error}
