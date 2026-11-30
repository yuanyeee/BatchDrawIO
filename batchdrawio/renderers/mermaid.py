"""Mermaid + AI-readable Markdown renderer with automatic L1/L2 slicing."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType

_INVALID_FILENAME_RE = re.compile(r'[\\/:*?"<>|\s]+')


def safe_mermaid_id(raw_id: str) -> str:
    """Create a deterministic, pure-alphanumeric Mermaid node ID."""
    digest = hashlib.md5(raw_id.encode("utf-8")).hexdigest()[:10]
    return f"n_{digest}"


def safe_filename(raw_name: str) -> str:
    cleaned = _INVALID_FILENAME_RE.sub("_", raw_name.strip("/")).strip("_")
    if not cleaned:
        cleaned = "item"
    digest = hashlib.md5(raw_name.encode("utf-8")).hexdigest()[:6]
    return f"{cleaned[:48]}_{digest}"


def _escape_label(text: str) -> str:
    return (
        text.replace("\r", " ")
        .replace("\n", " ")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "'")
        .replace("#", "＃")
    )


def _escape_edge_label(text: str) -> str:
    return (
        _escape_label(text)
        .replace("|", "/")
        .replace("[", "(")
        .replace("]", ")")
    )


def _format_node_label(name: str, comment: str = "", suffix: str = "") -> str:
    parts = [_escape_label(name)]
    cmt = comment.strip()
    if cmt:
        parts.append(f"({_escape_label(cmt)})")
    if suffix:
        parts.append(_escape_label(suffix))
    return "<br/>".join(parts)


def _is_deprecated(meta: dict) -> bool:
    return bool(meta.get("old_master") or meta.get("pending_delete"))


def _format_node_decl(node: JobNode) -> str:
    sid = safe_mermaid_id(node.id)
    cmt = str(node.metadata.get("comment") or "")
    dep = _is_deprecated(node.metadata)
    status_lbl = str(node.metadata.get("status_label") or "").strip()
    if dep:
        suffix = f"[{status_lbl}]" if status_lbl else "[旧マスタ]"
        label = _format_node_label(node.name, cmt, suffix=suffix)
        if node.node_type == NodeType.NET:
            return f'    {sid}[["{label}"]]:::deprecated'
        if node.node_type == NodeType.CONDITION:
            return f'    {sid}{{{{"{label}"}}}}:::deprecated'
        return f'    {sid}["{label}"]:::deprecated'
    if node.node_type == NodeType.NET:
        label = _format_node_label(node.name, cmt)
        return f'    {sid}[["{label}"]]:::subnet'
    if node.node_type == NodeType.RECOVERY:
        label = _format_node_label(node.name, cmt, suffix="[Recovery]")
        return f'    {sid}(["{label}"]):::recovery'
    if node.node_type == NodeType.CONDITION:
        label = _format_node_label(node.name, cmt)
        return f'    {sid}{{{{"{label}"}}}}:::condition'
    if node.node_type == NodeType.EXTERNAL:
        label = _format_node_label(node.name, cmt, suffix="" if cmt.strip() else "(External)")
        return f'    {sid}["{label}"]:::external'
    label = _format_node_label(node.name, cmt)
    return f'    {sid}["{label}"]'


def _format_edge(edge: JobEdge) -> str:
    src = safe_mermaid_id(edge.source_id)
    dst = safe_mermaid_id(edge.target_id)
    lbl = _escape_edge_label(edge.label) if edge.label else ""
    if edge.edge_type == EdgeType.RECOVERY:
        return f"    {src} -. {lbl or '異常'} .-> {dst}"
    if edge.edge_type == EdgeType.CONDITIONAL:
        return f"    {src} -. {lbl or '条件'} .-> {dst}"
    if edge.edge_type == EdgeType.CROSS_NET:
        return f"    {src} ==>|{lbl}| {dst}" if lbl else f"    {src} ==> {dst}"
    return f"    {src} -->|{lbl}| {dst}" if lbl else f"    {src} --> {dst}"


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


def _render_l1_overview(graph: JobGraph, out_path: Path, net_files: dict[str, str]) -> None:
    groups = sorted(graph.get_groups(), key=lambda n: n.name)
    nets = sorted(graph.get_root_nets(), key=lambda n: n.name)
    externals = sorted(
        [n for n in graph.nodes.values() if n.node_type == NodeType.EXTERNAL],
        key=lambda n: n.name,
    )

    lines: list[str] = [
        "# L1 全体俯瞰トポロジー図（マクロ図）",
        "",
        f"- ソースシステム: `{graph.source_system}`",
        f"- グループ数: {len(groups)} / ネットワーク・ジョブネット数: {len(nets)} / 外部参照数: {len(externals)}",
        "",
        "```mermaid",
        "flowchart LR",
        "    classDef subnet fill:#e1d5e7,stroke:#9673a6;",
        "    classDef deprecated fill:#e5e7eb,stroke:#6b7280,color:#4b5563,stroke-dasharray: 5 3;",
        "    classDef external stroke-dasharray: 5 5,fill:#f5f5f5,stroke:#666;",
    ]

    nets_by_group: dict[Optional[str], list[JobNode]] = {}
    for net in nets:
        gid = graph.get_ancestor_group_id(net.id)
        nets_by_group.setdefault(gid, []).append(net)

    for grp in groups:
        grp_nets = nets_by_group.get(grp.id, [])
        if not grp_nets:
            continue
        lines.append(f'    subgraph {safe_mermaid_id(grp.id)} ["{_escape_label(grp.name)}"]')
        for net in grp_nets:
            dep = _is_deprecated(net.metadata)
            status_lbl = str(net.metadata.get("status_label") or "").strip()
            nlbl = _format_node_label(
                net.name,
                str(net.metadata.get("comment") or ""),
                suffix=(f"[{status_lbl or '旧マスタ'}]" if dep else ""),
            )
            cls = "deprecated" if dep else "subnet"
            lines.append(f'        {safe_mermaid_id(net.id)}["{nlbl}"]:::{cls}')
        lines.append("    end")

    for net in nets_by_group.get(None, []):
        dep = _is_deprecated(net.metadata)
        status_lbl = str(net.metadata.get("status_label") or "").strip()
        nlbl = _format_node_label(
            net.name,
            str(net.metadata.get("comment") or ""),
            suffix=(f"[{status_lbl or '旧マスタ'}]" if dep else ""),
        )
        cls = "deprecated" if dep else "subnet"
        lines.append(f'    {safe_mermaid_id(net.id)}["{nlbl}"]:::{cls}')

    for ext in externals:
        lines.append(_format_node_decl(ext))

    # Aggregate cross-net edges at root NET/EXTERNAL level
    seen_l1_edges: set[tuple[str, str, str]] = set()
    for edge in graph.edges:
        src_owner = _resolve_root_net(graph, edge.source_id)
        dst_owner = _resolve_root_net(graph, edge.target_id)
        if src_owner and dst_owner and src_owner != dst_owner:
            key = (src_owner, dst_owner, edge.label)
            if key not in seen_l1_edges:
                seen_l1_edges.add(key)
                lbl = _escape_edge_label(edge.label)
                if lbl:
                    lines.append(f"    {safe_mermaid_id(src_owner)} ==>|{lbl}| {safe_mermaid_id(dst_owner)}")
                else:
                    lines.append(f"    {safe_mermaid_id(src_owner)} ==> {safe_mermaid_id(dst_owner)}")

    for net in nets:
        if net.id in net_files:
            lines.append(f'    click {safe_mermaid_id(net.id)} "{net_files[net.id]}"')

    lines.extend([
        "```",
        "",
        "## ネットワーク／ジョブネット一覧（AI・人手確認用）",
        "",
        "| ID | 名称 | 所属グループ | スケジュール | 構成ジョブ数 | L2詳細リンク |",
        "| :--- | :--- | :--- | :--- | ---: | :--- |",
    ])

    for net in nets:
        gid = graph.get_ancestor_group_id(net.id)
        grp_name = graph.nodes[gid].name if gid and gid in graph.nodes else "-"
        sched = net.metadata.get("schedule") or "-"
        child_count = len(graph.get_net_descendants(net.id))
        rel = net_files[net.id]
        lines.append(
            f"| `{net.id}` | {net.name} | {grp_name} | {sched} | {child_count} | [{rel}]({rel}) |"
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _render_l2_net(
    graph: JobGraph,
    net: JobNode,
    out_path: Path,
    hide_recovery: bool,
    max_nodes: int,
    net_files: Optional[dict[str, str]] = None,
) -> None:
    descendants = graph.get_children(net.id)
    if hide_recovery:
        descendants = [n for n in descendants if n.node_type != NodeType.RECOVERY]

    local_ids = {n.id for n in descendants}
    # Include edges involving local nodes (and any external/cross-net neighbors)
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

    neighbor_nodes = [graph.nodes[nid] for nid in sorted(neighbor_ids) if nid in graph.nodes]
    all_nodes = sorted(descendants, key=lambda n: n.name) + neighbor_nodes

    nav_links = []
    parent_node = graph.nodes.get(net.parent_id) if net.parent_id else None
    if parent_node and parent_node.node_type == NodeType.NET and net_files and parent_node.id in net_files:
        nav_links.append(f"[↑ 親ネットへ戻る ({parent_node.name})]({Path(net_files[parent_node.id]).name})")
    nav_links.append("[← L1 全体俯瞰図へ戻る](../L1_overview.md)")
    nav_links.append("[← 目次へ戻る](../INDEX.md)")

    lines: list[str] = [
        f"# L2 ジョブ詳細図: {net.name}",
        "",
        f"- **Net/Jobnet ID**: `{net.id}`",
        f"- **スケジュール**: `{net.metadata.get('schedule') or '-'}`",
        f"- **備考**: {net.metadata.get('comment') or '-'}",
        f"- **表示ジョブ数**: {len(descendants)}（リカバリー非表示: `{hide_recovery}`）",
    ]
    if net.metadata.get("status_detail"):
        lines.append(
            f"- **状態**: **{net.metadata.get('status_label') or '旧マスタ'}** — {net.metadata.get('status_detail')}"
            f"（発効日: `{net.metadata.get('effective_date') or '-'}` / 実行区分: `{net.metadata.get('exec_class') or '-'}`）"
        )
    lines.extend([
        "",
        " | ".join(nav_links),
        "",
    ])

    if not all_nodes:
        lines.append("_このジョブネット配下に表示対象のジョブはありません。_")
        lines.append("")
    else:
        chunk_size = max(1, max_nodes)
        chunks = [all_nodes[i : i + chunk_size] for i in range(0, len(all_nodes), chunk_size)]
        for idx, chunk in enumerate(chunks, start=1):
            chunk_ids = {n.id for n in chunk}
            if len(chunks) > 1:
                lines.append(f"## フロー図（パート {idx}/{len(chunks)}）")
                lines.append("")
            lines.extend([
                "```mermaid",
                "flowchart LR",
                "    classDef subnet fill:#e1d5e7,stroke:#9673a6;",
                "    classDef deprecated fill:#e5e7eb,stroke:#6b7280,color:#4b5563,stroke-dasharray: 5 3;",
                "    classDef recovery fill:#f8cecc,stroke:#b85450,stroke-dasharray: 4 2;",
                "    classDef condition fill:#fff2cc,stroke:#d6b656;",
                "    classDef external fill:#f5f5f5,stroke:#666,stroke-dasharray: 5 5;",
            ])
            for node in chunk:
                lines.append(_format_node_decl(node))
            for edge in relevant_edges:
                if edge.source_id in chunk_ids and edge.target_id in chunk_ids:
                    lines.append(_format_edge(edge))
            if net_files:
                for node in chunk:
                    target_net = (
                        node.id
                        if node.node_type == NodeType.NET
                        else _resolve_owning_net(graph, node.id)
                    )
                    if target_net and target_net != net.id and target_net in net_files:
                        lines.append(
                            f'    click {safe_mermaid_id(node.id)} "{Path(net_files[target_net]).name}"'
                        )
            lines.extend(["```", ""])

            if len(chunks) > 1:
                cross_chunk = [
                    e for e in relevant_edges
                    if (e.source_id in chunk_ids) != (e.target_id in chunk_ids)
                ]
                if cross_chunk:
                    lines.append("※ パート間接続:")
                    for e in cross_chunk[:20]:
                        s_name = graph.nodes[e.source_id].name if e.source_id in graph.nodes else e.source_id
                        t_name = graph.nodes[e.target_id].name if e.target_id in graph.nodes else e.target_id
                        lines.append(f"- `{s_name}` → `{t_name}` ({e.edge_type.value})")
                    lines.append("")

    # AI-readable structured table
    preds_map: dict[str, list[str]] = {n.id: [] for n in descendants}
    for e in relevant_edges:
        if e.target_id in preds_map:
            s_name = graph.nodes[e.source_id].name if e.source_id in graph.nodes else e.source_id
            preds_map[e.target_id].append(s_name)

    lines.extend([
        "## ジョブ詳細一覧（AI解析・レビュー用テーブル）",
        "",
        "| Job ID | 名称 | 種別 | 実行コマンド / 条件 | ホスト | 先行ノード | 備考 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ])
    for n in sorted(descendants, key=lambda item: item.id):
        cmd = (n.metadata.get("command") or n.metadata.get("trigger_cond") or "-").replace("|", "/")
        host = n.metadata.get("host") or "-"
        preds = ", ".join(preds_map.get(n.id, [])) or "-"
        cmt = (n.metadata.get("comment") or "-").replace("|", "/")
        if n.node_type == NodeType.NET and net_files and n.id in net_files:
            name_col = f"[{n.name}]({Path(net_files[n.id]).name})"
        else:
            name_col = n.name
        lines.append(
            f"| `{n.id}` | {name_col} | `{n.node_type.value}` | `{cmd}` | {host} | {preds} | {cmt} |"
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# Mermaid.js refuses to draw above these defaults (maxTextSize / maxEdges).
MERMAID_MAX_TEXT = 50000
MERMAID_MAX_EDGES = 500


def render_nested_mermaid(
    graph: JobGraph,
    root_id: Optional[str] = None,
    hide_recovery: bool = False,
    hide_deprecated: bool = False,
) -> str:
    """Mermaid flowchart with nested subgraphs (GROUP > NET > sub NET > JOB) for one subtree or the whole graph.

    Dependencies leaving the subtree are kept and their far end is drawn as an external node.
    """

    def hidden(n: JobNode) -> bool:
        return (hide_recovery and n.node_type == NodeType.RECOVERY) or (
            hide_deprecated and _is_deprecated(n.metadata)
        )

    children: dict[Optional[str], list[JobNode]] = {}
    for n in graph.nodes.values():
        pid = n.parent_id if n.parent_id in graph.nodes else None
        children.setdefault(pid, []).append(n)

    if root_id is not None:
        roots = [graph.nodes[root_id]] if root_id in graph.nodes else []
    else:
        roots = children.get(None, [])

    body: list[str] = []
    inside: set[str] = set()

    def walk(n: JobNode, indent: str) -> None:
        if hidden(n):
            return
        inside.add(n.id)
        kids = sorted(children.get(n.id, []), key=lambda k: k.name)
        if not kids:
            body.append(indent + _format_node_decl(n).lstrip())
            return
        cmt = str(n.metadata.get("comment") or "")
        body.append(f'{indent}subgraph {safe_mermaid_id(n.id)} ["{_format_node_label(n.name, cmt)}"]')
        for k in kids:
            walk(k, indent + "    ")
        body.append(f"{indent}end")
        if n.node_type == NodeType.NET:
            body.append(f"{indent}class {safe_mermaid_id(n.id)} {'deprecated' if _is_deprecated(n.metadata) else 'subnet'}")

    for r in sorted(roots, key=lambda k: k.name):
        walk(r, "    ")

    edge_lines: list[str] = []
    outside: set[str] = set()
    for e in graph.edges:
        if hide_recovery and e.edge_type == EdgeType.RECOVERY:
            continue
        s_in, t_in = e.source_id in inside, e.target_id in inside
        if not (s_in or t_in) or e.source_id == e.target_id:
            continue
        far = e.target_id if s_in else e.source_id
        if not (s_in and t_in):
            far_node = graph.nodes.get(far)
            if far_node is None or hidden(far_node):
                continue
            outside.add(far)
        edge_lines.append(_format_edge(e))

    lines = [
        "flowchart LR",
        "    classDef subnet fill:#e1d5e7,stroke:#9673a6;",
        "    classDef deprecated fill:#e5e7eb,stroke:#6b7280,color:#4b5563,stroke-dasharray: 5 3;",
        "    classDef recovery fill:#f8cecc,stroke:#b85450,stroke-dasharray: 4 2;",
        "    classDef condition fill:#fff2cc,stroke:#d6b656;",
        "    classDef external fill:#f5f5f5,stroke:#666,stroke-dasharray: 5 5;",
        *body,
    ]
    for oid in sorted(outside):
        o = graph.nodes[oid]
        lines.append(f'    {safe_mermaid_id(oid)}["{_format_node_label(o.name, suffix="(範囲外)")}"]:::external')
    lines.extend(edge_lines)
    text = "\n".join(lines) + "\n"
    if len(text) > MERMAID_MAX_TEXT or len(edge_lines) > MERMAID_MAX_EDGES:
        text = (
            f"%% 注意: {len(text)}文字 / {len(edge_lines)}エッジ。Mermaid既定上限"
            f"（{MERMAID_MAX_TEXT}文字 / {MERMAID_MAX_EDGES}エッジ）を超えるため描画されない場合があります。"
            "グループ単位で表示してください。\n" + text
        )
    return text


def render_mermaid(
    graph: JobGraph,
    out_dir: str | Path,
    hide_recovery: bool = False,
    max_nodes: int = 500,
) -> dict[str, Path]:
    """Render JobGraph to AI-readable Mermaid + Markdown files under `<out_dir>/mermaid/`."""
    base = Path(out_dir) / "mermaid"
    l2_dir = base / "l2"
    l2_dir.mkdir(parents=True, exist_ok=True)

    nets = sorted(graph.get_nets(), key=lambda n: n.name)
    net_rel_files = {net.id: f"l2/{safe_filename(net.id)}.md" for net in nets}
    outputs: dict[str, Path] = {}

    for net in nets:
        l2_path = base / net_rel_files[net.id]
        _render_l2_net(
            graph,
            net,
            l2_path,
            hide_recovery=hide_recovery,
            max_nodes=max_nodes,
            net_files=net_rel_files,
        )
        outputs[f"l2:{net.id}"] = l2_path

    l1_path = base / "L1_overview.md"
    _render_l1_overview(graph, l1_path, net_rel_files)
    outputs["l1"] = l1_path

    # One nested (subgraph-in-subgraph) diagram per top-level group / ungrouped net.
    nested_roots = sorted(
        (n for n in graph.nodes.values() if n.parent_id not in graph.nodes and n.node_type in {NodeType.GROUP, NodeType.NET}),
        key=lambda n: n.name,
    )
    nested_rel_files = {n.id: f"nested/{safe_filename(n.id)}.md" for n in nested_roots}
    for n in nested_roots:
        path = base / nested_rel_files[n.id]
        path.parent.mkdir(parents=True, exist_ok=True)
        code = render_nested_mermaid(graph, root_id=n.id, hide_recovery=hide_recovery)
        path.write_text(
            f"# 入れ子全体図: {n.name}\n\n`{n.id}` 配下のネット・ジョブを入れ子で表示します（範囲外との依存は破線ノード）。\n\n"
            f"```mermaid\n{code}```\n",
            encoding="utf-8",
        )
        outputs[f"nested:{n.id}"] = path

    summary = graph.summary()
    orphans = graph.detect_orphan_jobs()
    idx_lines = [
        "# BatchDrawIO 可視化ドキュメント目次（AI / 人手兼用）",
        "",
        "## 資産サマリー",
        "",
        f"- **入力システム**: `{summary['source_system']}`",
        f"- **総ノード数**: {summary['total_nodes']}",
        f"- **総エッジ数**: {summary['total_edges']}",
        f"- **種別内訳**: `{summary['nodes_by_type']}`",
        f"- **孤立ジョブ候補数（棚卸し対象）**: {summary['orphan_job_count']}",
        "",
        "## ドキュメント一覧",
        "",
        "- [L1 全体俯瞰トポロジー図](L1_overview.md)",
        "",
        "### L2 個別ネットワーク／ジョブネット",
        "",
        "| Net / Jobnet ID | 名称 | ファイルリンク |",
        "| :--- | :--- | :--- |",
    ]
    for net in nets:
        rel = net_rel_files[net.id]
        idx_lines.append(f"| `{net.id}` | {net.name} | [{rel}]({rel}) |")

    if nested_roots:
        idx_lines.extend(["", "### 入れ子全体図（グループ単位: グループ＞ネット＞ジョブ）", ""])
        for n in nested_roots:
            rel = nested_rel_files[n.id]
            idx_lines.append(f"- [{n.name}]({rel})")

    if orphans:
        idx_lines.extend(["", "## 孤立ジョブ候補（先行・後行なし）", ""])
        for oid in orphans[:100]:
            idx_lines.append(f"- `{oid}`")
        if len(orphans) > 100:
            idx_lines.append(f"- ... 他 {len(orphans) - 100} 件")

    idx_path = base / "INDEX.md"
    idx_path.write_text("\n".join(idx_lines) + "\n", encoding="utf-8")
    outputs["index"] = idx_path

    return outputs
