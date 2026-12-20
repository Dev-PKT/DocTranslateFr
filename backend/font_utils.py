from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .html_safe import sanitize_font_name

WINDOWS_FONTS_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
LINUX_FONT_DIRS = [
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/truetype"),
]

# Linux Liberation/DejaVu TTF equivalents (metric-compatible with Arial, Times New Roman, Courier New)
LINUX_TTF_MAP: Dict[str, Dict[str, List[str]]] = {
    "Arial": {
        "regular": ["LiberationSans-Regular.ttf", "DejaVuSans.ttf"],
        "bold": ["LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"],
        "italic": ["LiberationSans-Italic.ttf", "DejaVuSans-Oblique.ttf"],
        "bold_italic": ["LiberationSans-BoldItalic.ttf", "DejaVuSans-BoldOblique.ttf"],
    },
    "Times New Roman": {
        "regular": ["LiberationSerif-Regular.ttf", "DejaVuSerif.ttf"],
        "bold": ["LiberationSerif-Bold.ttf", "DejaVuSerif-Bold.ttf"],
        "italic": ["LiberationSerif-Italic.ttf", "DejaVuSerif-Italic.ttf"],
        "bold_italic": ["LiberationSerif-BoldItalic.ttf", "DejaVuSerif-BoldItalic.ttf"],
    },
    "Courier New": {
        "regular": ["LiberationMono-Regular.ttf", "DejaVuSansMono.ttf"],
        "bold": ["LiberationMono-Bold.ttf", "DejaVuSansMono-Bold.ttf"],
        "italic": ["LiberationMono-Italic.ttf", "DejaVuSansMono-Oblique.ttf"],
        "bold_italic": ["LiberationMono-BoldItalic.ttf", "DejaVuSansMono-BoldOblique.ttf"],
    },
}

# Normalized family aliases commonly embedded inside PDFs -> Windows/CSS font family names
PDF_FONT_ALIASES: Dict[str, str] = {
    "helvetica": "Arial",
    "helv": "Arial",
    "arial": "Arial",
    "arialmt": "Arial",
    "times": "Times New Roman",
    "timesnewroman": "Times New Roman",
    "timesnewromanps": "Times New Roman",
    "timesnewromanpsmt": "Times New Roman",
    "tiro": "Times New Roman",
    "courier": "Courier New",
    "couriernew": "Courier New",
    "couriernewpsmt": "Courier New",
    "cour": "Courier New",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "georgia": "Georgia",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "trebuchet": "Trebuchet MS",
    "trebuchetms": "Trebuchet MS",
    "segoeui": "Segoe UI",
    "consolas": "Consolas",
    "impact": "Impact",
    "palatino": "Palatino Linotype",
    "palatinolinotype": "Palatino Linotype",
    "garamond": "Garamond",
    "bookantiqua": "Book Antiqua",
    "centurygothic": "Century Gothic",
    "franklingothic": "Franklin Gothic Medium",
    "comicsans": "Comic Sans MS",
    "comicsansms": "Comic Sans MS",
    "roboto": "Roboto",
    "opensans": "Open Sans",
    "lato": "Lato",
    "montserrat": "Montserrat",
    "inter": "Inter",
    "source": "Segoe UI",
    "sourcesans": "Segoe UI",
    "notosans": "Arial",
    "liberationsans": "Arial",
    "liberationserif": "Times New Roman",
    "dejavusans": "Arial",
    "dejavuserif": "Times New Roman",
    "symbol": "Symbol",
}

# Direct TTF file candidates on Windows for exact PDF export rendering
FONT_TTF_MAP: Dict[str, Dict[str, List[str]]] = {
    "Arial": {
        "regular": ["arial.ttf"],
        "bold": ["arialbd.ttf"],
        "italic": ["ariali.ttf"],
        "bold_italic": ["arialbi.ttf"],
    },
    "Times New Roman": {
        "regular": ["times.ttf"],
        "bold": ["timesbd.ttf"],
        "italic": ["timesi.ttf"],
        "bold_italic": ["timesbi.ttf"],
    },
    "Courier New": {
        "regular": ["cour.ttf"],
        "bold": ["courbd.ttf"],
        "italic": ["couri.ttf"],
        "bold_italic": ["courbi.ttf"],
    },
    "Calibri": {
        "regular": ["calibri.ttf"],
        "bold": ["calibrib.ttf"],
        "italic": ["calibrii.ttf"],
        "bold_italic": ["calibriz.ttf"],
    },
    "Cambria": {
        "regular": ["cambria.ttc", "cambriar.ttf"],
        "bold": ["cambriab.ttf"],
        "italic": ["cambriai.ttf"],
        "bold_italic": ["cambriaz.ttf"],
    },
    "Georgia": {
        "regular": ["georgia.ttf"],
        "bold": ["georgiab.ttf"],
        "italic": ["georgiai.ttf"],
        "bold_italic": ["georgiaz.ttf"],
    },
    "Verdana": {
        "regular": ["verdana.ttf"],
        "bold": ["verdanab.ttf"],
        "italic": ["verdanai.ttf"],
        "bold_italic": ["verdanaz.ttf"],
    },
    "Tahoma": {
        "regular": ["tahoma.ttf"],
        "bold": ["tahomabd.ttf"],
        "italic": ["tahoma.ttf"],
        "bold_italic": ["tahomabd.ttf"],
    },
    "Trebuchet MS": {
        "regular": ["trebuc.ttf"],
        "bold": ["trebucbd.ttf"],
        "italic": ["trebucit.ttf"],
        "bold_italic": ["trebucbi.ttf"],
    },
    "Segoe UI": {
        "regular": ["segoeui.ttf"],
        "bold": ["segoeuib.ttf"],
        "italic": ["segoeuii.ttf"],
        "bold_italic": ["segoeuiz.ttf"],
    },
    "Consolas": {
        "regular": ["consola.ttf"],
        "bold": ["consolab.ttf"],
        "italic": ["consolai.ttf"],
        "bold_italic": ["consolaz.ttf"],
    },
    "Garamond": {
        "regular": ["GARA.TTF"],
        "bold": ["GARABD.TTF"],
        "italic": ["GARAIT.TTF"],
        "bold_italic": ["GARABD.TTF"],
    },
    "Impact": {
        "regular": ["impact.ttf"],
        "bold": ["impact.ttf"],
        "italic": ["impact.ttf"],
        "bold_italic": ["impact.ttf"],
    },
    "Palatino Linotype": {
        "regular": ["pala.ttf"],
        "bold": ["palab.ttf"],
        "italic": ["palai.ttf"],
        "bold_italic": ["palabi.ttf"],
    },
}

_STYLE_SUFFIX_RE = re.compile(
    r"[-,_ ]*(bold|italic|oblique|regular|roman|medium|semibold|demibold|light|thin|black|heavy|condensed|narrow|mt|psmt|ps|std|pro|lt)+$",
    re.IGNORECASE,
)


def parse_pdf_font_name(raw_name: str) -> Tuple[str, bool, bool]:
    """Strip PDF subset prefix (e.g. 'ABCDEF+Arial-BoldItalicMT') and detect family/bold/italic."""
    if not raw_name:
        return "Arial", False, False

    name = raw_name.strip()
    if "+" in name:
        name = name.split("+", 1)[1]

    # PDF Type3 procedural/custom bitmap/vector fonts have names like "Type3 (12 0 R)"
    if name.lower().startswith("type3"):
        return "Arial", False, False

    lower = name.lower()
    is_bold = any(k in lower for k in ("bold", "black", "heavy", "semibold", "demibold", "demi", "-bd", "medi"))
    is_italic = any(k in lower for k in ("italic", "oblique", "-it", "slant"))

    # Repeatedly strip style suffixes
    base = name
    for _ in range(4):
        new_base = _STYLE_SUFFIX_RE.sub("", base).strip(" -_,.")
        if new_base == base or not new_base:
            break
        base = new_base

    compact = re.sub(r"[^a-z0-9]", "", base.lower())
    for key, mapped in PDF_FONT_ALIASES.items():
        if compact == key or compact.startswith(key):
            return mapped, is_bold, is_italic

    # If the base looks clean, return it directly; otherwise fallback to Arial/Times heuristic
    if base and len(base) <= 40:
        # Insert spaces before capitals if camelcase like 'MyFontName'
        pretty = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()
        return sanitize_font_name(pretty), is_bold, is_italic

    return "Arial", is_bold, is_italic


@lru_cache(maxsize=1)
def get_available_system_fonts() -> List[str]:
    """Return a clean list of font families installed on Windows or Linux."""
    preferred = [
        "Arial",
        "Calibri",
        "Cambria",
        "Times New Roman",
        "Georgia",
        "Verdana",
        "Tahoma",
        "Trebuchet MS",
        "Segoe UI",
        "Courier New",
        "Consolas",
        "Garamond",
        "Palatino Linotype",
        "Impact",
        "Comic Sans MS",
        "Book Antiqua",
        "Century Gothic",
    ]
    available: List[str] = []
    if WINDOWS_FONTS_DIR.exists():
        existing_lower = set()
        try:
            existing_lower = {p.name.lower() for p in WINDOWS_FONTS_DIR.iterdir() if p.is_file()}
        except OSError:
            existing_lower = set()
        for fam in preferred:
            info = FONT_TTF_MAP.get(fam)
            if not info or not existing_lower:
                available.append(fam)
                continue
            if any(f.lower() in existing_lower for f in info["regular"]):
                available.append(fam)
    else:
        # Linux / Docker: advertise metric-compatible families backed by installed Liberation/DejaVu TTFs
        linux_existing = set()
        for ldir in LINUX_FONT_DIRS:
            if ldir.exists():
                try:
                    linux_existing.update(p.name.lower() for p in ldir.iterdir() if p.is_file())
                except OSError:
                    continue
        if any(f.lower() in linux_existing for f in LINUX_TTF_MAP["Arial"]["regular"]):
            available.extend(["Arial", "Verdana", "Tahoma", "Trebuchet MS"])
        if any(f.lower() in linux_existing for f in LINUX_TTF_MAP["Times New Roman"]["regular"]):
            available.extend(["Times New Roman", "Georgia"])
        if any(f.lower() in linux_existing for f in LINUX_TTF_MAP["Courier New"]["regular"]):
            available.append("Courier New")

    if not available:
        available = ["Arial", "Times New Roman", "Courier New", "Georgia", "Verdana"]
    return available


@lru_cache(maxsize=256)
def find_ttf_path(family: str, bold: bool = False, italic: bool = False) -> Optional[Path]:
    """Locate the closest matching system TTF file (Windows C:\\Windows\\Fonts or Linux Liberation/DejaVu)."""
    style = "bold_italic" if (bold and italic) else "bold" if bold else "italic" if italic else "regular"
    canonical = PDF_FONT_ALIASES.get(re.sub(r"[^a-z0-9]", "", (family or "Arial").lower()), family or "Arial")

    if WINDOWS_FONTS_DIR.exists():
        info = FONT_TTF_MAP.get(canonical) or FONT_TTF_MAP.get("Arial")
        if info:
            candidates = list(info.get(style, [])) + list(info.get("regular", []))
            if canonical != "Arial":
                candidates += FONT_TTF_MAP["Arial"].get(style, []) + FONT_TTF_MAP["Arial"]["regular"]
            for fname in candidates:
                p = WINDOWS_FONTS_DIR / fname
                if p.exists():
                    return p

    # Linux fallback (Render / Hugging Face Spaces / Docker)
    linux_key = "Times New Roman" if canonical in ("Times New Roman", "Georgia", "Cambria", "Garamond", "Palatino Linotype") else (
        "Courier New" if canonical in ("Courier New", "Consolas") else "Arial"
    )
    linfo = LINUX_TTF_MAP.get(linux_key, LINUX_TTF_MAP["Arial"])
    for fname in list(linfo.get(style, [])) + list(linfo.get("regular", [])):
        for ldir in LINUX_FONT_DIRS:
            if ldir.exists():
                p = ldir / fname
                if p.exists():
                    return p
    return None


def css_font_stack(family: str) -> str:
    fam = sanitize_font_name(family, "Arial")
    lower = fam.lower()
    if any(k in lower for k in ("times", "georgia", "cambria", "garamond", "palatino", "serif", "antiqua")):
        fallback = "Georgia, serif"
    elif any(k in lower for k in ("courier", "consolas", "mono")):
        fallback = "'Courier New', monospace"
    else:
        fallback = "Arial, sans-serif"
    return f"'{fam}', {fallback}"
