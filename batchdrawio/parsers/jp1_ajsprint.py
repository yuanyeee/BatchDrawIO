"""Parser for JP1/AJS3 `ajsprint -a` unit definition text."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType

_UNIT_RE = re.compile(r"^unit\s*=\s*([^,;{\s]+)")
_TY_RE = re.compile(r"^ty\s*=\s*([^;\s]+)\s*;")
_CM_RE = re.compile(r'^cm\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')
_TE_RE = re.compile(r'^te\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')
_SC_RE = re.compile(r'^sc\s*=\s*"((?:[^"\\]|\\.)*)"\s*;')
_EX_RE = re.compile(r'^ex\s*=\s*"([^"]*)"\s*;')
_ST_RE = re.compile(r"^st\s*=\s*([^;]+);")
_SD_RE = re.compile(r"^sd\s*=\s*([^;]+);")
_EL_RE = re.compile(
    r"^el\s*=\s*([^,\s]+)\s*,\s*([^,\s]+)\s*,\s*([+-]?\d+)(?:[,\s]+|(?=[+-]))([+-]?\d+)\s*;"
)
_AR_RE = re.compile(r"^ar\s*=\s*\(\s*f\s*=\s*([^,\s]+)\s*,\s*t\s*=\s*([^,\)\s]+)(?:\s*,\s*([^)\s]+))?\s*\)\s*;")
_EUN_RE = re.compile(r"^eun\s*=\s*([^;\s]+)\s*;")
_NCR_RE = re.compile(r"^ncr\s*=\s*([^;\s]+)\s*;")
_ATTR_KV_RE = re.compile(r"^([a-zA-Z0-9_]+)\s*=\s*(.+?)\s*;$")

JP1_TY_DESCRIPTIONS: dict[str, str] = {
    "g": "ジョブグループ",
    "mg": "プランニンググループ",
    "n": "ジョブネット",
    "rn": "リカバリージョブネット",
    "rm": "リモートジョブネット",
    "rc": "起動条件",
    "pj": "PCジョブ",
    "j": "UNIXジョブ",
    "rp": "リカバリーPCジョブ",
    "rpj": "リカバリーPCジョブ",
    "rj": "リカバリーUNIXジョブ",
    "qj": "キュージョブ",
    "jdj": "判定ジョブ",
    "orj": "ORジョブ",
    "evwj": "JP1イベント受信監視ジョブ",
    "flwj": "ファイル監視ジョブ",
    "lfwj": "ログファイル監視ジョブ",
    "ntwj": "Windowsイベントログ監視ジョブ",
    "tmwj": "実行間隔制御ジョブ",
    "evsj": "JP1イベント送信ジョブ",
    "nc": "ジョブネットコネクタ",
    "fxj": "フレキシブルジョブ",
    "htpj": "HTTP接続ジョブ",
}

_JP1_ATTR_LABELS: dict[str, str] = {
    "sd": "開始日 (sd)",
    "prm": "パラメーター (prm)",
    "wkp": "作業用パス (wkp)",
    "si": "標準入力ファイル (si)",
    "so": "標準出力ファイル (so)",
    "se": "標準エラー出力ファイル (se)",
    "soa": "標準出力追加書込み (soa)",
    "sea": "標準エラー追加書込み (sea)",
    "ej": "異常終了判定 (ej)",
    "ejc": "異常終了しきい値 (ejc)",
    "ejl": "警告終了しきい値 (ejl)",
    "ejt": "タイムアウト時間 (ejt)",
    "ejf": "終了コードファイル (ejf)",
    "ha": "保留属性 (ha)",
    "mp": "多重起動 (mp)",
    "ni": "実行優先順位 (ni)",
    "eu": "実行ユーザー種別 (eu)",
    "un": "実行ユーザー (un)",
    "flwf": "監視対象ファイル (flwf)",
    "flwc": "監視条件 (flwc)",
    "flwi": "監視間隔 (flwi)",
    "cy": "処理サイクル (cy)",
    "sh": "スケジュールルール (sh)",
    "shd": "開始日ルール (shd)",
    "eh": "打切り時刻 (eh)",
    "ey": "処理予定日時 (ey)",
    "cl": "カレンダー/稼働日 (cl)",
    "op": "オープン時刻 (op)",
    "rg": "開始遅延監視 (rg)",
    "rh": "終了遅延監視 (rh)",
    "ln": "リンク先 (ln)",
    "ed": "終了遅延/終了時刻 (ed)",
    "etm": "タイムアウト時間 (etm)",
    "fd": "終了遅延監視時刻 (fd)",
    "ts": "環境変数ファイル (ts)",
    "ev": "環境変数 (ev)",
    "env": "環境変数 (env)",
    "rgp": "JP1資源グループ (rgp)",
    "opw": "所有者 (opw)",
    "md": "実行モード (md)",
    "eun": "待ち合わせ対象ユニット (eun)",
    "ncr": "接続先ジョブネット (ncr)",
    "cd": "変更日時 (cd)",
    "cdu": "最終更新日時 (cdu)",
    "jty": "ジョブ種別 (jty)",
    "wt": "待ち合わせ条件種別 (wt)",
    "wm": "待ち合わせ方法 (wm)",
    "wc": "待ち合わせ条件 (wc)",
}


def describe_jp1_ty(ty_code: str) -> str:
    """Return Japanese description for JP1 `ty=` unit type code."""
    return JP1_TY_DESCRIPTIONS.get((ty_code or "").strip().lower(), "")


def _clean_jp1_attr_val(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val.startswith('"') and val.endswith('"'):
        val = _unescape_jp1_str(val[1:-1])
    return val


def map_jp1_ty(ty_code: str) -> NodeType:
    """Map JP1 `ty=` unit type code to Unified IR NodeType."""
    code = ty_code.strip().lower()
    if code in {"g", "mg"}:
        return NodeType.GROUP
    if code in {"n", "rm"}:
        return NodeType.NET
    if code in {"rc", "jdj", "orj", "evwj", "flwj", "lfwj", "ntwj", "tmwj", "evsj", "nc"}:
        return NodeType.CONDITION
    if code.startswith("r") and code not in {"rm", "rc"}:
        # rn (recovery net), rj (recovery unix job), rp/rpj (recovery pc job), rflwj, etc.
        return NodeType.RECOVERY
    return NodeType.JOB


def _strip_comments(text: str) -> str:
    """Remove /* ... */ block comments and # full-line comments outside quotes."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_quote = False
    while i < n:
        ch = text[i]
        if in_quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue

        if ch == '"':
            in_quote = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(ch)
            i += 1
    cleaned_lines = []
    for line in "".join(out).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _unescape_jp1_str(val: str) -> str:
    return val.replace('\\"', '"').replace("\\\\", "\\")


def _iter_statements(text: str):
    """Yield individual JP1 statements, '{', and '}' outside double-quoted strings."""
    buf: list[str] = []
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quote = False
            i += 1
            continue

        if ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch in "{};":
            if ch == ";":
                buf.append(";")
                stmt = "".join(buf).strip()
                buf.clear()
                if stmt and stmt != ";":
                    yield stmt
            else:
                stmt = "".join(buf).strip()
                buf.clear()
                if stmt:
                    yield stmt
                yield ch
        elif ch in "\r\n":
            buf.append(" ")
        else:
            buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        yield tail


def parse_jp1_ajsprint(text: str) -> JobGraph:
    """Parse JP1/AJS3 `ajsprint -a` text into a JobGraph."""
    graph = JobGraph(source_system="jp1")
    cleaned = _strip_comments(text)

    stack: list[JobNode] = []
    pending_unit_name: Optional[str] = None
    # (parent_id, child_name) -> (grid_x, grid_y, ty_code)
    el_map: dict[tuple[str, str], tuple[int, int, str]] = {}
    # (parent_id, src_name, dst_name, rel_kind)
    raw_ars: list[tuple[str, str, str, str]] = []
    # (unit_id, target_ref, ref_kind) where ref_kind in {"eun", "ncr"}
    cross_refs: list[tuple[str, str, str]] = []

    def push_unit(unit_name: str) -> None:
        parent_id = stack[-1].id if stack else None
        full_id = f"{parent_id}/{unit_name}" if parent_id else f"/{unit_name}"
        node = JobNode(
            id=full_id,
            name=unit_name,
            node_type=NodeType.JOB,
            parent_id=parent_id,
            metadata={"jp1_path": full_id},
        )
        graph.add_node(node)
        stack.append(node)

    for stmt in _iter_statements(cleaned):
        line = stmt.strip()
        if not line:
            continue

        m_unit = _UNIT_RE.match(line)
        if m_unit:
            pending_unit_name = m_unit.group(1)
            continue

        if line == "{":
            if pending_unit_name is not None:
                push_unit(pending_unit_name)
                pending_unit_name = None
            continue

        if line == "}":
            if stack:
                stack.pop()
            continue

        if not stack:
            continue

        cur = stack[-1]

        if m := _TY_RE.match(line):
            ty_code = m.group(1)
            cur.node_type = map_jp1_ty(ty_code)
            cur.metadata["jp1_ty"] = ty_code
            ty_desc = describe_jp1_ty(ty_code)
            if ty_desc:
                cur.metadata["ty_desc"] = ty_desc
        elif m := _CM_RE.match(line):
            cur.metadata["comment"] = _unescape_jp1_str(m.group(1))
        elif m := _TE_RE.match(line):
            cur.metadata["command"] = _unescape_jp1_str(m.group(1))
        elif m := _SC_RE.match(line):
            cur.metadata.setdefault("command", _unescape_jp1_str(m.group(1)))
        elif m := _EX_RE.match(line):
            cur.metadata["host"] = m.group(1)
        elif m := _ST_RE.match(line):
            cur.metadata["schedule"] = m.group(1).strip()
        elif m := _SD_RE.match(line):
            sd_val = m.group(1).strip()
            cur.metadata["schedule_date"] = sd_val
            cur.metadata.setdefault("jp1_attrs", []).append({"label": _JP1_ATTR_LABELS["sd"], "value": sd_val})
        elif m := _EL_RE.match(line):
            child_name, child_ty, gx, gy = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
            el_map[(cur.id, child_name)] = (gx, gy, child_ty)
        elif m := _AR_RE.match(line):
            src_name, dst_name = m.group(1), m.group(2)
            rel_kind = (m.group(3) or "seq").strip().lower()
            raw_ars.append((cur.id, src_name, dst_name, rel_kind))
        elif m := _EUN_RE.match(line):
            eun_val = m.group(1).strip()
            cross_refs.append((cur.id, eun_val, "eun"))
            cur.metadata.setdefault("jp1_attrs", []).append({"label": _JP1_ATTR_LABELS["eun"], "value": eun_val})
        elif m := _NCR_RE.match(line):
            ncr_val = m.group(1).strip()
            cross_refs.append((cur.id, ncr_val, "ncr"))
            cur.metadata.setdefault("jp1_attrs", []).append({"label": _JP1_ATTR_LABELS["ncr"], "value": ncr_val})
        elif m := _ATTR_KV_RE.match(line):
            key = m.group(1).lower()
            val = _clean_jp1_attr_val(m.group(2))
            if val:
                if key == "prm":
                    cur.metadata["params"] = val
                elif key == "flwf":
                    cur.metadata["watch_file"] = val
                elif key == "ha":
                    cur.metadata["hold"] = val
                elif key == "cy":
                    cur.metadata["cycle"] = val
                elif key == "rgp":
                    cur.metadata["resource_group"] = val
                elif key == "opw":
                    cur.metadata["owner"] = val
                if key in _JP1_ATTR_LABELS:
                    cur.metadata.setdefault("jp1_attrs", []).append(
                        {"label": _JP1_ATTR_LABELS[key], "value": val}
                    )

    # Pass 2a: Apply `el=` GUI coordinates and fallback nodes if declared in `el=` without `unit=` block
    for (parent_id, child_name), (gx, gy, child_ty) in el_map.items():
        child_id = f"{parent_id}/{child_name}"
        if child_id in graph.nodes:
            node = graph.nodes[child_id]
            node.grid_x = gx
            node.grid_y = gy
            if "jp1_ty" not in node.metadata:
                node.node_type = map_jp1_ty(child_ty)
                node.metadata["jp1_ty"] = child_ty
                ty_desc = describe_jp1_ty(child_ty)
                if ty_desc:
                    node.metadata["ty_desc"] = ty_desc
        else:
            child_meta = {"jp1_ty": child_ty, "jp1_path": child_id, "declared_only_in_el": True}
            ty_desc = describe_jp1_ty(child_ty)
            if ty_desc:
                child_meta["ty_desc"] = ty_desc
            graph.add_node(
                JobNode(
                    id=child_id,
                    name=child_name,
                    node_type=map_jp1_ty(child_ty),
                    parent_id=parent_id,
                    grid_x=gx,
                    grid_y=gy,
                    metadata=child_meta,
                )
            )

    # Pass 2b: Resolve `ar=` edges
    for parent_id, src_name, dst_name, rel_kind in raw_ars:
        src_id = f"{parent_id}/{src_name}"
        dst_id = f"{parent_id}/{dst_name}"
        for missing_id, missing_name in ((src_id, src_name), (dst_id, dst_name)):
            if missing_id not in graph.nodes:
                graph.add_node(
                    JobNode(
                        id=missing_id,
                        name=missing_name,
                        node_type=NodeType.EXTERNAL,
                        parent_id=parent_id,
                        metadata={"unresolved_ar_ref": True},
                    )
                )
        dst_node = graph.nodes[dst_id]
        if dst_node.node_type == NodeType.RECOVERY:
            edge_type = EdgeType.RECOVERY
            label = "異常時" if rel_kind in {"con", "c"} else ""
        elif rel_kind in {"con", "c"}:
            edge_type = EdgeType.CONDITIONAL
            label = "条件"
        else:
            edge_type = EdgeType.NORMAL
            label = ""
        graph.add_edge(JobEdge(source_id=src_id, target_id=dst_id, edge_type=edge_type, label=label))

    # Pass 2c: Resolve `eun=` (wait condition) and `ncr=` (jobnet connector) cross-net links
    def resolve_target_path(ref_path: str) -> str:
        norm = ref_path if ref_path.startswith("/") else f"/{ref_path}"
        if norm in graph.nodes:
            return norm
        # Try suffix match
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

    for unit_id, target_ref, ref_kind in cross_refs:
        target_id = resolve_target_path(target_ref)
        if ref_kind == "eun":
            # unit waits for target_id -> target_id precedes unit_id
            graph.add_edge(
                JobEdge(
                    source_id=target_id,
                    target_id=unit_id,
                    edge_type=EdgeType.CROSS_NET,
                    label="待ち合わせ(eun)",
                )
            )
        else:
            # connector links unit_id -> target_id
            graph.add_edge(
                JobEdge(
                    source_id=unit_id,
                    target_id=target_id,
                    edge_type=EdgeType.CROSS_NET,
                    label="コネクタ(ncr)",
                )
            )

    return graph


def parse_jp1_file(path: str | Path, encoding: str = "auto") -> JobGraph:
    """Read and parse a JP1 `ajsprint -a` text file."""
    text = read_text_safe(path, encoding=encoding)
    return parse_jp1_ajsprint(text)
