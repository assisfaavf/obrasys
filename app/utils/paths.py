from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "assets"
TEMPLATES_DIR = ASSETS_DIR / "templates"
EXPORTS_DIR = ASSETS_DIR / "exports"


def get_template_path(template_name: str) -> Path:
    if not isinstance(template_name, str) or not template_name.strip():
        raise ValueError("Template name must be a non-empty string.")
    candidate = Path(template_name)
    if candidate.is_absolute():
        raise ValueError(f"Absolute template path is not allowed: {template_name}")

    resolved_root = TEMPLATES_DIR.resolve()
    template_path = (resolved_root / candidate).resolve()
    if template_path == resolved_root or not template_path.is_relative_to(resolved_root):
        raise ValueError(f"Template path escapes templates directory: {template_name}")
    if not template_path.is_file():
        raise FileNotFoundError(f"Template not found: {template_path}")
    return template_path


def get_exports_dir() -> Path:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return EXPORTS_DIR
