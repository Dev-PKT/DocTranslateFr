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

from .html_safe import sanitize_html_fragment

MAX_UPSTREAM_BYTES = 2 * 1024 * 1024  # 2 MB cap on upstream AI API responses
_MODEL_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._\-/:]{0,120}$")
_GEMINI_MODEL_RE = re.compile(r"^[a-zA-Z0-9._\-]{1,100}$")
_DEPRECATED_GEMINI_MODELS = frozenset(
    {
        "",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "gemini-2.0-flash-001",
        "gemini-2.0-flash-lite",
        "gemini-2.0-flash-lite-001",
        "gemini-1.5-flash",
    }
)


class AIProviderConfig(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    preset: str = "custom"
    name: str
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    enabled: bool = True
    is_free_tier: bool = True


# Active 2026/2027 ready-to-use presets (no hardcoded keys — users store their own in browser localStorage)
AI_PRESETS: List[Dict[str, Any]] = [
    {
        "preset": "gemini",
        "name": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-3.5-flash-lite",
        "is_free_tier": True,
        "key_url": "https://aistudio.google.com/apikey",
        "note": "Quota gratuit généreux, excellente qualité FR et balises HTML.",
    },
    {
        "preset": "groq",
        "name": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "openai/gpt-oss-120b",
        "is_free_tier": True,
        "key_url": "https://console.groq.com/keys",
        "note": "Ultra rapide avec quota gratuit (GPT-OSS 120B).",
    },
    {
        "preset": "deepl",
        "name": "DeepL API",
        "base_url": "https://api-free.deepl.com/v2",
        "default_model": "deepl",
        "is_free_tier": True,
        "key_url": "https://www.deepl.com/pro-api",
        "note": "500 000 caractères/mois gratuits. Détecte auto Free (:fx) / Pro.",
    },
    {
        "preset": "openrouter",
        "name": "OpenRouter (modèles gratuits)",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openrouter/free",
        "is_free_tier": True,
        "key_url": "https://openrouter.ai/keys",
        "note": "Routeur automatique vers les meilleurs modèles gratuits disponibles.",
    },
    {
        "preset": "mistral",
        "name": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "mistral-small-latest",
        "is_free_tier": True,
        "key_url": "https://console.mistral.ai/api-keys/",
        "note": "Excellent français natif, palier gratuit disponible.",
    },
    {
        "preset": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-6-luna",
        "is_free_tier": False,
        "key_url": "https://platform.openai.com/api-keys",
        "note": "Rapide, économique et très fidèle (clé payante OpenAI).",
    },
    {
        "preset": "anthropic",
        "name": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-haiku-4-5-20251001",
        "is_free_tier": False,
        "key_url": "https://console.anthropic.com/settings/keys",
        "note": "Très bon français et respect strict des balises (clé payante).",
    },
    {
        "preset": "custom",
        "name": "IA personnalisée (OpenAI-compatible)",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "is_free_tier": False,
        "key_url": "",
        "note": "Compatible DeepSeek, Together, Cerebras, Fireworks, xAI, Perplexity, etc.",
    },
]

_PRESET_MAP = {p["preset"]: p for p in AI_PRESETS}


class RateLimitError(RuntimeError):
    """Raised when a provider hits HTTP 429 / quota / temporary outage -> triggers immediate failover."""


def _redact_secret(text: str, secret: str) -> str:
    if not text:
        return ""
    s = (secret or "").strip()
    if s and len(s) >= 4:
        return text.replace(s, "••••")
    return text


def _is_public_global_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_global
    return ip.is_global


async def _validate_public_https_url(raw_url: str, provider_name: str = "IA") -> str:
    """Validate that a user-supplied URL is strict public HTTPS on port 443 (SSRF guard)."""
    url = (raw_url or "").strip()
    if not url:
        raise RuntimeError(f"URL manquante pour {provider_name}.")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise RuntimeError(f"URL invalide pour {provider_name} : le protocole https:// est obligatoire.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RuntimeError(f"URL invalide pour {provider_name} : paramètres ou identifiants interdits.")
    if parsed.port not in (None, 443):
        raise RuntimeError(f"Port non autorisé pour {provider_name} : seul le port 443 est accepté.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise RuntimeError(f"Hôte interdit pour {provider_name} (adresse locale non autorisée).")

    try:
        ipaddress.ip_address(host)
        if not _is_public_global_ip(host):
            raise RuntimeError(f"Hôte interdit pour {provider_name} (adresse IP privée/réservée).")
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise RuntimeError(f"Nom de domaine introuvable pour {provider_name} : {host}") from exc
        if not infos:
            raise RuntimeError(f"Impossible de résoudre l'hôte pour {provider_name} : {host}")
        for info in infos:
            if not _is_public_global_ip(info[4][0]):
                raise RuntimeError(f"Hôte interdit pour {provider_name} (résolution vers IP non publique).")
    return url.rstrip("/")


async def _post_json_limited(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Dict[str, Any],
    timeout: float,
    provider_name: str,
) -> Tuple[int, str]:
    """Perform POST with streaming byte cap to prevent OOM on malicious upstream responses."""
    async with client.stream("POST", url, headers=headers, json=json_body, timeout=timeout) as resp:
        chunks: List[bytes] = []
        total = 0
        async for chunk in resp.aiter_bytes():
            total += len(chunk)
            if total > MAX_UPSTREAM_BYTES:
                raise RuntimeError(f"{provider_name} : réponse trop volumineuse (> 2 Mo).")
            chunks.append(chunk)
        body_text = b"".join(chunks).decode("utf-8", errors="replace")
        return resp.status_code, body_text


def normalize_provider_config(p: AIProviderConfig) -> AIProviderConfig:
    """Apply preset defaults and auto-migrate known shut-down model names in memory."""
    preset_meta = _PRESET_MAP.get(p.preset, {})
    model = (p.model or "").strip() or str(preset_meta.get("default_model", ""))
    if p.preset == "gemini" and (model in _DEPRECATED_GEMINI_MODELS or model.startswith("gemini-2.5-flash-preview")):
        model = "gemini-3.5-flash-lite"
    elif p.preset == "groq" and model == "llama-3.3-70b-versatile":
        model = "openai/gpt-oss-120b"
    elif p.preset == "openrouter" and model == "meta-llama/llama-3.3-70b-instruct:free":
        model = "openrouter/free"
    elif p.preset == "openai" and model in ("gpt-4o-mini", "gpt-4o-mini-2024-07-18"):
        model = "gpt-6-luna"
    base_url = (p.base_url or "").strip() or str(preset_meta.get("base_url", ""))
    return p.model_copy(
        update={
            "name": (p.name or "").strip()[:80] or preset_meta.get("name", p.preset.upper()),
            "base_url": base_url,
            "api_key": (p.api_key or "").strip(),
            "model": model,
        }
    )


def public_ai_config() -> Dict[str, Any]:
    """Stateless web config: presets only — user keys live exclusively in browser localStorage."""
    return {
        "storage": "local",
        "fallback_to_native": False,
        "batch_size": 22,
        "presets": AI_PRESETS,
        "providers": [],
    }


def _is_rate_limit_response(status: int, body_text: str) -> bool:
    if status in (429, 402, 456, 503, 529):
        return True
    if status in (403, 500):
        low = (body_text or "").lower()
        return any(k in low for k in ("resource_exhausted", "insufficient_quota", "rate limit", "too many requests"))
    return False


def _extract_json_array(raw: str) -> Optional[List[Dict[str, Any]]]:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return parsed["items"]
    except Exception:
        pass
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
        "2. Traduis CHAQUE valeur \"t\" dans un français naturel, idiomatique et adapté au domaine du document.\n"
        "3. NE TRADUIS JAMAIS les noms de marques/sites, les URLs, les emails ni les codes/numéros.\n"
        "4. Conserve EXACTEMENT les balises HTML internes (<b>, <i>, <u>, <span style=...>, <br>) autour des mots français équivalents, ainsi que les majuscules si l'original est TOUT EN MAJUSCULES.\n"
        "5. Garde une longueur proche de l'original pour respecter la mise en page du document.\n"
        "6. Réponds UNIQUEMENT avec un tableau JSON valide de même taille : [{\"id\": \"...\", \"t\": \"...\"}], sans aucun texte ni explication autour."
    )


async def _call_gemini(
    client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0
) -> str:
    base = await _validate_public_https_url(p.base_url or "https://generativelanguage.googleapis.com/v1beta", p.name)
    model = (p.model or "gemini-3.5-flash-lite").strip()
    if not _GEMINI_MODEL_RE.fullmatch(model) or ".." in model:
        raise RuntimeError(f"Nom de modèle invalide pour {p.name}.")
    url = f"{base}/models/{model}:generateContent"
    headers = {"x-goog-api-key": p.api_key, "Content-Type": "application/json"}
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.1},
    }
    status, text = await _post_json_limited(
        client, url, headers=headers, json_body=payload, timeout=timeout, provider_name=p.name
    )
    if status == 404:
        m = re.search(r"use\s+models/([a-zA-Z0-9._\-]+)", text)
        if m and m.group(1) != model and _GEMINI_MODEL_RE.fullmatch(m.group(1)):
            alt_url = f"{base}/models/{m.group(1)}:generateContent"
            status, text = await _post_json_limited(
                client, alt_url, headers=headers, json_body=payload, timeout=timeout, provider_name=p.name
            )
    if _is_rate_limit_response(status, text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {status})")
    if status >= 400:
        raise RuntimeError(f"{p.name} HTTP {status} : {_redact_secret(text[:160], p.api_key)}")
    data = json.loads(text)
    cands = data.get("candidates") or []
    if not cands:
        raise RuntimeError(f"{p.name} : réponse vide.")
    parts = cands[0].get("content", {}).get("parts") or []
    return "".join(pt.get("text", "") for pt in parts).strip()


async def _call_openai_compat(
    client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0
) -> str:
    base = await _validate_public_https_url(p.base_url or "", p.name)
    if not _MODEL_SLUG_RE.fullmatch((p.model or "").strip()) or ".." in (p.model or ""):
        raise RuntimeError(f"Nom de modèle invalide pour {p.name}.")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {p.api_key}", "Content-Type": "application/json"}
    if p.preset == "openrouter":
        headers["X-Title"] = "DocTranslateFR"
    payload = {
        "model": p.model.strip(),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.1,
    }
    status, text = await _post_json_limited(
        client, url, headers=headers, json_body=payload, timeout=timeout, provider_name=p.name
    )
    if _is_rate_limit_response(status, text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {status})")
    if status >= 400:
        raise RuntimeError(f"{p.name} HTTP {status} : {_redact_secret(text[:160], p.api_key)}")
    data = json.loads(text)
    return (data["choices"][0]["message"]["content"] or "").strip()


async def _call_anthropic(
    client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0
) -> str:
    base = await _validate_public_https_url(p.base_url or "https://api.anthropic.com/v1", p.name)
    url = f"{base}/messages"
    headers = {
        "x-api-key": p.api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": (p.model or "claude-haiku-4-5-20251001").strip(),
        "max_tokens": 4096,
        "temperature": 0.1,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_text}],
    }
    status, text = await _post_json_limited(
        client, url, headers=headers, json_body=payload, timeout=timeout, provider_name=p.name
    )
    if _is_rate_limit_response(status, text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {status})")
    if status >= 400:
        raise RuntimeError(f"{p.name} HTTP {status} : {_redact_secret(text[:160], p.api_key)}")
    data = json.loads(text)
    content = data.get("content") or []
    return "".join(c.get("text", "") for c in content if c.get("type") == "text").strip()


async def _call_deepl_batch(
    client: httpx.AsyncClient,
    p: AIProviderConfig,
    texts: List[str],
    source_lang: str = "auto",
    has_html: bool = True,
    timeout: float = 45.0,
) -> List[str]:
    is_free = p.api_key.strip().endswith(":fx") or "api-free.deepl.com" in (p.base_url or "")
    url = "https://api-free.deepl.com/v2/translate" if is_free else "https://api.deepl.com/v2/translate"
    headers = {"Authorization": f"DeepL-Auth-Key {p.api_key.strip()}"}
    body: Dict[str, Any] = {"text": texts, "target_lang": "FR"}
    if source_lang and source_lang != "auto":
        sl = source_lang.upper()
        body["source_lang"] = "ZH" if sl == "ZT" else sl
    if has_html:
        body["tag_handling"] = "html"
    status, text = await _post_json_limited(
        client, url, headers=headers, json_body=body, timeout=timeout, provider_name="DeepL"
    )
    if _is_rate_limit_response(status, text):
        raise RateLimitError(f"Quota/limite DeepL atteint (HTTP {status})")
    if status >= 400:
        raise RuntimeError(f"DeepL HTTP {status} : {_redact_secret(text[:160], p.api_key)}")
    data = json.loads(text)
    return [t["text"] for t in data.get("translations", [])]


async def test_provider(p: AIProviderConfig) -> Dict[str, Any]:
    """Quick stateless live ping translating 'Hello world' -> French."""
    p = normalize_provider_config(p)
    if not p.api_key:
        return {"ok": False, "error": "Clé API vide."}
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            if p.preset == "deepl":
                res = await _call_deepl_batch(client, p, ["Hello world"], source_lang="en", has_html=False, timeout=12.0)
                out = res[0] if res else ""
            elif p.preset == "gemini":
                out = await _call_gemini(client, p, "Translate to French only.", "Hello world", timeout=12.0)
            elif p.preset == "anthropic":
                out = await _call_anthropic(client, p, "Translate to French only.", "Hello world", timeout=12.0)
            else:
                out = await _call_openai_compat(client, p, "Translate to French only.", "Hello world", timeout=12.0)
        ms = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "sample": out, "latency_ms": ms}
    except Exception as exc:
        return {"ok": False, "error": _redact_secret(str(exc), p.api_key)}


async def translate_batch_with_failover(
    items: List[Tuple[str, str, bool]],  # (id, source_input, has_tags)
    source_lang: str,
    source_lang_label: str,
    tone_instr: str,
    providers: Optional[List[AIProviderConfig]] = None,
    cooldowns: Optional[Dict[str, float]] = None,
    on_switch: Optional[Callable[[str, str, str], None]] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> Tuple[Dict[str, Tuple[str, str]], str]:
    """Translate a batch of items using request-supplied AI providers (stateless, never saved on server)."""
    now = time.time()
    cool = cooldowns if cooldowns is not None else {}
    raw_list_cfg = [normalize_provider_config(p) for p in (providers or [])]
    candidates = [p for p in raw_list_cfg if p.enabled and p.api_key]
    if not candidates:
        raise RateLimitError("Aucune clé API IA configurée. Ajoutez au moins une clé (Gemini, Groq, DeepL, OpenRouter…) dans votre navigateur.")

    ready = [p for p in candidates if cool.get(p.id, 0.0) <= now]
    cooling = [p for p in candidates if cool.get(p.id, 0.0) > now]
    ordered = ready + cooling

    sys_prompt = _build_batch_system_prompt(source_lang_label, tone_instr)
    payload_str = json.dumps([{"id": bid, "t": src} for bid, src, _ in items], ensure_ascii=False)
    last_err = ""
    prev_failed_name: Optional[str] = None

    owns_client = client is None
    http_client = client or httpx.AsyncClient(follow_redirects=False)
    try:
        for p in ordered:
            if prev_failed_name and on_switch:
                on_switch(prev_failed_name, p.name, last_err)
            try:
                if p.preset == "deepl":
                    raw_list = await _call_deepl_batch(
                        http_client, p, [src for _, src, _ in items], source_lang=source_lang, has_html=True
                    )
                    if len(raw_list) != len(items):
                        raise RuntimeError("DeepL a retourné un nombre de segments inattendu.")
                    out_map: Dict[str, Tuple[str, str]] = {}
                    for (bid, _, has_tags), tr_raw in zip(items, raw_list):
                        if has_tags:
                            safe_h = sanitize_html_fragment(tr_raw)
                            plain = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", safe_h, flags=re.I)))
                            out_map[bid] = (plain, safe_h)
                        else:
                            out_map[bid] = (tr_raw, html_lib.escape(tr_raw, quote=True).replace("\n", "<br>"))
                    cool.pop(p.id, None)
                    return out_map, p.name

                if p.preset == "gemini":
                    raw = await _call_gemini(http_client, p, sys_prompt, payload_str)
                elif p.preset == "anthropic":
                    raw = await _call_anthropic(http_client, p, sys_prompt, payload_str)
                else:
                    raw = await _call_openai_compat(http_client, p, sys_prompt, payload_str)

                arr = _extract_json_array(raw)
                if not arr:
                    raise RuntimeError(f"{p.name} : format JSON invalide.")

                by_id = {
                    str(obj.get("id")): str(obj.get("t") or "")
                    for obj in arr
                    if isinstance(obj, dict) and obj.get("id") is not None
                }
                out_map = {}
                for bid, _, has_tags in items:
                    tr_val = by_id.get(bid, "").strip()
                    if not tr_val:
                        continue
                    if has_tags:
                        safe_h = sanitize_html_fragment(tr_val)
                        if "\n" in safe_h and "<br" not in safe_h.lower():
                            safe_h = safe_h.replace("\n", "<br>")
                        plain = html_lib.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", safe_h, flags=re.I)))
                        out_map[bid] = (plain, safe_h)
                    else:
                        out_map[bid] = (tr_val, html_lib.escape(tr_val, quote=True).replace("\n", "<br>"))

                if not out_map:
                    raise RuntimeError(f"{p.name} : aucune traduction exploitable dans la réponse.")

                cool.pop(p.id, None)
                return out_map, p.name

            except RateLimitError as exc:
                last_err = _redact_secret(str(exc), p.api_key)
                prev_failed_name = p.name
                cool[p.id] = time.time() + 60.0
            except Exception as exc:
                last_err = _redact_secret(str(exc), p.api_key)
                prev_failed_name = p.name
    finally:
        if owns_client:
            await http_client.aclose()

    raise RateLimitError(f"Toutes les IA cloud sont indisponibles ou à leur limite ({last_err}).")
