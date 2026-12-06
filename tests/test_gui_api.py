"""End-to-end HTTP API & security tests for BatchDrawIO offline GUI."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from batchdrawio.gui.server import create_gui_server

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = REPO_ROOT / "samples"


class TestBatchDrawIOGuiApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.out_tmp = tempfile.TemporaryDirectory()  # default output folder: never the user's Documents
        cls.server = create_gui_server(port=0, token="test-secret-token", repo_root=REPO_ROOT, output_root=Path(cls.out_tmp.name))
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.server.gui_state.cleanup()
        cls.out_tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        token: str | None = "test-secret-token",
    ) -> tuple[int, dict[str, str], bytes]:
        headers = {}
        if token is not None:
            headers["X-BatchDrawIO-Token"] = token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def _json(self, method: str, path: str, body: dict | None = None) -> dict:
        status, _, raw = self._req(method, path, body=body)
        self.assertIn(status, (200, 202), raw.decode("utf-8", errors="replace"))
        return json.loads(raw.decode("utf-8"))

    def test_security_token_csp_and_static_assets(self) -> None:
        # 1) Missing/invalid token rejected with 403
        st_no_tok, _, _ = self._req("GET", "/api/health", token=None)
        self.assertEqual(st_no_tok, 403)
        st_bad_tok, _, _ = self._req("GET", "/api/health", token="wrong")
        self.assertEqual(st_bad_tok, 403)

        # 2) Valid token returns ok
        health = self._json("GET", "/api/health")
        self.assertEqual(health["status"], "ok")

        # 3) HTML has strict offline CSP and no external CDN URLs
        st_idx, hdrs, idx_bytes = self._req("GET", "/", token=None)
        self.assertEqual(st_idx, 200)
        csp = hdrs.get("Content-Security-Policy", "")
        self.assertIn("default-src 'self'", csp)
        html_text = idx_bytes.decode("utf-8")
        self.assertNotIn("https://", html_text)
        self.assertNotIn("http://", html_text)
        self.assertIn("6. 使い方・ガイド", html_text)

        for asset in ("/styles.css", "/app.js", "/svg_viewer.js"):
            st_a, _, _ = self._req("GET", asset, token=None)
            self.assertEqual(st_a, 200)

    def test_nested_view_payload_and_scoping(self) -> None:
        self._json("POST", "/api/load-sample", {"sample": "jp1"})
        full = self._json("GET", "/api/graph/nested?hide_recovery=0")
        self.assertIsNone(full["root"])
        self.assertEqual({c["node_type"] for c in full["containers"]}, {"group", "net"})
        self.assertEqual(len(full["nodes"]), 9)  # every job/condition/recovery is drawn
        self.assertEqual(len(full["edges"]), 8)
        for e in full["edges"]:
            self.assertGreaterEqual(len(e["points"]), 2)
        self.assertIn("subgraph", full["mermaid"])

        hidden = self._json("GET", "/api/graph/nested?hide_recovery=1")
        self.assertNotIn("/GRP_SALES/NET_DAILY_SALES/REC_NOTIFY", {n["id"] for n in hidden["nodes"]})

        grp = urllib.parse.quote("/GRP_SALES", safe="")
        scoped = self._json("GET", f"/api/graph/nested?root_id={grp}")
        self.assertEqual(scoped["root"]["id"], "/GRP_SALES")
        ids = {n["id"] for n in scoped["nodes"]} | {c["id"] for c in scoped["containers"]}
        self.assertTrue(all(i.startswith("/GRP_SALES") for i in ids))
        self.assertIn("(範囲外)", scoped["mermaid"])  # cross-group dependency kept in Mermaid

        st, _, _ = self._req("GET", "/api/graph/nested?root_id=NOPE")
        self.assertEqual(st, 404)

    def test_workspaces_previous_and_cross_window_diff(self) -> None:
        # Two windows hold different data at the same time
        self._json("POST", "/api/load-sample?ws=winA", {"sample": "aauto"})
        self._json("POST", "/api/load-sample?ws=winB", {"sample": "jp1"})
        a = self._json("GET", "/api/graph/summary?ws=winA")["summary"]
        b = self._json("GET", "/api/graph/summary?ws=winB")["summary"]
        self.assertEqual((a["source_system"], b["source_system"]), ("aauto", "jp1"))
        ids = {w["id"] for w in self._json("GET", "/api/workspaces")["workspaces"]}
        self.assertTrue({"winA", "winB"} <= ids)
        bad = self._json("GET", "/api/graph/summary?ws=../evil")  # unsafe ids fall back to "main"
        self.assertIn("loaded", bad)

        # Window-to-window diff across systems: migration (cross) mode, no colored view
        cross = self._json("POST", "/api/diff?ws=winA", {
            "old": {"mode": "current"}, "new": {"mode": "workspace", "ws": "winB"},
        })
        self.assertEqual(cross["mode"], "cross")
        self.assertNotIn("overlay_ws", cross)

        # Reload the same system in a window: "previous" gives a generation diff with a colored view
        self._json("POST", "/api/load-sample?ws=winA", {"sample": "aauto"})
        gen = self._json("POST", "/api/diff?ws=winA", {"old": {"mode": "previous"}, "new": {"mode": "current"}})
        self.assertEqual(gen["mode"], "same")
        self.assertEqual(gen["summary"]["changed_nodes_count"], 0)
        self.assertIn("csv_download", gen["report_files"])
        nested = self._json("GET", f"/api/graph/nested?ws={gen['overlay_ws']}")
        self.assertEqual({n["metadata"]["diff_status"] for n in nested["nodes"]}, {"same"})

        st, _, _ = self._req("POST", "/api/diff?ws=winB", {"old": {"mode": "previous"}, "new": {"mode": "current"}})
        self.assertEqual(st, 400)  # winB was loaded only once

        # Only the latest diff views stay in memory
        for _ in range(6):
            self._json("POST", "/api/diff?ws=winA", {"old": {"mode": "previous"}, "new": {"mode": "current"}})
        diff_ws = [w for w in self._json("GET", "/api/workspaces")["workspaces"] if w["id"].startswith("diff-")]
        self.assertEqual(len(diff_ws), 5)

    def test_server_guards_and_diff_review_helpers(self) -> None:
        import http.client

        from batchdrawio.gui import api as api_mod

        # Oversized request is refused before its body is read
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/upload")
        conn.putheader("X-BatchDrawIO-Token", "test-secret-token")
        conn.putheader("Content-Length", str(500 * 1024 * 1024))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()

        # Upload names lose characters Windows would misread (":" = NTFS stream)
        up = self._json("POST", "/api/upload", {"filename": 'rep:o*r?t.csv', "content_base64": base64.b64encode(b"x").decode()})
        self.assertEqual(up["filename"], "rep_o_r_t.csv")
        self.assertTrue(Path(up["path"]).is_file())

        # Only one native file dialog at a time
        if self._json("GET", "/api/health").get("has_tkinter"):
            with api_mod._BROWSE_LOCK:
                st, _, _ = self._req("POST", "/api/browse", {"mode": "file"})
            self.assertEqual(st, 409)

        # GUI generation diff also writes the colored draw.io page; "差分あり" filter lists changed units
        self._json("POST", "/api/load-sample?ws=gd", {"sample": "aauto"})
        self._json("POST", "/api/load-sample?ws=gd", {"sample": "aauto"})
        res = self._json("POST", "/api/diff?ws=gd", {"old": {"mode": "previous"}, "new": {"mode": "current"}})
        self.assertIn("drawio_download", res["report_files"])
        self.assertTrue((Path(res["report_files"]["out_dir"]) / "diff_overview.drawio").is_file())
        self.assertTrue(self._json("GET", f"/api/graph/summary?ws={res['overlay_ws']}")["summary"]["is_diff"])
        self.assertFalse(self._json("GET", "/api/graph/summary?ws=gd")["summary"]["is_diff"])
        tree = self._json("GET", f"/api/graph/tree?ws={res['overlay_ws']}&filter=diff")
        self.assertEqual(tree["items"], [])  # identical generations: nothing to list

    def test_gui_state_cleanup_and_stale_sweep(self) -> None:
        import os
        import time as _time

        from batchdrawio.gui.state import GuiState, sweep_stale_work_dirs

        with tempfile.TemporaryDirectory() as out:
            st = GuiState(repo_root=REPO_ROOT, output_root=Path(out))
            self.assertEqual(st.default_out_dir, Path(out).resolve())  # results never in the temp dir
            (st.uploads_dir / "secret.csv").write_text("x", encoding="utf-8")
            st.cleanup()
            self.assertFalse(st.work_dir.exists())
            self.assertTrue(Path(out).exists())

            live = GuiState(repo_root=REPO_ROOT, output_root=Path(out))
            stale = GuiState(repo_root=REPO_ROOT, output_root=Path(out))
            old = _time.time() - 3 * 24 * 3600
            for p in (stale.work_dir / ".alive", stale.work_dir):
                os.utime(p, (old, old))
            removed = sweep_stale_work_dirs()
            self.assertIn(stale.work_dir, removed)
            self.assertTrue(live.work_dir.exists())  # a running server's dir is left alone
            live.cleanup()

    def test_stale_sweep_never_follows_planted_links(self) -> None:
        import subprocess

        from batchdrawio.gui.state import sweep_stale_work_dirs

        with tempfile.TemporaryDirectory() as victim, tempfile.TemporaryDirectory() as base:
            keep = Path(victim) / "important.txt"
            keep.write_text("must survive", encoding="utf-8")
            link = Path(base) / "batchdrawio_gui_planted"
            try:
                try:
                    link.symlink_to(victim, target_is_directory=True)
                except OSError:  # Windows without symlink privilege: a junction needs none
                    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), victim], capture_output=True)
                    if made.returncode != 0:
                        self.skipTest("cannot create a symlink or junction here")
                # a private base dir, so "everything looks stale" cannot touch real running servers
                sweep_stale_work_dirs(now=time.time() + 10 * 24 * 3600, base=Path(base))
                self.assertTrue(keep.exists())  # the link's target is untouched
            finally:
                if os.path.lexists(link):
                    os.rmdir(link) if os.name == "nt" else link.unlink()

    def test_output_folders_are_dated_and_never_silently_overwritten(self) -> None:
        import re as _re

        src = str(REPO_ROOT / "samples" / "jp1_sample.ajs")

        def convert(**extra):
            body = {"source": "jp1", "input": src, "emit_drawio": True, "emit_mermaid": False, **extra}
            st, _, raw = self._req("POST", "/api/convert?ws=outdir", body)
            data = json.loads(raw.decode("utf-8"))
            if st == 202:  # accepted: the conversion runs in the background
                for _ in range(100):
                    if self._json("GET", f"/api/jobs/{data['job_id']}")["status"] != "running":
                        break
                    time.sleep(0.05)
            return st, data

        # Blank output folder: a new, readable, dated folder per run; two runs never share one
        st, a = convert()
        st2, b = convert()
        self.assertEqual((st, st2), (202, 202))
        self.assertNotEqual(a["out_dir"], b["out_dir"])
        self.assertRegex(Path(a["out_dir"]).name, r"^\d{8}_\d{6}_jp1_sample_run_[0-9a-f]{4}$")

        # Chosen folder: first run writes, second is refused until the user decides
        with tempfile.TemporaryDirectory() as chosen:
            self.assertEqual(convert(out=chosen)[0], 202)
            st, err = convert(out=chosen)
            self.assertEqual(st, 409)
            self.assertEqual(err["code"], "out_dir_in_use")
            self.assertIn("drawio", err["found"])
            st, over = convert(out=chosen, on_existing="overwrite")
            self.assertEqual((st, Path(over["out_dir"])), (202, Path(chosen)))
            st, sub = convert(out=chosen, on_existing="subfolder")
            self.assertEqual(st, 202)
            self.assertEqual(Path(sub["out_dir"]).parent, Path(chosen))
            self.assertTrue(_re.match(r"^\d{8}_\d{6}_", Path(sub["out_dir"]).name))

    def test_output_history_manifest_list_load_compare_trash(self) -> None:
        import subprocess as _sp

        from batchdrawio.gui import api as api_mod

        src = REPO_ROOT / "samples" / "jp1_sample.ajs"
        runs = []
        for _ in range(2):
            start = self._json("POST", "/api/convert?ws=hist", {"source": "jp1", "input": str(src), "emit_mermaid": False})
            for _ in range(100):
                if self._json("GET", f"/api/jobs/{start['job_id']}")["status"] != "running":
                    break
                time.sleep(0.05)
            runs.append(Path(start["out_dir"]))

        # Each run records what produced it, including the input's hash
        m = json.loads((runs[0] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((m["kind"], m["status"]), ("run", "done"))
        self.assertEqual(m["inputs"][0]["sha256"], __import__("hashlib").sha256(src.read_bytes()).hexdigest())
        self.assertEqual(m["summary"]["nets"], 2)
        self.assertIn("ir.json", m["entries"])

        hist = self._json("GET", "/api/history")
        by_path = {it["path"]: it for it in hist["items"]}
        for r in runs:
            it = by_path[str(r)]
            self.assertFalse(it["legacy"])
            self.assertTrue(it["has_ir"])
            self.assertIn("ir.json", [f["name"] for f in it["main_files"]])
        legacy = Path(hist["root"]) / "run_abc123"
        legacy.mkdir()
        legacy_it = {it["name"]: it for it in self._json("GET", "/api/history")["items"]}["run_abc123"]
        self.assertEqual((legacy_it["legacy"], legacy_it["kind"]), (True, "run"))

        # Reopen a past run in the explorer, and compare two runs (labels are the folder names)
        loaded = self._json("POST", "/api/history/load?ws=hist2", {"path": str(runs[0])})
        self.assertEqual(loaded["summary"]["source_label"], f"履歴: {runs[0].name}")
        side = lambda r: {"mode": "file", "source": "ir", "input": str(r / "ir.json"), "label": r.name}  # noqa: E731
        diff = self._json("POST", "/api/diff?ws=hist", {"old": side(runs[0]), "new": side(runs[1])})
        self.assertEqual((diff["mode"], diff["summary"]["changed_nodes_count"]), ("same", 0))
        dm = json.loads((Path(diff["report_files"]["out_dir"]) / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([i["label"] for i in dm["inputs"]], [f"Old: {runs[0].name}", f"New: {runs[1].name}"])

        # Only real folders directly in the output root are accepted
        with tempfile.TemporaryDirectory() as outside:
            st, _, _ = self._req("POST", "/api/history/load", {"path": outside})
            self.assertEqual(st, 400)
            st, _, _ = self._req("POST", "/api/history/trash", {"path": outside})
            self.assertEqual(st, 400)

        # Trash goes to the recycle bin with the path passed via the environment (not run for real here)
        calls = []
        real_run = api_mod.subprocess.run
        api_mod.subprocess.run = lambda args, **kw: calls.append((args, kw)) or _sp.CompletedProcess(args, 0, "", "")
        try:
            st, _, raw = self._req("POST", "/api/history/trash", {"path": str(legacy)})
        finally:
            api_mod.subprocess.run = real_run
        if __import__("sys").platform.startswith("win"):
            self.assertEqual(st, 200, raw)
            args, kw = calls[0]
            self.assertIn("SendToRecycleBin", args[-1])
            self.assertNotIn(str(legacy), args[-1])
            self.assertEqual(kw["env"]["BDI_TRASH_PATHS"], str(legacy.resolve()))
        else:
            self.assertEqual(st, 501)

    def test_history_memo_pin_and_cleanup(self) -> None:
        import subprocess as _sp
        import sys as _sys

        from batchdrawio.gui import api as api_mod

        root = Path(self._json("GET", "/api/history")["root"])
        old_ts = time.time() - 200 * 24 * 3600
        made = {}
        for name in ("run_aaa111", "run_bbb222", "run_ccc333"):
            made[name] = root / name
            made[name].mkdir()
        os.utime(made["run_aaa111"], (old_ts, old_ts))  # old, will be pinned
        os.utime(made["run_bbb222"], (old_ts, old_ts))  # old, not pinned -> cleanup target
        # run_ccc333 is new: never a target

        pinned = self._json("POST", "/api/history/meta", {"path": str(made["run_aaa111"]), "pinned": True, "memo": " 本番11月末版 "})
        self.assertEqual((pinned["pinned"], pinned["memo"]), (True, "本番11月末版"))
        # a legacy folder is dated by its mtime: writing the memo must not make it "today"
        self.assertAlmostEqual(made["run_aaa111"].stat().st_mtime, old_ts, delta=2)
        items = {it["name"]: it for it in self._json("GET", "/api/history")["items"]}
        self.assertEqual((items["run_aaa111"]["memo"], items["run_aaa111"]["pinned"]), ("本番11月末版", True))
        self.assertEqual((items["run_bbb222"]["memo"], items["run_bbb222"]["pinned"]), ("", False))
        st, _, _ = self._req("POST", "/api/history/meta", {"path": str(made["run_bbb222"]), "memo": "x" * 501})
        self.assertEqual(st, 400)
        st, _, _ = self._req("POST", "/api/history/cleanup", {"days": 0})
        self.assertEqual(st, 400)

        plan = self._json("POST", "/api/history/cleanup", {"days": 90})  # dry run by default
        self.assertTrue(plan["dry_run"])
        names = {t["name"] for t in plan["targets"]}
        self.assertIn("run_bbb222", names)
        self.assertNotIn("run_aaa111", names)  # pinned
        self.assertNotIn("run_ccc333", names)  # recent
        self.assertTrue(made["run_bbb222"].exists())  # dry run moves nothing

        calls = []
        real_run = api_mod.subprocess.run
        api_mod.subprocess.run = lambda args, **kw: calls.append(kw["env"]["BDI_TRASH_PATHS"]) or _sp.CompletedProcess(args, 0, "", "")
        try:
            # only the confirmed paths are moved, in one PowerShell run; a path pinned since is skipped
            confirmed = [str(made["run_bbb222"].resolve()), str(made["run_aaa111"].resolve())]
            st, _, raw = self._req("POST", "/api/history/cleanup", {"days": 90, "dry_run": False, "paths": confirmed})
        finally:
            api_mod.subprocess.run = real_run
        if _sys.platform.startswith("win"):
            res = json.loads(raw.decode("utf-8"))
            self.assertEqual(st, 200)
            self.assertEqual(res["trashed"], ["run_bbb222"])
            self.assertEqual(res["skipped"], [str(made["run_aaa111"].resolve())])
            self.assertEqual(calls, [str(made["run_bbb222"].resolve())])
        else:
            self.assertEqual(st, 501)
        for d in made.values():  # tidy: the recycle bin call was faked
            __import__("shutil").rmtree(d, ignore_errors=True)

    def test_recycle_bin_batch_rejects_split_paths_and_forged_lines(self) -> None:
        import subprocess as _sp

        from batchdrawio.gui import api as api_mod

        calls = []
        real_run = api_mod.subprocess.run
        # a message that tries to forge a second record, plus a repeat for index 0
        out = "FAIL\t0\tboom\nFAIL\t0\tlater\nFAIL\t9\tout of range\n"
        api_mod.subprocess.run = lambda args, **kw: calls.append(kw) or _sp.CompletedProcess(args, 0, out, "")
        try:
            with self.assertRaises(ValueError):  # a newline would split one path into several in PowerShell
                api_mod._send_to_recycle_bin([Path("C:/a\nC:/b")])
            self.assertEqual(calls, [])  # refused before PowerShell runs
            failed = api_mod._send_to_recycle_bin([Path("C:/x"), Path("C:/y")])
        finally:
            api_mod.subprocess.run = real_run
        self.assertEqual(failed, {str(Path("C:/x")): "boom"})
        self.assertEqual(calls[0]["env"]["BDI_TRASH_PATHS"], "\n".join([str(Path("C:/x")), str(Path("C:/y"))]))  # data only, via env

    def test_history_diff_restores_tables_and_view(self) -> None:
        self._json("POST", "/api/load-sample?ws=rd", {"sample": "aauto"})
        self._json("POST", "/api/load-sample?ws=rd", {"sample": "aauto"})
        orig = self._json("POST", "/api/diff?ws=rd", {"old": {"mode": "previous"}, "new": {"mode": "current"}})
        d = Path(orig["report_files"]["out_dir"])
        self.assertTrue((d / "diff_ir.json").is_file())

        back = self._json("POST", "/api/history/diff", {"path": str(d)})
        self.assertEqual(back["summary"], orig["summary"])
        self.assertEqual((back["mode"], back["restored_from"]), ("same", d.name))
        self.assertIn("drawio_download", back["report_files"])
        nested = self._json("GET", f"/api/graph/nested?ws={back['overlay_ws']}")  # the colored view reopens
        self.assertEqual({n["metadata"]["diff_status"] for n in nested["nodes"]}, {"same"})

        # A diff saved before the overlay file existed still restores its tables, without a view
        (d / "diff_ir.json").unlink()
        old_style = self._json("POST", "/api/history/diff", {"path": str(d)})
        self.assertNotIn("overlay_ws", old_style)
        self.assertEqual(old_style["summary"], orig["summary"])

    def test_diff_overlay_l1_edges_carry_diff_status(self) -> None:
        from batchdrawio.gui.api import _build_l1_payload
        from batchdrawio.diff import build_diff_overlay, compare_graphs
        from tests.diff_fixtures import aauto_generations

        old, new = aauto_generations()
        new.edges = [e for e in new.edges if not (e.source_id == "NET_NIGHT_ACCT" and e.target_id == "NET_MONTH_RPT")]
        overlay = build_diff_overlay(old, new, compare_graphs(old, new))
        l1 = _build_l1_payload(overlay)
        status = {(e["source_id"], e["target_id"]): (e.get("metadata") or {}).get("diff_status") for e in l1["edges"]}
        self.assertEqual(status[("NET_NIGHT_ACCT", "NET_MONTH_RPT")], "removed")
        self.assertIsNone(status[("NET_DAILY_SALES", "NET_NIGHT_ACCT")])  # unchanged edges stay plain

    def test_impact_follows_net_level_dependencies_and_nested_focus(self) -> None:
        # A-AUTO links nets (NET_NIGHT_ACCT -> NET_MONTH_RPT), not jobs: a job must inherit them.
        self._json("POST", "/api/load-sample", {"sample": "aauto"})
        send = urllib.parse.quote("NET_MONTH_RPT/SEND_MAIL", safe="")
        up = self._json("GET", f"/api/graph/impact?node_id={send}&direction=up")
        self.assertIn("NET_NIGHT_ACCT", up["upstream_nets"])
        self.assertIn("NET_DAILY_SALES", up["upstream_nets"])  # transitively, via NET_NIGHT_ACCT
        self.assertIn("EXT:EXT_BANK_DATA", up["upstream_nodes"])
        self.assertIn("NET_NIGHT_ACCT/ORPHAN_AUDIT", up["upstream_nodes"])  # reaching a net reaches its jobs
        self.assertNotIn("NET_MONTH_RPT/SEND_MAIL", up["upstream_nodes"])

        calc = urllib.parse.quote("NET_DAILY_SALES/CALC_SALES", safe="")
        down = self._json("GET", f"/api/graph/impact?node_id={calc}&direction=down")
        self.assertIn("NET_MONTH_RPT", down["downstream_nets"])
        self.assertIn("NET_MONTH_RPT/SEND_MAIL", down["downstream_nodes"])
        self.assertNotIn("NET_DAILY_SALES/WATCH_POS", down["downstream_nodes"])  # its own predecessor

        # L2 shows the net's own predecessor (left) and successor (right) nets, wired to the net frame
        l2 = self._json("GET", "/api/graph/l2?net_id=NET_NIGHT_ACCT&hide_recovery=0")
        nbr_x = {n["id"]: n["x"] for n in l2["external_nodes"]}
        self.assertLess(nbr_x["NET_DAILY_SALES"], l2["net"]["x"])
        self.assertGreater(nbr_x["NET_MONTH_RPT"], l2["net"]["x"] + l2["net"]["width"])
        pairs = {(e["source_id"], e["target_id"]) for e in l2["edges"]}
        self.assertIn(("NET_DAILY_SALES", "NET_NIGHT_ACCT"), pairs)
        self.assertIn(("NET_NIGHT_ACCT", "NET_MONTH_RPT"), pairs)

        for e in l2["edges"]:
            if "NET_NIGHT_ACCT" in (e["source_id"], e["target_id"]):
                pts = e["points"]  # bus-routed to the net frame
                self.assertGreaterEqual(len(pts), 2)
                for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                    self.assertTrue(x1 == x2 or y1 == y2, pts)  # no slanted segments
        left = next(n for n in l2["external_nodes"] if n["id"] == "NET_DAILY_SALES")
        self.assertEqual(l2["net"]["x"] - (left["x"] + left["width"]), 60)  # same gap as on the right

        # "関連のみ抽出" L2 uses the same left/right placement and bus routes
        slip = urllib.parse.quote("NET_NIGHT_ACCT/CREATE_SLIP", safe="")
        foc = self._json("GET", f"/api/graph/focus?node_id={slip}&direction=both&mode=l2&net_id=NET_NIGHT_ACCT")["l2"]
        fx = {n["id"]: n["x"] for n in foc["external_nodes"]}
        self.assertLess(fx["NET_DAILY_SALES"], foc["net"]["x"])
        self.assertGreater(fx["NET_MONTH_RPT"], foc["net"]["x"] + foc["net"]["width"])
        net_edges = [e for e in foc["edges"] if "NET_NIGHT_ACCT" in (e["source_id"], e["target_id"])]
        self.assertTrue(net_edges and all(len(e["points"]) >= 2 for e in net_edges))

        gen = urllib.parse.quote("NET_MONTH_RPT/GEN_PDF", safe="")
        focus = self._json("GET", f"/api/graph/focus?node_id={gen}&direction=up&mode=nested")
        self.assertEqual(focus["mode"], "nested")
        drawn = {n["id"] for n in focus["nested"]["nodes"]}
        containers = {c["id"] for c in focus["nested"]["containers"]}
        self.assertIn("NET_NIGHT_ACCT", containers)
        self.assertIn("NET_MONTH_RPT/GEN_PDF", drawn)
        self.assertNotIn("NET_MONTH_RPT/SEND_MAIL", drawn)  # downstream sibling is filtered out

    def test_sample_load_tree_impact_and_1200_scale(self) -> None:
        # Load JP1 sample and check L1 / L2 / tree / impact
        res = self._json("POST", "/api/load-sample", {"sample": "jp1"})
        self.assertEqual(res["summary"]["nodes_by_type"]["net"], 2)

        l1 = self._json("GET", "/api/graph/l1")
        self.assertEqual(len(l1["nets"]), 2)
        self.assertGreaterEqual(len(l1["edges"]), 1)

        net_id = urllib.parse.quote("/GRP_SALES/NET_DAILY_SALES", safe="")
        l2 = self._json("GET", f"/api/graph/l2?net_id={net_id}&hide_recovery=0")
        self.assertEqual(len(l2["nodes"]), 5)
        self.assertIn("flowchart LR", l2["mermaid"])

        # Impact analysis downstream from WATCH_POS
        watch_id = urllib.parse.quote("/GRP_SALES/NET_DAILY_SALES/WATCH_POS", safe="")
        imp = self._json("GET", f"/api/graph/impact?node_id={watch_id}&direction=down")
        self.assertIn("/GRP_SALES/NET_DAILY_SALES/CALC_SALES", imp["downstream_nodes"])
        self.assertIn("/GRP_ACCT/NET_NIGHT_ACCT", imp["affected_nets"])
        self.assertEqual(imp["start_root_net"], "/GRP_SALES/NET_DAILY_SALES")
        self.assertIn("/GRP_ACCT/NET_NIGHT_ACCT", imp["downstream_nets"])
        self.assertTrue(
            any(
                e["source_id"] == "/GRP_SALES/NET_DAILY_SALES"
                and e["target_id"] == "/GRP_ACCT/NET_NIGHT_ACCT"
                and e["direction"] == "down"
                for e in imp["l1_highlight_edges"]
            )
        )

        # Impact analysis starting from a Net must trace its descendant jobs' cross-net edges
        sales_net_q = urllib.parse.quote("/GRP_SALES/NET_DAILY_SALES", safe="")
        imp_net = self._json("GET", f"/api/graph/impact?node_id={sales_net_q}&direction=down")
        self.assertIn("/GRP_ACCT/NET_NIGHT_ACCT", imp_net["downstream_nets"])
        self.assertTrue(
            any(
                e["source_id"] == "/GRP_SALES/NET_DAILY_SALES"
                and e["target_id"] == "/GRP_ACCT/NET_NIGHT_ACCT"
                for e in imp_net["l1_highlight_edges"]
            )
        )

        # Bidirectional impact must label upstream vs downstream edges distinctly
        calc_q = urllib.parse.quote("/GRP_SALES/NET_DAILY_SALES/CALC_SALES", safe="")
        imp_both = self._json("GET", f"/api/graph/impact?node_id={calc_q}&direction=both")
        dirs = {e["direction"] for e in imp_both["highlight_edges"]}
        self.assertEqual(dirs, {"up", "down"})

        # Node detail must include neighbor comments on predecessors/successors
        calc_detail = self._json("GET", f"/api/graph/node?id={calc_q}")
        self.assertEqual(calc_detail["predecessors"][0]["comment"], "POSデータ取込")
        self.assertTrue(any(s.get("comment") for s in calc_detail["successors"]))

        # Orphan filter in tree
        orphan_tree = self._json("GET", "/api/graph/tree?filter=orphan")
        self.assertEqual(len(orphan_tree["items"]), 1)
        self.assertEqual(orphan_tree["items"][0]["name"], "ORPHAN_AUDIT")

        # 1,200 jobs scale responsiveness check (< 2.5s for load + L1 + L2 + focus)
        t0 = time.perf_counter()
        s1200 = self._json("POST", "/api/load-sample", {"sample": "demo-1200"})
        self.assertEqual(s1200["summary"]["nodes_by_type"]["net"], 40)
        l1_big = self._json("GET", "/api/graph/l1")
        self.assertEqual(len(l1_big["nets"]), 40)
        l2_big = self._json("GET", "/api/graph/l2?net_id=NET001&hide_recovery=0")
        self.assertEqual(len(l2_big["nodes"]), 30)
        focus_l1 = self._json("GET", "/api/graph/focus?node_id=NET002&direction=up&mode=l1")
        self.assertEqual(focus_l1["mode"], "l1")
        self.assertEqual({n["id"] for n in focus_l1["l1"]["nets"]}, {"NET001", "NET002"})
        focus_l2 = self._json("GET", "/api/graph/focus?node_id=NET001%2FJOB003&direction=up&mode=l2&net_id=NET001")
        self.assertEqual(focus_l2["mode"], "l2")
        self.assertEqual(len(focus_l2["l2"]["nodes"]), 3)
        self.assertLess(time.perf_counter() - t0, 2.5)

    def test_upload_convert_download_and_traversal_block(self) -> None:
        # Upload JP1-DA sample xlsx via base64 JSON API
        raw_xlsx = (SAMPLES_DIR / "jp1_da_sample.xlsx").read_bytes()
        up = self._json("POST", "/api/upload", {
            "filename": "uploaded_da.xlsx",
            "content_base64": base64.b64encode(raw_xlsx).decode("ascii"),
        })
        hdrs = self._json("POST", "/api/csv-headers", {"path": up["path"]})
        self.assertEqual(hdrs["kind"], "xlsx")
        self.assertIn("定義情報", hdrs["sheets"])

        # Start async convert
        start = self._json("POST", "/api/convert", {
            "source": "jp1-da",
            "input": up["path"],
            "sheet": "定義情報",
            "emit_drawio": True,
            "emit_mermaid": True,
            "emit_da": True,
            "emit_ledger": True,
            "emit_ir": True,
            "split_by": "single",
        })
        job_id = start["job_id"]
        job_state = None
        for _ in range(50):
            job_state = self._json("GET", f"/api/jobs/{job_id}")
            if job_state["status"] != "running":
                break
            time.sleep(0.05)

        self.assertIsNotNone(job_state)
        self.assertEqual(job_state["status"], "done", job_state)
        self.assertGreaterEqual(len(job_state["outputs"]), 4)

        # Download one output file via ?token=
        first_path = urllib.parse.quote(job_state["outputs"][0]["path"], safe="")
        st_dl, _, dl_bytes = self._req("GET", f"/api/download?path={first_path}&token=test-secret-token", token=None)
        self.assertEqual(st_dl, 200)
        self.assertGreater(len(dl_bytes), 50)

        # Path traversal / unauthorized path rejected with 403
        bad_path = urllib.parse.quote(str(REPO_ROOT / "pyproject.toml"), safe="")
        st_bad, _, _ = self._req("GET", f"/api/download?path={bad_path}")
        self.assertEqual(st_bad, 403)

        # open-folder must refuse files (os.startfile would execute them)
        st_file, _, _ = self._req("POST", "/api/open-folder", {"path": up["path"]})
        self.assertEqual(st_file, 404)

    def test_diff_and_da_preview(self) -> None:
        diff = self._json("POST", "/api/diff", {
            "old": {"mode": "sample", "sample": "aauto"},
            "new": {"mode": "sample", "sample": "jp1"},
        })
        self.assertGreater(diff["summary"]["matched_nodes"], 0)
        self.assertGreater(diff["summary"]["removed_edges_count"], 0)

        # Load A-AUTO sample and inspect DA preview (wait warnings exist)
        self._json("POST", "/api/load-sample", {"sample": "aauto"})
        da_all = self._json("GET", "/api/da/preview?warnings_only=0")
        self.assertGreater(da_all["stats"]["total_units"], 10)
        self.assertGreater(da_all["stats"]["wait_warning_count"], 0)
        da_warn = self._json("GET", "/api/da/preview?warnings_only=1")
        self.assertEqual(len(da_warn["rows"]), da_all["stats"]["warning_rows"])

    def test_deprecated_old_master_and_pending_delete_gui_api(self) -> None:
        csv_body = "\n".join([
            "旧ﾏｽﾀ=(*),NET名,発効日,ﾈｯﾄﾜｰｸ略称,時間指定,ｼｽﾃﾑｸｵﾘﾌｧｲｱ,前提NET,JCL,実行区分,後続NET",
            "*,NET01,210902,売上旧,0000,GRP1,,OLD_J1,3,",
            ",NET01,261104,売上現行,0000,GRP1,,CUR_J1,3,",
            ",NET_PEND,210902,廃止予定,0000,GRP1,NET01,PND_J1,削除まち,",
        ])
        up = self._json("POST", "/api/upload", {
            "filename": "old_master_test.csv",
            "content_base64": base64.b64encode(csv_body.encode("cp932")).decode("ascii"),
        })
        start = self._json("POST", "/api/convert", {
            "source": "aauto",
            "input": up["path"],
            "include_old_master": True,
            "emit_drawio": False,
            "emit_mermaid": False,
        })
        for _ in range(50):
            st = self._json("GET", f"/api/jobs/{start['job_id']}")
            if st["status"] != "running":
                break
            time.sleep(0.05)

        l1_all = self._json("GET", "/api/graph/l1?hide_deprecated=0")
        self.assertEqual(len(l1_all["nets"]), 3)
        l1_clean = self._json("GET", "/api/graph/l1?hide_deprecated=1")
        self.assertEqual([n["id"] for n in l1_clean["nets"]], ["NET01"])

        dep_tree = self._json("GET", "/api/graph/tree?filter=deprecated")
        dep_ids = {item["id"] for item in dep_tree["items"]}
        self.assertIn("NET01@OLD_210902", dep_ids)
        self.assertIn("NET_PEND", dep_ids)

        detail = self._json("GET", "/api/graph/node?id=NET01%40OLD_210902")
        self.assertTrue(detail["deprecated"])
        self.assertEqual(detail["status_label"], "旧マスタ (*)")
        self.assertEqual(detail["metadata"]["exec_class_desc"], "サーバー夜NET")
        self.assertIn("灰色の行は旧マスタになります。今は使用されていません。", detail["metadata"]["status_detail"])

        _, _, index_bytes = self._req("GET", "/", token=None)
        index_html = index_bytes.decode("utf-8")
        self.assertIn("項目説明", index_html)
        self.assertIn("ホスト夜NET", index_html)

    def test_jp1_da_node_detail_source_system_and_da_fields(self) -> None:
        da_csv = "\n".join([
            ",,,,属性情報,位置情報,,コマンド定義情報,,",
            "区分,ユニット名,上位ユニット完全名,ユニット種別,所有者,位置情報,位置情報,実行ファイル名,標準出力ファイル名,標準エラー出力ファイル名",
            ",,,,,横,縦,,ファイル名,ファイル名",
            "追加,NET01,/,n,admin01,,,,,",
            "追加,JOB01,/NET01,pj,admin01,1,1,run.bat,out.log,err.log",
        ])
        up = self._json("POST", "/api/upload", {
            "filename": "jp1_da_detail.csv",
            "content_base64": base64.b64encode(da_csv.encode("utf-8-sig")).decode("ascii"),
        })
        start = self._json("POST", "/api/convert", {
            "source": "jp1-da",
            "input": up["path"],
            "emit_drawio": False,
            "emit_mermaid": False,
        })
        for _ in range(50):
            st = self._json("GET", f"/api/jobs/{start['job_id']}")
            if st["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["summary"]["source_system"], "jp1-da")

        detail = self._json("GET", "/api/graph/node?id=%2FNET01%2FJOB01")
        self.assertEqual(detail["source_system"], "jp1-da")
        self.assertEqual(detail["metadata"]["ty_desc"], "PCジョブ")
        self.assertEqual(detail["metadata"]["owner"], "admin01")
        labels = [f["label"] for f in detail["metadata"]["da_fields"]]
        self.assertIn("標準出力ファイル名 / ファイル名", labels)
        self.assertIn("標準エラー出力ファイル名 / ファイル名", labels)

        _, _, js_bytes = self._req("GET", "/app.js", token=None)
        js_text = js_bytes.decode("utf-8")
        self.assertIn("JP1 ユニット種別・用語ガイド", js_text)

    def test_missing_samples_dir_returns_404_and_keeps_demo_1200(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = create_gui_server(port=0, token="pip-test-token", repo_root=Path(tmp), output_root=Path(tmp) / "out")
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"

                def call(method: str, path: str, body: dict | None = None):
                    data = json.dumps(body).encode("utf-8") if body is not None else None
                    headers = {"X-BatchDrawIO-Token": "pip-test-token"}
                    if data is not None:
                        headers["Content-Type"] = "application/json"
                    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                    try:
                        with self.opener.open(req, timeout=10) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        return err.code, json.loads(err.read().decode("utf-8"))

                st_h, health = call("GET", "/api/health")
                self.assertEqual(st_h, 200)
                self.assertEqual(health["samples_available"], ["demo-1200"])

                st_miss, err_body = call("POST", "/api/load-sample", {"sample": "aauto"})
                self.assertEqual(st_miss, 404)
                self.assertIn("サンプルファイルが見つかりません", err_body["error"])

                st_demo, demo_body = call("POST", "/api/load-sample", {"sample": "demo-1200"})
                self.assertEqual(st_demo, 200)
                self.assertGreater(demo_body["summary"]["nodes_by_type"]["job"], 1000)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
