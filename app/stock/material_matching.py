import hashlib
import re
import unicodedata


DESCRIPTION_PARTS = re.compile(r'[0-9]+(?:[.,/][0-9]+)*|[^\W\d_]+|["″+°]')
MANUFACTURER_SUFFIX = re.compile(r"[,;\s]+FAB\s*\.", re.IGNORECASE)
UNIT_ALIASES = {
    "pc": "un",
    "pec": "un",
    "und": "un",
    "ud": "un",
    "mt": "m",
    "brs": "vr",
    "vara": "vr",
    "lt": "l",
    "pa": "par",
    "m2": "m²",
    "m3": "m³",
}
LENGTH_VARIANT = re.compile(r"\b(curt|long)(?:[oa]s?)?\b", re.IGNORECASE)


def description_key(description):
    description = unicodedata.normalize("NFKD", description.casefold())
    description = "".join(char for char in description if not unicodedata.combining(char))
    description = re.sub(r"(?<=\d)\s*/\s*(?=\d)", "/", description)
    parts = [part.replace(",", ".").replace("″", '"') for part in DESCRIPTION_PARTS.findall(description)]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest() if parts else ""


def project_description_key(description):
    return description_key(MANUFACTURER_SUFFIX.split(description, maxsplit=1)[0])


def compatible_length_variants(description, specification):
    source = {match.casefold() for match in LENGTH_VARIANT.findall(description)}
    target = {match.casefold() for match in LENGTH_VARIANT.findall(specification)}
    return not source or not target or source == target


def identification_unit(value):
    value = unicodedata.normalize("NFKD", value.casefold().strip())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return UNIT_ALIASES.get(value, value)
