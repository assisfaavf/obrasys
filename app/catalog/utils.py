import re


MANUFACTURER_SUFFIX_RE = re.compile(
    r"(?iu)"
    r"(?:"
    r"\s*[\(\[]\s*(?:FAB(?:RICANTE)?|MARCA)\b(?:\.\s*|\s*[:\-–—]\s*|\s+)[^()\[\]]+?[\)\]]"
    r"|"
    r"\s*[-–—,:;/]\s*(?:FAB(?:RICANTE)?|MARCA)\b(?:\.\s*|\s*[:\-–—]\s*|\s+)[^()\[\]]+"
    r"|"
    r"\s+(?:FAB(?:RICANTE)?|MARCA)\b(?:\.\s*|\s*[:\-–—]\s*)[^()\[\]]+"
    r")\s*$"
)


def strip_manufacturer_hint(description: str) -> str:
    text = str(description or "").strip()
    if not text:
        return ""

    previous = None
    while text and text != previous:
        previous = text
        text = MANUFACTURER_SUFFIX_RE.sub("", text).rstrip(" -–—,:;/").strip()

    return text
