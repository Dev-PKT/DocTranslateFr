from __future__ import annotations

import asyncio
import html as html_lib
import json
import logging
import os
import secrets
import shutil
import time
import zipfile
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from .cloud_ai import (
    AIProviderConfig,
    RateLimitError,
    public_ai_config,
    test_provider,
    translate_batch_with_failover,
)
from .docx_engine import export_docx, export_docx_to_pdf, parse_docx
from .font_utils import get_available_system_fonts
from .html_safe import (
    sanitize_filename,
    sanitize_font_name,
    sanitize_html_fragment,
)
from .models import (
    AIProviderPayload,
    BulkKeepOriginalRequest,
    BulkMoveRequest,
    ProjectMeta,
    ProjectModel,
    TextBox,
    TranslateRequest,
    UpdateBoxRequest,
)
from .pdf_engine import export_pdf, parse_pdf
from .store import (
    DEFAULT_SESSION_TTL_SECONDS,
    ProjectStore,
    cleanup_expired_sessions,
    is_valid_session_id,
    session_projects_dir,
)
from .translator import (
    LANG_NAMES,
    TONE_INSTRUCTIONS,
    _prepare_tagged_source,
    probe_cloud_engines,
    should_skip_translation,
    strip_html,
)

logger = logging.getLogger("doctranslatefr")

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
SESSION_COOKIE = "dtfr_session"
SESSION_MAX_AGE = DEFAULT_SESSION_TTL_SECONDS  # Aligned with disk TTL (24h)
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB compressed upload cap
MAX_PDF_PAGES = 60
_RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"})
_HEAVY_OP_SEM = asyncio.Semaphore(1)  # Protects 512 MB RAM cloud containers from concurrent parses/exports

# Simple sliding-window rate limiter for stateless /api/ai/test
_TEST_RL: Dict[str, deque] = defaultdict(deque)
_TEST_RL_LIMIT = 15
_TEST_RL_WINDOW = 60.0

_ENABLE_DOCS = os.environ.get("ENABLE_DOCS", "").lower() in ("1", "true", "yes")


async def _cleanup_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(cleanup_expired_sessions, DEFAULT_SESSION_TTL_SECONDS)
        except Exception:
            logger.exception("Erreur lors du nettoyage des sessions expirées")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="DocTranslateFR Web",
    version="2.2.0",
    lifespan=lifespan,
    docs_url="/docs" if _ENABLE_DOCS else None,
    redoc_url="/redoc" if _ENABLE_DOCS else None,
    openapi_url="/openapi.json" if _ENABLE_DOCS else None,
)


def _is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme.lower() == "https"


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "unknown")


def _check_rate_limit(bucket: Dict[str, deque], key: str, limit: int, window: float) -> bool:
    now = time.monotonic()
    q = bucket[key]
    while q and (now - q[0]) > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def _get_store(request: Request) -> ProjectStore:
    sid = getattr(request.state, "session_id", None)
    if not is_valid_session_id(sid):
        raise HTTPException(status_code=400, detail="Session invalide.")
    return ProjectStore.for_session(sid)


def _is_asset_path(path: str) -> bool:
    parts = path.split("/")
    return len(parts) == 6 and parts[1] == "api" and parts[2] == "projects" and parts[4] == "assets"


@app.middleware("http")
async def session_and_security_middleware(request: Request, call_next):
    path = request.url.path

    # Pre-check Content-Length on uploads before Starlette buffers multipart body
    if path == "/api/projects/upload":
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_UPLOAD_BYTES + (2 * 1024 * 1024):
            return JSONResponse(
                status_code=413,
                content={"detail": "Fichier trop volumineux (limite : 50 Mo sur la version web)."},
            )

    need_session = (path == "/app" or path.startswith("/api/")) and path != "/api/health"
    new_cookie = False
    if need_session:
        sid = request.cookies.get(SESSION_COOKIE)
        if not is_valid_session_id(sid):
            sid = secrets.token_hex(16)
            new_cookie = True
        request.state.session_id = sid

    response = await call_next(request)

    if new_cookie:
        response.set_cookie(
            key=SESSION_COOKIE,
            value=request.state.session_id,
            max_age=SESSION_MAX_AGE,
            path="/",
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
        )

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self';",
    )
    if path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "public, max-age=3600")
    elif _is_asset_path(path):
        response.headers.setdefault("Cache-Control", "private, max-age=3600")
    elif path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def _find_box(project: ProjectModel, box_id: str) -> Optional[TextBox]:
    for page in project.pages:
        for box in page.boxes:
            if box.id == box_id:
                return box
    return None


def _orig_file_path(store: ProjectStore, project: ProjectModel) -> Path:
    pdir = store.project_dir(project.id)
    ext = ".pdf" if project.file_type == "pdf" else ".docx"
    return pdir / f"original{ext}"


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


def _detect_document_type(raw_path: Path, head: bytes, filename: str, content_type: str = "") -> Optional[str]:
    if b"%PDF-" in head:
        return "pdf"
    head_lower = head.lstrip().lower()
    if head_lower.startswith(b"<!doctype html") or head_lower.startswith(b"<html"):
        return None
    ext = Path(filename or "").suffix.lower()
    ctype = (content_type or "").lower()
    if head.startswith(b"PK\x03\x04"):
        if ext == ".docx" or "wordprocessingml" in ctype:
            return "docx"
        try:
            with zipfile.ZipFile(str(raw_path), "r") as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except Exception:
            return None
    return None


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": "DocTranslateFR", "mode": "web", "storage": "local", "sessions": "isolated"}


@app.delete("/api/session")
async def clear_session(request: Request):
    sid = getattr(request.state, "session_id", None)
    if is_valid_session_id(sid):
        sdir = session_projects_dir(sid).parent
        if sdir.exists():
            await asyncio.to_thread(shutil.rmtree, sdir, True)
    resp = JSONResponse({"cleared": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/engines")
async def list_engines():
    return await probe_cloud_engines()


# ---- Stateless Cloud AI Endpoints (keys live in browser localStorage) ----

@app.get("/api/ai/config")
async def get_ai_config():
    return public_ai_config()


@app.post("/api/ai/test")
async def test_ai_provider_stateless(req: AIProviderPayload, request: Request):
    ip = _client_ip(request)
    if not _check_rate_limit(_TEST_RL, ip, _TEST_RL_LIMIT, _TEST_RL_WINDOW):
        raise HTTPException(status_code=429, detail="Trop de tests consécutifs. Réessayez dans une minute.")
    if not req.api_key.strip():
        raise HTTPException(status_code=400, detail="La clé API ne peut pas être vide.")
    cfg = AIProviderConfig(
        id=req.id or "test",
        preset=req.preset,
        name=req.name.strip() or req.preset.upper(),
        base_url=req.base_url.strip(),
        api_key=req.api_key.strip(),
        model=req.model.strip(),
        enabled=True,
        is_free_tier=req.is_free_tier,
    )
    return await test_provider(cfg)


# ---- Session-Isolated Projects ----

@app.get("/api/projects", response_model=List[ProjectMeta])
async def get_projects(request: Request):
    store = _get_store(request)
    return await asyncio.to_thread(store.list_projects)


@app.post("/api/projects/upload", response_model=ProjectModel)
async def upload_document(request: Request, file: UploadFile = File(...)):
    store = _get_store(request)
    raw_filename = file.filename or "document"
    content_type = file.content_type or ""
    project_id, pdir = await asyncio.to_thread(store.create_project_dir)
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
                    raise HTTPException(
                        status_code=413,
                        detail="Fichier trop volumineux (limite : 50 Mo sur la version web).",
                    )
                out.write(chunk)
        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="Le fichier importé est vide.")
        file_type = await asyncio.to_thread(_detect_document_type, tmp_path, head, raw_filename, content_type)
        if file_type not in ("pdf", "docx"):
            peek = head.lstrip().lower()
            if peek.startswith(b"<!doctype html") or peek.startswith(b"<html"):
                raise HTTPException(
                    status_code=400,
                    detail="Ce fichier est une page web HTML et non un vrai PDF.",
                )
            raise HTTPException(
                status_code=400,
                detail="Format non pris en charge. Importez un vrai fichier PDF (.pdf) ou Word (.docx).",
            )
        ext = ".pdf" if file_type == "pdf" else ".docx"
        safe_name = sanitize_filename(raw_filename, default_stem="document", fallback_ext=ext)
        if not safe_name.lower().endswith(ext):
            safe_name = Path(safe_name).stem[:100] + ext
        orig_path = pdir / f"original{ext}"
        tmp_path.replace(orig_path)

        async with _HEAVY_OP_SEM:
            if file_type == "pdf":
                pages = await asyncio.to_thread(parse_pdf, orig_path, project_id, assets_dir, MAX_PDF_PAGES)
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
async def get_project(project_id: str, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    if not proj.available_fonts:
        proj.available_fonts = get_available_system_fonts()
    return proj


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str, request: Request):
    store = _get_store(request)
    deleted = await asyncio.to_thread(store.delete, project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return {"deleted": True}


@app.get("/api/projects/{project_id}/assets/{asset_name}")
async def get_asset(project_id: str, asset_name: str, request: Request):
    store = _get_store(request)
    try:
        pdir = store.project_dir(project_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    safe_asset = Path(asset_name).name
    target = (pdir / "assets" / safe_asset).resolve()
    assets_root = (pdir / "assets").resolve()
    if target.parent != assets_root or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    if target.suffix.lower() in _RASTER_EXTS:
        return FileResponse(str(target))
    return FileResponse(
        str(target),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_asset}"'},
    )


# ---- Box Editing ----

@app.patch("/api/projects/{project_id}/boxes/{box_id}", response_model=TextBox)
async def update_box(project_id: str, box_id: str, payload: UpdateBoxRequest, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    data = payload.model_dump(exclude_unset=True)
    if data.pop("clear_bg_color", False):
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
async def reset_box(project_id: str, box_id: str, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    _apply_keep_original(box, True)
    await asyncio.to_thread(store.save, proj)
    return box


@app.post("/api/projects/{project_id}/boxes/{box_id}/keep-original", response_model=TextBox)
async def toggle_keep_original(project_id: str, box_id: str, request: Request, keep: bool = True):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    _apply_keep_original(box, keep)
    await asyncio.to_thread(store.save, proj)
    return box


@app.post("/api/projects/{project_id}/boxes/keep-original-bulk", response_model=List[TextBox])
async def bulk_toggle_keep_original(project_id: str, payload: BulkKeepOriginalRequest, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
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
    await asyncio.to_thread(store.save, proj)
    return updated


@app.post("/api/projects/{project_id}/boxes/move-bulk", response_model=List[TextBox])
async def bulk_move_boxes(project_id: str, payload: BulkMoveRequest, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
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
    await asyncio.to_thread(store.save, proj)
    return updated


# ---- Cloud AI Translation (Stateless BYOK from localStorage + Auto-Failover) ----

def _merge_and_save_translations(store: ProjectStore, project_id: str, updates: Dict[str, tuple[str, str]]) -> None:
    """Reload latest project state and merge only newly translated boxes to avoid overwriting concurrent edits."""
    if not updates:
        return
    fresh = store.load(project_id)
    if not fresh:
        return
    for page in fresh.pages:
        for box in page.boxes:
            pair = updates.get(box.id)
            if pair is not None and not box.keep_original:
                plain, html_frag = pair
                box.translated_text = plain
                box.html = html_frag
                box.status = "translated"
    store.save(fresh)


@app.post("/api/projects/{project_id}/translate")
async def translate_project(project_id: str, req: TranslateRequest, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")

    request_providers = [
        AIProviderConfig(
            id=f"req_{i}_{p.id}" if p.id else f"req_{i}",
            preset=p.preset,
            name=p.name,
            base_url=p.base_url,
            api_key=p.api_key,
            model=p.model,
            enabled=p.enabled,
            is_free_tier=p.is_free_tier,
        )
        for i, p in enumerate(req.providers)
        if p.enabled and p.api_key.strip()
    ]

    targets: List[TextBox] = []
    wanted_ids = set(req.box_ids) if req.box_ids else None
    for page in proj.pages:
        if req.page_index is not None and page.index != req.page_index:
            continue
        for box in page.boxes:
            if not box.visible:
                continue
            if box.keep_original and wanted_ids is None:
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

        src_label = LANG_NAMES.get(req.settings.source_lang, req.settings.source_lang)
        tone_instr = TONE_INSTRUCTIONS.get(req.settings.tone, TONE_INSTRUCTIONS["faithful"])

        done_count = 0
        error_count = 0
        pending_updates: Dict[str, tuple[str, str]] = {}

        unique_items: Dict[str, tuple[str, bool]] = {}
        key_to_boxes: Dict[str, List[TextBox]] = defaultdict(list)
        passthrough_boxes: List[TextBox] = []

        for box in targets:
            if should_skip_translation(box.original_text):
                passthrough_boxes.append(box)
                continue
            src_in, has_tags = _prepare_tagged_source(box, req.settings.preserve_inline_styles)
            key_to_boxes[src_in].append(box)
            if src_in not in unique_items:
                unique_items[src_in] = (src_in, has_tags)

        for box in passthrough_boxes:
            plain = box.original_text
            html_frag = (
                sanitize_html_fragment(box.original_html)
                if box.original_html
                else html_lib.escape(plain, quote=True).replace("\n", "<br>")
            )
            pending_updates[box.id] = (plain, html_frag)
            done_count += 1
            yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"

        unique_list = [(str(i), src, ht) for i, (src, ht) in enumerate(unique_items.values())]
        idx_to_key = {str(i): k for i, k in enumerate(unique_items.keys())}
        batch_sz = 22
        switches: List[dict] = []
        cooldowns: Dict[str, float] = {}

        def on_switch(from_name: str, to_name: str, reason: str):
            switches.append({"type": "provider_switch", "from": from_name, "to": to_name, "reason": reason})

        async with httpx.AsyncClient(follow_redirects=False) as http_client:
            try:
                for start in range(0, len(unique_list), batch_sz):
                    if await request.is_disconnected():
                        break
                    chunk = unique_list[start : start + batch_sz]
                    try:
                        switches.clear()
                        out_map, used_name = await translate_batch_with_failover(
                            chunk,
                            source_lang=req.settings.source_lang,
                            source_lang_label=src_label,
                            tone_instr=tone_instr,
                            providers=request_providers,
                            cooldowns=cooldowns,
                            on_switch=on_switch,
                            client=http_client,
                        )
                        for sw in switches:
                            yield f"data: {json.dumps(sw, ensure_ascii=False)}\n\n"
                        yield f"data: {json.dumps({'type': 'active_provider', 'name': used_name}, ensure_ascii=False)}\n\n"
                    except RateLimitError as exc:
                        error_count += len(chunk)
                        yield f"data: {json.dumps({'type': 'error', 'current': done_count, 'total': total, 'box_id': '', 'message': str(exc)}, ensure_ascii=False)}\n\n"
                        break

                    for cid, pair in out_map.items():
                        k = idx_to_key[cid]
                        plain, html_frag = pair
                        for box in key_to_boxes[k]:
                            pending_updates[box.id] = (plain, html_frag)
                            done_count += 1
                            yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"
                    if len(pending_updates) >= 15:
                        await asyncio.to_thread(_merge_and_save_translations, store, project_id, dict(pending_updates))
                        pending_updates.clear()
                    await asyncio.sleep(0)
            finally:
                if pending_updates:
                    await asyncio.to_thread(_merge_and_save_translations, store, project_id, dict(pending_updates))

        yield f"data: {json.dumps({'type': 'done', 'translated': done_count, 'errors': error_count})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


# ---- Exports ----

def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


@app.get("/api/projects/{project_id}/export/{fmt}")
async def export_project(project_id: str, fmt: str, request: Request):
    store = _get_store(request)
    proj = await asyncio.to_thread(store.load, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    fmt = fmt.lower()
    pdir = store.project_dir(project_id)
    exports_dir = pdir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    orig_path = _orig_file_path(store, proj)
    safe_stem = Path(sanitize_filename(proj.filename, default_stem="document")).stem[:80]
    if not orig_path.exists():
        raise HTTPException(status_code=404, detail="Fichier d'origine introuvable.")

    try:
        async with _HEAVY_OP_SEM:
            if fmt == "pdf":
                out_path = exports_dir / f"{safe_stem}_{secrets.token_hex(4)}_FR.pdf"
                if proj.file_type == "pdf":
                    await asyncio.to_thread(export_pdf, orig_path, proj.pages, out_path)
                else:
                    await asyncio.to_thread(export_docx_to_pdf, orig_path, proj.pages, out_path, pdir / "assets")
                return FileResponse(
                    str(out_path),
                    media_type="application/pdf",
                    filename=f"{safe_stem}_FR.pdf",
                    background=BackgroundTask(_safe_unlink, out_path),
                )
            if fmt == "docx":
                if proj.file_type != "docx":
                    raise HTTPException(status_code=400, detail="L'export DOCX est disponible pour les documents Word importés.")
                out_path = exports_dir / f"{safe_stem}_{secrets.token_hex(4)}_FR.docx"
                await asyncio.to_thread(export_docx, orig_path, proj.pages, out_path)
                return FileResponse(
                    str(out_path),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    filename=f"{safe_stem}_FR.docx",
                    background=BackgroundTask(_safe_unlink, out_path),
                )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        logger.exception("Erreur lors de l'export du projet %s", project_id)
        raise HTTPException(status_code=500, detail="Erreur lors de la génération du fichier exporté.")
    raise HTTPException(status_code=400, detail="Format d'export invalide (pdf ou docx).")


# ---- Static Frontend ----

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def landing():
    landing_file = STATIC_DIR / "landing.html"
    if landing_file.exists():
        return FileResponse(str(landing_file))
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/app")
async def studio_app():
    return FileResponse(str(STATIC_DIR / "index.html"))
