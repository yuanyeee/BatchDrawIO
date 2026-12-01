"""Thread-safe application state and caches for BatchDrawIO GUI."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import threading
import time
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


_WORK_PREFIX = "batchdrawio_gui_"
_ALIVE_MARKER = ".alive"  # touched while a server runs; stale work dirs of crashed runs get removed
_STALE_SECONDS = 24 * 3600


def default_output_root() -> Path:
    """Where conversions go when no output folder is given: a folder that survives the GUI."""
    env = os.environ.get("BATCHDRAWIO_OUTPUT_DIR")
    if env:
        return Path(env)
    docs = Path.home() / "Documents"
    return (docs if docs.is_dir() else Path.home()) / "BatchDrawIO_output"


def sweep_stale_work_dirs(now: Optional[float] = None, base: Optional[Path] = None) -> list[Path]:
    """Remove work dirs left by GUI runs that ended without cleanup (closed console, crash)."""
    now = now or time.time()
    removed: list[Path] = []
    for d in Path(base or tempfile.gettempdir()).glob(f"{_WORK_PREFIX}*"):
        # The temp dir can be shared: only delete real directories this user made, never through a
        # link or junction someone planted under our prefix (that would delete the link's target).
        try:
            st = d.lstat()
            if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode) or _is_junction(d):
                continue
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                continue
            marker = d / _ALIVE_MARKER
            last = marker.lstat().st_mtime if marker.exists() else st.st_mtime
        except OSError:
            continue
        if now - last > _STALE_SECONDS:
            shown = d.resolve()  # long path form for the caller (temp may be an 8.3 short name); d is not a link
            shutil.rmtree(d, ignore_errors=True)  # the unresolved path; rmtree does not follow links inside
            removed.append(shown)
    return removed


def _is_junction(p: Path) -> bool:
    """Windows directory junctions are not reported by S_ISLNK."""
    check = getattr(os.path, "isjunction", None)  # Python 3.12+
    if check is not None:
        return bool(check(p))
    attrs = getattr(p.lstat(), "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


class GuiState:
    """Shared thread-safe state across HTTP handler threads and background workers."""

    def __init__(self, repo_root: Optional[Path] = None, output_root: Optional[Path] = None) -> None:
        self.lock = threading.RLock()
        default_root = getattr(sys, "_MEIPASS", None)
        self.repo_root = (
            repo_root or (Path(default_root) if default_root else Path(__file__).resolve().parent.parent.parent)
        ).resolve()
        self.samples_dir = self.repo_root / "samples"
        sweep_stale_work_dirs()
        # Uploaded definition files (possibly production data) live only in this temp dir,
        # which cleanup() removes when the server stops.
        self.work_dir = Path(tempfile.mkdtemp(prefix=_WORK_PREFIX)).resolve()
        self.uploads_dir = (self.work_dir / "uploads").resolve()
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self._last_beat = 0.0
        self.heartbeat()
        # Results go to a lasting folder, so removing the temp dir never deletes them.
        self.default_out_dir = Path(output_root or default_output_root()).resolve()
        self.default_out_dir.mkdir(parents=True, exist_ok=True)

        # One loaded graph per workspace (= browser window); "prev" keeps the one it replaced
        # so a window can diff its latest load against the previous one.
        self.workspaces: dict[str, dict[str, Any]] = {}
        self.l2_cache: dict[tuple[Any, ...], dict[str, Any]] = {}  # keys start with the workspace id
        self.jobs: dict[str, ConvertJob] = {}
        self.allowed_dirs: set[Path] = {self.uploads_dir, self.default_out_dir}
        if self.samples_dir.exists():
            self.allowed_dirs.add(self.samples_dir.resolve())

    def heartbeat(self) -> None:
        """Mark the work dir as in use (at most every 10 minutes) so other launches don't sweep it."""
        now = time.time()
        if now - self._last_beat < 600:
            return
        self._last_beat = now
        try:
            (self.work_dir / _ALIVE_MARKER).touch()
        except OSError:
            pass

    def cleanup(self) -> None:
        """Delete the temp work dir (uploads); output folders are elsewhere and stay."""
        shutil.rmtree(self.work_dir, ignore_errors=True)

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
