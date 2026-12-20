from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from .models import ProjectMeta, ProjectModel

BASE_DIR = Path(__file__).resolve().parent.parent
SESSIONS_DIR = BASE_DIR / "data" / "sessions"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

_SESSION_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_PROJECT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_LAST_CLEANUP_TS = 0.0
DEFAULT_SESSION_TTL_SECONDS = 24 * 3600  # 24 hours


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_valid_session_id(session_id: Optional[str]) -> bool:
    return bool(session_id and _SESSION_ID_RE.fullmatch(session_id))


def cleanup_expired_sessions(max_age_seconds: int = DEFAULT_SESSION_TTL_SECONDS, force: bool = False) -> int:
    """Remove inactive session directories to keep free-tier cloud disk clean."""
    global _LAST_CLEANUP_TS
    now = time.time()
    if not force and (now - _LAST_CLEANUP_TS) < 3600:
        return 0
    _LAST_CLEANUP_TS = now
    removed = 0
    if not SESSIONS_DIR.exists():
        return 0
    for sdir in SESSIONS_DIR.iterdir():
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
    sdir = (SESSIONS_DIR / session_id / "projects").resolve()
    sessions_root = SESSIONS_DIR.resolve()
    if sdir.parent.parent != sessions_root:
        raise ValueError("Invalid session path")
    return sdir


class ProjectStore:
    """Disk-backed JSON store isolated per browser session."""

    def __init__(self, root: Path, ensure_exists: bool = False) -> None:
        self.root = root
        if ensure_exists:
            self.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def for_session(cls, session_id: str, ensure_exists: bool = False) -> "ProjectStore":
        return cls(session_projects_dir(session_id), ensure_exists=ensure_exists)

    def create_project_dir(self) -> tuple[str, Path]:
        self.root.mkdir(parents=True, exist_ok=True)
        project_id = uuid.uuid4().hex[:12]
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
        pdir.mkdir(parents=True, exist_ok=True)
        target = pdir / "project.json"
        tmp = pdir / "project.json.tmp"
        tmp.write_text(project.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(target)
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
        items: List[ProjectMeta] = []
        for pdir in sorted(self.root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not pdir.is_dir():
                continue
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
        shutil.rmtree(pdir, ignore_errors=True)
        return True
