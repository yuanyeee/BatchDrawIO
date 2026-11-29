"""Comprehensive tests for BatchDrawIO (JP1, A-AUTO, CP932, draw.io, Mermaid, Diff, 1200+ scale)."""

from __future__ import annotations

import csv
import json
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from batchdrawio.cli import generate_synthetic_demo, main as cli_main
from batchdrawio.diff import compare_graphs, write_diff_report
from batchdrawio.ir import EdgeType, JobGraph, NodeType
from batchdrawio.parsers import parse_aauto_csv, parse_jp1_ajsprint, parse_jp1_da, parse_jp1_file
from batchdrawio.renderers import render_drawio, render_jp1_da, render_ledger_csv, render_mermaid
from batchdrawio.xlsx_utils import read_xlsx_rows, write_xlsx_rows

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = REPO_ROOT / "samples"


class TestBatchDrawIOPipeline(unittest.TestCase):
    def test_jp1_sample_parse(self) -> None:
        graph = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")
        self.assertEqual(graph.source_system, "jp1")
        self.assertEqual(len(graph.get_groups()), 2)
        self.assertEqual(len(graph.get_nets()), 2)

        calc_node = graph.nodes["/GRP_SALES/NET_DAILY_SALES/CALC_SALES"]
        self.assertEqual(calc_node.node_type, NodeType.JOB)
        self.assertEqual(calc_node.grid_x, 400)
        self.assertEqual(calc_node.grid_y, 48)
        self.assertEqual(calc_node.metadata.get("host"), "SV_SALES01")

        rec_node = graph.nodes["/GRP_SALES/NET_DAILY_SALES/REC_NOTIFY"]
        self.assertEqual(rec_node.node_type, NodeType.RECOVERY)

        watch_node = graph.nodes["/GRP_SALES/NET_DAILY_SALES/WATCH_POS"]
        self.assertEqual(watch_node.node_type, NodeType.CONDITION)

        edge_types = {e.edge_type for e in graph.edges}
        self.assertIn(EdgeType.NORMAL, edge_types)
        self.assertIn(EdgeType.RECOVERY, edge_types)
        self.assertIn(EdgeType.CROSS_NET, edge_types)

        orphans = graph.detect_orphan_jobs()
        self.assertIn("/GRP_ACCT/NET_NIGHT_ACCT/ORPHAN_AUDIT", orphans)

    def test_aauto_sample_and_cp932_custom_mapping(self) -> None:
        graph = parse_aauto_csv(
            SAMPLES_DIR / "aauto_networks.csv",
            SAMPLES_DIR / "aauto_jobs.csv",
        )
        self.assertEqual(graph.source_system, "aauto")
        self.assertEqual(len(graph.get_nets()), 3)
        self.assertIn("NET_DAILY_SALES/REC_NOTIFY", graph.nodes)
        self.assertEqual(graph.nodes["NET_DAILY_SALES/REC_NOTIFY"].node_type, NodeType.RECOVERY)
        self.assertTrue(any(n.node_type == NodeType.EXTERNAL for n in graph.nodes.values()))
        self.assertIn("NET_NIGHT_ACCT/ORPHAN_AUDIT", graph.detect_orphan_jobs())

        # Explicit CP932 with half-width katakana and custom header mapping
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            net_csv = tmp_path / "nets_cp932.csv"
            job_csv = tmp_path / "jobs_cp932.csv"
            map_json = tmp_path / "custom_map.json"

            net_csv.write_text(
                "CUSTOM_NET,CUSTOM_NAME,CUSTOM_GRP,CUSTOM_TIME,CUSTOM_PREC,CUSTOM_CMT\n"
                "N1,ﾊﾝｶｸｶﾅ業務,G1,23:00,,ShiftJISテスト\n",
                encoding="cp932",
            )
            job_csv.write_text(
                "CUSTOM_NET,CUSTOM_JOB,CUSTOM_JNAME,CUSTOM_TYPE,CUSTOM_CMD,CUSTOM_HOST,CUSTOM_JPREC,CUSTOM_REC,CUSTOM_CMT\n"
                "N1,J1,ｼﾞｮﾌﾞ1,JOB,run1.bat,HOST1,,0,半角ｶﾅ①\n"
                "N1,J2,ｼﾞｮﾌﾞ2,JOB,run2.bat,HOST1,J1,0,後続\n",
                encoding="cp932",
            )
            map_json.write_text(
                json.dumps({
                    "networks": {
                        "network_id": ["CUSTOM_NET"],
                        "network_name": ["CUSTOM_NAME"],
                        "group": ["CUSTOM_GRP"],
                        "schedule": ["CUSTOM_TIME"],
                        "preceding_nets": ["CUSTOM_PREC"],
                        "comment": ["CUSTOM_CMT"],
                    },
                    "jobs": {
                        "network_id": ["CUSTOM_NET"],
                        "job_id": ["CUSTOM_JOB"],
                        "job_name": ["CUSTOM_JNAME"],
                        "job_type": ["CUSTOM_TYPE"],
                        "command": ["CUSTOM_CMD"],
                        "host": ["CUSTOM_HOST"],
                        "preceding_jobs": ["CUSTOM_JPREC"],
                        "recovery_flag": ["CUSTOM_REC"],
                        "comment": ["CUSTOM_CMT"],
                    },
                }),
                encoding="utf-8",
            )
            g_cp = parse_aauto_csv(net_csv, job_csv, mapping_path=map_json, encoding="auto")
            self.assertEqual(g_cp.nodes["N1"].name, "ﾊﾝｶｸｶﾅ業務")
            self.assertEqual(g_cp.nodes["N1/J1"].name, "ｼﾞｮﾌﾞ1")
            self.assertEqual(len(g_cp.edges), 1)

    def test_mermaid_render_and_chunking_and_hide_recovery(self) -> None:
        graph = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            files = render_mermaid(graph, out_dir, hide_recovery=True, max_nodes=80)
            self.assertTrue(files["index"].exists())
            self.assertTrue(files["l1"].exists())
            l2_sales = files["l2:/GRP_SALES/NET_DAILY_SALES"].read_text(encoding="utf-8")
            self.assertNotIn("REC_NOTIFY", l2_sales)
            self.assertIn("ジョブ詳細一覧", l2_sales)

            # Chunking > max_nodes
            ajs_lines = ["unit=G1,0000,jp1admin,; {", "ty=g;", "unit=BIG_NET,0000,jp1admin,; {", "ty=n;"]
            for i in range(1, 96):
                ajs_lines.append(f"el=J{i:03d},pj,+{i*10}+40;")
            for i in range(1, 96):
                ajs_lines.append(f"unit=J{i:03d},0000,jp1admin,; {{ ty=pj; }}")
            ajs_lines.extend(["}", "}"])
            big_graph = parse_jp1_ajsprint("\n".join(ajs_lines))
            big_files = render_mermaid(big_graph, out_dir / "big", max_nodes=40)
            big_md = big_files["l2:/G1/BIG_NET"].read_text(encoding="utf-8")
            self.assertIn("パート 1/3", big_md)
            self.assertIn("パート 3/3", big_md)

    def test_drawio_render_modes_valid_xml(self) -> None:
        graph = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1) single mode with page links
            single_files = render_drawio(graph, tmp_path / "s", split_by="single", hide_recovery=False)
            self.assertEqual(len(single_files), 1)
            root_single = ET.fromstring(single_files[0].read_text(encoding="utf-8"))
            diagrams = root_single.findall("diagram")
            self.assertEqual(len(diagrams), 3)  # L1 + 2 L2 pages
            l1_links = [
                el.attrib.get("link", "")
                for el in diagrams[0].findall(".//UserObject")
                if el.attrib.get("link", "").startswith("data:page/id,")
            ]
            self.assertEqual(len(l1_links), 2)

            # 2) group mode with hide_recovery=True
            grp_files = render_drawio(graph, tmp_path / "g", split_by="group", hide_recovery=True)
            self.assertEqual(len(grp_files), 3)  # L1 + 2 groups
            for p in grp_files:
                xml_root = ET.fromstring(p.read_text(encoding="utf-8"))
                self.assertEqual(xml_root.tag, "mxfile")
                labels = [u.attrib.get("label", "") for u in xml_root.findall(".//UserObject")]
                self.assertNotIn("REC_NOTIFY", labels)

            # 3) net mode
            net_files = render_drawio(graph, tmp_path / "n", split_by="net")
            self.assertEqual(len(net_files), 3)  # L1 + 2 nets
            for p in net_files:
                ET.fromstring(p.read_text(encoding="utf-8"))

    def test_ir_roundtrip_ledger_and_diff(self) -> None:
        g_old = parse_aauto_csv(SAMPLES_DIR / "aauto_networks.csv", SAMPLES_DIR / "aauto_jobs.csv")
        g_new = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # IR round-trip
            ir_text = g_old.to_json()
            restored = JobGraph.from_json(ir_text)
            self.assertEqual(len(restored.nodes), len(g_old.nodes))
            self.assertEqual(len(restored.edges), len(g_old.edges))

            # Ledger CSV
            ledger_path = render_ledger_csv(g_old, tmp_path / "ledger.csv")
            with ledger_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 10)
            orphan_rows = [r for r in rows if r["Orphan_Flag"] == "ORPHAN"]
            self.assertEqual(len(orphan_rows), 1)

            # Diff
            diff = compare_graphs(g_old, g_new)
            self.assertGreater(diff.matched_nodes, 0)
            self.assertTrue(any("NET_MONTH_RPT" in n for n in diff.removed_nodes))
            md_path, json_path = write_diff_report(diff, tmp_path / "diff")
            self.assertTrue(md_path.exists())
            self.assertTrue(json_path.exists())

    def test_scale_1200_jobs_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            demo_in = tmp_path / "input"
            net_csv, job_csv, jp1_ajs = generate_synthetic_demo(demo_in, nets=40, jobs_per_net=30)

            t0 = time.perf_counter()
            out_aauto = tmp_path / "out_aauto"
            rc1 = cli_main([
                "convert",
                "--source", "aauto",
                "--input", str(net_csv),
                "--jobs", str(job_csv),
                "--out", str(out_aauto),
                "--format", "both",
                "--split-by", "group",
                "--emit-ir",
                "--emit-ledger",
            ])
            self.assertEqual(rc1, 0)

            out_jp1 = tmp_path / "out_jp1"
            rc2 = cli_main([
                "convert",
                "--source", "jp1",
                "--input", str(jp1_ajs),
                "--out", str(out_jp1),
                "--format", "both",
                "--split-by", "group",
                "--emit-ir",
                "--emit-ledger",
            ])
            self.assertEqual(rc2, 0)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 15.0)

            ir_aauto = JobGraph.from_json((out_aauto / "ir.json").read_text(encoding="utf-8"))
            ir_jp1 = JobGraph.from_json((out_jp1 / "ir.json").read_text(encoding="utf-8"))
            self.assertEqual(ir_aauto.summary()["nodes_by_type"]["job"] + ir_aauto.summary()["nodes_by_type"]["condition"] + ir_aauto.summary()["nodes_by_type"]["recovery"], 1200)
            self.assertEqual(ir_jp1.summary()["nodes_by_type"]["job"] + ir_jp1.summary()["nodes_by_type"]["condition"] + ir_jp1.summary()["nodes_by_type"]["recovery"], 1200)

            # Verify all generated draw.io files are valid XML
            for draw_file in (out_jp1 / "drawio").rglob("*.drawio"):
                ET.fromstring(draw_file.read_text(encoding="utf-8"))

            self.assertTrue((out_jp1 / "mermaid" / "INDEX.md").exists())
            self.assertTrue((out_jp1 / "ledger.csv").exists())

    def test_xlsx_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_path = Path(tmp) / "test.xlsx"
            sample_rows = [
                ["区分", "ユニット名", "先行ユニット名", "位置"],
                ["一括", "JOB_A", "PRE1\nPRE2", "1"],
                ["一括", "JOB_B", "", "2"],
            ]
            write_xlsx_rows(xlsx_path, sample_rows, sheet_name="定義情報", header_rows=1)
            loaded = read_xlsx_rows(xlsx_path, sheet_name="定義情報")
            self.assertEqual(loaded, sample_rows)

    def test_jp1_da_excel_and_csv_parse(self) -> None:
        graph = parse_jp1_da(SAMPLES_DIR / "jp1_da_sample.xlsx")
        self.assertEqual(graph.source_system, "jp1-da")
        self.assertIn("/GRP_SALES/NET_DAILY_SALES/CALC_SALES", graph.nodes)
        # Deleted row must be excluded by default
        self.assertNotIn("/GRP_SALES/NET_DAILY_SALES/OLD_TEMP_JOB", graph.nodes)

        calc = graph.nodes["/GRP_SALES/NET_DAILY_SALES/CALC_SALES"]
        self.assertEqual(calc.grid_x, (3 - 1) * 160 + 80)
        self.assertEqual(calc.grid_y, (1 - 1) * 96 + 48)

        # Multi-line predecessors WATCH_POS and IMPORT_POS -> CALC_SALES
        calc_preds = {
            e.source_id for e in graph.edges if e.target_id == "/GRP_SALES/NET_DAILY_SALES/CALC_SALES"
        }
        self.assertEqual(
            calc_preds,
            {
                "/GRP_SALES/NET_DAILY_SALES/WATCH_POS",
                "/GRP_SALES/NET_DAILY_SALES/IMPORT_POS",
            },
        )
        # Cross-net connector & wait edges
        cross_edges = [e for e in graph.edges if e.edge_type == EdgeType.CROSS_NET]
        self.assertEqual(len(cross_edges), 2)

        # CSV export then re-parse as DA CSV
        with tempfile.TemporaryDirectory() as tmp:
            _, csv_path = render_jp1_da(graph, tmp)
            re_parsed = parse_jp1_da(csv_path)
            self.assertEqual(len(re_parsed.nodes), len(graph.nodes))

    def test_aauto_to_jp1_da_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_aauto = tmp_path / "aauto"
            rc1 = cli_main([
                "convert",
                "--source", "aauto",
                "--input", str(SAMPLES_DIR / "aauto_networks.csv"),
                "--jobs", str(SAMPLES_DIR / "aauto_jobs.csv"),
                "--out", str(out_aauto),
                "--format", "drawio",
                "--emit-da",
            ])
            self.assertEqual(rc1, 0)
            da_xlsx = out_aauto / "jp1_da" / "da_definitions.xlsx"
            self.assertTrue(da_xlsx.exists())

            out_da = tmp_path / "from_da"
            rc2 = cli_main([
                "convert",
                "--source", "jp1-da",
                "--input", str(da_xlsx),
                "--out", str(out_da),
                "--format", "both",
                "--split-by", "single",
                "--emit-ir",
            ])
            self.assertEqual(rc2, 0)
            self.assertTrue((out_da / "mermaid" / "INDEX.md").exists())
            all_draw = out_da / "drawio" / "all_in_one.drawio"
            self.assertTrue(all_draw.exists())
            ET.fromstring(all_draw.read_text(encoding="utf-8"))

    def test_jp1_password_protected_xlsx_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_enc = Path(tmp) / "locked.xlsx"
            fake_enc.write_bytes(
                b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
                + b"\x00" * 512
                + "EncryptedPackage".encode("utf-16le")
            )
            with self.assertRaises(ValueError) as ctx:
                read_xlsx_rows(fake_enc)
            self.assertIn("パスワード保護", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
