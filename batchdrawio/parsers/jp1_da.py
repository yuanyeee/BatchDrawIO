"""Parser for JP1/AJS3 - Definition Assistant (DA) Excel templates (.xlsx/.xlsm) and CSV."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Optional

from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType
from batchdrawio.parsers.jp1_ajsprint import describe_jp1_ty, map_jp1_ty
from batchdrawio.xlsx_utils import read_xlsx_rows

DEFAULT_DA_MAPPING: dict[str, list[str]] = {
    "action": ["区分", "処理区分", "操作区分", "action"],
    "unit_name": ["ユニット名", "unit_name"],
    "parent_path": ["上位ユニット完全名", "上位ユニット", "parent_path"],
    "unit_type": ["ユニット種別", "種別", "ty", "unit_type"],
    "comment": ["コメント", "comment"],
    "size_x": ["サイズ/横", "マップサイズ/横", "サイズ(横)", "size_x"],
    "size_y": ["サイズ/縦", "マップサイズ/縦", "サイズ(縦)", "size_y"],
    "pos_x": ["位置/横", "位置情報/横", "位置(横)", "横位置", "pos_x"],
    "pos_y": ["位置/縦", "位置情報/縦", "位置(縦)", "縦位置", "pos_y"],
    "preceding": ["先行ユニット名", "先行ユニット", "先行", "preceding"],
    "conn_type": ["接続種別", "接続方法", "conn_type"],
    "command": ["実行ファイル名", "スクリプトファイル名", "コマンド文", "コマンドライン", "command"],
    "params": ["パラメーター", "パラメータ", "params"],
    "watch_file": ["監視対象ファイル名", "watch_file"],
    "host": ["実行先エージェント", "実行エージェント", "実行ホスト", "実行エージェント名", "ホスト名", "host"],
    "schedule": ["開始時刻", "スケジュール", "schedule"],
    "wait_units": ["待ち合わせ対象ユニット名", "待ち合わせ対象ユニット", "待ち合わせ対象", "eun", "wait_units"],
    "connector_target": ["接続先のジョブネット名", "接続先ジョブネット名", "接続先ルートジョブネット", "ncr", "connector_target"],
    "owner": ["所有者", "owner"],
    "resource_group": ["JP1資源グループ", "資源グループ", "resource_group"],
    "hold": ["保留", "hold"],
    "cycle": ["処理サイクル", "サイクル", "処理サイクル/サイクル", "cycle"],
    "end_delay": ["終了遅延監視", "終了遅延", "end_delay"],
    "warn_threshold": ["警告しきい値", "warn_threshold"],
    "abn_threshold": ["異常しきい値", "abn_threshold"],
    "updated_at": ["最終更新日時", "更新日時", "updated_at"],
}

_DA_FIELD_SKIP_HEADERS = {
    "ユニット名",
    "上位ユニット完全名",
    "ユニット種別",
    "コメント",
    "先行",
    "先行ユニット名",
    "接続種別",
    "unit_name",
    "parent_path",
    "unit_type",
    "comment",
    "preceding",
    "conn_type",
}

_SPLIT_PREC_RE = re.compile(r"[\r\n;,]+")
_SUBHEADER_TOKENS = {"横", "縦"}


def _norm_hdr(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _load_da_mapping(mapping_path: Optional[str | Path]) -> dict[str, list[str]]:
    merged = {k: list(v) for k, v in DEFAULT_DA_MAPPING.items()}
    if mapping_path is None:
        return merged
    raw = json.loads(read_text_safe(mapping_path, encoding="auto"))
    section = raw.get("jp1_da", raw)
    if isinstance(section, dict):
        for k, aliases in section.items():
            if isinstance(aliases, list):
                existing = merged.get(k, [])
                merged[k] = aliases + [a for a in existing if a not in aliases]
    return merged


def _detect_header_with_sections(
    raw_rows: list[list[str]],
) -> tuple[list[str], list[str], list[str], list[list[str]]]:
    """Detect 1-, 2-, or 3-row DA template headers and return (headers, sections, display_labels, data_rows)."""
    header_idx = 0
    unit_col = -1
    for idx, row in enumerate(raw_rows[:40]):
        cleaned = [_norm_hdr(c) for c in row]
        if "ユニット名" in cleaned:
            header_idx = idx
            unit_col = cleaned.index("ユニット名")
            break
        lowered = [c.lower() for c in cleaned]
        if "unit_name" in lowered:
            header_idx = idx
            unit_col = lowered.index("unit_name")
            break

    base_row = [_norm_hdr(c) for c in raw_rows[header_idx]]
    top_row = [_norm_hdr(c) for c in raw_rows[header_idx - 1]] if header_idx > 0 else []

    # Check if header_idx + 1 is a 3rd-tier sub-header row (e.g. `縦` / `横` under `位置情報` / `サイズ`)
    has_sub_below = False
    if header_idx + 1 < len(raw_rows):
        below = [_norm_hdr(c) for c in raw_rows[header_idx + 1]]
        below_unit = below[unit_col] if 0 <= unit_col < len(below) else ""
        if not below_unit and any(tok in _SUBHEADER_TOKENS for tok in below):
            has_sub_below = True

    if has_sub_below:
        sub_row = [_norm_hdr(c) for c in raw_rows[header_idx + 1]]
        width = max(len(base_row), len(sub_row), len(top_row))
        headers: list[str] = []
        sections: list[str] = []
        display_labels: list[str] = []
        last_parent = ""
        cur_top = ""
        for c_idx in range(width):
            b_val = base_row[c_idx] if c_idx < len(base_row) else ""
            s_val = sub_row[c_idx] if c_idx < len(sub_row) else ""
            t_val = top_row[c_idx] if c_idx < len(top_row) else ""
            if t_val:
                cur_top = t_val
            if b_val:
                last_parent = b_val
            if s_val:
                if s_val in _SUBHEADER_TOKENS and last_parent:
                    headers.append(f"{last_parent}/{s_val}")
                else:
                    headers.append(s_val)
                if last_parent and last_parent != s_val:
                    display_labels.append(f"{last_parent} / {s_val}")
                else:
                    display_labels.append(s_val)
            elif b_val:
                headers.append(b_val)
                display_labels.append(b_val)
                last_parent = ""
            else:
                last_parent = ""
                headers.append(t_val)
                display_labels.append(t_val)
            sections.append(cur_top if (t_val or b_val or s_val) else "")
        return headers, sections, display_labels, raw_rows[header_idx + 2 :]

    # 2-row header mode: parent row is header_idx - 1 (e.g. BatchDrawIO exported DA format)
    parent_row: list[str] = []
    if header_idx > 0:
        raw_parent = [_norm_hdr(c) for c in raw_rows[header_idx - 1]]
        last_parent = ""
        for c_idx, child_val in enumerate(base_row):
            p_val = raw_parent[c_idx] if c_idx < len(raw_parent) else ""
            if p_val:
                last_parent = p_val
                parent_row.append(p_val)
            elif child_val in _SUBHEADER_TOKENS and last_parent:
                parent_row.append(last_parent)
            else:
                last_parent = ""
                parent_row.append("")

    headers = []
    sections = []
    display_labels = []
    for c_idx, child_val in enumerate(base_row):
        p_val = parent_row[c_idx] if c_idx < len(parent_row) else ""
        if p_val and child_val in _SUBHEADER_TOKENS:
            headers.append(f"{p_val}/{child_val}")
            display_labels.append(f"{p_val} / {child_val}")
        else:
            headers.append(child_val)
            display_labels.append(child_val)
        sections.append("")

    return headers, sections, display_labels, raw_rows[header_idx + 1 :]


def _detect_header_and_rows(raw_rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """Detect 1-, 2-, or 3-row DA template headers around the row containing `ユニット名`."""
    headers, _sections, _display_labels, data_rows = _detect_header_with_sections(raw_rows)
    return headers, data_rows


def _resolve_columns(headers: list[str], mapping: dict[str, list[str]]) -> dict[str, int]:
    norm = {_norm_hdr(h).lower(): idx for idx, h in enumerate(headers) if _norm_hdr(h)}
    exact = {_norm_hdr(h): idx for idx, h in enumerate(headers) if _norm_hdr(h)}
    resolved: dict[str, int] = {}
    for canonical, aliases in mapping.items():
        for alias in aliases:
            a_norm = _norm_hdr(alias)
            if a_norm in exact:
                resolved[canonical] = exact[a_norm]
                break
            low = a_norm.lower()
            if low in norm:
                resolved[canonical] = norm[low]
                break
    return resolved


def _cell(row: list[str], col_idx: dict[str, int], field: str) -> str:
    idx = col_idx.get(field)
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _parse_int_opt(val: str) -> Optional[int]:
    try:
        return int(val.strip()) if val.strip() else None
    except ValueError:
        return None


def _split_lines(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [tok.strip() for tok in _SPLIT_PREC_RE.split(raw.strip()) if tok.strip()]


def parse_jp1_da(
    path: str | Path,
    sheet_name: Optional[str] = None,
    mapping_path: Optional[str | Path] = None,
    encoding: str = "auto",
    include_deleted: bool = False,
) -> JobGraph:
    """Parse JP1/AJS3 - Definition Assistant (DA) Excel (.xlsx/.xlsm) or CSV into JobGraph."""
    src = Path(path)
    if src.suffix.lower() in {".xlsx", ".xlsm"}:
        raw_rows = read_xlsx_rows(src, sheet_name=sheet_name)
    else:
        text = read_text_safe(src, encoding=encoding)
        raw_rows = [list(r) for r in csv.reader(io.StringIO(text))]

    if not raw_rows:
        return JobGraph(source_system="jp1-da")

    mapping = _load_da_mapping(mapping_path)
    headers, sections, display_labels, data_rows = _detect_header_with_sections(raw_rows)
    col_idx = _resolve_columns(headers, mapping)

    graph = JobGraph(source_system="jp1-da")
    pending_rels: list[tuple[str, Optional[str], str, str]] = []
    pending_waits: list[tuple[str, str]] = []
    pending_conns: list[tuple[str, str]] = []

    def ensure_ancestors(parent_path: str) -> Optional[str]:
        clean = parent_path.strip().rstrip("/")
        if not clean or clean == "/":
            return None
        parts = [p for p in clean.split("/") if p]
        cur_parent: Optional[str] = None
        for part in parts:
            full = f"{cur_parent}/{part}" if cur_parent else f"/{part}"
            if full not in graph.nodes:
                graph.add_node(
                    JobNode(
                        id=full,
                        name=part,
                        node_type=NodeType.GROUP,
                        parent_id=cur_parent,
                        metadata={"implicit_from_da": True, "jp1_path": full},
                    )
                )
            cur_parent = full
        return cur_parent

    # Pass 1: Build nodes
    for row in data_rows:
        unit_name = _cell(row, col_idx, "unit_name")
        if not unit_name:
            continue
        action = _cell(row, col_idx, "action")
        if not include_deleted and action == "削除":
            continue

        raw_parent = _cell(row, col_idx, "parent_path")
        parent_id = ensure_ancestors(raw_parent)
        full_id = f"{parent_id}/{unit_name}" if parent_id else f"/{unit_name}"

        ty_code = _cell(row, col_idx, "unit_type") or ("g" if parent_id is None else "pj")
        node_type = map_jp1_ty(ty_code)

        px = _parse_int_opt(_cell(row, col_idx, "pos_x"))
        py = _parse_int_opt(_cell(row, col_idx, "pos_y"))
        grid_x = (px - 1) * 160 + 80 if px is not None else None
        grid_y = (py - 1) * 96 + 48 if py is not None else None

        cmd_val = _cell(row, col_idx, "command")
        params_val = _cell(row, col_idx, "params")
        watch_val = _cell(row, col_idx, "watch_file")
        if cmd_val and params_val:
            full_cmd = f"{cmd_val} {params_val}"
        else:
            full_cmd = cmd_val or watch_val

        da_fields: list[dict[str, str]] = []
        promoted = {i: k for k, i in col_idx.items()}  # column -> canonical field (host, command, ...)
        for c_idx, raw_val in enumerate(row):
            val = raw_val.strip()
            if not val:
                continue
            hdr = headers[c_idx] if c_idx < len(headers) else ""
            disp = display_labels[c_idx] if c_idx < len(display_labels) else hdr
            if hdr in _DA_FIELD_SKIP_HEADERS or disp in _DA_FIELD_SKIP_HEADERS:
                continue
            sec = sections[c_idx] if c_idx < len(sections) else ""
            entry = {"section": sec, "label": disp or f"Col{c_idx + 1}", "value": val}
            if c_idx in promoted:
                entry["field"] = promoted[c_idx]
            da_fields.append(entry)

        meta: dict[str, object] = {
            "jp1_ty": ty_code,
            "jp1_path": full_id,
            "da_action": action,
            "comment": _cell(row, col_idx, "comment"),
            "command": full_cmd,
            "host": _cell(row, col_idx, "host"),
            "schedule": _cell(row, col_idx, "schedule"),
            "da_pos_x": px,
            "da_pos_y": py,
            "da_size_x": _parse_int_opt(_cell(row, col_idx, "size_x")),
            "da_size_y": _parse_int_opt(_cell(row, col_idx, "size_y")),
        }
        ty_desc = describe_jp1_ty(ty_code)
        if ty_desc:
            meta["ty_desc"] = ty_desc
        for extra_key in (
            "params",
            "watch_file",
            "owner",
            "resource_group",
            "hold",
            "cycle",
            "end_delay",
            "warn_threshold",
            "abn_threshold",
            "updated_at",
        ):
            extra_val = _cell(row, col_idx, extra_key)
            if extra_val:
                meta[extra_key] = extra_val
        if da_fields:
            meta["da_fields"] = da_fields

        graph.add_node(
            JobNode(
                id=full_id,
                name=unit_name,
                node_type=node_type,
                parent_id=parent_id,
                grid_x=grid_x,
                grid_y=grid_y,
                metadata=meta,
            )
        )

        prec_raw = _cell(row, col_idx, "preceding")
        conn_raw = _cell(row, col_idx, "conn_type")
        if prec_raw:
            pending_rels.append((full_id, parent_id, prec_raw, conn_raw))

        wait_raw = _cell(row, col_idx, "wait_units")
        for target_wait in _split_lines(wait_raw):
            pending_waits.append((full_id, target_wait))

        conn_target = _cell(row, col_idx, "connector_target")
        if conn_target:
            pending_conns.append((full_id, conn_target))

    def resolve_ref(ref_path: str) -> str:
        norm = ref_path if ref_path.startswith("/") else f"/{ref_path}"
        if norm in graph.nodes:
            return norm
        for nid in graph.nodes:
            if nid.endswith(norm) or nid.endswith(f"/{ref_path.lstrip('/')}"):
                return nid
        ext_id = f"EXT:{norm}"
        if ext_id not in graph.nodes:
            graph.add_node(
                JobNode(
                    id=ext_id,
                    name=norm.split("/")[-1] or norm,
                    node_type=NodeType.EXTERNAL,
                    parent_id=None,
                    metadata={"external_path": norm},
                )
            )
        return ext_id

    # Pass 2: Build edges
    for full_id, parent_id, prec_raw, conn_raw in pending_rels:
        precs = _split_lines(prec_raw)
        conns = _split_lines(conn_raw)
        target_node = graph.nodes[full_id]

        for idx, p_name in enumerate(precs):
            if p_name.startswith("/"):
                src_id = resolve_ref(p_name)
                is_cross = True
            else:
                candidate = f"{parent_id}/{p_name}" if parent_id else f"/{p_name}"
                if candidate in graph.nodes:
                    src_id = candidate
                    is_cross = False
                else:
                    src_id = resolve_ref(candidate)
                    is_cross = True

            c_kind = (conns[idx] if idx < len(conns) else (conns[-1] if conns else "seq")).lower()
            if is_cross:
                edge_type = EdgeType.CROSS_NET
                label = "先行連携"
            elif target_node.node_type == NodeType.RECOVERY:
                edge_type = EdgeType.RECOVERY
                label = "異常時" if c_kind in {"con", "c"} else ""
            elif c_kind in {"con", "c"}:
                edge_type = EdgeType.CONDITIONAL
                label = "条件"
            else:
                edge_type = EdgeType.NORMAL
                label = ""

            graph.add_edge(JobEdge(source_id=src_id, target_id=full_id, edge_type=edge_type, label=label))

    for unit_id, target_wait in pending_waits:
        src_id = resolve_ref(target_wait)
        graph.add_edge(
            JobEdge(
                source_id=src_id,
                target_id=unit_id,
                edge_type=EdgeType.CROSS_NET,
                label="待ち合わせ(eun)",
            )
        )

    for unit_id, target_net in pending_conns:
        dst_id = resolve_ref(target_net)
        graph.add_edge(
            JobEdge(
                source_id=unit_id,
                target_id=dst_id,
                edge_type=EdgeType.CROSS_NET,
                label="コネクタ(ncr)",
            )
        )

    return graph
