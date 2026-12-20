from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .cloud_ai import (
    AIProviderConfig,
    RateLimitError,
    public_ai_config,
    test_provider,
    translate_batch_with_failover,
)
from .docx_engine import export_docx, export_docx_to_pdf, parse_docx
from .font_utils import get_available_system_fonts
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

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
SESSION_COOKIE = "dtfr_session"
SESSION_MAX_AGE = 7 * 24 * 3600
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB

app = FastAPI(title="DocTranslateFR Web", version="2.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme.lower() == "https"


def _get_store(request: Request) -> ProjectStore:
    sid = getattr(request.state, "session_id", None)
    if not is_valid_session_id(sid):
        raise HTTPException(status_code=400, detail="Session invalide.")
    return ProjectStore.for_session(sid, ensure_exists=False)


@app.middleware("http")
async def session_and_security_middleware(request: Request, call_next):
    path = request.url.path
    need_session = not path.startswith("/static/") and path != "/api/health"
    new_cookie = False
    if need_session:
        sid = request.cookies.get(SESSION_COOKIE)
        if not is_valid_session_id(sid):
            sid = secrets.token_hex(16)
            new_cookie = True
            cleanup_expired_sessions()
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
    if path.startswith("/api/") and "/assets/" not in path:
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


def _detect_document_type(raw_path: Path, filename: str, content_type: str = "") -> Optional[str]:
    try:
        with raw_path.open("rb") as f:
            head = f.read(1024)
    except OSError:
        head = b""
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
            pass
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
            shutil.rmtree(sdir, ignore_errors=True)
    return {"cleared": True}


@app.get("/api/engines")
async def list_engines():
    return await probe_cloud_engines()


@app.get("/api/fonts")
async def list_fonts():
    return {"fonts": get_available_system_fonts()}


# ---- Stateless Cloud AI Endpoints (keys live in browser localStorage) ----

@app.get("/api/ai/config")
async def get_ai_config():
    return public_ai_config()


@app.post("/api/ai/test")
async def test_ai_provider_stateless(req: AIProviderPayload):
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
    return _get_store(request).list_projects()


@app.post("/api/projects/upload", response_model=ProjectModel)
async def upload_document(request: Request, file: UploadFile = File(...)):
    store = _get_store(request)
    filename = file.filename or "document"
    content_type = file.content_type or ""
    project_id, pdir = store.create_project_dir()
    assets_dir = pdir / "assets"
    tmp_path = pdir / "upload.tmp"
    try:
        size_bytes = 0
        with tmp_path.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Fichier trop volumineux (limite : 50 Mo sur la version web).",
                    )
                out.write(chunk)
        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="Le fichier importé est vide.")
        file_type = _detect_document_type(tmp_path, filename, content_type)
        if file_type not in ("pdf", "docx"):
            with tmp_path.open("rb") as f:
                peek = f.read(256).lower()
            if b"<!doctype html" in peek or b"<html" in peek:
                raise HTTPException(
                    status_code=400,
                    detail="Ce fichier est une page web HTML et non un vrai PDF.",
                )
            raise HTTPException(
                status_code=400,
                detail="Format non pris en charge. Importez un vrai fichier PDF (.pdf) ou Word (.docx).",
            )
        ext = ".pdf" if file_type == "pdf" else ".docx"
        orig_path = pdir / f"original{ext}"
        tmp_path.replace(orig_path)
        if not filename.lower().endswith(ext):
            filename = filename + ext
        pages = parse_pdf(orig_path, project_id, assets_dir) if file_type == "pdf" else parse_docx(orig_path, project_id, assets_dir)
        now = datetime.now(timezone.utc).isoformat()
        project = ProjectModel(
            id=project_id,
            filename=filename,
            file_type=file_type,  # type: ignore[arg-type]
            created_at=now,
            updated_at=now,
            pages=pages,
            available_fonts=get_available_system_fonts(),
        )
        store.save(project)
        return project
    except HTTPException:
        store.delete(project_id)
        raise
    except Exception as exc:
        store.delete(project_id)
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Erreur lors de l'analyse du fichier : {exc}")


@app.get("/api/projects/{project_id}", response_model=ProjectModel)
async def get_project(project_id: str, request: Request):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    if not proj.available_fonts:
        proj.available_fonts = get_available_system_fonts()
    return proj


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str, request: Request):
    if not _get_store(request).delete(project_id):
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    return {"deleted": True}


@app.get("/api/projects/{project_id}/assets/{asset_name}")
async def get_asset(project_id: str, asset_name: str, request: Request):
    store = _get_store(request)
    try:
        pdir = store.project_dir(project_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    target = pdir / "assets" / Path(asset_name).name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Ressource introuvable.")
    return FileResponse(str(target))


# ---- Box Editing ----

@app.patch("/api/projects/{project_id}/boxes/{box_id}", response_model=TextBox)
async def update_box(project_id: str, box_id: str, payload: UpdateBoxRequest, request: Request):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    data = payload.model_dump(exclude_unset=True)
    if data.pop("clear_bg_color", False):
        box.bg_color = None
    for k, v in data.items():
        if v is not None:
            setattr(box, k, v)
    if "html" in data and data["html"] is not None:
        box.translated_text = strip_html(data["html"])
        if "status" not in data:
            box.status = "edited"
    elif "translated_text" in data and data["translated_text"] is not None and "status" not in data:
        box.status = "edited"
    store.save(proj)
    return box


@app.post("/api/projects/{project_id}/boxes/{box_id}/reset", response_model=TextBox)
async def reset_box(project_id: str, box_id: str, request: Request):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    _apply_keep_original(box, True)
    store.save(proj)
    return box


@app.post("/api/projects/{project_id}/boxes/{box_id}/keep-original", response_model=TextBox)
async def toggle_keep_original(project_id: str, box_id: str, request: Request, keep: bool = True):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    box = _find_box(proj, box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Zone de texte introuvable.")
    _apply_keep_original(box, keep)
    store.save(proj)
    return box


@app.post("/api/projects/{project_id}/boxes/keep-original-bulk", response_model=List[TextBox])
async def bulk_toggle_keep_original(project_id: str, payload: BulkKeepOriginalRequest, request: Request):
    store = _get_store(request)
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
async def bulk_move_boxes(project_id: str, payload: BulkMoveRequest, request: Request):
    store = _get_store(request)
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


# ---- Cloud AI Translation (Stateless BYOK from localStorage + Auto-Failover) ----

@app.post("/api/projects/{project_id}/translate")
async def translate_project(project_id: str, req: TranslateRequest, request: Request):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")

    # Build ephemeral in-memory provider list strictly from request payload (never persisted)
    request_providers = [
        AIProviderConfig(
            id=p.id or f"req_{i}",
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

        unique_items: Dict[str, tuple[str, bool]] = {}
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

        for box in passthrough_boxes:
            plain = box.original_text
            html_frag = box.original_html or plain
            box.translated_text = plain
            box.html = html_frag
            box.keep_original = False
            box.status = "translated"
            done_count += 1
            yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"

        translated_by_key: Dict[str, tuple[str, str]] = {}
        unique_list = [(str(i), src, ht) for i, (src, ht) in enumerate(unique_items.values())]
        idx_to_key = {str(i): k for i, k in enumerate(unique_items.keys())}
        batch_sz = 22
        switches: List[dict] = []
        cooldowns: Dict[str, float] = {}

        def on_switch(from_name: str, to_name: str, reason: str):
            switches.append({"type": "provider_switch", "from": from_name, "to": to_name, "reason": reason})

        for start in range(0, len(unique_list), batch_sz):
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
                )
                for sw in switches:
                    yield f"data: {json.dumps(sw, ensure_ascii=False)}\n\n"
                yield f"data: {json.dumps({'type': 'active_provider', 'name': used_name}, ensure_ascii=False)}\n\n"
                for item_id, pair in out_map.items():
                    translated_by_key[idx_to_key[item_id]] = pair
            except RateLimitError as exc:
                error_count += len(chunk)
                yield f"data: {json.dumps({'type': 'error', 'current': done_count, 'total': total, 'box_id': '', 'message': str(exc)}, ensure_ascii=False)}\n\n"
                break

            chunk_keys = {idx_to_key[cid] for cid, _, _ in chunk}
            for box in targets:
                k = box_to_key.get(box.id)
                if not k or k not in chunk_keys or k not in translated_by_key:
                    continue
                plain, html_frag = translated_by_key[k]
                box.translated_text = plain
                box.html = html_frag
                box.keep_original = False
                box.status = "translated"
                done_count += 1
                yield f"data: {json.dumps({'type': 'box', 'current': done_count, 'total': total, 'box_id': box.id, 'page': box.page, 'translated_text': plain, 'html': html_frag, 'status': 'translated'}, ensure_ascii=False)}\n\n"
                if done_count % 15 == 0:
                    store.save(proj)
            await asyncio.sleep(0)

        store.save(proj)
        yield f"data: {json.dumps({'type': 'done', 'translated': done_count, 'errors': error_count})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ---- Exports ----

@app.get("/api/projects/{project_id}/export/{fmt}")
async def export_project(project_id: str, fmt: str, request: Request):
    store = _get_store(request)
    proj = store.load(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Projet introuvable.")
    fmt = fmt.lower()
    pdir = store.project_dir(project_id)
    exports_dir = pdir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    orig_path = _orig_file_path(store, proj)
    stem = Path(proj.filename).stem
    if not orig_path.exists():
        raise HTTPException(status_code=404, detail="Fichier d'origine introuvable.")
    if fmt == "pdf":
        out_path = exports_dir / f"{stem}_FR.pdf"
        if proj.file_type == "pdf":
            export_pdf(orig_path, proj.pages, out_path)
        else:
            export_docx_to_pdf(orig_path, proj.pages, out_path, pdir / "assets")
        return FileResponse(str(out_path), media_type="application/pdf", filename=f"{stem}_FR.pdf")
    if fmt == "docx":
        if proj.file_type != "docx":
            raise HTTPException(status_code=400, detail="L'export DOCX est disponible pour les documents Word importés.")
        out_path = exports_dir / f"{stem}_FR.docx"
        export_docx(orig_path, proj.pages, out_path)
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
async def landing():
    landing_file = STATIC_DIR / "landing.html"
    if landing_file.exists():
        return FileResponse(str(landing_file))
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/app")
async def studio_app():
    return FileResponse(str(STATIC_DIR / "index.html"))
