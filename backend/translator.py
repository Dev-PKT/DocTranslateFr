from __future__ import annotations

import asyncio
import html as html_lib
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .models import TextBox, TextRun, TranslationSettings
from .cloud_ai import load_ai_config
from .native_llm import is_llm_ready, llm_size_mb, translate_with_native_llm
from .native_mt import (
    is_native_engine_available,
    list_installed_models,
    list_supported_fr_languages,
    translate_html_native,
    translate_plain_native,
)
from .native_nllb import (
    is_nllb_installed,
    nllb_size_mb,
    translate_html_nllb,
    translate_plain_nllb,
)
from .native_opus_big import (
    is_opus_big_installed,
    opus_big_size_mb,
    translate_html_opus_big,
    translate_plain_opus_big,
)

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


def strip_html(fragment: str) -> str:
    """Convert a simple HTML fragment into plain text preserving line breaks."""
    if not fragment:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    return text.rstrip("\n")


def runs_to_html(runs: List[TextRun], base_font: str = "", base_size: float = 0.0, base_color: str = "") -> str:
    """Serialize TextRun list to a minimal inline HTML fragment preserving bold/italic/underline/color."""
    parts: List[str] = []
    for r in runs:
        if not r.text:
            continue
        escaped = html_lib.escape(r.text).replace("\n", "<br>")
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


def html_to_runs(fragment: str, fallback_font: str = "Arial", fallback_size: float = 11.0, fallback_color: str = "#000000", base_bold: bool = False, base_italic: bool = False, base_underline: bool = False) -> List[TextRun]:
    """Parse minimal HTML (b/strong/i/em/u/span style/br/p/div) back into styled TextRuns."""
    if not fragment:
        return []

    # Normalize block closings and <br>
    normalized = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    normalized = re.sub(r"</?(?:p|div)\b[^>]*>", lambda m: "" if not m.group(0).startswith("</") else "\n", normalized, flags=re.IGNORECASE)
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
                # Pop matching tag if present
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
                # Inline styles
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
                color_attr = re.search(r'color\s*=\s*["\']([^"\']+)["\']', inner, flags=re.IGNORECASE)
                if tag_name == "font" and color_attr:
                    cur["color"] = _normalize_css_color(color_attr.group(1).strip(), fallback_color)
                if not inner.endswith("/"):
                    stack.append(cur)
        else:
            txt = html_lib.unescape(tok)
            if not txt:
                continue
            cur = stack[-1]
            # Merge adjacent runs with identical style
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


async def probe_local_engines() -> Dict[str, Any]:
    """Check which 100% local offline translation engines are currently reachable."""
    native_ready = is_native_engine_available()
    native_installed = list_installed_models() if native_ready else []
    native_langs = list_supported_fr_languages() if native_ready else []

    ai_cfg = load_ai_config()
    active_cloud = [p for p in ai_cfg.providers if p.enabled and p.api_key.strip()]

    result: Dict[str, Any] = {
        "cloud": {
            "available": len(active_cloud) > 0,
            "count": len(active_cloud),
            "primary": active_cloud[0].name if active_cloud else "",
            "names": [p.name for p in active_cloud],
            "fallback_to_native": ai_cfg.fallback_to_native,
        },
        "native": {
            "available": native_ready,
            "installed_models": native_installed,
            "languages": native_langs,
            "models": [f"{l['code']}->fr" for l in native_langs],
            "tiers": {
                "fast": {"installed": bool(native_langs), "size_mb": round(sum(m["size_mb"] for m in native_installed), 1), "label": "Rapide (Argos)"},
                "balanced": {"installed": is_nllb_installed(), "size_mb": nllb_size_mb(), "label": "Équilibré (NLLB-200)"},
                "quality": {"installed": is_opus_big_installed(), "size_mb": opus_big_size_mb(), "label": "Qualité max (OPUS-MT Big)"},
            },
        },
        "lmstudio": {"available": False, "url": "http://127.0.0.1:1234/v1", "models": []},
        "ollama": {"available": False, "url": "http://127.0.0.1:11434", "models": []},
        "argos": {"available": False, "models": []},
        "recommended": None,
    }

    async with httpx.AsyncClient(trust_env=False, timeout=1.2) as client:
        # 1. LM Studio (OpenAI-compatible)
        try:
            resp = await client.get("http://127.0.0.1:1234/v1/models")
            if resp.status_code == 200:
                data = resp.json()
                models = [m.get("id", "") for m in data.get("data", []) if m.get("id")]
                result["lmstudio"] = {
                    "available": True,
                    "url": "http://127.0.0.1:1234/v1",
                    "models": models,
                }
        except Exception:
            pass

        # 2. Ollama
        try:
            resp = await client.get("http://127.0.0.1:11434/api/tags")
            if resp.status_code == 200:
                data = resp.json()
                models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                result["ollama"] = {
                    "available": True,
                    "url": "http://127.0.0.1:11434",
                    "models": models,
                }
        except Exception:
            pass

    if native_ready and native_langs:
        result["recommended"] = {"provider": "native", "model": f"{len(native_langs)} langue(s)"}
    elif result["lmstudio"]["available"] and result["lmstudio"]["models"]:
        result["recommended"] = {"provider": "lmstudio", "model": result["lmstudio"]["models"][0]}
    elif result["ollama"]["available"] and result["ollama"]["models"]:
        result["recommended"] = {"provider": "ollama", "model": result["ollama"]["models"][0]}
    elif native_ready:
        result["recommended"] = {"provider": "native", "model": ""}

    return result


def _prepare_tagged_source(box: TextBox, preserve_inline: bool) -> Tuple[str, bool]:
    """Return (text_to_send, has_tags). Only send HTML tags when there are mixed inline styles."""
    if not preserve_inline or not box.html:
        return box.original_text, False
    has_mixed_tags = bool(re.search(r"<(b|i|u|span)\b", box.html, flags=re.IGNORECASE))
    if not has_mixed_tags:
        return box.original_text, False
    return box.html, True


def _clean_llm_output(text: str) -> str:
    cleaned = text.strip()
    # Remove wrapping markdown fences or outer quotes sometimes added by small local models
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (cleaned.startswith("«") and cleaned.endswith("»") and cleaned.count("«") == 1):
        # Only strip straight quotes if original didn't start with them
        if cleaned.startswith('"'):
            cleaned = cleaned[1:-1].strip()
    return cleaned.strip()


def _sanitize_html_fragment(fragment: str) -> str:
    """Keep only safe formatting tags (b, i, u, span style, br) in translated HTML."""
    # Remove script/style blocks just in case
    fragment = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", fragment, flags=re.IGNORECASE | re.DOTALL)
    # Strip unexpected tags
    allowed = re.compile(r"^</?(b|strong|i|em|u|br|span)\b[^>]*>$", flags=re.IGNORECASE)
    parts = re.split(r"(<[^>]+>)", fragment)
    out: List[str] = []
    for p in parts:
        if p.startswith("<") and p.endswith(">"):
            if allowed.match(p.strip()):
                out.append(p)
        else:
            out.append(p)
    return "".join(out)


_SKIP_RE = re.compile(
    r"^(?:"
    r"[\d\s.,;:+\-*/()%€$£¥@#&=_|\\/<>\[\]{}'\"•·–—]+"  # pure numbers/symbols
    r"|(?:https?://|www\.)\S+"  # full URLs
    r"|[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"  # emails
    r"|[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)+/\S*"  # domain/path links like 91vocals.com/collections/...
    r"|[a-zA-Z0-9\-]+\.(?:com|de|org|net|io|audio|fr|co\.uk|eu|app|ai|dev|xyz|me)\b(?:/\S*)?"  # bare domains
    r")$"
)


def should_skip_translation(text: str) -> bool:
    """Skip numbers, punctuation, URLs, emails, domain paths, and standalone brand numbers."""
    s = (text or "").strip()
    if not s:
        return True
    if _SKIP_RE.fullmatch(s):
        return True
    # Also skip truncated URLs ending in '...' or '…' (common in narrow PDF columns!)
    if "/" in s and " " not in s and "." in s:
        return True
    return False


async def translate_text_box(box: TextBox, settings: TranslationSettings, page_context: str = "") -> Tuple[str, str]:
    """Translate a single TextBox into French using the configured 100% local engine.

    Returns (plain_translated_text, html_fragment).
    """
    src_text = (box.original_text or "").strip()
    if not src_text:
        return "", ""

    # Skip pure numbers / punctuation / URLs / emails / domains (never break clickable links!)
    if should_skip_translation(src_text):
        return box.original_text, box.original_html or html_lib.escape(box.original_text, quote=False).replace("\n", "<br>")

    source_input, has_tags = _prepare_tagged_source(box, settings.preserve_inline_styles)
    src_lang_label = LANG_NAMES.get(settings.source_lang, settings.source_lang)
    tone_instr = TONE_INSTRUCTIONS.get(settings.tone, TONE_INSTRUCTIONS["faithful"])

    tag_rule = (
        "Conserve EXACTEMENT les balises HTML de mise en forme (<b>, <i>, <u>, <span style=...>, <br>) autour des mots français équivalents. Ne supprime ni n'invente aucune balise."
        if has_tags
        else "Conserve exactement les sauts de ligne, les puces, les chiffres, les noms propres, les sigles et les unités."
    )

    system_prompt = (
        f"Tu es un traducteur professionnel expert. Traduis le texte fourni depuis {src_lang_label} vers le français. "
        f"{tone_instr} "
        f"{tag_rule} "
        "Réponds UNIQUEMENT par la traduction française, sans commentaire, sans préambule, sans guillemets autour."
    )

    provider = settings.provider

    if provider == "native":
        tier = getattr(settings, "quality_tier", "fast") or "fast"
        if tier == "quality":
            if has_tags:
                return await asyncio.to_thread(
                    translate_html_opus_big,
                    source_input,
                    box.original_text,
                    settings.source_lang,
                )
            plain = await asyncio.to_thread(
                translate_plain_opus_big,
                box.original_text,
                settings.source_lang,
            )
            return plain, html_lib.escape(plain, quote=False).replace("\n", "<br>")
        if tier == "balanced":
            if has_tags:
                return await asyncio.to_thread(
                    translate_html_nllb,
                    source_input,
                    box.original_text,
                    settings.source_lang,
                )
            plain = await asyncio.to_thread(
                translate_plain_nllb,
                box.original_text,
                settings.source_lang,
            )
            return plain, html_lib.escape(plain, quote=False).replace("\n", "<br>")

        # Default: "fast" (Argos / CTranslate2, beam_size=4)
        if has_tags:
            plain, safe_html = await asyncio.to_thread(
                translate_html_native,
                source_input,
                box.original_text,
                settings.source_lang,
                "fr",
            )
            return plain, safe_html
        plain = await asyncio.to_thread(
            translate_plain_native,
            box.original_text,
            settings.source_lang,
            "fr",
        )
        return plain, html_lib.escape(plain, quote=False).replace("\n", "<br>")

    if provider in ("lmstudio", "custom"):
        base_url = settings.base_url.rstrip("/")
        if not base_url.endswith("/v1") and provider == "lmstudio":
            base_url = base_url + "/v1"
        url = f"{base_url}/chat/completions"
        model = settings.model.strip()
        if not model:
            # Try auto-fetching first loaded model
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{base_url}/models")
                r.raise_for_status()
                models = [m.get("id", "") for m in r.json().get("data", []) if m.get("id")]
                if not models:
                    raise RuntimeError("Aucun modèle n'est chargé dans LM Studio. Chargez un modèle puis démarrez le serveur local.")
                model = models[0]

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": source_input},
            ],
            "temperature": 0.2,
            "max_tokens": max(256, min(4096, len(source_input) * 3 + 128)),
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            raw = data["choices"][0]["message"]["content"]

    elif provider == "ollama":
        base_url = (settings.base_url or "http://127.0.0.1:11434").rstrip("/")
        # Strip /v1 if user pasted OpenAI endpoint
        base_url = re.sub(r"/v1$", "", base_url)
        model = settings.model.strip()
        if not model:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{base_url}/api/tags")
                r.raise_for_status()
                models = [m.get("name", "") for m in r.json().get("models", []) if m.get("name")]
                if not models:
                    raise RuntimeError("Aucun modèle Ollama installé. Exécutez par exemple `ollama pull qwen2.5:7b`.")
                model = models[0]
        payload = {
            "model": model,
            "stream": False,
            "options": {"temperature": 0.2},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": source_input},
            ],
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(f"{base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            raw = data["message"]["content"]

    elif provider == "argos":
        try:
            import argostranslate.translate as argos_translate  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Argos Translate n'est pas installé dans cet environnement Python. "
                "Utilisez LM Studio (déjà installé sur votre PC) ou Ollama, ou installez argostranslate dans un environnement Python 3.11/3.12."
            ) from exc
        from_code = settings.source_lang if settings.source_lang != "auto" else "en"
        raw = argos_translate.translate(box.original_text, from_code, "fr")
        has_tags = False

    else:
        raise RuntimeError(f"Moteur de traduction inconnu : {provider}")

    cleaned = _clean_llm_output(raw)
    if has_tags:
        safe_html = _sanitize_html_fragment(cleaned)
        # Convert bare newlines inside LLM HTML output to <br>
        if "\n" in safe_html and "<br" not in safe_html.lower():
            safe_html = safe_html.replace("\n", "<br>")
        plain = strip_html(safe_html)
        return plain, safe_html
    else:
        plain = cleaned
        safe_html = html_lib.escape(plain).replace("\n", "<br>")
        return plain, safe_html
