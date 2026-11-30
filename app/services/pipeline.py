from pathlib import Path
from datetime import date
import re

from app.models import ParsedDocument
from app.services.ai_extractor import AiFieldExtractor
from app.services.classifier import DocumentClassifier
from app.services.field_extractor import RegexFieldExtractor
from app.services.organization_names import normalize_organization_forms
from app.services.pdf_text import PdfTextExtractor
from app.services.word_documents import is_word_document, word_preview_path


class DocumentProcessingPipeline:
    def __init__(self, *, document_types: list[str], tesseract_lang: str, ocr_dpi: int):
        self.document_types = document_types
        self.text_extractor = PdfTextExtractor(tesseract_lang=tesseract_lang, dpi=ocr_dpi)
        self.regex_extractor = RegexFieldExtractor()
        self.ai_extractor = AiFieldExtractor(self.regex_extractor)
        self.classifier = DocumentClassifier(document_types)

    def process(self, pdf_path: Path) -> ParsedDocument:
        if is_word_document(pdf_path):
            pdf_path = word_preview_path(pdf_path)
        text = self.text_extractor.extract(pdf_path)
        explicit_title = self.classifier.classify_explicit_title(text)
        if explicit_title == "Копия регистрационной карточки в ЕРОКС":
            # ЕРОКС registration cards contain identifiers and dates for the
            # registered asset. They are not document requisites. Keep these
            # fields blank and mark the attachment as having no expiry.
            return ParsedDocument(
                working_title=explicit_title,
                no_expiration=True,
                validity_text="Бессрочно",
                raw_text=text,
            )
        parsed = self.ai_extractor.extract(text, self.document_types)
        fallback_parsed = self.regex_extractor.extract(text)
        is_electricity_balance_act = self._is_electricity_balance_act(text)
        is_belorusneft_water_conditions = self._is_belorusneft_water_conditions(text)
        if is_electricity_balance_act:
            parsed.issuer = "Солигорский РЭС"
            # Equipment and consumer identifiers elsewhere in the act are not
            # document numbers. This form has no independent registration number.
            parsed.document_number = ""
            parsed.issue_date = (
                self._extract_balance_act_date(text)
                or self._ocr_balance_act_date(pdf_path)
            )
            parsed.valid_until = ""
            parsed.no_expiration = True
        if is_belorusneft_water_conditions:
            # The bank details in this letterhead are not the issuer. These
            # utility conditions are issued on the Belorusneft subsidiary's
            # letterhead; use its name instead of the neighboring bank block.
            parsed.issuer = (
                "Республиканское дочернее унитарное предприятие по обеспечению "
                "нефтепродуктами «Белоруснефть-Минскоблнефтепродукт»"
            )
            first_page = text.split("--- page 2 ---", 1)[0]
            number_match = re.search(r"(?im)^.*\b№\s*(\d{1,4})\s*$", first_page)
            if number_match:
                parsed.document_number = number_match.group(1)
        explicit_expiry = self.regex_extractor._extract_explicit_valid_until(text)
        if explicit_expiry:
            # An explicit expiry phrase in the document, even when OCR noise
            # separates it from the date, takes precedence over a missing or
            # speculative AI value.
            parsed.valid_until = explicit_expiry
            parsed.no_expiration = False
        is_apz = self.classifier.classify_explicit_title(text) == "Архитектурно-планировочное задание"
        ministry_header = self.regex_extractor._extract_ministry_technical_header(text)
        if self.regex_extractor._is_ministry_technical_requirements(text) and (not ministry_header.get("document_number") or not ministry_header.get("issue_date")):
            handwritten_fields = self.ai_extractor.extract_handwritten_header_line(pdf_path, text, "Технические требования")
            ministry_header.update({key: value for key, value in handwritten_fields.items() if value})
        if ministry_header:
            parsed.document_number = ministry_header.get("document_number") or parsed.document_number
            parsed.issue_date = ministry_header.get("issue_date") or parsed.issue_date
            if fallback_parsed.issuer and (
                "Республиканский центр государственной экологической экспертизы" in fallback_parsed.issuer
                or "Узденский районный центр гигиены и эпидемиологии" in fallback_parsed.issuer
            ):
                parsed.issuer = fallback_parsed.issuer
        if self.regex_extractor._is_gai_technical_requirements(text):
            gai_fields = self.ai_extractor.extract_gai_stamp_fields(pdf_path, text)
            if gai_fields.get("issuer"):
                parsed.issuer = self.regex_extractor._clean_issuer(gai_fields["issuer"])
            if gai_fields.get("document_number"):
                parsed.document_number = re.sub(r"^№\s*", "", gai_fields["document_number"], flags=re.IGNORECASE).strip()
            if gai_fields.get("issue_date"):
                try:
                    parsed.issue_date = date.fromisoformat(gai_fields["issue_date"]).isoformat()
                except ValueError:
                    pass
        if self.regex_extractor._is_beltelecom_technical_conditions(text):
            # The issuing party is identified by the approval stamp above the
            # title; applicant and project numbers appear elsewhere in the text.
            parsed.issuer = 'РУП «Белтелеком»'
            parsed.document_number = self.regex_extractor._extract_beltelecom_number(text)
            dates = self.ai_extractor.extract_beltelecom_header_dates(pdf_path, text)
            for field in ("issue_date", "valid_until"):
                try:
                    value = date.fromisoformat(dates.get(field, ""))
                except ValueError:
                    continue
                setattr(parsed, field, value.isoformat())
            # The last page also states that these conditions are valid for
            # one year. Use that term to disambiguate the handwritten day in
            # point 2 (the OCR/vision model can confuse 03 with 05).
            if parsed.issue_date and re.search(r"действуют\s*[|l!i1]?\s*год", text, re.IGNORECASE):
                parsed.valid_until = self.regex_extractor._add_years(
                    date.fromisoformat(parsed.issue_date), 1
                ).isoformat()
            if parsed.valid_until:
                parsed.no_expiration = False
        is_minskenergo = self.regex_extractor._is_minskenergo_electrical_conditions(text)
        if is_minskenergo:
            header = self.ai_extractor.extract_minskenergo_header(pdf_path, text)
            parsed.issuer = 'Минское республиканское унитарное предприятие электроэнергетики «Минскэнерго», филиал «Столбцовские электрические сети» РУП «Минскэнерго»'
            parsed.document_number = re.sub(r"\s+", "", re.sub(r"^№\s*", "", header.get("document_number", ""), flags=re.IGNORECASE))
            if not re.fullmatch(r"\d{1,4}/\d{1,6}", parsed.document_number):
                parsed.document_number = ""
            try:
                parsed.issue_date = date.fromisoformat(header.get("issue_date", "")).isoformat()
            except ValueError:
                pass
        if is_apz:
            apz_fields = self.ai_extractor.extract_apz_handwritten_header(pdf_path, text)
            number = re.sub(r"^№\s*", "", apz_fields.get("document_number", ""), flags=re.IGNORECASE).strip().replace(",", ".")
            parsed.document_number = number if re.fullmatch(r"\d+[\-/]\d+[\-/]\d+(?:\.\d+)?", number) else ""
            handwritten_date = apz_fields.get("issue_date", "")
            try:
                parsed.issue_date = date.fromisoformat(handwritten_date).isoformat()
            except ValueError:
                parsed.issue_date = ""
            if fallback_parsed.issuer and "райисполком" in fallback_parsed.issuer.lower():
                parsed.issuer = fallback_parsed.issuer
        # A municipal executive committee's decision date is printed beside
        # its number in the heading. Prefer that date over dates cited in the
        # legal basis (which OCR/AI can mistake for the issue date).
        if (
            "районный исполнительный комитет" in text.lower()
            and "решение" in text.lower()
            and fallback_parsed.issue_date
        ):
            parsed.issue_date = fallback_parsed.issue_date
        committee_number = self.regex_extractor._extract_committee_decision_number(text)
        if committee_number:
            parsed.document_number = committee_number
        if (
            "районный исполнительный комитет" in text.lower()
            and "решение" in text.lower()
            and "районный исполнительный комитет" in fallback_parsed.issuer.lower()
        ):
            parsed.issuer = fallback_parsed.issuer
        # Generic visual-header pass for documents without an established
        # layout-specific reader. Header positions differ, but the issuer and
        # the № / issue-date pair are usually together near the top of page 1.
        # This prevents body citations, applicant IDs and validity dates from
        # being promoted by generic whole-document OCR/AI extraction.
        is_curated_header = (
            is_apz
            or is_electricity_balance_act
            or is_belorusneft_water_conditions
            or self.regex_extractor._is_gai_technical_requirements(text)
            or self.regex_extractor._is_beltelecom_technical_conditions(text)
            or is_minskenergo
            or self.regex_extractor._is_ministry_technical_requirements(text)
            or ("районный исполнительный комитет" in text.lower() and "решение" in text.lower())
        )
        header_issue_date = ""
        if not is_curated_header:
            header_fields = self.ai_extractor.extract_document_header(pdf_path, text)
            if header_fields.get("issuer"):
                issuer = self.regex_extractor._clean_issuer(
                    self.regex_extractor._prefer_russian_text(header_fields["issuer"])
                )
                if issuer:
                    parsed.issuer = issuer
            candidate_number = re.sub(
                r"^№\s*", "", header_fields.get("document_number", ""), flags=re.IGNORECASE
            ).strip()
            if candidate_number and len(candidate_number) <= 32 and re.search(r"\d", candidate_number) and not re.search(r"\s", candidate_number):
                parsed.document_number = candidate_number
            try:
                header_issue_date = date.fromisoformat(header_fields.get("issue_date", "")).isoformat()
                parsed.issue_date = header_issue_date
            except ValueError:
                pass
            if header_issue_date and self.regex_extractor._extract_duration_years(text):
                # A whole-page scan may mistake a regulation date for an
                # explicit expiry. Recompute duration-based validity from the
                # visually confirmed issue date in the header.
                calculated_expiry = self.regex_extractor._calculate_valid_until_from_duration(
                    text, header_issue_date
                )
                if calculated_expiry:
                    parsed.valid_until = calculated_expiry
                    parsed.no_expiration = False
        if not is_apz and not is_electricity_balance_act and not parsed.issue_date and fallback_parsed.issue_date:
            parsed.issue_date = fallback_parsed.issue_date
        if not is_curated_header:
            # Preserve separators read by OCR from the outgoing header. Vision
            # models sometimes merge groups such as 08-02/4045 into 08-024045.
            # Only borrow OCR separators when both readers agree on the digits;
            # OCR can confuse handwritten/low-resolution digits themselves.
            header_number = self.regex_extractor._extract_header_document_number(text)
            header_digits = re.sub(r"\D", "", header_number)
            recognized_digits = re.sub(r"\D", "", parsed.document_number or "")
            if header_number and (not recognized_digits or header_digits == recognized_digits):
                parsed.document_number = header_number
        if (self.regex_extractor._is_ministry_technical_requirements(text) or self.regex_extractor._is_gai_technical_requirements(text) or is_minskenergo) and parsed.issue_date:
            parsed.valid_until = self.regex_extractor._calculate_valid_until_from_duration(text, parsed.issue_date)
            if parsed.valid_until:
                parsed.no_expiration = False
        if not parsed.issuer and fallback_parsed.issuer:
            parsed.issuer = fallback_parsed.issuer
        if not parsed.official_title and fallback_parsed.official_title:
            parsed.official_title = fallback_parsed.official_title
        if not parsed.validity_text and fallback_parsed.validity_text:
            parsed.validity_text = fallback_parsed.validity_text
        if not parsed.note and fallback_parsed.note:
            parsed.note = fallback_parsed.note
        if fallback_parsed.valid_until and (
            not parsed.valid_until or parsed.no_expiration
        ):
            parsed.valid_until = fallback_parsed.valid_until
            parsed.no_expiration = False
        elif not parsed.validity_text and fallback_parsed.validity_text:
            parsed.validity_text = fallback_parsed.validity_text
            parsed.no_expiration = fallback_parsed.no_expiration
        explicit_title = self.classifier.classify_explicit_title(text)
        rule_title = self.classifier.classify_by_rule(text, parsed.official_title)
        if explicit_title:
            parsed.working_title = explicit_title
            parsed.official_title = explicit_title
        elif rule_title:
            parsed.working_title = rule_title
            if is_electricity_balance_act:
                parsed.official_title = rule_title
        elif not parsed.working_title or parsed.working_title == "Неопределенный документ":
            parsed.working_title = self.classifier.classify(text, parsed.official_title)
        if self._should_use_classified_title(parsed.official_title, parsed.working_title):
            parsed.official_title = parsed.working_title
        letter_subject = self._extract_standalone_letter_subject(text)
        if letter_subject:
            letter_title = f"Письмо «{letter_subject}»"
            parsed.working_title = letter_title
            if not self._title_is_explicit(parsed.official_title, text):
                parsed.official_title = letter_title
        elif self._is_untitled_outgoing_letter(text, parsed):
            letter_title = self._outgoing_letter_title(parsed.issuer)
            parsed.working_title = letter_title
            if not self._title_is_explicit(parsed.official_title, text):
                parsed.official_title = letter_title
        parsed.issuer = normalize_organization_forms(parsed.issuer)
        # Protocol requisites sit directly below their standalone heading;
        # an electronic registration stamp above it belongs to a different record.
        protocol = re.search(
            r"(?:^|\n)[ \t]*П[ \t]*Р[ \t]*О[ \t]*Т[ \t]*О[ \t]*К[ \t]*О[ \t]*Л[ \t]*\n"
            r"[ \t]*(\d{2}[./-]\d{2}[./-]\d{4})[ \t]*№[ \t]*([\w/-]+)",
            text, re.IGNORECASE,
        )
        if protocol:
            protocol_date = self.regex_extractor._parse_date(protocol.group(1))
            if protocol_date:
                parsed.issue_date = protocol_date.isoformat()
                parsed.document_number = protocol.group(2)
                parsed.valid_until = (
                    self.regex_extractor._extract_explicit_valid_until(text)
                    or self.regex_extractor._calculate_valid_until_from_duration(text, parsed.issue_date)
                )
                parsed.no_expiration = not bool(parsed.valid_until)
                if parsed.no_expiration:
                    parsed.validity_text = ""
        # Whole-document extraction can turn a table heading such as “№ п/п”
        # or nearby OCR noise into a letter-only document number. A document
        # identifier needs at least one digit; otherwise leave the field blank.
        if parsed.document_number and not re.search(r"\d", parsed.document_number):
            parsed.document_number = ""
        parsed.raw_text = text
        from app.services.document_titles import clean_document_name
        parsed.working_title = clean_document_name(parsed.working_title, parsed.issuer)
        parsed.official_title = clean_document_name(parsed.official_title, parsed.issuer)
        return parsed

    @staticmethod
    def _is_electricity_balance_act(text: str) -> bool:
        first_page = (text or "").split("--- page 2 ---", 1)[0].casefold()
        normalized = re.sub(r"\s+", " ", first_page).replace("ё", "е")
        return (
            "разграничения балансовой принадлежности" in normalized
            and ("электрических сетей" in normalized or "электросетей" in normalized)
            and "эксплуатационной ответственности сторон" in normalized
        )

    @staticmethod
    def _extract_balance_act_date(text: str) -> str:
        first_page = (text or "").split("--- page 2 ---", 1)[0]
        header = "\n".join(first_page.splitlines()[:50])
        return DocumentProcessingPipeline._parse_balance_act_date(header)

    def _ocr_balance_act_date(self, pdf_path: Path) -> str:
        """OCR the handwritten date at the upper-right of the first-page act header."""
        try:
            import pypdfium2 as pdfium
            import pytesseract
            from PIL import ImageOps

            pdf = pdfium.PdfDocument(str(pdf_path))
            if not len(pdf):
                return ""
            self.text_extractor._ensure_tesseract_languages(pytesseract)
            page = pdf[0].render(scale=8.33).to_pil().convert("RGB")
            width, height = page.size
            crops = (
                page.crop((int(width * 0.60), int(height * 0.02), width, int(height * 0.20))),
                page.crop((int(width * 0.50), 0, width, int(height * 0.27))),
            )
            for crop in crops:
                image = ImageOps.autocontrast(ImageOps.grayscale(crop))
                for page_mode in (6, 11, 7):
                    recognized = pytesseract.image_to_string(
                        image,
                        lang=self.text_extractor.tesseract_lang,
                        config=f"--oem 1 --psm {page_mode}",
                    )
                    parsed_date = self._parse_balance_act_date(recognized)
                    if parsed_date:
                        return parsed_date
        except Exception:
            return ""
        return ""

    @staticmethod
    def _parse_balance_act_date(text: str) -> str:
        months = {
            "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
            "мая": 5, "июня": 6, "июля": 7, "августа": 8,
            "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
        }
        normalized = (text or "").casefold().replace("ё", "е")
        match = re.search(
            r"(?<!\d)([0-3]?\d)\s+(января|февраля|марта|апреля|мая|июня|июля|"
            r"августа|сентября|октября|ноября|декабря)\s+((?:19|20)\d{2})",
            normalized,
        )
        if match:
            try:
                return date(int(match.group(3)), months[match.group(2)], int(match.group(1))).isoformat()
            except ValueError:
                return ""
        match = re.search(r"(?<!\d)([0-3]?\d)[./-]([01]?\d)[./-]((?:19|20)\d{2})(?!\d)", normalized)
        if match:
            try:
                return date(int(match.group(3)), int(match.group(2)), int(match.group(1))).isoformat()
            except ValueError:
                return ""
        return ""

    @staticmethod
    def _is_belorusneft_water_conditions(text: str) -> bool:
        first_page = (text or "").split("--- page 2 ---", 1)[0].casefold()
        normalized = re.sub(r"\s+", " ", first_page).replace("ё", "е")
        return (
            "на водоснабжение и канализацию объекта" in normalized
            and "республиканское дочернее унитарное" in normalized
            and "белоруснефть" in normalized
        )

    @staticmethod
    def _is_untitled_outgoing_letter(text: str, parsed: ParsedDocument) -> bool:
        first_page = text.split("--- page 2 ---", 1)[0]
        if not parsed.issuer or not parsed.document_number or not parsed.issue_date:
            return False
        has_letter_action = re.search(
            r"\b(?:сообщает|сообщаем|просит|просим|информирует|информируем|"
            r"направляет|направляем|уведомляет|уведомляем|рассмотрев ваше письмо)\b",
            first_page,
            re.IGNORECASE,
        )
        return bool(has_letter_action and not DocumentProcessingPipeline._title_is_explicit(parsed.working_title, first_page))

    @staticmethod
    def _extract_standalone_letter_subject(text: str) -> str:
        """Read a short subject heading from the first page of a letter."""
        first_page = text.split("--- page 2 ---", 1)[0]
        if "--- page 1 ---" in first_page:
            first_page = first_page.split("--- page 1 ---", 1)[1]
        if not re.search(
            r"\b(?:рассмотрев\s+(?:ваше\s+)?письмо|сообщает|сообщаем|просит|просим|"
            r"информирует|информируем|направляет|направляем|уведомляет|уведомляем)\b",
            first_page,
            re.IGNORECASE,
        ):
            return ""

        lines = [
            re.sub(r"\s+", " ", line).strip(" \t-*•:—–")
            for line in first_page.splitlines()[:70]
        ]
        for index, line in enumerate(lines):
            if not re.match(r"^(?:о|об|по вопросу|касательно)\s+\S", line, re.IGNORECASE):
                continue
            parts = [line]
            for continuation in lines[index + 1:index + 3]:
                if not continuation or not re.match(r"^[а-яё]", continuation):
                    break
                parts.append(continuation)
            subject = re.sub(r"\s+", " ", " ".join(parts)).strip(" .;:—–-«»\"")
            if 4 <= len(subject) <= 180:
                return subject
        return ""

    @staticmethod
    def _title_is_explicit(title: str, text: str) -> bool:
        """Accept a title only when it appears as a short, standalone heading."""
        normalized_title = DocumentClassifier._normalize(title or "")
        if not normalized_title:
            return False
        first_page = text.split("--- page 2 ---", 1)[0]
        for line in first_page.splitlines()[:35]:
            cleaned = line.strip(" \t -*•")
            normalized_line = DocumentClassifier._normalize(cleaned)
            if not normalized_line or len(cleaned) > 180:
                continue
            if normalized_title == normalized_line and not re.search(r"[.!?;]", cleaned):
                return True
        return False

    @staticmethod
    def _outgoing_letter_title(issuer: str) -> str:
        if re.search(r"узденск\w* районн\w* отдел\w* по чрезвычайным ситуациям", issuer or "", re.IGNORECASE):
            return "Письмо Узденского РОЧС"
        issuer = re.sub(r"\s+", " ", (issuer or "").strip())
        return f"Письмо {issuer}" if issuer else "Письмо"

    @staticmethod
    def _should_use_classified_title(official_title: str, working_title: str) -> bool:
        if not working_title or working_title == "Неопределенный документ":
            return False
        normalized = " ".join((official_title or "").upper().split())
        generic_titles = {
            "",
            "ТЕХНИЧЕСКИЕ ТРЕБОВАНИЯ",
            "ТЕХНИЧЕСКИЕ УСЛОВИЯ",
            "ТУ",
            "АКТ",
            "ПИСЬМО",
            "РЕШЕНИЕ",
            "ПРОТОКОЛ",
            "ВЕДОМОСТЬ",
            "СПРАВКА",
            "СВИДЕТЕЛЬСТВО",
        }
        return normalized in generic_titles
