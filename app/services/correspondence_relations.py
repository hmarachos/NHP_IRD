"""Conservative, project-scoped links between correspondence records."""
import re

from django.db import transaction

from migration_portal.models import Correspondence

_REFERENCE_RE = re.compile(
    r"\bна\s*№\s*([\w./-]+)\s+от\s+(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def relation_option_label(letter, max_length=56):
    """Keep the manual-link picker scannable: a short number and subject."""
    number = re.sub(r"\s+", " ", (letter.number or "").strip())
    number_label = f"№ {number}" if number else "№ б/н"
    if len(number_label) > 28:
        number_label = number_label[:27].rstrip() + "…"
    subject = re.sub(
        r"\s+", " ",
        (letter.subject or letter.summary or letter.original_filename or "").strip(),
    )
    if not subject:
        subject = "Согласование" if letter.record_type == "approval" else "Письмо"
    separator = " · "
    subject_limit = max_length - len(number_label) - len(separator)
    if subject_limit < 8:
        number_label = number_label[:max_length - len(separator) - 9].rstrip() + "…"
        subject_limit = max_length - len(number_label) - len(separator)
    if len(subject) > subject_limit:
        subject = subject[:max(1, subject_limit - 1)].rstrip() + "…"
    return f"{number_label}{separator}{subject}"


def _date(value):
    value = (value or "").strip()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        day, month, year = value.split(".")
        return f"{year}-{month}-{day}"
    return value if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


def auto_link_explicit_reply(letter_id):
    letter = Correspondence.objects.filter(
        pk=letter_id, related_letter__isnull=True, relation_type="",
    ).first()
    if not letter or not letter.raw_text:
        return False
    match = _REFERENCE_RE.search(letter.raw_text)
    if not match:
        return False
    number, date = match.groups()
    date = _date(date)
    if not date:
        return False
    candidates = Correspondence.objects.filter(
        project_id=letter.project_id, number__iexact=number, letter_date=date,
    ).exclude(pk=letter.pk)
    if candidates.count() != 1:
        return False
    with transaction.atomic():
        updated = Correspondence.objects.filter(
            pk=letter.pk, related_letter__isnull=True, relation_type="",
        ).update(
            related_letter_id=candidates.first().pk, relation_type="reply",
        )
    return bool(updated)


def auto_link_project_letters(project_id):
    ids = Correspondence.objects.filter(
        project_id=project_id, related_letter__isnull=True, relation_type="",
    ).exclude(raw_text="").values_list("id", flat=True)
    return sum(auto_link_explicit_reply(letter_id) for letter_id in ids)
