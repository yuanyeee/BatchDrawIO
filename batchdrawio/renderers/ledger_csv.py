"""Google Sheets / Excel compatible ledger CSV exporter (utf-8-sig)."""

from __future__ import annotations

import csv
from pathlib import Path

from batchdrawio.ir import LEAF_NODE_TYPES, JobGraph

LEDGER_HEADERS = [
    "Source_System",
    "Group_ID",
    "Net_ID",
    "Net_Name",
    "Job_ID",
    "Job_Name",
    "Node_Type",
    "Command",
    "Host",
    "Schedule",
    "Preceding_IDs",
    "Succeeding_IDs",
    "Orphan_Flag",
    "Comment",
    # Columns reserved for business metadata & migration tracking in Google Sheets
    "SLA_Deadline",
    "Owner_Dept",
    "Owner_Person",
    "Recovery_Rule",
    "JP1_Target_Name",
    "Migration_Status",
]


def render_ledger_csv(graph: JobGraph, out_path: str | Path) -> Path:
    """Export all leaf jobs to a BOM-UTF-8 CSV ready for Excel / Google Sheets import."""
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    orphans = set(graph.detect_orphan_jobs())
    preds: dict[str, list[str]] = {}
    succs: dict[str, list[str]] = {}
    for edge in graph.edges:
        preds.setdefault(edge.target_id, []).append(edge.source_id)
        succs.setdefault(edge.source_id, []).append(edge.target_id)

    leaf_nodes = sorted(
        [n for n in graph.nodes.values() if n.node_type in LEAF_NODE_TYPES],
        key=lambda n: n.id,
    )

    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(LEDGER_HEADERS)
        for node in leaf_nodes:
            parent_net = graph.nodes.get(node.parent_id) if node.parent_id else None
            group_id = graph.get_ancestor_group_id(node.id) or ""
            net_id = parent_net.id if parent_net else ""
            net_name = parent_net.name if parent_net else ""
            schedule = (
                node.metadata.get("schedule")
                or (parent_net.metadata.get("schedule") if parent_net else "")
                or ""
            )
            writer.writerow([
                graph.source_system,
                group_id,
                net_id,
                net_name,
                node.id,
                node.name,
                node.node_type.value,
                node.metadata.get("command") or node.metadata.get("trigger_cond") or "",
                node.metadata.get("host") or "",
                schedule,
                "; ".join(preds.get(node.id, [])),
                "; ".join(succs.get(node.id, [])),
                "ORPHAN" if node.id in orphans else "",
                node.metadata.get("comment") or "",
                "",
                "",
                "",
                "",
                "",
                "旧マスタ(*)" if node.metadata.get("old_master") else ("削除まち" if node.metadata.get("pending_delete") else "未着手"),
            ])

    return dest
