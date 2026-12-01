"""Comprehensive tests for BatchDrawIO (JP1, A-AUTO, CP932, draw.io, Mermaid, Diff, 1200+ scale)."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from batchdrawio.cli import generate_synthetic_demo, main as cli_main
from batchdrawio.diff import compare_graphs, write_diff_report
from batchdrawio.ir import EdgeType, JobEdge, JobGraph, JobNode, NodeType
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
            # 0) default split_by is nested (one page, whole hierarchy)
            default_files = render_drawio(graph, tmp_path / "default")
            self.assertEqual(len(default_files), 1)
            self.assertEqual(default_files[0].name, "nested_overview.drawio")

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

    def test_drawio_nested_single_page_hierarchy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            generate_synthetic_demo(tmp_path / "demo", nets=6, jobs_per_net=30)  # long chains -> snake wrap
            graphs = {
                "jp1": parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs"),
                "aauto": parse_aauto_csv(SAMPLES_DIR / "aauto_networks.csv", SAMPLES_DIR / "aauto_jobs.csv"),
                "big": parse_aauto_csv(tmp_path / "demo" / "demo_networks.csv", tmp_path / "demo" / "demo_jobs.csv"),
            }
            for name, graph in graphs.items():
                with self.subTest(name):
                    files = render_drawio(graph, tmp_path / name, split_by="nested")
                    self.assertEqual([f.name for f in files], ["nested_overview.drawio"])
                    diagrams = ET.fromstring(files[0].read_text(encoding="utf-8")).findall("diagram")
                    self.assertEqual(len(diagrams), 1)

                    cells = {}
                    for obj in diagrams[0].iter("UserObject"):
                        c = obj.find("mxCell")
                        g = c.find("mxGeometry")
                        cells[obj.get("id")] = (
                            c.get("parent"),
                            *(int(g.get(k)) for k in ("x", "y", "width", "height")),
                        )
                    self.assertEqual(len(cells), len(graph.nodes))
                    edge_count = sum(1 for c in diagrams[0].iter("mxCell") if c.get("edge") == "1")
                    self.assertEqual(edge_count, len(graph.edges))

                    # Every job is drawn inside its net's container cell
                    by_node = {nid: f"nest_{hashlib.md5(nid.encode('utf-8')).hexdigest()[:12]}" for nid in graph.nodes}
                    for n in graph.nodes.values():
                        if n.parent_id:
                            self.assertEqual(cells[by_node[n.id]][0], by_node[n.parent_id], n.id)

                    # Children fit inside their parent; siblings never overlap
                    siblings: dict[str, list] = {}
                    for cid, (parent, x, y, w, h) in cells.items():
                        siblings.setdefault(parent, []).append((x, y, w, h))
                        if parent in cells:
                            pw, ph = cells[parent][3], cells[parent][4]
                            self.assertTrue(x >= 0 and y >= 0 and x + w <= pw and y + h <= ph, cid)
                    for boxes in siblings.values():
                        for i, a in enumerate(boxes):
                            for b in boxes[i + 1:]:
                                overlap = a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]
                                self.assertFalse(overlap, (a, b))

            # hide_recovery drops recovery jobs and their edges
            hidden = render_drawio(graphs["jp1"], tmp_path / "hid", split_by="nested", hide_recovery=True)[0]
            self.assertNotIn("REC_NOTIFY", hidden.read_text(encoding="utf-8"))

    def test_mermaid_nested_per_group(self) -> None:
        graph = parse_aauto_csv(SAMPLES_DIR / "aauto_networks.csv", SAMPLES_DIR / "aauto_jobs.csv")
        with tempfile.TemporaryDirectory() as tmp:
            files = render_mermaid(graph, Path(tmp), hide_recovery=True)
            nested = {k: v for k, v in files.items() if k.startswith("nested:")}
            self.assertEqual(len(nested), len(graph.get_groups()))
            for path in nested.values():
                md = path.read_text(encoding="utf-8")
                self.assertIn("```mermaid", md)
                self.assertEqual(md.count("subgraph"), md.count("    end"))
                self.assertNotIn("REC_NOTIFY", md)
            self.assertIn("nested/", files["index"].read_text(encoding="utf-8"))

        # A net inside a group becomes a subgraph nested in the group's subgraph
        from batchdrawio.renderers.mermaid import render_nested_mermaid, safe_mermaid_id

        code = render_nested_mermaid(graph)
        grp_line = next(i for i, l in enumerate(code.splitlines()) if "subgraph" in l and "販売管理" in l)
        net_line = code.splitlines()[grp_line + 1]
        self.assertIn(f"subgraph {safe_mermaid_id('NET_DAILY_SALES')}", net_line)

        # Oversized diagrams carry a warning instead of silently failing to render
        with tempfile.TemporaryDirectory() as tmp:
            generate_synthetic_demo(tmp, nets=40, jobs_per_net=30)
            big = parse_aauto_csv(Path(tmp) / "demo_networks.csv", Path(tmp) / "demo_jobs.csv")
        self.assertTrue(render_nested_mermaid(big).startswith("%% 注意"))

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

    def test_same_system_generation_diff(self) -> None:
        from batchdrawio.diff import build_diff_overlay
        from tests.diff_fixtures import aauto_generations

        old, new = aauto_generations()
        d = compare_graphs(old, new)
        self.assertEqual(d.mode, "same")
        self.assertEqual(d.added_nodes, ["NET_MONTH_RPT/ARCHIVE"])
        self.assertEqual(d.removed_nodes, ["NET_DAILY_SALES/REC_NOTIFY"])
        self.assertEqual(
            [(c["id"], c["changes"]) for c in d.changed_nodes],
            [("NET_DAILY_SALES/CALC_SALES", {"command": {"old": old.nodes["NET_DAILY_SALES/CALC_SALES"].metadata.get("command", ""), "new": "calc_sales_v2.sh"}})],
        )
        self.assertEqual(
            [(m["old_id"], m["new_id"], m["old_parent"], m["new_parent"]) for m in d.moved_nodes],
            [("NET_MONTH_RPT/SEND_MAIL", "NET_NIGHT_ACCT/SEND_MAIL", "NET_MONTH_RPT", "NET_NIGHT_ACCT")],
        )
        # The moved job's own edge is renamed, not reported as removed + added
        self.assertEqual(d.added_edges, [("NET_MONTH_RPT/GEN_PDF", "NET_MONTH_RPT/ARCHIVE", "normal")])
        self.assertEqual([e[1] for e in d.removed_edges], ["NET_DAILY_SALES/REC_NOTIFY"])
        # Cross-system comparison keeps its old behaviour unless forced
        self.assertEqual(compare_graphs(old, new, mode="cross").mode, "cross")

        overlay = build_diff_overlay(old, new, d)
        status = {nid: n.metadata["diff_status"] for nid, n in overlay.nodes.items()}
        self.assertEqual(status["NET_MONTH_RPT/ARCHIVE"], "added")
        self.assertEqual(status["NET_DAILY_SALES/REC_NOTIFY"], "removed")
        self.assertEqual(status["NET_DAILY_SALES/CALC_SALES"], "changed")
        self.assertEqual(status["NET_NIGHT_ACCT/SEND_MAIL"], "moved")
        self.assertEqual(status["NET_DAILY_SALES/IMPORT_POS"], "same")
        edge_status = {(e.source_id, e.target_id): e.metadata["diff_status"] for e in overlay.edges}
        self.assertEqual(edge_status[("NET_DAILY_SALES/CALC_SALES", "NET_DAILY_SALES/REC_NOTIFY")], "removed")
        self.assertEqual(edge_status[("NET_MONTH_RPT/GEN_PDF", "NET_MONTH_RPT/ARCHIVE")], "added")
        self.assertNotIn("metadata", new.edges[0].to_dict())  # ir.json stays unchanged for normal graphs

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "old.json").write_text(old.to_json(), encoding="utf-8")
            (tmp_path / "new.json").write_text(new.to_json(), encoding="utf-8")
            rc = cli_main(["diff", "--old", str(tmp_path / "old.json"), "--new", str(tmp_path / "new.json"), "--out", str(tmp_path / "d")])
            self.assertEqual(rc, 0)
            md = (tmp_path / "d" / "diff_report.md").read_text(encoding="utf-8")
            self.assertIn("変更ノード数（属性変更）**: 1", md)
            self.assertIn("calc_sales_v2.sh", md)
            rows = (tmp_path / "d" / "diff_changes.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(rows[0], "種別,ID,項目,変更前,変更後")
            self.assertTrue(any(r.startswith("移動,NET_NIGHT_ACCT/SEND_MAIL,所属,NET_MONTH_RPT") for r in rows))
            page = (tmp_path / "d" / "diff_overview.drawio").read_text(encoding="utf-8")
            self.assertIn("strokeColor=#c0392b", page)  # removed unit / edge drawn in red
            self.assertIn("strokeColor=#1e8449", page)  # added unit / edge drawn in green
            self.assertFalse((tmp_path / "d" / "drawio").exists())

    def test_jp1_generation_diff_attributes_groups_and_edge_labels(self) -> None:
        from batchdrawio.diff import build_diff_overlay
        from batchdrawio.renderers.drawio import _build_nested_diagram

        old = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")
        new = JobGraph.from_json(old.to_json())  # deep copy
        net = "/GRP_ACCT/NET_NIGHT_ACCT"
        new.nodes[net].metadata["jp1_attrs"][0]["value"] = "/GRP_SALES/OTHER"
        new.nodes["/GRP_SALES/NET_DAILY_SALES/CALC_SALES"].metadata["host"] = "SV_NEW"
        new.nodes["/GRP_SALES/NET_DAILY_SALES/CALC_SALES"].grid_x = 999  # layout only: not a change
        new.add_node(JobNode("/GRP_NEW", "GRP_NEW", NodeType.GROUP))
        for e in new.edges:
            if e.label == "待ち合わせ(eun)":
                e.label = "待ち合わせ(eun) 変更"

        d = compare_graphs(old, new)
        changes = {c["id"]: c["changes"] for c in d.changed_nodes}
        # One JP1 attribute is reported on its own, not the whole attribute list as JSON
        self.assertEqual(
            changes[net],
            {"jp1_attrs.待ち合わせ対象ユニット (eun)": {"old": "/GRP_SALES/NET_DAILY_SALES", "new": "/GRP_SALES/OTHER"}},
        )
        self.assertEqual(changes["/GRP_SALES/NET_DAILY_SALES/CALC_SALES"], {"host": {"old": "SV_SALES01", "new": "SV_NEW"}})
        self.assertEqual(d.added_nodes, ["/GRP_NEW"])  # groups are compared in a generation diff
        self.assertEqual(
            [(c["source"], c["old_label"], c["new_label"]) for c in d.changed_edges],
            [("/GRP_SALES/NET_DAILY_SALES", "待ち合わせ(eun)", "待ち合わせ(eun) 変更")],
        )
        self.assertEqual(d.added_edges, [])  # a relabeled edge is not "removed + added"

        overlay = build_diff_overlay(old, new, d)
        page = ET.tostring(_build_nested_diagram(overlay, hide_recovery=False), encoding="unicode")
        self.assertIn("変更: host", page)  # changed field names are written on the box
        self.assertIn("strokeColor=#d35400", page)  # relabeled edge / changed unit in orange

    def test_jp1_da_generation_diff_counts_promoted_columns_once(self) -> None:
        old = parse_jp1_da(SAMPLES_DIR / "jp1_da_sample.xlsx")
        new = JobGraph.from_json(old.to_json())
        nid = next(i for i, n in new.nodes.items() if n.metadata.get("host"))
        meta = new.nodes[nid].metadata
        meta["host"] = "AGENT_NEW"
        for f in meta["da_fields"]:
            if f.get("field") == "host":  # the same Excel cell, as a re-read workbook would give
                f["value"] = "AGENT_NEW"
        meta["command"] = "run.sh | tee log\nnext"
        meta["da_pos_x"] = 9999  # box moved in DA: layout only
        d = compare_graphs(old, new)
        self.assertEqual(d.mode, "same")
        changed = {c["id"]: set(c["changes"]) for c in d.changed_nodes}
        self.assertEqual(changed, {nid: {"host", "command"}})

        # JP1 ajsprint and JP1-DA are the same family: auto picks a generation diff
        self.assertEqual(compare_graphs(parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs"), old).mode, "same")

        with tempfile.TemporaryDirectory() as tmp:
            md_path, _ = write_diff_report(d, tmp)
            row = next(l for l in md_path.read_text(encoding="utf-8").splitlines() if "| command |" in l)
            self.assertIn("run.sh \\| tee log<br>next", row)  # pipe and newline cannot break the table
            self.assertEqual(row.count(" | "), 3)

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

    def _assert_drawio_no_box_edge_overlap(self, xml_path: Path) -> None:
        root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
        for diag in root.findall("diagram"):
            gm_root = diag.find("./mxGraphModel/root")
            self.assertIsNotNone(gm_root)
            boxes: dict[str, tuple[int, int, int, int, str]] = {}
            parents: dict[str, str] = {}
            styles: dict[str, str] = {}
            for uo in gm_root.findall("UserObject"):
                cid = uo.attrib["id"]
                cell = uo.find("mxCell")
                geom = cell.find("mxGeometry")
                parents[cid] = cell.attrib.get("parent", "1")
                styles[cid] = cell.attrib.get("style", "")
                boxes[cid] = (
                    int(float(geom.attrib["x"])),
                    int(float(geom.attrib["y"])),
                    int(float(geom.attrib["width"])),
                    int(float(geom.attrib["height"])),
                    uo.attrib.get("label", ""),
                )

            def abs_rect(cid: str) -> tuple[int, int, int, int]:
                x, y, w, h, _ = boxes[cid]
                pid = parents.get(cid, "1")
                if pid != "1" and pid in boxes:
                    px, py, _, _, _ = boxes[pid]
                    return (x + px, y + py, w, h)
                return (x, y, w, h)

            header_rects: dict[str, tuple[int, int, int, int]] = {}
            node_rects: dict[str, tuple[int, int, int, int]] = {}
            container_rects: dict[str, tuple[int, int, int, int]] = {}
            for cid in boxes:
                ar = abs_rect(cid)
                st = styles[cid]
                if st.startswith("swimlane;"):
                    m_sz = re.search(r"startSize=(\d+)", st)
                    hs = int(m_sz.group(1)) if m_sz else 30
                    header_rects[cid] = (ar[0], ar[1], ar[2], hs)
                    container_rects[cid] = ar
                else:
                    node_rects[cid] = ar

            def seg_hits(x1: float, y1: float, x2: float, y2: float, rect: tuple[int, int, int, int], pad: float = 2.0) -> bool:
                rx, ry, rw, rh = rect
                left, right, top, bottom = rx - pad, rx + rw + pad, ry - pad, ry + rh + pad
                if x1 == x2:
                    if left < x1 < right:
                        lo, hi = min(y1, y2), max(y1, y2)
                        return hi > top and lo < bottom
                    return False
                if y1 == y2:
                    if top < y1 < bottom:
                        lo, hi = min(x1, x2), max(x1, x2)
                        return hi > left and lo < right
                    return False
                return False

            for cell in gm_root.findall("mxCell"):
                if cell.attrib.get("edge") != "1":
                    continue
                src = cell.attrib["source"]
                tgt = cell.attrib["target"]
                st = cell.attrib.get("style", "")
                ex = float(re.search(r"exitX=([0-9.]+)", st).group(1))
                ey = float(re.search(r"exitY=([0-9.]+)", st).group(1))
                enx = float(re.search(r"entryX=([0-9.]+)", st).group(1))
                eny = float(re.search(r"entryY=([0-9.]+)", st).group(1))

                # Net-level dependencies attach to the net's container frame.
                sr = node_rects.get(src) or container_rects[src]
                tr = node_rects.get(tgt) or container_rects[tgt]
                p0 = (round(sr[0] + sr[2] * ex), round(sr[1] + sr[3] * ey))
                pn = (round(tr[0] + tr[2] * enx), round(tr[1] + tr[3] * eny))
                pts = [p0]
                arr = cell.find("./mxGeometry/Array")
                if arr is not None:
                    for mp in arr.findall("mxPoint"):
                        pts.append((int(float(mp.attrib["x"])), int(float(mp.attrib["y"]))))
                pts.append(pn)

                ends = {src, tgt}
                # Boxes inside a container endpoint are behind the edge's end, not in its way.
                inside = {cid for cid in node_rects if parents.get(cid) in ends}
                obstacles = [r for nid, r in node_rects.items() if nid not in ends | inside] + [
                    r for cid, r in header_rects.items() if cid not in ends
                ]
                for i in range(len(pts) - 1):
                    x1, y1 = pts[i]
                    x2, y2 = pts[i + 1]
                    self.assertTrue(x1 == x2 or y1 == y2, f"Non-orthogonal segment in {diag.attrib['name']}: {pts}")
                    for obs in obstacles:
                        self.assertFalse(
                            seg_hits(x1, y1, x2, y2, obs, pad=2.0),
                            f"Edge {src}->{tgt} in {diag.attrib['name']} overlaps box {obs}: {pts}",
                        )
                    if 0 < i < len(pts) - 2:
                        self.assertFalse(seg_hits(x1, y1, x2, y2, sr, pad=1.0), f"Self-overlap src {src}: {pts}")
                        self.assertFalse(seg_hits(x1, y1, x2, y2, tr, pad=1.0), f"Self-overlap tgt {tgt}: {pts}")

    def test_drawio_edges_never_overlap_boxes_and_comment_labels(self) -> None:
        g = JobGraph(source_system="test")
        g.add_node(JobNode(id="G1", name="G1", node_type=NodeType.GROUP, metadata={"comment": "会計グループ"}))
        g.add_node(JobNode(id="N0", name="NET0", node_type=NodeType.NET, parent_id="G1", metadata={"comment": "上流ネット"}))
        g.add_node(JobNode(id="N1", name="NET1", node_type=NodeType.NET, parent_id="G1", metadata={"comment": "受注集計ネット"}))
        g.add_node(JobNode(id="N2", name="NET2", node_type=NodeType.NET, parent_id="G1", metadata={"comment": "後続ネット"}))
        g.add_node(JobNode(id="N0/J0", name="PRE_JOB", node_type=NodeType.JOB, parent_id="N0", metadata={"comment": "先行ジョブ"}))
        g.add_node(JobNode(id="N1/J1", name="JOB_A", node_type=NodeType.JOB, parent_id="N1", metadata={"comment": "データ取込"}))
        g.add_node(JobNode(id="N1/J2", name="JOB_B", node_type=NodeType.JOB, parent_id="N1", metadata={"comment": "中間チェック"}))
        g.add_node(JobNode(id="N1/J3", name="JOB_C", node_type=NodeType.JOB, parent_id="N1", metadata={"comment": "帳票確定"}))
        g.add_node(JobNode(id="N1/J4", name="JOB_D", node_type=NodeType.JOB, parent_id="N1", metadata={"comment": "分岐処理"}))
        g.add_node(JobNode(id="N2/J5", name="POST_JOB", node_type=NodeType.JOB, parent_id="N2", metadata={"comment": "配信"}))

        g.add_edge(JobEdge(source_id="N0/J0", target_id="N1/J1", edge_type=EdgeType.CROSS_NET))
        g.add_edge(JobEdge(source_id="N1/J1", target_id="N1/J2"))
        g.add_edge(JobEdge(source_id="N1/J2", target_id="N1/J3"))
        # Skip edge + backward edge + vertical branch
        g.add_edge(JobEdge(source_id="N1/J1", target_id="N1/J3"))
        g.add_edge(JobEdge(source_id="N1/J3", target_id="N1/J1", edge_type=EdgeType.CONDITIONAL))
        g.add_edge(JobEdge(source_id="N1/J1", target_id="N1/J4"))
        g.add_edge(JobEdge(source_id="N1/J4", target_id="N1/J3"))
        g.add_edge(JobEdge(source_id="N1/J3", target_id="N2/J5", edge_type=EdgeType.CROSS_NET))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            files = render_drawio(g, tmp_path / "synth", split_by="single")
            self.assertEqual(len(files), 1)
            xml_text = files[0].read_text(encoding="utf-8")
            self.assertIn("受注集計ネット", xml_text)
            self.assertIn("(データ取込)", xml_text)
            self.assertIn("(受注集計ネット)", xml_text)
            self.assertIn("&lt;br/&gt;", xml_text)
            self._assert_drawio_no_box_edge_overlap(files[0])

            # Real built-in samples must also satisfy zero edge/box overlap
            jp1 = parse_jp1_file(SAMPLES_DIR / "jp1_sample.ajs")
            jp1_files = render_drawio(jp1, tmp_path / "jp1", split_by="single")
            self._assert_drawio_no_box_edge_overlap(jp1_files[0])
            self.assertIn("(POSデータ取込)", jp1_files[0].read_text(encoding="utf-8"))

            aauto = parse_aauto_csv(SAMPLES_DIR / "aauto_networks.csv", SAMPLES_DIR / "aauto_jobs.csv")
            aauto_files = render_drawio(aauto, tmp_path / "aauto", split_by="single")
            self._assert_drawio_no_box_edge_overlap(aauto_files[0])

    def test_drawio_and_mermaid_nested_links_and_l1_edges(self) -> None:
        g = JobGraph(source_system="test")
        g.add_node(JobNode(id="G1", name="G1", node_type=NodeType.GROUP))
        g.add_node(JobNode(id="G2", name="G2", node_type=NodeType.GROUP))
        g.add_node(JobNode(id="ROOT_NET", name="ROOT_NET", node_type=NodeType.NET, parent_id="G1", metadata={"comment": "親ネット"}))
        g.add_node(JobNode(id="SUB_NET", name="SUB_NET", node_type=NodeType.NET, parent_id="ROOT_NET", metadata={"comment": "子ネット"}))
        g.add_node(JobNode(id="SUB_JOB", name="SUB<JOB>", node_type=NodeType.JOB, parent_id="SUB_NET", metadata={"comment": '処理"1" & check'}))
        g.add_node(JobNode(id="OTHER_NET", name="OTHER_NET", node_type=NodeType.NET, parent_id="G2", metadata={"comment": "他グループネット"}))
        g.add_node(JobNode(id="OTHER_JOB", name="OTHER_JOB", node_type=NodeType.JOB, parent_id="OTHER_NET", metadata={"comment": "受領ジョブ"}))
        g.add_edge(JobEdge(source_id="SUB_JOB", target_id="OTHER_JOB", edge_type=EdgeType.CROSS_NET, label="link|step[1]"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # draw.io: single, group, net modes
            for mode in ("single", "group", "net"):
                files = render_drawio(g, tmp_path / f"d_{mode}", split_by=mode)
                self.assertGreaterEqual(len(files), 1)
                if mode == "single":
                    self._assert_drawio_no_box_edge_overlap(files[0])
                    root = ET.fromstring(files[0].read_text(encoding="utf-8"))
                    diags = {d.attrib["name"]: d for d in root.findall("diagram")}
                    # L1 must have cross-net edge ROOT_NET -> OTHER_NET even though source is inside SUB_NET
                    l1_edges = [c for c in diags["L1_Overview"].findall(".//mxCell") if c.attrib.get("edge") == "1"]
                    self.assertEqual(len(l1_edges), 1)
                    # L2 ROOT_NET must link SUB_NET -> SUB_NET page AND have back nav to L1_Overview
                    root_uos = diags["ROOT_NET"].findall(".//UserObject")
                    sub_box = next(u for u in root_uos if "SUB_NET" in u.attrib.get("label", ""))
                    self.assertEqual(sub_box.attrib.get("link"), f"data:page/id,{diags['SUB_NET'].attrib['id']}")
                    self.assertTrue(any(u.attrib.get("link") == "data:page/id,page_l1_overview" for u in root_uos))
                    # L3 SUB_NET must link neighbor OTHER_JOB -> OTHER_NET page AND have back nav to ROOT_NET
                    sub_uos = diags["SUB_NET"].findall(".//UserObject")
                    nbr_box = next(u for u in sub_uos if "OTHER_JOB" in u.attrib.get("label", ""))
                    self.assertEqual(nbr_box.attrib.get("link"), f"data:page/id,{diags['OTHER_NET'].attrib['id']}")
                    self.assertTrue(any(u.attrib.get("link") == f"data:page/id,{diags['ROOT_NET'].attrib['id']}" for u in sub_uos))
                elif mode == "group":
                    # Cross-group neighbor link in groups/*.drawio points to OTHER_NET's group file#page_...
                    grp_text = "\n".join(p.read_text(encoding="utf-8") for p in files if "groups" in p.as_posix())
                    self.assertIn(".drawio#page_", grp_text)
                    self.assertIn("../L1_overview.drawio", grp_text)
                else:
                    l2_text = "\n".join(p.read_text(encoding="utf-8") for p in files if "/l2/" in p.as_posix())
                    self.assertIn("../L1_overview.drawio", l2_text)
                    self.assertIn(".drawio", l2_text)

            # Mermaid checks
            m_files = render_mermaid(g, tmp_path / "m")
            l1_md = m_files["l1"].read_text(encoding="utf-8")
            self.assertIn("==>", l1_md)
            self.assertIn("(親ネット)", l1_md)
            self.assertIn("click ", l1_md)

            root_md = m_files["l2:ROOT_NET"].read_text(encoding="utf-8")
            self.assertIn(":::subnet", root_md)
            self.assertIn("[[", root_md)
            self.assertIn("click ", root_md)

            sub_md = m_files["l2:SUB_NET"].read_text(encoding="utf-8")
            self.assertIn("親ネットへ戻る (ROOT_NET)", sub_md)
            self.assertIn("SUB&lt;JOB&gt;", sub_md)
            self.assertIn("処理'1' &amp; check", sub_md)
            self.assertIn("link/step(1)", sub_md)

    def test_aauto_old_master_and_pending_delete_representation(self) -> None:
        csv_body = "\n".join([
            "旧ﾏｽﾀ=(*),NET名,発効日,ﾈｯﾄﾜｰｸ略称,時間指定,ｼｽﾃﾑｸｵﾘﾌｧｲｱ,前提NET,JCL,実行区分,後続NET",
            "*,NET01,210902,売上処理旧,0000,GRP1,,OLD_J1/OLD_J2,3,",
            ",NET01,261104,売上処理現行,0000,GRP1,,CUR_J1/CUR_J2,3,",
            "*,NET_DEL_OLD,201130,完全旧ネット,0000,GRP1,,DEL_J1,3,",
            ",NET_PEND,210902,廃止予定ネット,0000,GRP1,NET01,PND_J1,削除まち,",
        ])
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_csv = tmp_path / "aauto_old.csv"
            src_csv.write_text(csv_body, encoding="cp932")

            # Default include_old_master=True keeps both old(*) and active/pending rows separately
            g = parse_aauto_csv(src_csv)
            self.assertEqual(len(g.get_nets()), 4)
            self.assertIn("NET01", g.nodes)
            self.assertIn("NET01@OLD_210902", g.nodes)
            self.assertIn("NET_DEL_OLD", g.nodes)
            self.assertIn("NET_PEND", g.nodes)

            old_net = g.nodes["NET01@OLD_210902"]
            self.assertTrue(old_net.metadata.get("old_master"))
            self.assertEqual(old_net.metadata.get("status_label"), "旧マスタ (*)")
            self.assertEqual(old_net.metadata.get("exec_class_desc"), "サーバー夜NET")
            self.assertEqual(old_net.metadata.get("environment"), "GRP1")
            self.assertEqual(old_net.metadata.get("jcl_count"), 2)
            self.assertIn("灰色の行は旧マスタになります。今は使用されていません。", old_net.metadata.get("status_detail", ""))
            self.assertTrue(g.nodes["NET01@OLD_210902/OLD_J1"].metadata.get("old_master"))
            self.assertTrue(g.nodes["NET_PEND"].metadata.get("pending_delete"))
            self.assertIn("削除申請済みNETです", g.nodes["NET_PEND"].metadata.get("status_detail", ""))
            self.assertTrue(g.nodes["NET_PEND/PND_J1"].metadata.get("pending_delete"))
            self.assertFalse(g.nodes["NET01"].metadata.get("old_master", False))

            # include_old_master=False excludes (*) rows but keeps active & pending_delete
            g_excl = parse_aauto_csv(src_csv, include_old_master=False)
            self.assertEqual({n.id for n in g_excl.get_nets()}, {"NET01", "NET_PEND"})

            # draw.io uses gray/dashed styles for deprecated nets and child jobs
            d_files = render_drawio(g, tmp_path / "out", split_by="single")
            self._assert_drawio_no_box_edge_overlap(d_files[0])
            xml_txt = d_files[0].read_text(encoding="utf-8")
            self.assertIn("#e5e7eb", xml_txt)
            self.assertIn("#f3f4f6", xml_txt)
            self.assertIn("旧マスタ (*)", xml_txt)
            self.assertIn("削除まち", xml_txt)

            # Mermaid emits :::deprecated and status explanation
            m_files = render_mermaid(g, tmp_path / "out")
            self.assertIn(":::deprecated", m_files["l1"].read_text(encoding="utf-8"))
            old_md = m_files["l2:NET01@OLD_210902"].read_text(encoding="utf-8")
            self.assertIn(":::deprecated", old_md)
            self.assertIn("灰色の行は旧マスタになります", old_md)

            # Ledger CSV marks Migration_Status
            ledger = render_ledger_csv(g, tmp_path / "out" / "ledger.csv").read_text(encoding="utf-8-sig")
            self.assertIn("旧マスタ(*)", ledger)
            self.assertIn("削除まち", ledger)

    def test_jp1_da_full_metadata_and_drawio_exclusion(self) -> None:
        from batchdrawio.parsers.jp1_da import _detect_header_and_rows

        rows = [
            ["", "", "", "", "属性情報", "", "", "位置・サイズ", "", "コマンド定義情報", "", "", "", "", "スケジュール定義情報", ""],
            ["区分", "ユニット名", "上位ユニット完全名", "ユニット種別", "所有者", "JP1資源グループ", "保留", "位置情報", "位置情報", "実行ファイル名", "パラメーター", "標準出力ファイル名", "標準エラー出力ファイル名", "異常しきい値", "開始日", "最終更新日時"],
            ["", "", "", "", "", "", "", "横", "縦", "", "", "ファイル名", "ファイル名", "", "種別", ""],
            ["追加", "NET01", "/", "n", "admin01", "RGP_PRD", "n", "1", "1", "", "", "", "", "", "スケジュール日時", "2026-11-29 10:00"],
            ["追加", "JOB01", "/NET01", "pj", "admin01", "RGP_PRD", "n", "1", "1", "H:\\bat\\run.bat", "/mode=prod", "out.log", "err.log", "4", "", ""],
        ]
        hdrs_compat, data_compat = _detect_header_and_rows(rows)
        self.assertEqual(len(data_compat), 2)
        self.assertIn("ユニット名", hdrs_compat)

        csv_text = "\n".join(",".join(r) for r in rows)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "jp1_da_full.csv"
            src.write_text(csv_text, encoding="utf-8-sig")

            g = parse_jp1_da(src)
            job = g.nodes["/NET01/JOB01"]
            self.assertEqual(job.metadata.get("ty_desc"), "PCジョブ")
            self.assertEqual(job.metadata.get("owner"), "admin01")
            self.assertEqual(job.metadata.get("resource_group"), "RGP_PRD")
            self.assertEqual(job.metadata.get("hold"), "n")
            self.assertEqual(job.metadata.get("params"), "/mode=prod")
            self.assertEqual(job.metadata.get("abn_threshold"), "4")

            da_fields = job.metadata.get("da_fields") or []
            labels_vals = [(f["label"], f["value"], f["section"]) for f in da_fields]
            self.assertIn(("標準出力ファイル名 / ファイル名", "out.log", "コマンド定義情報"), labels_vals)
            self.assertIn(("標準エラー出力ファイル名 / ファイル名", "err.log", "コマンド定義情報"), labels_vals)
            self.assertIn(("位置情報 / 横", "1", "位置・サイズ"), labels_vals)
            self.assertNotIn("ユニット名", [f["label"] for f in da_fields])
            self.assertNotIn("上位ユニット完全名", [f["label"] for f in da_fields])

            net = g.nodes["/NET01"]
            net_labels = [(f["label"], f["value"]) for f in (net.metadata.get("da_fields") or [])]
            self.assertIn(("開始日 / 種別", "スケジュール日時"), net_labels)
            self.assertIn(("最終更新日時", "2026-11-29 10:00"), net_labels)

            d_files = render_drawio(g, tmp_path / "out", split_by="single")
            xml_txt = d_files[0].read_text(encoding="utf-8")
            self.assertNotIn("da_fields=", xml_txt)

    def test_jp1_ajsprint_extended_attrs_and_ty_desc(self) -> None:
        ajs_text = """
unit=ROOT,,;
{
  ty=n;
  cm="Root Net";
  st=01:00;
  cy=(1,d);
  ha=n;
  el=J1,pj,+240,+144;
  unit=J1,,;
  {
    ty=pj;
    cm="PC Job One";
    te="C:\\\\bat\\\\job1.bat";
    prm="ARG1";
    so="C:\\\\log\\\\out.txt";
    se="C:\\\\log\\\\err.txt";
    ejc=8;
    ha=y;
    rgp=RGP_A;
    eun=/OTHER/WAIT_NET;
  }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            g = parse_jp1_ajsprint(ajs_text)
            j1 = g.nodes["/ROOT/J1"]
            self.assertEqual(j1.metadata.get("ty_desc"), "PCジョブ")
            self.assertEqual(j1.metadata.get("params"), "ARG1")
            self.assertEqual(j1.metadata.get("hold"), "y")
            self.assertEqual(j1.metadata.get("resource_group"), "RGP_A")
            attrs = [(a["label"], a["value"]) for a in (j1.metadata.get("jp1_attrs") or [])]
            self.assertIn(("パラメーター (prm)", "ARG1"), attrs)
            self.assertIn(("標準出力ファイル (so)", "C:\\log\\out.txt"), attrs)
            self.assertIn(("異常終了しきい値 (ejc)", "8"), attrs)
            self.assertIn(("待ち合わせ対象ユニット (eun)", "/OTHER/WAIT_NET"), attrs)

            d_files = render_drawio(g, tmp_path / "out", split_by="single")
            xml_txt = d_files[0].read_text(encoding="utf-8")
            self.assertNotIn("jp1_attrs=", xml_txt)


if __name__ == "__main__":
    unittest.main()
