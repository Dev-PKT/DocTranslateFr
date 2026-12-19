from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from .models import ProjectMeta, ProjectModel

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "projects"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProjectStore:
    """Disk-backed JSON store for imported document projects."""

    def __init__(self, root: Path = DATA_DIR) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def create_project_dir(self) -> tuple[str, Path]:
        project_id = uuid.uuid4().hex[:12]
        pdir = self.root / project_id
        (pdir / "assets").mkdir(parents=True, exist_ok=True)
        (pdir / "exports").mkdir(parents=True, exist_ok=True)
        return project_id, pdir

    def project_dir(self, project_id: str) -> Path:
        safe_id = "".join(ch for ch in project_id if ch.isalnum() or ch in ("-", "_"))
        pdir = (self.root / safe_id).resolve()
        if pdir.parent != self.root.resolve():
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
        pdir = self.project_dir(project_id)
        target = pdir / "project.json"
        if not target.exists():
            return None
        return ProjectModel.model_validate_json(target.read_text(encoding="utf-8"))

    def list_projects(self) -> List[ProjectMeta]:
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
        pdir = self.project_dir(project_id)
        if not pdir.exists():
            return False
        shutil.rmtree(pdir, ignore_errors=True)
        return True
