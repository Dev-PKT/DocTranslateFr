from __future__ import annotations

import asyncio
import html as html_lib
import json
import logging
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cloud_ai import (
    AIProviderConfig,
    RateLimitError,
    clear_provider_runtime_state,
    load_ai_config,
    public_ai_config,
    save_ai_config,
    test_provider,
    translate_batch_with_failover,
    validate_cloud_base_url,
)
from .docx_engine import export_docx, export_docx_to_pdf, parse_docx
from .font_utils import get_available_system_fonts
from .html_safe import sanitize_filename, sanitize_font_name, sanitize_html_fragment
from .models import (
    AddAIProviderRequest,
    BulkKeepOriginalRequest,
    BulkMoveRequest,
    ProjectMeta,
    ProjectModel,
    ReorderAIProvidersRequest,
    SaveAIConfigOptionsRequest,
    TextBox,
    TranslateRequest,
    UpdateAIProviderRequest,
    UpdateBoxRequest,
)
from .native_mt import (
    delete_pack,
    download_and_install_pack,
    is_native_engine_available,
    list_catalog_for_french,
    list_installed_models,
    list_supported_fr_languages,
)
from .native_nllb import delete_nllb, download_nllb, is_nllb_installed, nllb_size_mb
from .native_opus_big import delete_opus_big, download_opus_big, is_opus_big_installed, opus_big_size_mb
from .pdf_engine import export_pdf, parse_pdf
from .store import ProjectStore
from .translator import (
    LANG_NAMES,
    TONE_INSTRUCTIONS,
    _prepare_tagged_source,
    probe_local_engines,
    should_skip_translation,
    strip_html,
    translate_text_box,
)

from .paths import STATIC_DIR

logger = logging.getLogger("doctranslatefr.api")
MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB on desktop
_RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"})
_AUTH_COOKIE = "dtfr_desktop_auth"
_DESKTOP_AUTH_TOKEN: Optional[str] = None


def set_desktop_auth_token(token: Optional[str]) -> None:
    """Called by desktop_app.py to lock localhost API access exclusively to the WebView2 window."""
    global _DESKTOP_AUTH_TOKEN
    _DESKTOP_AUTH_TOKEN = token


app = FastAPI(title="DocTranslateFR", version="1.1.0")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

store = ProjectStore()


@app.middleware("http")
async def desktop_security_middleware(request: Request, call_next):
    path = request.url.path
    token = _DESKTOP_AUTH_TOKEN
    if token:
        # Initial launch URL from desktop_app.py exchanges ?auth=<token> into HttpOnly SameSite=Strict cookie
        if path == "/" and request.query_params.get("auth"):
            cand = request.query_params.get("auth", "")
            if secrets.compare_digest(cand, token):
                resp = RedirectResponse(url="/", status_code=303)
                resp.set_cookie(
                    key=_AUTH_COOKIE,
                    value=token,
                    httponly=True,
                    samesite="strict",
                    path="/",
                )
                return resp
            return JSONResponse(status_code=403, content={"detail": "Accès refusé."})

        if path.startswith("/api/") and path != "/api/health":
            cookie_val = request.cookies.get(_AUTH_COOKIE, "")
            header_val = request.headers.get("x-dtfr-token", "")
            ok = (cookie_val and secrets.compare_digest(cookie_val, token)) or (
                header_val and secrets.compare_digest(header_val, token)
            )
            if not ok:
                return JSONResponse(status_code=403, content={"detail": "Authentification locale requise."})

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    return response


def _find_box(project: ProjectModel, box_id: str) -> Optional[TextBox]:
    for page in project.pages:
        for box in page.boxes:
            if box.id == box_id:
                return box
    return None


def _orig_file_path(project: ProjectModel) -> Path:
    pdir = store.project_dir(project.id)
    ext = ".pdf" if project.file_type == "pdf" else ".docx"
    return pdir / f"original{ext}"


# ---- System & Engines ----

@app.get("/api/health")
async def health():
    return {"status": "ok", "app": "DocTranslateFR", "mode": "desktop"}


@app.get("/api/engines")
async def list_engines():
    return await probe_local_engines()


# ---- Cloud AI API Key Manager (Auto-Failover Chain) ----

@app.get("/api/ai/config")
async def get_ai_config():
    return public_ai_config()


@app.post("/api/ai/providers")
async def add_ai_provider(req: AddAIProviderRequest):
    if not req.api_key.strip():
        raise HTTPException(status_code=400, detail="La clé API ne peut pas être vide.")
    try:
        clean_url = validate_cloud_base_url(req.base_url, req.preset, req.name or req.preset)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    cfg = load_ai_config()
    item = AIProviderConfig(
        preset=req.preset,
        name=req.name.strip() or req.preset.upper(),
        base_url=clean_url,
        api_key=req.api_key.strip(),
        model=req.model.strip(),
        enabled=req.enabled,
        is_free_tier=req.is_free_tier,
    )
    cfg.providers.append(item)
    saved = save_ai_config(cfg)
    return public_ai_config(saved)


@app.patch("/api/ai/providers/{provider_id}")
async def update_ai_provider(provider_id: str, req: UpdateAIProviderRequest):
    if provider_id.startswith("env_"):
        raise HTTPException(status_code=400, detail="Cette clé vient d'une variable d'environnement Windows.")
    cfg = load_ai_config()
    target = next((p for p in cfg.providers if p.id == provider_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Fournisseur IA introuvable.")
    data = req.model_dump(exclude_unset=True)
    # Prevent key exfiltration: if base_url host changes without a brand-new api_key, clear stored key
    if "base_url" in data and data["base_url"] is not None:
        new_url = str(data["base_url"]).strip()
        try:
            new_url = validate_cloud_base_url(new_url, target.preset, target.name)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        old_host = (urlparse(target.base_url).hostname or "").lower()
        new_host = (urlparse(new_url).hostname or "").lower()
        if new_host != old_host and not (data.get("api_key") or "").strip():
            target.api_key = ""
        data["base_url"] = new_url
    for k, v in data.items():
        if v is not None:
            if k == "api_key" and not str(v).strip():
                continue
            setattr(target, k, v.strip() if isinstance(v, str) else v)
    clear_provider_runtime_state(target.id)
    saved = save_ai_config(cfg)
    return public_ai_config(saved)


@app.delete("/api/ai/providers/{provider_id}")
async def delete_ai_provider(provider_id: str):
    if provider_id.startswith("env_"):
        raise HTTPException(status_code=400, detail="Cette clé vient d'une variable d'environnement Windows.")
    cfg = load_ai_config()
    before = len(cfg.providers)
    cfg.providers = [p for p in cfg.providers if p.id != provider_id]
    if len(cfg.providers) == before:
        raise HTTPException(status_code=404, detail="Fournisseur IA introuvable.")
    clear_provider_runtime_state(provider_id)
    saved = save_ai_config(cfg)
    return public_ai_config(saved)


@app.post("/api/ai/providers/reorder")
async def reorder_ai_providers(req: ReorderAIProvidersRequest):
    cfg = load_ai_config()
    persisted = [p for p in cfg.providers if not p.id.startswith("env_")]
    by_id = {p.id: p for p in persisted}
    ordered = [by_id[i] for i in req.ordered_ids if i in by_id]
    remaining = [p for p in persisted if p.id not in req.ordered_ids]
    cfg.providers = ordered + remaining
    saved = save_ai_config(cfg)
    return public_ai_config(saved)


@app.post("/api/ai/providers/{provider_id}/test")
async def test_ai_provider(provider_id: str):
    cfg = load_ai_config()
    target = next((p for p in cfg.providers if p.id == provider_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Fournisseur IA introuvable.")
    return await test_provider(target)


@app.patch("/api/ai/options")
async def update_ai_options(req: SaveAIConfigOptionsRequest):
    cfg = load_ai_config()
    if req.fallback_to_native is not None:
        cfg.fallback_to_native = req.fallback_to_native
    if req.batch_size is not None:
        cfg.batch_size = max(5, min(35, req.batch_size))
    saved = save_ai_config(cfg)
    return public_ai_config(saved)


@app.get("/api/native/tiers")
async def get_native_tiers():
    fast_installed = list_installed_models()
    return {
        "fast": {
            "id": "fast",
            "label": "Rapide",
            "engine": "Argos / CTranslate2",
            "installed": len(fast_installed) > 0,
            "size_mb": round(sum(m["size_mb"] for m in fast_installed), 1),
            "approx_size": "~80 Mo / langue",
        },
        "balanced": {
            "id": "balanced",
            "label": "Équilibré",
            "engine": "NLLB-200 (200 langues)",
            "installed": is_nllb_installed(),
            "size_mb": nllb_size_mb(),
            "approx_size": "~620 Mo (unique)",
        },
        "quality": {
            "id": "quality",
            "label": "Qualité max",
            "engine": "OPUS-MT Big EN→FR (+ NLLB)",
            "installed": is_opus_big_installed(),
            "size_mb": opus_big_size_mb(),
            "approx_size": "~223 Mo (rapide !)",
        },
    }


@app.post("/api/native/tiers/install/{tier}")
async def install_native_tier(tier: str):
    if tier not in ("balanced", "quality"):
        raise HTTPException(status_code=400, detail="Palier invalide (balanced ou quality).")

    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def on_progress(done: int, total: int, message: str):
        loop.call_soon_threadsafe(
            queue.put_nowait,
            {"type": "progress", "done": done, "total": total, "message": message},
        )

    async def worker():
        try:
            if tier == "balanced":
                info = await download_nllb(on_progress=on_progress)
            else:
                info = await download_opus_big(on_progress=on_progress)
            await queue.put({"type": "done", "tier": tier, "info": info})
        except Exception as exc:
            await queue.put({"type": "error", "message": str(exc)})
        finally:
            await queue.put(None)

    async def event_stream():
        task = asyncio.create_task(worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.delete("/api/native/tiers/{tier}")
async def remove_native_tier(tier: str):
    if tier == "balanced":
        ok = delete_nllb()
    elif tier == "quality":
        ok = delete_opus_big()
    else:
        raise HTTPException(status_code=400, detail="Palier invalide.")
    if not ok:
        raise HTTPException(status_code=404, detail="Modèle non installé.")
    return {"deleted": True}


@app.get("/api/native/models")
async def get_native_models(refresh: bool = False):
    installed = list_installed_models()
    languages = list_supported_fr_languages()
    catalog: List[dict] = []
    catalog_error: Optional[str] = None
    try:
        catalog = await list_catalog_for_french(force_refresh=refresh)
    except Exception as exc:
        catalog_error = str(exc)
    return {
        "available": is_native_engine_available(),
        "installed": installed,
        "languages": languages,
        "catalog": catalog,
        "catalog_error": catalog_error,
    }


@app.post("/api/native/models/install/{from_code}/{to_code}")
async def install_native_model(from_code: str, to_code: str):
    """Download and install an official Argos .argosmodel pack with SSE progress."""
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def on_progress(done: int, total: int, phase: str):
        loop.call_soon_threadsafe(queue.put_nowait, {"type": "progress", "done": done, "total": total, "phase": phase})

    async def worker():
        try:
            # Auto-install en->fr first if user installs a pivot pack like ja->en
            if to_code.lower() == "en" and not any(m["id"] == "en->fr" for m in list_installed_models()):
                await queue.put({"type": "status", "message": "Installation préalable du pack relais Anglais → Français…"})
                await download_and_install_pack("en", "fr", on_progress=on_progress)
            await queue.put({"type": "status", "message": f"Téléchargement de {from_code.upper()} → {to_code.upper()}…"})
            info = await download_and_install_pack(from_code, to_code, on_progress=on_progress)
            await queue.put({"type": "done", "model": info})
        except Exception as exc:
            await queue.put({"type": "error", "message": str(exc)})
        finally:
            await queue.put(None)

    async def event_stream():
        task = asyncio.create_task(worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.delete("/api/native/models/{from_code}/{to_code}")
async def remove_native_model(from_code: str, to_code: str):
    ok = delete_pack(from_code, to_code)
    if not ok:
        raise HTTPException(status_code=404, detail="Pack de langue introuvable.")
    return {"deleted": True}


@app.get("/api/fonts")
async def list_fonts():
    return {"fonts": get_available_system_fonts()}


# ---- Projects ----

@app.get("/api/projects", response_model=List[ProjectMeta])
async def get_projects():
    return store.list_projects()


def _detect_document_type(raw_path: Path, filename: str, content_type: str = "") -> Optional[str]:
    """Detect real document type using magic bytes first (handles extensionless PDFs & Firefox PDF docs)."""
    try:
        with raw_path.open("rb") as f:
            head = f.read(1024)
    except OSError:
        head = b""

    # PDF spec allows %PDF- anywhere within the first 1024 bytes
    if b"%PDF-" in head:
        return "pdf"

    # Reject HTML pages saved with a .pdf extension (common from browsers like Firefox)
    head_lower = head.lstrip().lower()
    if head_lower.startswith(b"<!doctype html") or head_lower.startswith(b"<html"):
        return None

    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").lower()

    # DOCX is a ZIP container starting with PK\x03\x04
    if head.startswith(b"PK\x03\x04"):
        if ext == ".docx" or "wordprocessingml" in ctype:
            return "docx"
        # Check if word/document.xml exists inside zip
        import zipfile
        try:
            with zipfile.ZipFile(str(raw_path), "r") as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except Exception:
            pass

    return None


@app.post("/api/projects/upload", response_model=ProjectModel)
async def upload_document(file: UploadFile = File(...)):
    filename = file.filename or "document"
    content_type = file.content_type or ""
    project_id, pdir = store.create_project_dir()
    assets_dir = pdir / "assets"
    tmp_path = pdir / "upload.tmp"

    try:
        size_bytes = 0
        head = b""
        with tmp_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                if len(head) < 1024:
                    head += chunk[: 1024 - len(head)]
                size_bytes += len(chunk)
                if size_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Fichier trop volumineux (limite : 200 Mo).")
                out.write(chunk)

        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="Le fichier importé est vide.")

        file_type = await asyncio.to_thread(_detect_document_type, tmp_path, filename, content_type)
        if file_type not in ("pdf", "docx"):
            peek = head.lstrip().lower()
            if peek.startswith(b"<!doctype html") or peek.startswith(b"<html"):
                raise HTTPException(
                    status_code=400,
                    detail="Ce fichier est une page web HTML et non un vrai PDF. Dans Firefox, utilisez « Enregistrer sous… » ou « Imprimer → Enregistrer au format PDF ».",
                )
            if Path(filename).suffix.lower() == ".doc":
                raise HTTPException(
                    status_code=400,
                    detail="L'ancien format Word (.doc) n'est pas supporté. Ouvrez-le dans Word et enregistrez-le au format .docx.",
                )
            raise HTTPException(
                status_code=400,
                detail="Format non pris en charge. Importez un vrai fichier PDF (.pdf) ou Word (.docx).",
            )

        ext = ".pdf" if file_type == "pdf" else ".docx"
        safe_name = sanitize_filename(filename, default_stem="document", fallback_ext=ext)
        if not safe_name.lower().endswith(ext):
            safe_name = Path(safe_name).stem[:100] + ext
        orig_path = pdir / f"original{ext}"
        tmp_path.replace(orig_path)

        if file_type == "pdf":
            pages = await asyncio.to_thread(parse_pdf, orig_path, project_id, assets_dir, 300)
        else:
            pages = await asyncio.to_thread(parse_docx, orig_path, project_id, assets_dir)

        now = datetime.now(timezone.utc).isoformat()
        project = ProjectModel(
            id=project_id,
            filename=safe_name,
            file_type=file_type,  # type: ignore[arg-type]
            created_at=now,
            updated_at=now,
            pages=pages,
            available_fonts=get_available_system_fonts(),
        )
        await asyncio.to_thread(store.save, project)
        return project
    except HTTPException:
        await asyncio.to_thread(store.delete, project_id)
        raise
    except ValueError as exc:
        await asyncio.to_thread(store.delete, project_id)
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        await asyncio.to_thread(store.delete, project_id)
        logger.exception("Erreur lors de l'analyse du fichier uploadé")
        raise HTTPException(status_code=500, detail="Erreur lors de l'analyse du fichier. Vérifiez qu'il n'est pas corrompu.")


@app.get("/api/projects/{project_id}", response_model=ProjectModel)
async def get_project(project_id: str):
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    if not proj.available_fonts:
        proj.available_fonts = get_available_system_fonts()
    return proj


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    ok = await asyncio.to_thread(store.delete, project_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return {"deleted": True}


@app.get("/api/projects/{project_id}/assets/{asset_name}")
async def get_asset(project_id: str, asset_name: str):
    try:
        pdir = store.project_dir(project_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    safe_name = Path(asset_name).name
    target = (pdir / "assets" / safe_name).resolve()
    assets_root = (pdir / "assets").resolve()
    if target.parent != assets_root or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    if target.suffix.lower() in _RASTER_EXTS:
        return FileResponse(str(target))
    return FileResponse(
        str(target),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


# ---- Box Editing ----

@app.patch("/api/projects/{project_id}/boxes/{box_id}", response_model=TextBox)
async def update_box(project_id: str, box_id: str, payload: UpdateBoxRequest):
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")

    data = payload.model_dump(exclude_unset=True)
    clear_bg = data.pop("clear_bg_color", False)
    if clear_bg:
        box.bg_color = None
    if "font" in data and data["font"] is not None:
        data["font"] = sanitize_font_name(data["font"])
    if "html" in data and data["html"] is not None:
        data["html"] = sanitize_html_fragment(data["html"])
    for k, v in data.items():
        if v is not None:
            setattr(box, k, v)
    if "html" in data and data["html"] is not None:
        box.translated_text = strip_html(data["html"])
        if "status" not in data:
            box.status = "edited"
    elif "translated_text" in data and data["translated_text"] is not None and "status" not in data:
        box.status = "edited"

    await asyncio.to_thread(store.save, proj)
    return box


@app.post("/api/projects/{project_id}/boxes/{box_id}/reset", response_model=TextBox)
async def reset_box(project_id: str, box_id: str):
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")

    box.x = box.orig_x
    box.y = box.orig_y
    box.w = box.orig_w
    box.h = box.orig_h
    box.font_size = box.orig_font_size
    box.html = box.original_html
    box.translated_text = None
    box.bg_color = None
    box.visible = True
    box.keep_original = True
    box.status = "original"
    store.save(proj)
    return box


@app.post("/api/projects/{project_id}/boxes/{box_id}/keep-original", response_model=TextBox)
async def toggle_keep_original(project_id: str, box_id: str, keep: bool = True):
    """Restore a block to its exact untouched original rendering (ideal for stylized text logos) or unlock it."""
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")

    _apply_keep_original(box, keep)
    store.save(proj)
    return box


def _apply_keep_original(box: TextBox, keep: bool) -> None:
    box.keep_original = keep
    if keep:
        box.x = box.orig_x
        box.y = box.orig_y
        box.w = box.orig_w
        box.h = box.orig_h
        box.font_size = box.orig_font_size
        box.html = box.original_html
        box.translated_text = None
        box.bg_color = None
        box.visible = True
        box.status = "original"


@app.post("/api/projects/{project_id}/boxes/keep-original-bulk", response_model=List[TextBox])
async def bulk_toggle_keep_original(project_id: str, payload: BulkKeepOriginalRequest):
    """Atomically restore or unlock multiple selected blocks in a single save."""
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    wanted = set(payload.box_ids)
    updated: List[TextBox] = []
    for page in proj.pages:
        for box in page.boxes:
            if box.id in wanted:
                _apply_keep_original(box, payload.keep)
                updated.append(box)
    if not updated:
        raise HTTPException(status_code=404, detail="Aucune zone correspondante trouvée.")
    store.save(proj)
    return updated


@app.post("/api/projects/{project_id}/boxes/move-bulk", response_model=List[TextBox])
async def bulk_move_boxes(project_id: str, payload: BulkMoveRequest):
    """Atomically move multiple selected blocks in a single save (skips locked keep_original blocks)."""
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    coords = {item.id: (item.x, item.y) for item in payload.items}
    updated: List[TextBox] = []
    for page in proj.pages:
        for box in page.boxes:
            if box.id in coords and not box.keep_original:
                nx, ny = coords[box.id]
                box.x = round(max(0.0, nx), 2)
                box.y = round(max(0.0, ny), 2)
                updated.append(box)
    store.save(proj)
    return updated


@app.put("/api/projects/{project_id}", response_model=ProjectModel)
async def save_project_snapshot(project_id: str, project: ProjectModel):
    if project.id != project_id:
        raise HTTPException(status_code=400, detail="Identifiant incohérent.")
    if not store.load(project_id):
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return store.save(project)


# ---- Local Offline Translation (SSE Streaming) ----

@app.post("/api/projects/{project_id}/translate")
async def translate_project(project_id: str, req: TranslateRequest):
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")

    targets: List[TextBox] = []
    wanted_ids = set(req.box_ids) if req.box_ids else None
    for page in proj.pages:
        if req.page_index is not None and page.index != req.page_index:
            continue
        for box in page.boxes:
            if not box.visible:
                continue
            if box.keep_original and wanted_ids is None:
                # Never overwrite blocks explicitly locked as untouched original (e.g. text logos)
                continue
            if wanted_ids is not None and box.id not in wanted_ids:
                continue
            if req.only_untranslated and box.status in ("translated", "edited"):
                continue
            targets.append(box)

    async def event_stream():
        total = len(targets)
        yield f"data: {json.dumps({'type': 'start', 'total': total})}\n\n"
        if total == 0:
            yield f"data: {json.dumps({'type': 'done', 'translated': 0, 'errors': 0})}\n\n"
            return

        done_count = 0
        error_count = 0

        # Fast cloud AI batch mode with automatic failover across free/custom API keys!
        if req.settings.provider == "cloud":
            ai_cfg = load_ai_config()
            src_label = LANG_NAMES.get(req.settings.source_lang, req.settings.source_lang)
            tone_instr = TONE_INSTRUCTIONS.get(req.settings.tone, TONE_INSTRUCTIONS["faithful"])

            # 1. Deduplicate repeated texts & immediately pass through URLs/numbers/emails
            unique_items: Dict[str, tuple[str, bool]] = {}  # key -> (source_input, has_tags)
            box_to_key: Dict[str, str] = {}
            passthrough_boxes: List[TextBox] = []

            for box in targets:
                if should_skip_translation(box.original_text):
                    passthrough_boxes.append(box)
                    continue
                src_in, has_tags = _prepare_tagged_source(box, req.settings.preserve_inline_styles)
                box_to_key[box.id] = src_in
                if src_in not in unique_items:
                    unique_items[src_in] = (src_in, has_tags)

            # Emit passthrough boxes right away
            for box in passthrough_boxes:
                plain = box.original_text
                html_frag = box.original_html or plain
                box.translated_text = plain
                box.html = html_frag
                box.keep_original = False
                box.status = "translated"
                done_count += 1
                yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"

            # 2. Translate unique texts in smart batches (uses 10-20x fewer API requests!)
            translated_by_key: Dict[str, tuple[str, str]] = {}
            unique_list = [(str(i), src, ht) for i, (src, ht) in enumerate(unique_items.values())]
            idx_to_key = {str(i): k for i, k in enumerate(unique_items.keys())}
            batch_sz = max(5, min(35, ai_cfg.batch_size or 22))
            switches: List[dict] = []

            def on_switch(from_name: str, to_name: str, reason: str):
                switches.append({"type": "provider_switch", "from": from_name, "to": to_name, "reason": reason})

            fallback_active = False
            for start in range(0, len(unique_list), batch_sz):
                chunk = unique_list[start : start + batch_sz]
                if not fallback_active:
                    try:
                        switches.clear()
                        out_map, used_name = await translate_batch_with_failover(
                            chunk,
                            source_lang=req.settings.source_lang,
                            source_lang_label=src_label,
                            tone_instr=tone_instr,
                            on_switch=on_switch,
                        )
                        for sw in switches:
                            yield f"data: {json.dumps(sw, ensure_ascii=False)}\n\n"
                        yield f"data: {json.dumps({'type': 'active_provider', 'name': used_name}, ensure_ascii=False)}\n\n"
                        for item_id, pair in out_map.items():
                            translated_by_key[idx_to_key[item_id]] = pair
                    except RateLimitError as exc:
                        if ai_cfg.fallback_to_native:
                            fallback_active = True
                            yield f"data: {json.dumps({'type': 'provider_switch', 'from': 'IA Cloud', 'to': 'Moteur local hors-ligne', 'reason': str(exc)}, ensure_ascii=False)}\n\n"
                        else:
                            error_count += len(chunk)
                            yield f"data: {json.dumps({'type': 'error', 'current': done_count, 'total': total, 'box_id': '', 'message': str(exc)}, ensure_ascii=False)}\n\n"
                            break

                # Emit every box whose unique key is now ready (or finish via local fallback if needed)
                chunk_keys = {idx_to_key[cid] for cid, _, _ in chunk}
                for box in targets:
                    k = box_to_key.get(box.id)
                    if not k or k not in chunk_keys:
                        continue
                    if k in translated_by_key:
                        plain, html_frag = translated_by_key[k]
                    elif ai_cfg.fallback_to_native or fallback_active:
                        fallback_tier = "quality" if is_opus_big_installed() else ("balanced" if is_nllb_installed() else "fast")
                        local_settings = req.settings.model_copy(update={"provider": "native", "quality_tier": fallback_tier})
                        try:
                            plain, html_frag = await translate_text_box(box, local_settings)
                            translated_by_key[k] = (plain, html_frag)
                        except Exception as fb_exc:
                            error_count += 1
                            yield f"data: {json.dumps({'type': 'error', 'current': done_count, 'total': total, 'box_id': box.id, 'message': str(fb_exc)}, ensure_ascii=False)}\n\n"
                            continue
                    else:
                        continue
                    box.translated_text = plain
                    box.html = html_frag
                    box.keep_original = False
                    box.status = "translated"
                    done_count += 1
                    yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"
                    if done_count % 15 == 0:
                        await asyncio.to_thread(store.save, proj)
                await asyncio.sleep(0)

            await asyncio.to_thread(store.save, proj)
            yield f"data: {json.dumps({'type': 'done', 'translated': done_count, 'errors': error_count})}\n\n"
            return

        # Per-run cache keyed strictly on ORIGINAL source content
        tx_cache: Dict[str, tuple[str, str]] = {}

        for idx, box in enumerate(targets, start=1):
            try:
                cache_key = f"{req.settings.provider}:{getattr(req.settings, 'quality_tier', '')}:{box.original_html or box.original_text}"
                if cache_key in tx_cache:
                    plain, html_frag = tx_cache[cache_key]
                else:
                    plain, html_frag = await translate_text_box(box, req.settings, page_context="")
                    tx_cache[cache_key] = (plain, html_frag)
                box.translated_text = plain
                box.html = sanitize_html_fragment(html_frag)
                box.keep_original = False
                box.status = "translated"
                done_count += 1
                if done_count % 10 == 0:
                    await asyncio.to_thread(store.save, proj)
                payload = {
                    "type": "box",
                    "current": done_count,
                    "total": total,
                    "box_id": box.id,
                    "page": box.page,
                    "translated_text": plain,
                    "html": box.html,
                    "status": "translated",
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            except Exception as exc:
                error_count += 1
                payload = {
                    "type": "error",
                    "current": done_count,
                    "total": total,
                    "box_id": box.id,
                    "message": str(exc),
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                if any(k in str(exc).lower() for k in ("connection", "connect", "refused", "aucun modèle", "pas installé", "pas encore installé")):
                    break
            await asyncio.sleep(0)

        await asyncio.to_thread(store.save, proj)
        yield f"data: {json.dumps({'type': 'done', 'translated': done_count, 'errors': error_count})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


# ---- Exports ----

@app.get("/api/projects/{project_id}/export/{fmt}")
async def export_project(project_id: str, fmt: str):
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")

    fmt = fmt.lower()
    pdir = store.project_dir(project_id)
    exports_dir = pdir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    orig_path = _orig_file_path(proj)
    stem = Path(sanitize_filename(proj.filename, default_stem="document")).stem[:80]

    if not orig_path.exists():
        raise HTTPException(status_code=404, detail="Fichier d'origine introuvable.")

    if fmt == "pdf":
        out_path = exports_dir / f"{stem}_FR.pdf"
        if proj.file_type == "pdf":
            await asyncio.to_thread(export_pdf, orig_path, proj.pages, out_path)
        else:
            await asyncio.to_thread(export_docx_to_pdf, orig_path, proj.pages, out_path, pdir / "assets")
        return FileResponse(
            str(out_path),
            media_type="application/pdf",
            filename=f"{stem}_FR.pdf",
        )

    if fmt == "docx":
        if proj.file_type != "docx":
            raise HTTPException(
                status_code=400,
                detail="L'export DOCX est disponible pour les documents Word importés.",
            )
        out_path = exports_dir / f"{stem}_FR.docx"
        await asyncio.to_thread(export_docx, orig_path, proj.pages, out_path)
        return FileResponse(
            str(out_path),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=f"{stem}_FR.docx",
        )

    raise HTTPException(status_code=400, detail="Format d'export invalide (pdf ou docx).")


# ---- Static Frontend ----

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return {"message": "DocTranslateFR Desktop API is running."}
    return FileResponse(str(index_file))

