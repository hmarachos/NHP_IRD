from pathlib import Path
import re


class PdfTextExtractor:
    def __init__(self, *, tesseract_lang: str = "rus+eng", dpi: int = 300):
        self.tesseract_lang = tesseract_lang
        self.dpi = dpi

    def extract(self, pdf_path: Path, *, correspondence: bool = False) -> str:
        if pdf_path.suffix.lower() != ".pdf":
            return self._extract_image(pdf_path)
        self._enforce_page_limit(pdf_path)
        text = self._extract_embedded_text(pdf_path)
        if self._has_enough_text(text):
            if correspondence or self._is_correspondence(text):
                return self._prepend_correspondence_header(pdf_path, text)
            return text
        text = self._extract_with_ocr(pdf_path)
        if correspondence or self._is_correspondence(text):
            return self._prepend_correspondence_header(pdf_path, text)
        return text

    @staticmethod
    def _enforce_page_limit(pdf_path: Path) -> None:
        from django.conf import settings
        import pypdfium2 as pdfium

        limit = int(getattr(settings, "OCR_MAX_PAGES", 100))
        if limit <= 0:
            return
        pdf = pdfium.PdfDocument(str(pdf_path))
        try:
            page_count = len(pdf)
        finally:
            pdf.close()
        if page_count > limit:
            raise ValueError(
                f"В файле {page_count} страниц; обработка ограничена {limit}. "
                "Разделите файл на несколько частей и загрузите их отдельно."
            )

    def _prepend_correspondence_header(self, pdf_path: Path, text: str) -> str:
        header = self._extract_correspondence_header(pdf_path)
        if not header:
            return text
        return f"--- letterhead ---\n{header}\n--- document body ---\n{text}"

    @staticmethod
    def _is_correspondence(text: str) -> bool:
        return bool(re.search(
            r"\b(?:письм\w*|просит|просим|сообщает|сообщаем|информирует|информируем|направляет|направляем|уведомляет|уведомляем)\b",
            text,
            re.IGNORECASE,
        ))

    @staticmethod
    def _has_numbered_date(text: str) -> bool:
        flattened = re.sub(r"\s+", " ", text or "")
        date = r"(?:[0-3]?\d[./-][01]?\d[./-](?:19|20)\d{2}|(?:19|20)\d{2}[./-][01]?\d[./-][0-3]?\d)"
        number = r"(?:№|N(?:o|º|°)?)\s*[\wА-Яа-яЁё./\\-]{1,35}"
        return bool(
            re.search(rf"{number}.{{0,100}}?{date}", flattened, re.IGNORECASE)
            or re.search(rf"{date}.{{0,70}}?{number}", flattened, re.IGNORECASE)
        )

    def _extract_correspondence_header(self, pdf_path: Path) -> str:
        """OCR the first-page letterhead strip when the PDF text layer omits it."""
        try:
            import pypdfium2 as pdfium
            import pytesseract
            from PIL import ImageOps

            pdf = pdfium.PdfDocument(str(pdf_path))
            if not len(pdf):
                return ""
            image = pdf[0].render(scale=self.dpi / 72).to_pil().convert("RGB")
            width, height = image.size
            header_image = image.crop((0, 0, width, int(height * 0.30)))
            header_image = ImageOps.autocontrast(ImageOps.grayscale(header_image))
            candidates = []
            for page_mode in (6, 11):
                text = pytesseract.image_to_string(
                    header_image,
                    lang=self.tesseract_lang,
                    config=f"--oem 1 --psm {page_mode} -c preserve_interword_spaces=1",
                ).strip()
                if text:
                    score = (100 if self._has_numbered_date(text) else 0) + min(len(text), 500) / 100
                    candidates.append((score, text))
            if candidates:
                return max(candidates, key=lambda candidate: candidate[0])[1]
        except Exception:
            # Letterhead OCR is a supplement; the embedded text remains usable
            # if this optional targeted pass cannot run.
            return ""
        return ""

    def _extract_embedded_text(self, pdf_path: Path) -> str:
        try:
            from pypdf import PdfReader
        except ImportError:
            return ""

        try:
            reader = PdfReader(str(pdf_path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n\n".join(
                f"--- page {index} ---\n{text.strip()}"
                for index, text in enumerate(pages, start=1)
            ).strip()
        except Exception:
            return ""

    def _extract_with_ocr(self, pdf_path: Path) -> str:
        try:
            import pypdfium2 as pdfium
            import pytesseract
            from PIL import ImageFilter, ImageOps
        except ImportError as exc:
            raise RuntimeError(
                "Для сканированных PDF установите зависимости OCR: pypdfium2, pytesseract, Pillow."
            ) from exc

        self._ensure_tesseract_languages(pytesseract)

        pdf = pdfium.PdfDocument(str(pdf_path))
        scale = self.dpi / 72
        pages_text: list[str] = []

        for index in range(len(pdf)):
            page = pdf[index]
            bitmap = page.render(scale=scale)
            image = bitmap.to_pil().convert("RGB")
            image = ImageOps.grayscale(image)
            image = ImageOps.autocontrast(image)
            image = image.filter(ImageFilter.MedianFilter(size=3))
            image = image.filter(ImageFilter.SHARPEN)
            image = image.point(lambda value: 255 if value > 175 else 0)
            try:
                text = pytesseract.image_to_string(
                    image,
                    lang=self.tesseract_lang,
                    config="--oem 1 --psm 6 -c preserve_interword_spaces=1",
                )
            except pytesseract.TesseractError as exc:
                message = str(exc)
                if "Failed loading language" in message or "Error opening data file" in message:
                    raise RuntimeError(
                        "Tesseract не нашел языковой пакет для OCR. "
                        f"Запрошен язык '{self.tesseract_lang}'. Для русских PDF установите "
                        "tesseract-lang и используйте TESSERACT_LANG=rus+eng."
                    ) from exc
                raise
            pages_text.append(f"--- page {index + 1} ---\n{text.strip()}")

        return "\n\n".join(pages_text).strip()

    def _extract_image(self, image_path: Path) -> str:
        try:
            import pytesseract
            from PIL import Image, ImageEnhance, ImageFilter, ImageOps
            if image_path.suffix.lower() in {".heic", ".heif"}:
                import pillow_heif
                pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise RuntimeError("Для распознавания фото нужны Pillow, pytesseract и pillow-heif.") from exc

        self._ensure_tesseract_languages(pytesseract)
        try:
            with Image.open(image_path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((3200, 3200), Image.Resampling.LANCZOS)
            image = ImageOps.grayscale(image)
            image = ImageOps.autocontrast(image)
            image = ImageEnhance.Sharpness(image).enhance(1.4)
            image = image.filter(ImageFilter.MedianFilter(size=3))
            return pytesseract.image_to_string(
                image,
                lang=self.tesseract_lang,
                config="--oem 1 --psm 6 -c preserve_interword_spaces=1",
            ).strip()
        except pytesseract.TesseractError as exc:
            message = str(exc)
            if "Failed loading language" in message or "Error opening data file" in message:
                raise RuntimeError(
                    "Tesseract не нашел языковой пакет для OCR. Для русских фото нужен rus+eng."
                ) from exc
            raise
        except Exception as exc:
            raise RuntimeError("Не удалось открыть фотографию для распознавания.") from exc

    def _ensure_tesseract_languages(self, pytesseract) -> None:
        available = set(pytesseract.get_languages(config=""))
        requested = {
            language
            for language in self.tesseract_lang.replace(",", "+").split("+")
            if language and language != "osd"
        }
        missing = sorted(requested - available)
        if missing:
            raise RuntimeError(
                "OCR настроен на русский язык, но Tesseract не нашел языковой пакет: "
                f"{', '.join(missing)}. Установите tesseract-lang и используйте "
                "TESSERACT_LANG=rus+eng. Без rus.traineddata русский текст будет "
                "распознаваться как латиница."
            )

    @staticmethod
    def _has_enough_text(text: str) -> bool:
        letters = [char for char in text if char.isalpha()]
        return len(letters) >= 200
