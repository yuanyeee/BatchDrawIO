"""Topology diff engine between two JobGraph snapshots (e.g., A-AUTO vs JP1)."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import JobGraph, LEAF_NODE_TYPES, NodeType


@dataclass
class DiffResult:
    added_nodes: list[str]
    removed_nodes: list[str]
    matched_nodes: int
    added_edges: list[tuple[str, str, str]]
    removed_edges: list[tuple[str, str, str]]
    matched_edges: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": {
                "matched_nodes": self.matched_nodes,
                "added_nodes_count": len(self.added_nodes),
                "removed_nodes_count": len(self.removed_nodes),
                "matched_edges": self.matched_edges,
                "added_edges_count": len(self.added_edges),
                "removed_edges_count": len(self.removed_edges),
            },
            "added_nodes": self.added_nodes,
            "removed_nodes": self.removed_nodes,
            "added_edges": [
                {"source": s, "target": t, "type": et} for s, t, et in self.added_edges
            ],
            "removed_edges": [
                {"source": s, "target": t, "type": et} for s, t, et in self.removed_edges
            ],
        }


def load_id_map(id_map_path: Optional[str | Path]) -> dict[str, str]:
    """Load `old_id,new_id` CSV mapping file for A-AUTO -> JP1 comparison."""
    if id_map_path is None:
        return {}
    text = read_text_safe(id_map_path, encoding="auto")
    reader = csv.DictReader(io.StringIO(text))
    mapping: dict[str, str] = {}
    for row in reader:
        old_id = (row.get("old_id") or row.get("OLD_ID") or "").strip()
        new_id = (row.get("new_id") or row.get("NEW_ID") or "").strip()
        if old_id and new_id:
            mapping[old_id] = new_id
    return mapping


def _normalize_id(raw_id: str, id_map: dict[str, str]) -> str:
    if raw_id in id_map:
        return id_map[raw_id]
    # Strip leading slash and normalize group prefix if comparing bare Net/Job names
    parts = [p for p in raw_id.strip("/").split("/") if p]
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    return raw_id.strip("/")


def compare_graphs(
    old_graph: JobGraph,
    new_graph: JobGraph,
    id_map: Optional[dict[str, str]] = None,
) -> DiffResult:
    """Compare nodes and edges between old_graph and new_graph."""
    mapping = id_map or {}
    compare_types = LEAF_NODE_TYPES | {NodeType.NET}

    old_nodes = {
        _normalize_id(nid, mapping)
        for nid, n in old_graph.nodes.items()
        if n.node_type in compare_types
    }
    new_nodes = {
        _normalize_id(nid, {})
        for nid, n in new_graph.nodes.items()
        if n.node_type in compare_types
    }

    old_edges = {
        (
            _normalize_id(e.source_id, mapping),
            _normalize_id(e.target_id, mapping),
            e.edge_type.value,
        )
        for e in old_graph.edges
    }
    new_edges = {
        (
            _normalize_id(e.source_id, {}),
            _normalize_id(e.target_id, {}),
            e.edge_type.value,
        )
        for e in new_graph.edges
    }

    return DiffResult(
        added_nodes=sorted(new_nodes - old_nodes),
        removed_nodes=sorted(old_nodes - new_nodes),
        matched_nodes=len(old_nodes & new_nodes),
        added_edges=sorted(new_edges - old_edges),
        removed_edges=sorted(old_edges - new_edges),
        matched_edges=len(old_edges & new_edges),
    )


def write_diff_report(diff: DiffResult, out_dir: str | Path) -> tuple[Path, Path]:
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    json_path = dest / "diff_report.json"
    json_path.write_text(json.dumps(diff.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        "# トポロジー差分検証レポート（Diff Report）",
        "",
        "## サマリー",
        "",
        f"- **一致ノード数**: {diff.matched_nodes}",
        f"- **追加ノード数（Newのみ）**: {len(diff.added_nodes)}",
        f"- **削除/欠落ノード数（Oldのみ）**: {len(diff.removed_nodes)}",
        f"- **一致エッジ数**: {diff.matched_edges}",
        f"- **追加エッジ数（Newのみ）**: {len(diff.added_edges)}",
        f"- **削除/欠落エッジ数（Oldのみ）**: {len(diff.removed_edges)}",
        "",
    ]

    if diff.removed_nodes:
        md_lines.extend(["## 削除/欠落ノード（Oldのみ）", ""])
        for nid in diff.removed_nodes:
            md_lines.append(f"- `{nid}`")
        md_lines.append("")

    if diff.added_nodes:
        md_lines.extend(["## 追加ノード（Newのみ）", ""])
        for nid in diff.added_nodes:
            md_lines.append(f"- `{nid}`")
        md_lines.append("")

    if diff.removed_edges:
        md_lines.extend([
            "## 削除/欠落エッジ（Oldのみ）",
            "",
            "| Source | Target | Type |",
            "| :--- | :--- | :--- |",
        ])
        for s, t, et in diff.removed_edges:
            md_lines.append(f"| `{s}` | `{t}` | `{et}` |")
        md_lines.append("")

    if diff.added_edges:
        md_lines.extend([
            "## 追加エッジ（Newのみ）",
            "",
            "| Source | Target | Type |",
            "| :--- | :--- | :--- |",
        ])
        for s, t, et in diff.added_edges:
            md_lines.append(f"| `{s}` | `{t}` | `{et}` |")
        md_lines.append("")

    md_path = dest / "diff_report.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return md_path, json_path
