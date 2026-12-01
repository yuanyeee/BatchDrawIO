"""draw.io XML (.drawio) renderer built via xml.etree.ElementTree."""

from __future__ import annotations

import bisect
import hashlib
import heapq
import html
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType
from batchdrawio.layout import compute_node_positions

_INVALID_FILE_RE = re.compile(r'[\\/:*?"<>|\s]+')

DRAWIO_NODE_WIDTH = 180
DRAWIO_NODE_HEIGHT = 64
DRAWIO_X_GAP = 270
DRAWIO_Y_GAP = 114
DRAWIO_PADDING_X = 50
DRAWIO_PADDING_Y = 66

Rect = tuple[int, int, int, int]
Point = tuple[int, int]


def _safe_id(prefix: str, raw: str) -> str:
    return f"{prefix}_{hashlib.md5(raw.encode('utf-8')).hexdigest()[:12]}"


def _safe_file_stem(raw: str) -> str:
    cleaned = _INVALID_FILE_RE.sub("_", raw.strip("/")).strip("_") or "item"
    digest = hashlib.md5(raw.encode("utf-8")).hexdigest()[:6]
    return f"{cleaned[:44]}_{digest}"


def _format_box_label(name: str, comment: str = "", fallback_paren: str = "") -> str:
    safe_name = html.escape(name, quote=True)
    cmt = comment.strip()
    if cmt:
        safe_cmt = html.escape(cmt, quote=True)
        return (
            f"<b>{safe_name}</b><br/>"
            f'<font style="font-size:10px;color:#444444;">({safe_cmt})</font>'
        )
    fb = fallback_paren.strip()
    if fb:
        safe_fb = html.escape(fb, quote=True)
        return (
            f"<b>{safe_name}</b><br/>"
            f'<font style="font-size:10px;color:#666666;">({safe_fb})</font>'
        )
    return f"<b>{safe_name}</b>"


def _is_deprecated(meta: Optional[dict]) -> bool:
    return bool(meta and (meta.get("old_master") or meta.get("pending_delete")))


def _node_style(node_type: NodeType, header_height: int = 30, deprecated: bool = False) -> str:
    if deprecated:
        if node_type == NodeType.GROUP:
            return (
                f"swimlane;startSize={header_height};html=1;whiteSpace=wrap;"
                "fillColor=#d1d5db;swimlaneFillColor=#f3f4f6;strokeColor=#6b7280;"
                "fontColor=#374151;dashed=1;fontStyle=1;"
            )
        if node_type == NodeType.CONDITION:
            return (
                "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;"
                "verticalAlign=middle;align=center;fillColor=#e5e7eb;strokeColor=#6b7280;"
                "fontColor=#4b5563;dashed=1;"
            )
        return (
            "rounded=1;whiteSpace=wrap;html=1;verticalAlign=middle;align=center;"
            "fillColor=#e5e7eb;strokeColor=#6b7280;fontColor=#4b5563;dashed=1;"
        )
    if node_type == NodeType.RECOVERY:
        return (
            "rounded=1;whiteSpace=wrap;html=1;verticalAlign=middle;align=center;"
            "fillColor=#f8cecc;strokeColor=#b85450;dashed=1;"
        )
    if node_type == NodeType.CONDITION:
        return (
            "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;"
            "verticalAlign=middle;align=center;fillColor=#fff2cc;strokeColor=#d6b656;"
        )
    if node_type == NodeType.EXTERNAL:
        return (
            "rounded=1;whiteSpace=wrap;html=1;verticalAlign=middle;align=center;"
            "fillColor=#f5f5f5;strokeColor=#666666;dashed=1;"
        )
    if node_type == NodeType.NET:
        return (
            "rounded=1;whiteSpace=wrap;html=1;verticalAlign=middle;align=center;"
            "fillColor=#e1d5e7;strokeColor=#9673a6;"
        )
    if node_type == NodeType.GROUP:
        return (
            f"swimlane;startSize={header_height};html=1;whiteSpace=wrap;"
            "fillColor=#f0f4f8;strokeColor=#4a6fa5;fontStyle=1;"
        )
    return (
        "rounded=1;whiteSpace=wrap;html=1;verticalAlign=middle;align=center;"
        "fillColor=#dae8fc;strokeColor=#6c8ebf;"
    )


def _edge_style(edge_type: EdgeType, port_style: str = "", deprecated: bool = False) -> str:
    base = (
        "edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;"
        "jettySize=12;html=1;endArrow=classic;"
    ) + port_style
    if deprecated:
        return base + "strokeColor=#9ca3af;dashed=1;"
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
            if v not in (None, "") and not isinstance(v, (dict, list)):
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
    waypoints: Optional[list[Point]] = None,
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
    geom = ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
    if waypoints:
        arr = ET.SubElement(geom, "Array", {"as": "points"})
        for wx, wy in waypoints:
            ET.SubElement(arr, "mxPoint", {"x": str(wx), "y": str(wy)})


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
    last_net: Optional[str] = None
    while cur is not None and cur.id not in visited:
        visited.add(cur.id)
        if cur.node_type == NodeType.EXTERNAL:
            return cur.id
        if cur.node_type == NodeType.NET:
            last_net = cur.id
        if cur.parent_id is None:
            break
        cur = graph.nodes.get(cur.parent_id)
    return last_net


def _seg_hits_rect(x1: int, y1: int, x2: int, y2: int, rect: Rect, pad: int = 6) -> bool:
    """Return True if axis-aligned segment intersects padded rect interior/boundary."""
    rx, ry, rw, rh = rect
    left = rx - pad
    right = rx + rw + pad
    top = ry - pad
    bottom = ry + rh + pad
    if x1 == x2:
        if left < x1 < right:
            lo, hi = (y1, y2) if y1 <= y2 else (y2, y1)
            return hi > top and lo < bottom
        return False
    if y1 == y2:
        if top < y1 < bottom:
            lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
            return hi > left and lo < right
        return False
    # Fallback bounding-box check for non-axis-aligned segment (should never occur)
    min_x, max_x = min(x1, x2), max(x1, x2)
    min_y, max_y = min(y1, y2), max(y1, y2)
    return max_x > left and min_x < right and max_y > top and min_y < bottom


def _seg_clear(x1: int, y1: int, x2: int, y2: int, obstacles: list[Rect], pad: int = 6) -> bool:
    # Inlined _seg_hits_rect: this is the hottest loop on large pages (tens of millions of checks).
    if x1 != x2 and y1 != y2:
        return not any(_seg_hits_rect(x1, y1, x2, y2, r, pad=pad) for r in obstacles)
    lo_x, hi_x = (x1, x2) if x1 <= x2 else (x2, x1)
    lo_y, hi_y = (y1, y2) if y1 <= y2 else (y2, y1)
    if x1 == x2:
        for rx, ry, rw, rh in obstacles:
            if rx - pad < x1 < rx + rw + pad and hi_y > ry - pad and lo_y < ry + rh + pad:
                return False
        return True
    for rx, ry, rw, rh in obstacles:
        if ry - pad < y1 < ry + rh + pad and hi_x > rx - pad and lo_x < rx + rw + pad:
            return False
    return True


def _port_coords(rect: Rect, side: str) -> tuple[Point, float, float, int, int]:
    rx, ry, rw, rh = rect
    if side == "right":
        return (rx + rw, ry + rh // 2), 1.0, 0.5, 1, 0
    if side == "left":
        return (rx, ry + rh // 2), 0.0, 0.5, -1, 0
    if side == "top":
        return (rx + rw // 2, ry), 0.5, 0.0, 0, -1
    # "bottom"
    return (rx + rw // 2, ry + rh), 0.5, 1.0, 0, 1


def _simplify_orthogonal(p_exit: Point, mid_pts: list[Point], p_entry: Point) -> list[Point]:
    raw = [p_exit, *mid_pts, p_entry]
    dedup: list[Point] = []
    for pt in raw:
        if not dedup or dedup[-1] != pt:
            dedup.append(pt)
    if len(dedup) <= 2:
        return []
    cleaned: list[Point] = [dedup[0]]
    for i in range(1, len(dedup) - 1):
        ax, ay = cleaned[-1]
        bx, by = dedup[i]
        cx, cy = dedup[i + 1]
        if (ax == bx == cx) or (ay == by == cy):
            continue
        cleaned.append((bx, by))
    cleaned.append(dedup[-1])
    return cleaned[1:-1]


def _path_is_clear(
    p_exit: Point,
    wps: list[Point],
    p_entry: Point,
    exit_dir: Point,
    entry_dir: Point,
    src_rect: Rect,
    tgt_rect: Rect,
    obstacles: list[Rect],
    pad: int = 6,
) -> bool:
    pts = [p_exit, *wps, p_entry]
    if len(pts) < 2:
        return False

    # Check outward exit direction from source box
    dx0 = pts[1][0] - pts[0][0]
    dy0 = pts[1][1] - pts[0][1]
    if exit_dir[0] != 0:
        if dy0 != 0 or dx0 * exit_dir[0] < 6:
            return False
    else:
        if dx0 != 0 or dy0 * exit_dir[1] < 6:
            return False

    # Check inward entry direction into target box (reversed vector must point outward from tgt)
    dxn = pts[-2][0] - pts[-1][0]
    dyn = pts[-2][1] - pts[-1][1]
    if entry_dir[0] != 0:
        if dyn != 0 or dxn * entry_dir[0] < 6:
            return False
    else:
        if dxn != 0 or dyn * entry_dir[1] < 6:
            return False

    n_segs = len(pts) - 1
    for i in range(n_segs):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        if x1 != x2 and y1 != y2:
            return False
        if not _seg_clear(x1, y1, x2, y2, obstacles, pad=pad):
            return False
        if 0 < i < n_segs - 1:
            if _seg_hits_rect(x1, y1, x2, y2, src_rect, pad=4) or _seg_hits_rect(x1, y1, x2, y2, tgt_rect, pad=4):
                return False
    return True


def _build_corridors(all_rects: list[Rect]) -> tuple[list[int], list[int]]:
    if not all_rects:
        return [0], [0]

    min_x = min(r[0] for r in all_rects)
    max_x = max(r[0] + r[2] for r in all_rects)
    min_y = min(r[1] for r in all_rects)
    max_y = max(r[1] + r[3] for r in all_rects)

    def _axis_corridors(intervals: list[tuple[int, int]], lo_bound: int, hi_bound: int) -> list[int]:
        pts: set[int] = {lo_bound - 32, lo_bound - 18, hi_bound + 18, hi_bound + 32}
        # Merged interval midpoints
        sorted_iv = sorted(intervals)
        merged: list[tuple[int, int]] = []
        for s, e in sorted_iv:
            if not merged or s > merged[-1][1] + 12:
                merged.append((s, e))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        for i in range(len(merged) - 1):
            pts.add((merged[i][1] + merged[i + 1][0]) // 2)

        # Pairwise consecutive gaps (helps with staggered columns across groups)
        starts = sorted({s for s, _ in sorted_iv})
        ends = sorted({e for _, e in sorted_iv})
        for e in ends:
            pts.add(e + 22)
        for s in starts:
            pts.add(s - 22)
        return sorted(pts)

    xs = _axis_corridors([(r[0], r[0] + r[2]) for r in all_rects], min_x, max_x)
    ys = _axis_corridors([(r[1], r[1] + r[3]) for r in all_rects], min_y, max_y)
    return xs, ys


def _cap_axis_coords(coords: list[int], focus: list[int], limit: int = 38) -> list[int]:
    if len(coords) <= limit:
        return coords
    # Always keep outer 2 bounds on each end + focus coords + nearest corridors to focus bounds
    kept: set[int] = set(coords[:2]) | set(coords[-2:]) | set(focus)
    f_min, f_max = min(focus), max(focus)
    f_mid = (f_min + f_max) // 2
    by_dist = sorted(
        coords,
        key=lambda c: (0 if f_min <= c <= f_max else 1, abs(c - f_mid)),
    )
    for c in by_dist:
        if len(kept) >= limit:
            break
        kept.add(c)
    return sorted(kept)


def _dijkstra_orthogonal(
    src_rect: Rect,
    tgt_rect: Rect,
    obstacles: list[Rect],
    x_corridors: list[int],
    y_corridors: list[int],
) -> Optional[tuple[str, list[Point]]]:
    stub = 22
    sx, sy, sw, sh = src_rect
    tx, ty, tw, th = tgt_rect

    src_candidates: list[tuple[Point, float, float, Point, Point]] = []
    for side in ("right", "bottom", "top", "left"):
        p_ex, ex, ey, dx, dy = _port_coords(src_rect, side)
        p_st = (p_ex[0] + dx * stub, p_ex[1] + dy * stub)
        if _seg_clear(p_ex[0], p_ex[1], p_st[0], p_st[1], obstacles, pad=6):
            src_candidates.append((p_ex, ex, ey, (dx, dy), p_st))

    tgt_candidates: list[tuple[Point, float, float, Point, Point]] = []
    for side in ("left", "top", "bottom", "right"):
        p_en, enx, eny, dx, dy = _port_coords(tgt_rect, side)
        p_st = (p_en[0] + dx * stub, p_en[1] + dy * stub)
        if _seg_clear(p_st[0], p_st[1], p_en[0], p_en[1], obstacles, pad=6):
            tgt_candidates.append((p_en, enx, eny, (dx, dy), p_st))

    if not src_candidates or not tgt_candidates:
        return None

    focus_x = [c[4][0] for c in src_candidates] + [c[4][0] for c in tgt_candidates] + [sx + sw // 2, tx + tw // 2]
    focus_y = [c[4][1] for c in src_candidates] + [c[4][1] for c in tgt_candidates] + [sy + sh // 2, ty + th // 2]

    xs = _cap_axis_coords(sorted(set(x_corridors) | set(focus_x)), focus_x, limit=38)
    ys = _cap_axis_coords(sorted(set(y_corridors) | set(focus_y)), focus_y, limit=38)
    x_idx = {v: i for i, v in enumerate(xs)}
    y_idx = {v: i for i, v in enumerate(ys)}
    nx_len, ny_len = len(xs), len(ys)

    all_block = obstacles + [src_rect, tgt_rect]
    # Filter obstacles to bounding area of grid
    gx_min, gx_max = xs[0], xs[-1]
    gy_min, gy_max = ys[0], ys[-1]
    local_obs = [
        r for r in all_block
        if r[0] + r[2] + 8 >= gx_min and r[0] - 8 <= gx_max and r[1] + r[3] + 8 >= gy_min and r[1] - 8 <= gy_max
    ]

    # Precompute blocked grid segments once (same test as _seg_hits_rect) instead of scanning every
    # obstacle on every Dijkstra step: large nested pages have hundreds of obstacles per edge.
    blocked_h: set[tuple[int, int]] = set()  # (ix, iy) -> (ix + 1, iy)
    blocked_v: set[tuple[int, int]] = set()  # (ix, iy) -> (ix, iy + 1)
    for r in local_obs:
        pad = 4 if (r == src_rect or r == tgt_rect) else 6
        left, right = r[0] - pad, r[0] + r[2] + pad
        top, bottom = r[1] - pad, r[1] + r[3] + pad
        seg_x = range(max(0, bisect.bisect_right(xs, left) - 1), min(nx_len - 1, bisect.bisect_left(xs, right)))
        seg_y = range(max(0, bisect.bisect_right(ys, top) - 1), min(ny_len - 1, bisect.bisect_left(ys, bottom)))
        for iy in range(bisect.bisect_right(ys, top), bisect.bisect_left(ys, bottom)):
            blocked_h.update((ix, iy) for ix in seg_x)
        for ix in range(bisect.bisect_right(xs, left), bisect.bisect_left(xs, right)):
            blocked_v.update((ix, iy) for iy in seg_y)

    def _grid_seg_ok(ix: int, iy: int, nix: int, niy: int) -> bool:
        if iy == niy:
            return (min(ix, nix), iy) not in blocked_h
        return (ix, min(iy, niy)) not in blocked_v

    for s_ex, ex_f, ey_f, s_dir, s_st in src_candidates:
        for t_en, enx_f, eny_f, t_dir, t_st in tgt_candidates:
            start_ix, start_iy = x_idx[s_st[0]], y_idx[s_st[1]]
            goal_ix, goal_iy = x_idx[t_st[0]], y_idx[t_st[1]]

            # (cost, ix, iy, dir_idx) dir_idx: 0=horiz, 1=vert
            pq: list[tuple[int, int, int, int]] = []
            init_dir = 0 if s_dir[0] != 0 else 1
            best: dict[tuple[int, int, int], int] = {}
            parent: dict[tuple[int, int, int], Optional[tuple[int, int, int]]] = {}

            for d0 in (init_dir, 1 - init_dir):
                st_key = (start_ix, start_iy, d0)
                init_cost = 0 if d0 == init_dir else 10000
                best[st_key] = init_cost
                parent[st_key] = None
                heapq.heappush(pq, (init_cost, start_ix, start_iy, d0))

            goal_state: Optional[tuple[int, int, int]] = None
            while pq:
                cost, ix, iy, d = heapq.heappop(pq)
                state = (ix, iy, d)
                if cost > best.get(state, 10**12):
                    continue
                if ix == goal_ix and iy == goal_iy:
                    goal_state = state
                    break

                cx, cy = xs[ix], ys[iy]
                # 4 orthogonal neighbors
                neighbors = []
                if ix > 0:
                    neighbors.append((ix - 1, iy, 0, abs(cx - xs[ix - 1])))
                if ix + 1 < nx_len:
                    neighbors.append((ix + 1, iy, 0, abs(xs[ix + 1] - cx)))
                if iy > 0:
                    neighbors.append((ix, iy - 1, 1, abs(cy - ys[iy - 1])))
                if iy + 1 < ny_len:
                    neighbors.append((ix, iy + 1, 1, abs(ys[iy + 1] - cy)))

                for nix, niy, nd, dist in neighbors:
                    if not _grid_seg_ok(ix, iy, nix, niy):
                        continue
                    turn_penalty = 0 if nd == d else 10000
                    nc = cost + dist + turn_penalty
                    nstate = (nix, niy, nd)
                    if nc < best.get(nstate, 10**12):
                        best[nstate] = nc
                        parent[nstate] = state
                        heapq.heappush(pq, (nc, nix, niy, nd))

            if goal_state is None:
                continue

            # Reconstruct stub path
            path_pts: list[Point] = []
            cur_st: Optional[tuple[int, int, int]] = goal_state
            while cur_st is not None:
                path_pts.append((xs[cur_st[0]], ys[cur_st[1]]))
                cur_st = parent[cur_st]
            path_pts.reverse()

            wps = _simplify_orthogonal(s_ex, path_pts, t_en)
            if _path_is_clear(s_ex, wps, t_en, s_dir, t_dir, src_rect, tgt_rect, obstacles, pad=6):
                port_style = f"exitX={ex_f};exitY={ey_f};exitDx=0;exitDy=0;entryX={enx_f};entryY={eny_f};entryDx=0;entryDy=0;"
                return port_style, wps

    return None


def _route_orthogonal_edge(
    src_id: str,
    tgt_id: str,
    abs_rects: dict[str, Rect],
    header_obstacles: list[Rect],
    x_corridors: list[int],
    y_corridors: list[int],
    lane_counts: dict[tuple[str, int], int],
) -> tuple[str, list[Point]]:
    src_rect = abs_rects[src_id]
    tgt_rect = abs_rects[tgt_id]
    obstacles = [r for nid, r in abs_rects.items() if nid not in (src_id, tgt_id)] + header_obstacles

    sx, sy, sw, sh = src_rect
    tx, ty, tw, th = tgt_rect
    src_cx, src_cy = sx + sw // 2, sy + sh // 2
    tgt_cx, tgt_cy = tx + tw // 2, ty + th // 2

    def _try_candidate(
        s_side: str,
        t_side: str,
        raw_wps: list[Point],
        lane_key: Optional[tuple[str, int]] = None,
    ) -> Optional[tuple[str, list[Point]]]:
        p_exit, ex, ey, s_dir_x, s_dir_y = _port_coords(src_rect, s_side)
        p_entry, enx, eny, t_dir_x, t_dir_y = _port_coords(tgt_rect, t_side)
        wps = _simplify_orthogonal(p_exit, raw_wps, p_entry)
        if _path_is_clear(
            p_exit,
            wps,
            p_entry,
            (s_dir_x, s_dir_y),
            (t_dir_x, t_dir_y),
            src_rect,
            tgt_rect,
            obstacles,
            pad=6,
        ):
            if lane_key is not None:
                lane_counts[lane_key] = lane_counts.get(lane_key, 0) + 1
            port_style = (
                f"exitX={ex};exitY={ey};exitDx=0;exitDy=0;"
                f"entryX={enx};entryY={eny};entryDx=0;entryDy=0;"
            )
            return port_style, wps
        return None

    def _lane_offsets(axis: str, base_val: int) -> tuple[list[int], tuple[str, int]]:
        key = (axis, round(base_val / 16))
        used = lane_counts.get(key, 0)
        shift_cycle = [0, 8, -8, 16, -16]
        idx = used % len(shift_cycle)
        ordered = shift_cycle[idx:] + shift_cycle[:idx]
        return [base_val + off for off in ordered], key

    # 1. Standard left-to-right flow
    if sx + sw + 16 <= tx:
        p_exit, *_ = _port_coords(src_rect, "right")
        p_entry, *_ = _port_coords(tgt_rect, "left")
        sy_m, ty_m = p_exit[1], p_entry[1]
        if sy_m == ty_m:
            res = _try_candidate("right", "left", [])
            if res is not None:
                return res

        mid_x = (p_exit[0] + p_entry[0]) // 2
        x_cands = [mid_x] + [
            xc for xc in x_corridors if p_exit[0] + 10 <= xc <= p_entry[0] - 10
        ] + [p_exit[0] + 24, p_entry[0] - 24]
        x_cands_sorted = sorted(dict.fromkeys(x_cands), key=lambda x: abs(x - mid_x))
        for bx_base in x_cands_sorted[:6]:
            bx_vals, lkey = _lane_offsets("x", bx_base)
            for bx in bx_vals:
                if p_exit[0] + 8 <= bx <= p_entry[0] - 8:
                    res = _try_candidate("right", "left", [(bx, sy_m), (bx, ty_m)], lkey)
                    if res is not None:
                        return res

        # 4-point corridor detour around middle obstacles
        x1_cands = [p_exit[0] + 22, p_exit[0] + 34, p_exit[0] + 14] + [
            xc for xc in x_corridors if p_exit[0] + 10 <= xc <= p_exit[0] + 120
        ]
        x2_cands = [p_entry[0] - 22, p_entry[0] - 34, p_entry[0] - 14] + [
            xc for xc in x_corridors if p_entry[0] - 120 <= xc <= p_entry[0] - 10
        ]
        mid_y = (sy_m + ty_m) // 2
        y_sorted = sorted(y_corridors, key=lambda y: abs(y - mid_y))
        for ry_base in y_sorted[:14]:
            ry_vals, lkey = _lane_offsets("y", ry_base)
            for ry in ry_vals:
                for x1 in x1_cands[:3]:
                    for x2 in x2_cands[:3]:
                        if x1 < x2:
                            res = _try_candidate(
                                "right",
                                "left",
                                [(x1, sy_m), (x1, ry), (x2, ry), (x2, ty_m)],
                                lkey,
                            )
                            if res is not None:
                                return res

    # 2. Same-column vertical flow (downward or upward)
    x_overlap = min(sx + sw, tx + tw) - max(sx, tx)
    if x_overlap > -20:
        if sy + sh + 16 <= ty:
            res = _try_candidate("bottom", "top", [])
            if res is not None and src_cx == tgt_cx:
                return res
            mid_y = (sy + sh + ty) // 2
            y_cands = [mid_y] + [yc for yc in y_corridors if sy + sh + 10 <= yc <= ty - 10]
            for by_base in sorted(dict.fromkeys(y_cands), key=lambda y: abs(y - mid_y))[:6]:
                by_vals, lkey = _lane_offsets("y", by_base)
                for by in by_vals:
                    res = _try_candidate("bottom", "top", [(src_cx, by), (tgt_cx, by)], lkey)
                    if res is not None:
                        return res

        if ty + th + 16 <= sy:
            res = _try_candidate("top", "bottom", [])
            if res is not None and src_cx == tgt_cx:
                return res
            mid_y = (ty + th + sy) // 2
            y_cands = [mid_y] + [yc for yc in y_corridors if ty + th + 10 <= yc <= sy - 10]
            for by_base in sorted(dict.fromkeys(y_cands), key=lambda y: abs(y - mid_y))[:6]:
                by_vals, lkey = _lane_offsets("y", by_base)
                for by in by_vals:
                    res = _try_candidate("top", "bottom", [(src_cx, by), (tgt_cx, by)], lkey)
                    if res is not None:
                        return res

        # Sideways C-detour to the right or left
        right_edge = max(sx + sw, tx + tw)
        left_edge = min(sx, tx)
        x_right = sorted([xc for xc in x_corridors if xc >= right_edge + 14] + [right_edge + 24])
        for rx_base in x_right[:5]:
            rx_vals, lkey = _lane_offsets("x", rx_base)
            for rx in rx_vals:
                res = _try_candidate("right", "right", [(rx, src_cy), (rx, tgt_cy)], lkey)
                if res is not None:
                    return res
        x_left = sorted([xc for xc in x_corridors if xc <= left_edge - 14] + [left_edge - 24], reverse=True)
        for lx_base in x_left[:5]:
            lx_vals, lkey = _lane_offsets("x", lx_base)
            for lx in lx_vals:
                res = _try_candidate("left", "left", [(lx, src_cy), (lx, tgt_cy)], lkey)
                if res is not None:
                    return res

    # 3. Right-to-left / backward or diagonal cases
    if tx + tw <= sx + 16 or True:
        # Mirror of case 1: a target to the left (e.g. a snake layout's reversed row) gets a straight
        # left-exit -> right-entry line, or one bend, before any loop over the top/bottom is tried.
        if tx + tw + 16 <= sx:
            p_exit, *_ = _port_coords(src_rect, "left")
            p_entry, *_ = _port_coords(tgt_rect, "right")
            if p_exit[1] == p_entry[1]:
                res = _try_candidate("left", "right", [])
                if res is not None:
                    return res
            mid_x = (p_exit[0] + p_entry[0]) // 2
            for bx_base in sorted({mid_x, p_exit[0] - 24, p_entry[0] + 24}, key=lambda x: abs(x - mid_x)):
                bx_vals, lkey = _lane_offsets("x", bx_base)
                for bx in bx_vals:
                    if p_entry[0] + 8 <= bx <= p_exit[0] - 8:
                        res = _try_candidate("left", "right", [(bx, p_exit[1]), (bx, p_entry[1])], lkey)
                        if res is not None:
                            return res

        mid_y = (src_cy + tgt_cy) // 2
        y_sorted = sorted(y_corridors, key=lambda y: abs(y - mid_y))

        # Top-top or bottom-bottom loop
        for ry_base in y_sorted[:12]:
            ry_vals, lkey = _lane_offsets("y", ry_base)
            for ry in ry_vals:
                if ry <= min(sy, ty) - 12:
                    res = _try_candidate("top", "top", [(src_cx, ry), (tgt_cx, ry)], lkey)
                    if res is not None:
                        return res
                if ry >= max(sy + sh, ty + th) + 12:
                    res = _try_candidate("bottom", "bottom", [(src_cx, ry), (tgt_cx, ry)], lkey)
                    if res is not None:
                        return res

        # 4-point right-exit -> corridor -> left-entry
        for ry_base in y_sorted[:12]:
            ry_vals, lkey = _lane_offsets("y", ry_base)
            for ry in ry_vals:
                for off_x in (22, 34):
                    x1 = sx + sw + off_x
                    x2 = tx - off_x
                    res = _try_candidate(
                        "right",
                        "left",
                        [(x1, src_cy), (x1, ry), (x2, ry), (x2, tgt_cy)],
                        lkey,
                    )
                    if res is not None:
                        return res

    # 4. Guaranteed orthogonal grid shortest-path fallback
    dijk = _dijkstra_orthogonal(src_rect, tgt_rect, obstacles, x_corridors, y_corridors)
    if dijk is not None:
        return dijk

    return "", []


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
    abs_rects: dict[str, Rect] = {}
    header_obstacles: list[Rect] = []

    # Aggregate L1 edges between root NET/EXTERNAL nodes
    l1_edges: list[JobEdge] = []
    seen_l1: set[tuple[str, str, str]] = set()
    for e in graph.edges:
        s_net = _resolve_root_net(graph, e.source_id)
        t_net = _resolve_root_net(graph, e.target_id)
        if s_net and t_net and s_net != t_net:
            key = (s_net, t_net, e.label)
            if key not in seen_l1:
                seen_l1.add(key)
                l1_edges.append(
                    JobEdge(source_id=s_net, target_id=t_net, edge_type=EdgeType.CROSS_NET, label=e.label)
                )

    # Precompute each non-empty group layout & dimensions to guarantee zero group overlap
    group_specs: list[tuple[JobNode, list[JobNode], dict[str, Point], int, int, int]] = []
    for grp in groups:
        grp_nets = nets_by_group.get(grp.id, [])
        if not grp_nets:
            continue
        grp_cmt = (grp.metadata.get("comment") or "").strip()
        header_h = 46 if grp_cmt else 30
        sub_pos = compute_node_positions(
            grp_nets,
            l1_edges,
            prefer_native_coords=False,
            x_gap=DRAWIO_X_GAP,
            y_gap=DRAWIO_Y_GAP,
            padding_x=DRAWIO_PADDING_X,
            padding_y=header_h + 26,
        )
        max_rx = max((x + DRAWIO_NODE_WIDTH for x, _ in sub_pos.values()), default=260)
        max_ry = max((y + DRAWIO_NODE_HEIGHT for _, y in sub_pos.values()), default=130)
        gw = max(380, max_rx + 50)
        gh = max(160, max_ry + 40)
        group_specs.append((grp, grp_nets, sub_pos, gw, gh, header_h))

    cols = 3 if len(group_specs) >= 6 else 2
    col_buckets: list[list[tuple[JobNode, list[JobNode], dict[str, Point], int, int, int]]] = [
        [] for _ in range(cols)
    ]
    for idx, spec in enumerate(group_specs):
        col_buckets[idx % cols].append(spec)

    col_max_w = [
        max((spec[3] for spec in bucket), default=380) for bucket in col_buckets
    ]
    col_x_start: list[int] = []
    cur_x = 40
    for c in range(cols):
        col_x_start.append(cur_x)
        cur_x += col_max_w[c] + 100

    cur_col_y = [40] * cols
    for c, bucket in enumerate(col_buckets):
        gx = col_x_start[c]
        for grp, grp_nets, sub_pos, gw, gh, header_h in bucket:
            gy = cur_col_y[c]
            g_cell_id = _safe_id("grp", grp.id)
            grp_label = _format_box_label(grp.name, grp.metadata.get("comment", ""))
            _add_vertex(
                root,
                g_cell_id,
                grp_label,
                gx,
                gy,
                gw,
                gh,
                _node_style(NodeType.GROUP, header_height=header_h),
                parent="1",
                metadata=grp.metadata,
            )
            header_obstacles.append((gx, gy, gw, header_h))

            for net in grp_nets:
                nx, ny = sub_pos[net.id]
                n_cell_id = _safe_id("net", net.id)
                cell_ids[net.id] = n_cell_id
                abs_rects[net.id] = (gx + nx, gy + ny, DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
                net_dep = _is_deprecated(net.metadata)
                raw_cmt = str(net.metadata.get("comment") or "").strip()
                st_lbl = str(net.metadata.get("status_label") or "").strip()
                disp_cmt = f"[{st_lbl}] {raw_cmt}".strip() if (net_dep and st_lbl) else raw_cmt
                net_label = _format_box_label(net.name, disp_cmt)
                _add_vertex(
                    root,
                    n_cell_id,
                    net_label,
                    nx,
                    ny,
                    DRAWIO_NODE_WIDTH,
                    DRAWIO_NODE_HEIGHT,
                    _node_style(NodeType.NET, deprecated=net_dep),
                    parent=g_cell_id,
                    metadata=net.metadata,
                    link=page_links.get(net.id),
                )
            cur_col_y[c] = gy + gh + 70

    bottom_y = max(cur_col_y) if cur_col_y else 40
    ungrouped = nets_by_group.get(None, [])
    if ungrouped:
        pos = compute_node_positions(
            ungrouped,
            l1_edges,
            prefer_native_coords=False,
            x_gap=DRAWIO_X_GAP,
            y_gap=DRAWIO_Y_GAP,
            padding_x=DRAWIO_PADDING_X,
            padding_y=DRAWIO_PADDING_Y,
        )
        for net in ungrouped:
            nx, ny = pos[net.id]
            n_cell_id = _safe_id("net", net.id)
            cell_ids[net.id] = n_cell_id
            abs_y = bottom_y + ny
            abs_rects[net.id] = (nx, abs_y, DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
            net_dep = _is_deprecated(net.metadata)
            raw_cmt = str(net.metadata.get("comment") or "").strip()
            st_lbl = str(net.metadata.get("status_label") or "").strip()
            disp_cmt = f"[{st_lbl}] {raw_cmt}".strip() if (net_dep and st_lbl) else raw_cmt
            net_label = _format_box_label(net.name, disp_cmt)
            _add_vertex(
                root,
                n_cell_id,
                net_label,
                nx,
                abs_y,
                DRAWIO_NODE_WIDTH,
                DRAWIO_NODE_HEIGHT,
                _node_style(NodeType.NET, deprecated=net_dep),
                parent="1",
                metadata=net.metadata,
                link=page_links.get(net.id),
            )
        bottom_y += max((y for _, y in pos.values()), default=100) + DRAWIO_Y_GAP + 40

    for idx, ext in enumerate(externals):
        ex = 40 + (idx % 5) * DRAWIO_X_GAP
        ey = bottom_y + (idx // 5) * DRAWIO_Y_GAP
        e_cell_id = _safe_id("ext", ext.id)
        cell_ids[ext.id] = e_cell_id
        abs_rects[ext.id] = (ex, ey, DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
        ext_label = _format_box_label(
            ext.name,
            ext.metadata.get("comment", ""),
            fallback_paren="External",
        )
        _add_vertex(
            root,
            e_cell_id,
            ext_label,
            ex,
            ey,
            DRAWIO_NODE_WIDTH,
            DRAWIO_NODE_HEIGHT,
            _node_style(NodeType.EXTERNAL),
            parent="1",
            metadata=ext.metadata,
        )

    x_corridors, y_corridors = _build_corridors(list(abs_rects.values()) + header_obstacles)
    lane_counts: dict[tuple[str, int], int] = {}

    for idx, edge in enumerate(l1_edges):
        s_cid = cell_ids.get(edge.source_id)
        t_cid = cell_ids.get(edge.target_id)
        if s_cid and t_cid and edge.source_id in abs_rects and edge.target_id in abs_rects:
            port_style, wps = _route_orthogonal_edge(
                edge.source_id,
                edge.target_id,
                abs_rects,
                header_obstacles,
                x_corridors,
                y_corridors,
                lane_counts,
            )
            s_node = graph.nodes.get(edge.source_id)
            t_node = graph.nodes.get(edge.target_id)
            e_dep = _is_deprecated(s_node.metadata if s_node else None) or _is_deprecated(t_node.metadata if t_node else None)
            _add_edge_cell(
                root,
                _safe_id("l1e", f"{idx}_{edge.source_id}_{edge.target_id}"),
                s_cid,
                t_cid,
                _edge_style(EdgeType.CROSS_NET, port_style=port_style, deprecated=e_dep),
                label=edge.label,
                parent="1",
                waypoints=wps,
            )

    return diagram


def _build_l2_diagram(
    graph: JobGraph,
    net: JobNode,
    diagram_id: str,
    hide_recovery: bool,
    page_links: Optional[dict[str, str]] = None,
    parent_link: Optional[str] = None,
    parent_label: str = "",
) -> ET.Element:
    tab_name = net.name[:30]
    diagram, root = _new_diagram(tab_name, diagram_id)

    descendants = graph.get_children(net.id)
    if hide_recovery:
        descendants = [n for n in descendants if n.node_type != NodeType.RECOVERY]

    local_ids = {n.id for n in descendants}
    relevant_edges: list[JobEdge] = []
    incoming_nbrs: set[str] = set()
    outgoing_nbrs: set[str] = set()
    for edge in graph.edges:
        if hide_recovery and edge.edge_type == EdgeType.RECOVERY:
            continue
        # Net-level dependencies (A-AUTO links nets, not jobs) attach to the container itself.
        touches_net = (edge.source_id == net.id) != (edge.target_id == net.id)
        if edge.source_id in local_ids or edge.target_id in local_ids or touches_net:
            if hide_recovery:
                s_node = graph.nodes.get(edge.source_id)
                t_node = graph.nodes.get(edge.target_id)
                if (s_node and s_node.node_type == NodeType.RECOVERY) or (
                    t_node and t_node.node_type == NodeType.RECOVERY
                ):
                    continue
            relevant_edges.append(edge)
            if edge.source_id not in local_ids and edge.source_id != net.id:
                incoming_nbrs.add(edge.source_id)
            if edge.target_id not in local_ids and edge.target_id != net.id:
                outgoing_nbrs.add(edge.target_id)

    upstream_neighbors = sorted(incoming_nbrs - outgoing_nbrs)
    downstream_neighbors = sorted(outgoing_nbrs)

    net_dep = _is_deprecated(net.metadata)
    net_comment = (net.metadata.get("comment") or "").strip()
    net_status_lbl = str(net.metadata.get("status_label") or "").strip()
    if net_dep and net_status_lbl:
        net_disp_cmt = f"[{net_status_lbl}] {net_comment}".strip()
    else:
        net_disp_cmt = net_comment
    fallback_net = net.id if (not net_disp_cmt and net.id != net.name) else ""
    net_title = _format_box_label(net.name, net_disp_cmt, fallback_paren=fallback_net)
    header_h = 46 if "<br/>" in net_title else 30

    pos = compute_node_positions(
        descendants,
        relevant_edges,
        prefer_native_coords=True,
        scale_x=1.6,
        scale_y=1.3,
        x_gap=DRAWIO_X_GAP,
        y_gap=DRAWIO_Y_GAP,
        padding_x=DRAWIO_PADDING_X,
        padding_y=header_h + 28,
    )
    max_rx = max((x + DRAWIO_NODE_WIDTH for x, _ in pos.values()), default=360)
    max_ry = max((y + DRAWIO_NODE_HEIGHT for _, y in pos.values()), default=160)
    # Even sizes: draw.io puts a side port at exactly half the size, the router at the integer half.
    container_w = max(440, max_rx + 60) // 2 * 2
    container_h = max(240, max_ry + 50) // 2 * 2 + 2
    # Many neighbor nets wrap into columns (upstream-only on the left, the rest on the right).
    col_step = DRAWIO_NODE_WIDTH + 90
    nbr_rows = max(
        3,
        (container_h - header_h - 28) // DRAWIO_Y_GAP + 1,
        math.ceil(math.sqrt(2 * max(len(upstream_neighbors), len(downstream_neighbors), 1))),
    )
    up_cols = math.ceil(len(upstream_neighbors) / nbr_rows)
    container_x = 40 + up_cols * col_step if upstream_neighbors else 40
    container_y = 52 if parent_link else 40

    header_obstacles: list[Rect] = [(container_x, container_y, container_w, header_h)]
    if parent_link:
        nav_label = f"← {html.escape(parent_label or '上位へ戻る', quote=True)}"
        _add_vertex(
            root,
            _safe_id("nav", f"{net.id}_back"),
            nav_label,
            container_x,
            12,
            240,
            28,
            (
                "rounded=1;whiteSpace=wrap;html=1;fillColor=#eff6ff;"
                "strokeColor=#2563eb;fontColor=#1d4ed8;fontSize=11;fontStyle=1;"
                "verticalAlign=middle;align=center;"
            ),
            parent="1",
            link=parent_link,
        )
        header_obstacles.append((container_x, 12, 240, 28))

    net_cid = _safe_id("cnet", net.id)
    _add_vertex(
        root,
        net_cid,
        net_title,
        container_x,
        container_y,
        container_w,
        container_h,
        _node_style(NodeType.GROUP, header_height=header_h, deprecated=net_dep),
        parent="1",
        metadata=net.metadata,
        link=parent_link,
    )

    cell_ids: dict[str, str] = {}
    abs_rects: dict[str, Rect] = {}

    for node in descendants:
        nx, ny = pos[node.id]
        cid = _safe_id("node", node.id)
        cell_ids[node.id] = cid
        abs_rects[node.id] = (container_x + nx, container_y + ny, DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
        n_dep = net_dep or _is_deprecated(node.metadata)
        n_cmt = str(node.metadata.get("comment") or "").strip()
        n_st = str(node.metadata.get("status_label") or net_status_lbl).strip()
        disp_n_cmt = f"[{n_st}] {n_cmt}".strip() if (n_dep and n_st and n_st not in n_cmt) else n_cmt
        node_label = _format_box_label(node.name, disp_n_cmt)
        node_link = page_links.get(node.id) if (page_links and node.node_type == NodeType.NET) else None
        _add_vertex(
            root,
            cid,
            node_label,
            nx,
            ny,
            DRAWIO_NODE_WIDTH,
            DRAWIO_NODE_HEIGHT,
            _node_style(node.node_type, deprecated=n_dep),
            parent=net_cid,
            metadata=node.metadata,
            link=node_link,
        )

    nbr_top = container_y + header_h + 28
    placed: list[tuple[str, int, int]] = []
    for idx, nid in enumerate(upstream_neighbors):
        col, row = divmod(idx, nbr_rows)
        placed.append((nid, container_x - 90 - DRAWIO_NODE_WIDTH - col * col_step, nbr_top + row * DRAWIO_Y_GAP))
    for idx, nid in enumerate(downstream_neighbors):
        col, row = divmod(idx, nbr_rows)
        placed.append((nid, container_x + container_w + 90 + col * col_step, nbr_top + row * DRAWIO_Y_GAP))

    for nid, nx, ny in placed:
        n_obj = graph.nodes.get(nid)
        if not n_obj:
            continue
        cid = _safe_id("nbr", nid)
        cell_ids[nid] = cid
        abs_rects[nid] = (nx, ny, DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
        nbr_dep = _is_deprecated(n_obj.metadata)
        nbr_cmt = str(n_obj.metadata.get("comment") or "").strip()
        nbr_st = str(n_obj.metadata.get("status_label") or "").strip()
        disp_nbr_cmt = f"[{nbr_st}] {nbr_cmt}".strip() if (nbr_dep and nbr_st) else nbr_cmt
        nbr_label = _format_box_label(
            n_obj.name,
            disp_nbr_cmt,
            fallback_paren="External/Other Net",
        )
        target_net = nid if (page_links and nid in page_links) else _resolve_owning_net(graph, nid)
        nbr_link = page_links.get(target_net) if (page_links and target_net) else None
        _add_vertex(
            root,
            cid,
            nbr_label,
            nx,
            ny,
            DRAWIO_NODE_WIDTH,
            DRAWIO_NODE_HEIGHT,
            _node_style(NodeType.EXTERNAL, deprecated=nbr_dep),
            parent="1",
            metadata=n_obj.metadata,
            link=nbr_link,
        )

    x_corridors, y_corridors = _build_corridors(list(abs_rects.values()) + header_obstacles)
    lane_counts: dict[tuple[str, int], int] = {}

    for idx, edge in enumerate(relevant_edges):
        if net.id in (edge.source_id, edge.target_id):
            # Container-level edge: route against the outside boxes only (the jobs sit inside the target).
            other = edge.target_id if edge.source_id == net.id else edge.source_id
            if other in cell_ids and other in abs_rects:
                outer = {nid: r for nid, r in abs_rects.items() if nid not in local_ids}
                outer[net.id] = (container_x, container_y, container_w, container_h)
                port_style, wps = _route_orthogonal_edge(
                    edge.source_id, edge.target_id, outer,
                    header_obstacles[1:],  # the net's own header is part of the target
                    x_corridors, y_corridors, lane_counts,
                )
                _add_edge_cell(
                    root,
                    _safe_id("edge", f"{idx}_{edge.source_id}_{edge.target_id}"),
                    net_cid if edge.source_id == net.id else cell_ids[other],
                    net_cid if edge.target_id == net.id else cell_ids[other],
                    _edge_style(edge.edge_type, port_style=port_style, deprecated=net_dep),
                    label=edge.label,
                    parent="1",
                    waypoints=wps,
                )
            continue
        s_cid = cell_ids.get(edge.source_id)
        t_cid = cell_ids.get(edge.target_id)
        if s_cid and t_cid and edge.source_id in abs_rects and edge.target_id in abs_rects:
            port_style, wps = _route_orthogonal_edge(
                edge.source_id,
                edge.target_id,
                abs_rects,
                header_obstacles,
                x_corridors,
                y_corridors,
                lane_counts,
            )
            s_node = graph.nodes.get(edge.source_id)
            t_node = graph.nodes.get(edge.target_id)
            e_dep = net_dep or _is_deprecated(s_node.metadata if s_node else None) or _is_deprecated(t_node.metadata if t_node else None)
            _add_edge_cell(
                root,
                _safe_id("edge", f"{idx}_{edge.source_id}_{edge.target_id}"),
                s_cid,
                t_cid,
                _edge_style(edge.edge_type, port_style=port_style, deprecated=e_dep),
                label=edge.label,
                parent="1",
                waypoints=wps,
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


def _resolve_parent_nav(
    graph: JobGraph,
    net: JobNode,
    page_links: dict[str, str],
    l1_link: str,
) -> tuple[str, str]:
    parent_node = graph.nodes.get(net.parent_id) if net.parent_id else None
    if parent_node and parent_node.node_type == NodeType.NET and parent_node.id in page_links:
        return page_links[parent_node.id], f"親ネット: {parent_node.name}"
    return l1_link, "L1 全体俯瞰へ戻る"


def _pack_positions(
    pos: dict[str, Point],
    sizes: dict[str, tuple[int, int]],
    pad_x: int,
    pad_y: int,
    gap_x: int = DRAWIO_X_GAP - DRAWIO_NODE_WIDTH,
    gap_y: int = DRAWIO_Y_GAP - DRAWIO_NODE_HEIGHT,
    max_cols: int = 8,
) -> dict[str, Point]:
    """Turn grid positions into non-overlapping ones for children of varying size.

    Layers beyond `max_cols` wrap into a new band below (snake), so long job chains stay readable.
    """
    xs = {x: i for i, x in enumerate(sorted({x for x, _ in pos.values()}))}
    ys = {y: i for i, y in enumerate(sorted({y for _, y in pos.values()}))}
    n_rows = len(ys)
    col_of = {nid: xs[x] % max_cols for nid, (x, _) in pos.items()}
    row_of = {nid: ys[y] + (xs[x] // max_cols) * n_rows for nid, (x, y) in pos.items()}
    n_cols = min(len(xs), max_cols)
    n_rows *= (len(xs) - 1) // max_cols + 1
    col_w = [0] * n_cols
    row_h = [0] * n_rows
    for nid, (w, h) in sizes.items():
        col_w[col_of[nid]] = max(col_w[col_of[nid]], w)
        row_h[row_of[nid]] = max(row_h[row_of[nid]], h)
    col_x = [pad_x + sum(col_w[:i]) + gap_x * i for i in range(n_cols)]
    row_y = [pad_y + sum(row_h[:i]) + gap_y * i for i in range(n_rows)]
    return {nid: (col_x[col_of[nid]], row_y[row_of[nid]]) for nid in pos}


_PORT_RE = re.compile(r"(exitX|exitY|entryX|entryY)=([0-9.]+)")


def compute_nested_layout(
    graph: JobGraph,
    hide_recovery: bool = False,
    hide_deprecated: bool = False,
    root_id: Optional[str] = None,
    only_ids: Optional[set[str]] = None,
) -> dict:
    """Lay out GROUP > NET > (sub NET) > JOB as nested boxes in absolute coordinates.

    Shared by the draw.io nested page and the GUI explorer's nested view. `root_id` limits the
    layout to that node's subtree (edges leaving the subtree are dropped); `only_ids` keeps just
    those nodes (callers include the ancestors they want drawn as containers).
    """

    def full_chain(nid: str) -> list[str]:
        out: list[str] = []
        cur: Optional[str] = nid
        while cur is not None and cur in graph.nodes and cur not in out:
            out.append(cur)
            cur = graph.nodes[cur].parent_id
        return out

    def hidden(n: JobNode) -> bool:
        return (hide_recovery and n.node_type == NodeType.RECOVERY) or (
            hide_deprecated and _is_deprecated(n.metadata)
        )

    visible: dict[str, JobNode] = {}
    for nid, n in graph.nodes.items():
        if only_ids is not None and nid not in only_ids:
            continue
        anc = full_chain(nid)
        if root_id is not None and root_id not in anc:
            continue
        upto = anc[: anc.index(root_id) + 1] if root_id is not None else anc
        if not any(hidden(graph.nodes[a]) for a in upto):
            visible[nid] = n

    children: dict[Optional[str], list[JobNode]] = {}
    for n in visible.values():
        pid = n.parent_id if (n.parent_id in visible and n.id != root_id) else None
        children.setdefault(pid, []).append(n)
    edges = [
        e for e in graph.edges
        if e.source_id in visible and e.target_id in visible and e.source_id != e.target_id
        and not (hide_recovery and e.edge_type == EdgeType.RECOVERY)
    ]

    def chain(nid: str) -> list[str]:
        out: list[str] = []
        cur: Optional[str] = nid
        while cur is not None and cur not in out:
            out.append(cur)
            p = visible[cur].parent_id
            cur = p if (p in visible and cur != root_id) else None
        return out

    chains = {nid: chain(nid) for nid in visible}

    def lifted_edges(kid_ids: set[str]) -> list[JobEdge]:
        # Project every edge onto the pair of direct children of this container it connects.
        out: list[JobEdge] = []
        for e in edges:
            s = next((a for a in chains[e.source_id] if a in kid_ids), None)
            t = next((a for a in chains[e.target_id] if a in kid_ids), None)
            if s and t and s != t:
                out.append(JobEdge(s, t, e.edge_type))
        return out

    rel_pos: dict[str, Point] = {}
    sizes: dict[str, tuple[int, int]] = {}
    headers: dict[str, int] = {}
    labels: dict[str, str] = {}

    def node_label(n: JobNode) -> str:
        dep = _is_deprecated(n.metadata)
        cmt = str(n.metadata.get("comment") or "").strip()
        st = str(n.metadata.get("status_label") or "").strip()
        disp = f"[{st}] {cmt}".strip() if (dep and st) else cmt
        fb = "External" if n.node_type == NodeType.EXTERNAL else ""
        return _format_box_label(n.name, disp, fallback_paren=fb)

    def measure(n: JobNode) -> tuple[int, int]:
        labels[n.id] = node_label(n)
        kids = children.get(n.id, [])
        if not kids:
            sizes[n.id] = (DRAWIO_NODE_WIDTH, DRAWIO_NODE_HEIGHT)
            return sizes[n.id]
        header_h = 46 if "<br/>" in labels[n.id] else 30
        headers[n.id] = header_h
        place_children(kids, pad_y=header_h + 26)
        w = max(rel_pos[k.id][0] + sizes[k.id][0] for k in kids) + DRAWIO_PADDING_X
        h = max(rel_pos[k.id][1] + sizes[k.id][1] for k in kids) + 40
        sizes[n.id] = (max(320, w) // 2 * 2 + 2, max(160, h) // 2 * 2 + 2)  # even: see _port_coords
        return sizes[n.id]

    def place_children(kids: list[JobNode], pad_y: int) -> None:
        for k in kids:
            measure(k)
        kid_ids = {k.id for k in kids}
        # Keep JP1 el= coordinates when a container holds only jobs that carry them.
        native = all(k.id not in headers for k in kids) and any(k.grid_x is not None for k in kids)
        pos = compute_node_positions(
            kids,
            lifted_edges(kid_ids),
            prefer_native_coords=native,
            scale_x=1.6,
            scale_y=1.3,
            x_gap=DRAWIO_X_GAP,
            y_gap=DRAWIO_Y_GAP,
            padding_x=DRAWIO_PADDING_X,
            padding_y=pad_y,
        )
        if not native:
            pos = _pack_positions(pos, {k.id: sizes[k.id] for k in kids}, DRAWIO_PADDING_X, pad_y)
        rel_pos.update(pos)

    place_children(children.get(None, []), pad_y=40)

    boxes: list[dict] = []
    abs_rects: dict[str, Rect] = {}

    def emit(n: JobNode, parent_id: Optional[str], ox: int, oy: int, parent_dep: bool, depth: int) -> None:
        x, y = rel_pos[n.id]
        w, h = sizes[n.id]
        abs_rects[n.id] = (ox + x, oy + y, w, h)
        dep = parent_dep or _is_deprecated(n.metadata)
        kids = children.get(n.id, [])
        boxes.append({
            "node": n, "parent_id": parent_id, "rel_x": x, "rel_y": y,
            "x": ox + x, "y": oy + y, "width": w, "height": h,
            "header": headers.get(n.id, 0), "label_html": labels[n.id],
            "deprecated": dep, "depth": depth, "child_count": len(kids),
        })
        for k in kids:
            emit(k, n.id, ox + x, oy + y, dep, depth + 1)

    for n in children.get(None, []):
        emit(n, None, 0, 0, False, 0)

    header_rects = {
        nid: (abs_rects[nid][0], abs_rects[nid][1], abs_rects[nid][2], headers[nid]) for nid in headers
    }
    x_corridors, y_corridors = _build_corridors(list(abs_rects.values()))
    lane_counts: dict[tuple[str, int], int] = {}

    routed: list[dict] = []
    for e in edges:
        keep = set(chains[e.source_id]) | set(chains[e.target_id])
        # Obstacles: every box except the endpoints' own ancestors; a foreign container hides its contents.
        rects: dict[str, Rect] = {e.source_id: abs_rects[e.source_id], e.target_id: abs_rects[e.target_id]}
        for nid, r in abs_rects.items():
            if nid in keep:
                continue
            if any(a not in keep for a in chains[nid][1:]):
                continue
            rects[nid] = r
        hdrs = [header_rects[a] for a in keep if a in header_rects and a not in (e.source_id, e.target_id)]
        port_style, wps = _route_orthogonal_edge(
            e.source_id, e.target_id, rects, hdrs, x_corridors, y_corridors, lane_counts
        )
        ports = {k: float(v) for k, v in _PORT_RE.findall(port_style)}
        sx, sy, sw, sh = abs_rects[e.source_id]
        tx, ty, tw, th = abs_rects[e.target_id]
        p_start = (round(sx + sw * ports.get("exitX", 0.5)), round(sy + sh * ports.get("exitY", 0.5)))
        p_end = (round(tx + tw * ports.get("entryX", 0.5)), round(ty + th * ports.get("entryY", 0.5)))
        routed.append({
            "edge": e, "port_style": port_style, "waypoints": wps,
            "points": [p_start, *wps, p_end],
            "deprecated": any(_is_deprecated(visible[a].metadata) for a in keep),
        })

    return {
        "boxes": boxes,
        "edges": routed,
        "width": max((r[0] + r[2] for r in abs_rects.values()), default=0),
        "height": max((r[1] + r[3] for r in abs_rects.values()), default=0),
    }


# Generation-diff colors (later style keys win in draw.io): added / removed / changed / moved.
DIFF_STYLES = {
    "added": "fillColor=#d5f5e3;strokeColor=#1e8449;strokeWidth=2;",
    "removed": "fillColor=#fadbd8;strokeColor=#c0392b;strokeWidth=2;dashed=1;fontColor=#922b21;",
    "changed": "fillColor=#fdebd0;strokeColor=#d35400;strokeWidth=2;",
    "moved": "fillColor=#d6eaf8;strokeColor=#1f618d;strokeWidth=2;",
}
DIFF_EDGE_STYLES = {
    "added": "strokeColor=#1e8449;strokeWidth=2;dashed=0;",
    "changed": "strokeColor=#d35400;strokeWidth=2;dashed=0;",
    "removed": "strokeColor=#c0392b;strokeWidth=2;dashed=1;",
}


def _diff_note(meta: dict) -> str:
    """Extra label line on a diff page: which fields changed, or where a unit moved from."""
    status = meta.get("diff_status")
    if status == "changed" and meta.get("diff_fields"):
        text, color = f"変更: {meta['diff_fields']}", "#d35400"
    elif status == "moved" and meta.get("diff_moved_from"):
        text, color = f"移動元: {meta['diff_moved_from']}", "#1f618d"
    else:
        return ""
    if len(text) > 40:
        text = text[:39] + "…"
    return f'<br/><font style="font-size:9px;color:{color};">{html.escape(text, quote=True)}</font>'


def _build_nested_diagram(graph: JobGraph, hide_recovery: bool) -> ET.Element:
    """One page holding the whole hierarchy: GROUP > NET > (sub NET) > JOB as nested swimlanes."""
    diagram, root = _new_diagram("Nested_Overview", "page_nested_overview")
    layout = compute_nested_layout(graph, hide_recovery=hide_recovery)

    for b in layout["boxes"]:
        n: JobNode = b["node"]
        if b["header"]:
            style = _node_style(NodeType.GROUP, header_height=b["header"], deprecated=b["deprecated"])
            if n.node_type == NodeType.NET and not b["deprecated"]:
                style = style.replace("fillColor=#f0f4f8;strokeColor=#4a6fa5;", "fillColor=#e1d5e7;strokeColor=#9673a6;")
        else:
            style = _node_style(n.node_type, deprecated=b["deprecated"])
        style += DIFF_STYLES.get(str(n.metadata.get("diff_status")), "")
        label = b["label_html"] + _diff_note(n.metadata)
        parent = _safe_id("nest", b["parent_id"]) if b["parent_id"] else "1"
        _add_vertex(
            root, _safe_id("nest", n.id), label, b["rel_x"], b["rel_y"], b["width"], b["height"],
            style, parent=parent, metadata=n.metadata,
        )

    for idx, r in enumerate(layout["edges"]):
        e: JobEdge = r["edge"]
        _add_edge_cell(
            root,
            _safe_id("nedge", f"{idx}_{e.source_id}_{e.target_id}"),
            _safe_id("nest", e.source_id),
            _safe_id("nest", e.target_id),
            _edge_style(e.edge_type, port_style=r["port_style"], deprecated=r["deprecated"])
            + DIFF_EDGE_STYLES.get(str(e.metadata.get("diff_status")), ""),
            label=e.label,
            parent="1",
            waypoints=r["waypoints"],
        )

    return diagram


def write_diff_drawio(overlay: JobGraph, out_dir: str | Path) -> Path:
    """Write a diff overlay graph (see diff.build_diff_overlay) as one colored nested page."""
    out_path = Path(out_dir) / "diff_overview.drawio"
    _write_mxfile([_build_nested_diagram(overlay, hide_recovery=False)], out_path)
    return out_path


def render_drawio(
    graph: JobGraph,
    out_dir: str | Path,
    split_by: str = "nested",
    hide_recovery: bool = False,
) -> list[Path]:
    """Render JobGraph to one nested page (default), or to .drawio file(s) split as single/group/net."""
    base = Path(out_dir) / "drawio"
    base.mkdir(parents=True, exist_ok=True)
    nets = sorted(graph.get_nets(), key=lambda n: n.name)
    written: list[Path] = []

    if split_by == "nested":
        out_path = base / "nested_overview.drawio"
        _write_mxfile([_build_nested_diagram(graph, hide_recovery)], out_path)
        return [out_path]

    if split_by == "single":
        page_ids = {net.id: _safe_id("page", net.id) for net in nets}
        page_links = {nid: f"data:page/id,{pid}" for nid, pid in page_ids.items()}
        l1_link = "data:page/id,page_l1_overview"
        diagrams = [_build_l1_diagram(graph, page_links=page_links)]
        for net in nets:
            p_link, p_label = _resolve_parent_nav(graph, net, page_links, l1_link)
            diagrams.append(
                _build_l2_diagram(
                    graph,
                    net,
                    diagram_id=page_ids[net.id],
                    hide_recovery=hide_recovery,
                    page_links=page_links,
                    parent_link=p_link,
                    parent_label=p_label,
                )
            )
        out_path = base / "all_in_one.drawio"
        _write_mxfile(diagrams, out_path)
        written.append(out_path)
        return written

    if split_by == "net":
        l1_page_links = {net.id: f"l2/{_safe_file_stem(net.id)}.drawio" for net in nets}
        l2_page_links = {net.id: f"{_safe_file_stem(net.id)}.drawio" for net in nets}
        l1_back = "../L1_overview.drawio"
        for net in nets:
            rel = l1_page_links[net.id]
            p_link, p_label = _resolve_parent_nav(graph, net, l2_page_links, l1_back)
            diag = _build_l2_diagram(
                graph,
                net,
                diagram_id=_safe_id("page", net.id),
                hide_recovery=hide_recovery,
                page_links=l2_page_links,
                parent_link=p_link,
                parent_label=p_label,
            )
            out_path = base / rel
            _write_mxfile([diag], out_path)
            written.append(out_path)
        l1_diag = _build_l1_diagram(graph, page_links=l1_page_links)
        l1_path = base / "L1_overview.drawio"
        _write_mxfile([l1_diag], l1_path)
        written.insert(0, l1_path)
        return written

    # split_by == "group" (recommended for 1,000+ jobs)
    nets_by_group: dict[str, list[JobNode]] = {}
    for net in nets:
        gid = graph.get_ancestor_group_id(net.id) or "UNGROUPED"
        nets_by_group.setdefault(gid, []).append(net)

    net_group_info: dict[str, tuple[str, str]] = {}
    l1_page_links: dict[str, str] = {}
    for gid, grp_nets in sorted(nets_by_group.items()):
        gstem = f"{_safe_file_stem(gid)}.drawio"
        for net in grp_nets:
            pid = _safe_id("page", net.id)
            net_group_info[net.id] = (gstem, pid)
            l1_page_links[net.id] = f"groups/{gstem}#page_{pid}"

    l1_back = "../L1_overview.drawio"
    for gid, grp_nets in sorted(nets_by_group.items()):
        gstem = f"{_safe_file_stem(gid)}.drawio"
        grp_file = f"groups/{gstem}"
        local_l2_links = {
            nid: (f"data:page/id,{pid}" if n_gstem == gstem else f"{n_gstem}#page_{pid}")
            for nid, (n_gstem, pid) in net_group_info.items()
        }
        diagrams: list[ET.Element] = []
        for net in grp_nets:
            _, pid = net_group_info[net.id]
            p_link, p_label = _resolve_parent_nav(graph, net, local_l2_links, l1_back)
            diagrams.append(
                _build_l2_diagram(
                    graph,
                    net,
                    diagram_id=pid,
                    hide_recovery=hide_recovery,
                    page_links=local_l2_links,
                    parent_link=p_link,
                    parent_label=p_label,
                )
            )
        out_path = base / grp_file
        _write_mxfile(diagrams, out_path)
        written.append(out_path)

    l1_diag = _build_l1_diagram(graph, page_links=l1_page_links)
    l1_path = base / "L1_overview.drawio"
    _write_mxfile([l1_diag], l1_path)
    written.insert(0, l1_path)
    return written
