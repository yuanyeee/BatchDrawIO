"""Parser for A-AUTO master CSV exports (separate or single-table list CSV) with configurable mapping."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any, Optional

from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType

DEFAULT_COLUMN_MAPPING: dict[str, dict[str, list[str]]] = {
    "networks": {
        "old_master": ["旧ﾏｽﾀ=(*)", "旧マスタ=(*)", "旧ﾏｽﾀ", "旧マスタ", "old_master"],
        "network_id": [
            "network_id", "net_id", "NETID", "ネットワークID", "ネットワーク名",
            "NET_ID", "NET名", "ﾈｯﾄ名", "ネット名",
        ],
        "network_name": ["network_name", "net_name", "ネットワーク名称", "業務名", "NET_NAME"],
        "group": [
            "group", "group_id", "business_domain", "業務グループ", "業務区分",
            "GROUP", "ｼｽﾃﾑｸｵﾘﾌｧｲｱ", "システムクオリファイア",
        ],
        "schedule": ["schedule", "start_time", "起動時刻", "スケジュール", "START_TIME", "時間指定"],
        "trigger_type": ["trigger_type", "トリガ種別", "TRIGGER_TYPE", "ﾃﾞｰﾀ待ち", "データ待ち"],
        "trigger_cond": ["trigger_cond", "トリガ条件", "TRIGGER_COND"],
        "preceding_nets": [
            "preceding_nets", "preceding_network_id", "先行ネットワーク",
            "先行ネットワークID", "PRECEDING_NET", "前提NET", "前提ﾈｯﾄ",
        ],
        "succeeding_nets": ["後続NET", "後続ﾈｯﾄ", "後続ネットワーク", "succeeding_nets"],
        "jcl_list": ["JCL", "jcl", "JCL一覧", "ジョブ一覧"],
        "exec_class": ["実行区分", "exec_class"],
        "effective_date": ["発効日", "effective_date"],
        "comment": [
            "comment", "description", "備考", "説明", "COMMENT",
            "ﾈｯﾄﾜｰｸ略称", "ネットワーク略称",
        ],
    },
    "jobs": {
        "network_id": [
            "network_id", "net_id", "NETID", "ネットワークID", "ネットワーク名",
            "NET_ID", "NET名", "ﾈｯﾄ名", "ネット名",
        ],
        "job_id": ["job_id", "JOBID", "ジョブID", "ジョブ番号", "JOB_ID"],
        "job_name": ["job_name", "ジョブ名", "ジョブ名称", "JOB_NAME"],
        "job_type": ["job_type", "種別", "ジョブ種別", "JOB_TYPE"],
        "command": ["command", "script", "実行コマンド", "コマンド", "スクリプト", "COMMAND"],
        "host": ["host", "exec_host", "実行ホスト", "ホスト", "HOST"],
        "preceding_jobs": ["preceding_jobs", "preceding_job", "先行ジョブ", "先行条件", "PRECEDING_JOB"],
        "trigger_type": ["trigger_type", "トリガ種別", "TRIGGER_TYPE"],
        "trigger_cond": ["trigger_cond", "トリガ条件", "TRIGGER_COND"],
        "recovery_flag": ["recovery_flag", "リカバリフラグ", "異常回復", "RECOVERY"],
        "comment": ["comment", "description", "備考", "説明", "COMMENT"],
    },
}

_SPLIT_JOB_RE = re.compile(r"[;,|\s]+")
_SPLIT_NET_RE = re.compile(r"[/;,|\s]+")
_IGNORE_REFS = {"-", "NONE", "none", "なし", "後続なし", "前提なし"}


def load_column_mapping(mapping_path: Optional[str | Path] = None) -> dict[str, dict[str, list[str]]]:
    """Load custom column mapping JSON merged onto DEFAULT_COLUMN_MAPPING."""
    merged = {
        section: {field: list(aliases) for field, aliases in fields.items()}
        for section, fields in DEFAULT_COLUMN_MAPPING.items()
    }
    if mapping_path is None:
        return merged

    custom = json.loads(read_text_safe(mapping_path, encoding="auto"))
    for section in ("networks", "jobs"):
        if section in custom and isinstance(custom[section], dict):
            for field, aliases in custom[section].items():
                if isinstance(aliases, list):
                    existing = merged[section].get(field, [])
                    merged[section][field] = aliases + [a for a in existing if a not in aliases]
    return merged


def _build_header_index(headers: list[str], field_aliases: dict[str, list[str]]) -> dict[str, str]:
    """Map canonical field name -> actual CSV header name."""
    norm_headers = {h.strip().lower(): h for h in headers if h is not None}
    exact_headers = {h.strip(): h for h in headers if h is not None}
    resolved: dict[str, str] = {}
    for canonical, aliases in field_aliases.items():
        for alias in aliases:
            if alias in exact_headers:
                resolved[canonical] = exact_headers[alias]
                break
            low = alias.strip().lower()
            if low in norm_headers:
                resolved[canonical] = norm_headers[low]
                break
    return resolved


def _get_val(row: dict[str, Any], col_map: dict[str, str], field: str) -> str:
    col = col_map.get(field)
    if not col:
        return ""
    val = row.get(col)
    return "" if val is None else str(val).strip()


def _parse_csv_rows(path: str | Path, encoding: str) -> tuple[list[str], list[dict[str, str]]]:
    text = read_text_safe(path, encoding=encoding)
    reader = csv.DictReader(io.StringIO(text))
    headers = list(reader.fieldnames or [])
    rows = [dict(r) for r in reader]
    return headers, rows


def _infer_job_node_type(job_type_str: str, recovery_flag: str, trigger_type: str) -> NodeType:
    rec = recovery_flag.strip().lower()
    if rec in {"1", "y", "yes", "true", "recovery", "異常回復", "リカバリ", "リカバリー"}:
        return NodeType.RECOVERY
    jt = job_type_str.strip().lower()
    if any(k in jt for k in ("recovery", "リカバリ", "回復")):
        return NodeType.RECOVERY
    if any(k in jt for k in ("cond", "trigger", "file", "wait", "監視", "トリガ", "分岐", "判定")):
        return NodeType.CONDITION
    tt = trigger_type.strip().upper()
    if tt in {"FILE", "EVENT", "WAIT"} and not jt:
        return NodeType.CONDITION
    return NodeType.JOB


def _split_job_refs(raw: str) -> list[str]:
    if not raw or raw.strip() in _IGNORE_REFS:
        return []
    return [tok.strip() for tok in _SPLIT_JOB_RE.split(raw.strip()) if tok.strip() and tok.strip() not in _IGNORE_REFS]


def _split_net_refs(raw: str) -> list[str]:
    if not raw or raw.strip() in _IGNORE_REFS:
        return []
    return [tok.strip() for tok in _SPLIT_NET_RE.split(raw.strip()) if tok.strip() and tok.strip() not in _IGNORE_REFS]


EXEC_CLASS_DESCRIPTIONS: dict[str, str] = {
    "1": "ホスト夜NET",
    "2": "ホスト昼NET",
    "3": "サーバー夜NET",
    "4": "サーバー昼NET",
    "X": "スケジュールなし",
    "削除まち": "削除申請済みNET（削除開始日の1ヵ月後にマスタから消去）",
    "削除待ち": "削除申請済みNET（削除開始日の1ヵ月後にマスタから消去）",
}

_DEPRECATED_META_KEYS = (
    "old_master",
    "pending_delete",
    "status_category",
    "status_label",
    "status_detail",
    "effective_date",
    "exec_class",
    "exec_class_desc",
    "environment",
    "data_wait",
)


def parse_aauto_csv(
    networks_csv: str | Path,
    jobs_csv: Optional[str | Path] = None,
    mapping_path: Optional[str | Path] = None,
    encoding: str = "auto",
    include_old_master: bool = True,
) -> JobGraph:
    """Parse A-AUTO master CSV export(s) (including single-CSV list format with JCL column) into JobGraph."""
    mapping = load_column_mapping(mapping_path)
    graph = JobGraph(source_system="aauto")

    net_headers, net_rows = _parse_csv_rows(networks_csv, encoding=encoding)
    net_col = _build_header_index(net_headers, mapping["networks"])

    if jobs_csv is not None:
        job_headers, job_rows = _parse_csv_rows(jobs_csv, encoding=encoding)
    else:
        job_headers, job_rows = net_headers, net_rows
    job_col = _build_header_index(job_headers, mapping["jobs"])

    group_ids: dict[str, str] = {}
    net_preceding_pairs: list[tuple[str, str]] = []   # (net_id, raw_prec_net)
    net_succeeding_pairs: list[tuple[str, str]] = []  # (net_id, raw_succ_net)

    def ensure_group(group_name: str) -> Optional[str]:
        g_name = group_name.strip()
        if not g_name:
            return None
        gid = f"GRP:{g_name}"
        if gid not in graph.nodes:
            graph.add_node(
                JobNode(
                    id=gid,
                    name=g_name,
                    node_type=NodeType.GROUP,
                    parent_id=None,
                    metadata={"aauto_group": g_name},
                )
            )
            group_ids[g_name] = gid
        return gid

    # Pre-scan active (non-old_master) net IDs so old_master rows never overwrite active definitions
    active_net_ids: set[str] = {
        _get_val(r, net_col, "network_id")
        for r in net_rows
        if _get_val(r, net_col, "network_id") and _get_val(r, net_col, "old_master") != "*"
    }

    # Pass 1a: Create GROUP, NET, and (if single-CSV JCL column exists) JCL job chains
    for row in net_rows:
        old_flag = _get_val(row, net_col, "old_master")
        is_old = old_flag == "*"
        if is_old and not include_old_master:
            continue

        raw_net_id = _get_val(row, net_col, "network_id")
        if not raw_net_id:
            continue
        eff = _get_val(row, net_col, "effective_date")
        base_name = _get_val(row, net_col, "network_name") or raw_net_id

        if is_old:
            if raw_net_id in active_net_ids or raw_net_id in graph.nodes:
                base_old_id = f"{raw_net_id}@OLD_{eff}" if eff else f"{raw_net_id}@OLD"
                node_id = base_old_id
                suffix_n = 2
                while node_id in graph.nodes:
                    node_id = f"{base_old_id}#{suffix_n}"
                    suffix_n += 1
            else:
                node_id = raw_net_id
            net_name = base_name if base_name.endswith("[旧]") else f"{base_name} [旧]"
        else:
            node_id = raw_net_id
            net_name = base_name

        group_name = _get_val(row, net_col, "group") or "DEFAULT_GROUP"
        gid = ensure_group(group_name)
        exec_class = _get_val(row, net_col, "exec_class")
        exec_key = exec_class.upper() if exec_class.upper() == "X" else exec_class
        exec_desc = EXEC_CLASS_DESCRIPTIONS.get(exec_key, "")
        trigger_type = _get_val(row, net_col, "trigger_type")
        if trigger_type == "なし":
            trigger_type = ""

        if node_id not in graph.nodes:
            meta: dict[str, Any] = {
                "schedule": _get_val(row, net_col, "schedule"),
                "trigger_type": trigger_type,
                "trigger_cond": _get_val(row, net_col, "trigger_cond"),
                "comment": _get_val(row, net_col, "comment"),
            }
            if group_name and group_name != "DEFAULT_GROUP":
                meta["environment"] = group_name
            if trigger_type:
                meta["data_wait"] = trigger_type
            if exec_class:
                meta["exec_class"] = exec_class
            if exec_desc:
                meta["exec_class_desc"] = exec_desc
            if eff:
                meta["effective_date"] = eff
            if is_old:
                meta["old_master"] = True
                meta["original_net_id"] = raw_net_id
                meta["status_category"] = "old_master"
                meta["status_label"] = "旧マスタ (*)"
                meta["status_detail"] = (
                    f"灰色の行は旧マスタになります。今は使用されていません。"
                    f"（発効日〔登録日 or 変更開始日〕: {eff or '不明'}）"
                )
            elif exec_class in {"削除まち", "削除待ち"}:
                meta["pending_delete"] = True
                meta["status_category"] = "pending_delete"
                meta["status_label"] = "削除まち"
                meta["status_detail"] = (
                    f"削除申請済みNETです。削除開始日の1ヵ月後にはマスタから情報が消えます。"
                    f"（発効日〔登録日 or 変更開始日〕: {eff or '不明'}）"
                )

            graph.add_node(
                JobNode(
                    id=node_id,
                    name=net_name,
                    node_type=NodeType.NET,
                    parent_id=gid,
                    metadata=meta,
                )
            )
        else:
            meta = graph.nodes[node_id].metadata

        for prec in _split_net_refs(_get_val(row, net_col, "preceding_nets")):
            net_preceding_pairs.append((node_id, prec))
        for succ in _split_net_refs(_get_val(row, net_col, "succeeding_nets")):
            net_succeeding_pairs.append((node_id, succ))

        # Single-CSV list mode: expand `JCL` column (`JOB001/JOB002/...`) into sequential jobs
        if jobs_csv is None:
            jcl_raw = _get_val(row, net_col, "jcl_list")
            jcls = _split_net_refs(jcl_raw)
            if jcls:
                meta["jcl_count"] = len(jcls)
            seen_jcl: dict[str, int] = {}
            prev_full_id: Optional[str] = None
            for jcl_name in jcls:
                cnt = seen_jcl.get(jcl_name, 0) + 1
                seen_jcl[jcl_name] = cnt
                job_id = jcl_name if cnt == 1 else f"{jcl_name}#{cnt}"
                full_job_id = f"{node_id}/{job_id}"
                ntype = NodeType.CONDITION if jcl_name.upper() == "DUMMY" else NodeType.JOB
                job_meta: dict[str, Any] = {
                    "job_id": job_id,
                    "command": jcl_name,
                    "from_jcl_list": True,
                    "comment": _get_val(row, net_col, "comment"),
                }
                for dk in _DEPRECATED_META_KEYS:
                    if dk in meta:
                        job_meta[dk] = meta[dk]
                graph.add_node(
                    JobNode(
                        id=full_job_id,
                        name=jcl_name,
                        node_type=ntype,
                        parent_id=node_id,
                        metadata=job_meta,
                    )
                )
                if prev_full_id is not None:
                    graph.add_edge(JobEdge(source_id=prev_full_id, target_id=full_job_id, edge_type=EdgeType.NORMAL))
                prev_full_id = full_job_id

    # Pass 1b: Create JOB/RECOVERY/CONDITION nodes from explicit job rows (if job_id column exists)
    job_preceding_pairs: list[tuple[str, str, str]] = []  # (net_id, full_job_id, raw_prec)
    for row in job_rows:
        net_id = _get_val(row, job_col, "network_id")
        job_id = _get_val(row, job_col, "job_id")
        if not net_id or not job_id:
            continue
        if net_id not in graph.nodes:
            gid = ensure_group("DEFAULT_GROUP")
            graph.add_node(
                JobNode(
                    id=net_id,
                    name=net_id,
                    node_type=NodeType.NET,
                    parent_id=gid,
                    metadata={"implicit_net": True},
                )
            )
        full_job_id = f"{net_id}/{job_id}"
        job_name = _get_val(row, job_col, "job_name") or job_id
        job_type_str = _get_val(row, job_col, "job_type")
        recovery_flag = _get_val(row, job_col, "recovery_flag")
        trigger_type = _get_val(row, job_col, "trigger_type")
        node_type = _infer_job_node_type(job_type_str, recovery_flag, trigger_type)

        job_meta_exp: dict[str, Any] = {
            "job_id": job_id,
            "job_type": job_type_str,
            "command": _get_val(row, job_col, "command"),
            "host": _get_val(row, job_col, "host"),
            "trigger_type": trigger_type,
            "trigger_cond": _get_val(row, job_col, "trigger_cond"),
            "comment": _get_val(row, job_col, "comment"),
        }
        parent_meta = graph.nodes[net_id].metadata
        for dk in _DEPRECATED_META_KEYS:
            if dk in parent_meta:
                job_meta_exp[dk] = parent_meta[dk]

        graph.add_node(
            JobNode(
                id=full_job_id,
                name=job_name,
                node_type=node_type,
                parent_id=net_id,
                metadata=job_meta_exp,
            )
        )
        for prec in _split_job_refs(_get_val(row, job_col, "preceding_jobs")):
            job_preceding_pairs.append((net_id, full_job_id, prec))

    def ensure_external(ext_key: str, display_name: str) -> str:
        ext_id = f"EXT:{ext_key}"
        if ext_id not in graph.nodes:
            graph.add_node(
                JobNode(
                    id=ext_id,
                    name=display_name,
                    node_type=NodeType.EXTERNAL,
                    parent_id=None,
                    metadata={"external_ref": ext_key},
                )
            )
        return ext_id

    # Pass 2a: Network-level preceding & succeeding edges (deduplicated via uniform label)
    for net_id, raw_prec in net_preceding_pairs:
        prec_clean = raw_prec.removesuffix(".END").removesuffix(".end")
        src_id = prec_clean if prec_clean in graph.nodes else ensure_external(prec_clean, prec_clean)
        graph.add_edge(JobEdge(source_id=src_id, target_id=net_id, edge_type=EdgeType.CROSS_NET, label="NET連携"))

    for net_id, raw_succ in net_succeeding_pairs:
        succ_clean = raw_succ.removesuffix(".END").removesuffix(".end")
        dst_id = succ_clean if succ_clean in graph.nodes else ensure_external(succ_clean, succ_clean)
        graph.add_edge(JobEdge(source_id=net_id, target_id=dst_id, edge_type=EdgeType.CROSS_NET, label="NET連携"))

    # Pass 2b: Job-level preceding edges (same-net and cross-net)
    for net_id, full_job_id, raw_prec in job_preceding_pairs:
        target_node = graph.nodes[full_job_id]
        is_cross = False
        if "/" in raw_prec:
            src_candidate = raw_prec
            other_net = raw_prec.split("/", 1)[0]
            is_cross = other_net != net_id
            if src_candidate in graph.nodes:
                src_id = src_candidate
            else:
                src_id = ensure_external(src_candidate, src_candidate)
                is_cross = True
        else:
            src_candidate = f"{net_id}/{raw_prec}"
            if src_candidate in graph.nodes:
                src_id = src_candidate
            elif raw_prec in graph.nodes and graph.nodes[raw_prec].node_type == NodeType.NET:
                src_id = raw_prec
                is_cross = True
            else:
                src_id = ensure_external(f"{net_id}/{raw_prec}", raw_prec)

        if is_cross:
            edge_type = EdgeType.CROSS_NET
            label = "跨NET依存"
        elif target_node.node_type == NodeType.RECOVERY:
            edge_type = EdgeType.RECOVERY
            label = "異常時"
        else:
            edge_type = EdgeType.NORMAL
            label = ""

        graph.add_edge(JobEdge(source_id=src_id, target_id=full_job_id, edge_type=edge_type, label=label))

    return graph
