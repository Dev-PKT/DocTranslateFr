from __future__ import annotations

import html as html_lib
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .native_mt import detect_language

BASE_DIR = Path(__file__).resolve().parent.parent
NLLB_DIR = BASE_DIR / "data" / "models" / "nllb_200_600m"
NLLB_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
NLLB_FILES = [
    "config.json",
    "model.bin",
    "sentencepiece.bpe.model",
    "shared_vocabulary.txt",
    "special_tokens_map.json",
]

# ISO 639-1 (langdetect / UI) -> FLORES-200 code used by NLLB-200
ISO_TO_FLORES: Dict[str, str] = {
    "en": "eng_Latn",
    "fr": "fra_Latn",
    "es": "spa_Latn",
    "de": "deu_Latn",
    "it": "ita_Latn",
    "pt": "por_Latn",
    "nl": "nld_Latn",
    "ru": "rus_Cyrl",
    "zh": "zho_Hans",
    "zt": "zho_Hant",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
    "ar": "arb_Arab",
    "pl": "pol_Latn",
    "tr": "tur_Latn",
    "sv": "swe_Latn",
    "da": "dan_Latn",
    "fi": "fin_Latn",
    "nb": "nob_Latn",
    "no": "nob_Latn",
    "cs": "ces_Latn",
    "sk": "slk_Latn",
    "ro": "ron_Latn",
    "hu": "hun_Latn",
    "el": "ell_Grek",
    "he": "heb_Hebr",
    "uk": "ukr_Cyrl",
    "bg": "bul_Cyrl",
    "ca": "cat_Latn",
    "hr": "hrv_Latn",
    "sr": "srp_Cyrl",
    "sl": "slv_Latn",
    "et": "est_Latn",
    "lv": "lvs_Latn",
    "lt": "lit_Latn",
    "hi": "hin_Deva",
    "bn": "ben_Beng",
    "id": "ind_Latn",
    "ms": "zsm_Latn",
    "vi": "vie_Latn",
    "th": "tha_Thai",
    "fa": "pes_Arab",
}

_LOCK = threading.Lock()
_LOADED: Optional[Dict[str, Any]] = None


def is_nllb_installed() -> bool:
    return (NLLB_DIR / "model.bin").exists() and (NLLB_DIR / "sentencepiece.bpe.model").exists()


def nllb_size_mb() -> float:
    if not NLLB_DIR.exists():
        return 0.0
    total = sum(p.stat().st_size for p in NLLB_DIR.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 1)


def delete_nllb() -> bool:
    global _LOADED
    with _LOCK:
        _LOADED = None
    if not NLLB_DIR.exists():
        return False
    shutil.rmtree(NLLB_DIR, ignore_errors=True)
    return True


async def download_nllb(on_progress: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
    """Download NLLB-200 distilled-600M CTranslate2 int8 directly from HuggingFace."""
    tmp_dir = NLLB_DIR.parent / ".nllb_tmp"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Compute total expected size first for accurate progress bar
        sizes: Dict[str, int] = {}
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            for fname in NLLB_FILES:
                url = f"https://huggingface.co/{NLLB_REPO}/resolve/main/{fname}"
                try:
                    hr = await client.head(url)
                    sizes[fname] = int(hr.headers.get("content-length") or 0)
                except Exception:
                    sizes[fname] = 0

        total_expected = sum(sizes.values())
        downloaded_total = 0

        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            for fname in NLLB_FILES:
                url = f"https://huggingface.co/{NLLB_REPO}/resolve/main/{fname}"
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
        if NLLB_DIR.exists():
            shutil.rmtree(NLLB_DIR, ignore_errors=True)
        shutil.move(str(tmp_dir), str(NLLB_DIR))

        return {"id": "nllb-200-600m", "size_mb": nllb_size_mb(), "languages": 200}
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _load_nllb() -> Dict[str, Any]:
    global _LOADED
    with _LOCK:
        if _LOADED is not None:
            return _LOADED

    import ctranslate2
    import sentencepiece as spm

    if not is_nllb_installed():
        raise RuntimeError(
            "Le modèle « Équilibré (NLLB-200) » n'est pas encore installé. "
            "Ouvrez les paramètres et cliquez sur « Installer »."
        )

    sp = spm.SentencePieceProcessor(model_file=str(NLLB_DIR / "sentencepiece.bpe.model"))
    translator = ctranslate2.Translator(str(NLLB_DIR), device="cpu", compute_type="int8")

    bundle = {"sp": sp, "translator": translator}
    with _LOCK:
        _LOADED = bundle
    return bundle


def _split_sentences(text: str) -> List[str]:
    if not text or len(text) <= 220:
        return [text]
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Þ0-9\"'«(\[])", text)
    return [p for p in parts if p]


def _translate_nllb_segment(text: str, src_flores: str, tgt_flores: str = "fra_Latn") -> str:
    stripped = text.strip()
    if not stripped:
        return text
    if re.fullmatch(r"[\d\s.,;:+\-*/()%€$£¥@#&=_|\\/<>\[\]{}'\"•·–—]+", stripped):
        return text

    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()) :]

    bundle = _load_nllb()
    sp = bundle["sp"]
    translator = bundle["translator"]

    out_lines: List[str] = []
    for line in stripped.split("\n"):
        if not line.strip():
            out_lines.append("")
            continue
        sentences = _split_sentences(line)
        batch_tokens = [[src_flores] + sp.encode(s, out_type=str) + ["</s>"] for s in sentences]
        target_prefix = [[tgt_flores]] * len(sentences)
        results = translator.translate_batch(
            batch_tokens,
            target_prefix=target_prefix,
            beam_size=4,
            length_penalty=0.95,
            repetition_penalty=1.08,
            max_decoding_length=512,
        )
        decoded = []
        for res in results:
            toks = res.hypotheses[0] if res.hypotheses else []
            if toks and toks[0] == tgt_flores:
                toks = toks[1:]
            piece = sp.decode(toks)
            piece = piece.replace("\u2581", " ")
            piece = re.sub(r"[ \t]{2,}", " ", piece).strip()
            # Clean stray space before French period/comma/ellipsis
            piece = re.sub(r"\s+([.,…])", r"\1", piece)
            decoded.append(piece)
        out_lines.append(" ".join(d for d in decoded if d))

    return leading + "\n".join(out_lines) + trailing


def translate_plain_nllb(text: str, source_lang: str = "auto") -> str:
    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(text)
    if src == "fr":
        return text
    src_flores = ISO_TO_FLORES.get(src, "eng_Latn")
    return _translate_nllb_segment(text, src_flores, "fra_Latn")


def translate_html_nllb(html_fragment: str, plain_fallback: str, source_lang: str = "auto") -> Tuple[str, str]:
    """Translate using NLLB-200 while preserving inline formatting tags.
    Smart optimization: if the whole box contains a single dominant inline style or simple runs,
    translate the full sentence for best grammar & gender agreement; for mixed runs, translate per-segment
    using consistent language detection on the full sentence.
    """
    if not html_fragment or not re.search(r"<(b|i|u|span|strong|em|br)\b", html_fragment, flags=re.IGNORECASE):
        translated = translate_plain_nllb(plain_fallback or html_fragment, source_lang=source_lang)
        return translated, html_lib.escape(translated, quote=False).replace("\n", "<br>")

    src = source_lang.lower() if source_lang and source_lang != "auto" else detect_language(plain_fallback)
    if src == "fr":
        return plain_fallback, html_fragment
    src_flores = ISO_TO_FLORES.get(src, "eng_Latn")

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
            translated = _translate_nllb_segment(unescaped, src_flores, "fra_Latn")
            out_tokens.append(html_lib.escape(translated, quote=False))

    new_html = "".join(out_tokens)
    plain = re.sub(r"<br\s*/?>", "\n", new_html, flags=re.IGNORECASE)
    plain = re.sub(r"<[^>]+>", "", plain)
    plain = html_lib.unescape(plain)
    return plain, new_html
