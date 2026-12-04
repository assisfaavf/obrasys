import subprocess
from pathlib import Path


def convert_docx_to_pdf(docx_path: Path, outdir: Path, *, timeout=None) -> Path:
    profile = (outdir / "libreoffice-profile").resolve().as_uri()
    command = [
        "soffice",
        f"-env:UserInstallation={profile}",
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(docx_path),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)
    generated_pdf = outdir / f"{docx_path.stem}.pdf"
    if not generated_pdf.is_file():
        raise FileNotFoundError(f"PDF nao foi gerado: {generated_pdf}")
    return generated_pdf
