"""Local REST API handlers for BatchDrawIO GUI (zero external dependencies)."""

from __future__ import annotations

import base64
import datetime
import csv
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from batchdrawio import __version__
from batchdrawio.diff import build_diff_overlay, compare_graphs, load_id_map, write_diff_report
from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.gui.state import GuiState, _is_junction
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, LEAF_NODE_TYPES, NodeType
from batchdrawio.layout import (
    DEFAULT_NODE_HEIGHT,
    DEFAULT_NODE_WIDTH,
    compute_node_positions,
)
from batchdrawio.parsers import parse_aauto_csv, parse_jp1_da, parse_jp1_file
from batchdrawio.renderers import render_drawio, render_jp1_da, render_ledger_csv, render_mermaid
from batchdrawio.renderers.drawio import compute_nested_layout, write_diff_drawio
from batchdrawio.renderers.jp1_da_exporter import build_da_rows
from batchdrawio.renderers.mermaid import (
    _escape_label,
    _format_edge,
    _format_node_decl,
    render_nested_mermaid,
    safe_mermaid_id,
)
from batchdrawio.xlsx_utils import list_xlsx_sheets


def _json_resp(status: int, payload: Any) -> tuple[int, str, bytes, dict[str, str]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return status, "application/json; charset=utf-8", data, {}


def _has_tkinter() -> bool:
    try:
        import tkinter  # noqa: F401
        return True
    except Exception:
        return False


def _resolve_owning_net(graph: JobGraph, node_id: str) -> Optional[str]:
    cur = graph.nodes.get(node_id)
    visited: set[str] = set()
    while cur is not None and cur.id not in visited:
        visited.add(cur.id)
        if cur.node_type in {NodeType.NET, NodeType.EXTERNAL}:
            return cur.id
        if cur.parent_id is None:
            return None
        cur = graph.nodes.get(cur.parent_id)
    return None


def _resolve_root_net(graph: JobGraph, node_id: str) -> Optional[str]:
    cur = graph.nodes.get(node_id)
    visited: set[str] = set()
    top_net: Optional[str] = None
    while cur is not None and cur.id not in visited:
        visited.add(cur.id)
        if cur.node_type == NodeType.EXTERNAL:
            return cur.id
        if cur.node_type == NodeType.NET:
            top_net = cur.id
        if cur.parent_id is None:
            break
        cur = graph.nodes.get(cur.parent_id)
    return top_net


def _is_deprecated_node(node: Optional[JobNode]) -> bool:
    return bool(node and (node.metadata.get("old_master") or node.metadata.get("pending_delete")))


def _parse_source(
    source: str,
    input_path: str,
    jobs_path: Optional[str] = None,
    sheet_name: Optional[str] = None,
    mapping_path: Optional[str] = None,
    encoding: str = "auto",
    include_old_master: bool = True,
) -> JobGraph:
    if source == "jp1":
        return parse_jp1_file(input_path, encoding=encoding)
    if source == "jp1-da":
        return parse_jp1_da(input_path, sheet_name=sheet_name or None, mapping_path=mapping_path or None, encoding=encoding)
    if source == "aauto":
        return parse_aauto_csv(
            networks_csv=input_path,
            jobs_csv=jobs_path or None,
            mapping_path=mapping_path or None,
            encoding=encoding,
            include_old_master=include_old_master,
        )
    if source == "ir":
        return JobGraph.from_json(read_text_safe(input_path, encoding="utf-8"))
    raise ValueError(f"未対応の入力種別です: {source}")


def _load_sample_graph(sample_name: str, state: GuiState) -> tuple[JobGraph, str, dict[str, str]]:
    from batchdrawio.cli import generate_synthetic_demo

    s_dir = state.samples_dir
    def _require_files(*paths: Path) -> None:
        missing = [p.name for p in paths if not p.exists()]
        if missing:
            raise FileNotFoundError(
                f"サンプルファイルが見つかりません（{', '.join(missing)}）。"
                "pip インストール環境では「大規模デモ (1,200ジョブ)」またはローカルファイルを指定してください。"
            )

    if sample_name == "jp1":
        p = s_dir / "jp1_sample.ajs"
        _require_files(p)
        return parse_jp1_file(p), "サンプル: JP1 ajsprint (jp1_sample.ajs)", {"source": "jp1", "input": str(p)}
    if sample_name == "jp1-da":
        p = s_dir / "jp1_da_sample.xlsx"
        _require_files(p)
        return parse_jp1_da(p), "サンプル: JP1-DA Excel (jp1_da_sample.xlsx)", {"source": "jp1-da", "input": str(p)}
    if sample_name == "aauto":
        pn = s_dir / "aauto_networks.csv"
        pj = s_dir / "aauto_jobs.csv"
        _require_files(pn, pj)
        return parse_aauto_csv(pn, pj), "サンプル: A-AUTO CSV (販売管理・経理会計)", {
            "source": "aauto",
            "input": str(pn),
            "jobs": str(pj),
        }
    if sample_name == "demo-1200":
        demo_dir = state.uploads_dir / "demo_1200"
        net_csv = demo_dir / "demo_networks.csv"
        job_csv = demo_dir / "demo_jobs.csv"
        if not net_csv.exists() or not job_csv.exists():
            net_csv, job_csv, _ = generate_synthetic_demo(demo_dir, nets=40, jobs_per_net=30)
        return parse_aauto_csv(net_csv, job_csv), "大規模デモ: A-AUTO 1,200ジョブ (40 Nets × 30 Jobs)", {
            "source": "aauto",
            "input": str(net_csv),
            "jobs": str(job_csv),
        }
    raise ValueError(f"不明なサンプル名です: {sample_name}")


def _build_l1_payload(graph: JobGraph, hide_deprecated: bool = False) -> dict[str, Any]:
    groups = sorted(graph.get_groups(), key=lambda n: n.name)
    nets = [
        n for n in sorted(graph.get_root_nets(), key=lambda n: n.name)
        if not (hide_deprecated and _is_deprecated_node(n))
    ]
    visible_net_ids = {n.id for n in nets}
    externals = sorted(
        [n for n in graph.nodes.values() if n.node_type == NodeType.EXTERNAL],
        key=lambda n: n.name,
    )

    nets_by_group: dict[Optional[str], list[JobNode]] = {}
    for net in nets:
        gid = graph.get_ancestor_group_id(net.id)
        nets_by_group.setdefault(gid, []).append(net)

    l1_edges: list[dict[str, Any]] = []
    raw_l1_edges: list[JobEdge] = []
    seen_l1: set[tuple[str, str, str]] = set()
    l1_diff: dict[tuple[str, str, str], set[str]] = {}
    for e in graph.edges:
        s_net = _resolve_root_net(graph, e.source_id)
        t_net = _resolve_root_net(graph, e.target_id)
        if not (s_net and t_net and s_net != t_net):
            continue
        if e.metadata.get("diff_status"):
            l1_diff.setdefault((s_net, t_net, e.label), set()).add(str(e.metadata["diff_status"]))
        if hide_deprecated:
            sn = graph.nodes.get(s_net)
            tn = graph.nodes.get(t_net)
            if _is_deprecated_node(sn) or _is_deprecated_node(tn):
                continue
        if (s_net not in visible_net_ids and graph.nodes.get(s_net) not in externals) or (
            t_net not in visible_net_ids and graph.nodes.get(t_net) not in externals
        ):
            continue
        key = (s_net, t_net, e.label)
        if key not in seen_l1:
            seen_l1.add(key)
            edge_obj = JobEdge(source_id=s_net, target_id=t_net, edge_type=EdgeType.CROSS_NET, label=e.label)
            raw_l1_edges.append(edge_obj)
            is_dep_edge = _is_deprecated_node(graph.nodes.get(s_net)) or _is_deprecated_node(graph.nodes.get(t_net))
            l1_edges.append({
                "source_id": s_net,
                "target_id": t_net,
                "edge_type": EdgeType.CROSS_NET.value,
                "label": e.label,
                "deprecated": is_dep_edge,
                "key": key,
            })
    for item in l1_edges:
        st = l1_diff.get(item.pop("key"), set())
        # all underlying edges added/removed -> same status; any other mix with a change -> changed
        status = next(iter(st)) if len(st) == 1 else ("changed" if st - {"same"} else "same")
        if st and status != "same":
            item["metadata"] = {"diff_status": status}

    group_boxes: list[dict[str, Any]] = []
    net_boxes: list[dict[str, Any]] = []

    cols = 3 if len(groups) >= 6 else 2
    cur_col_y = [40] * cols
    col_x_start = [40 + c * 460 for c in range(cols)]
    group_idx = 0

    for grp in groups:
        grp_nets = nets_by_group.get(grp.id, [])
        if not grp_nets:
            continue
        col = group_idx % cols
        group_idx += 1
        gx = col_x_start[col]
        gy = cur_col_y[col]

        sub_pos = compute_node_positions(grp_nets, raw_l1_edges, prefer_native_coords=False)
        max_rx = max((x + DEFAULT_NODE_WIDTH for x, _ in sub_pos.values()), default=240) + 30
        max_ry = max((y + DEFAULT_NODE_HEIGHT for _, y in sub_pos.values()), default=120) + 30
        gw = max(380, max_rx)
        gh = max(140, max_ry)

        group_boxes.append({
            "id": grp.id,
            "name": grp.name,
            "x": gx,
            "y": gy,
            "width": gw,
            "height": gh,
        })

        for net in grp_nets:
            nx, ny = sub_pos[net.id]
            net_boxes.append({
                "id": net.id,
                "name": net.name,
                "node_type": NodeType.NET.value,
                "group_id": grp.id,
                "x": gx + nx,
                "y": gy + ny,
                "width": DEFAULT_NODE_WIDTH,
                "height": DEFAULT_NODE_HEIGHT,
                "child_count": len(graph.get_net_descendants(net.id)),
                "metadata": net.metadata,
            })
        cur_col_y[col] = gy + gh + 40

    bottom_y = max(cur_col_y) if cur_col_y else 40
    ungrouped = nets_by_group.get(None, [])
    if ungrouped:
        pos = compute_node_positions(ungrouped, raw_l1_edges, prefer_native_coords=False)
        for net in ungrouped:
            nx, ny = pos[net.id]
            net_boxes.append({
                "id": net.id,
                "name": net.name,
                "node_type": NodeType.NET.value,
                "group_id": None,
                "x": nx,
                "y": bottom_y + ny,
                "width": DEFAULT_NODE_WIDTH,
                "height": DEFAULT_NODE_HEIGHT,
                "child_count": len(graph.get_net_descendants(net.id)),
                "metadata": net.metadata,
            })
        bottom_y += max((y for _, y in pos.values()), default=100) + 120

    ext_boxes: list[dict[str, Any]] = []
    for idx, ext in enumerate(externals):
        ex = 40 + (idx % 5) * 200
        ey = bottom_y + (idx // 5) * 90
        ext_boxes.append({
            "id": ext.id,
            "name": ext.name,
            "node_type": NodeType.EXTERNAL.value,
            "x": ex,
            "y": ey,
            "width": DEFAULT_NODE_WIDTH,
            "height": DEFAULT_NODE_HEIGHT,
            "metadata": ext.metadata,
        })

    return {
        "groups": group_boxes,
        "nets": net_boxes,
        "externals": ext_boxes,
        "edges": l1_edges,
    }


def _layout_l2_neighbors(
    graph: JobGraph,
    net_id: str,
    edges: list[JobEdge],
    local_ids: set[str],
    container_w: int,
    container_h: int,
) -> tuple[int, list[dict[str, Any]], dict[tuple[str, str], list[list[int]]]]:
    """Place L2 neighbor nets: upstream-only on the left, the rest on the right, wrapped into columns.

    Returns the net frame's x, the neighbor boxes, and bus routes for edges attached to the net frame
    (they run through the gap beside the net, a corridor above the boxes and the gap before each column).
    """
    upstream_ids: set[str] = set()
    downstream_ids: set[str] = set()
    for e in edges:
        if e.source_id not in local_ids and e.source_id != net_id:
            upstream_ids.add(e.source_id)
        if e.target_id not in local_ids and e.target_id != net_id:
            downstream_ids.add(e.target_id)
    left_ids = sorted(upstream_ids - downstream_ids)
    right_ids = sorted((upstream_ids | downstream_ids) - set(left_ids))
    col_step = DEFAULT_NODE_WIDTH + 60
    rows = max(3, (container_h - 20) // 90, math.ceil(math.sqrt(2 * max(len(left_ids), len(right_ids), 1))))
    left_cols = math.ceil(len(left_ids) / rows)
    container_x = 40 + left_cols * col_step if left_ids else 40  # 60px gap each side, like the right
    net_right = container_x + container_w
    bus_y = 24  # corridor above every box

    place: dict[str, tuple[int, int, int, str]] = {}  # id -> (x, y, column, side)
    for idx, nid in enumerate(left_ids):
        col, row = divmod(idx, rows)
        place[nid] = (container_x - 60 - DEFAULT_NODE_WIDTH - col * col_step, 52 + row * 90, col, "left")
    for idx, nid in enumerate(right_ids):
        col, row = divmod(idx, rows)
        place[nid] = (net_right + 60 + col * col_step, 52 + row * 90, col, "right")

    boxes = [
        {
            "id": nid,
            "name": graph.nodes[nid].name,
            "node_type": NodeType.EXTERNAL.value,
            "x": px,
            "y": py,
            "width": DEFAULT_NODE_WIDTH,
            "height": DEFAULT_NODE_HEIGHT,
            "metadata": graph.nodes[nid].metadata,
        }
        for nid, (px, py, _, _) in place.items()
        if nid in graph.nodes
    ]

    def bus_points(nid: str) -> list[list[int]]:
        px, py, col, side = place[nid]
        ty = py + DEFAULT_NODE_HEIGHT // 2
        # Meet the frame's side (below its title bar) level with the neighbor when possible: a straight line.
        body_top, body_bottom = 40 + 40, 40 + container_h - 15
        sy = min(max(ty, body_top), body_bottom) if col == 0 else body_top
        if side == "right":
            sx, near, trunk, tx = net_right, net_right + 30, px - 30, px
        else:
            sx, near, trunk, tx = container_x, container_x - 30, px + DEFAULT_NODE_WIDTH + 30, px + DEFAULT_NODE_WIDTH
        pts = [(sx, sy), (near, sy)]
        if col > 0:
            pts += [(near, bus_y), (trunk, bus_y)]
        pts += [(trunk, ty), (tx, ty)]
        out: list[list[int]] = []
        for p in pts:  # drop repeats and collinear middles so the SVG path has no zero-length bends
            if out and list(p) == out[-1]:
                continue
            if len(out) >= 2 and (out[-2][0] == out[-1][0] == p[0] or out[-2][1] == out[-1][1] == p[1]):
                out[-1] = list(p)
            else:
                out.append(list(p))
        return out

    routes: dict[tuple[str, str], list[list[int]]] = {}
    for e in edges:
        if e.source_id == net_id and e.target_id in place:
            routes[(e.source_id, e.target_id)] = bus_points(e.target_id)
        elif e.target_id == net_id and e.source_id in place:
            routes[(e.source_id, e.target_id)] = bus_points(e.source_id)[::-1]
    return container_x, boxes, routes


def _build_l2_payload(
    graph: JobGraph,
    net_id: str,
    hide_recovery: bool,
    hide_deprecated: bool = False,
) -> dict[str, Any]:
    net = graph.nodes.get(net_id)
    if net is None or net.node_type != NodeType.NET:
        raise KeyError(f"ジョブネット/ネットワークが見つかりません: {net_id}")

    net_is_dep = _is_deprecated_node(net)
    descendants = graph.get_children(net.id)
    if hide_recovery:
        descendants = [n for n in descendants if n.node_type != NodeType.RECOVERY]
    if hide_deprecated and not net_is_dep:
        descendants = [n for n in descendants if not _is_deprecated_node(n)]

    local_ids = {n.id for n in descendants}
    relevant_edges: list[JobEdge] = []
    neighbor_ids: set[str] = set()
    for edge in graph.edges:
        if hide_recovery and edge.edge_type == EdgeType.RECOVERY:
            continue
        # Net-level dependencies (A-AUTO links nets, not jobs) attach to the container itself.
        touches_net = (edge.source_id == net.id) != (edge.target_id == net.id)
        if edge.source_id in local_ids or edge.target_id in local_ids or touches_net:
            s_node = graph.nodes.get(edge.source_id)
            t_node = graph.nodes.get(edge.target_id)
            if hide_recovery and (
                (s_node and s_node.node_type == NodeType.RECOVERY)
                or (t_node and t_node.node_type == NodeType.RECOVERY)
            ):
                continue
            if hide_deprecated and not net_is_dep and (
                (edge.source_id not in local_ids and _is_deprecated_node(s_node))
                or (edge.target_id not in local_ids and _is_deprecated_node(t_node))
            ):
                continue
            relevant_edges.append(edge)
            if edge.source_id not in local_ids and edge.source_id != net.id:
                neighbor_ids.add(edge.source_id)
            if edge.target_id not in local_ids and edge.target_id != net.id:
                neighbor_ids.add(edge.target_id)

    pos = compute_node_positions(descendants, relevant_edges, prefer_native_coords=True)
    container_w = max(420, max((x + DEFAULT_NODE_WIDTH for x, _ in pos.values()), default=360) + 50)
    container_h = max(232, max((y + DEFAULT_NODE_HEIGHT for _, y in pos.values()), default=160) + 62)
    container_x, ext_nodes_out, bus_routes = _layout_l2_neighbors(
        graph, net.id, relevant_edges, local_ids, container_w, container_h
    )

    nodes_out: list[dict[str, Any]] = []
    for n in descendants:
        nx, ny = pos[n.id]
        nodes_out.append({
            "id": n.id,
            "name": n.name,
            "node_type": n.node_type.value,
            "x": container_x + nx,
            "y": 52 + ny,
            "width": DEFAULT_NODE_WIDTH,
            "height": DEFAULT_NODE_HEIGHT,
            "child_count": len(graph.get_children(n.id)) if n.node_type == NodeType.NET else 0,
            "metadata": n.metadata,
        })

    parent_node = graph.nodes.get(net.parent_id) if net.parent_id else None
    parent_net_id = parent_node.id if (parent_node and parent_node.node_type == NodeType.NET) else None

    edges_out = []
    for e in relevant_edges:
        ed = e.to_dict()
        if (e.source_id, e.target_id) in bus_routes:
            ed["points"] = bus_routes[(e.source_id, e.target_id)]
        ed["deprecated"] = (
            net_is_dep
            or _is_deprecated_node(graph.nodes.get(e.source_id))
            or _is_deprecated_node(graph.nodes.get(e.target_id))
        )
        edges_out.append(ed)

    # Build Mermaid snippet for AI copy / preview
    mmd_lines = [
        "flowchart LR",
        "    classDef subnet fill:#e1d5e7,stroke:#9673a6;",
        "    classDef deprecated fill:#e5e7eb,stroke:#6b7280,color:#4b5563,stroke-dasharray: 5 3;",
        "    classDef recovery fill:#f8cecc,stroke:#b85450,stroke-dasharray: 4 2;",
        "    classDef condition fill:#fff2cc,stroke:#d6b656;",
        "    classDef external fill:#f5f5f5,stroke:#666,stroke-dasharray: 5 5;",
    ]
    for n in sorted(descendants, key=lambda item: item.name):
        mmd_lines.append(_format_node_decl(n))
    for nid in sorted(neighbor_ids):
        if nid in graph.nodes:
            mmd_lines.append(
                f'    {safe_mermaid_id(nid)}["{_escape_label(graph.nodes[nid].name)} (External)"]:::external'
            )
    if any(net.id in (e.source_id, e.target_id) for e in relevant_edges):
        mmd_lines.append(f'    {safe_mermaid_id(net.id)}[["{_escape_label(net.name)}（このネット全体）"]]:::subnet')
    for e in relevant_edges:
        mmd_lines.append(_format_edge(e))

    return {
        "net": {
            "id": net.id,
            "name": net.name,
            "parent_net_id": parent_net_id,
            "x": container_x,
            "y": 40,
            "width": container_w,
            "height": container_h,
            "metadata": net.metadata,
        },
        "nodes": nodes_out,
        "external_nodes": ext_nodes_out,
        "edges": edges_out,
        "mermaid": "\n".join(mmd_lines),
    }


def _build_nested_payload(
    graph: JobGraph,
    root_id: Optional[str],
    hide_recovery: bool,
    hide_deprecated: bool,
    only_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    layout = compute_nested_layout(
        graph, hide_recovery=hide_recovery, hide_deprecated=hide_deprecated, root_id=root_id, only_ids=only_ids
    )
    containers: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    for b in layout["boxes"]:
        n: JobNode = b["node"]
        item = {
            "id": n.id,
            "name": n.name,
            "node_type": n.node_type.value,
            "parent_id": b["parent_id"],
            "x": b["x"],
            "y": b["y"],
            "width": b["width"],
            "height": b["height"],
            "metadata": n.metadata,
            "deprecated": b["deprecated"],
            "child_count": b["child_count"],
        }
        if b["header"]:
            item["header"] = b["header"]
            item["depth"] = b["depth"]
            containers.append(item)
        else:
            nodes.append(item)
    edges = [
        {
            **r["edge"].to_dict(),
            "points": [list(p) for p in r["points"]],
            "deprecated": r["deprecated"],
        }
        for r in layout["edges"]
    ]
    root = graph.nodes.get(root_id) if root_id else None
    return {
        "root": {"id": root.id, "name": root.name, "parent_id": root.parent_id} if root else None,
        "containers": containers,
        "nodes": nodes,
        "edges": edges,
        "width": layout["width"],
        "height": layout["height"],
        "mermaid": render_nested_mermaid(
            graph, root_id=root_id, hide_recovery=hide_recovery, hide_deprecated=hide_deprecated
        ),
    }


def _ancestor_nets(graph: JobGraph, node_id: str) -> list[str]:
    result: list[str] = []
    cur = graph.nodes.get(node_id)
    visited: set[str] = set()
    while cur is not None and cur.id not in visited:
        visited.add(cur.id)
        if cur.node_type in {NodeType.NET, NodeType.EXTERNAL}:
            result.append(cur.id)
        if cur.parent_id is None:
            break
        cur = graph.nodes.get(cur.parent_id)
    return result


def _compute_impact(graph: JobGraph, start_id: str, direction: str) -> dict[str, Any]:
    if start_id not in graph.nodes:
        raise KeyError(f"ノードが見つかりません: {start_id}")

    outgoing: dict[str, list[JobEdge]] = {}
    incoming: dict[str, list[JobEdge]] = {}
    for e in graph.edges:
        outgoing.setdefault(e.source_id, []).append(e)
        incoming.setdefault(e.target_id, []).append(e)

    children: dict[str, list[str]] = {}
    for n in graph.nodes.values():
        if n.parent_id:
            children.setdefault(n.parent_id, []).append(n.id)

    def with_descendants(nid: str) -> list[str]:
        out, stack, seen = [], [nid], set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            out.append(cur)
            stack.extend(children.get(cur, []))
        return out

    seed_ids: set[str] = set(with_descendants(start_id)) if graph.nodes[start_id].node_type == NodeType.NET else {start_id}

    up_nodes: set[str] = set()
    down_nodes: set[str] = set()
    hi_edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()

    def walk(edges_by: dict[str, list[JobEdge]], dir_label: str, found: set[str]) -> None:
        # A job also inherits the dependencies of every net it sits in (A-AUTO links nets, not jobs),
        # and reaching a net means reaching all of its jobs.
        visited = set(seed_ids)
        q = deque(sorted(seed_ids))
        while q:
            cur = q.popleft()
            for via in dict.fromkeys([cur, *_ancestor_nets(graph, cur)]):
                for e in edges_by.get(via, []):
                    key = (e.source_id, e.target_id, e.edge_type.value, dir_label)
                    if key not in seen_edges:
                        seen_edges.add(key)
                        hi_edges.append({
                            "source_id": e.source_id,
                            "target_id": e.target_id,
                            "edge_type": e.edge_type.value,
                            "direction": dir_label,
                        })
                    nxt = e.source_id if dir_label == "up" else e.target_id
                    for nid in with_descendants(nxt):
                        if nid not in visited:
                            visited.add(nid)
                            found.add(nid)
                            q.append(nid)

    if direction in {"up", "both"}:
        walk(incoming, "up", up_nodes)
    if direction in {"down", "both"}:
        walk(outgoing, "down", down_nodes)

    start_root_net = _resolve_root_net(graph, start_id)

    up_nets: set[str] = set()
    for nid in up_nodes:
        for anc in _ancestor_nets(graph, nid):
            if anc != start_id and anc != start_root_net:
                up_nets.add(anc)

    down_nets: set[str] = set()
    for nid in down_nodes:
        for anc in _ancestor_nets(graph, nid):
            if anc != start_id and anc != start_root_net:
                down_nets.add(anc)

    affected_nets: set[str] = set()
    for nid in up_nodes | down_nodes | {start_id}:
        affected_nets.update(_ancestor_nets(graph, nid))

    l1_highlight_edges: list[dict[str, str]] = []
    seen_l1_hi: set[tuple[str, str, str]] = set()
    for he in hi_edges:
        sr = _resolve_root_net(graph, he["source_id"])
        tr = _resolve_root_net(graph, he["target_id"])
        if sr and tr and sr != tr:
            l1_key = (sr, tr, he["direction"])
            if l1_key not in seen_l1_hi:
                seen_l1_hi.add(l1_key)
                l1_highlight_edges.append({
                    "source_id": sr,
                    "target_id": tr,
                    "direction": he["direction"],
                })

    return {
        "node_id": start_id,
        "direction": direction,
        "start_root_net": start_root_net,
        "upstream_nodes": sorted(up_nodes),
        "downstream_nodes": sorted(down_nodes),
        "upstream_nets": sorted(up_nets),
        "downstream_nets": sorted(down_nets),
        "highlight_edges": hi_edges,
        "l1_highlight_edges": l1_highlight_edges,
        "affected_nets": sorted(affected_nets),
    }


def _build_focus_payload(
    graph: JobGraph,
    node_id: str,
    direction: str,
    mode: str,
    net_id: str = "",
    hide_recovery: bool = False,
    hide_deprecated: bool = False,
) -> dict[str, Any]:
    """Build a compact re-laid-out L1 or L2 subgraph containing only impact-related nodes."""
    impact = _compute_impact(graph, node_id, direction)
    active_ids = set(impact["upstream_nodes"]) | set(impact["downstream_nodes"]) | {node_id}

    if mode == "nested":
        keep: set[str] = set()
        for nid in active_ids:
            cur: Optional[str] = nid
            while cur is not None and cur in graph.nodes and cur not in keep:
                keep.add(cur)  # the node plus every container it sits in
                cur = graph.nodes[cur].parent_id
        payload = _build_nested_payload(graph, None, hide_recovery, hide_deprecated, only_ids=keep)
        payload["mermaid"] = ""  # whole-graph Mermaid is not meaningful for a filtered view
        return {"mode": "nested", "impact": impact, "nested": payload}

    if mode == "l1":
        focus_roots: set[str] = set()
        for nid in active_ids:
            rn = _resolve_root_net(graph, nid)
            if rn:
                focus_roots.add(rn)
        groups = sorted(graph.get_groups(), key=lambda n: n.name)
        nets = [
            n for n in sorted([n for n in graph.get_root_nets() if n.id in focus_roots], key=lambda n: n.name)
            if not (hide_deprecated and _is_deprecated_node(n))
        ]
        externals = sorted(
            [n for n in graph.nodes.values() if n.node_type == NodeType.EXTERNAL and n.id in focus_roots],
            key=lambda n: n.name,
        )
        nets_by_group: dict[Optional[str], list[JobNode]] = {}
        for net in nets:
            nets_by_group.setdefault(graph.get_ancestor_group_id(net.id), []).append(net)

        l1_edges: list[dict[str, Any]] = []
        raw_l1_edges: list[JobEdge] = []
        seen_l1: set[tuple[str, str, str]] = set()
        for e in graph.edges:
            s_net = _resolve_root_net(graph, e.source_id)
            t_net = _resolve_root_net(graph, e.target_id)
            if s_net and t_net and s_net != t_net and s_net in focus_roots and t_net in focus_roots:
                if hide_deprecated and (_is_deprecated_node(graph.nodes.get(s_net)) or _is_deprecated_node(graph.nodes.get(t_net))):
                    continue
                key = (s_net, t_net, e.label)
                if key not in seen_l1:
                    seen_l1.add(key)
                    raw_l1_edges.append(JobEdge(source_id=s_net, target_id=t_net, edge_type=EdgeType.CROSS_NET, label=e.label))
                    l1_edges.append({
                        "source_id": s_net,
                        "target_id": t_net,
                        "edge_type": EdgeType.CROSS_NET.value,
                        "label": e.label,
                        "deprecated": _is_deprecated_node(graph.nodes.get(s_net)) or _is_deprecated_node(graph.nodes.get(t_net)),
                    })

        group_boxes: list[dict[str, Any]] = []
        net_boxes: list[dict[str, Any]] = []
        group_specs: list[tuple[JobNode, list[JobNode], dict[str, tuple[int, int]], int, int]] = []
        for grp in groups:
            grp_nets = nets_by_group.get(grp.id, [])
            if not grp_nets:
                continue
            sub_pos = compute_node_positions(grp_nets, raw_l1_edges, prefer_native_coords=False)
            gw = max(380, max((x + DEFAULT_NODE_WIDTH for x, _ in sub_pos.values()), default=240) + 30)
            gh = max(140, max((y + DEFAULT_NODE_HEIGHT for _, y in sub_pos.values()), default=120) + 30)
            group_specs.append((grp, grp_nets, sub_pos, gw, gh))

        cols = 2
        col_buckets: list[list[tuple[JobNode, list[JobNode], dict[str, tuple[int, int]], int, int]]] = [[], []]
        for g_idx, spec in enumerate(group_specs):
            col_buckets[g_idx % cols].append(spec)
        col0_w = max((s[3] for s in col_buckets[0]), default=380)
        col_x_start = [40, 40 + col0_w + 60]
        cur_col_y = [40, 40]
        for col, bucket in enumerate(col_buckets):
            gx = col_x_start[col]
            for grp, grp_nets, sub_pos, gw, gh in bucket:
                gy = cur_col_y[col]
                group_boxes.append({"id": grp.id, "name": grp.name, "x": gx, "y": gy, "width": gw, "height": gh})
                for net in grp_nets:
                    nx, ny = sub_pos[net.id]
                    net_boxes.append({
                        "id": net.id, "name": net.name, "node_type": NodeType.NET.value, "group_id": grp.id,
                        "x": gx + nx, "y": gy + ny, "width": DEFAULT_NODE_WIDTH, "height": DEFAULT_NODE_HEIGHT,
                        "child_count": len(graph.get_net_descendants(net.id)), "metadata": net.metadata,
                    })
                cur_col_y[col] = gy + gh + 40

        bottom_y = max(cur_col_y)
        for net in nets_by_group.get(None, []):
            net_boxes.append({
                "id": net.id, "name": net.name, "node_type": NodeType.NET.value, "group_id": None,
                "x": 40, "y": bottom_y, "width": DEFAULT_NODE_WIDTH, "height": DEFAULT_NODE_HEIGHT,
                "child_count": len(graph.get_net_descendants(net.id)), "metadata": net.metadata,
            })
            bottom_y += 90

        ext_boxes: list[dict[str, Any]] = []
        for idx, ext in enumerate(externals):
            ext_boxes.append({
                "id": ext.id, "name": ext.name, "node_type": NodeType.EXTERNAL.value,
                "x": 40 + (idx % 5) * 200, "y": bottom_y + (idx // 5) * 90,
                "width": DEFAULT_NODE_WIDTH, "height": DEFAULT_NODE_HEIGHT, "metadata": ext.metadata,
            })

        return {
            "mode": "l1",
            "impact": impact,
            "l1": {"groups": group_boxes, "nets": net_boxes, "externals": ext_boxes, "edges": l1_edges},
        }

    net = graph.nodes.get(net_id)
    if net is None or net.node_type != NodeType.NET:
        raise KeyError(f"ジョブネット/ネットワークが見つかりません: {net_id}")
    net_is_dep = _is_deprecated_node(net)
    active_or_nets = active_ids | set(impact["affected_nets"])
    descendants = [n for n in graph.get_children(net.id) if n.id in active_or_nets]
    if hide_recovery:
        descendants = [n for n in descendants if n.node_type != NodeType.RECOVERY]
    if hide_deprecated and not net_is_dep:
        descendants = [n for n in descendants if not _is_deprecated_node(n)]
    local_ids = {n.id for n in descendants}
    relevant_edges: list[JobEdge] = []
    neighbor_ids: set[str] = set()
    for edge in graph.edges:
        if hide_recovery and edge.edge_type == EdgeType.RECOVERY:
            continue
        if (edge.source_id in local_ids and edge.target_id in active_or_nets) or (
            edge.target_id in local_ids and edge.source_id in active_or_nets
        ) or (edge.source_id == net.id and edge.target_id in active_ids) or (
            edge.target_id == net.id and edge.source_id in active_ids
        ):
            if hide_deprecated and not net_is_dep and (
                (edge.source_id not in local_ids and _is_deprecated_node(graph.nodes.get(edge.source_id)))
                or (edge.target_id not in local_ids and _is_deprecated_node(graph.nodes.get(edge.target_id)))
            ):
                continue
            relevant_edges.append(edge)
            if edge.source_id not in local_ids and edge.source_id != net.id:
                neighbor_ids.add(edge.source_id)
            if edge.target_id not in local_ids and edge.target_id != net.id:
                neighbor_ids.add(edge.target_id)

    pos = compute_node_positions(descendants, relevant_edges, prefer_native_coords=False)
    cw = max(420, max((x + DEFAULT_NODE_WIDTH for x, _ in pos.values()), default=360) + 50)
    ch = max(232, max((y + DEFAULT_NODE_HEIGHT for _, y in pos.values()), default=160) + 62)
    cx, ext_nodes_out, bus_routes = _layout_l2_neighbors(graph, net.id, relevant_edges, local_ids, cw, ch)
    nodes_out = [
        {
            "id": n.id, "name": n.name, "node_type": n.node_type.value,
            "x": cx + pos[n.id][0], "y": 52 + pos[n.id][1],
            "width": DEFAULT_NODE_WIDTH, "height": DEFAULT_NODE_HEIGHT,
            "child_count": len(graph.get_children(n.id)) if n.node_type == NodeType.NET else 0,
            "metadata": n.metadata,
        }
        for n in descendants
    ]
    parent_node = graph.nodes.get(net.parent_id) if net.parent_id else None
    parent_net_id = parent_node.id if (parent_node and parent_node.node_type == NodeType.NET) else None
    return {
        "mode": "l2",
        "impact": impact,
        "l2": {
            "net": {"id": net.id, "name": net.name, "parent_net_id": parent_net_id, "x": cx, "y": 40, "width": cw, "height": ch, "metadata": net.metadata},
            "nodes": nodes_out,
            "external_nodes": ext_nodes_out,
            "edges": [
                {**e.to_dict(), **({"points": bus_routes[(e.source_id, e.target_id)]} if (e.source_id, e.target_id) in bus_routes else {})}
                for e in relevant_edges
            ],
            "mermaid": "",
        },
    }


def _node_detail_dict(graph: JobGraph, node: JobNode, orphans: set[str]) -> dict[str, Any]:
    def _edge_peer(nid: str, edge_type: EdgeType) -> dict[str, Any]:
        peer = graph.nodes.get(nid)
        return {
            "id": nid,
            "name": peer.name if peer else nid,
            "comment": str(peer.metadata.get("comment") or "").strip() if peer else "",
            "type": edge_type.value,
            "deprecated": _is_deprecated_node(peer),
            "status_label": str(peer.metadata.get("status_label") or "") if peer else "",
        }

    preds = [_edge_peer(e.source_id, e.edge_type) for e in graph.edges if e.target_id == node.id]
    succs = [_edge_peer(e.target_id, e.edge_type) for e in graph.edges if e.source_id == node.id]
    byte_len = len(node.name.encode("cp932", errors="replace"))
    return {
        "id": node.id,
        "name": node.name,
        "source_system": graph.source_system,
        "node_type": node.node_type.value,
        "parent_id": node.parent_id,
        "is_orphan": node.id in orphans,
        "over_30b": byte_len > 30,
        "byte_len_cp932": byte_len,
        "deprecated": _is_deprecated_node(node),
        "status_label": str(node.metadata.get("status_label") or ""),
        "metadata": node.metadata,
        "predecessors": preds,
        "successors": succs,
    }


def _graph_summary_payload(graph: JobGraph, source_label: str) -> dict[str, Any]:
    s = graph.summary()
    over30b = sum(
        1
        for n in graph.nodes.values()
        if n.node_type != NodeType.EXTERNAL and len(n.name.encode("cp932", errors="replace")) > 30
    )
    s["over30b_count"] = over30b
    s["source_label"] = source_label
    s["is_diff"] = "diff" in graph.metadata
    return s


_WS_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")

# What each operation writes into its output folder (used to warn before overwriting earlier results).
_OUTPUT_NAMES = {
    "run": ("drawio", "mermaid", "ir.json", "ledger.csv", "jp1_da"),
    "diff": ("diff_report.md", "diff_report.json", "diff_changes.csv", "diff_overview.drawio"),
    "da": ("jp1_da",),
}


MANIFEST_NAME = "manifest.json"
# Main files offered as one-click downloads in the output history (only those that exist are listed).
_HISTORY_MAIN_FILES = (
    "drawio/nested_overview.drawio", "drawio/all_in_one.drawio", "diff_overview.drawio", "ir.json", "ledger.csv",
    "diff_changes.csv", "diff_report.md", "jp1_da/da_definitions.xlsx", "mermaid/INDEX.md",
)
_LEGACY_KIND_RE = re.compile(r"(?:^|_)(run|diff|da)_[0-9a-f]{4,6}$")


def _input_ref(raw: Optional[str], label: str = "") -> dict[str, Any]:
    """Describe an input of a run: path, size and SHA-256 (to tell a re-run from a new generation)."""
    if not raw:
        return {"label": label}
    p = Path(str(raw))
    ref: dict[str, Any] = {"label": label or p.name, "path": str(p)}
    try:
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        ref.update(sha256=h.hexdigest(), size=p.stat().st_size)
    except OSError:
        pass  # input moved or unreadable: keep the label/path only
    return ref


def _write_manifest(out_dir: Path, kind: str, inputs: list[dict[str, Any]], options: dict[str, Any],
                    summary: dict[str, Any], status: str = "done") -> None:
    """Record what produced an output folder, so the output history can list and reuse it."""
    data = {
        "version": 1,
        "kind": kind,
        "status": status,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tool_version": __version__,
        "inputs": inputs,
        "options": options,
        "summary": summary,
        "entries": sorted(p.name for p in out_dir.iterdir() if p.name != MANIFEST_NAME),
    }
    (out_dir / MANIFEST_NAME).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


HISTORY_META_NAME = "history_meta.json"  # user memo / pin, kept inside the folder so it moves with it
_MEMO_MAX = 500


def _read_history_meta(d: Path) -> dict[str, Any]:
    try:
        m = json.loads((d / HISTORY_META_NAME).read_text(encoding="utf-8"))
        return {"memo": str(m.get("memo") or "")[:_MEMO_MAX], "pinned": bool(m.get("pinned"))}
    except (OSError, ValueError, AttributeError):
        return {"memo": "", "pinned": False}


def _history_age_days(entry: dict[str, Any], now: datetime.datetime) -> float:
    try:
        return (now - datetime.datetime.fromisoformat(entry["created_at"])).total_seconds() / 86400
    except (KeyError, TypeError, ValueError):
        return 0.0  # unknown date: never treated as old


def _history_entry(d: Path) -> dict[str, Any]:
    main = [{"name": n, "path": str(d / n)} for n in _HISTORY_MAIN_FILES if (d / n).is_file()]
    entry: dict[str, Any] = {
        "name": d.name,
        "path": str(d),
        "has_ir": (d / "ir.json").is_file(),
        "main_files": main,
        **_read_history_meta(d),
    }
    try:
        m = json.loads((d / MANIFEST_NAME).read_text(encoding="utf-8"))
        entry.update(
            legacy=False,
            kind=m.get("kind", ""),
            status=m.get("status", ""),
            created_at=m.get("created_at", ""),
            inputs=m.get("inputs") or [],
            options=m.get("options") or {},
            summary=m.get("summary") or {},
        )
    except (OSError, ValueError):
        legacy = _LEGACY_KIND_RE.search(d.name)
        entry.update(
            legacy=True,
            kind=legacy.group(1) if legacy else "",
            status="",
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(d.stat().st_mtime)),
            inputs=[],
            options={},
            summary={},
        )
    return entry


DIFF_OVERLAY_NAME = "diff_ir.json"  # the colored diff graph, kept so the diff view can be reopened later


def _diff_report_files(out_dir: Path) -> dict[str, str]:
    files = {"out_dir": str(out_dir)}
    for key, name in (("md", "diff_report.md"), ("json", "diff_report.json"),
                      ("csv", "diff_changes.csv"), ("drawio", "diff_overview.drawio")):
        p = out_dir / name
        if p.is_file():
            files[f"{key}_path"] = str(p)
            files[f"{key}_download"] = f"/api/download?path={quote(str(p))}"
    return files


def _open_diff_view(state: GuiState, overlay: JobGraph, label: str) -> str:
    """Put a diff overlay in its own workspace, so it can open in a new window (last 5 kept)."""
    overlay_ws = f"diff-{uuid.uuid4().hex[:8]}"
    state.prune_workspaces("diff-", keep=4)
    state.set_graph(overlay, label, overlay_ws)
    return overlay_ws


def _history_dir(state: GuiState, raw: str) -> Path:
    """An output-history folder named by the client: must be a real folder directly in the output root."""
    p = Path(raw)
    if not raw or p.is_symlink() or not p.is_dir() or _is_junction(p):
        raise ValueError(f"出力履歴のフォルダが見つかりません: {raw}")
    rp = p.resolve()
    if rp.parent != state.default_out_dir:
        raise ValueError(f"出力履歴のフォルダではありません: {raw}")
    return rp


def _send_to_recycle_bin(targets: list[Path]) -> dict[str, str]:
    """Move folders to the Windows recycle bin (undoable) in one PowerShell run.

    Returns {path: error} for folders that could not be moved.
    """
    # Paths go in through the environment (one per line; Windows names cannot hold a newline),
    # never into the command text.
    # A control character would let one path split into several inside PowerShell: refuse outright.
    if any(ord(c) < 32 for t in targets for c in str(t)):
        raise ValueError("パスに制御文字が含まれているため、ごみ箱へ移動できません")
    env = dict(os.environ, BDI_TRASH_PATHS="\n".join(str(t) for t in targets))
    cmd = (
        "Add-Type -AssemblyName Microsoft.VisualBasic; $i = 0; "
        "foreach ($p in ($env:BDI_TRASH_PATHS -split \"`n\")) { try { "
        "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p, 'OnlyErrorDialogs', 'SendToRecycleBin') "
        "} catch { Write-Output (\"FAIL`t\" + $i + \"`t\" + ($_.Exception.Message -replace \"[`r`n`t]\", ' ')) }; $i++ }"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
        # Windows PowerShell 5.1 writes redirected output in the console code page ("oem"), not UTF-8.
        env=env, capture_output=True, encoding="oem" if os.name == "nt" else "utf-8", errors="replace",
        timeout=60 + 10 * len(targets),
    )
    failed: dict[str, str] = {}
    for line in (res.stdout or "").splitlines():
        # failures name the folder by position: a path echoed back could come out garbled
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0] == "FAIL" and parts[1].isdigit() and int(parts[1]) < len(targets):
            failed.setdefault(str(targets[int(parts[1])]), parts[2])  # first report per folder wins
    if res.returncode != 0 and not failed:
        failed = {str(t): (res.stderr or "").strip()[:300] for t in targets}
    return failed


class OutputDirInUse(Exception):
    """The chosen output folder already holds results of the same kind."""

    def __init__(self, path: Path, found: list[str]) -> None:
        super().__init__(f"出力先に前回の出力があります: {path}（{', '.join(found)}）")
        self.path = path
        self.found = found


def _new_run_dir(parent: Path, kind: str, label: str) -> Path:
    """A fresh, readable output folder: <date_time>_<input name>_<kind>_<4 random>."""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    stem = re.sub(r"[^\w.-]+", "_", Path(label).stem if label else "").strip("_.")
    # a history folder as input (comparing two runs): keep only its input name, not its date/kind suffix
    stem = re.sub(r"^\d{8}_\d{6}_|_(?:run|diff|da)_[0-9a-f]{4}$", "", stem)[:40]
    name = "_".join(p for p in (stamp, stem, kind) if p)
    while True:
        d = parent / f"{name}_{uuid.uuid4().hex[:4]}"
        try:
            d.mkdir(parents=True)  # exist_ok=False: two tabs can never get the same folder
            return d
        except FileExistsError:
            continue


def _resolve_out_dir(state: GuiState, raw: str, kind: str, label: str, on_existing: str) -> Path:
    """Blank -> new dated folder under the default root. Chosen folder with earlier results of this
    kind -> refuse unless the user said "overwrite" or "subfolder" (a new dated folder inside it)."""
    if not raw:
        return _new_run_dir(state.default_out_dir, kind, label)
    out = Path(raw)
    found = [n for n in _OUTPUT_NAMES[kind] if (out / n).exists()]
    if found and on_existing == "subfolder":
        return _new_run_dir(out, kind, label)
    if found and on_existing != "overwrite":
        raise OutputDirInUse(out, found)
    out.mkdir(parents=True, exist_ok=True)
    return out
_BROWSE_LOCK = threading.Lock()  # Tk dialogs from two request threads at once can hang Tk


def _browse_dialog(mode: str) -> tuple[int, str, bytes, dict[str, str]]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if mode == "dir":
            selected = filedialog.askdirectory(title="出力先フォルダを選択")
        else:
            selected = filedialog.askopenfilename(title="入力ファイルを選択")
    finally:
        root.destroy()
    return _json_resp(200, {"supported": True, "path": selected or ""})


def handle_api(
    method: str,
    path: str,
    query: dict[str, list[str]],
    body_bytes: bytes,
    state: GuiState,
) -> tuple[int, str, bytes, dict[str, str]]:
    """Dispatch a local REST API request and return (status, content_type, body, extra_headers)."""
    body: dict[str, Any] = {}
    if body_bytes:
        try:
            body = json.loads(body_bytes.decode("utf-8"))
        except Exception as exc:
            return _json_resp(400, {"error": f"JSON形式が不正です: {exc}"})

    # Each browser window works on its own workspace (?ws=...); untrusted, so keep it to a safe token.
    ws = query.get("ws", ["main"])[0]
    if not _WS_RE.fullmatch(ws):
        ws = "main"

    try:
        if method == "GET" and path == "/api/health":
            samples = []
            for key, fname in (("jp1", "jp1_sample.ajs"), ("jp1-da", "jp1_da_sample.xlsx"), ("aauto", "aauto_networks.csv")):
                if (state.samples_dir / fname).exists():
                    samples.append(key)
            samples.append("demo-1200")
            return _json_resp(200, {
                "status": "ok",
                "version": __version__,
                "has_tkinter": _has_tkinter(),
                "samples_available": samples,
                "default_out_dir": str(state.default_out_dir),
            })

        if method == "POST" and path == "/api/upload":
            filename = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", Path(str(body.get("filename") or "upload.dat")).name)
            filename = filename.strip(" .") or "upload.dat"
            raw_b64 = str(body.get("content_base64") or "")
            raw = base64.b64decode(raw_b64)
            dest = state.uploads_dir / f"{uuid.uuid4().hex[:8]}_{filename}"
            dest.write_bytes(raw)
            return _json_resp(200, {"path": str(dest), "filename": filename, "size": len(raw)})

        if method == "POST" and path == "/api/browse":
            if not _has_tkinter():
                return _json_resp(200, {"supported": False, "path": ""})
            if not _BROWSE_LOCK.acquire(blocking=False):
                return _json_resp(409, {"error": "ファイル選択画面がすでに開いています。先にその画面を閉じてください。"})
            try:
                return _browse_dialog(str(body.get("mode", "file")))
            finally:
                _BROWSE_LOCK.release()

        if method == "POST" and path == "/api/csv-headers":
            target = Path(str(body.get("path") or ""))
            encoding = str(body.get("encoding") or "auto")
            if not target.exists():
                return _json_resp(404, {"error": f"ファイルが見つかりません: {target}"})
            if target.suffix.lower() in {".xlsx", ".xlsm"}:
                return _json_resp(200, {"kind": "xlsx", "sheets": list_xlsx_sheets(target)})
            text = read_text_safe(target, encoding=encoding)
            reader = csv.reader(io.StringIO(text))
            rows = []
            for idx, r in enumerate(reader):
                rows.append(r)
                if idx >= 3:
                    break
            headers = rows[0] if rows else []
            preview = rows[1:4] if len(rows) > 1 else []
            return _json_resp(200, {"kind": "csv", "headers": headers, "preview": preview})

        if method == "POST" and path == "/api/save-mapping":
            mapping_obj = body.get("mapping")
            if not isinstance(mapping_obj, dict):
                return _json_resp(400, {"error": "mappingオブジェクトが必要です"})
            dest = state.uploads_dir / f"mapping_{uuid.uuid4().hex[:8]}.json"
            dest.write_text(json.dumps(mapping_obj, ensure_ascii=False, indent=2), encoding="utf-8")
            return _json_resp(200, {"path": str(dest)})

        if method == "POST" and path == "/api/load-sample":
            sample_name = str(body.get("sample") or "")
            graph, label, sample_paths = _load_sample_graph(sample_name, state)
            state.set_graph(graph, label, ws)
            return _json_resp(200, {
                "summary": _graph_summary_payload(graph, label),
                "sample_paths": sample_paths,
            })

        if method == "POST" and path == "/api/load":
            source = str(body.get("source") or "")
            input_path = str(body.get("input") or "")
            graph = _parse_source(
                source=source,
                input_path=input_path,
                jobs_path=body.get("jobs"),
                sheet_name=body.get("sheet"),
                mapping_path=body.get("mapping"),
                encoding=str(body.get("encoding") or "auto"),
            )
            label = f"{source}: {Path(input_path).name}"
            state.set_graph(graph, label, ws)
            return _json_resp(200, {"summary": _graph_summary_payload(graph, label)})

        if method == "POST" and path == "/api/convert":
            source = str(body.get("source") or "")
            input_path = str(body.get("input") or "")
            if not source or not input_path:
                return _json_resp(400, {"error": "入力形式と入力ファイルを指定してください"})
            out_dir = _resolve_out_dir(
                state, str(body.get("out") or "").strip(), "run", Path(input_path).name, str(body.get("on_existing") or "")
            )
            state.register_allowed_dir(out_dir)

            job = state.create_job(str(out_dir))

            def worker() -> None:
                try:
                    job.logs.append(f"解析開始: source={source}, input={Path(input_path).name}")
                    graph = _parse_source(
                        source=source,
                        input_path=input_path,
                        jobs_path=body.get("jobs"),
                        sheet_name=body.get("sheet"),
                        mapping_path=body.get("mapping"),
                        encoding=str(body.get("encoding") or "auto"),
                        include_old_master=bool(body.get("include_old_master", True)),
                    )
                    label = f"{source}: {Path(input_path).name}"
                    state.set_graph(graph, label, ws)
                    s = _graph_summary_payload(graph, label)
                    job.summary = s
                    job.logs.append(
                        f"解析完了: ノード={s['total_nodes']} (NET={s['nodes_by_type']['net']}), エッジ={s['total_edges']}, 孤立候補={s['orphan_job_count']}"
                    )

                    outputs: list[dict[str, str]] = []
                    hide_rec = bool(body.get("hide_recovery", False))
                    split_by = str(body.get("split_by") or "nested")
                    max_nodes = int(body.get("max_nodes") or 500)

                    if body.get("emit_drawio", True):
                        d_files = render_drawio(graph, out_dir=out_dir, split_by=split_by, hide_recovery=hide_rec)
                        job.logs.append(f"[draw.io] {len(d_files)} ファイル生成 ({split_by})")
                        for p in d_files[:10]:
                            outputs.append({"kind": "drawio", "name": str(p.relative_to(out_dir)), "path": str(p)})
                        if len(d_files) > 10:
                            outputs.append({"kind": "drawio", "name": f"... 他 {len(d_files) - 10} ファイル", "path": str(d_files[0])})

                    if body.get("emit_mermaid", True):
                        m_files = render_mermaid(graph, out_dir=out_dir, hide_recovery=hide_rec, max_nodes=max_nodes)
                        job.logs.append(f"[Mermaid] {len(m_files)} ファイル生成 (max_nodes={max_nodes})")
                        for key in ("index", "l1"):
                            if key in m_files:
                                p = m_files[key]
                                outputs.append({"kind": "mermaid", "name": str(p.relative_to(out_dir)), "path": str(p)})

                    if body.get("emit_da", False):
                        da_x, da_c = render_jp1_da(graph, out_dir=out_dir)
                        job.logs.append(f"[JP1 DA] {da_x.name}, {da_c.name} 生成")
                        outputs.append({"kind": "jp1-da", "name": str(da_x.relative_to(out_dir)), "path": str(da_x)})
                        outputs.append({"kind": "jp1-da", "name": str(da_c.relative_to(out_dir)), "path": str(da_c)})

                    if body.get("emit_ledger", True):
                        lp = render_ledger_csv(graph, out_dir / "ledger.csv")
                        job.logs.append(f"[台帳CSV] {lp.name} 生成")
                        outputs.append({"kind": "ledger", "name": lp.name, "path": str(lp)})

                    if body.get("emit_ir", True):
                        irp = out_dir / "ir.json"
                        irp.write_text(graph.to_json(indent=2), encoding="utf-8")
                        job.logs.append(f"[IR JSON] {irp.name} 生成")
                        outputs.append({"kind": "ir", "name": irp.name, "path": str(irp)})

                    job.outputs = outputs
                    job.status = "done"
                    job.logs.append("すべての処理が正常に完了しました。")
                except Exception as exc:
                    job.status = "error"
                    job.error = str(exc)
                    job.logs.append(f"[エラー] {exc}")
                try:
                    s = job.summary or {}
                    by_type = s.get("nodes_by_type") or {}
                    _write_manifest(
                        out_dir,
                        "run",
                        [
                            _input_ref(input_path, f"{source}: {Path(input_path).name}"),
                            *([_input_ref(body["jobs"], "ジョブCSV")] if body.get("jobs") else []),
                            *([_input_ref(body["mapping"], "カラムマッピング")] if body.get("mapping") else []),
                        ],
                        {k: body.get(k) for k in (
                            "source", "sheet", "encoding", "split_by", "hide_recovery", "include_old_master",
                            "emit_drawio", "emit_mermaid", "emit_da", "emit_ledger", "emit_ir",
                        ) if k in body},
                        {
                            "source_system": s.get("source_system", source),
                            "nets": by_type.get("net", 0),
                            "jobs": sum(by_type.get(t, 0) for t in ("job", "condition", "recovery")),
                            "edges": s.get("total_edges", 0),
                            "error": job.error,
                        },
                        job.status,
                    )
                except OSError:
                    job.logs.append("[警告] manifest.json を書き込めませんでした")

            threading.Thread(target=worker, daemon=True).start()
            return _json_resp(202, {"job_id": job.job_id, "out_dir": str(out_dir)})

        if method == "GET" and path.startswith("/api/jobs/"):
            job_id = path.split("/api/jobs/", 1)[1]
            job = state.get_job(job_id)
            if job is None:
                return _json_resp(404, {"error": "指定されたジョブが見つかりません"})
            return _json_resp(200, job.to_dict())

        if method == "GET" and path == "/api/graph/summary":
            graph, label = state.get_graph(ws)
            if graph is None:
                return _json_resp(200, {"loaded": False})
            return _json_resp(200, {"loaded": True, "summary": _graph_summary_payload(graph, label)})

        if method == "GET" and path == "/api/graph/tree":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            orphans = set(graph.detect_orphan_jobs())
            q = (query.get("q", [""])[0] or "").strip().lower()
            flt = (query.get("filter", ["all"])[0] or "all").strip()
            net_id = (query.get("net_id", [""])[0] or "").strip()
            hide_dep = query.get("hide_deprecated", ["0"])[0] in {"1", "true", "yes"}

            if net_id and not q and flt == "all":
                parent_net = graph.nodes.get(net_id)
                parent_is_dep = _is_deprecated_node(parent_net)
                children = sorted(graph.get_children(net_id), key=lambda n: n.name)
                if hide_dep and not parent_is_dep:
                    children = [c for c in children if not _is_deprecated_node(c)]
                items = []
                for c in children:
                    d = _node_detail_dict(graph, c, orphans)
                    if c.node_type == NodeType.NET:
                        d["child_count"] = len(graph.get_children(c.id))
                    items.append(d)
                return _json_resp(200, {
                    "mode": "children",
                    "net_id": net_id,
                    "items": items,
                })

            if not q and flt == "all":
                groups = sorted(graph.get_groups(), key=lambda n: n.name)
                nets = [
                    n for n in sorted(graph.get_root_nets(), key=lambda n: n.name)
                    if not (hide_dep and _is_deprecated_node(n))
                ]
                return _json_resp(200, {
                    "mode": "hierarchy",
                    "groups": [{"id": g.id, "name": g.name} for g in groups],
                    "nets": [
                        {
                            "id": n.id,
                            "name": n.name,
                            "group_id": graph.get_ancestor_group_id(n.id),
                            "child_count": len(graph.get_children(n.id)),
                            "deprecated": _is_deprecated_node(n),
                            "status_label": str(n.metadata.get("status_label") or ""),
                        }
                        for n in nets
                    ],
                })

            # Search / Filter mode
            matched: list[dict[str, Any]] = []
            for node in sorted(graph.nodes.values(), key=lambda item: item.id):
                if hide_dep and _is_deprecated_node(node):
                    continue
                if flt == "orphan" and node.id not in orphans:
                    continue
                if flt == "recovery" and node.node_type != NodeType.RECOVERY:
                    continue
                if flt == "condition" and node.node_type != NodeType.CONDITION:
                    continue
                if flt == "external" and node.node_type != NodeType.EXTERNAL:
                    continue
                if flt == "deprecated" and not _is_deprecated_node(node):
                    continue
                if flt == "diff" and node.metadata.get("diff_status") in (None, "same"):
                    continue
                if flt == "warn30b" and (
                    node.node_type == NodeType.EXTERNAL
                    or len(node.name.encode("cp932", errors="replace")) <= 30
                ):
                    continue
                if q:
                    hay = " ".join([
                        node.id,
                        node.name,
                        str(node.metadata.get("command") or ""),
                        str(node.metadata.get("host") or ""),
                        str(node.metadata.get("comment") or ""),
                        str(node.metadata.get("status_label") or ""),
                    ]).lower()
                    if q not in hay:
                        continue
                item = _node_detail_dict(graph, node, orphans)
                item["owning_net_id"] = _resolve_owning_net(graph, node.id)
                matched.append(item)
                if len(matched) >= 200:
                    break
            return _json_resp(200, {"mode": "search", "items": matched})

        if method == "GET" and path == "/api/graph/node":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            nid = query.get("id", [""])[0]
            node = graph.nodes.get(nid)
            if node is None:
                return _json_resp(404, {"error": f"ノードが見つかりません: {nid}"})
            orphans = set(graph.detect_orphan_jobs())
            data = _node_detail_dict(graph, node, orphans)
            data["owning_net_id"] = _resolve_owning_net(graph, nid)
            return _json_resp(200, data)

        if method == "GET" and path == "/api/graph/l1":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            hide_dep = query.get("hide_deprecated", ["0"])[0] in {"1", "true", "yes"}
            return _json_resp(200, _build_l1_payload(graph, hide_deprecated=hide_dep))

        if method == "GET" and path == "/api/graph/l2":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            net_id = query.get("net_id", [""])[0]
            hide_rec = query.get("hide_recovery", ["0"])[0] in {"1", "true", "yes"}
            hide_dep = query.get("hide_deprecated", ["0"])[0] in {"1", "true", "yes"}
            cache_key = (ws, net_id, hide_rec, hide_dep)
            with state.lock:
                cached = state.l2_cache.get(cache_key)
            if cached is not None:
                return _json_resp(200, cached)
            payload = _build_l2_payload(graph, net_id, hide_recovery=hide_rec, hide_deprecated=hide_dep)
            with state.lock:
                state.l2_cache[cache_key] = payload
            return _json_resp(200, payload)

        if method == "GET" and path == "/api/graph/nested":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            root_id = query.get("root_id", [""])[0] or None
            if root_id is not None and root_id not in graph.nodes:
                return _json_resp(404, {"error": f"ノードが見つかりません: {root_id}"})
            hide_rec = query.get("hide_recovery", ["0"])[0] in {"1", "true", "yes"}
            hide_dep = query.get("hide_deprecated", ["0"])[0] in {"1", "true", "yes"}
            cache_key = (ws, f"__nested__:{root_id or ''}", hide_rec, hide_dep)
            with state.lock:
                cached = state.l2_cache.get(cache_key)
            if cached is not None:
                return _json_resp(200, cached)
            payload = _build_nested_payload(graph, root_id, hide_rec, hide_dep)
            with state.lock:
                state.l2_cache[cache_key] = payload
            return _json_resp(200, payload)

        if method == "GET" and path == "/api/graph/impact":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            nid = query.get("node_id", [""])[0]
            direction = query.get("direction", ["both"])[0]
            return _json_resp(200, _compute_impact(graph, nid, direction))

        if method == "GET" and path == "/api/graph/focus":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            nid = query.get("node_id", [""])[0]
            direction = query.get("direction", ["both"])[0]
            mode = query.get("mode", ["l1"])[0]
            net_id = query.get("net_id", [""])[0]
            hide_rec = query.get("hide_recovery", ["0"])[0] in {"1", "true", "yes"}
            hide_dep = query.get("hide_deprecated", ["0"])[0] in {"1", "true", "yes"}
            return _json_resp(200, _build_focus_payload(graph, nid, direction, mode, net_id=net_id, hide_recovery=hide_rec, hide_deprecated=hide_dep))

        if method == "GET" and path == "/api/workspaces":
            return _json_resp(200, {"current": ws, "workspaces": state.list_workspaces()})

        if method == "POST" and path == "/api/diff":
            def resolve_side(side: dict[str, Any]) -> tuple[JobGraph, str]:
                mode = side.get("mode", "file")
                if mode == "current":
                    cur_g, cur_label = state.get_graph(ws)
                    if cur_g is None:
                        raise ValueError("現在読み込まれているグラフがありません")
                    return cur_g, cur_label
                if mode == "workspace":
                    other = str(side.get("ws") or "")
                    ws_g, ws_label = state.get_graph(other if _WS_RE.fullmatch(other) else "")
                    if ws_g is None:
                        raise ValueError(f"ウィンドウ {other} にはデータが読み込まれていません")
                    return ws_g, ws_label
                if mode == "previous":
                    prev_g, prev_label = state.get_previous(ws)
                    if prev_g is None:
                        raise ValueError("このウィンドウには前回読込分がありません（2回目の読込後に使えます）")
                    return prev_g, f"前回: {prev_label}"
                if mode == "sample":
                    g, label, _ = _load_sample_graph(str(side.get("sample") or "aauto"), state)
                    return g, label
                input_path = str(side.get("input") or "")
                side_label = str(side.get("label") or "") or Path(input_path).name
                return _parse_source(
                    source=str(side.get("source") or "ir"),
                    input_path=input_path,
                    jobs_path=side.get("jobs"),
                    sheet_name=side.get("sheet"),
                    encoding=str(side.get("encoding") or "auto"),
                ), side_label

            old_g, old_label = resolve_side(body.get("old") or {})
            new_g, new_label = resolve_side(body.get("new") or {})
            id_map = load_id_map(body.get("id_map") or None)
            diff_mode = str(body.get("mode") or "auto")
            result = compare_graphs(old_g, new_g, id_map=id_map, mode=diff_mode if diff_mode in {"auto", "same", "cross"} else "auto")
            resp = result.to_dict()
            overlay_graph: Optional[JobGraph] = None
            if result.mode == "same":
                overlay_graph = build_diff_overlay(old_g, new_g, result)
                resp["overlay_ws"] = _open_diff_view(state, overlay_graph, f"差分: {old_label} → {new_label}")

            out_dir = _resolve_out_dir(
                state, str(body.get("out_dir") or "").strip(), "diff", new_label, str(body.get("on_existing") or "")
            )
            state.register_allowed_dir(out_dir)
            write_diff_report(result, out_dir)
            if overlay_graph is not None:
                write_diff_drawio(overlay_graph, out_dir)
                (out_dir / DIFF_OVERLAY_NAME).write_text(overlay_graph.to_json(indent=None), encoding="utf-8")
            resp["report_files"] = _diff_report_files(out_dir)
            sides = [body.get("old") or {}, body.get("new") or {}]
            _write_manifest(
                out_dir,
                "diff",
                [
                    _input_ref(sd.get("input") if sd.get("mode", "file") == "file" else None, f"{role}: {lab}")
                    for sd, role, lab in zip(sides, ("Old", "New"), (old_label, new_label))
                ],
                {"mode": result.mode, "id_map": body.get("id_map") or ""},
                {"mode": result.mode, **resp["summary"]},
            )
            return _json_resp(200, resp)

        if method == "GET" and path == "/api/da/preview":
            graph, _ = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            warnings_only = query.get("warnings_only", ["0"])[0] in {"1", "true", "yes"}
            rows, stats = build_da_rows(graph)
            sec_headers = rows[0]
            col_headers = rows[1]
            data_rows = rows[2:]
            if warnings_only:
                data_rows = [r for r in data_rows if r[-1].strip()]
            return _json_resp(200, {
                "section_headers": sec_headers,
                "headers": col_headers,
                "rows": data_rows[:500],
                "truncated": len(data_rows) > 500,
                "total_filtered_rows": len(data_rows),
                "stats": stats,
            })

        if method == "POST" and path == "/api/da/export":
            graph, g_label = state.get_graph(ws)
            if graph is None:
                return _json_resp(400, {"error": "グラフが読み込まれていません"})
            out_dir = _resolve_out_dir(
                state, str(body.get("out_dir") or "").strip(), "da", g_label.split(": ")[-1], str(body.get("on_existing") or "")
            )
            state.register_allowed_dir(out_dir)
            xlsx_p, csv_p = render_jp1_da(graph, out_dir)
            _write_manifest(
                out_dir, "da", [_input_ref(None, g_label)], {},
                {"source_system": graph.source_system, "nets": len(graph.get_nets())},
            )
            return _json_resp(200, {
                "out_dir": str(out_dir),
                "xlsx_path": str(xlsx_p),
                "csv_path": str(csv_p),
                "xlsx_download": f"/api/download?path={quote(str(xlsx_p))}",
                "csv_download": f"/api/download?path={quote(str(csv_p))}",
            })

        if method == "GET" and path == "/api/download":
            raw_path = query.get("path", [""])[0]
            if not raw_path or not state.is_path_allowed(raw_path):
                return _json_resp(403, {"error": "許可されていないファイルパスです"})
            target = Path(raw_path).resolve()
            if not target.is_file():
                return _json_resp(404, {"error": "ファイルが存在しません"})
            mime = "application/octet-stream"
            suf = target.suffix.lower()
            if suf == ".csv":
                mime = "text/csv; charset=utf-8"
            elif suf == ".json":
                mime = "application/json; charset=utf-8"
            elif suf == ".md":
                mime = "text/markdown; charset=utf-8"
            elif suf in {".drawio", ".xml"}:
                mime = "application/xml; charset=utf-8"
            elif suf == ".xlsx":
                mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            extra = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(target.name)}"}
            return 200, mime, target.read_bytes(), extra

        if method == "GET" and path == "/api/history":
            root = state.default_out_dir
            items = [
                _history_entry(d) for d in root.iterdir()
                if d.is_dir() and not d.is_symlink() and not _is_junction(d)
            ] if root.is_dir() else []
            items.sort(key=lambda e: e["created_at"], reverse=True)
            # shortcut: lists only the default output root, not folders the user chose; add a registry if needed
            return _json_resp(200, {"root": str(root), "items": items})

        if method == "POST" and path == "/api/history/load":
            d = _history_dir(state, str(body.get("path") or ""))
            ir_path = d / "ir.json"
            if not ir_path.is_file():
                raise ValueError("この出力には ir.json がないため、探索で開けません")
            graph = JobGraph.from_json(read_text_safe(ir_path, encoding="utf-8"))
            label = f"履歴: {d.name}"
            state.set_graph(graph, label, ws)
            return _json_resp(200, {"summary": _graph_summary_payload(graph, label)})

        if method == "POST" and path == "/api/history/diff":
            # Rebuild the Diff tab from a past diff folder: tables from diff_report.json, and the colored
            # view from diff_ir.json when the run saved one (diffs made before it existed: tables only).
            d = _history_dir(state, str(body.get("path") or ""))
            report = d / "diff_report.json"
            if not report.is_file():
                raise ValueError("この出力には diff_report.json がないため、Diff画面に復元できません")
            resp = json.loads(report.read_text(encoding="utf-8"))
            resp.setdefault("mode", "cross")
            resp["report_files"] = _diff_report_files(d)
            resp["restored_from"] = d.name
            overlay_file = d / DIFF_OVERLAY_NAME
            if overlay_file.is_file():
                overlay = JobGraph.from_json(overlay_file.read_text(encoding="utf-8"))
                resp["overlay_ws"] = _open_diff_view(state, overlay, f"差分（履歴）: {d.name}")
            return _json_resp(200, resp)

        if method == "POST" and path == "/api/history/meta":
            d = _history_dir(state, str(body.get("path") or ""))
            meta = _read_history_meta(d)
            if "memo" in body:
                memo = body.get("memo")
                if not isinstance(memo, str) or len(memo) > _MEMO_MAX:
                    raise ValueError(f"メモは{_MEMO_MAX}文字以内の文字列にしてください")
                meta["memo"] = memo.strip()
            if "pinned" in body:
                meta["pinned"] = bool(body.get("pinned"))
            before = d.stat()
            (d / HISTORY_META_NAME).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            os.utime(d, ns=(before.st_atime_ns, before.st_mtime_ns))
            return _json_resp(200, {"path": str(d), **meta})

        if method == "POST" and path == "/api/history/cleanup":
            # Old, unpinned outputs go to the recycle bin. dry_run (the default) only lists them.
            try:
                days = int(body.get("days", 90))
            except (TypeError, ValueError):
                days = -1
            if days < 1:
                raise ValueError("日数は1以上の整数で指定してください")
            root = state.default_out_dir
            now = datetime.datetime.now()
            targets = [
                e for e in (
                    _history_entry(d) for d in (root.iterdir() if root.is_dir() else [])
                    if d.is_dir() and not d.is_symlink() and not _is_junction(d)
                )
                if not e["pinned"] and _history_age_days(e, now) > days
            ]
            listed = [{"name": e["name"], "path": e["path"], "created_at": e["created_at"]} for e in targets]
            if body.get("dry_run", True) is not False:
                return _json_resp(200, {"dry_run": True, "days": days, "targets": listed})
            if not sys.platform.startswith("win"):
                return _json_resp(501, {"error": "ごみ箱への移動は Windows のみ対応しています"})
            # Move exactly what the user confirmed (the dry run's paths), and only those still eligible
            # now (a row pinned in the meantime is skipped).
            confirmed = body.get("paths")
            if confirmed is not None:
                if not isinstance(confirmed, list):
                    raise ValueError("paths は一覧で指定してください")
                wanted = {str(p) for p in confirmed}
                skipped = sorted(wanted - {e["path"] for e in listed})
                listed = [e for e in listed if e["path"] in wanted]
            else:
                skipped = []
            if not listed:
                return _json_resp(200, {"dry_run": False, "days": days, "trashed": [], "failed": [], "skipped": skipped})
            try:
                errors = _send_to_recycle_bin([_history_dir(state, e["path"]) for e in listed])
            except (OSError, subprocess.SubprocessError) as exc:
                errors = {e["path"]: str(exc) for e in listed}
            failed = [{"name": e["name"], "error": errors[e["path"]]} for e in listed if e["path"] in errors]
            trashed = [e["name"] for e in listed if e["path"] not in errors]
            return _json_resp(200, {"dry_run": False, "days": days, "trashed": trashed, "failed": failed, "skipped": skipped})

        if method == "POST" and path == "/api/history/trash":
            d = _history_dir(state, str(body.get("path") or ""))
            if not sys.platform.startswith("win"):
                return _json_resp(501, {"error": "ごみ箱への移動は Windows のみ対応しています"})
            errors = _send_to_recycle_bin([d])
            if errors:
                raise RuntimeError(f"ごみ箱へ移動できませんでした: {next(iter(errors.values()))}")
            return _json_resp(200, {"trashed": str(d)})

        if method == "POST" and path == "/api/open-folder":
            raw_path = str(body.get("path") or "")
            if not raw_path or not state.is_path_allowed(raw_path):
                return _json_resp(403, {"error": "許可されていないフォルダです"})
            target = Path(raw_path).resolve()
            # Folders only: os.startfile on a file would execute it (e.g. an uploaded .bat)
            if not target.is_dir():
                return _json_resp(404, {"error": "フォルダが見つかりません"})
            if sys.platform.startswith("win"):
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return _json_resp(200, {"opened": str(target)})

        return _json_resp(404, {"error": f"APIエンドポイントが見つかりません: {method} {path}"})
    except OutputDirInUse as exc:
        return _json_resp(409, {"error": str(exc), "code": "out_dir_in_use", "path": str(exc.path), "found": exc.found})
    except FileNotFoundError as exc:
        return _json_resp(404, {"error": str(exc)})
    except KeyError as exc:
        return _json_resp(404, {"error": str(exc)})
    except ValueError as exc:  # bad input from the user (missing data, wrong file, ...)
        return _json_resp(400, {"error": str(exc)})
    except Exception as exc:
        return _json_resp(500, {"error": str(exc)})
