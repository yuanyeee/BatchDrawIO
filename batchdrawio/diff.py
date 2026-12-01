"""Topology diff engine between two JobGraph snapshots.

- cross mode (e.g. A-AUTO vs JP1): ids are matched on their last two path parts.
- same mode (A-AUTO vs A-AUTO, JP1 vs JP1 generations): exact ids, plus changed and moved units.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, LEAF_NODE_TYPES, NodeType


@dataclass
class DiffResult:
    added_nodes: list[str]
    removed_nodes: list[str]
    matched_nodes: int
    added_edges: list[tuple[str, str, str]]
    removed_edges: list[tuple[str, str, str]]
    matched_edges: int
    mode: str = "cross"
    # same mode only: {"id", "name", "node_type", "changes": {field: {"old", "new"}}}
    changed_nodes: list[dict[str, Any]] = field(default_factory=list)
    # same mode only: {"old_id", "new_id", "name", "old_parent", "new_parent"}
    moved_nodes: list[dict[str, Any]] = field(default_factory=list)
    # same mode only: {"source", "target", "type", "old_label", "new_label"}
    changed_edges: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "summary": {
                "matched_nodes": self.matched_nodes,
                "added_nodes_count": len(self.added_nodes),
                "removed_nodes_count": len(self.removed_nodes),
                "changed_nodes_count": len(self.changed_nodes),
                "moved_nodes_count": len(self.moved_nodes),
                "matched_edges": self.matched_edges,
                "added_edges_count": len(self.added_edges),
                "removed_edges_count": len(self.removed_edges),
                "changed_edges_count": len(self.changed_edges),
            },
            "changed_nodes": self.changed_nodes,
            "moved_nodes": self.moved_nodes,
            "changed_edges": self.changed_edges,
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


# Derived/explanatory fields that change whenever their source field changes (noise in a diff).
_IGNORED_META = {
    "status_detail", "exec_class_desc", "ty_desc", "from_jcl_list", "jp1_path", "original_net_id",
    "da_pos_x", "da_pos_y", "da_size_x", "da_size_y",  # JP1-DA box position/size: layout only
}
# Systems whose ids line up, so "auto" treats them as generations of the same thing.
_SYSTEM_FAMILY = {"jp1-da": "jp1"}


def _flat_meta(node: JobNode) -> dict[str, str]:
    out: dict[str, str] = {"name": node.name, "node_type": node.node_type.value}
    for k, v in node.metadata.items():
        if k in _IGNORED_META or v in (None, ""):
            continue
        if isinstance(v, dict):
            for kk, vv in v.items():
                if vv not in (None, ""):
                    out[f"{k}.{kk}"] = json.dumps(vv, ensure_ascii=False) if isinstance(vv, (dict, list)) else str(vv)
        elif isinstance(v, list) and v and all(isinstance(x, dict) and "label" in x for x in v):
            for x in v:
                if x.get("field"):  # JP1-DA column already compared as a top-level field (host, command, ...)
                    continue
                key = f"{k}.{x['label']}"
                n = 2
                while key in out:  # the same attribute can repeat (e.g. several eun=)
                    key, n = f"{k}.{x['label']}#{n}", n + 1
                out[key] = str(x.get("value", ""))
        elif isinstance(v, list):
            out[k] = json.dumps(v, ensure_ascii=False)
        else:
            out[k] = str(v)
    return out


def _field_changes(old: JobNode, new: JobNode) -> dict[str, dict[str, str]]:
    a, b = _flat_meta(old), _flat_meta(new)
    return {k: {"old": a.get(k, ""), "new": b.get(k, "")} for k in sorted(a.keys() | b.keys()) if a.get(k, "") != b.get(k, "")}


def _compare_same_system(old_graph: JobGraph, new_graph: JobGraph, mapping: dict[str, str]) -> DiffResult:
    compare_types = set(NodeType)  # groups and external references are part of a generation too
    old_nodes = {mapping.get(nid, nid): n for nid, n in old_graph.nodes.items() if n.node_type in compare_types}
    new_nodes = {nid: n for nid, n in new_graph.nodes.items() if n.node_type in compare_types}
    old_parent = {k: mapping.get(n.parent_id or "", n.parent_id or "") for k, n in old_nodes.items()}

    added = set(new_nodes) - set(old_nodes)
    removed = set(old_nodes) - set(new_nodes)

    # A unit whose id changed only because it moved (JP1 path, A-AUTO NET/JOB) pairs up by name + type.
    def by_key(ids: set[str], nodes: dict[str, JobNode]) -> dict[tuple[str, str], list[str]]:
        out: dict[tuple[str, str], list[str]] = {}
        for i in ids:
            out.setdefault((nodes[i].name, nodes[i].node_type.value), []).append(i)
        return out

    old_to_new: dict[str, str] = {}
    rem_by, add_by = by_key(removed, old_nodes), by_key(added, new_nodes)
    for key, olds in rem_by.items():
        news = add_by.get(key, [])
        if len(olds) == 1 and len(news) == 1:
            old_to_new[olds[0]] = news[0]
    removed -= set(old_to_new)
    added -= set(old_to_new.values())

    moved: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    pairs = [(i, i) for i in sorted(set(old_nodes) & set(new_nodes))] + sorted(old_to_new.items())
    for oid, nid in pairs:
        o, n = old_nodes[oid], new_nodes[nid]
        new_par = n.parent_id or ""
        if oid != nid or old_parent[oid] != new_par:
            moved.append({"old_id": oid, "new_id": nid, "name": n.name, "old_parent": old_parent[oid], "new_parent": new_par})
        diffs = _field_changes(o, n)
        if diffs:
            changed.append({"id": nid, "name": n.name, "node_type": n.node_type.value, "changes": diffs})

    def edge_key(e: JobEdge, ids: dict[str, str]) -> tuple[str, str, str]:
        s_id, t_id = mapping.get(e.source_id, e.source_id), mapping.get(e.target_id, e.target_id)
        return (ids.get(s_id, s_id), ids.get(t_id, t_id), e.edge_type.value)

    old_labels = {edge_key(e, old_to_new): e.label for e in old_graph.edges}
    new_labels = {(e.source_id, e.target_id, e.edge_type.value): e.label for e in new_graph.edges}
    old_edges, new_edges = set(old_labels), set(new_labels)
    changed_edges = [
        {"source": k[0], "target": k[1], "type": k[2], "old_label": old_labels[k], "new_label": new_labels[k]}
        for k in sorted(old_edges & new_edges)
        if old_labels[k] != new_labels[k]
    ]
    return DiffResult(
        added_nodes=sorted(added),
        removed_nodes=sorted(removed),
        matched_nodes=len(pairs),
        added_edges=sorted(new_edges - old_edges),
        removed_edges=sorted(old_edges - new_edges),
        matched_edges=len(old_edges & new_edges),
        mode="same",
        changed_nodes=changed,
        moved_nodes=moved,
        changed_edges=changed_edges,
    )


def compare_graphs(
    old_graph: JobGraph,
    new_graph: JobGraph,
    id_map: Optional[dict[str, str]] = None,
    mode: str = "auto",
) -> DiffResult:
    """Compare nodes and edges between old_graph and new_graph.

    mode "auto" picks "same" when both graphs come from the same source system, else "cross".
    """
    mapping = id_map or {}
    if mode == "auto":
        fam_old = _SYSTEM_FAMILY.get(old_graph.source_system, old_graph.source_system)
        fam_new = _SYSTEM_FAMILY.get(new_graph.source_system, new_graph.source_system)
        same = fam_old == fam_new and fam_old != "unknown"
        mode = "same" if same else "cross"
    if mode == "same":
        return _compare_same_system(old_graph, new_graph, mapping)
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


def build_diff_overlay(old_graph: JobGraph, new_graph: JobGraph, diff: DiffResult) -> JobGraph:
    """New graph plus the removed units/edges of the old one, each tagged with metadata["diff_status"].

    Status: added / removed / changed / moved / same. Only meaningful for a same-mode diff.
    """
    g = JobGraph.from_dict(new_graph.to_dict())
    g.source_system = new_graph.source_system
    g.metadata["diff"] = diff.to_dict()["summary"]
    changed = {c["id"]: c for c in diff.changed_nodes}
    moved = {m["new_id"]: m for m in diff.moved_nodes}
    added = set(diff.added_nodes)
    for nid, n in g.nodes.items():
        status = "added" if nid in added else "moved" if nid in moved else "changed" if nid in changed else "same"
        n.metadata["diff_status"] = status
        if nid in changed:
            n.metadata["diff_changes"] = "; ".join(
                f"{k}: {v['old']} → {v['new']}" for k, v in changed[nid]["changes"].items()
            )
            n.metadata["diff_fields"] = ", ".join(changed[nid]["changes"])
        if nid in moved:
            n.metadata["diff_moved_from"] = moved[nid]["old_parent"] or moved[nid]["old_id"]

    def add_removed(oid: str) -> None:
        cur: Optional[str] = oid
        while cur and cur not in g.nodes and cur in old_graph.nodes:  # bring missing containers along
            src = old_graph.nodes[cur]
            node = JobNode.from_dict(src.to_dict())
            node.metadata["diff_status"] = "removed"
            g.add_node(node)
            cur = src.parent_id

    for oid in diff.removed_nodes:
        add_removed(oid)
    added_edges = set(diff.added_edges)
    relabeled = {(c["source"], c["target"], c["type"]): c["old_label"] for c in diff.changed_edges}
    for e in g.edges:
        key = (e.source_id, e.target_id, e.edge_type.value)
        e.metadata["diff_status"] = "added" if key in added_edges else "changed" if key in relabeled else "same"
        if key in relabeled:
            e.metadata["diff_old_label"] = relabeled[key]
    for s_id, t_id, et in diff.removed_edges:
        if s_id in g.nodes and t_id in g.nodes:
            g.edges.append(JobEdge(s_id, t_id, EdgeType(et), metadata={"diff_status": "removed"}))
    return g


def _md(value: Any) -> str:
    """Make a value safe inside a Markdown table cell."""
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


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

    if diff.mode == "same":
        md_lines[7:7] = [  # right after the node counts in the summary
            f"- **変更ノード数（属性変更）**: {len(diff.changed_nodes)}",
            f"- **移動ノード数（所属変更）**: {len(diff.moved_nodes)}",
            f"- **ラベル変更エッジ数**: {len(diff.changed_edges)}",
        ]
        if diff.moved_nodes:
            md_lines.extend(["## 移動ノード（所属グループ／ネットの変更）", "", "| ユニット | 移動前 | 移動後 |", "| :--- | :--- | :--- |"])
            for m in diff.moved_nodes:
                md_lines.append(f"| `{_md(m['new_id'])}` | `{_md(m['old_parent'] or m['old_id'])}` | `{_md(m['new_parent'])}` |")
            md_lines.append("")
        if diff.changed_nodes:
            md_lines.extend(["## 変更ノード（属性の変更）", "", "| ユニット | 項目 | 変更前 | 変更後 |", "| :--- | :--- | :--- | :--- |"])
            for c in diff.changed_nodes:
                for k, v in c["changes"].items():
                    md_lines.append(f"| `{_md(c['id'])}` | {_md(k)} | {_md(v['old'])} | {_md(v['new'])} |")
            md_lines.append("")
        if diff.changed_edges:
            md_lines.extend(["## ラベル変更エッジ", "", "| Source | Target | Type | 変更前 | 変更後 |", "| :--- | :--- | :--- | :--- | :--- |"])
            for c in diff.changed_edges:
                md_lines.append(f"| `{_md(c['source'])}` | `{_md(c['target'])}` | `{c['type']}` | {_md(c['old_label'])} | {_md(c['new_label'])} |")
            md_lines.append("")
        # Flat change list for Excel / Google Sheets reviewers (BOM so Excel reads it as UTF-8).
        rows = [["種別", "ID", "項目", "変更前", "変更後"]]
        rows += [["追加", nid, "", "", ""] for nid in diff.added_nodes]
        rows += [["削除", nid, "", "", ""] for nid in diff.removed_nodes]
        rows += [["移動", m["new_id"], "所属", m["old_parent"] or m["old_id"], m["new_parent"]] for m in diff.moved_nodes]
        rows += [["変更", c["id"], k, v["old"], v["new"]] for c in diff.changed_nodes for k, v in c["changes"].items()]
        rows += [["エッジ追加", f"{s_id} -> {t_id}", et, "", ""] for s_id, t_id, et in diff.added_edges]
        rows += [["エッジ削除", f"{s_id} -> {t_id}", et, "", ""] for s_id, t_id, et in diff.removed_edges]
        rows += [["エッジ変更", f"{c['source']} -> {c['target']}", "ラベル", c["old_label"], c["new_label"]] for c in diff.changed_edges]
        with (dest / "diff_changes.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            csv.writer(fh).writerows(rows)

    md_path = dest / "diff_report.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return md_path, json_path
