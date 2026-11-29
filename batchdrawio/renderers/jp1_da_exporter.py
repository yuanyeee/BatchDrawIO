"""Exporter generating JP1/AJS3 - Definition Assistant (DA) Excel (.xlsx) & CSV."""

from __future__ import annotations

import csv
from pathlib import Path

from batchdrawio.ir import EdgeType, JobGraph, JobNode, LEAF_NODE_TYPES, NodeType
from batchdrawio.layout import DEFAULT_X_GAP, DEFAULT_Y_GAP, PADDING_X, PADDING_Y, compute_node_positions
from batchdrawio.xlsx_utils import write_xlsx_rows

DA_ROW1_SECTIONS = [
    "EXPORT時の処理区分指定部",
    "ユニット定義情報部",
    "",
    "",
    "",
    "サイズ",
    "",
    "位置",
    "",
    "ユニット共通定義情報部",
    "",
    "詳細定義情報部",
    "",
    "",
    "連携・待ち合わせ",
    "",
    "移行チェック",
]

DA_ROW2_HEADERS = [
    "区分",
    "ユニット名",
    "上位ユニット完全名",
    "ユニット種別",
    "コメント",
    "横",
    "縦",
    "横",
    "縦",
    "先行ユニット名",
    "接続種別",
    "実行ファイル名",
    "実行先エージェント",
    "開始時刻",
    "待ち合わせ対象ユニット",
    "接続先ジョブネット名",
    "備考(移行チェック)",
]

DA_COL_WIDTHS = [10, 22, 28, 12, 26, 8, 8, 8, 8, 24, 10, 30, 18, 14, 26, 26, 28]


def _to_jp1_ty(node: JobNode) -> str:
    raw_ty = (node.metadata.get("jp1_ty") or "").strip()
    if raw_ty:
        return raw_ty
    if node.node_type == NodeType.GROUP:
        return "g"
    if node.node_type == NodeType.NET:
        return "n"
    if node.node_type == NodeType.RECOVERY:
        return "rp"
    if node.node_type == NodeType.CONDITION:
        tt = (node.metadata.get("trigger_type") or "").upper()
        return "flwj" if "FILE" in tt else "jdj"
    return "pj"


def _to_jp1_parent_path(graph: JobGraph, node: JobNode) -> str:
    """Build a JP1 slash-separated parent path for any node (supporting A-AUTO or JP1 IR)."""
    parts: list[str] = []
    cur_id = node.parent_id
    visited: set[str] = set()
    while cur_id is not None and cur_id not in visited:
        visited.add(cur_id)
        p_node = graph.nodes.get(cur_id)
        if p_node is None:
            break
        parts.append(p_node.name)
        cur_id = p_node.parent_id
    if not parts:
        return ""
    return "/" + "/".join(reversed(parts))


def _to_jp1_full_path(graph: JobGraph, node: JobNode) -> str:
    parent_path = _to_jp1_parent_path(graph, node)
    return f"{parent_path}/{node.name}" if parent_path else f"/{node.name}"


def _compute_da_grid_for_net(graph: JobGraph, net: JobNode) -> tuple[dict[str, tuple[int, int]], int, int]:
    descendants = graph.get_net_descendants(net.id)
    if not descendants:
        return {}, 10, 8

    local_ids = {n.id for n in descendants}
    local_edges = [e for e in graph.edges if e.source_id in local_ids and e.target_id in local_ids]
    pos = compute_node_positions(descendants, local_edges, prefer_native_coords=True)

    coords: dict[str, tuple[int, int]] = {}
    used: set[tuple[int, int]] = set()
    max_gx, max_gy = 10, 8

    for node in sorted(descendants, key=lambda item: (pos[item.id][0], pos[item.id][1], item.name)):
        if node.metadata.get("da_pos_x") and node.metadata.get("da_pos_y"):
            gx = int(node.metadata["da_pos_x"])
            gy = int(node.metadata["da_pos_y"])
        else:
            px, py = pos[node.id]
            gx = max(1, min(100, round((px - PADDING_X) / DEFAULT_X_GAP) + 1))
            gy = max(1, min(100, round((py - PADDING_Y) / DEFAULT_Y_GAP) + 1))

        while (gx, gy) in used and gy < 100:
            gy += 1
        used.add((gx, gy))
        coords[node.id] = (gx, gy)
        max_gx = max(max_gx, gx + 2)
        max_gy = max(max_gy, gy + 2)

    return coords, min(100, max_gx), min(100, max_gy)


def build_da_rows(graph: JobGraph) -> tuple[list[list[str]], dict[str, int]]:
    """Build 2-row-header DA definition rows and migration warning stats."""
    groups = sorted(graph.get_groups(), key=lambda n: n.name)
    nets = sorted(graph.get_nets(), key=lambda n: n.name)

    net_grids: dict[str, tuple[dict[str, tuple[int, int]], int, int]] = {}
    for net in nets:
        net_grids[net.id] = _compute_da_grid_for_net(graph, net)

    incoming_same_net: dict[str, list[tuple[str, str]]] = {}
    incoming_waits: dict[str, list[str]] = {}
    outgoing_conns: dict[str, list[str]] = {}

    for edge in graph.edges:
        src_node = graph.nodes.get(edge.source_id)
        dst_node = graph.nodes.get(edge.target_id)
        if edge.edge_type == EdgeType.CROSS_NET:
            if "コネクタ" in edge.label or (src_node and src_node.metadata.get("jp1_ty") == "nc"):
                target_label = (
                    _to_jp1_full_path(graph, dst_node)
                    if dst_node and dst_node.node_type != NodeType.EXTERNAL
                    else (dst_node.metadata.get("external_path") or dst_node.name if dst_node else edge.target_id)
                )
                outgoing_conns.setdefault(edge.source_id, []).append(target_label)
            else:
                src_label = (
                    _to_jp1_full_path(graph, src_node)
                    if src_node and src_node.node_type != NodeType.EXTERNAL
                    else (src_node.metadata.get("external_path") or src_node.name if src_node else edge.source_id)
                )
                incoming_waits.setdefault(edge.target_id, []).append(src_label)
        else:
            if src_node and dst_node and src_node.parent_id == dst_node.parent_id:
                conn_kind = "con" if edge.edge_type in {EdgeType.CONDITIONAL, EdgeType.RECOVERY} else "seq"
                incoming_same_net.setdefault(edge.target_id, []).append((src_node.name, conn_kind))

    ordered_nodes: list[JobNode] = []
    seen_ids: set[str] = set()

    def add_ordered(node: JobNode) -> None:
        if node.id not in seen_ids:
            seen_ids.add(node.id)
            ordered_nodes.append(node)

    for g in groups:
        add_ordered(g)
    for n in nets:
        add_ordered(n)
        for child in sorted(graph.get_net_descendants(n.id), key=lambda c: c.name):
            if child.node_type in LEAF_NODE_TYPES:
                add_ordered(child)

    rows: list[list[str]] = [DA_ROW1_SECTIONS, DA_ROW2_HEADERS]
    warning_rows = 0
    over30b_count = 0
    wait_warning_count = 0

    for node in ordered_nodes:
        parent_path = _to_jp1_parent_path(graph, node)
        ty_code = _to_jp1_ty(node)
        comment = node.metadata.get("comment") or ""
        size_x = size_y = pos_x = pos_y = ""

        if node.node_type == NodeType.NET:
            _, sx, sy = net_grids.get(node.id, ({}, 10, 8))
            size_x, size_y = str(sx), str(sy)
        elif node.parent_id in net_grids:
            grid_map, _, _ = net_grids[node.parent_id]
            if node.id in grid_map:
                gx, gy = grid_map[node.id]
                pos_x, pos_y = str(gx), str(gy)

        precs = incoming_same_net.get(node.id, [])
        prec_names = "\n".join(name for name, _ in precs)
        conn_types = "\n".join(kind for _, kind in precs)

        waits = "\n".join(incoming_waits.get(node.id, []))
        conns = "\n".join(outgoing_conns.get(node.id, []))

        warnings: list[str] = []
        byte_len = len(node.name.encode("cp932", errors="replace"))
        if byte_len > 30:
            warnings.append(f"ユニット名30B超過({byte_len}B)")
            over30b_count += 1
        if node.node_type == NodeType.NET and waits:
            warnings.append("待ち合わせ条件(PREWAITUSE=yes要確認)")
            wait_warning_count += 1
        if warnings:
            warning_rows += 1

        rows.append([
            "一括",
            node.name,
            parent_path,
            ty_code,
            comment,
            size_x,
            size_y,
            pos_x,
            pos_y,
            prec_names,
            conn_types,
            node.metadata.get("command") or node.metadata.get("trigger_cond") or "",
            node.metadata.get("host") or "",
            node.metadata.get("schedule") or "",
            waits,
            conns,
            "; ".join(warnings),
        ])

    stats = {
        "total_units": len(ordered_nodes),
        "warning_rows": warning_rows,
        "over30b_count": over30b_count,
        "wait_warning_count": wait_warning_count,
    }
    return rows, stats


def render_jp1_da(graph: JobGraph, out_dir: str | Path) -> tuple[Path, Path]:
    """Export JobGraph to JP1/AJS3 - Definition Assistant template format (.xlsx and .csv)."""
    dest_dir = Path(out_dir) / "jp1_da"
    dest_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = dest_dir / "da_definitions.xlsx"
    csv_path = dest_dir / "da_definitions.csv"

    rows, _ = build_da_rows(graph)

    write_xlsx_rows(
        xlsx_path,
        rows,
        sheet_name="定義情報",
        col_widths=DA_COL_WIDTHS,
        header_rows=2,
    )

    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(rows)

    return xlsx_path, csv_path
