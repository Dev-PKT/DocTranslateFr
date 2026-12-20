from __future__ import annotations

import html as html_lib
import re
from typing import Any, Dict, List, Tuple

from .cloud_ai import load_ai_config
from .models import TextBox, TextRun

LANG_NAMES: Dict[str, str] = {
    "auto": "la langue d'origine (détection automatique)",
    "en": "l'anglais",
    "es": "l'espagnol",
    "de": "l'allemand",
    "it": "l'italien",
    "pt": "le portugais",
    "nl": "le néerlandais",
    "ru": "le russe",
    "zh": "le chinois",
    "ja": "le japonais",
    "ko": "le coréen",
    "ar": "l'arabe",
    "pl": "le polonais",
    "tr": "le turc",
    "sv": "le suédois",
}

TONE_INSTRUCTIONS: Dict[str, str] = {
    "faithful": "Traduis de manière fidèle, naturelle et idiomatique en français, sans rien ajouter ni omettre.",
    "professional": "Traduis dans un français professionnel, clair, soigné et formel adapté à un document d'entreprise.",
    "concise": "Traduis dans un français naturel mais CONCIS (longueur proche ou inférieure à l'original) pour respecter strictement la place disponible dans la mise en page.",
}

_SKIP_RE = re.compile(
    r"^(?:"
    r"[\d\s.,;:+\-*/()%€$£¥@#&=_|\\/<>\[\]{}'\"•·–—]+"
    r"|(?:https?://|www\.)\S+"
    r"|[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"
    r"|[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)+/\S*"
    r"|[a-zA-Z0-9\-]+\.(?:com|de|org|net|io|audio|fr|co\.uk|eu|app|ai|dev|xyz|me)\b(?:/\S*)?"
    r")$"
)


def should_skip_translation(text: str) -> bool:
    """Skip numbers, punctuation, URLs, emails, and domain paths."""
    s = (text or "").strip()
    if not s:
        return True
    if _SKIP_RE.fullmatch(s):
        return True
    if "/" in s and " " not in s and "." in s:
        return True
    return False


def strip_html(fragment: str) -> str:
    if not fragment:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html_lib.unescape(text).rstrip("\n")


def runs_to_html(runs: List[TextRun], base_font: str = "", base_size: float = 0.0, base_color: str = "") -> str:
    parts: List[str] = []
    for r in runs:
        if not r.text:
            continue
        escaped = html_lib.escape(r.text, quote=False).replace("\n", "<br>")
        styles: List[str] = []
        if r.color and r.color.lower() != (base_color or "").lower():
            styles.append(f"color:{r.color}")
        if r.font and base_font and r.font.lower() != base_font.lower():
            styles.append(f"font-family:'{r.font}'")
        if r.size and base_size and abs(r.size - base_size) >= 0.4:
            styles.append(f"font-size:{r.size:.1f}pt")
        chunk = escaped
        if r.bold:
            chunk = f"<b>{chunk}</b>"
        if r.italic:
            chunk = f"<i>{chunk}</i>"
        if r.underline:
            chunk = f"<u>{chunk}</u>"
        if styles:
            chunk = f'<span style="{";".join(styles)}">{chunk}</span>'
        parts.append(chunk)
    return "".join(parts)


def html_to_runs(
    fragment: str,
    fallback_font: str = "Arial",
    fallback_size: float = 11.0,
    fallback_color: str = "#000000",
    base_bold: bool = False,
    base_italic: bool = False,
    base_underline: bool = False,
) -> List[TextRun]:
    if not fragment:
        return []
    normalized = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    normalized = re.sub(
        r"</?(?:p|div)\b[^>]*>",
        lambda m: "" if not m.group(0).startswith("</") else "\n",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"\n+$", "", normalized)
    token_re = re.compile(r"(<[^>]+>|[^<]+)")
    runs: List[TextRun] = []
    stack: List[Dict[str, Any]] = [
        {
            "bold": base_bold,
            "italic": base_italic,
            "underline": base_underline,
            "color": fallback_color,
            "font": fallback_font,
            "size": fallback_size,
            "tag": "root",
        }
    ]
    for tok in token_re.findall(normalized):
        if tok.startswith("<") and tok.endswith(">"):
            inner = tok[1:-1].strip()
            if not inner:
                continue
            if inner.startswith("/"):
                tag_name = inner[1:].strip().lower().split()[0]
                for idx in range(len(stack) - 1, 0, -1):
                    if stack[idx]["tag"] == tag_name:
                        stack.pop(idx)
                        break
            else:
                tag_name = inner.lower().split()[0].rstrip("/")
                cur = dict(stack[-1])
                cur["tag"] = tag_name
                if tag_name in ("b", "strong"):
                    cur["bold"] = True
                elif tag_name in ("i", "em"):
                    cur["italic"] = True
                elif tag_name == "u":
                    cur["underline"] = True
                style_m = re.search(r'style\s*=\s*["\']([^"\']+)["\']', inner, flags=re.IGNORECASE)
                if style_m:
                    style_str = style_m.group(1)
                    cm = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
                    if cm:
                        cur["color"] = _normalize_css_color(cm.group(1).strip(), fallback_color)
                    fm = re.search(r"(?:^|;)\s*font-family\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
                    if fm:
                        cur["font"] = fm.group(1).split(",")[0].strip(" '\" ")
                    sm = re.search(r"(?:^|;)\s*font-size\s*:\s*([0-9.]+)\s*pt", style_str, flags=re.IGNORECASE)
                    if sm:
                        try:
                            cur["size"] = float(sm.group(1))
                        except ValueError:
                            pass
                    fw = re.search(r"(?:^|;)\s*font-weight\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
                    if fw:
                        val = fw.group(1).strip().lower()
                        cur["bold"] = val in ("bold", "bolder", "600", "700", "800", "900")
                    fs = re.search(r"(?:^|;)\s*font-style\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
                    if fs:
                        cur["italic"] = fs.group(1).strip().lower() in ("italic", "oblique")
                    td = re.search(r"(?:^|;)\s*text-decoration\s*:\s*([^;]+)", style_str, flags=re.IGNORECASE)
                    if td and "underline" in td.group(1).lower():
                        cur["underline"] = True
                if not inner.endswith("/"):
                    stack.append(cur)
        else:
            txt = html_lib.unescape(tok)
            if not txt:
                continue
            cur = stack[-1]
            if (
                runs
                and runs[-1].bold == cur["bold"]
                and runs[-1].italic == cur["italic"]
                and runs[-1].underline == cur["underline"]
                and runs[-1].color == cur["color"]
                and runs[-1].font == cur["font"]
                and abs(runs[-1].size - cur["size"]) < 0.05
            ):
                runs[-1].text += txt
            else:
                runs.append(
                    TextRun(
                        text=txt,
                        font=cur["font"],
                        size=cur["size"],
                        color=cur["color"],
                        bold=cur["bold"],
                        italic=cur["italic"],
                        underline=cur["underline"],
                    )
                )
    return runs


def _normalize_css_color(value: str, fallback: str = "#000000") -> str:
    value = value.strip()
    if value.startswith("#") and len(value) in (4, 7):
        if len(value) == 4:
            return "#" + "".join(ch * 2 for ch in value[1:]).lower()
        return value.lower()
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", value, flags=re.IGNORECASE)
    if m:
        r, g, b = (max(0, min(255, int(x))) for x in m.groups())
        return f"#{r:02x}{g:02x}{b:02x}"
    return fallback


def _prepare_tagged_source(box: TextBox, preserve_inline: bool) -> Tuple[str, bool]:
    if not preserve_inline or not box.html:
        return box.original_text, False
    has_mixed_tags = bool(re.search(r"<(b|i|u|span)\b", box.html, flags=re.IGNORECASE))
    if not has_mixed_tags:
        return box.original_text, False
    return box.html, True


async def probe_cloud_engines() -> Dict[str, Any]:
    ai_cfg = load_ai_config()
    active_cloud = [p for p in ai_cfg.providers if p.enabled and p.api_key.strip()]
    return {
        "mode": "web",
        "cloud": {
            "available": len(active_cloud) > 0,
            "count": len(active_cloud),
            "primary": active_cloud[0].name if active_cloud else "",
            "names": [p.name for p in active_cloud],
        },
        "recommended": {"provider": "cloud", "model": active_cloud[0].name} if active_cloud else None,
    }
