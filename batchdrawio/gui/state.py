"""Thread-safe application state and caches for BatchDrawIO GUI."""

from __future__ import annotations

import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from batchdrawio.ir import JobGraph


@dataclass
class ConvertJob:
    job_id: str
    status: str = "running"  # running | done | error
    logs: list[str] = field(default_factory=list)
    outputs: list[dict[str, str]] = field(default_factory=list)
    out_dir: str = ""
    error: str = ""
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "logs": list(self.logs),
            "outputs": list(self.outputs),
            "out_dir": self.out_dir,
            "error": self.error,
            "summary": dict(self.summary),
        }


class GuiState:
    """Shared thread-safe state across HTTP handler threads and background workers."""

    def __init__(self, repo_root: Optional[Path] = None) -> None:
        self.lock = threading.RLock()
        default_root = getattr(sys, "_MEIPASS", None)
        self.repo_root = (
            repo_root or (Path(default_root) if default_root else Path(__file__).resolve().parent.parent.parent)
        ).resolve()
        self.samples_dir = self.repo_root / "samples"
        self.work_dir = Path(tempfile.mkdtemp(prefix="batchdrawio_gui_")).resolve()
        self.uploads_dir = (self.work_dir / "uploads").resolve()
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.default_out_dir = (self.work_dir / "outputs").resolve()
        self.default_out_dir.mkdir(parents=True, exist_ok=True)

        # One loaded graph per workspace (= browser window); "prev" keeps the one it replaced
        # so a window can diff its latest load against the previous one.
        self.workspaces: dict[str, dict[str, Any]] = {}
        self.l2_cache: dict[tuple[Any, ...], dict[str, Any]] = {}  # keys start with the workspace id
        self.jobs: dict[str, ConvertJob] = {}
        self.allowed_dirs: set[Path] = {self.uploads_dir, self.default_out_dir}
        if self.samples_dir.exists():
            self.allowed_dirs.add(self.samples_dir.resolve())

    def set_graph(self, graph: JobGraph, source_label: str, ws: str = "main") -> None:
        with self.lock:
            cur = self.workspaces.get(ws) or {}
            self.workspaces[ws] = {
                "graph": graph,
                "label": source_label,
                "prev": cur.get("graph"),
                "prev_label": cur.get("label", ""),
            }
            self.l2_cache = {k: v for k, v in self.l2_cache.items() if k[0] != ws}

    def get_graph(self, ws: str = "main") -> tuple[Optional[JobGraph], str]:
        with self.lock:
            cur = self.workspaces.get(ws) or {}
            return cur.get("graph"), cur.get("label", "")

    def prune_workspaces(self, prefix: str, keep: int) -> None:
        """Drop all but the newest `keep` workspaces whose id starts with `prefix` (dicts keep insertion order)."""
        with self.lock:
            ids = [w for w in self.workspaces if w.startswith(prefix)]
            for old in ids[: max(0, len(ids) - keep)]:
                del self.workspaces[old]
                self.l2_cache = {k: v for k, v in self.l2_cache.items() if k[0] != old}

    def get_previous(self, ws: str = "main") -> tuple[Optional[JobGraph], str]:
        with self.lock:
            cur = self.workspaces.get(ws) or {}
            return cur.get("prev"), cur.get("prev_label", "")

    def list_workspaces(self) -> list[dict[str, Any]]:
        with self.lock:
            return [
                {
                    "id": ws,
                    "label": w["label"],
                    "source_system": w["graph"].source_system,
                    "total_nodes": len(w["graph"].nodes),
                    "has_prev": w.get("prev") is not None,
                    "prev_label": w.get("prev_label", ""),
                }
                for ws, w in self.workspaces.items()
                if w.get("graph") is not None
            ]

    def register_allowed_dir(self, path: str | Path) -> Path:
        resolved = Path(path).resolve()
        with self.lock:
            self.allowed_dirs.add(resolved)
        return resolved

    def is_path_allowed(self, target: str | Path) -> bool:
        try:
            resolved = Path(target).resolve()
        except OSError:
            return False
        with self.lock:
            for base in self.allowed_dirs:
                if resolved == base or resolved.is_relative_to(base):
                    return True
        return False

    def create_job(self, out_dir: str) -> ConvertJob:
        job_id = uuid.uuid4().hex[:12]
        job = ConvertJob(job_id=job_id, out_dir=out_dir)
        with self.lock:
            self.jobs[job_id] = job
        return job

    def get_job(self, job_id: str) -> Optional[ConvertJob]:
        with self.lock:
            return self.jobs.get(job_id)
