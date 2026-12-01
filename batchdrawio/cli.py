"""Command-line interface for BatchDrawIO."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Optional

from batchdrawio.diff import build_diff_overlay, compare_graphs, load_id_map, write_diff_report
from batchdrawio.encoding_utils import read_text_safe
from batchdrawio.ir import JobGraph
from batchdrawio.parsers import parse_aauto_csv, parse_jp1_da, parse_jp1_file
from batchdrawio.renderers import render_drawio, render_jp1_da, render_ledger_csv, render_mermaid


def _cmd_convert(args: argparse.Namespace) -> int:
    if args.source == "jp1":
        graph = parse_jp1_file(args.input, encoding=args.encoding)
    elif args.source == "jp1-da":
        graph = parse_jp1_da(
            args.input,
            sheet_name=args.sheet,
            mapping_path=args.mapping,
            encoding=args.encoding,
        )
    elif args.source == "aauto":
        graph = parse_aauto_csv(
            networks_csv=args.input,
            jobs_csv=args.jobs,
            mapping_path=args.mapping,
            encoding=args.encoding,
            include_old_master=not getattr(args, "exclude_old_master", False),
        )
    else:
        print(f"Unsupported source: {args.source}", file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.format in {"drawio", "both"}:
        drawio_files = render_drawio(
            graph,
            out_dir=out_dir,
            split_by=args.split_by,
            hide_recovery=args.hide_recovery,
        )
        print(f"[draw.io] {len(drawio_files)} file(s) generated under {out_dir / 'drawio'}")

    if args.format in {"mermaid", "both"}:
        mmd_files = render_mermaid(
            graph,
            out_dir=out_dir,
            hide_recovery=args.hide_recovery,
            max_nodes=args.max_nodes,
        )
        print(f"[Mermaid] {len(mmd_files)} file(s) generated under {out_dir / 'mermaid'}")

    if args.emit_ir:
        ir_path = out_dir / "ir.json"
        ir_path.write_text(graph.to_json(indent=2), encoding="utf-8")
        print(f"[IR] {ir_path}")

    if args.emit_ledger:
        ledger_path = render_ledger_csv(graph, out_dir / "ledger.csv")
        print(f"[Ledger CSV] {ledger_path}")

    if args.emit_da:
        da_xlsx, da_csv = render_jp1_da(graph, out_dir=out_dir)
        print(f"[JP1 DA] {da_xlsx} / {da_csv}")

    summary = graph.summary()
    print(
        f"[Summary] source={summary['source_system']} nodes={summary['total_nodes']} "
        f"edges={summary['total_edges']} orphans={summary['orphan_job_count']}"
    )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    old_graph = JobGraph.from_json(read_text_safe(args.old, encoding="utf-8"))
    new_graph = JobGraph.from_json(read_text_safe(args.new, encoding="utf-8"))
    id_map = load_id_map(args.id_map)
    result = compare_graphs(old_graph, new_graph, id_map=id_map, mode=args.mode)
    md_path, json_path = write_diff_report(result, args.out)
    print(f"[Diff] mode={result.mode} {md_path} / {json_path}")
    if result.mode == "same":
        # Same-system generations: one nested page colored by added / removed / changed / moved.
        overlay = build_diff_overlay(old_graph, new_graph, result)
        diagram = render_drawio(overlay, args.out, split_by="nested")[0]
        diff_page = Path(args.out) / "diff_overview.drawio"
        diagram.replace(diff_page)
        diagram.parent.rmdir()
        print(f"[Diff] {diff_page}")
        print(f"[Diff Summary] changed_nodes={len(result.changed_nodes)} moved_nodes={len(result.moved_nodes)}")
    print(
        f"[Diff Summary] matched_nodes={result.matched_nodes} added_nodes={len(result.added_nodes)} "
        f"removed_nodes={len(result.removed_nodes)} matched_edges={result.matched_edges} "
        f"added_edges={len(result.added_edges)} removed_edges={len(result.removed_edges)}"
    )
    return 0


def generate_synthetic_demo(
    out_dir: str | Path,
    nets: int = 40,
    jobs_per_net: int = 30,
) -> tuple[Path, Path, Path]:
    """Generate synthetic A-AUTO CSVs and JP1 ajsprint file for scale testing."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    net_csv = dest / "demo_networks.csv"
    job_csv = dest / "demo_jobs.csv"
    jp1_ajs = dest / "demo_jp1.ajs"

    groups = ["GRP_SALES", "GRP_ACCT", "GRP_INV", "GRP_RPT"]

    with net_csv.open("w", encoding="cp932", errors="replace", newline="") as fn, \
         job_csv.open("w", encoding="cp932", errors="replace", newline="") as fj:
        nw = csv.writer(fn)
        jw = csv.writer(fj)
        nw.writerow(["ネットワークID", "ネットワーク名称", "業務グループ", "起動時刻", "先行ネットワーク", "備考"])
        jw.writerow(["ネットワークID", "ジョブID", "ジョブ名", "種別", "実行コマンド", "実行ホスト", "先行ジョブ", "リカバリフラグ", "備考"])

        for n_idx in range(1, nets + 1):
            grp = groups[(n_idx - 1) % len(groups)]
            net_id = f"NET{n_idx:03d}"
            prec_net = f"NET{n_idx - 1:03d}" if n_idx > 1 and n_idx % 4 != 1 else ""
            nw.writerow([net_id, f"業務ネット_{n_idx:03d}", grp, "22:00", prec_net, f"自動生成テストネット {n_idx}"])

            for j_idx in range(1, jobs_per_net + 1):
                job_id = f"JOB{j_idx:03d}"
                is_rec = j_idx == jobs_per_net
                is_cond = j_idx == 1
                jtype = "RECOVERY" if is_rec else ("FILE" if is_cond else "JOB")
                rec_flag = "1" if is_rec else "0"
                if j_idx == 1:
                    prec_job = ""
                elif is_rec:
                    prec_job = f"JOB{j_idx - 1:03d}"
                elif j_idx % 5 == 0 and j_idx > 5:
                    prec_job = f"JOB{j_idx - 1:03d};JOB{j_idx - 4:03d}"
                else:
                    prec_job = f"JOB{j_idx - 1:03d}"
                jw.writerow([
                    net_id,
                    job_id,
                    f"処理_{n_idx:03d}_{j_idx:03d}",
                    jtype,
                    f"C:\\batch\\{net_id}_{job_id}.bat",
                    f"HOST0{(n_idx % 4) + 1}",
                    prec_job,
                    rec_flag,
                    f"コメント {net_id}/{job_id}",
                ])

    ajs_lines: list[str] = []
    for g_idx, grp in enumerate(groups):
        ajs_lines.append(f"unit={grp},0000,jp1admin,;")
        ajs_lines.append("{")
        ajs_lines.append("    ty=g;")
        ajs_lines.append(f'    cm="業務グループ {grp}";')
        for n_idx in range(1, nets + 1):
            if groups[(n_idx - 1) % len(groups)] != grp:
                continue
            net_id = f"NET{n_idx:03d}"
            ajs_lines.append(f"    unit={net_id},0000,jp1admin,;")
            ajs_lines.append("    {")
            ajs_lines.append("        ty=n;")
            ajs_lines.append(f'        cm="業務ネット_{n_idx:03d}";')
            ajs_lines.append("        st=1,22:00;")
            if n_idx > 1 and n_idx % 4 != 1:
                prev_grp = groups[(n_idx - 2) % len(groups)]
                ajs_lines.append(f"        eun=/{prev_grp}/NET{n_idx - 1:03d};")
            for j_idx in range(1, jobs_per_net + 1):
                job_id = f"JOB{j_idx:03d}"
                ty_code = "rp" if j_idx == jobs_per_net else ("flwj" if j_idx == 1 else "pj")
                gx = 80 + ((j_idx - 1) % 8) * 160
                gy = 48 + ((j_idx - 1) // 8) * 96
                ajs_lines.append(f"        el={job_id},{ty_code},+{gx}+{gy};")
            for j_idx in range(2, jobs_per_net + 1):
                cur_j = f"JOB{j_idx:03d}"
                prev_j = f"JOB{j_idx - 1:03d}"
                kind = "con" if j_idx == jobs_per_net else "seq"
                ajs_lines.append(f"        ar=(f={prev_j},t={cur_j},{kind});")
            for j_idx in range(1, jobs_per_net + 1):
                job_id = f"JOB{j_idx:03d}"
                ty_code = "rp" if j_idx == jobs_per_net else ("flwj" if j_idx == 1 else "pj")
                ajs_lines.append(f"        unit={job_id},0000,jp1admin,;")
                ajs_lines.append("        {")
                ajs_lines.append(f"            ty={ty_code};")
                ajs_lines.append(f'            te="C:\\\\batch\\\\{net_id}_{job_id}.bat";')
                ajs_lines.append("        }")
            ajs_lines.append("    }")
        ajs_lines.append("}")

    jp1_ajs.write_text("\n".join(ajs_lines) + "\n", encoding="cp932", errors="replace")
    return net_csv, job_csv, jp1_ajs


def _cmd_gen_demo(args: argparse.Namespace) -> int:
    net_csv, job_csv, jp1_ajs = generate_synthetic_demo(
        out_dir=args.out,
        nets=args.nets,
        jobs_per_net=args.jobs_per_net,
    )
    total = args.nets * args.jobs_per_net
    print(f"[Demo Generated] {args.nets} nets x {args.jobs_per_net} jobs = {total} jobs")
    print(f"  - A-AUTO Networks CSV: {net_csv}")
    print(f"  - A-AUTO Jobs CSV    : {job_csv}")
    print(f"  - JP1 ajsprint       : {jp1_ajs}")
    return 0


def _cmd_gui(args: argparse.Namespace) -> int:
    from batchdrawio.gui.server import run_gui_server

    return run_gui_server(port=args.port, open_browser=not args.no_browser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="batchdrawio",
        description="BatchDrawIO: A-AUTO / JP1 ジョブ定義解析・可視化・Diffツール（依存ゼロ）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_conv = sub.add_parser("convert", help="A-AUTO/JP1定義から図・台帳・IR・DA用Excelを生成")
    p_conv.add_argument("--source", choices=["jp1", "jp1-da", "aauto"], required=True, help="入力形式")
    p_conv.add_argument("--input", required=True, help="入力ファイルパス")
    p_conv.add_argument("--jobs", default=None, help="A-AUTOジョブマスターCSVパス（分離時）")
    p_conv.add_argument("--sheet", default=None, help="JP1 DA Excelシート名（省略時は先頭シート）")
    p_conv.add_argument("--mapping", default=None, help="カラムマッピングJSONパス")
    p_conv.add_argument("--out", required=True, help="出力ディレクトリ")
    p_conv.add_argument("--format", choices=["drawio", "mermaid", "both"], default="both", help="出力形式")
    p_conv.add_argument("--split-by", choices=["nested", "single", "group", "net"], default="nested", help="draw.io出力形式（既定 nested=全階層を1枚の入れ子図に）")
    p_conv.add_argument("--hide-recovery", action="store_true", help="リカバリージョブ・異常エッジを非表示")
    p_conv.add_argument("--exclude-old-master", action="store_true", help="A-AUTOの旧マスタ=(*)行を除外する")
    p_conv.add_argument("--max-nodes", type=int, default=500, help="Mermaid L2図の1ブロック最大ノード数")
    p_conv.add_argument("--encoding", default="auto", help="入力文字コード (auto/cp932/utf-8)")
    p_conv.add_argument("--emit-ir", action="store_true", help="ir.jsonを出力")
    p_conv.add_argument("--emit-ledger", action="store_true", help="Google Sheets/Excel用ledger.csvを出力")
    p_conv.add_argument("--emit-da", action="store_true", help="JP1/AJS3-DA用Excel/CSVを出力")
    p_conv.set_defaults(func=_cmd_convert)

    p_diff = sub.add_parser("diff", help="2つのir.json間のトポロジー差分を検証")
    p_diff.add_argument("--old", required=True, help="旧環境 ir.json")
    p_diff.add_argument("--new", required=True, help="新環境 ir.json")
    p_diff.add_argument("--id-map", default=None, help="old_id,new_id 対照CSV")
    p_diff.add_argument(
        "--mode", choices=["auto", "same", "cross"], default="auto",
        help="比較方式（auto: 同じシステム同士なら same=世代比較、異なれば cross=移行比較）",
    )
    p_diff.add_argument("--out", required=True, help="差分レポート出力ディレクトリ")
    p_diff.set_defaults(func=_cmd_diff)

    p_demo = sub.add_parser("gen-demo", help="検証・ベンチマーク用の大規模サンプルデータを生成")
    p_demo.add_argument("--out", required=True, help="出力ディレクトリ")
    p_demo.add_argument("--nets", type=int, default=40, help="生成するネットワーク/ジョブネット数")
    p_demo.add_argument("--jobs-per-net", type=int, default=30, help="1ネットあたりのジョブ数")
    p_demo.set_defaults(func=_cmd_gen_demo)

    p_gui = sub.add_parser("gui", help="ローカルWeb UI（ブラウザGUI）を起動")
    p_gui.add_argument("--port", type=int, default=8765, help="待受ポート番号（使用中時は自動割当）")
    p_gui.add_argument("--no-browser", action="store_true", help="起動時にブラウザを自動で開かない")
    p_gui.set_defaults(func=_cmd_gui)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
