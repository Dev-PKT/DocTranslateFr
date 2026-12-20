from __future__ import annotations

import html as html_lib
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .native_mt import detect_language
from .native_nllb import is_nllb_installed, translate_html_nllb, translate_plain_nllb

from .paths import DATA_DIR

OPUS_DIR = DATA_DIR / "models" / "opus_big_en_fr"
OPUS_REPO = "craftwise/ct2-opus-mt-tc-big-en-fr-int8"
OPUS_FILES = [
    "config.json",
    "model.bin",
    "shared_vocabulary.json",
    "source.spm",
    "target.spm",
    "vocab.json",
]

_LOCK = threading.Lock()
_LOADED: Optional[Dict[str, Any]] = None


def is_opus_big_installed() -> bool:
    return (
        (OPUS_DIR / "model.bin").exists()
        and (OPUS_DIR / "source.spm").exists()
        and (OPUS_DIR / "target.spm").exists()
    )


def opus_big_size_mb() -> float:
    if not OPUS_DIR.exists():
        return 0.0
    total = sum(p.stat().st_size for p in OPUS_DIR.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 1)


def delete_opus_big() -> bool:
    global _LOADED
    with _LOCK:
        _LOADED = None
    if not OPUS_DIR.exists():
        return False
    shutil.rmtree(OPUS_DIR, ignore_errors=True)
    return True


async def download_opus_big(on_progress: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
    """Download Helsinki-NLP OPUS-MT-TC-BIG EN->FR CTranslate2 int8 (~223 MB)."""
    tmp_dir = OPUS_DIR.parent / ".opus_tmp"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        sizes: Dict[str, int] = {}
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            for fname in OPUS_FILES:
                url = f"https://huggingface.co/{OPUS_REPO}/resolve/main/{fname}"
                try:
                    hr = await client.head(url)
                    sizes[fname] = int(hr.headers.get("content-length") or 0)
                except Exception:
                    sizes[fname] = 0

        total_expected = sum(sizes.values())
        downloaded_total = 0

        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            for fname in OPUS_FILES:
                url = f"https://huggingface.co/{OPUS_REPO}/resolve/main/{fname}"
                out_path = tmp_dir / fname
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with out_path.open("wb") as out:
                        async for chunk in resp.aiter_bytes(chunk_size=262144):
                            out.write(chunk)
                            downloaded_total += len(chunk)
                            if on_progress:
                                on_progress(downloaded_total, total_expected, f"Téléchargement {fname}…")

        global _LOADED
        with _LOCK:
            _LOADED = None
        if OPUS_DIR.exists():
            shutil.rmtree(OPUS_DIR, ignore_errors=True)
        shutil.move(str(tmp_dir), str(OPUS_DIR))

        return {"id": "opus-mt-tc-big-en-fr", "size_mb": opus_big_size_mb()}
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _load_opus() -> Dict[str, Any]:
    global _LOADED
    with _LOCK:
        if _LOADED is not None:
            return _LOADED

    import ctranslate2
    import sentencepiece as spm

    if not is_opus_big_installed():
        raise RuntimeError(
            "Le modèle « Qualité max (OPUS-MT Big EN→FR) » n'est pas installé. "
            "Ouvrez les paramètres et cliquez sur « Installer »."
        )

    sp_src = spm.SentencePieceProcessor(model_file=str(OPUS_DIR / "source.spm"))
    sp_tgt = spm.SentencePieceProcessor(model_file=str(OPUS_DIR / "target.spm"))
    translator = ctranslate2.Translator(str(OPUS_DIR), device="cpu", compute_type="int8")

    bundle = {"sp_src": sp_src, "sp_tgt": sp_tgt, "translator": translator}
    with _LOCK:
        _LOADED = bundle
    return bundle


def _is_chunk_skippable(s: str) -> bool:
    t = s.strip()
    if not t:
        return True
    if re.fullmatch(r"[\d\s.,;:+\-*/()%€$£¥@#&=_|\\/<>\[\]{}'\"•·–—]+", t):
        return True
    # Bare domains like "example.com" or URLs/emails
    if re.fullmatch(r"(?:https?://|www\.)\S+", t, re.IGNORECASE):
        return True
    if re.fullmatch(r"[a-zA-Z0-9\-]+(?:\.[a-zA-Z0-9\-]+)+(?:/\S*)?", t):
        return True
    if "/" in t and " " not in t and "." in t:
        return True
    return False


def _match_case(src: str, out: str) -> str:
    letters = [c for c in src if c.isalpha()]
    if len(letters) >= 3 and all(c.isupper() for c in letters):
        return out.upper()
    return out


def _split_sentences(text: str) -> List[str]:
    if not text or len(text) <= 220:
        return [text]
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ0-9\"'«(\[])", text)
    return [p for p in parts if p]


def _translate_opus_plain_chunk(text: str) -> str:
    stripped = text.strip()
    if _is_chunk_skippable(stripped):
        return text

    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()) :]

    # Preserve leading 2-digit list label prefix like "01 Item" (never split "100 days of summer")
    prefix_match = re.match(r"^(0\d\s+)([A-ZÀ-ÖØ-Þ].*)$", stripped)
    num_prefix = ""
    core = stripped
    if prefix_match:
        num_prefix = prefix_match.group(1)
        core = prefix_match.group(2)

    bundle = _load_opus()
    sp_src = bundle["sp_src"]
    sp_tgt = bundle["sp_tgt"]
    translator = bundle["translator"]

    # Split around special middle-dot / bullet / pipe separators so OPUS never emits '⁇'
    # and domain chunks like 'example.com' stay untouched!
    sep_parts = re.split(r"(\s*[·•|]\s*)", core)
    out_parts: List[str] = []
    for part in sep_parts:
        if not part:
            continue
        if re.fullmatch(r"\s*[·•|]\s*", part):
            out_parts.append(part)
            continue
        if _is_chunk_skippable(part):
            out_parts.append(part)
            continue
        p_lead = part[: len(part) - len(part.lstrip())]
        p_trail = part[len(part.rstrip()) :]
        p_core = part.strip()

        sentences = _split_sentences(p_core)
        batch = [sp_src.encode(s, out_type=str) + ["</s>"] for s in sentences]
        results = translator.translate_batch(
            batch,
            beam_size=4,
            length_penalty=0.95,
            repetition_penalty=1.08,
            max_decoding_length=512,
        )
        decoded = []
        for s, res in zip(sentences, results):
            toks = res.hypotheses[0] if res.hypotheses else []
            piece = sp_tgt.decode(toks).replace("\u2581", " ").replace("⁇", "").strip()
            piece = re.sub(r"[ \t]{2,}", " ", piece)
            piece = re.sub(r"\s+([.,…])", r"\1", piece)
            piece = _match_case(s, piece)
            decoded.append(piece)
        out_parts.append(p_lead + " ".join(d for d in decoded if d) + p_trail)

    return leading + num_prefix + "".join(out_parts) + trailing


def translate_plain_opus_big(text: str, source_lang: str = "auto") -> str:
    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(text)
    if src == "fr":
        return text
    # OPUS-MT-TC-BIG is specialized EN->FR; for other languages automatically delegate to NLLB-200 (200 langs!)
    if src != "en":
        if is_nllb_installed():
            return translate_plain_nllb(text, source_lang=src)
        raise RuntimeError(
            f"Langue détectée '{src}' : OPUS-MT Big ne couvre que EN→FR. Installez le palier Équilibré (NLLB-200) pour cette langue."
        )
    out_lines = [
        _translate_opus_plain_chunk(line) if line.strip() else ""
        for line in text.split("\n")
    ]
    return "\n".join(out_lines)


def translate_html_opus_big(html_fragment: str, plain_fallback: str, source_lang: str = "auto") -> Tuple[str, str]:
    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(plain_fallback)
    if src == "fr":
        return plain_fallback, html_fragment
    if src != "en":
        if is_nllb_installed():
            return translate_html_nllb(html_fragment, plain_fallback, source_lang=src)
        raise RuntimeError(
            f"Langue détectée '{src}' : OPUS-MT Big ne couvre que EN→FR. Installez le palier Équilibré (NLLB-200) pour cette langue."
        )

    if not html_fragment or not re.search(r"<(b|i|u|span|strong|em|br)\b", html_fragment, flags=re.IGNORECASE):
        translated = translate_plain_opus_big(plain_fallback or html_fragment, source_lang="en")
        return translated, html_lib.escape(translated, quote=False).replace("\n", "<br>")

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
            translated = _translate_opus_plain_chunk(unescaped)
            out_tokens.append(html_lib.escape(translated, quote=False))

    new_html = "".join(out_tokens)
    plain = re.sub(r"<br\s*/?>", "\n", new_html, flags=re.IGNORECASE)
    plain = re.sub(r"<[^>]+>", "", plain)
    plain = html_lib.unescape(plain)
    return plain, new_html
