from __future__ import annotations

import atexit
import html as html_lib
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
RUNTIME_DIR = BASE_DIR / "data" / "runtime" / "llama"
LLM_DIR = BASE_DIR / "data" / "models" / "llm"
MODEL_FILENAME = "qwen2.5-3b-instruct-q4_k_m.gguf"
MODEL_PATH = LLM_DIR / MODEL_FILENAME
MODEL_URL = f"https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/{MODEL_FILENAME}"

LLAMA_SERVER_PORT = 8788
LLAMA_SERVER_URL = f"http://127.0.0.1:{LLAMA_SERVER_PORT}"

_PROC_LOCK = threading.Lock()
_SERVER_PROC: Optional[subprocess.Popen] = None


def _find_server_exe() -> Optional[Path]:
    if not RUNTIME_DIR.exists():
        return None
    for p in RUNTIME_DIR.rglob("llama-server.exe"):
        return p
    return None


def is_llm_runtime_installed() -> bool:
    return _find_server_exe() is not None


def is_llm_model_installed() -> bool:
    return MODEL_PATH.exists() and MODEL_PATH.stat().st_size > 100 * 1024 * 1024


def is_llm_ready() -> bool:
    return is_llm_runtime_installed() and is_llm_model_installed()


def llm_size_mb() -> float:
    total = 0
    for d in (RUNTIME_DIR, LLM_DIR):
        if d.exists():
            total += sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 1)


def stop_llm_server() -> None:
    global _SERVER_PROC
    with _PROC_LOCK:
        if _SERVER_PROC is not None:
            try:
                _SERVER_PROC.terminate()
                _SERVER_PROC.wait(timeout=5)
            except Exception:
                try:
                    _SERVER_PROC.kill()
                except Exception:
                    pass
            _SERVER_PROC = None


atexit.register(stop_llm_server)


def delete_llm() -> bool:
    stop_llm_server()
    removed = False
    for d in (LLM_DIR, RUNTIME_DIR):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
            removed = True
    return removed


async def _pick_llama_release_assets() -> Tuple[str, List[Tuple[str, str]]]:
    """Fetch latest ggml-org/llama.cpp Windows build assets (CUDA 12.4 for NVIDIA GPU, else CPU)."""
    has_nvidia = shutil.which("nvidia-smi") is not None
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        rs = await client.get("https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=6")
        rs.raise_for_status()
        releases = rs.json()

    for rel in releases:
        assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
        tag = rel.get("tag_name", "")
        if has_nvidia:
            cuda_main = next((k for k in assets if "win-cuda-12.4-x64.zip" in k and k.startswith("llama-")), None)
            cuda_rt = next((k for k in assets if "cudart-llama-bin-win-cuda-12.4-x64.zip" in k), None)
            if cuda_main and cuda_rt:
                return tag, [(cuda_main, assets[cuda_main]), (cuda_rt, assets[cuda_rt])]
        cpu_main = next((k for k in assets if "win-cpu-x64.zip" in k and k.startswith("llama-")), None)
        if cpu_main:
            return tag, [(cpu_main, assets[cpu_main])]

    raise RuntimeError("Impossible de trouver un binaire llama.cpp Windows compatible.")


async def download_llm_bundle(on_progress: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
    """Download embedded portable llama-server.exe (CUDA if NVIDIA GPU) + Qwen 2.5 3B Instruct Q4_K_M GGUF."""
    stop_llm_server()
    RUNTIME_DIR.parent.mkdir(parents=True, exist_ok=True)
    LLM_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Download runtime if missing
    if not is_llm_runtime_installed():
        tag, asset_list = await _pick_llama_release_assets()
        tmp_rt = RUNTIME_DIR.parent / ".llama_tmp"
        if tmp_rt.exists():
            shutil.rmtree(tmp_rt, ignore_errors=True)
        tmp_rt.mkdir(parents=True, exist_ok=True)

        async with httpx.AsyncClient(timeout=300.0, follow_redirects=True) as client:
            for fname, url in asset_list:
                zpath = tmp_rt / fname
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    total = int(resp.headers.get("content-length") or 0)
                    done = 0
                    with zpath.open("wb") as out:
                        async for chunk in resp.aiter_bytes(chunk_size=262144):
                            out.write(chunk)
                            done += len(chunk)
                            if on_progress:
                                on_progress(done, total, f"Téléchargement moteur IA ({fname})…")
                if on_progress:
                    on_progress(1, 1, f"Extraction de {fname}…")
                with zipfile.ZipFile(str(zpath), "r") as zf:
                    zf.extractall(str(RUNTIME_DIR))
                zpath.unlink(missing_ok=True)
        shutil.rmtree(tmp_rt, ignore_errors=True)

    # 2. Download Qwen 2.5 3B Instruct Q4_K_M GGUF if missing
    if not is_llm_model_installed():
        tmp_model = LLM_DIR / (MODEL_FILENAME + ".part")
        async with httpx.AsyncClient(timeout=600.0, follow_redirects=True) as client:
            async with client.stream("GET", MODEL_URL) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                with tmp_model.open("wb") as out:
                    async for chunk in resp.aiter_bytes(chunk_size=524288):
                        out.write(chunk)
                        done += len(chunk)
                        if on_progress:
                            on_progress(done, total, "Téléchargement Qwen 2.5 3B (Qualité max)…")
        tmp_model.replace(MODEL_PATH)

    return {"id": "qwen2.5-3b-instruct", "size_mb": llm_size_mb(), "gpu": shutil.which("nvidia-smi") is not None}


def ensure_llm_server_running(timeout_s: float = 45.0) -> str:
    """Ensure embedded llama-server.exe is running silently in the background and return its base URL."""
    global _SERVER_PROC
    if not is_llm_ready():
        raise RuntimeError(
            "Le moteur « Qualité max (Qwen 2.5 3B) » n'est pas encore installé. "
            "Ouvrez les paramètres et cliquez sur « Installer »."
        )

    # Quick health check (trust_env=False ensures no system proxy intercepts 127.0.0.1)
    try:
        with httpx.Client(trust_env=False, timeout=0.8) as hc:
            r = hc.get(f"{LLAMA_SERVER_URL}/health")
            if r.status_code == 200:
                return LLAMA_SERVER_URL
    except Exception:
        pass

    with _PROC_LOCK:
        if _SERVER_PROC is None or _SERVER_PROC.poll() is not None:
            exe = _find_server_exe()
            if not exe:
                raise RuntimeError("Exécutable llama-server.exe introuvable.")
            # Use -ngl 0 (CPU int8/Q4) + -np 1: starts in ~1.2s with ~13 tok/s and avoids
            # CUDA 12.4 stalls/VRAM deadlocks observed on 4 GB GPUs (e.g. GTX 1650).
            import os
            threads = str(max(2, min(8, (os.cpu_count() or 6) // 2)))
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            log_path = RUNTIME_DIR.parent / "llama_server.log"
            log_file = log_path.open("w", encoding="utf-8", errors="replace")
            cmd = [
                str(exe),
                "-m", str(MODEL_PATH),
                "--host", "127.0.0.1",
                "--port", str(LLAMA_SERVER_PORT),
                "-c", "2048",
                "-np", "1",
                "-ngl", "0",
                "--threads", threads,
            ]
            _SERVER_PROC = subprocess.Popen(
                cmd,
                cwd=str(exe.parent),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )

    # Wait until /health returns 200 (usually ~1.2s on CPU!)
    deadline = time.monotonic() + timeout_s
    with httpx.Client(trust_env=False, timeout=1.0) as hc:
        while time.monotonic() < deadline:
            try:
                r = hc.get(f"{LLAMA_SERVER_URL}/health")
                if r.status_code == 200:
                    return LLAMA_SERVER_URL
            except Exception:
                pass
            if _SERVER_PROC is not None and _SERVER_PROC.poll() is not None:
                raise RuntimeError("Le moteur Qwen 2.5 3B s'est arrêté de façon inattendue au démarrage.")
            time.sleep(0.35)

    raise RuntimeError("Délai dépassé lors du démarrage du moteur Qwen 2.5 3B.")


def _clean_output(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        s = s[1:-1].strip()
    return s.strip()


async def translate_with_native_llm(
    source_input: str,
    has_tags: bool,
    source_lang_label: str,
    tone_instr: str,
    page_context: str = "",
) -> Tuple[str, str]:
    """Translate using the embedded Qwen 2.5 3B Instruct GGUF server."""
    import asyncio

    base_url = await asyncio.to_thread(ensure_llm_server_running)

    tag_rule = (
        "Conserve EXACTEMENT les balises HTML (<b>, <i>, <u>, <span style=...>, <br>) autour des mots français équivalents, et traduis aussi le texte à l'intérieur des balises."
        if has_tags
        else "Conserve exactement les sauts de ligne, puces, chiffres, marques, sigles et unités."
    )

    system_prompt = (
        f"Tu es un traducteur professionnel expert vers le français. Traduis uniquement le texte fourni par l'utilisateur depuis {source_lang_label} vers un français naturel, exact et concis (même longueur approximative). "
        f"{tone_instr} "
        f"{tag_rule} "
        "Ne rajoute aucun contexte, aucune phrase supplémentaire, aucun commentaire ni explication. Réponds uniquement par la traduction française exacte."
    )

    payload = {
        "model": "qwen2.5-3b-instruct",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": source_input},
        ],
        "temperature": 0.1,
        "max_tokens": max(64, min(2048, len(source_input) * 3 + 64)),
    }

    async with httpx.AsyncClient(trust_env=False, timeout=120.0) as client:
        resp = await client.post(f"{base_url}/v1/chat/completions", json=payload)
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]

    cleaned = _clean_output(raw)
    # Anti-spillover guards for small 3B local models on short headings/table labels:
    if "|" in cleaned and "|" not in source_input:
        cleaned = cleaned.split("|", 1)[0].strip()
    if "\n" in cleaned and "\n" not in source_input and "<br" not in source_input.lower():
        if len(source_input.strip()) <= 40:
            cleaned = cleaned.split("\n", 1)[0].strip()
        else:
            cleaned = " ".join(part.strip() for part in cleaned.splitlines() if part.strip())
    if has_tags:
        cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
        if "\n" in cleaned and "<br" not in cleaned.lower():
            cleaned = cleaned.replace("\n", "<br>")
        plain = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
        plain = re.sub(r"<[^>]+>", "", plain)
        return html_lib.unescape(plain).rstrip("\n"), cleaned
    return cleaned, html_lib.escape(cleaned, quote=False).replace("\n", "<br>")
