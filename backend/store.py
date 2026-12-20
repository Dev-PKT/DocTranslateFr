from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from .models import ProjectMeta, ProjectModel

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "data" / "sessions"

_SESSION_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
DEFAULT_SESSION_TTL_SECONDS = 24 * 3600  # 24 hours
_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: Dict[str, threading.Lock] = {}


def _project_lock(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PROJECT_LOCKS[key] = lock
        return lock


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_valid_session_id(session_id: Optional[str]) -> bool:
    return bool(session_id and _SESSION_ID_RE.fullmatch(session_id))


def cleanup_expired_sessions(max_age_seconds: int = DEFAULT_SESSION_TTL_SECONDS) -> int:
    """Remove inactive session directories (intended to run in background thread)."""
    now = time.time()
    removed = 0
    if not SESSIONS_DIR.exists():
        return 0
    for sdir in list(SESSIONS_DIR.iterdir()):
        if not sdir.is_dir() or not is_valid_session_id(sdir.name):
            continue
        try:
            latest_mtime = sdir.stat().st_mtime
            for child in sdir.rglob("*"):
                try:
                    m = child.stat().st_mtime
                    if m > latest_mtime:
                        latest_mtime = m
                except OSError:
                    continue
            if (now - latest_mtime) > max_age_seconds:
                shutil.rmtree(sdir, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def session_projects_dir(session_id: str) -> Path:
    if not is_valid_session_id(session_id):
        raise ValueError("Invalid session id")
    sessions_root = SESSIONS_DIR.resolve()
    sdir = (sessions_root / session_id / "projects").resolve()
    if sdir.parent.parent != sessions_root:
        raise ValueError("Invalid session path")
    return sdir


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class ProjectStore:
    """Disk-backed JSON store isolated per browser session with atomic writes & meta.json index."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    def for_session(cls, session_id: str) -> "ProjectStore":
        return cls(session_projects_dir(session_id))

    def create_project_dir(self) -> tuple[str, Path]:
        self.root.mkdir(parents=True, exist_ok=True)
        project_id = uuid.uuid4().hex
        pdir = self.project_dir(project_id)
        (pdir / "assets").mkdir(parents=True, exist_ok=True)
        (pdir / "exports").mkdir(parents=True, exist_ok=True)
        return project_id, pdir

    def project_dir(self, project_id: str) -> Path:
        if not project_id or not _PROJECT_ID_RE.fullmatch(project_id):
            raise ValueError("Invalid project id")
        root_resolved = self.root.resolve()
        pdir = (root_resolved / project_id).resolve()
        if pdir.parent != root_resolved:
            raise ValueError("Invalid project id")
        return pdir

    def save(self, project: ProjectModel) -> ProjectModel:
        project.updated_at = _now_iso()
        pdir = self.project_dir(project.id)
        lock = _project_lock(str(pdir))
        with lock:
            _atomic_write_text(pdir / "project.json", project.model_dump_json())
            meta = ProjectMeta(
                id=project.id,
                filename=project.filename,
                file_type=project.file_type,
                page_count=len(project.pages),
                created_at=project.created_at,
                updated_at=project.updated_at,
                source_lang=project.source_lang,
                target_lang=project.target_lang,
            )
            _atomic_write_text(pdir / "meta.json", meta.model_dump_json())
        return project

    def load(self, project_id: str) -> Optional[ProjectModel]:
        try:
            pdir = self.project_dir(project_id)
        except ValueError:
            return None
        target = pdir / "project.json"
        if not target.exists():
            return None
        return ProjectModel.model_validate_json(target.read_text(encoding="utf-8"))

    def list_projects(self) -> List[ProjectMeta]:
        if not self.root.exists():
            return []
        entries: List[tuple[float, Path]] = []
        for pdir in self.root.iterdir():
            try:
                if pdir.is_dir():
                    entries.append((pdir.stat().st_mtime, pdir))
            except OSError:
                continue
        entries.sort(key=lambda x: x[0], reverse=True)
        items: List[ProjectMeta] = []
        for _, pdir in entries:
            meta_file = pdir / "meta.json"
            if meta_file.exists():
                try:
                    items.append(ProjectMeta.model_validate_json(meta_file.read_text(encoding="utf-8")))
                    continue
                except Exception:
                    pass
            target = pdir / "project.json"
            if not target.exists():
                continue
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                items.append(
                    ProjectMeta(
                        id=raw["id"],
                        filename=raw["filename"],
                        file_type=raw["file_type"],
                        page_count=len(raw.get("pages", [])),
                        created_at=raw["created_at"],
                        updated_at=raw["updated_at"],
                        source_lang=raw.get("source_lang", "auto"),
                        target_lang=raw.get("target_lang", "fr"),
                    )
                )
            except Exception:
                continue
        return items

    def delete(self, project_id: str) -> bool:
        try:
            pdir = self.project_dir(project_id)
        except ValueError:
            return False
        if not pdir.exists():
            return False
        lock = _project_lock(str(pdir))
        with lock:
            shutil.rmtree(pdir, ignore_errors=False)
        with _LOCKS_GUARD:
            _PROJECT_LOCKS.pop(str(pdir), None)
        return not pdir.exists()
