"""draw.io XML (.drawio) renderer built via xml.etree.ElementTree."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType
from batchdrawio.layout import (
    DEFAULT_NODE_HEIGHT,
    DEFAULT_NODE_WIDTH,
    compute_node_positions,
)

_INVALID_FILE_RE = re.compile(r'[\\/:*?"<>|\s]+')


def _safe_id(prefix: str, raw: str) -> str:
    return f"{prefix}_{hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]}"


def _safe_file_stem(raw: str) -> str:
    cleaned = _INVALID_FILE_RE.sub("_", raw.strip("/")).strip("_") or "item"
    digest = hashlib.md5(raw.encode("utf-8")).hexdigest()[:6]
    return f"{cleaned[:44]}_{digest}"


def _node_style(node_type: NodeType) -> str:
    if node_type == NodeType.RECOVERY:
        return "rounded=1;whiteSpace=wrap;html=1;fillColor=#f8cecc;strokeColor=#b85450;dashed=1;"
    if node_type == NodeType.CONDITION:
        return "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;fillColor=#fff2cc;strokeColor=#d6b656;"
    if node_type == NodeType.EXTERNAL:
        return "rounded=1;whiteSpace=wrap;html=1;fillColor=#f5f5f5;strokeColor=#666666;dashed=1;"
    if node_type == NodeType.NET:
        return "rounded=1;whiteSpace=wrap;html=1;fillColor=#e1d5e7;strokeColor=#9673a6;fontStyle=1;"
    if node_type == NodeType.GROUP:
        return "swimlane;startSize=28;fillColor=#f0f4f8;strokeColor=#4a6fa5;fontStyle=1;"
    return "rounded=1;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;"


def _edge_style(edge_type: EdgeType) -> str:
    base = "edgeStyle=orthogonalEdgeStyle;rounded=1;jettySize=auto;html=1;endArrow=classic;"
    if edge_type == EdgeType.RECOVERY:
        return base + "strokeColor=#b85450;dashed=1;"
    if edge_type == EdgeType.CONDITIONAL:
        return base + "strokeColor=#d6b656;dashed=1;"
    if edge_type == EdgeType.CROSS_NET:
        return base + "strokeColor=#0066cc;strokeWidth=2;"
    return base + "strokeColor=#333333;"


def _new_diagram(name: str, diagram_id: str) -> tuple[ET.Element, ET.Element]:
    diagram = ET.Element("diagram", {"id": diagram_id, "name": name})
    model = ET.SubElement(
        diagram,
        "mxGraphModel",
        {
            "dx": "1422",
            "dy": "794",
            "grid": "1",
            "gridSize": "10",
            "guides": "1",
            "tooltips": "1",
            "connect": "1",
            "arrows": "1",
            "fold": "1",
            "page": "1",
            "pageScale": "1",
            "pageWidth": "1654",
            "pageHeight": "1169",
        },
    )
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", {"id": "0"})
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})
    return diagram, root


def _add_vertex(
    root: ET.Element,
    cell_id: str,
    label: str,
    x: int,
    y: int,
    w: int,
    h: int,
    style: str,
    parent: str = "1",
    metadata: Optional[dict] = None,
    link: Optional[str] = None,
) -> None:
    attrs = {"id": cell_id, "label": label}
    if link:
        attrs["link"] = link
    if metadata:
        for k, v in metadata.items():
            if v not in (None, ""):
                # Keep XML attribute names simple alphanumeric
                safe_key = re.sub(r"[^a-zA-Z0-9_]", "_", str(k))
                if safe_key and safe_key not in {"id", "label", "link"}:
                    attrs[safe_key] = str(v)

    obj = ET.SubElement(root, "UserObject", attrs)
    cell = ET.SubElement(
        obj,
        "mxCell",
        {"style": style, "vertex": "1", "parent": parent},
    )
    ET.SubElement(
        cell,
        "mxGeometry",
        {"x": str(x), "y": str(y), "width": str(w), "height": str(h), "as": "geometry"},
    )


def _add_edge_cell(
    root: ET.Element,
    cell_id: str,
    source_cell_id: str,
    target_cell_id: str,
    style: str,
    label: str = "",
    parent: str = "1",
) -> None:
    cell = ET.SubElement(
        root,
        "mxCell",
        {
            "id": cell_id,
            "value": label,
            "style": style,
            "edge": "1",
            "parent": parent,
            "source": source_cell_id,
            "target": target_cell_id,
        },
    )
    ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})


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


def _build_l1_diagram(
    graph: JobGraph,
    page_links: dict[str, str],
) -> ET.Element:
    diagram, root = _new_diagram("L1_Overview", "page_l1_overview")
    groups = sorted(graph.get_groups(), key=lambda n: n.name)
    nets = sorted(graph.get_root_nets(), key=lambda n: n.name)
    externals = sorted(
        [n for n in graph.nodes.values() if n.node_type == NodeType.EXTERNAL],
        key=lambda n: n.name,
    )

    nets_by_group: dict[Optional[str], list[JobNode]] = {}
    for net in nets:
        gid = graph.get_ancestor_group_id(net.id)
        nets_by_group.setdefault(gid, []).append(net)

    cell_ids: dict[str, str] = {}

    # Aggregate L1 edges between NET/EXTERNAL nodes
    l1_edges: list[JobEdge] = []
    seen_l1: set[tuple[str, str, str]] = set()
    for e in graph.edges:
        s_net = _resolve_owning_net(graph, e.source_id)
        t_net = _resolve_owning_net(graph, e.target_id)
        if s_net and t_net and s_net != t_net:
            key = (s_net, t_net, e.label)
            if key not in seen_l1:
                seen_l1.add(key)
                l1_edges.append(JobEdge(source_id=s_net, target_id=t_net, edge_type=EdgeType.CROSS_NET, label=e.label))

    # Lay out groups in a clean 2-column grid (or 3 columns for large landscapes)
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

        sub_pos = compute_node_positions(grp_nets, l1_edges, prefer_native_coords=False)
        max_rx = max((x + DEFAULT_NODE_WIDTH for x, _ in sub_pos.values()), default=240) + 30
        max_ry = max((y + DEFAULT_NODE_HEIGHT for _, y in sub_pos.values()), default=120) + 30
        gw = max(380, max_rx)
        gh = max(140, max_ry)

        g_cell_id = _safe_id("grp", grp.id)
        _add_vertex(root, g_cell_id, grp.name, gx, gy, gw, gh, _node_style(NodeType.GROUP), parent="1", metadata=grp.metadata)

        for net in grp_nets:
            nx, ny = sub_pos[net.id]
            n_cell_id = _safe_id("net", net.id)
            cell_ids[net.id] = n_cell_id
            _add_vertex(
                root,
                n_cell_id,
                net.name,
                nx,
                ny,
                DEFAULT_NODE_WIDTH,
                DEFAULT_NODE_HEIGHT,
                _node_style(NodeType.NET),
                parent=g_cell_id,
                metadata=net.metadata,
                link=page_links.get(net.id),
            )
        cur_col_y[col] = gy + gh + 40

    bottom_y = max(cur_col_y) if cur_col_y else 40
    # Ungrouped nets
    ungrouped = nets_by_group.get(None, [])
    if ungrouped:
        pos = compute_node_positions(ungrouped, l1_edges, prefer_native_coords=False)
        for net in ungrouped:
            nx, ny = pos[net.id]
            n_cell_id = _safe_id("net", net.id)
            cell_ids[net.id] = n_cell_id
            _add_vertex(
                root,
                n_cell_id,
                net.name,
                nx,
                bottom_y + ny,
                DEFAULT_NODE_WIDTH,
                DEFAULT_NODE_HEIGHT,
                _node_style(NodeType.NET),
                parent="1",
                metadata=net.metadata,
                link=page_links.get(net.id),
            )
        bottom_y += max((y for _, y in pos.values()), default=100) + 120

    # External nodes
    for idx, ext in enumerate(externals):
        ex = 40 + (idx % 5) * 200
        ey = bottom_y + (idx // 5) * 90
        e_cell_id = _safe_id("ext", ext.id)
        cell_ids[ext.id] = e_cell_id
        _add_vertex(
            root,
            e_cell_id,
            f"{ext.name}\n(External)",
            ex,
            ey,
            DEFAULT_NODE_WIDTH,
            DEFAULT_NODE_HEIGHT,
            _node_style(NodeType.EXTERNAL),
            parent="1",
            metadata=ext.metadata,
        )

    for idx, edge in enumerate(l1_edges):
        s_cid = cell_ids.get(edge.source_id)
        t_cid = cell_ids.get(edge.target_id)
        if s_cid and t_cid:
            _add_edge_cell(
                root,
                _safe_id("l1e", f"{idx}_{edge.source_id}_{edge.target_id}"),
                s_cid,
                t_cid,
                _edge_style(EdgeType.CROSS_NET),
                label=edge.label,
                parent="1",
            )

    return diagram


def _build_l2_diagram(
    graph: JobGraph,
    net: JobNode,
    diagram_id: str,
    hide_recovery: bool,
) -> ET.Element:
    tab_name = net.name[:30]
    diagram, root = _new_diagram(tab_name, diagram_id)

    descendants = graph.get_children(net.id)
    if hide_recovery:
        descendants = [n for n in descendants if n.node_type != NodeType.RECOVERY]

    local_ids = {n.id for n in descendants}
    relevant_edges: list[JobEdge] = []
    neighbor_ids: set[str] = set()
    for edge in graph.edges:
        if hide_recovery and edge.edge_type == EdgeType.RECOVERY:
            continue
        if edge.source_id in local_ids or edge.target_id in local_ids:
            if hide_recovery:
                s_node = graph.nodes.get(edge.source_id)
                t_node = graph.nodes.get(edge.target_id)
                if (s_node and s_node.node_type == NodeType.RECOVERY) or (
                    t_node and t_node.node_type == NodeType.RECOVERY
                ):
                    continue
            relevant_edges.append(edge)
            if edge.source_id not in local_ids:
                neighbor_ids.add(edge.source_id)
            if edge.target_id not in local_ids:
                neighbor_ids.add(edge.target_id)

    pos = compute_node_positions(descendants, relevant_edges, prefer_native_coords=True)
    container_w = max((x + DEFAULT_NODE_WIDTH for x, _ in pos.values()), default=360) + 50
    container_h = max((y + DEFAULT_NODE_HEIGHT for _, y in pos.values()), default=160) + 50

    net_cid = _safe_id("cnet", net.id)
    net_comment = (net.metadata.get("comment") or "").strip()
    if net_comment:
        net_title = f"{net.name} ({net_comment})"
    elif net.id != net.name:
        net_title = f"{net.name} ({net.id})"
    else:
        net_title = net.name
    _add_vertex(
        root,
        net_cid,
        net_title,
        40,
        40,
        max(420, container_w),
        max(220, container_h),
        _node_style(NodeType.GROUP),
        parent="1",
        metadata=net.metadata,
    )

    cell_ids: dict[str, str] = {}
    for node in descendants:
        nx, ny = pos[node.id]
        cid = _safe_id("node", node.id)
        cell_ids[node.id] = cid
        _add_vertex(
            root,
            cid,
            node.name,
            nx,
            ny,
            DEFAULT_NODE_WIDTH,
            DEFAULT_NODE_HEIGHT,
            _node_style(node.node_type),
            parent=net_cid,
            metadata=node.metadata,
        )

    # External / cross-net neighbors placed to the right of the swimlane
    ext_x = 40 + max(420, container_w) + 60
    for idx, nid in enumerate(sorted(neighbor_ids)):
        n_obj = graph.nodes.get(nid)
        if not n_obj:
            continue
        cid = _safe_id("nbr", nid)
        cell_ids[nid] = cid
        _add_vertex(
            root,
            cid,
            f"{n_obj.name}\n(External/Other Net)",
            ext_x,
            40 + idx * 90,
            DEFAULT_NODE_WIDTH,
            DEFAULT_NODE_HEIGHT,
            _node_style(NodeType.EXTERNAL),
            parent="1",
            metadata=n_obj.metadata,
        )

    for idx, edge in enumerate(relevant_edges):
        s_cid = cell_ids.get(edge.source_id)
        t_cid = cell_ids.get(edge.target_id)
        if s_cid and t_cid:
            _add_edge_cell(
                root,
                _safe_id("edge", f"{idx}_{edge.source_id}_{edge.target_id}"),
                s_cid,
                t_cid,
                _edge_style(edge.edge_type),
                label=edge.label,
                parent="1",
            )

    return diagram


def _write_mxfile(diagrams: list[ET.Element], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mxfile = ET.Element(
        "mxfile",
        {"host": "BatchDrawIO", "agent": "BatchDrawIO/0.1", "version": "24.7.0", "type": "device"},
    )
    for d in diagrams:
        mxfile.append(d)
    tree = ET.ElementTree(mxfile)
    ET.indent(tree, space="  ")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def render_drawio(
    graph: JobGraph,
    out_dir: str | Path,
    split_by: str = "group",
    hide_recovery: bool = False,
) -> list[Path]:
    """Render JobGraph to .drawio XML file(s) using single/group/net splitting."""
    base = Path(out_dir) / "drawio"
    base.mkdir(parents=True, exist_ok=True)
    nets = sorted(graph.get_nets(), key=lambda n: n.name)
    written: list[Path] = []

    if split_by == "single":
        page_ids = {net.id: _safe_id("page", net.id) for net in nets}
        page_links = {nid: f"data:page/id,{pid}" for nid, pid in page_ids.items()}
        diagrams = [_build_l1_diagram(graph, page_links=page_links)]
        for net in nets:
            diagrams.append(
                _build_l2_diagram(graph, net, diagram_id=page_ids[net.id], hide_recovery=hide_recovery)
            )
        out_path = base / "all_in_one.drawio"
        _write_mxfile(diagrams, out_path)
        written.append(out_path)
        return written

    if split_by == "net":
        page_links: dict[str, str] = {}
        for net in nets:
            rel = f"l2/{_safe_file_stem(net.id)}.drawio"
            page_links[net.id] = rel
            diag = _build_l2_diagram(graph, net, diagram_id=_safe_id("page", net.id), hide_recovery=hide_recovery)
            out_path = base / rel
            _write_mxfile([diag], out_path)
            written.append(out_path)
        l1_diag = _build_l1_diagram(graph, page_links=page_links)
        l1_path = base / "L1_overview.drawio"
        _write_mxfile([l1_diag], l1_path)
        written.insert(0, l1_path)
        return written

    # Default: split_by == "group" (recommended for 1,000+ jobs)
    nets_by_group: dict[str, list[JobNode]] = {}
    for net in nets:
        gid = graph.get_ancestor_group_id(net.id) or "UNGROUPED"
        nets_by_group.setdefault(gid, []).append(net)

    page_links = {}
    for gid, grp_nets in sorted(nets_by_group.items()):
        grp_file = f"groups/{_safe_file_stem(gid)}.drawio"
        diagrams: list[ET.Element] = []
        for net in grp_nets:
            pid = _safe_id("page", net.id)
            page_links[net.id] = f"{grp_file}#page_{pid}"
            diagrams.append(_build_l2_diagram(graph, net, diagram_id=pid, hide_recovery=hide_recovery))
        out_path = base / grp_file
        _write_mxfile(diagrams, out_path)
        written.append(out_path)

    l1_diag = _build_l1_diagram(graph, page_links=page_links)
    l1_path = base / "L1_overview.drawio"
    _write_mxfile([l1_diag], l1_path)
    written.insert(0, l1_path)
    return written
