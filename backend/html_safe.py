from __future__ import annotations

import html as html_lib
import re
from html.parser import HTMLParser
from typing import Dict, List

_ALLOWED_TAGS = frozenset({"b", "strong", "i", "em", "u", "br", "span"})
_DROP_CONTENT_TAGS = frozenset({"script", "style", "iframe", "object", "embed", "svg", "math", "template"})
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGB_COLOR_RE = re.compile(r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[0-9.]+)?\s*\)$", re.IGNORECASE)
_FONT_SIZE_PT_RE = re.compile(r"^(\d{1,3}(?:\.\d{1,2})?)\s*pt$", re.IGNORECASE)
_SAFE_FONT_RE = re.compile(r"[^a-zA-Z0-9 _\-]")
_ALLOWED_FONT_WEIGHTS = frozenset({"normal", "bold", "bolder", "lighter", "100", "200", "300", "400", "500", "600", "700", "800", "900"})
_ALLOWED_FONT_STYLES = frozenset({"normal", "italic", "oblique"})


def sanitize_hex_color(value: str, fallback: str = "#000000") -> str:
    """Strictly validate and normalize a CSS color to lowercase #rrggbb."""
    v = (value or "").strip()
    if _HEX_COLOR_RE.fullmatch(v):
        if len(v) == 4:
            return "#" + "".join(ch * 2 for ch in v[1:]).lower()
        return v.lower()
    m = _RGB_COLOR_RE.fullmatch(v)
    if m:
        r, g, b = (max(0, min(255, int(x))) for x in m.groups())
        return f"#{r:02x}{g:02x}{b:02x}"
    return fallback


def sanitize_font_name(name: str, fallback: str = "Arial") -> str:
    """Strip unsafe characters from PDF/DOCX font names to prevent HTML/CSS injection."""
    cleaned = _SAFE_FONT_RE.sub("", (name or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:48]
    return cleaned or fallback


def _sanitize_style_attr(raw_style: str) -> str:
    safe_decls: List[str] = []
    for part in (raw_style or "").split(";"):
        if ":" not in part:
            continue
        prop, val = part.split(":", 1)
        prop = prop.strip().lower()
        val = val.strip()
        if not prop or not val:
            continue
        if prop == "color":
            if _HEX_COLOR_RE.fullmatch(val) or _RGB_COLOR_RE.fullmatch(val):
                safe_decls.append(f"color:{sanitize_hex_color(val)}")
        elif prop == "font-size":
            m = _FONT_SIZE_PT_RE.fullmatch(val)
            if m:
                sz = float(m.group(1))
                if 2.0 <= sz <= 200.0:
                    safe_decls.append(f"font-size:{sz:.1f}pt")
        elif prop == "font-family":
            first = val.split(",")[0].strip().strip("'\"")
            clean_font = sanitize_font_name(first, "")
            if clean_font:
                safe_decls.append(f"font-family:'{clean_font}'")
        elif prop == "font-weight":
            lv = val.lower()
            if lv in _ALLOWED_FONT_WEIGHTS:
                safe_decls.append(f"font-weight:{lv}")
        elif prop == "font-style":
            lv = val.lower()
            if lv in _ALLOWED_FONT_STYLES:
                safe_decls.append(f"font-style:{lv}")
        elif prop == "text-decoration":
            if "underline" in val.lower():
                safe_decls.append("text-decoration:underline")
    return ";".join(safe_decls)


def sanitize_filename(raw_name: str, default_stem: str = "document", fallback_ext: str = "") -> str:
    """Return a safe, short basename free of path traversal, control chars, and Windows reserved names."""
    s = (raw_name or "").replace("\\", "/").split("/")[-1]
    s = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", s).strip(" .")
    if not s:
        return f"{default_stem}{fallback_ext}"
    if "." in s:
        stem, ext = s.rsplit(".", 1)
        ext = "." + re.sub(r"[^a-zA-Z0-9]", "", ext)[:10]
    else:
        stem, ext = s, fallback_ext
    stem = re.sub(r"[^a-zA-Z0-9._\- À-ÿ]", "_", stem).strip(" ._")[:100]
    if not stem or stem.upper() in {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }:
        stem = default_stem
    return f"{stem}{ext}"


class _SafeHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self.open_tags: List[str] = []
        self.drop_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            self.drop_depth += 1
            return
        if self.drop_depth > 0:
            return
        if t not in _ALLOWED_TAGS:
            return
        if t == "br":
            self.out.append("<br>")
            return
        if t == "span":
            attr_map: Dict[str, str] = {k.lower(): (v or "") for k, v in attrs if k}
            safe_style = _sanitize_style_attr(attr_map.get("style", ""))
            if safe_style:
                self.out.append(f'<span style="{html_lib.escape(safe_style, quote=True)}">')
            else:
                self.out.append("<span>")
            self.open_tags.append("span")
        else:
            # Bare formatting tag only — strip ALL attributes
            self.out.append(f"<{t}>")
            self.open_tags.append(t)

    def handle_startendtag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t == "br" and self.drop_depth == 0:
            self.out.append("<br>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            if self.drop_depth > 0:
                self.drop_depth -= 1
            return
        if self.drop_depth > 0:
            return
        if t == "br" or t not in _ALLOWED_TAGS:
            return
        # Close matching tag cleanly to keep balanced HTML
        for i in range(len(self.open_tags) - 1, -1, -1):
            if self.open_tags[i] == t:
                while len(self.open_tags) > i:
                    closing = self.open_tags.pop()
                    self.out.append(f"</{closing}>")
                break

    def handle_data(self, data: str) -> None:
        if self.drop_depth > 0:
            return
        self.out.append(html_lib.escape(data, quote=False))

    def get_html(self) -> str:
        while self.open_tags:
            self.out.append(f"</{self.open_tags.pop()}>")
        return "".join(self.out)


def sanitize_html_fragment(fragment: str) -> str:
    """Strictly sanitize inline rich-text HTML fragments using an allowlist parser."""
    if not fragment:
        return ""
    parser = _SafeHTMLSanitizer()
    parser.feed(str(fragment))
    parser.close()
    return parser.get_html()
