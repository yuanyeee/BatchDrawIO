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

        self.graph: Optional[JobGraph] = None
        self.source_label: str = ""
        self.l2_cache: dict[tuple[str, bool, bool], dict[str, Any]] = {}
        self.jobs: dict[str, ConvertJob] = {}
        self.allowed_dirs: set[Path] = {self.uploads_dir, self.default_out_dir}
        if self.samples_dir.exists():
            self.allowed_dirs.add(self.samples_dir.resolve())

    def set_graph(self, graph: JobGraph, source_label: str) -> None:
        with self.lock:
            self.graph = graph
            self.source_label = source_label
            self.l2_cache.clear()

    def get_graph(self) -> tuple[Optional[JobGraph], str]:
        with self.lock:
            return self.graph, self.source_label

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
