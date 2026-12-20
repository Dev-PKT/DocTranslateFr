from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import json
import re
import socket
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field


class AIProviderConfig(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    preset: str = "custom"  # gemini | groq | deepl | openrouter | mistral | openai | anthropic | custom
    name: str
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    enabled: bool = True
    is_free_tier: bool = True
    # Runtime cooldown timestamp (epoch seconds) when hitting HTTP 429 / quota
    cooldown_until: float = 0.0
    last_error: Optional[str] = None


class AIConfig(BaseModel):
    providers: List[AIProviderConfig] = Field(default_factory=list)
    fallback_to_native: bool = False
    batch_size: int = 22


# Ready-to-use presets (no hardcoded keys — user supplies their own free or paid key)
AI_PRESETS: List[Dict[str, Any]] = [
    {
        "preset": "gemini",
        "name": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-3.5-flash-lite",
        "is_free_tier": True,
        "env_var": "GEMINI_API_KEY",
        "key_url": "https://aistudio.google.com/apikey",
        "note": "Quota gratuit généreux, excellente qualité FR et balises HTML.",
    },
    {
        "preset": "groq",
        "name": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
        "is_free_tier": True,
        "env_var": "GROQ_API_KEY",
        "key_url": "https://console.groq.com/keys",
        "note": "Ultra rapide avec quota gratuit (Llama 3.3 70B).",
    },
    {
        "preset": "deepl",
        "name": "DeepL API",
        "base_url": "https://api-free.deepl.com/v2",
        "default_model": "deepl",
        "is_free_tier": True,
        "env_var": "DEEPL_API_KEY",
        "key_url": "https://www.deepl.com/pro-api",
        "note": "500 000 caractères/mois gratuits. Détecte auto Free (:fx) / Pro.",
    },
    {
        "preset": "openrouter",
        "name": "OpenRouter (modèles gratuits)",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        "is_free_tier": True,
        "env_var": "OPENROUTER_API_KEY",
        "key_url": "https://openrouter.ai/keys",
        "note": "Accès à des dizaines de modèles gratuits (:free) et payants.",
    },
    {
        "preset": "mistral",
        "name": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "mistral-small-latest",
        "is_free_tier": True,
        "env_var": "MISTRAL_API_KEY",
        "key_url": "https://console.mistral.ai/api-keys/",
        "note": "Excellent français natif, palier gratuit disponible.",
    },
    {
        "preset": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "is_free_tier": False,
        "env_var": "OPENAI_API_KEY",
        "key_url": "https://platform.openai.com/api-keys",
        "note": "Rapide et très fidèle (clé payante OpenAI).",
    },
    {
        "preset": "anthropic",
        "name": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-haiku-4-5-20251001",
        "is_free_tier": False,
        "env_var": "ANTHROPIC_API_KEY",
        "key_url": "https://console.anthropic.com/settings/keys",
        "note": "Très bon français et respect strict des balises (clé payante).",
    },
    {
        "preset": "custom",
        "name": "IA personnalisée (OpenAI-compatible)",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "is_free_tier": False,
        "env_var": "",
        "key_url": "",
        "note": "Compatible DeepSeek, Together, Cerebras, Fireworks, xAI, Perplexity, etc.",
    },
]

_PRESET_MAP = {p["preset"]: p for p in AI_PRESETS}


class RateLimitError(RuntimeError):
    """Raised when a provider hits HTTP 429 / quota / temporary outage -> triggers immediate failover."""


def mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "•" * len(k)
    return f"{k[:4]}••••{k[-4:]}"


def _redact_secret(text: str, secret: str) -> str:
    if not text:
        return ""
    s = (secret or "").strip()
    if s and len(s) >= 4:
        return text.replace(s, "••••")
    return text


def _validate_public_https_url(raw_url: str, provider_name: str = "IA") -> str:
    url = (raw_url or "").strip()
    if not url:
        raise RuntimeError(f"URL manquante pour {provider_name}.")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise RuntimeError(f"URL invalide pour {provider_name} : le protocole https:// est obligatoire.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise RuntimeError(f"Hôte interdit pour {provider_name} (adresse locale non autorisée).")
    # Direct IP literal check
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise RuntimeError(f"Hôte interdit pour {provider_name} (adresse IP privée/réservée).")
    except ValueError:
        # Resolve hostname to prevent SSRF to internal/metadata IPs
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise RuntimeError(f"Nom de domaine introuvable pour {provider_name} : {host}") from exc
        for info in infos:
            ip_str = info[4][0]
            ip = ipaddress.ip_address(ip_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
                raise RuntimeError(f"Hôte interdit pour {provider_name} (résolution vers IP non publique).")
    return url.rstrip("/")


def normalize_provider_config(p: AIProviderConfig) -> AIProviderConfig:
    """Apply preset defaults and auto-migrate deprecated Gemini model names in memory."""
    preset_meta = _PRESET_MAP.get(p.preset, {})
    model = (p.model or "").strip() or str(preset_meta.get("default_model", ""))
    if p.preset == "gemini" and model in ("", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"):
        model = "gemini-3.5-flash-lite"
    base_url = (p.base_url or "").strip() or str(preset_meta.get("base_url", ""))
    return p.model_copy(
        update={
            "name": (p.name or "").strip() or preset_meta.get("name", p.preset.upper()),
            "base_url": base_url,
            "api_key": (p.api_key or "").strip(),
            "model": model,
            "cooldown_until": 0.0,
            "last_error": None,
        }
    )


def public_ai_config(cfg: Optional[AIConfig] = None) -> Dict[str, Any]:
    """Stateless web config: presets only — user keys are stored in browser localStorage."""
    c = cfg or AIConfig()
    return {
        "storage": "local",
        "fallback_to_native": False,
        "batch_size": c.batch_size,
        "presets": AI_PRESETS,
        "providers": [],
    }


def _is_rate_limit_response(status: int, body_text: str) -> bool:
    if status in (429, 402, 503, 529):
        return True
    low = (body_text or "").lower()
    return any(
        k in low
        for k in (
            "rate limit",
            "ratelimit",
            "quota",
            "resource_exhausted",
            "too many requests",
            "insufficient_quota",
            "exceeded",
            "limit reached",
            "overloaded",
            "credit",
        )
    )


def _extract_json_array(raw: str) -> Optional[List[Dict[str, Any]]]:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    # Try direct parse
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return parsed["items"]
    except Exception:
        pass
    # Find outermost JSON array
    start = txt.find("[")
    end = txt.rfind("]")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            if isinstance(parsed, list):
                return parsed
        except Exception:
            return None
    return None


def _build_batch_system_prompt(source_lang_label: str, tone_instr: str) -> str:
    return (
        f"Tu es un traducteur professionnel expert ({source_lang_label} -> français). "
        f"{tone_instr} "
        "Règles strictes :\n"
        "1. L'utilisateur te fournit un tableau JSON [{\"id\": \"...\", \"t\": \"...\"}].\n"
        "2. Traduis CHAQUE valeur \"t\" dans un français naturel, idiomatique et exact (adapte le vocabulaire au domaine du document : ex. musique/audio 'release' = 'publier/sortie', 'royalty-free' = 'libre de droits', 'OK TO RELEASE' = 'OK À PUBLIER', 'MAY I RELEASE IT?' = 'PUIS-JE LE PUBLIER ?', 'CHECK EACH FILE' = 'VÉRIFIER CHAQUE FICHIER').\n"
        "3. NE TRADUIS JAMAIS les noms de marques/sites, les URLs, les emails ni les codes/numéros.\n"
        "4. Conserve EXACTEMENT les balises HTML internes (<b>, <i>, <u>, <span style=...>, <br>) autour des mots français équivalents, ainsi que les majuscules si l'original est TOUT EN MAJUSCULES.\n"
        "5. Garde une longueur proche de l'original pour respecter la mise en page PDF.\n"
        "6. Réponds UNIQUEMENT avec un tableau JSON valide de même taille : [{\"id\": \"...\", \"t\": \"...\"}], sans aucun texte ni explication autour."
    )


async def _call_gemini(p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = _validate_public_https_url(p.base_url or "https://generativelanguage.googleapis.com/v1beta", p.name)
    model = (p.model or "gemini-3.5-flash-lite").strip()
    url = f"{base}/models/{model}:generateContent"
    headers = {"x-goog-api-key": p.api_key, "Content-Type": "application/json"}
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.1},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, headers=headers, json=payload)
        # Auto-follow deprecation hints like "Please update your code to use models/gemini-3.5-flash-lite"
        if resp.status_code == 404:
            m = re.search(r"use\s+models/([a-zA-Z0-9._\-]+)", resp.text)
            if m and m.group(1) != model:
                alt_model = m.group(1)
                alt_url = f"{base}/models/{alt_model}:generateContent"
                resp = await client.post(alt_url, headers=headers, json=payload)
        if _is_rate_limit_response(resp.status_code, resp.text):
            raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:180], p.api_key)}")
        data = resp.json()
        cands = data.get("candidates") or []
        if not cands:
            raise RuntimeError(f"{p.name} : réponse vide.")
        parts = cands[0].get("content", {}).get("parts") or []
        return "".join(pt.get("text", "") for pt in parts).strip()


async def _call_openai_compat(p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = _validate_public_https_url(p.base_url or "", p.name)
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {p.api_key}", "Content-Type": "application/json"}
    if p.preset == "openrouter":
        headers["X-Title"] = "DocTranslateFR"
    payload = {
        "model": p.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.1,
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, headers=headers, json=payload)
        if _is_rate_limit_response(resp.status_code, resp.text):
            raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:180], p.api_key)}")
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()


async def _call_anthropic(p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = _validate_public_https_url(p.base_url or "https://api.anthropic.com/v1", p.name)
    url = f"{base}/messages"
    headers = {
        "x-api-key": p.api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": p.model or "claude-haiku-4-5-20251001",
        "max_tokens": 4096,
        "temperature": 0.1,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_text}],
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, headers=headers, json=payload)
        if _is_rate_limit_response(resp.status_code, resp.text):
            raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:180], p.api_key)}")
        data = resp.json()
        content = data.get("content") or []
        return "".join(c.get("text", "") for c in content if c.get("type") == "text").strip()


async def _call_deepl_batch(p: AIProviderConfig, texts: List[str], source_lang: str = "auto", has_html: bool = True, timeout: float = 45.0) -> List[str]:
    is_free = p.api_key.strip().endswith(":fx") or "api-free.deepl.com" in (p.base_url or "")
    url = "https://api-free.deepl.com/v2/translate" if is_free else "https://api.deepl.com/v2/translate"
    headers = {"Authorization": f"DeepL-Auth-Key {p.api_key.strip()}"}
    body: Dict[str, Any] = {
        "text": texts,
        "target_lang": "FR",
    }
    if source_lang and source_lang != "auto":
        body["source_lang"] = source_lang.upper()
    if has_html:
        body["tag_handling"] = "html"
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, headers=headers, json=body)
        if status_hit := _is_rate_limit_response(resp.status_code, resp.text):
            raise RateLimitError(f"Quota/limite DeepL atteint (HTTP {resp.status_code})")
        if resp.status_code == 456:
            raise RateLimitError("Quota mensuel DeepL dépassé (HTTP 456).")
        if resp.status_code >= 400:
            raise RuntimeError(f"DeepL HTTP {resp.status_code} : {_redact_secret(resp.text[:180], p.api_key)}")
        data = resp.json()
        return [t["text"] for t in data.get("translations", [])]


async def test_provider(p: AIProviderConfig) -> Dict[str, Any]:
    """Quick stateless live ping translating 'Hello world' -> French."""
    p = normalize_provider_config(p)
    if not p.api_key:
        return {"ok": False, "error": "Clé API vide."}
    t0 = time.monotonic()
    try:
        if p.preset == "deepl":
            res = await _call_deepl_batch(p, ["Hello world"], source_lang="en", has_html=False, timeout=12.0)
            out = res[0] if res else ""
        elif p.preset == "gemini":
            out = await _call_gemini(p, "Translate to French only.", "Hello world", timeout=12.0)
        elif p.preset == "anthropic":
            out = await _call_anthropic(p, "Translate to French only.", "Hello world", timeout=12.0)
        else:
            out = await _call_openai_compat(p, "Translate to French only.", "Hello world", timeout=12.0)
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "sample": out, "latency_ms": ms}
    except Exception as exc:
        return {"ok": False, "error": _redact_secret(str(exc), p.api_key)}


def _sanitize_html_fragment(fragment: str) -> str:
    fragment = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", fragment, flags=re.IGNORECASE | re.DOTALL)
    allowed = re.compile(r"^</?(b|strong|i|em|u|br|span)\b[^>]*>$", flags=re.IGNORECASE)
    parts = re.split(r"(<[^>]+>)", fragment)
    return "".join(p for p in parts if not (p.startswith("<") and p.endswith(">")) or allowed.match(p.strip()))


async def translate_batch_with_failover(
    items: List[Tuple[str, str, bool]],  # (id, source_input, has_tags)
    source_lang: str,
    source_lang_label: str,
    tone_instr: str,
    providers: Optional[List[AIProviderConfig]] = None,
    cooldowns: Optional[Dict[str, float]] = None,
    on_switch: Optional[Callable[[str, str, str], None]] = None,
) -> Tuple[Dict[str, Tuple[str, str]], str]:
    """Translate a batch of items using request-supplied AI providers (stateless, never saved on server).

    Returns (mapping id -> (plain, html), provider_name_used).
    Raises RateLimitError if ALL cloud providers are unavailable/exhausted.
    """
    now = time.time()
    cool = cooldowns if cooldowns is not None else {}
    raw_list_cfg = [normalize_provider_config(p) for p in (providers or [])]
    candidates = [p for p in raw_list_cfg if p.enabled and p.api_key]
    if not candidates:
        raise RateLimitError("Aucune clé API IA configurée. Ajoutez au moins une clé (Gemini, Groq, DeepL, OpenRouter…) dans votre navigateur.")

    # Order: non-cooldown providers first (respecting user priority order), then cooled-down ones as last resort
    ready = [p for p in candidates if cool.get(p.id, 0.0) <= now]
    cooling = [p for p in candidates if cool.get(p.id, 0.0) > now]
    ordered = ready + cooling

    sys_prompt = _build_batch_system_prompt(source_lang_label, tone_instr)
    payload_str = json.dumps([{"id": bid, "t": src} for bid, src, _ in items], ensure_ascii=False)
    last_err = ""
    prev_failed_name: Optional[str] = None

    for p in ordered:
        if prev_failed_name and on_switch:
            on_switch(prev_failed_name, p.name, last_err)
        try:
            if p.preset == "deepl":
                raw_list = await _call_deepl_batch(p, [src for _, src, _ in items], source_lang=source_lang, has_html=True)
                if len(raw_list) != len(items):
                    raise RuntimeError("DeepL a retourné un nombre de segments inattendu.")
                out_map: Dict[str, Tuple[str, str]] = {}
                for (bid, _, has_tags), tr_raw in zip(items, raw_list):
                    if has_tags:
                        safe_h = _sanitize_html_fragment(tr_raw)
                        plain = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", safe_h, flags=re.I)))
                        out_map[bid] = (plain, safe_h)
                    else:
                        out_map[bid] = (tr_raw, html_lib.escape(tr_raw, quote=False).replace("\n", "<br>"))
                cool.pop(p.id, None)
                return out_map, p.name

            # LLM batch JSON path (Gemini / Groq / Mistral / OpenRouter / OpenAI / Anthropic / Custom)
            if p.preset == "gemini":
                raw = await _call_gemini(p, sys_prompt, payload_str)
            elif p.preset == "anthropic":
                raw = await _call_anthropic(p, sys_prompt, payload_str)
            else:
                raw = await _call_openai_compat(p, sys_prompt, payload_str)

            arr = _extract_json_array(raw)
            if not arr:
                raise RuntimeError(f"{p.name} : format JSON invalide.")

            by_id = {str(obj.get("id")): str(obj.get("t", "")) for obj in arr if isinstance(obj, dict) and "id" in obj}
            out_map = {}
            for bid, orig_src, has_tags in items:
                tr_val = by_id.get(bid, "").strip()
                if not tr_val:
                    continue
                if has_tags:
                    safe_h = _sanitize_html_fragment(tr_val)
                    if "\n" in safe_h and "<br" not in safe_h.lower():
                        safe_h = safe_h.replace("\n", "<br>")
                    plain = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", safe_h, flags=re.I)))
                    out_map[bid] = (plain, safe_h)
                else:
                    out_map[bid] = (tr_val, html_lib.escape(tr_val, quote=False).replace("\n", "<br>"))

            if not out_map:
                raise RuntimeError(f"{p.name} : aucune traduction exploitable dans la réponse.")

            cool.pop(p.id, None)
            return out_map, p.name

        except RateLimitError as exc:
            last_err = _redact_secret(str(exc), p.api_key)
            prev_failed_name = p.name
            cool[p.id] = time.time() + 60.0
            continue
        except Exception as exc:
            last_err = _redact_secret(str(exc), p.api_key)
            prev_failed_name = p.name
            continue

    raise RateLimitError(f"Toutes les IA cloud sont indisponibles ou à leur limite ({last_err}).")
