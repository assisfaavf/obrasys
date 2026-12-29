import re
import unicodedata
from collections.abc import Iterable

from catalog.units import canonical_unit_code

# Ordered (pattern, item_type, default_category) rules tuned for construction/MEP catalogs.
ITEM_TYPE_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\b(?:disjuntor|minidisjuntor|dj)\b"), "Disjuntor", "Elétrica"),
    (re.compile(r"\b(?:idr|ddr|dps|dr)\b"), "Proteção Elétrica", "Elétrica"),
    (re.compile(r"\b(?:cabo|cabos|cordoalha)\b"), "Cabo", "Elétrica"),
    (re.compile(r"\b(?:fio|fios)\b"), "Fio", "Elétrica"),
    (re.compile(r"\b(?:eletroduto|conduite|conduíte|garganta)\b"), "Eletroduto", "Elétrica"),
    (re.compile(r"\b(?:eletrocalha|perfilado|leito)\b"), "Eletrocalha/Perfilado", "Eletrocalhas e Perfis"),
    (re.compile(r"\b(?:barramento|pente)\b"), "Barramento", "Elétrica"),
    (re.compile(r"\b(?:quadro|qdc|qdg|qdl|painel)\b"), "Quadro", "Quadros e Caixas"),
    (re.compile(r"\b(?:caixa|cx)\b"), "Caixa", "Quadros e Caixas"),
    (re.compile(r"\b(?:tomada)\b"), "Tomada", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:interruptor|pulsador|dimmer)\b"), "Interruptor", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:luminaria|lampada|refletor|plafon|spot|arandela|led)\b"), "Lâmpada/Luminária", "Luminárias"),
    (re.compile(r"\b(?:conector|wago|borne|derivador)\b"), "Conector", "Elétrica"),
    (re.compile(r"\b(?:terminal|ilh[oó]s|sapata)\b"), "Terminal", "Elétrica"),
    (re.compile(r"\b(?:fita\s+isolante|fita\s+alta\s+fusao)\b"), "Fita", "Elétrica"),
    (re.compile(r"\b(?:fita)\b"), "Fita", ""),
    (re.compile(r"\b(?:tubo|tubos|cano)\b"), "Tubo", "Hidrossanitário"),
    (re.compile(r"\b(?:joelho)\b"), "Joelho", "Hidrossanitário"),
    (re.compile(r"\b(?:cotovelo)\b"), "Cotovelo", "Hidrossanitário"),
    (re.compile(r"\b(?:te\s+de|te\s+soldavel|te\s+roscavel|te\s+reducao|te\s+esgoto|te\s+\d|te$)\b"), "Tê", "Hidrossanitário"),
    (re.compile(r"\b(?:luva)\b"), "Luva", "Hidrossanitário"),
    (re.compile(r"\b(?:curva)\b"), "Curva", "Hidrossanitário"),
    (re.compile(r"\b(?:bucha)\b"), "Bucha", "Hidrossanitário"),
    (re.compile(r"\b(?:adaptador)\b"), "Adaptador", "Hidrossanitário"),
    (re.compile(r"\b(?:niple|nipel)\b"), "Niple", "Hidrossanitário"),
    (re.compile(r"\b(?:uniao)\b"), "União", "Hidrossanitário"),
    (re.compile(r"\b(?:registro)\b"), "Registro", "Hidrossanitário"),
    (re.compile(r"\b(?:valvula)\b"), "Válvula", "Hidrossanitário"),
    (re.compile(r"\b(?:sifao|ralo|torneira|engate|ducha|chuveiro|bacia|lavatorio|cuba)\b"), "Louças/Metais", "Louças e Metais"),
    (re.compile(r"\b(?:adesivo|cola|solucao\s+limpadora|vedarosca|veda\s+rosca)\b"), "Adesivo/Selante", "Hidrossanitário"),
    (re.compile(r"\b(?:parafuso|porca|arruela|chumbador|barra\s+roscada)\b"), "Parafuso/Fixação", "Fixação"),
    (re.compile(r"\b(?:abracadeira|suporte|grampo|clipe)\b"), "Abraçadeira/Suporte", "Fixação"),
    (re.compile(r"\b(?:tinta|esmalte|fundo|zarcao|solvente|thinner|thiner|primer)\b"), "Tinta/Solvente", "Pintura"),
    (re.compile(r"\b(?:hidrante|sprinkler|extintor|mangueira\s+incendio|esguicho)\b"), "Incêndio", "Incêndio"),
)

CATEGORY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:spda|para\s*raio|haste\s+aterramento|cordoalha)\b"), "SPDA"),
    (re.compile(r"\b(?:corta\s*fogo|incendio|hidrante|sprinkler|extintor|sci)\b"), "Incêndio"),
    (re.compile(r"\b(?:ferro\s+galvanizado|aco\s+galvanizado|galvanizad[oa])\b"), "Ferro Galvanizado"),
    (re.compile(r"\b(?:multicamada|pex|cobre)\b"), "Multicamada e Cobre"),
    (re.compile(r"\b(?:pvc|cpvc|ppr|esgoto|soldavel|agua\s+fria|agua\s+quente)\b"), "PVC"),
    (re.compile(r"\b(?:eletric[oa]|disjuntor|cabo\s+flexivel|cabo\s+unipolar|cabo\s+pp|eletroduto|barramento)\b"), "Elétrica"),
)

DEFAULT_KNOWN_BRANDS: tuple[str, ...] = (
    "TIGRE",
    "AMANCO",
    "KRONA",
    "COBRECOM",
    "SOPRANO",
    "SCHNEIDER",
    "STECK",
    "SIEMENS",
    "ABB",
    "WEG",
    "TRAMONTINA",
    "DECA",
    "DOCOL",
    "LORENZETTI",
    "ALUMBRA",
    "PIAL",
    "LEGRAND",
    "INTELBRAS",
    "WAGO",
    "WETZEL",
    "HILTI",
    "AVANT",
    "BRUM",
    "CEMEC",
    "COPPERLINE",
    "INTELLI",
    "ROMAZI",
    "CORFIO",
    "SIL",
    "PRYSMIAN",
    "FORTLEV",
    "FABRIMAR",
    "STRAHL",
    "MARGIRIUS",
    "FAME",
    "PLASBOHN",
    "SCOTCH",
    "3M",
    "GE",
)

FAB_PATTERN = re.compile(
    r"(?:^|[,;\s(])(?:FAB(?:RICANTE)?\.?|MARCA)\s*[:.]?\s*([A-Za-z0-9À-ÿ][A-Za-z0-9À-ÿ&/.\- ]{1,40})",
    re.IGNORECASE,
)


def _strip_accents_lower(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    without_marks = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_marks).strip().lower()


def _detect_brand(description: str, known_brands: Iterable[str] = ()) -> str:
    raw = str(description or "").strip()
    if not raw:
        return ""

    # 1. Explicit FAB. / MARCA hint in description
    fab_match = FAB_PATTERN.search(raw)
    if fab_match:
        candidate = fab_match.group(1).strip(" .,;-)")
        candidate = re.split(r"[,;/()]", candidate, maxsplit=1)[0].strip()
        if candidate and candidate.lower() not in {"sem marca", "n/a", "nao informado"}:
            return candidate.upper() if len(candidate) <= 18 else candidate.title()

    # 2. Match against known construction/MEP brands (longest first to avoid partial hits)
    norm_desc = _strip_accents_lower(raw)
    candidates_by_norm: dict[str, str] = {}
    for brand in list(DEFAULT_KNOWN_BRANDS) + list(known_brands or ()):
        clean = str(brand or "").strip()
        if not clean:
            continue
        norm_b = _strip_accents_lower(clean)
        if not norm_b or norm_b in {"sem marca", "qa", "outros", "diversos"} or len(norm_b) < 2:
            continue
        candidates_by_norm.setdefault(norm_b, clean.upper() if clean.isupper() else clean)

    for norm_b in sorted(candidates_by_norm.keys(), key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(norm_b)}(?![a-z0-9])", norm_desc):
            return candidates_by_norm[norm_b]
    return ""


def _infer_unit_from_text(norm_desc: str) -> str:
    if re.search(r"\b(?:cabo|fio|eletroduto\s+corrugado|mangueira)\b", norm_desc):
        return "m"
    if re.search(r"\b(?:vara|barra\s+6m|tubo\s+.*(?:3m|6m))\b", norm_desc):
        return "vr"
    if re.search(r"\b(?:galao)\b", norm_desc):
        return "gl"
    if re.search(r"\b(?:rolo)\b", norm_desc):
        return "rl"
    if re.search(r"\b(?:litro|litros)\b", norm_desc):
        return "L"
    if re.search(r"\b(?:kg|quilo|quilograma)\b", norm_desc):
        return "kg"
    return ""


def infer_material_attributes(
    description: str,
    *,
    raw_unit: str = "",
    known_brands: Iterable[str] = (),
) -> dict[str, str]:
    raw_desc = str(description or "").strip()
    norm_desc = _strip_accents_lower(raw_desc)

    unit_code = canonical_unit_code(raw_unit) if raw_unit else ""
    if not unit_code and norm_desc:
        unit_code = _infer_unit_from_text(norm_desc)

    item_type = ""
    default_category = ""
    for pattern, detected_type, fallback_cat in ITEM_TYPE_RULES:
        if pattern.search(norm_desc):
            item_type = detected_type
            default_category = fallback_cat
            break

    category = ""
    for pattern, detected_cat in CATEGORY_RULES:
        if pattern.search(norm_desc):
            category = detected_cat
            break
    if not category:
        category = default_category

    brand = _detect_brand(raw_desc, known_brands=known_brands)

    return {
        "name": raw_desc,
        "unit_code": unit_code,
        "item_type": item_type,
        "category": category,
        "brand": brand,
    }
