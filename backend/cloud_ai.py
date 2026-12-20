from __future__ import annotations

import html as html_lib
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from .dpapi import protect_secret, unprotect_secret
from .html_safe import sanitize_html_fragment
from .paths import DATA_DIR as _ROOT_DATA_DIR
from .store import atomic_write_text

AI_CONFIG_PATH = _ROOT_DATA_DIR / "ai_config.json"
_CONFIG_LOCK = threading.Lock()
_RUNTIME_COOLDOWNS: Dict[str, float] = {}
_RUNTIME_ERRORS: Dict[str, str] = {}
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
    cooldown_until: float = 0.0
    last_error: Optional[str] = None


class AIConfig(BaseModel):
    providers: List[AIProviderConfig] = Field(default_factory=list)
    fallback_to_native: bool = False
    batch_size: int = 22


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
        "default_model": "openai/gpt-oss-120b",
        "is_free_tier": True,
        "env_var": "GROQ_API_KEY",
        "key_url": "https://console.groq.com/keys",
        "note": "Ultra rapide avec quota gratuit (GPT-OSS 120B).",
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
        "default_model": "openrouter/free",
        "is_free_tier": True,
        "env_var": "OPENROUTER_API_KEY",
        "key_url": "https://openrouter.ai/keys",
        "note": "Routeur automatique vers les meilleurs modèles gratuits disponibles.",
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
        "default_model": "gpt-6-luna",
        "is_free_tier": False,
        "env_var": "OPENAI_API_KEY",
        "key_url": "https://platform.openai.com/api-keys",
        "note": "Rapide, économique et très fidèle (clé payante OpenAI).",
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


def validate_cloud_base_url(raw_url: str, preset: str, provider_name: str = "IA") -> str:
    """Require HTTPS for cloud providers; allow cleartext HTTP only for loopback custom servers."""
    url = (raw_url or "").strip()
    if not url:
        preset_meta = _PRESET_MAP.get(preset, {})
        url = str(preset_meta.get("base_url", "")).strip()
    if not url:
        raise RuntimeError(f"URL manquante pour {provider_name}.")
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if parsed.username or parsed.password:
        raise RuntimeError(f"URL invalide pour {provider_name} (identifiants interdits).")
    if scheme == "http" and preset == "custom" and host in ("127.0.0.1", "localhost", "::1"):
        return url.rstrip("/")
    if scheme != "https":
        raise RuntimeError(f"Le protocole https:// est obligatoire pour {provider_name}.")
    if not host:
        raise RuntimeError(f"Hôte invalide pour {provider_name}.")
    return url.rstrip("/")


def _migrate_model_name(preset: str, model: str) -> Tuple[str, bool]:
    m = (model or "").strip()
    if preset == "gemini" and (m in _DEPRECATED_GEMINI_MODELS or m.startswith("gemini-2.5-flash-preview")):
        return "gemini-3.5-flash-lite", True
    if preset == "groq" and m == "llama-3.3-70b-versatile":
        return "openai/gpt-oss-120b", True
    if preset == "openrouter" and m == "meta-llama/llama-3.3-70b-instruct:free":
        return "openrouter/free", True
    if preset == "openai" and m in ("gpt-4o-mini", "gpt-4o-mini-2024-07-18"):
        return "gpt-6-luna", True
    return m, False


def load_ai_config() -> AIConfig:
    with _CONFIG_LOCK:
        if AI_CONFIG_PATH.exists():
            try:
                cfg = AIConfig.model_validate_json(AI_CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                # Preserve corrupt file as backup instead of silently wiping user keys!
                backup = AI_CONFIG_PATH.with_suffix(f".corrupt-{int(time.time())}.json")
                try:
                    backup.write_bytes(AI_CONFIG_PATH.read_bytes())
                except OSError:
                    pass
                cfg = AIConfig()
        else:
            cfg = AIConfig()

        needs_resave = False
        for p in cfg.providers:
            if p.api_key and not p.api_key.startswith("dpapi:"):
                needs_resave = True  # Upgrade legacy plaintext key to DPAPI
            p.api_key = unprotect_secret(p.api_key)
            new_model, changed = _migrate_model_name(p.preset, p.model)
            if changed:
                p.model = new_model
                _RUNTIME_ERRORS.pop(p.id, None)
                needs_resave = True
            p.cooldown_until = _RUNTIME_COOLDOWNS.get(p.id, 0.0)
            p.last_error = _RUNTIME_ERRORS.get(p.id)

        if needs_resave:
            _write_config_locked(cfg)

        existing_presets = {p.preset for p in cfg.providers}
        for preset in AI_PRESETS:
            ev = preset.get("env_var")
            if ev and os.environ.get(ev) and preset["preset"] not in existing_presets:
                eid = f"env_{preset['preset']}"
                cfg.providers.append(
                    AIProviderConfig(
                        id=eid,
                        preset=preset["preset"],
                        name=f"{preset['name']} (env)",
                        base_url=preset["base_url"],
                        api_key=os.environ[ev].strip(),
                        model=preset["default_model"],
                        enabled=True,
                        is_free_tier=preset["is_free_tier"],
                        cooldown_until=_RUNTIME_COOLDOWNS.get(eid, 0.0),
                        last_error=_RUNTIME_ERRORS.get(eid),
                    )
                )
        return cfg


def _write_config_locked(cfg: AIConfig) -> None:
    persisted = cfg.model_copy(deep=True)
    persisted.providers = [p for p in persisted.providers if not p.id.startswith("env_")]
    for p in persisted.providers:
        p.api_key = protect_secret(p.api_key)
        p.cooldown_until = 0.0
        p.last_error = None
    atomic_write_text(AI_CONFIG_PATH, persisted.model_dump_json(indent=2))


def save_ai_config(cfg: AIConfig) -> AIConfig:
    with _CONFIG_LOCK:
        _write_config_locked(cfg)
    return load_ai_config()


def clear_provider_runtime_state(provider_id: str) -> None:
    _RUNTIME_COOLDOWNS.pop(provider_id, None)
    _RUNTIME_ERRORS.pop(provider_id, None)


def public_ai_config(cfg: Optional[AIConfig] = None) -> Dict[str, Any]:
    c = cfg or load_ai_config()
    now = time.time()
    return {
        "fallback_to_native": c.fallback_to_native,
        "batch_size": c.batch_size,
        "presets": AI_PRESETS,
        "providers": [
            {
                "id": p.id,
                "preset": p.preset,
                "name": p.name,
                "base_url": p.base_url,
                "model": p.model,
                "enabled": p.enabled,
                "is_free_tier": p.is_free_tier,
                "has_key": bool(p.api_key.strip()),
                "masked_key": mask_key(p.api_key),
                "from_env": p.id.startswith("env_"),
                "in_cooldown": _RUNTIME_COOLDOWNS.get(p.id, 0.0) > now,
                "cooldown_seconds": max(0, int(_RUNTIME_COOLDOWNS.get(p.id, 0.0) - now)),
                "last_error": _RUNTIME_ERRORS.get(p.id),
            }
            for p in c.providers
        ],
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


async def _call_gemini(client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = validate_cloud_base_url(p.base_url or "https://generativelanguage.googleapis.com/v1beta", "gemini", p.name)
    model = (p.model or "gemini-3.5-flash-lite").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._\-]{1,100}", model) or ".." in model:
        raise RuntimeError(f"Nom de modèle invalide pour {p.name}.")
    url = f"{base}/models/{model}:generateContent"
    headers = {"x-goog-api-key": p.api_key, "Content-Type": "application/json"}
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {"temperature": 0.1},
    }
    resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
    if resp.status_code == 404:
        m = re.search(r"use\s+models/([a-zA-Z0-9._\-]+)", resp.text)
        if m and m.group(1) != model:
            alt_url = f"{base}/models/{m.group(1)}:generateContent"
            resp = await client.post(alt_url, headers=headers, json=payload, timeout=timeout)
    if _is_rate_limit_response(resp.status_code, resp.text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:160], p.api_key)}")
    data = resp.json()
    cands = data.get("candidates") or []
    if not cands:
        raise RuntimeError(f"{p.name} : réponse vide.")
    parts = cands[0].get("content", {}).get("parts") or []
    return "".join(pt.get("text", "") for pt in parts).strip()


async def _call_openai_compat(client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = validate_cloud_base_url(p.base_url, p.preset, p.name)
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
    resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
    if _is_rate_limit_response(resp.status_code, resp.text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:160], p.api_key)}")
    data = resp.json()
    return (data["choices"][0]["message"]["content"] or "").strip()


async def _call_anthropic(client: httpx.AsyncClient, p: AIProviderConfig, system_prompt: str, user_text: str, timeout: float = 45.0) -> str:
    base = validate_cloud_base_url(p.base_url or "https://api.anthropic.com/v1", "anthropic", p.name)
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
    resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
    if _is_rate_limit_response(resp.status_code, resp.text):
        raise RateLimitError(f"Limite atteinte sur {p.name} (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise RuntimeError(f"{p.name} HTTP {resp.status_code} : {_redact_secret(resp.text[:160], p.api_key)}")
    data = resp.json()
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
    resp = await client.post(url, headers=headers, json=body, timeout=timeout)
    if _is_rate_limit_response(resp.status_code, resp.text):
        raise RateLimitError(f"Quota/limite DeepL atteint (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise RuntimeError(f"DeepL HTTP {resp.status_code} : {_redact_secret(resp.text[:160], p.api_key)}")
    data = resp.json()
    return [t["text"] for t in data.get("translations", [])]


async def test_provider(p: AIProviderConfig) -> Dict[str, Any]:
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
        clear_provider_runtime_state(p.id)
        return {"ok": True, "sample": out, "latency_ms": ms}
    except Exception as exc:
        err = _redact_secret(str(exc), p.api_key)
        _RUNTIME_ERRORS[p.id] = err
        return {"ok": False, "error": err}


async def translate_batch_with_failover(
    items: List[Tuple[str, str, bool]],
    source_lang: str,
    source_lang_label: str,
    tone_instr: str,
    on_switch: Optional[Callable[[str, str, str], None]] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> Tuple[Dict[str, Tuple[str, str]], str]:
    cfg = load_ai_config()
    now = time.time()
    candidates = [p for p in cfg.providers if p.enabled and p.api_key.strip()]
    if not candidates:
        raise RateLimitError("Aucune clé API IA configurée. Ajoutez au moins une clé (Gemini, Groq, DeepL, OpenRouter…) dans les paramètres.")

    ready = [p for p in candidates if _RUNTIME_COOLDOWNS.get(p.id, 0.0) <= now]
    cooling = [p for p in candidates if _RUNTIME_COOLDOWNS.get(p.id, 0.0) > now]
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
                    raw_list = await _call_deepl_batch(http_client, p, [src for _, src, _ in items], source_lang=source_lang, has_html=True)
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
                    clear_provider_runtime_state(p.id)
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

                clear_provider_runtime_state(p.id)
                return out_map, p.name

            except RateLimitError as exc:
                last_err = _redact_secret(str(exc), p.api_key)
                prev_failed_name = p.name
                _RUNTIME_COOLDOWNS[p.id] = time.time() + 60.0
                _RUNTIME_ERRORS[p.id] = last_err
            except Exception as exc:
                last_err = _redact_secret(str(exc), p.api_key)
                prev_failed_name = p.name
                _RUNTIME_ERRORS[p.id] = last_err
    finally:
        if owns_client:
            await http_client.aclose()

    raise RateLimitError(f"Toutes les IA cloud sont indisponibles ou à leur limite ({last_err}).")
