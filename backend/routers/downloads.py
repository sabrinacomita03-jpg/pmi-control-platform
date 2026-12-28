from __future__ import annotations

import io
import zipfile
from html import escape as xml_escape
from pathlib import Path
from fastapi import APIRouter, Request, Response

router = APIRouter(prefix="/api/download", tags=["downloads"])

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

EXCLUDED_DIR_NAMES = {"data", ".venv", "venv", "__pycache__", "tests", ".git", ".pytest_cache"}
EXCLUDED_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".key", ".enc", ".pyc", ".pyo", ".log"}
EXCLUDED_NAMES = {".env", ".DS_Store", "run_background.vbs"}

TOP_LEVEL_FILES = (
    "requirements.txt",
    "start.sh",
    "Installa_e_Attiva_Mac.command",
    "Disattiva_Mac.command",
    "Installa_e_Attiva_Windows.bat",
    "Disattiva_Windows.bat",
    "README.md",
    ".gitignore",
)


def _is_safe_bundle_file(path: Path) -> bool:
    rel = path.relative_to(PROJECT_ROOT)
    if any(part in EXCLUDED_DIR_NAMES for part in rel.parts):
        return False
    if path.name in EXCLUDED_NAMES:
        return False
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    if path.name.endswith(".db-wal") or path.name.endswith(".db-shm"):
        return False
    return True


def _write_with_perms(zf: zipfile.ZipFile, fp: Path, arcname: str) -> None:
    data = fp.read_bytes()
    info = zipfile.ZipInfo(arcname)
    info.compress_type = zipfile.ZIP_DEFLATED
    is_exec = fp.suffix.lower() in (".sh", ".command")
    info.external_attr = (0o100755 if is_exec else 0o100644) << 16
    zf.writestr(info, data)


@router.get("/shortcut/mac")
def download_mac_shortcut(request: Request) -> Response:
    base_url = str(request.base_url).rstrip("/") + "/"
    plist = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        '<dict>\n'
        '  <key>URL</key>\n'
        f'  <string>{xml_escape(base_url)}</string>\n'
        '</dict>\n'
        '</plist>\n'
    )
    return Response(
        content=plist.encode("utf-8"),
        media_type="application/x-apple-plist",
        headers={"Content-Disposition": 'attachment; filename="PMI_Control_Platform.webloc"'},
    )


@router.get("/shortcut/windows")
def download_windows_shortcut(request: Request) -> Response:
    base_url = str(request.base_url).rstrip("/") + "/"
    content = f"[InternetShortcut]\r\nURL={base_url}\r\n"
    return Response(
        content=content.encode("utf-8"),
        media_type="application/internet-shortcut",
        headers={"Content-Disposition": 'attachment; filename="PMI_Control_Platform.url"'},
    )


@router.get("/portable-bundle")
def download_portable_bundle() -> Response:
    buf = io.BytesIO()
    prefix = "pmi-control-platform/"
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for top in TOP_LEVEL_FILES:
            fp = PROJECT_ROOT / top
            if fp.is_file() and _is_safe_bundle_file(fp):
                _write_with_perms(zf, fp, prefix + top)

        for folder_name in ("backend", "frontend"):
            base_dir = PROJECT_ROOT / folder_name
            if not base_dir.is_dir():
                continue
            for fp in sorted(base_dir.rglob("*")):
                if fp.is_file() and _is_safe_bundle_file(fp):
                    arcname = prefix + fp.relative_to(PROJECT_ROOT).as_posix()
                    _write_with_perms(zf, fp, arcname)

    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="PMI_Control_Platform_Portable.zip"'},
    )
