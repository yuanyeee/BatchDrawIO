"""Pure-Python layout engine for JobGraph (GUI coordinate scaling & topological layering)."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Iterable

from batchdrawio.ir import JobEdge, JobNode

DEFAULT_NODE_WIDTH = 160
DEFAULT_NODE_HEIGHT = 54
DEFAULT_X_GAP = 220
DEFAULT_Y_GAP = 90
PADDING_X = 40
PADDING_Y = 50


def compute_node_positions(
    nodes: Iterable[JobNode],
    edges: Iterable[JobEdge],
    prefer_native_coords: bool = True,
    scale_x: float = 1.2,
    scale_y: float = 1.2,
    x_gap: int = DEFAULT_X_GAP,
    y_gap: int = DEFAULT_Y_GAP,
    padding_x: int = PADDING_X,
    padding_y: int = PADDING_Y,
) -> dict[str, tuple[int, int]]:
    """Compute (x, y) top-left coordinates for a set of sibling nodes.

    - If `prefer_native_coords` is True and all/some nodes carry `grid_x`/`grid_y`
      (from JP1 `el=`), scale and normalize those coordinates. Any nodes missing
      native coordinates are placed cleanly below without overlap.
    - Otherwise, compute a layered topological left-to-right DAG layout with
      cycle-breaking and barycenter ordering to minimize edge crossings.
    """
    node_list = list(nodes)
    if not node_list:
        return {}

    node_ids = {n.id for n in node_list}
    relevant_edges = [
        e for e in edges if e.source_id in node_ids and e.target_id in node_ids and e.source_id != e.target_id
    ]

    if prefer_native_coords:
        with_coords = [n for n in node_list if n.grid_x is not None and n.grid_y is not None]
        if len(with_coords) == len(node_list) or len(with_coords) >= max(1, len(node_list) // 2):
            return _layout_from_native_coords(
                node_list,
                scale_x=scale_x,
                scale_y=scale_y,
                x_gap=x_gap,
                y_gap=y_gap,
                padding_x=padding_x,
                padding_y=padding_y,
            )

    return _layout_topological(
        node_list,
        relevant_edges,
        x_gap=x_gap,
        y_gap=y_gap,
        padding_x=padding_x,
        padding_y=padding_y,
    )


def _layout_from_native_coords(
    node_list: list[JobNode],
    scale_x: float,
    scale_y: float,
    x_gap: int = DEFAULT_X_GAP,
    y_gap: int = DEFAULT_Y_GAP,
    padding_x: int = PADDING_X,
    padding_y: int = PADDING_Y,
) -> dict[str, tuple[int, int]]:
    with_coords = [n for n in node_list if n.grid_x is not None and n.grid_y is not None]
    min_x = min(int(n.grid_x) for n in with_coords)  # type: ignore[arg-type]
    min_y = min(int(n.grid_y) for n in with_coords)  # type: ignore[arg-type]

    positions: dict[str, tuple[int, int]] = {}
    max_y = padding_y
    for n in with_coords:
        px = padding_x + round((int(n.grid_x) - min_x) * scale_x)  # type: ignore[arg-type]
        py = padding_y + round((int(n.grid_y) - min_y) * scale_y)  # type: ignore[arg-type]
        positions[n.id] = (px, py)
        if py > max_y:
            max_y = py

    # Place any nodes lacking native coordinates in a neat row below
    missing = [n for n in node_list if n.id not in positions]
    cur_x = padding_x
    cur_y = max_y + y_gap + 20
    for idx, n in enumerate(sorted(missing, key=lambda item: item.name)):
        if idx > 0 and idx % 5 == 0:
            cur_x = padding_x
            cur_y += y_gap
        positions[n.id] = (cur_x, cur_y)
        cur_x += x_gap

    return positions


def _layout_topological(
    node_list: list[JobNode],
    edges: list[JobEdge],
    x_gap: int = DEFAULT_X_GAP,
    y_gap: int = DEFAULT_Y_GAP,
    padding_x: int = PADDING_X,
    padding_y: int = PADDING_Y,
) -> dict[str, tuple[int, int]]:
    node_ids = [n.id for n in sorted(node_list, key=lambda x: x.name)]
    adj: dict[str, list[str]] = defaultdict(list)
    preds: dict[str, list[str]] = defaultdict(list)
    in_deg: dict[str, int] = {nid: 0 for nid in node_ids}

    for e in edges:
        if e.target_id not in adj[e.source_id]:
            adj[e.source_id].append(e.target_id)
            preds[e.target_id].append(e.source_id)
            in_deg[e.target_id] += 1

    # Kahn's algorithm with longest-path layer assignment + cycle resilience
    layer: dict[str, int] = {nid: 0 for nid in node_ids}
    remaining = set(node_ids)
    queue: deque[str] = deque(sorted([nid for nid in node_ids if in_deg[nid] == 0]))
    processed: list[str] = []

    while remaining:
        if not queue:
            # Break cycle by choosing remaining node with minimum in-degree
            pick = min(sorted(remaining), key=lambda nid: in_deg[nid])
            queue.append(pick)

        while queue:
            u = queue.popleft()
            if u not in remaining:
                continue
            remaining.remove(u)
            processed.append(u)
            for v in adj[u]:
                if v in remaining:
                    layer[v] = max(layer[v], layer[u] + 1)
                    in_deg[v] -= 1
                    if in_deg[v] <= 0:
                        queue.append(v)

    layers: dict[int, list[str]] = defaultdict(list)
    for nid in processed:
        layers[layer[nid]].append(nid)

    # One pass of barycenter ordering left-to-right to reduce crossings
    row_index: dict[str, float] = {}
    for l_idx in sorted(layers.keys()):
        if l_idx == 0:
            layers[l_idx].sort()
        else:
            def barycenter(nid: str) -> tuple[float, str]:
                ps = [row_index[p] for p in preds[nid] if p in row_index]
                if not ps:
                    return (float("inf"), nid)
                return (sum(ps) / len(ps), nid)

            layers[l_idx].sort(key=barycenter)
        for pos, nid in enumerate(layers[l_idx]):
            row_index[nid] = float(pos)

    # Wrap extremely tall columns (e.g. many isolated nodes in L1 or L2) into sub-columns
    # only if layer 0 alone has > 18 unconnected items.
    positions: dict[str, tuple[int, int]] = {}
    x_offset = padding_x
    for l_idx in sorted(layers.keys()):
        col_nodes = layers[l_idx]
        if l_idx == 0 and len(col_nodes) > 18 and len(layers) == 1:
            # Pure grid layout when there are no edges at all
            cols = 4
            for i, nid in enumerate(col_nodes):
                c = i % cols
                r = i // cols
                positions[nid] = (padding_x + c * x_gap, padding_y + r * y_gap)
            return positions

        for r, nid in enumerate(col_nodes):
            positions[nid] = (x_offset, padding_y + r * y_gap)
        x_offset += x_gap

    return positions
