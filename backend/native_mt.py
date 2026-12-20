from __future__ import annotations

import html as html_lib
import json
import re
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .paths import DATA_DIR

MODELS_DIR = DATA_DIR / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

ARGOS_INDEX_URL = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
CACHE_INDEX_PATH = MODELS_DIR / "argos_index_cache.json"

# Friendly French display names for source languages
FR_LANG_LABELS: Dict[str, str] = {
    "en": "Anglais",
    "es": "Espagnol",
    "de": "Allemand",
    "it": "Italien",
    "pt": "Portugais",
    "nl": "Néerlandais",
    "ru": "Russe",
    "zh": "Chinois",
    "zt": "Chinois trad.",
    "ja": "Japonais",
    "ko": "Coréen",
    "ar": "Arabe",
    "pl": "Polonais",
    "tr": "Turc",
    "sv": "Suédois",
    "da": "Danois",
    "fi": "Finnois",
    "nb": "Norvégien",
    "cs": "Tchèque",
    "sk": "Slovaque",
    "ro": "Roumain",
    "hu": "Hongrois",
    "el": "Grec",
    "he": "Hébreu",
    "uk": "Ukrainien",
    "bg": "Bulgare",
    "ca": "Catalan",
    "hi": "Hindi",
    "id": "Indonésien",
    "vi": "Vietnamien",
    "th": "Thaï",
    "fa": "Persan",
    "fr": "Français",
}

# Loaded CTranslate2 + SentencePiece pairs cache (thread-safe)
_LOCK = threading.Lock()
_LOADED_PAIRS: Dict[str, Dict[str, Any]] = {}


def is_native_engine_available() -> bool:
    import importlib.util

    return (
        importlib.util.find_spec("ctranslate2") is not None
        and importlib.util.find_spec("sentencepiece") is not None
    )


def _pair_dir(from_code: str, to_code: str) -> Path:
    safe_from = re.sub(r"[^a-z0-9_-]", "", from_code.lower())
    safe_to = re.sub(r"[^a-z0-9_-]", "", to_code.lower())
    return MODELS_DIR / f"{safe_from}_{safe_to}"


def list_installed_models() -> List[Dict[str, Any]]:
    """Return metadata for all installed native translation pairs."""
    items: List[Dict[str, Any]] = []
    if not MODELS_DIR.exists():
        return items
    for d in sorted(MODELS_DIR.iterdir()):
        if not d.is_dir():
            continue
        meta_path = d / "metadata.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            fc = meta.get("from_code", "")
            tc = meta.get("to_code", "")
            if not fc or not tc:
                continue
            model_bin = _find_model_dir(d)
            spm_file = _find_spm_file(d)
            if not model_bin or not spm_file:
                continue
            items.append(
                {
                    "id": f"{fc}->{tc}",
                    "from_code": fc,
                    "to_code": tc,
                    "from_name": FR_LANG_LABELS.get(fc, meta.get("from_name", fc)),
                    "to_name": FR_LANG_LABELS.get(tc, meta.get("to_name", tc)),
                    "version": meta.get("package_version", ""),
                    "size_mb": round(_dir_size_bytes(d) / (1024 * 1024), 1),
                }
            )
        except Exception:
            continue
    return items


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def _find_model_dir(root: Path) -> Optional[Path]:
    for p in root.rglob("model.bin"):
        return p.parent
    return None


def _find_spm_file(root: Path) -> Optional[Path]:
    for candidate in ("sentencepiece.model", "spm.model", "bpe.model"):
        for p in root.rglob(candidate):
            return p
    return None


def get_translation_route(from_code: str, to_code: str = "fr") -> Optional[List[Tuple[str, str]]]:
    """Find a direct route [(from, to)] or pivot route [(from, 'en'), ('en', to)] using installed packs."""
    installed = {(m["from_code"], m["to_code"]) for m in list_installed_models()}
    fc = from_code.lower()
    tc = to_code.lower()
    if fc == tc:
        return []
    if (fc, tc) in installed:
        return [(fc, tc)]
    if fc != "en" and tc != "en" and (fc, "en") in installed and ("en", tc) in installed:
        return [(fc, "en"), ("en", tc)]
    # Check Chinese alias zh/zt
    if fc == "zh" and ("zt", tc) in installed:
        return [("zt", tc)]
    if fc == "zh" and ("zt", "en") in installed and ("en", tc) in installed:
        return [("zt", "en"), ("en", tc)]
    return None


def list_supported_fr_languages() -> List[Dict[str, Any]]:
    """List languages that can currently be translated to French natively (direct or via EN pivot)."""
    installed = list_installed_models()
    installed_pairs = {(m["from_code"], m["to_code"]) for m in installed}
    codes = sorted({fc for fc, _ in installed_pairs if fc != "fr"})
    out = []
    for c in codes:
        if (c, "fr") in installed_pairs:
            route = [(c, "fr")]
        elif (c, "en") in installed_pairs and ("en", "fr") in installed_pairs:
            route = [(c, "en"), ("en", "fr")]
        else:
            continue
        out.append(
            {
                "code": c,
                "name": FR_LANG_LABELS.get(c, c),
                "direct": len(route) == 1,
                "route": " → ".join([route[0][0]] + [r[1] for r in route]),
            }
        )
    return out


async def fetch_available_index(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Fetch official Argos Translate model index (cached locally)."""
    if not force_refresh and CACHE_INDEX_PATH.exists():
        try:
            return json.loads(CACHE_INDEX_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        r = await client.get(ARGOS_INDEX_URL)
        r.raise_for_status()
        data = r.json()
        CACHE_INDEX_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data


async def list_catalog_for_french(force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Return curated list of downloadable packs useful for translating any language -> French."""
    raw = await fetch_available_index(force_refresh=force_refresh)
    installed_ids = {m["id"] for m in list_installed_models()}
    has_en_fr = "en->fr" in installed_ids

    # Map direct -> fr packs first, and fallback -> en packs
    direct_fr: Dict[str, Dict[str, Any]] = {}
    via_en: Dict[str, Dict[str, Any]] = {}

    for entry in raw:
        fc = entry.get("from_code", "").lower()
        tc = entry.get("to_code", "").lower()
        links = entry.get("links") or []
        if not fc or not tc or not links or fc == "fr":
            continue
        if tc == "fr":
            direct_fr[fc] = entry
        elif tc == "en":
            via_en[fc] = entry

    catalog: List[Dict[str, Any]] = []
    seen = set()

    # Priority order for common European & world languages
    priority = ["en", "es", "de", "it", "pt", "nl", "ru", "zh", "ja", "ko", "ar", "pl", "tr", "sv", "uk", "ro", "cs", "el", "he", "hi", "id", "vi", "da", "fi", "nb"]
    all_codes = priority + sorted((set(direct_fr.keys()) | set(via_en.keys())) - set(priority))

    for code in all_codes:
        if code in seen or code == "fr":
            continue
        if code in direct_fr:
            entry = direct_fr[code]
            pid = f"{code}->fr"
            seen.add(code)
            catalog.append(
                {
                    "id": pid,
                    "from_code": code,
                    "to_code": "fr",
                    "from_name": FR_LANG_LABELS.get(code, entry.get("from_name", code)),
                    "to_name": "Français",
                    "label": f"{FR_LANG_LABELS.get(code, entry.get('from_name', code))} → Français",
                    "direct": True,
                    "requires_en_fr": False,
                    "installed": pid in installed_ids,
                    "version": entry.get("package_version", ""),
                    "url": entry["links"][0],
                }
            )
        elif code in via_en and code != "en":
            entry = via_en[code]
            pid = f"{code}->en"
            seen.add(code)
            catalog.append(
                {
                    "id": pid,
                    "from_code": code,
                    "to_code": "en",
                    "from_name": FR_LANG_LABELS.get(code, entry.get("from_name", code)),
                    "to_name": "Anglais (relais → FR)",
                    "label": f"{FR_LANG_LABELS.get(code, entry.get('from_name', code))} → Français (via Anglais)",
                    "direct": False,
                    "requires_en_fr": not has_en_fr,
                    "installed": pid in installed_ids,
                    "version": entry.get("package_version", ""),
                    "url": entry["links"][0],
                }
            )

    return catalog


async def download_and_install_pack(
    from_code: str,
    to_code: str,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Download an official .argosmodel archive and extract it locally under data/models/."""
    raw = await fetch_available_index(force_refresh=False)
    entry = next(
        (
            e
            for e in raw
            if e.get("from_code", "").lower() == from_code.lower()
            and e.get("to_code", "").lower() == to_code.lower()
            and e.get("links")
        ),
        None,
    )
    if not entry:
        # Try refreshing index once
        raw = await fetch_available_index(force_refresh=True)
        entry = next(
            (
                e
                for e in raw
                if e.get("from_code", "").lower() == from_code.lower()
                and e.get("to_code", "").lower() == to_code.lower()
                and e.get("links")
            ),
            None,
        )
    if not entry:
        raise RuntimeError(f"Pack introuvable pour {from_code} → {to_code}.")

    url = entry["links"][0]
    tmp_zip = MODELS_DIR / f".tmp_{from_code}_{to_code}.zip"
    target_dir = _pair_dir(from_code, to_code)
    tmp_extract = MODELS_DIR / f".extract_{from_code}_{to_code}"

    try:
        async with httpx.AsyncClient(timeout=180.0, follow_redirects=True) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                downloaded = 0
                with tmp_zip.open("wb") as out:
                    async for chunk in resp.aiter_bytes(chunk_size=131072):
                        out.write(chunk)
                        downloaded += len(chunk)
                        if on_progress:
                            on_progress(downloaded, total, "download")

        if on_progress:
            on_progress(1, 1, "extract")

        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)
        tmp_extract.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(str(tmp_zip), "r") as zf:
            zf.extractall(str(tmp_extract))

        # Locate extracted root folder containing metadata.json
        meta_files = list(tmp_extract.rglob("metadata.json"))
        if not meta_files:
            raise RuntimeError("Archive de modèle invalide (metadata.json manquant).")
        src_root = meta_files[0].parent

        # Unload cached instance if replacing
        key = f"{from_code.lower()}->{to_code.lower()}"
        with _LOCK:
            _LOADED_PAIRS.pop(key, None)

        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        shutil.move(str(src_root), str(target_dir))

        return {
            "id": key,
            "from_code": from_code.lower(),
            "to_code": to_code.lower(),
            "size_mb": round(_dir_size_bytes(target_dir) / (1024 * 1024), 1),
        }
    finally:
        tmp_zip.unlink(missing_ok=True)
        if tmp_extract.exists():
            shutil.rmtree(tmp_extract, ignore_errors=True)


def delete_pack(from_code: str, to_code: str) -> bool:
    key = f"{from_code.lower()}->{to_code.lower()}"
    with _LOCK:
        _LOADED_PAIRS.pop(key, None)
    target_dir = _pair_dir(from_code, to_code)
    if not target_dir.exists():
        return False
    shutil.rmtree(target_dir, ignore_errors=True)
    return True


def _load_pair(from_code: str, to_code: str) -> Dict[str, Any]:
    key = f"{from_code.lower()}->{to_code.lower()}"
    with _LOCK:
        if key in _LOADED_PAIRS:
            return _LOADED_PAIRS[key]

    import ctranslate2
    import sentencepiece as spm

    pdir = _pair_dir(from_code, to_code)
    model_dir = _find_model_dir(pdir)
    spm_file = _find_spm_file(pdir)
    if not model_dir or not spm_file:
        raise RuntimeError(f"Le pack de traduction local {from_code.upper()} → {to_code.upper()} n'est pas installé.")

    sp = spm.SentencePieceProcessor(model_file=str(spm_file))
    translator = ctranslate2.Translator(str(model_dir), device="cpu", compute_type="int8")

    # Detect whether SentencePiece model is shared or source-only / check vocab size
    bundle = {"sp": sp, "translator": translator, "model_dir": str(model_dir)}
    with _LOCK:
        _LOADED_PAIRS[key] = bundle
    return bundle


def _split_sentences(text: str) -> List[str]:
    """Lightweight sentence splitter preserving line breaks and common abbreviations."""
    if not text or len(text) <= 220:
        return [text]
    # Split on sentence-ending punctuation followed by whitespace + uppercase/digit/quote
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ0-9\"'«(\[])", text)
    return [p for p in parts if p]


def _translate_segment_pair(text: str, from_code: str, to_code: str) -> str:
    stripped = text.strip()
    if not stripped:
        return text
    # Skip pure numbers / punctuation
    if re.fullmatch(r"[\d\s.,;:+\-*/()%€$£¥@#&=_|\\/<>\[\]{}'\"•·–—]+", stripped):
        return text

    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()) :]

    bundle = _load_pair(from_code, to_code)
    sp = bundle["sp"]
    translator = bundle["translator"]

    # Preserve line breaks
    out_lines: List[str] = []
    for line in stripped.split("\n"):
        if not line.strip():
            out_lines.append("")
            continue
        sentences = _split_sentences(line)
        batch_tokens = [sp.encode(s, out_type=str) for s in sentences]
        results = translator.translate_batch(
            batch_tokens,
            beam_size=4,
            length_penalty=0.95,
            max_decoding_length=512,
            repetition_penalty=1.08,
        )
        decoded = []
        for res in results:
            toks = res.hypotheses[0] if res.hypotheses else []
            piece = sp.decode(toks)
            # Clean any leftover SentencePiece word-boundary markers (▁ / U+2581)
            piece = piece.replace("\u2581", " ")
            piece = re.sub(r"[ \t]{2,}", " ", piece).strip()
            piece = re.sub(r"\s+([.,…])", r"\1", piece)
            decoded.append(piece)
        out_lines.append(" ".join(d for d in decoded if d))

    return leading + "\n".join(out_lines) + trailing


def detect_language(text: str) -> str:
    """Detect source language 100% locally (script heuristics + langdetect)."""
    sample = (text or "").strip()
    if not sample:
        return "en"

    # Quick Unicode script checks (fast and very reliable for non-Latin scripts)
    if re.search(r"[\u3040-\u30ff]", sample):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", sample):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", sample):
        return "zh"
    if re.search(r"[\u0600-\u06ff]", sample):
        return "ar"
    if re.search(r"[\u0590-\u05ff]", sample):
        return "he"
    if re.search(r"[\u0370-\u03ff]", sample):
        return "el"
    if re.search(r"[\u0900-\u097f]", sample):
        return "hi"
    if re.search(r"[\u0400-\u04ff]", sample):
        # Distinguish Ukrainian vs Russian heuristically
        if re.search(r"[іїєґІЇЄҐ]", sample):
            return "uk"
        return "ru"

    try:
        from langdetect import DetectorFactory, detect  # type: ignore

        DetectorFactory.seed = 0
        code = detect(sample).lower()
        if code.startswith("zh"):
            return "zh"
        if code == "no":
            return "nb"
        return code
    except Exception:
        return "en"


def translate_plain_native(text: str, source_lang: str = "auto", target_lang: str = "fr") -> str:
    """Translate plain text using installed native CTranslate2/SentencePiece models."""
    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(text)
    if src == target_lang.lower():
        return text

    route = get_translation_route(src, target_lang)
    if route is None:
        label = FR_LANG_LABELS.get(src, src.upper())
        raise RuntimeError(
            f"Le pack natif pour « {label} → Français » n'est pas encore installé. "
            f"Ouvrez les paramètres (Moteur natif) et téléchargez-le en un clic !"
        )

    current = text
    for fc, tc in route:
        current = _translate_segment_pair(current, fc, tc)
    return current


def translate_html_native(html_fragment: str, plain_fallback: str, source_lang: str = "auto", target_lang: str = "fr") -> Tuple[str, str]:
    """Translate an HTML fragment segment-by-segment while preserving <b>, <i>, <u>, <span style=...>, <br>."""
    if not html_fragment or not re.search(r"<(b|i|u|span|strong|em|br)\b", html_fragment, flags=re.IGNORECASE):
        translated = translate_plain_native(plain_fallback or html_fragment, source_lang=source_lang, target_lang=target_lang)
        return translated, html_lib.escape(translated, quote=False).replace("\n", "<br>")

    # Detect language ONCE on the entire plain text so short inline bold words stay consistent!
    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(plain_fallback)
    if src == target_lang.lower():
        return plain_fallback, html_fragment

    route = get_translation_route(src, target_lang)
    if route is None:
        label = FR_LANG_LABELS.get(src, src.upper())
        raise RuntimeError(
            f"Le pack natif pour « {label} → Français » n'est pas encore installé. "
            f"Ouvrez les paramètres (Moteur natif) et téléchargez-le en un clic !"
        )

    tokens = re.split(r"(<[^>]+>)", html_fragment)
    out_tokens: List[str] = []
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith("<") and tok.endswith(">"):
            out_tokens.append(tok)
        else:
            unescaped = html_lib.unescape(tok)
            if not unescaped.strip():
                out_tokens.append(tok)
                continue
            translated = unescaped
            for fc, tc in route:
                translated = _translate_segment_pair(translated, fc, tc)
            out_tokens.append(html_lib.escape(translated, quote=False))

    new_html = "".join(out_tokens)
    plain = re.sub(r"<br\s*/?>", "\n", new_html, flags=re.IGNORECASE)
    plain = re.sub(r"<[^>]+>", "", plain)
    plain = html_lib.unescape(plain)
    return plain, new_html
