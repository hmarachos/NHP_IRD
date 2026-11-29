import re
from difflib import SequenceMatcher


RULES = (
    (
        "Акт разграничения балансовой принадлежности электрических сетей и эксплуатационной ответственности сторон",
        (
            "разграничения балансовой принадлежности электрических сетей",
            "эксплуатационной ответственности сторон",
        ),
    ),
    (
        "Технические требования уполномоченных государственных органов и учреждений, осуществляющие государственный санитарный надзор",
        ("санитар", "гигиен", "эпидемиолог", "центр гигиены", "санитарно-гигиенической экспертизы"),
    ),
    (
        'Технические требования Государственного учреждения образования "Республиканский центр государственной экологической экспертизы, подготовки, повышения квалификации и переподготовки кадров" Министерства природных ресурсов и охраны окружающей среды',
        ("экологической экспертизы", "минприроды", "природных ресурсов", "охраны окружающей среды"),
    ),
    (
        "Технические требования Государственной автомобильной инспекции Министерства внутренних дел",
        ("государственная автомобильная инспекция", "гаи", "мвд", "дорожного движения"),
    ),
    (
        "Технические требования органов государственного надзора за деятельностью по защите населения и территорий от чрезвычайных ситуаций и гражданской обороны",
        ("чрезвычайных ситуаций", "гражданской обороны", "мчс", "пожарной безопасности"),
    ),
    (
        "Технические требования владельца местной автомобильной дороги",
        ("владелец местной автомобильной дороги", "местной автомобильной дороги"),
    ),
    (
        "Технические требования на проектирование инженерных коммуникаций в пределах контролируемой зоны автодороги",
        ("контролируемой зоны автодороги", "инженерных коммуникаций в пределах"),
    ),
    (
        "Технические требования на обращение с ТКО",
        ("тко", "твердых коммунальных отход", "обращение с отход"),
    ),
    (
        "Технические условия на водоснабжение и канализацию объекта",
        ("на водоснабжение и канализацию объекта", "водоснабжение стройплощадки осуществить"),
    ),
    (
        "Технические условия на присоединение к системе водоснабжения и водоотведения",
        ("присоединение к системе водоснабжения", "водоснабжения и водоотведения"),
    ),
    (
        "Технические условия на присоединение к дождевой канализации",
        ("дождевая канализация", "дождевой канализации"),
    ),
    (
        "Технические условия на присоединение электроустановок потребителя к электрической сети",
        ("электроустановок потребителя", "электрической сети", "электроснабжение"),
    ),
    (
        'Технические условия на инженерно-техническое обеспечение объекта РУП "Белтелеком"',
        ("белтелеком", "инженерно-техническое обеспечение"),
    ),
    (
        'Технические условия на проектирование РУП "Белдорсвязь"',
        ("белдорсвязь",),
    ),
    (
        'Технические условия на проектирование УП "Мингаз"',
        ("мингаз", "газоснабжение"),
    ),
    (
        'Технические условия КУП "Минскоблдорстрой" как балансодержателя улично-дорожной сети',
        ("минскоблдорстрой", "улично-дорожной сети"),
    ),
    (
        "ТУ на электроснабжение строительной площадки",
        ("электроснабжение строительной площадки",),
    ),
    (
        "ТУ на водоснабжение и водоотведение строительной площадки",
        ("водоснабжение и водоотведение строительной площадки",),
    ),
    (
        "Технические условия на благоустройство",
        (
            "технические условия на благоустройство",
            "технические условия по благоустройству",
            "технические условия для благоустройства",
        ),
    ),
)


class DocumentClassifier:
    def __init__(self, document_types: list[str]):
        self.document_types = document_types

    def classify(self, text: str, official_title: str = "") -> str:
        explicit_title = self.classify_explicit_title(text)
        if explicit_title:
            return explicit_title
        haystack = self._normalize(f"{official_title}\n{text[:8000]}")
        rule_match = self._classify_by_rules(haystack)
        if rule_match:
            return rule_match

        best_title = ""
        best_score = 0.0

        for doc_type in self.document_types:
            candidate = self._normalize(doc_type)
            direct_score = 1.0 if candidate in haystack else 0.0
            token_score = self._token_score(candidate, haystack)
            fuzzy_score = SequenceMatcher(None, candidate, haystack[:600]).ratio()
            score = max(direct_score, token_score, fuzzy_score)
            if score > best_score:
                best_title = doc_type
                best_score = score

        return best_title if best_score >= 0.28 else "Неопределенный документ"

    def classify_by_rule(self, text: str, official_title: str = "") -> str:
        """Return a deterministic explicit-marker match, without fuzzy fallback."""
        explicit_title = self.classify_explicit_title(text)
        if explicit_title:
            return explicit_title
        return self._classify_by_rules(self._normalize(f"{official_title}\n{text[:8000]}"))

    def classify_explicit_title(self, text: str) -> str:
        """Recognize a clearly printed document title near the start of page one."""
        first_page = text.split("--- page 2 ---", 1)[0]
        title_area = self._normalize("\n".join(first_page.splitlines()[:35])[:2400])
        apz = "Архитектурно-планировочное задание"
        if apz in self.document_types and "архитектурно планировочное задание" in title_area:
            return apz
        eroks = "Копия регистрационной карточки в ЕРОКС"
        if eroks in self.document_types and any(
            marker in title_area
            for marker in (
                "регистрационная карточка окс",
                "регистрационная карточка okc",
                "регистрационная карточка 0кс",
                "регистрационная карточка объекта капитального строительства",
            )
        ):
            return eroks
        # OCR often confuses the Cyrillic О in ОКС with a zero or drops
        # characters in the heading; the distinctive second word still helps.
        if eroks in self.document_types and "регистрационная карточка" in title_area and any(
            marker in title_area for marker in ("окс", "okc", "0кс")
        ):
            return eroks
        return ""

    def _classify_by_rules(self, haystack: str) -> str:
        # Prefer the most specific rule: broad markers such as "ТКО" may
        # appear in unrelated surrounding text or OCR noise.
        for title, markers in sorted(RULES, key=lambda rule: max(map(len, rule[1])), reverse=True):
            if title in self.document_types and any(self._normalize(marker) in haystack for marker in markers):
                return title
        return ""

    @staticmethod
    def _normalize(value: str) -> str:
        value = value.lower().replace("ё", "е")
        value = re.sub(r"[^а-яa-z0-9]+", " ", value)
        return re.sub(r"\s+", " ", value).strip()

    @staticmethod
    def _token_score(candidate: str, haystack: str) -> float:
        tokens = [token for token in candidate.split() if len(token) > 3]
        if not tokens:
            return 0.0
        matched = sum(1 for token in tokens if token in haystack)
        return matched / len(tokens)
