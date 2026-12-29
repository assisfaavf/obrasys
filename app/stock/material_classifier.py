import re
import unicodedata
from collections.abc import Iterable

from catalog.units import canonical_unit_code

# Ordered (pattern, item_type, default_category) rules built from real Obrasys invoices & catalogs.
ITEM_TYPE_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    # Electrical protection & distribution
    (re.compile(r"\b(?:disjuntor|minidisjuntor|dj)\b"), "Disjuntor", "Elétrica"),
    (re.compile(r"\b(?:idr|ddr|dps|drs|dr)\b"), "Proteção Elétrica", "Elétrica"),
    (re.compile(r"\b(?:fusivel|elo\s+fusivel|elo\b)"), "Fusível", "Elétrica"),
    (re.compile(r"\b(?:transformador|trafo)\b"), "Transformador", "Elétrica"),
    (re.compile(r"\b(?:para[\s-]?raio|captor|haste\s+aterramento|haste\b)"), "Para-raio/Haste", "SPDA"),
    (re.compile(r"\b(?:isolador)\b"), "Isolador", "Elétrica"),
    (re.compile(r"\b(?:cruzeta|armacao\s+secundaria|armacao\b|esticador|manilha)\b"), "Ferragem/Rede", "Elétrica"),
    (re.compile(r"\b(?:central\s+de\s+alarme|central\s+incendio|central\b)"), "Central", "Incêndio"),
    (re.compile(r"\b(?:rele)\b"), "Relé", "Elétrica"),
    (re.compile(r"\b(?:chave)\b"), "Chave", "Elétrica"),
    (re.compile(r"\b(?:sensor)\b"), "Sensor", "Elétrica"),
    (re.compile(r"\b(?:campainha)\b"), "Campainha", "Elétrica"),
    (re.compile(r"\b(?:cabo|cabos|cordoalha)\b"), "Cabo", "Elétrica"),
    (re.compile(r"\b(?:fio|fios)\b"), "Fio", "Elétrica"),
    (re.compile(r"\b(?:eletroduto|eletr\.|conduite|garganta)\b"), "Eletroduto", "Elétrica"),
    (re.compile(r"\b(?:condulete)\b"), "Condulete", "Elétrica"),
    (re.compile(r"\b(?:eletrocalha|perfilado|leito)\b"), "Eletrocalha/Perfilado", "Eletrocalhas e Perfis"),
    (re.compile(r"\b(?:barramento|pente)\b"), "Barramento", "Elétrica"),
    (re.compile(r"\b(?:quadro|qdc|qdg|qdl|painel)\b"), "Quadro", "Quadros e Caixas"),
    (re.compile(r"\b(?:caixa|cx)\b"), "Caixa", "Quadros e Caixas"),
    (re.compile(r"\b(?:tomada)\b"), "Tomada", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:interruptor|inter\.|pulsador|dimmer)\b"), "Interruptor", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:placa|espelho)\b"), "Placa", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:modulo)\b"), "Módulo", "Tomadas e Interruptores"),
    (re.compile(r"\b(?:tampa)\b"), "Tampa", "Quadros e Caixas"),
    (re.compile(r"\b(?:plug\s+industrial|plug\s+\d+a|plugue)\b"), "Plug", "Elétrica"),
    (re.compile(r"\b(?:luminaria|lampada|refletor|plafon|spot|arandela|led)\b"), "Lâmpada/Luminária", "Luminárias"),
    (re.compile(r"\b(?:conector|wago|borne|derivador)\b"), "Conector", "Elétrica"),
    (re.compile(r"\b(?:terminal|ilhos|sapata)\b"), "Terminal", "Elétrica"),
    (re.compile(r"\b(?:fita\s+isolante|fita\s+alta\s+fusao)\b"), "Fita", "Elétrica"),
    (re.compile(r"\b(?:fita)\b"), "Fita", ""),
    # Gas / Metering / Pumping / Fire
    (re.compile(r"\b(?:medidor|medid)\b"), "Medidor", "Gás"),
    (re.compile(r"\b(?:hidrante|sprinkler|extintor|mangueira\s+incendio|esguicho)\b"), "Incêndio", "Incêndio"),
    (re.compile(r"\b(?:pressostato|manometro)\b"), "Pressostato", "Incêndio"),
    (re.compile(r"\b(?:bomba|motobomba)\b"), "Bomba", "Hidrossanitário"),
    # Plumbing / Piping / Fittings (including real NF-e abbreviations)
    (re.compile(r"\b(?:base\s+reg|base\s+registro|registro|reg\s+de\s+gaveta|reg\s+de\s+pressao)\b"), "Registro", "Hidrossanitário"),
    (re.compile(r"\b(?:base\s+monoc|misturador|monocomando)\b"), "Misturador/Base", "Louças e Metais"),
    (re.compile(r"\b(?:torneira|torn\s+de|torn\.)\b"), "Torneira", "Louças e Metais"),
    (re.compile(r"\b(?:valvula)\b"), "Válvula", "Hidrossanitário"),
    (re.compile(r"\b(?:tubo|tubos|cano)\b"), "Tubo", "Hidrossanitário"),
    (re.compile(r"\b(?:joelho|joel\b)"), "Joelho", "Hidrossanitário"),
    (re.compile(r"\b(?:cotovelo)\b"), "Cotovelo", "Hidrossanitário"),
    (re.compile(r"\b(?:juncao)\b"), "Junção", "Hidrossanitário"),
    (re.compile(r"\b(?:tee)\b"), "Tê", "Hidrossanitário"),
    (re.compile(r"\b(?:te)\b(?=\s+(?:de|p/|c/|curto|longo|simples|duplo|dupla|sanitario|inspecao|visita|sold|soldavel|rosc|roscavel|red|reducao|esg|esgoto|sr|sn|dn|aquatherm|cpvc|pvc|galv|misturador|agua|gas|\d)|$)"), "Tê", "Hidrossanitário"),
    (re.compile(r"^(?:te)\b"), "Tê", "Hidrossanitário"),
    (re.compile(r"\b(?:reservatorio|caixa\s+d\s*agua|tanque|boia)\b"), "Reservatório/Boia", "Hidrossanitário"),
    (re.compile(r"\b(?:mangueira)\b"), "Mangueira", "Hidrossanitário"),
    (re.compile(r"\b(?:luva)\b"), "Luva", "Hidrossanitário"),
    (re.compile(r"\b(?:curva)\b"), "Curva", "Hidrossanitário"),
    (re.compile(r"\b(?:bucha|buc\b)"), "Bucha", "Hidrossanitário"),
    (re.compile(r"\b(?:adaptador|adapt\b)"), "Adaptador", "Hidrossanitário"),
    (re.compile(r"\b(?:reducao)\b"), "Redução", "Hidrossanitário"),
    (re.compile(r"\b(?:niple|nipel)\b"), "Niple", "Hidrossanitário"),
    (re.compile(r"\b(?:uniao)\b"), "União", "Hidrossanitário"),
    (re.compile(r"\b(?:flange)\b"), "Flange", "Hidrossanitário"),
    (re.compile(r"\b(?:cap|tampao|bujao)\b"), "Cap/Tampão", "Hidrossanitário"),
    (re.compile(r"\b(?:plug)\b"), "Plug", "Hidrossanitário"),
    (re.compile(r"\b(?:conexao)\b"), "Conexão", "Hidrossanitário"),
    (re.compile(r"\b(?:acabamento|assento|sifao|ralo|engate|ducha|chuveiro|bacia|lavatorio|cuba)\b"), "Louças/Metais", "Louças e Metais"),
    (re.compile(r"\b(?:base)\b"), "Base", "Hidrossanitário"),
    (re.compile(r"\b(?:adesivo|cola|solucao\s+limpadora|vedarosca|veda\s+rosca)\b"), "Adesivo/Selante", "Hidrossanitário"),
    (re.compile(r"\b(?:parafuso|porca|arruela|chumbador|barra\s+roscada)\b"), "Parafuso/Fixação", "Fixação"),
    (re.compile(r"\b(?:barra)\b"), "Barra", "SPDA"),
    (re.compile(r"\b(?:abracadeira|suporte|grampo|clipe)\b"), "Abraçadeira/Suporte", "Fixação"),
    (re.compile(r"\b(?:tinta|esmalte|fundo|zarcao|solvente|thinner|thiner|primer)\b"), "Tinta/Solvente", "Pintura"),
)

CATEGORY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:spda|para[\s-]?raio|haste\s+aterramento|cordoalha|barra\s+de\s+aluminio)\b"), "SPDA"),
    (re.compile(r"\b(?:gas|glp|gn\b|medid\s+gas)\b"), "Gás"),
    (re.compile(r"\b(?:corta[\s-]?fogo|incendio|hidrante|sprinkler|extintor|sci)\b"), "Incêndio"),
    (re.compile(r"\b(?:ferro\s+galvanizado|aco\s+galvanizado|galvanizad[oa]|pre\.?zinc)\b"), "Ferro Galvanizado"),
    (re.compile(r"\b(?:multicamada|pex|cobre)\b"), "Multicamada e Cobre"),
    (re.compile(r"\b(?:pvc|cpvc|ppr|aquatherm|esgoto|esg\b|soldavel|sold\b|sr\b|agua\s+fria|agua\s+quente)\b"), "PVC"),
    (re.compile(r"\b(?:eletric[oa]|eletr\.|condulete|disjuntor|cabo\s+flexivel|cabo\s+unipolar|cabo\s+pp|eletroduto|barramento|380[\s-]*415v|220v|110/220v|10a/250v|20a/250v)\b"), "Elétrica"),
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
    "ASTRA",
    "DECA",
    "HYDRA",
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
    "APOLO",
    "ELECON",
    "LAO",
    "3M",
    "GE",
)

# Brand hints inferred from product lines or manufacturer corporate names on NF-e emitente.
LINE_AND_SUPPLIER_BRAND_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:aquatherm|tigr)\b"), "TIGRE"),
    (re.compile(r"\b(?:tramontina|linha\s+liz|mod\.?\s*liz|lux2)\b"), "TRAMONTINA"),
    (re.compile(r"\b(?:dexco)\b"), "DECA"),
    (re.compile(r"\b(?:astra)\b"), "ASTRA"),
    (re.compile(r"\b(?:apolo\s+tubulars?)\b"), "APOLO"),
    (re.compile(r"\b(?:elecon)\b"), "ELECON"),
    (re.compile(r"\b(?:lao\s+industria)\b"), "LAO"),
    (re.compile(r"\b(?:crf\s+condutores)\b"), "CRF"),
)

FAB_PATTERN = re.compile(
    r"(?:^|[,;\s(])(?:FAB(?:RICANTE)?\.?|MARCA)\s*[:.]?\s*([A-Za-z0-9À-ÿ][A-Za-z0-9À-ÿ&/.\- ]{1,40})",
    re.IGNORECASE,
)


def _strip_accents_lower(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(text or ""))
    without_marks = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", without_marks).strip().lower()


def _detect_brand(description: str, *, source: str = "", known_brands: Iterable[str] = ()) -> str:
    raw = str(description or "").strip()
    norm_desc = _strip_accents_lower(raw)

    if raw:
        # 1. Explicit FAB. / MARCA hint in description
        fab_match = FAB_PATTERN.search(raw)
        if fab_match:
            candidate = fab_match.group(1).strip(" .,;-)")
            candidate = re.split(r"[,;/()]", candidate, maxsplit=1)[0].strip()
            if candidate and candidate.lower() not in {"sem marca", "n/a", "nao informado"}:
                return candidate.upper() if len(candidate) <= 18 else candidate.title()

        # 2. Match against known construction/MEP brands (longest first)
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

        # 3. Product line / truncated manufacturer hints in description
        for pattern, brand_name in LINE_AND_SUPPLIER_BRAND_HINTS:
            if pattern.search(norm_desc):
                return brand_name

    # 4. Direct manufacturer as NF-e emitente (e.g. Tramontina, Astra, Dexco/Deca, Apolo, Elecon)
    norm_source = _strip_accents_lower(source)
    if norm_source:
        for pattern, brand_name in LINE_AND_SUPPLIER_BRAND_HINTS:
            if pattern.search(norm_source):
                return brand_name

    return ""


def _infer_unit_from_text(norm_desc: str) -> str:
    if re.search(r"\b(?:cabo|fio|eletroduto\s+corrugado|mangueira)\b", norm_desc):
        return "m"
    if re.search(r"\b(?:vara|barra\s+6m|6mts|tubo\s+.*(?:3m|6m))\b", norm_desc):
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
    source: str = "",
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

    brand = _detect_brand(raw_desc, source=source, known_brands=known_brands)

    return {
        "name": raw_desc,
        "unit_code": unit_code,
        "item_type": item_type,
        "category": category,
        "brand": brand,
    }
