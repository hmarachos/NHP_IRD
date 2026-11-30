"""Business-letter OCR field extraction independent from Flask request state."""
from app.services.ai_client import ai_client
import json
import logging
import re
from datetime import date

from django.conf import settings
from app.services.organization_names import normalize_organization_forms

logger = logging.getLogger(__name__)

def _extract_correspondence_fields(text: str) -> dict[str, str]:
    """Extract letter metadata without applying IRD validity or expiry rules."""
    values = {"number": "", "letter_date": "", "sender": "", "recipient": "", "subject": "", "summary": ""}
    cleaned = text.strip()
    if not cleaned:
        return values
    first_page = re.split(r"---\s*page\s+2\s*---", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    header_match = re.search(
        r"---\s*letterhead\s*---\s*(.*?)\s*---\s*document body\s*---",
        first_page,
        re.IGNORECASE | re.DOTALL,
    )
    header_fields = _extract_correspondence_header_requisites(header_match.group(1) if header_match else "")

    if settings.USE_AI and settings.OPENAI_API_KEY:
        try:
            from openai import OpenAI

            schema = {
                "type": "object",
                "properties": {key: {"type": "string"} for key in values},
                "required": list(values),
                "additionalProperties": False,
            }
            response = ai_client(api_key=settings.OPENAI_API_KEY).responses.create(
                model=settings.OPENAI_MODEL,
                instructions=(
                    "Извлеки реквизиты делового письма на русском языке. Верни только данные самого письма: "
                    "номер письма (только символы номера после знака №, без даты и времени), дату письма "
                    "в ISO YYYY-MM-DD, названия организаций отправителя и получателя с сокращёнными "
                    "организационно-правовыми формами (РУП, РДУП, ГП, УП, ООО, ОАО, ОДО, ЗАО, ЧУП и другие). "
                    "В полях sender и recipient указывай только организации: исключай имена и фамилии "
                    "физических лиц, должности, обращения, подписи и адреса. Удаляй лишние пробелы. "
                    "тему письма укажи кратко. Поле summary: одно короткое законченное предложение "
                    "из 6–10 слов, которое передаёт главную суть письма и нужное действие. "
                    "Не перечисляй документы и подробности, не добавляй вводные слова и не используй списки. "
                    "Учитывай шапку, исходящий номер и дату, "
                    "номер и дату ищи только на первой странице: сначала в синей строке исходящего номера и даты в шапке. "
                    "Не используй номера и даты со следующих страниц, даже если они выглядят более полными. "
                    "Номер и дату бери из одной строки, если она есть. Учитывай адресата и подпись/организацию автора. "
                    "Не выдумывай отсутствующие значения; тогда верни пустую строку. "
                    "Срок действия документа не извлекай."
                ),
                input=first_page[:24000],
                text={"format": {"type": "json_schema", "name": "correspondence_fields", "schema": schema, "strict": True}},
            )
            extracted = json.loads(response.output_text)
            for key in values:
                if isinstance(extracted.get(key), str):
                    values[key] = extracted[key].strip()
            values["letter_date"] = _normalize_letter_date(values["letter_date"])
        except Exception:
            logger.exception("AI correspondence extraction failed; using local extraction")

    # Read the blue outgoing number/date line in the first-page letterhead as
    # one pair and let it override AI results that may come from body citations.
    for key in ("number", "letter_date"):
        if header_fields.get(key):
            values[key] = header_fields[key]

    date_pattern = r"(?:0?[1-9]|[12]\d|3[01])[./-](?:0?[1-9]|1[0-2])[./-](?:19|20)\d{2}"
    if not values["letter_date"]:
        match = re.search(rf"\bот\s*({date_pattern})", first_page[:5000], re.IGNORECASE)
        if not match:
            match = re.search(rf"({date_pattern})", first_page[:5000], re.IGNORECASE)
        if match:
            values["letter_date"] = _normalize_letter_date(match.group(1))
    if not values["number"]:
        match = re.search(r"(?:№|N(?:o|º|°)?)\s*([\wА-Яа-яЁё./\\-]{1,40})", first_page[:5000], re.IGNORECASE)
        if match:
            values["number"] = match.group(1).strip(" .,:;-")
    lines = [re.sub(r"\s+", " ", line).strip(" \t\r\n:;—-") for line in cleaned.splitlines()]
    lines = [line for line in lines if line]
    addressee_role = (
        r"(?:Заместителю\s+(?:директора|начальника|руководителя)|"
        r"Заместителю\s+главного\s+инженера|Главному\s+инженеру|"
        r"Директору|Руководителю|Начальнику|Председателю|Кому)"
    )
    match = re.search(
        rf"(?:^|\n)\s*({addressee_role}\b[^\n]*(?:\n(?!\s*(?:о\s|тема\s*:|уведомление\b|"
        r"технические\s+условия\b|приложение\b))[^\n]{1,250}){0,4})",
        first_page,
        re.IGNORECASE,
    )
    if match:
        values["recipient"] = re.sub(r"\s+", " ", match.group(1)).strip(" \t\r\n,;:-")
    header_text = header_match.group(1) if header_match else ""
    header_recipient = _extract_correspondence_header_recipient(header_text)
    if header_recipient:
        values["recipient"] = header_recipient
    if not values["sender"]:
        organization_start = (
            r"(?:РУП|ОАО|ОДО|ООО|УП|ЗАО|ЧУП|"
            r"Республиканск\w*\s+(?:дочерн\w*\s+)?унитарн\w*\s+предприяти\w*|"
            r"Коммунальн\w*\s+унитарн\w*\s+предприяти\w*|"
            r"Частн\w*\s+унитарн\w*\s+предприяти\w*|"
            r"Унитарн\w*\s+предприяти\w*|"
            r"Обществ\w*\s+с\s+(?:ограниченной|дополнительной)\s+ответственностью|"
            r"(?:Открытое|Закрытое)\s+акционерное\s+общество|"
            r"Государственн\w+ предприятие)"
        )
        match = re.search(
            rf"({organization_start}\b[^\n]{{3,180}}?)\s+"
            r"(?:просит|просим|сообщает|сообщаем|направляет|направляем|информирует|информируем)\b",
            cleaned,
            re.IGNORECASE,
        )
        if match:
            values["sender"] = re.sub(r"\s+", " ", match.group(1)).strip(" ,.;")
    header_sender = _extract_correspondence_header_sender(
        header_text if header_match else first_page[:4000]
    )
    if header_sender:
        values["sender"] = header_sender
    if not values["subject"]:
        for i, line in enumerate(lines[:40]):
            if re.search(r"^(?:о\s+|тема\s*:|касательно\s+|по вопросу\s+)", line, re.IGNORECASE) and len(line) < 220:
                values["subject"] = re.sub(r"^тема\s*:\s*", "", line, flags=re.IGNORECASE)
                break
    if not values["summary"]:
        values["summary"] = values["subject"] or cleaned
    values["summary"] = _normalize_correspondence_summary(values["summary"])
    values["letter_date"] = _normalize_letter_date(values["letter_date"])
    values["number"] = _strip_appended_letter_date(values["number"], values["letter_date"])
    for key in ("sender", "recipient"):
        values[key] = _normalize_correspondence_organization(values[key])
    return values


def _normalize_correspondence_summary(value: str) -> str:
    """Keep the letter summary to one concise sentence of at most ten words."""
    summary = re.sub(r"\s+", " ", value or "").strip()
    summary = re.sub(r"^(?:[•*\-–—]+\s*|\d+[.)]\s*)", "", summary)
    summary = re.split(r"(?<=[.!?])\s+", summary, maxsplit=1)[0]
    words = summary.split()[:10]
    summary = " ".join(words).strip(" ,;:—-")
    if summary and summary[-1] not in ".!?":
        summary += "."
    return summary


def _normalize_correspondence_organization(value: str) -> str:
    """Keep only the organization name, normalize spacing, and abbreviate its legal form."""
    normalized = normalize_organization_forms(re.sub(r"\s+", " ", value or "")).strip(" \t\r\n,;:—-")
    normalized = re.sub(r"\s*-\s*", "-", normalized)
    if not normalized:
        return ""

    organization_marker = re.compile(
        r"\b(?:РУП|РДУП|ГП|УП|ОАО|ОДО|ООО|ЗАО|ЧУП|КУП|АО|ПАО|"
        r"министерств\w*|государственн\w+\s+(?:комитет\w*|учрежден\w*|предприяти\w*)|"
        r"комитет\w*|исполнительн\w+\s+комитет\w*|администрац\w*|"
        r"банк\w*|учрежден\w*|предприяти\w*|общество|организац\w*|дирекц\w*)\b",
        re.IGNORECASE,
    )
    marker = organization_marker.search(normalized)
    if marker:
        normalized = normalized[marker.start():]

    # When an organization is quoted, its closing quote is a reliable boundary:
    # OCR/AI may continue with the addressee's name, greeting, or letter body.
    quoted_organization = re.search(r"«[^»]+»|“[^”]+”|\"[^\"]+\"", normalized)
    if quoted_organization and organization_marker.search(normalized[:quoted_organization.start()]):
        normalized = normalized[:quoted_organization.end()]

    # Remove role/signature fragments that OCR or a model may append to a name.
    normalized = re.split(
        r"\s+(?:в\s+лице|директор(?:у|а|ом)?|заместител\w*\s+директор\w*|"
        r"главн\w+\s+инженер\w*|министр\w*|начальник\w*|председател\w*|"
        r"руководител\w*|исполнител\w*|подписал\w*|ул\.?|улица|адрес|"
        r"тел\.?|телефон|e-?mail)\b",
        normalized,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    normalized = re.sub(r"\s+", " ", normalized).strip(" \t\r\n,;:—-")
    # Addressee names often follow the organization in the OCR result, for
    # example: РУП «Организация» Иванов И.И. Strip surname plus initials even
    # when OCR varies the spacing or punctuation between the initials.
    person_suffix = re.search(
        r"\s+[А-ЯЁ][а-яё-]+\s+(?:[А-ЯЁ]\.?\s*){1,3}$",
        normalized,
        re.IGNORECASE,
    )
    if person_suffix and organization_marker.search(normalized[:person_suffix.start()]):
        normalized = normalized[:person_suffix.start()]

    # Also discard a full personal name appended after a quoted organization.
    normalized = re.sub(
        r"(?<=»)[,;:]?\s+(?:[А-ЯЁ][а-яё-]+\s+){1,2}[А-ЯЁ][а-яё-]+$",
        "",
        normalized,
        flags=re.IGNORECASE,
    ).strip(" ,;:")

    # A standalone job title or a person-only value is not an organization.
    if not organization_marker.search(normalized):
        if re.search(r"\b(?:директор\w*|заместител\w*|инженер\w*|министр\w*|начальник\w*|"
                     r"председател\w*|руководител\w*|исполнител\w*)\b", normalized, re.IGNORECASE):
            return ""
        words = re.findall(r"[А-ЯЁ][а-яё-]+", normalized)
        if len(words) >= 2 and len(words) == len(normalized.split()):
            return ""
    return normalized


def _extract_correspondence_header_sender(header: str) -> str:
    """Extract the issuing organization from a formal letterhead block."""
    russian_header = _russian_letterhead_text(header)
    normalized = re.sub(r"\s+", " ", russian_header)
    ministry = re.search(
        r"\bминистерство\s+(.{3,150}?)\s+республики\s+беларусь\b",
        normalized,
        re.IGNORECASE,
    )
    if ministry:
        ministry_name = re.sub(r"\s+", " ", ministry.group(1)).strip(" .,:;-—")
        return f"Министерство {ministry_name.lower()} Республики Беларусь"
    legal_form = (
        r"(?:республиканск\w+\s+(?:дочерн\w+\s+)?унитарн\w+\s+предприяти\w*|"
        r"коммунальн\w+\s+унитарн\w+\s+предприяти\w*|"
        r"частн\w+\s+унитарн\w+\s+предприяти\w*|унитарн\w+\s+предприяти\w*|"
        r"государственн\w+\s+предприяти\w*|РУП|РДУП|ГП|ОАО|ОДО|ООО|УП|ЗАО|ЧУП)"
    )
    # The issuer is normally the last quoted organization in a letterhead
    # before its postal address. Parent organizations and bank details may
    # also appear above it, so ignore quotes after the first address/contact.
    organization_block = re.split(
        r"\b(?:ул\.?|улица|адрес|тел\.?|телефон|e-?mail|р/с|р/c|унп|окпо)\b",
        normalized,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    quoted = list(re.finditer(r"[«\"“]([^«»\"“”]{3,140})[»\"“”]", organization_block))
    for match in reversed(quoted):
        name = re.sub(r"\s+", " ", match.group(1)).strip(" .,:;-—")
        if re.search(r"банк|апб|белапб|beloil|bpsb", name, re.IGNORECASE):
            continue
        forms = list(re.finditer(legal_form, organization_block[:match.start()], re.IGNORECASE))
        if forms:
            form = normalize_organization_forms(forms[-1].group(0))
            return f"{form} «{name}»"
        return name
    return ""


def _extract_correspondence_header_recipient(header: str) -> str:
    """Read the addressee printed below the incoming-reference line."""
    russian_header = _russian_letterhead_text(header)
    match = re.search(r"(?im)^\s*на\s*№[^\n]*(?:\n|$)", russian_header)
    if not match:
        return ""
    lines = []
    for raw_line in russian_header[match.end():].splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip(" \t\r\n,;:-")
        if not line:
            if lines:
                continue
            continue
        if re.search(r"\b(?:ул\.?|улица|адрес|тел\.?|телефон|e-?mail|р/с|р/c|унп|окпо)\b", line, re.IGNORECASE):
            break
        if re.fullmatch(r"(?:от|№|N|No|[\d./_-]+)", line, re.IGNORECASE):
            continue
        lines.append(line)
        if len(lines) >= 3:
            break
    candidate = re.sub(r"\s+", " ", " ".join(lines)).strip()
    if re.match(r"^(?:ГП|РУП|РДУП|ОАО|ОДО|ООО|УП|ЗАО|ЧУП|Республиканск\w+|Государственн\w+)\b", candidate, re.IGNORECASE):
        return candidate
    return ""


def _russian_letterhead_text(header: str) -> str:
    """Prefer the right-hand Russian column in bilingual OCR letterheads."""
    lines = []
    for raw_line in (header or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        columns = [part.strip() for part in re.split(r"\s{2,}", line) if part.strip()]
        lines.append(columns[-1] if len(columns) > 1 else line)
    return "\n".join(lines)


def _extract_correspondence_filename_fields(filename: str) -> dict[str, str]:
    """Extract letter number and date hints from the first uploaded filename."""
    stem = re.sub(r"_+", "/", __import__("pathlib").Path(filename or "").stem)
    stem = re.sub(r"/\s*(№|N(?:o|º|°)?|#)\s*/?", r"\1 ", stem, flags=re.IGNORECASE)
    stem = re.sub(r"/\s*(от|исх(?:одящий|\.)?)\s*/?", r" \1 ", stem, flags=re.IGNORECASE)
    values = {"number": "", "letter_date": ""}
    if not stem:
        return values

    date_pattern = r"(?<!\d)(?:[0-3]?\d)[./-](?:[01]?\d)[./-](?:19|20)\d{2}(?!\d)"
    date_match = re.search(date_pattern, stem)
    if date_match:
        values["letter_date"] = _normalize_letter_date(date_match.group(0))

    number_match = re.search(
        r"(?:исх(?:одящий|\.)?\s*)?(?:№|N(?:o|º|°)?|#)\s*([A-ZА-ЯЁ0-9]+(?:\s*[-./\\]\s*[A-ZА-ЯЁ0-9]+){0,6})",
        stem,
        re.IGNORECASE,
    )
    if number_match:
        values["number"] = re.sub(r"\s+", "", number_match.group(1)).strip(" .,:;-")
    elif date_match:
        # Common scan names place the outgoing number immediately before the date.
        prefix = stem[:date_match.start()].rstrip(" _-.,;:")
        candidate = re.search(r"([A-ZА-ЯЁ0-9]+(?:/[A-ZА-ЯЁ0-9]+){0,5})\s*$", prefix, re.IGNORECASE)
        if candidate and re.search(r"\d", candidate.group(1)):
            values["number"] = candidate.group(1).strip(" .,:;-")
    return values


def _extract_correspondence_header_requisites(header: str) -> dict[str, str]:
    """Extract the numbered date pair from the top letterhead OCR only."""
    result = {"number": "", "letter_date": ""}
    if not header.strip():
        return result
    date_value_pattern = r"((?:[0-3]?\d)\s*[./-]\s*(?:[01]?\d)\s*[./-]\s*(?:19|20)\d{2})"
    date_pattern = re.compile(rf"(?<!\d){date_value_pattern}(?!\d)")
    explicit_date_pattern = re.compile(rf"\bот\s*{date_value_pattern}", re.IGNORECASE)
    number_pattern = re.compile(
        r"(?:исх(?:одящий|\.)?\s*)?(?:№|N(?:o|º|°)?|#)\s*([A-ZА-ЯЁ0-9]+(?:\s*[-./\\]\s*[A-ZА-ЯЁ0-9]+){0,6})",
        re.IGNORECASE,
    )
    lines = [re.sub(r"\s+", " ", line).strip() for line in header.splitlines() if line.strip()]
    for line in lines:
        number_match = number_pattern.search(line)
        explicit_date_match = explicit_date_pattern.search(line)
        if explicit_date_match and number_match:
            result["letter_date"] = _normalize_letter_date(
                explicit_date_match.group(1)
            )
            result["number"] = re.sub(r"\s+", "", number_match.group(1)).strip(" .,:;-")
            return result
    flattened = " ".join(lines)
    explicit_date_match = explicit_date_pattern.search(flattened)
    number_match = number_pattern.search(flattened)
    date_match = explicit_date_match or next(
        (candidate for candidate in date_pattern.finditer(flattened)
         if not (number_match and candidate.start() < number_match.end() and candidate.end() > number_match.start())),
        None,
    )
    if date_match:
        result["letter_date"] = _normalize_letter_date(date_match.group(1))
    if number_match:
        result["number"] = re.sub(r"\s+", "", number_match.group(1)).strip(" .,:;-")
    return result


def _extract_explicit_subject(text: str) -> str:
    """Prefer a short standalone letter subject line over issuer or document labels."""
    for raw_line in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip(" \t\r\n:;—-")
        line = re.sub(r"^(?:тема\s*:\s*)", "", line, flags=re.IGNORECASE).strip()
        if len(line) > 220:
            continue
        if re.match(r"^(?:о\s+|об\s+|по\s+вопросу\s+|касательно\s+)", line, re.IGNORECASE):
            return line.strip(" .;:—-")
    return ""


def _normalize_letter_date(value: str) -> str:
    value = (value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return value
    match = re.search(r"((?:0?[1-9]|[12]\d|3[01])[./-](?:0?[1-9]|1[0-2])[./-](?:19|20)\d{2})", value)
    if not match:
        return ""
    day, month, year = re.split(r"[./-]", match.group(1))
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return ""


def _strip_appended_letter_date(number: str, letter_date: str) -> str:
    """Remove a date/time suffix accidentally joined to the outgoing number."""
    number = (number or "").strip()
    if not number:
        return number

    match = re.search(
        r"(?:\s*от\s*|[/\\]\s*|\s+)"
        r"(\d{1,2}[./-]\d{1,2}[./-](?:19|20)\d{2}|(?:19|20)\d{2}-\d{2}-\d{2})"
        r"(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?\s*$",
        number,
        re.IGNORECASE,
    )
    if not match:
        return number
    return number[:match.start()].rstrip(" /\\.,;:-")
