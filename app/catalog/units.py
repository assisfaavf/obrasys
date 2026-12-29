import unicodedata

# Canonical unit definitions ordered by construction/MEP usage frequency (most common first).
# Tuple: (canonical_code, full_pt_br_name, display_order)
CANONICAL_UNITS: tuple[tuple[str, str, int], ...] = (
    ("un", "Unidade", 10),
    ("m", "Metro", 20),
    ("vr", "Vara", 30),
    ("kg", "Quilograma", 40),
    ("m²", "Metro quadrado", 50),
    ("m³", "Metro cúbico", 55),
    ("L", "Litro", 60),
    ("rl", "Rolo", 70),
    ("cx", "Caixa", 75),
    ("par", "Par", 80),
    ("gl", "Galão", 90),
    ("tb", "Tubo", 100),
    ("nv", "Novelo", 110),
    ("cj", "Conjunto", 120),
    ("jg", "Jogo", 125),
    ("kt", "Kit", 130),
    ("sc", "Saco", 135),
    ("lt", "Lata", 140),
    ("bd", "Balde", 145),
)

# Maps normalized raw unit codes/aliases to canonical SI / standard PT-BR codes.
UNIT_CODE_ALIASES: dict[str, str] = {
    "un": "un",
    "und": "un",
    "unid": "un",
    "unidade": "un",
    "unidades": "un",
    "ud": "un",
    "pc": "un",
    "pç": "un",
    "pec": "un",
    "peca": "un",
    "pecas": "un",
    "m": "m",
    "mt": "m",
    "mts": "m",
    "metro": "m",
    "metros": "m",
    "vr": "vr",
    "vara": "vr",
    "varas": "vr",
    "br": "vr",
    "brs": "vr",
    "barra": "vr",
    "barras": "vr",
    "kg": "kg",
    "kilo": "kg",
    "quilo": "kg",
    "quilograma": "kg",
    "m2": "m²",
    "m²": "m²",
    "metro quadrado": "m²",
    "m3": "m³",
    "m³": "m³",
    "metro cubico": "m³",
    "l": "L",
    "lt": "L",
    "ltr": "L",
    "litro": "L",
    "litros": "L",
    "rl": "rl",
    "rolo": "rl",
    "rolos": "rl",
    "cx": "cx",
    "caixa": "cx",
    "caixas": "cx",
    "pa": "par",
    "par": "par",
    "pares": "par",
    "gl": "gl",
    "galao": "gl",
    "galoes": "gl",
    "tb": "tb",
    "tubo": "tb",
    "bisnaga": "tb",
    "nv": "nv",
    "novelo": "nv",
    "cj": "cj",
    "conjunto": "cj",
    "jg": "jg",
    "jogo": "jg",
    "kt": "kt",
    "kit": "kt",
    "sc": "sc",
    "saco": "sc",
    "bd": "bd",
    "balde": "bd",
}

CANONICAL_UNIT_META: dict[str, tuple[str, int]] = {
    code.casefold(): (name, order) for code, name, order in CANONICAL_UNITS
}


def _norm_unit_token(raw: str) -> str:
    text = unicodedata.normalize("NFKD", str(raw or "").strip())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().strip()


def canonical_unit_code(raw: str) -> str:
    token = _norm_unit_token(raw)
    if not token:
        return ""
    if token in UNIT_CODE_ALIASES:
        return UNIT_CODE_ALIASES[token]
    return str(raw or "").strip()


def default_unit_order(code: str) -> int:
    canonical = canonical_unit_code(code)
    meta = CANONICAL_UNIT_META.get(canonical.casefold())
    if meta:
        return meta[1]
    return 200


def default_unit_name(code: str, fallback: str = "") -> str:
    canonical = canonical_unit_code(code)
    meta = CANONICAL_UNIT_META.get(canonical.casefold())
    if meta:
        return meta[0]
    return (fallback or code or "").strip()
