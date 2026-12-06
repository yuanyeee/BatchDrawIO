/* BatchDrawIO Local Web UI Controller */

(() => {
  // The token comes in the launch URL (#token=...). Keep it in localStorage (this origin only) so a
  // tab reopened from the plain http://127.0.0.1:PORT/ address still works while the server runs.
  let AUTH_TOKEN = "";
  if (location.hash.startsWith("#token=")) {
    AUTH_TOKEN = decodeURIComponent(location.hash.slice("#token=".length));
    localStorage.setItem("batchdrawio_token", AUTH_TOKEN);
    history.replaceState(null, "", location.pathname + location.search);
  } else {
    AUTH_TOKEN = localStorage.getItem("batchdrawio_token") || sessionStorage.getItem("batchdrawio_token") || "";
  }

  function showAuthHelp() {
    if (document.getElementById("authHelpBanner")) return;
    const div = document.createElement("div");
    div.id = "authHelpBanner";
    div.className = "auth-help-banner";
    div.innerHTML = "<strong>サーバーとの接続が認証されていません。</strong> " +
      "GUIを起動したコマンドプロンプト（黒い画面）に表示されている <code>#token=...</code> 付きのURLを開き直してください。" +
      "コマンドプロンプトを閉じた場合は、<code>start_gui.bat</code> をもう一度起動してください。";
    document.body.prepend(div);
  }

  // Each window owns a workspace on the local server (?ws=...), so several datasets can be open at once.
  const URL_PARAMS = new URLSearchParams(location.search);
  const WS = /^[A-Za-z0-9_-]{1,40}$/.test(URL_PARAMS.get("ws") || "") ? URL_PARAMS.get("ws") : "main";
  const SYNC = "BroadcastChannel" in window ? new BroadcastChannel("batchdrawio-sync") : null;

  let HAS_TKINTER = false;
  let CURRENT_OUT_DIR = "";
  let CURRENT_SOURCE_SYSTEM = "";
  let CURRENT_VIEW = { mode: "l1", netId: null };
  let CURRENT_NODE_ID = null;
  let CURRENT_TREE_FILTER = "all";
  let EXPANDED_NETS = new Set();
  let VIEWER = null;

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  async function apiFetch(url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {}, {
      "X-BatchDrawIO-Token": AUTH_TOKEN,
    });
    if (opts.body && !(opts.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const wsUrl = `${url}${url.includes("?") ? "&" : "?"}ws=${encodeURIComponent(WS)}`;
    const resp = await fetch(wsUrl, Object.assign({}, opts, { headers }));
    if (resp.status === 403) showAuthHelp();
    const ctype = resp.headers.get("Content-Type") || "";
    const data = ctype.includes("application/json") ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const err = new Error(data?.error || `HTTP ${resp.status}`);
      err.code = data?.code;
      throw err;
    }
    return data;
  }

  function downloadUrl(rawUrl) {
    const sep = rawUrl.includes("?") ? "&" : "?";
    return `${rawUrl}${sep}token=${encodeURIComponent(AUTH_TOKEN)}`;
  }

  const DIFF_WINDOWS = {};

  // Diff list row -> select that unit in the colored diff window (open it if needed).
  function jumpToDiffNode(nid) {
    const ws = LAST_DIFF && LAST_DIFF.overlay_ws;
    if (!ws || !nid) return;
    const w = DIFF_WINDOWS[ws];
    if (w && !w.closed && SYNC) {
      SYNC.postMessage({ type: "jump", targetWs: ws, nodeId: nid });
      w.focus();
    } else {
      DIFF_WINDOWS[ws] = openWorkspaceWindow(ws, `&view=nested&focus=${encodeURIComponent(nid)}`);
    }
  }

  // POST that writes into an output folder: if the chosen folder already holds earlier results,
  // ask whether to overwrite them or write into a new dated subfolder, then retry once.
  async function postWithOutputGuard(url, payload) {
    try {
      return await apiFetch(url, { method: "POST", body: JSON.stringify(payload) });
    } catch (err) {
      if (err.code !== "out_dir_in_use") throw err;
      const overwrite = confirm(
        `${err.message}\n\n[OK] 上書きする\n[キャンセル] 上書きせず、その中に日時付きフォルダを作って出力する`
      );
      return apiFetch(url, { method: "POST", body: JSON.stringify({ ...payload, on_existing: overwrite ? "overwrite" : "subfolder" }) });
    }
  }

  function openWorkspaceWindow(ws, extra = "") {
    // The token rides in the hash exactly like the first launch; the new window keeps it in its own sessionStorage.
    return window.open(`/?ws=${encodeURIComponent(ws)}${extra}#token=${encodeURIComponent(AUTH_TOKEN)}`, "_blank");
  }

  async function refreshDiffWorkspaceOptions() {
    let list = [];
    try { list = (await apiFetch("/api/workspaces")).workspaces || []; } catch { return; }
    const cur = list.find((w) => w.id === WS);
    for (const sel of ["#diffOldMode", "#diffNewMode"]) {
      const box = $(sel);
      const keep = box.value;
      box.querySelectorAll("option[data-dynamic]").forEach((o) => o.remove());
      const add = (value, text) => {
        const o = document.createElement("option");
        o.value = value; o.textContent = text; o.dataset.dynamic = "1";
        box.appendChild(o);
      };
      if (cur && cur.has_prev) add("previous", `このウィンドウの前回読込分（${cur.prev_label}）`);
      for (const w of list) {
        // diff views are results, not inputs to compare
        if (w.id !== WS && !w.id.startsWith("diff-")) add(`ws:${w.id}`, `別ウィンドウ: ${w.label}`);
      }
      if ([...box.options].some((o) => o.value === keep)) box.value = keep;
    }
  }

  function updateDiffJobsVisibility(side) {
    $(`#diff${side}Jobs`).closest(".path-row").style.display = $(`#diff${side}Source`).value === "aauto" ? "" : "none";
  }

  // JP1-DA Excel in the Diff tab: offer the workbook's sheets (blank = first sheet, as before).
  async function refreshDiffSheets(side) {
    const path = $(`#diff${side}Input`).value.trim();
    const sel = $(`#diff${side}Sheet`);
    sel.innerHTML = '<option value="">（先頭シート）</option>';
    sel.style.display = "none";
    if (!/\.(xlsx|xlsm)$/i.test(path)) return;
    try {
      const res = await apiFetch("/api/csv-headers", { method: "POST", body: JSON.stringify({ path }) });
      for (const name of res.sheets || []) {
        const o = document.createElement("option");
        o.value = name; o.textContent = `シート: ${name}`;
        sel.appendChild(o);
      }
      sel.style.display = "";
    } catch { /* unreadable path: keep the default */ }
  }

  function switchTab(tabName) {
    $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
    if (tabName === "explorer") {
      setTimeout(() => VIEWER && VIEWER.fitToView(), 50);
    }
    if (tabName === "da") {
      refreshDaPreview();
    }
    if (tabName === "diff") {
      refreshDiffWorkspaceOptions();
    }
    if (tabName === "history") {
      refreshHistory();
    }
  }

  function updateLoadedBadge(summary) {
    const badge = $("#loadedBadge");
    if (!summary) {
      CURRENT_SOURCE_SYSTEM = "";
      badge.textContent = "データ未読込";
      badge.className = "badge badge-muted";
      return;
    }
    CURRENT_SOURCE_SYSTEM = summary.source_system || "";
    const showDepControls = CURRENT_SOURCE_SYSTEM === "aauto" || Number(summary.deprecated_count || 0) > 0;
    const depToggleWrap = $("#expHideDeprecated")?.closest("label");
    if (depToggleWrap) depToggleWrap.style.display = showDepControls ? "" : "none";
    const diffChip = document.querySelector('#filterChips [data-filter="diff"]');
    if (diffChip) diffChip.style.display = summary.is_diff ? "" : "none";
    const depChip = document.querySelector('#filterChips [data-filter="deprecated"]');
    if (depChip) {
      depChip.style.display = showDepControls ? "" : "none";
      if (!showDepControls && CURRENT_TREE_FILTER === "deprecated") {
        CURRENT_TREE_FILTER = "all";
        $$("#filterChips .chip").forEach((c) => c.classList.toggle("active", c.dataset.filter === "all"));
      }
    }
    const nets = summary.nodes_by_type?.net || 0;
    const jobs = (summary.nodes_by_type?.job || 0) + (summary.nodes_by_type?.condition || 0) + (summary.nodes_by_type?.recovery || 0);
    badge.textContent = `${summary.source_label || summary.source_system} (${nets} Nets / ${jobs} Jobs)`;
    document.title = `BatchDrawIO - ${summary.source_label || summary.source_system}`;
    badge.className = "badge badge-ok";
    $("#goExplorerBtn").disabled = false;
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || "");
        resolve(res.includes(",") ? res.split(",", 2)[1] : res);
      };
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
  }

  async function uploadBrowserFile(file, targetInputSel) {
    const b64 = await readFileAsBase64(file);
    const res = await apiFetch("/api/upload", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: b64 }),
    });
    $(targetInputSel).value = res.path;
    if (targetInputSel === "#inputPrimaryPath" && getSelectedSource() === "jp1-da") {
      await refreshSheets();
    }
  }

  function setupDropzone(zoneSel, fileInputSel, targetInputSel) {
    const zone = $(zoneSel);
    const fileInput = $(fileInputSel);
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", async (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      const file = e.dataTransfer?.files?.[0];
      if (file) await uploadBrowserFile(file, targetInputSel);
    });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files?.[0];
      if (file) await uploadBrowserFile(file, targetInputSel);
    });
  }

  function getSelectedSource() {
    return document.querySelector('input[name="convSource"]:checked')?.value || "aauto";
  }

  function updateSourceFields() {
    const src = getSelectedSource();
    $("#jobsInputGroup").style.display = src === "aauto" ? "block" : "none";
    $("#mappingBtnGroup").style.display = src === "aauto" ? "block" : "none";
    $("#daSheetGroup").style.display = src === "jp1-da" ? "block" : "none";
    const lbl = $("#primaryInputLabel");
    if (src === "aauto") lbl.textContent = "ネットワークマスターCSV（または統合CSV）";
    else if (src === "jp1") lbl.textContent = "JP1 ajsprint 出力テキスト (.ajs / .txt)";
    else lbl.textContent = "JP1-DA Excelテンプレート (.xlsx / .xlsm / .csv)";
  }

  async function refreshSheets() {
    const path = $("#inputPrimaryPath").value.trim();
    if (!path) return;
    try {
      const res = await apiFetch("/api/csv-headers", {
        method: "POST",
        body: JSON.stringify({ path, encoding: $("#convEncoding").value }),
      });
      if (res.kind === "xlsx") {
        const sel = $("#convSheet");
        sel.innerHTML = '<option value="">先頭シート（自動）</option>';
        for (const s of res.sheets || []) {
          const opt = document.createElement("option");
          opt.value = s;
          opt.textContent = s;
          sel.appendChild(opt);
        }
      }
    } catch (err) {
      alert("シート一覧の取得に失敗しました: " + err.message);
    }
  }

  async function loadSample(sampleName, goExplorer = false) {
    try {
      const res = await apiFetch("/api/load-sample", {
        method: "POST",
        body: JSON.stringify({ sample: sampleName }),
      });
      updateLoadedBadge(res.summary);
      if (res.sample_paths) {
        const src = res.sample_paths.source;
        const radio = document.querySelector(`input[name="convSource"][value="${src}"]`);
        if (radio) radio.checked = true;
        updateSourceFields();
        $("#inputPrimaryPath").value = res.sample_paths.input || "";
        $("#inputJobsPath").value = res.sample_paths.jobs || "";
      }
      await refreshExplorerData();
      if (goExplorer) switchTab("explorer");
    } catch (err) {
      alert("サンプル読込エラー: " + err.message);
    }
  }

  async function runConvert() {
    const source = getSelectedSource();
    const input = $("#inputPrimaryPath").value.trim();
    if (!input) {
      alert("入力ファイルを選択またはパスを指定してください。");
      return;
    }
    const payload = {
      source,
      input,
      jobs: $("#inputJobsPath").value.trim() || null,
      sheet: $("#convSheet").value || null,
      mapping: $("#inputMappingPath").value.trim() || null,
      out: $("#convOutDir").value.trim() || "",
      encoding: $("#convEncoding").value,
      emit_drawio: $("#chkDrawio").checked,
      emit_mermaid: $("#chkMermaid").checked,
      emit_da: $("#chkDa").checked,
      emit_ledger: $("#chkLedger").checked,
      emit_ir: $("#chkIr").checked,
      hide_recovery: $("#chkHideRecovery").checked,
      include_old_master: $("#chkIncludeOldMaster") ? $("#chkIncludeOldMaster").checked : true,
      split_by: $("#convSplitBy").value,
      max_nodes: Number($("#convMaxNodes").value || 500),
    };

    $("#runConvertBtn").disabled = true;
    $("#convertOutputs").innerHTML = "";
    $("#convertLogs").textContent = "変換ジョブを開始しています...";

    try {
      const startRes = await postWithOutputGuard("/api/convert", payload);
      CURRENT_OUT_DIR = startRes.out_dir;
      const poll = setInterval(async () => {
        try {
          const st = await apiFetch(`/api/jobs/${startRes.job_id}`);
          $("#convertLogs").textContent = (st.logs || []).join("\n");
          if (st.status === "done") {
            clearInterval(poll);
            $("#runConvertBtn").disabled = false;
            $("#openOutFolderBtn").disabled = false;
            updateLoadedBadge(st.summary);
            const outWrap = $("#convertOutputs");
            outWrap.innerHTML = "";
            for (const item of st.outputs || []) {
              const a = document.createElement("a");
              a.className = "out-pill";
              a.href = downloadUrl(`/api/download?path=${encodeURIComponent(item.path)}`);
              a.textContent = `[${item.kind}] ${item.name}`;
              outWrap.appendChild(a);
            }
            await refreshExplorerData();
          } else if (st.status === "error") {
            clearInterval(poll);
            $("#runConvertBtn").disabled = false;
          }
        } catch (err) {
          clearInterval(poll);
          $("#runConvertBtn").disabled = false;
          $("#convertLogs").textContent += `\n[通信エラー] ${err.message}`;
        }
      }, 300);
    } catch (err) {
      $("#runConvertBtn").disabled = false;
      $("#convertLogs").textContent = `[エラー] ${err.message}`;
    }
  }

  // EXPLORER
  async function refreshExplorerData() {
    CURRENT_NODE_ID = null;
    SAVED_L1_VIEWPORT = null;
    $("#impactMode").value = "off";
    EXPANDED_NETS.clear();
    await Promise.all([loadTree(), showL1({ resetZoom: true })]);
  }

  async function loadTree() {
    const q = $("#treeSearch").value.trim();
    const flt = CURRENT_TREE_FILTER;
    const hideDep = $("#expHideDeprecated")?.checked ? "1" : "0";
    const container = $("#treeContainer");
    try {
      const data = await apiFetch(`/api/graph/tree?q=${encodeURIComponent(q)}&filter=${encodeURIComponent(flt)}&hide_deprecated=${hideDep}`);
      container.innerHTML = "";
      if (data.mode === "search") {
        if (!data.items.length) {
          container.innerHTML = '<div class="empty-hint">一致する資産はありません。</div>';
          return;
        }
        for (const item of data.items) {
          container.appendChild(createNodeTreeRow(item, true));
        }
        return;
      }

      const netsByGroup = new Map();
      for (const net of data.nets || []) {
        const gid = net.group_id || "__UNGROUPED__";
        if (!netsByGroup.has(gid)) netsByGroup.set(gid, []);
        netsByGroup.get(gid).push(net);
      }

      const buildExpandableNet = (net) => {
        const netWrap = document.createElement("div");
        const nRow = document.createElement("div");
        nRow.className = "tree-row";
        nRow.dataset.treeId = net.id;
        const depBadge = net.deprecated
          ? `<span class="tree-tag tag-deprecated">${escapeHtml(net.status_label || "旧マスタ")}</span> `
          : "";
        nRow.innerHTML = `<span>▶ ${escapeHtml(net.name)}</span><span>${depBadge}<span class="tree-tag">${net.child_count || 0}</span></span>`;
        const jobBox = document.createElement("div");
        jobBox.className = "tree-children";
        jobBox.style.display = "none";

        nRow.addEventListener("click", async () => {
          if (!isInNestedView(net.id)) await showL2(net.id);
          await selectNode(net.id, { center: isInNestedView(net.id) });
          if (EXPANDED_NETS.has(net.id)) {
            EXPANDED_NETS.delete(net.id);
            jobBox.style.display = "none";
            nRow.querySelector("span").textContent = `▶ ${net.name}`;
          } else {
            EXPANDED_NETS.add(net.id);
            nRow.querySelector("span").textContent = `▼ ${net.name}`;
            if (!jobBox.dataset.loaded) {
              const res = await apiFetch(`/api/graph/tree?net_id=${encodeURIComponent(net.id)}&hide_deprecated=${hideDep}`);
              for (const c of res.items || []) {
                if (c.node_type === "net") jobBox.appendChild(buildExpandableNet(c));
                else jobBox.appendChild(createNodeTreeRow(c, false));
              }
              jobBox.dataset.loaded = "1";
            }
            jobBox.style.display = "block";
          }
        });
        netWrap.appendChild(nRow);
        netWrap.appendChild(jobBox);
        return netWrap;
      };

      const renderGroup = (grpId, grpName) => {
        const nets = netsByGroup.get(grpId) || [];
        if (!nets.length) return;
        const wrap = document.createElement("div");
        wrap.className = "tree-group";
        const hdr = document.createElement("div");
        hdr.className = "tree-row";
        hdr.innerHTML = `<strong>▼ ${escapeHtml(grpName)}</strong><span class="tree-tag">${nets.length} Nets</span>`;
        wrap.appendChild(hdr);
        const childrenBox = document.createElement("div");
        childrenBox.className = "tree-children";

        for (const net of nets) {
          childrenBox.appendChild(buildExpandableNet(net));
        }
        wrap.appendChild(childrenBox);
        container.appendChild(wrap);
      };

      for (const g of data.groups || []) renderGroup(g.id, g.name);
      renderGroup("__UNGROUPED__", "未分類ネット");
    } catch (err) {
      container.innerHTML = `<div class="empty-hint">${escapeHtml(err.message)}</div>`;
    }
  }

  function createNodeTreeRow(item, showNetHint) {
    const row = document.createElement("div");
    row.className = "tree-row";
    row.dataset.treeId = item.id;
    let tagHtml = "";
    const diffSt = item.metadata?.diff_status;
    const diffName = { added: "追加", removed: "削除", changed: "変更", moved: "移動" }[diffSt];
    if (diffName) tagHtml = `<span class="tree-tag tag-diff-${diffSt}">${diffName}</span>`;
    else if (item.deprecated) tagHtml = `<span class="tree-tag tag-deprecated">${escapeHtml(item.status_label || "旧マスタ")}</span>`;
    else if (item.is_orphan) tagHtml = '<span class="tree-tag tag-orphan">孤立</span>';
    else if (item.node_type === "recovery") tagHtml = '<span class="tree-tag tag-recovery">回復</span>';
    else if (item.node_type === "condition") tagHtml = '<span class="tree-tag tag-condition">監視</span>';
    else if (item.over_30b) tagHtml = '<span class="tree-tag tag-recovery">30B超</span>';

    const comment = (item.metadata?.comment || "").trim();
    const ownerName = item.owning_net_id ? item.owning_net_id.split("/").pop() : "";
    let hintText = "";
    if (showNetHint) {
      if (item.node_type === "net" || !ownerName || ownerName === item.name) {
        if (comment) hintText = comment;
      } else {
        hintText = ownerName;
      }
    }
    row.innerHTML = `<span>• ${escapeHtml(item.name)}${hintText ? ` <small class="muted">(${escapeHtml(hintText)})</small>` : ""}</span>${tagHtml}`;
    row.addEventListener("click", async () => {
      if (isInNestedView(item.id)) {
        // already drawn in the nested view: just select and center
      } else if (item.node_type === "net") {
        await showL2(item.id);
      } else if (item.owning_net_id && item.owning_net_id !== CURRENT_VIEW.netId) {
        await showL2(item.owning_net_id);
      }
      await selectNode(item.id, { center: true });
    });
    return row;
  }

  let CURRENT_PARENT_NET_ID = null;
  let IS_FOCUSED_VIEW = false;
  let LAST_IMPACT = null;
  let SAVED_L1_VIEWPORT = null;

  async function showL1(opts = {}) {
    const prevNetId = CURRENT_VIEW.mode === "l2" ? CURRENT_VIEW.netId : null;
    if (CURRENT_VIEW.mode === "l1" && !IS_FOCUSED_VIEW && !opts.resetZoom && VIEWER.nodeBoxes.length) {
      SAVED_L1_VIEWPORT = VIEWER.getViewport();
    }
    const hideDep = $("#expHideDeprecated")?.checked ? "1" : "0";
    const data = await apiFetch(`/api/graph/l1?hide_deprecated=${hideDep}`);
    CURRENT_VIEW = { mode: "l1", netId: null };
    CURRENT_PARENT_NET_ID = null;
    IS_FOCUSED_VIEW = false;
    $("#btnViewParentNet").style.display = "none";
    $("#l2Breadcrumb").textContent = "L1 全体俯瞰マクロ図";
    setViewButtons("l1");
    $("#mermaidPanel").style.display = "none";
    $("#svgViewport").style.display = "block";
    const restoreVp = (!opts.resetZoom && SAVED_L1_VIEWPORT) ? SAVED_L1_VIEWPORT : null;
    VIEWER.renderL1(data, { restoreViewport: restoreVp });
    if (prevNetId && (!restoreVp || !VIEWER.isNodeInViewport(prevNetId))) {
      VIEWER.centerOnNode(prevNetId);
    }
    await applyImpactIfActive();
  }

  function isInNestedView(nodeId) {
    return CURRENT_VIEW.mode === "nested" && VIEWER.nodeBoxes.some((b) => b.id === nodeId);
  }

  function setViewButtons(mode) {
    for (const [sel, m] of [["#btnViewL1", "l1"], ["#btnViewNested", "nested"]]) {
      $(sel).classList.toggle("btn-primary", mode === m);
      $(sel).classList.toggle("btn-outline", mode !== m);
    }
  }

  async function showNested(rootId = null) {
    const hideRec = $("#expHideRecovery").checked ? "1" : "0";
    const hideDep = $("#expHideDeprecated")?.checked ? "1" : "0";
    $("#l2Breadcrumb").textContent = "入れ子全体図を計算中…（大規模データでは数秒かかります）";
    let data;
    try {
      data = await apiFetch(`/api/graph/nested?root_id=${encodeURIComponent(rootId || "")}&hide_recovery=${hideRec}&hide_deprecated=${hideDep}`);
    } catch (err) {
      $("#l2Breadcrumb").textContent = `入れ子全体図の表示に失敗しました: ${err.message || err}`;
      return;
    }
    CURRENT_VIEW = { mode: "nested", netId: null, rootId: rootId || null };
    CURRENT_PARENT_NET_ID = null;
    IS_FOCUSED_VIEW = false;
    $("#btnViewParentNet").style.display = "none";
    $("#l2Breadcrumb").textContent = data.root
      ? `入れ子全体図: ${data.root.name}（範囲外との依存は非表示・ボタンで全体へ）`
      : "入れ子全体図（枠をダブルクリックでその範囲だけ表示）";
    setViewButtons("nested");
    $("#mermaidTitle").textContent = data.root
      ? `AI可読 Mermaid コード（入れ子: ${data.root.name}）`
      : "AI可読 Mermaid コード（入れ子: 全体 ※大規模時はグループをダブルクリックして範囲を絞ってください）";
    $("#mermaidCodeBox").textContent = data.mermaid || "";
    VIEWER.renderNested(data);
    await applyImpactIfActive();
  }

  async function rerenderCurrentView() {
    if (CURRENT_VIEW.mode === "l1") await showL1();
    else if (CURRENT_VIEW.mode === "nested") await showNested(CURRENT_VIEW.rootId);
    else if (CURRENT_VIEW.netId) await showL2(CURRENT_VIEW.netId);
  }

  async function showL2(netId) {
    if (CURRENT_VIEW.mode === "l1" && !IS_FOCUSED_VIEW && VIEWER.nodeBoxes.length) {
      SAVED_L1_VIEWPORT = VIEWER.getViewport();
    }
    const hideRec = $("#expHideRecovery").checked ? "1" : "0";
    const hideDep = $("#expHideDeprecated")?.checked ? "1" : "0";
    const data = await apiFetch(`/api/graph/l2?net_id=${encodeURIComponent(netId)}&hide_recovery=${hideRec}&hide_deprecated=${hideDep}`);
    CURRENT_VIEW = { mode: "l2", netId };
    CURRENT_PARENT_NET_ID = data.net.parent_net_id || null;
    IS_FOCUSED_VIEW = false;
    $("#btnViewParentNet").style.display = CURRENT_PARENT_NET_ID ? "inline-block" : "none";
    const netComment = (data.net.metadata?.comment || "").trim();
    const depPrefix = (data.net.metadata?.old_master || data.net.metadata?.pending_delete)
      ? `【${data.net.metadata?.status_label || "旧マスタ"}】`
      : "";
    $("#l2Breadcrumb").textContent = netComment
      ? `L2 詳細: ${depPrefix}${data.net.name} (${netComment})`
      : `L2 詳細: ${depPrefix}${data.net.name}`;
    setViewButtons("l2");
    $("#mermaidTitle").textContent = "AI可読 Mermaid コード（現在のL2ジョブネット）";
    $("#mermaidCodeBox").textContent = data.mermaid || "";
    VIEWER.renderL2(data);
    await applyImpactIfActive();
  }

  async function focusNodeFromOtherWindow(nodeId) {
    let info;
    try { info = await apiFetch(`/api/graph/node?id=${encodeURIComponent(nodeId)}`); } catch { return; }  // not in this window's data
    if (!$("#tab-explorer").classList.contains("active")) return;
    if (CURRENT_VIEW.mode === "nested" && !isInNestedView(nodeId)) await showNested(null);
    else if (CURRENT_VIEW.mode === "l2" && info.owning_net_id && info.owning_net_id !== CURRENT_VIEW.netId) await showL2(info.owning_net_id);
    await selectNode(nodeId, { center: true, fromSync: true });
  }

  async function selectNode(nodeId, opts = {}) {
    CURRENT_NODE_ID = nodeId;
    if (SYNC && !opts.fromSync && $("#chkSyncSelect")?.checked) SYNC.postMessage({ ws: WS, nodeId });
    $$("#treeContainer .tree-row").forEach((r) => r.classList.toggle("selected", r.dataset.treeId === nodeId));
    const detail = await apiFetch(`/api/graph/node?id=${encodeURIComponent(nodeId)}`);
    const body = $("#nodeDetailBody");
    const m = detail.metadata || {};

    const warnBadges = [];
    if (detail.deprecated) warnBadges.push(`<span class="tree-tag tag-deprecated">${escapeHtml(detail.status_label || m.status_label || "旧マスタ")}</span>`);
    if (detail.is_orphan) warnBadges.push('<span class="tree-tag tag-orphan">孤立ジョブ候補</span>');
    if (detail.over_30b) warnBadges.push(`<span class="tree-tag tag-recovery">30バイト超過 (${detail.byte_len_cp932}B)</span>`);

    const makeLinkList = (items) => {
      if (!items || !items.length) return '<span class="muted">なし</span>';
      return `<ul class="link-list">${items.map((x) => {
        const sub = x.comment ? x.comment : x.type;
        const depMark = x.deprecated ? '<span class="tree-tag tag-deprecated">旧</span> ' : "";
        return `<li>${depMark}<button class="btn-link jump-node-btn" data-nid="${escapeHtml(x.id)}">${escapeHtml(x.name)}</button> <span class="muted" title="${escapeHtml(x.type)}">(${escapeHtml(sub)})</span></li>`;
      }).join("")}</ul>`;
    };

    const depBanner = (detail.deprecated || m.status_detail)
      ? `<div class="status-banner-deprecated"><strong>${escapeHtml(m.status_label || "旧マスタ / 削除まち")}</strong><div>${escapeHtml(m.status_detail || "灰色の行は旧マスタになります。今は使用されていません。")}</div></div>`
      : "";

    const diffLabels = { added: "追加", removed: "削除", changed: "変更", moved: "移動" };
    const diffBanner = diffLabels[m.diff_status]
      ? `<div class="status-banner-diff diff-${escapeHtml(m.diff_status)}"><strong>差分: ${diffLabels[m.diff_status]}</strong>${
        m.diff_moved_from ? `<div>移動元: <code>${escapeHtml(m.diff_moved_from)}</code></div>` : ""
      }${
        m.diff_changes ? `<ul>${String(m.diff_changes).split("; ").map((c) => `<li>${escapeHtml(c)}</li>`).join("")}</ul>` : ""
      }</div>`
      : "";

    const srcSys = detail.source_system || CURRENT_SOURCE_SYSTEM || "aauto";
    const isAauto = srcSys === "aauto";
    let detailSpecificHtml = "";

    if (isAauto) {
      const EXEC_CLASS_DESC = {
        "1": "ホスト夜NET",
        "2": "ホスト昼NET",
        "3": "サーバー夜NET",
        "4": "サーバー昼NET",
        X: "スケジュールなし",
        "削除まち": "削除申請済みNET（削除開始日の1ヵ月後にマスタから消去）",
        "削除待ち": "削除申請済みNET（削除開始日の1ヵ月後にマスタから消去）",
      };
      const rawExec = String(m.exec_class || "").trim();
      const execDesc = m.exec_class_desc || EXEC_CLASS_DESC[rawExec.toUpperCase() === "X" ? "X" : rawExec] || "";
      const execText = rawExec ? (execDesc ? `${rawExec} → ${execDesc}` : rawExec) : "";
      const statusExecText = m.status_label
        ? `${m.status_label}${execText ? ` / ${execText}` : ""}`
        : (execText ? `現行 (${execText})` : "現行");

      const effText = m.effective_date ? `${m.effective_date}（登録日 or 変更開始日）` : "-";
      const envText = m.environment ? `${m.environment}（システムクオリファイア）` : (m.host || "-");
      const schedRaw = String(m.schedule || "").trim();
      const schedText = schedRaw === "0000"
        ? "0000（時間指定なし）"
        : (schedRaw ? `${schedRaw}（設定時間で起動）` : "-");
      const dataWaitRaw = String(m.data_wait || m.trigger_type || "").trim();
      const dataWaitText = dataWaitRaw ? `${dataWaitRaw}（フラグ解除で起動）` : "なし";
      const jclOrCmdHtml = (detail.node_type === "net" && m.jcl_count)
        ? `${escapeHtml(String(m.jcl_count))} JOB（最大15JOB設定可能）`
        : `<code>${escapeHtml(m.command || m.trigger_cond || "-")}</code>`;

      detailSpecificHtml = `
        <table class="kv-table mt-12">
          <tr><th>状態/実行区分</th><td>${escapeHtml(statusExecText)}</td></tr>
          <tr><th>発効日</th><td>${escapeHtml(effText)}</td></tr>
          <tr><th>環境/ホスト</th><td>${escapeHtml(envText)}</td></tr>
          <tr><th>時間指定</th><td>${escapeHtml(schedText)}</td></tr>
          <tr><th>データ待ちID</th><td>${escapeHtml(dataWaitText)}</td></tr>
          <tr><th>JCL/コマンド</th><td>${jclOrCmdHtml}</td></tr>
          <tr><th>種別</th><td>${escapeHtml(detail.node_type)} (${escapeHtml(m.jp1_ty || "-")})</td></tr>
          <tr><th>コメント</th><td>${escapeHtml(m.comment || "-")}</td></tr>
        </table>
        <div class="mt-12"><strong>先行ノード（前提NET）</strong> <small class="muted">終了後に起動・最大8NET</small>${makeLinkList(detail.predecessors)}</div>
        <div class="mt-8"><strong>後続ノード（直下のみ）</strong> <small class="muted">当NETを前提に持つNET</small>${makeLinkList(detail.successors)}</div>
        <details class="field-guide-box mt-12">
          <summary>◆ 項目説明（A-AUTO 定義ガイド）</summary>
          <dl class="field-guide-list">
            <dt>NET名 / 発効日</dt>
            <dd>登録日 または 変更開始日</dd>
            <dt>ﾃﾞｰﾀ待ち ID</dt>
            <dd>処理起動条件。設定しているフラグが解除されたら起動します</dd>
            <dt>時間指定</dt>
            <dd>処理起動条件。設定している時間になったら起動します（<code>0000</code> は時間指定なし）</dd>
            <dt>ｼｽﾃﾑｸｵﾘﾌｧｲｱ</dt>
            <dd>処理が動く環境</dd>
            <dt>前提NET / JCL</dt>
            <dd>前提NET終了で起動（最大8NET設定可能）／ NET内登録JOB（最大15JOB設定可能）</dd>
            <dt>実行区分</dt>
            <dd>
              <code>1</code>→ホスト夜NET ／ <code>2</code>→ホスト昼NET<br/>
              <code>3</code>→サーバー夜NET ／ <code>4</code>→サーバー昼NET ／ <code>X</code>→スケジュールなし<br/>
              <code>削除待ち</code>→削除申請済みNET（削除開始日の1ヵ月後にマスタから消去）
            </dd>
            <dt>後続NET（直下のみ）</dt>
            <dd>このNETを前提にもっているNET</dd>
            <dt>◆ 灰色の行（旧ﾏｽﾀ=(*)）</dt>
            <dd>灰色の行は旧マスタになります。今は使用されていません。</dd>
          </dl>
        </details>
      `;
    } else {
      const tyDescText = m.ty_desc ? ` — ${m.ty_desc}` : "";
      const jp1Rows = [
        `<tr><th>ユニット種別</th><td>${escapeHtml(detail.node_type)} (${escapeHtml(m.jp1_ty || "-")})${escapeHtml(tyDescText)}</td></tr>`,
      ];
      if (m.da_action) jp1Rows.push(`<tr><th>処理区分</th><td>${escapeHtml(m.da_action)}</td></tr>`);
      jp1Rows.push(`<tr><th>実行エージェント</th><td>${escapeHtml(m.host || "-")}</td></tr>`);
      jp1Rows.push(`<tr><th>コマンド / スクリプト</th><td><code>${escapeHtml(m.command || "-")}</code></td></tr>`);
      if (m.params) jp1Rows.push(`<tr><th>パラメーター</th><td><code>${escapeHtml(m.params)}</code></td></tr>`);
      if (m.watch_file) jp1Rows.push(`<tr><th>監視対象ファイル</th><td><code>${escapeHtml(m.watch_file)}</code></td></tr>`);
      jp1Rows.push(`<tr><th>開始時刻 / 予定</th><td>${escapeHtml(m.schedule || m.schedule_date || "-")}</td></tr>`);
      if (m.cycle) jp1Rows.push(`<tr><th>処理サイクル</th><td>${escapeHtml(m.cycle)}</td></tr>`);
      if (m.hold) jp1Rows.push(`<tr><th>保留</th><td>${escapeHtml(m.hold)}</td></tr>`);
      if (m.owner) jp1Rows.push(`<tr><th>所有者</th><td>${escapeHtml(m.owner)}</td></tr>`);
      if (m.resource_group) jp1Rows.push(`<tr><th>JP1資源グループ</th><td>${escapeHtml(m.resource_group)}</td></tr>`);
      jp1Rows.push(`<tr><th>コメント</th><td>${escapeHtml(m.comment || "-")}</td></tr>`);

      let extraFieldsHtml = "";
      if (Array.isArray(m.da_fields) && m.da_fields.length) {
        let lastSec = null;
        const fRows = m.da_fields.map((f) => {
          const sec = String(f.section || "").trim();
          let secHdr = "";
          if (sec && sec !== lastSec) {
            secHdr = `<tr class="da-section-row"><th colspan="2">${escapeHtml(sec)}</th></tr>`;
            lastSec = sec;
          } else if (!sec) {
            lastSec = "";
          }
          return `${secHdr}<tr><th>${escapeHtml(f.label || "")}</th><td>${escapeHtml(f.value || "")}</td></tr>`;
        }).join("");
        extraFieldsHtml = `
          <details class="da-fields-box" open>
            <summary>JP1 / DA 定義詳細 (${m.da_fields.length}項目)</summary>
            <table class="da-fields-table">${fRows}</table>
          </details>
        `;
      } else if (Array.isArray(m.jp1_attrs) && m.jp1_attrs.length) {
        const aRows = m.jp1_attrs.map((a) =>
          `<tr><th>${escapeHtml(a.label || "")}</th><td>${escapeHtml(a.value || "")}</td></tr>`
        ).join("");
        extraFieldsHtml = `
          <details class="da-fields-box" open>
            <summary>JP1 定義属性 (${m.jp1_attrs.length}項目)</summary>
            <table class="da-fields-table">${aRows}</table>
          </details>
        `;
      }

      detailSpecificHtml = `
        <table class="kv-table mt-12">${jp1Rows.join("")}</table>
        <div class="mt-12"><strong>先行ユニット</strong>${makeLinkList(detail.predecessors)}</div>
        <div class="mt-8"><strong>後続ユニット</strong>${makeLinkList(detail.successors)}</div>
        ${extraFieldsHtml}
        <details class="field-guide-box mt-12">
          <summary>◆ JP1 ユニット種別・用語ガイド</summary>
          <dl class="field-guide-list">
            <dt>ユニット種別 (ty)</dt>
            <dd>
              <code>g</code>/<code>mg</code>: ジョブグループ ／ <code>n</code>: ジョブネット ／ <code>rn</code>: リカバリーネット<br/>
              <code>pj</code>: PCジョブ ／ <code>j</code>: UNIXジョブ ／ <code>rp</code>/<code>rj</code>: リカバリージョブ<br/>
              <code>flwj</code>/<code>evwj</code>/<code>tmwj</code>: 監視ジョブ ／ <code>jdj</code>: 判定ジョブ ／ <code>nc</code>: コネクタ
            </dd>
            <dt>接続種別 (ar)</dt>
            <dd><code>seq</code>: 順序接続（先行終了で起動） ／ <code>con</code>: 条件接続 ／ <code>rec</code>: リカバリー（異常時起動）</dd>
            <dt>待ち合わせ / コネクタ</dt>
            <dd><code>eun</code>: 待ち合わせ対象ユニット ／ <code>ncr</code>: ジョブネットコネクタ接続先</dd>
          </dl>
        </details>
      `;
    }

    body.innerHTML = `
      <div><strong>${escapeHtml(detail.name)}</strong> ${warnBadges.join(" ")}</div>
      <div class="muted">${escapeHtml(detail.id)}</div>
      ${diffBanner}
      ${depBanner}
      <div class="btn-group mt-8">
        <button id="btnTraceImpactDown" class="btn btn-xs btn-outline">このジョブの下流影響を見る</button>
        <button id="btnTraceImpactBoth" class="btn btn-xs btn-outline">前後すべて</button>
      </div>
      <div id="impactSummaryBox" class="mt-8" style="display:none; padding:8px; border-radius:6px; background:#f8fafc; border:1px solid #cbd5e1; font-size:12px;"></div>
      ${detailSpecificHtml}
    `;

    $("#btnTraceImpactDown").addEventListener("click", () => {
      const sel = $("#impactMode");
      sel.value = sel.value === "down" ? "off" : "down";
      syncImpactActionButtons();
      applyImpactIfActive();
    });
    $("#btnTraceImpactBoth").addEventListener("click", () => {
      const sel = $("#impactMode");
      sel.value = sel.value === "both" ? "off" : "both";
      syncImpactActionButtons();
      applyImpactIfActive();
    });
    syncImpactActionButtons();
    $$(".jump-node-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        const nid = b.dataset.nid;
        const info = await apiFetch(`/api/graph/node?id=${encodeURIComponent(nid)}`);
        if (CURRENT_VIEW.mode === "l2" && info.owning_net_id && info.owning_net_id !== CURRENT_VIEW.netId) {
          await showL2(info.owning_net_id);
        } else if (CURRENT_VIEW.mode === "nested" && !isInNestedView(nid)) {
          await showNested(null);  // target is outside the scoped group: widen to the whole diagram
        }
        await selectNode(nid, { center: true });
      });
    });

    await applyImpactIfActive();
    if (opts.center && !$("#chkFocusImpact").checked) {
      VIEWER.centerOnNode(nodeId);
    }
  }

  function renderImpactSummary(impact) {
    const box = $("#impactSummaryBox");
    if (!box) return;
    if (!impact) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    const upCnt = (impact.upstream_nodes || []).length;
    const downCnt = (impact.downstream_nodes || []).length;
    const nets = impact.affected_nets || [];
    const netChips = nets.map((nid) => {
      const shortName = nid.split("/").pop() || nid;
      return `<button type="button" class="btn btn-xs btn-outline impact-net-jump" data-nid="${escapeHtml(nid)}" style="margin:2px;">${escapeHtml(shortName)}</button>`;
    }).join("");
    box.style.display = "block";
    box.innerHTML = `
      <div><strong>影響サマリー</strong>: <span style="color:#d97706;">上流 ${upCnt}</span> / <span style="color:#dc2626;">下流 ${downCnt}</span> / 関係ネット ${nets.length}</div>
      ${nets.length ? `<div class="mt-4">${netChips}</div>` : ""}
    `;
    box.querySelectorAll(".impact-net-jump").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nid = btn.dataset.nid;
        if (!nid) return;
        try {
          await showL2(nid);
        } catch {
          await showL1();
          await selectNode(nid, { center: true });
        }
      });
    });
  }

  function syncImpactActionButtons() {
    const mode = $("#impactMode")?.value || "off";
    const downBtn = $("#btnTraceImpactDown");
    const bothBtn = $("#btnTraceImpactBoth");
    if (downBtn) {
      downBtn.classList.toggle("btn-primary", mode === "down");
      downBtn.classList.toggle("btn-outline", mode !== "down");
    }
    if (bothBtn) {
      bothBtn.classList.toggle("btn-primary", mode === "both");
      bothBtn.classList.toggle("btn-outline", mode !== "both");
    }
  }

  async function applyImpactIfActive() {
    syncImpactActionButtons();
    const dir = $("#impactMode").value;
    const focusOn = $("#chkFocusImpact").checked;
    if (dir === "off" || !CURRENT_NODE_ID) {
      LAST_IMPACT = null;
      renderImpactSummary(null);
      if (IS_FOCUSED_VIEW) {
        IS_FOCUSED_VIEW = false;
        await rerenderCurrentView();
        return;
      }
      VIEWER.setImpact(null, CURRENT_NODE_ID);
      return;
    }
    try {
      if (focusOn) {
        const hideRec = $("#expHideRecovery").checked ? "1" : "0";
        const hideDep = $("#expHideDeprecated")?.checked ? "1" : "0";
        const res = await apiFetch(
          `/api/graph/focus?node_id=${encodeURIComponent(CURRENT_NODE_ID)}&direction=${dir}&mode=${CURRENT_VIEW.mode}&net_id=${encodeURIComponent(CURRENT_VIEW.netId || "")}&hide_recovery=${hideRec}&hide_deprecated=${hideDep}`
        );
        IS_FOCUSED_VIEW = true;
        LAST_IMPACT = res.impact;
        renderImpactSummary(res.impact);
        if (res.mode === "l1" && res.l1) VIEWER.renderL1(res.l1);
        else if (res.mode === "l2" && res.l2) VIEWER.renderL2(res.l2);
        else if (res.mode === "nested" && res.nested) {
          VIEWER.renderNested(res.nested);
          $("#mermaidTitle").textContent = "AI可読 Mermaid コード（入れ子）";
          $("#mermaidCodeBox").textContent = "%% 「関連のみ抽出」中は Mermaid コードを出力しません。抽出を解除すると表示されます。";
        }
        VIEWER.setImpact(res.impact, CURRENT_NODE_ID);
        VIEWER.fitToView();
        return;
      }
      if (IS_FOCUSED_VIEW) {
        IS_FOCUSED_VIEW = false;
        await rerenderCurrentView();
        return;
      }
      const imp = await apiFetch(`/api/graph/impact?node_id=${encodeURIComponent(CURRENT_NODE_ID)}&direction=${dir}`);
      LAST_IMPACT = imp;
      renderImpactSummary(imp);
      VIEWER.setImpact(imp, CURRENT_NODE_ID);
    } catch {
      LAST_IMPACT = null;
      renderImpactSummary(null);
      VIEWER.setImpact(null, CURRENT_NODE_ID);
    }
  }

  // DIFF
  let LAST_DIFF = null;
  function buildDiffSide(prefix) {
    const val = $(`#${prefix}Mode`).value;
    if (val.startsWith("sample:")) return { mode: "sample", sample: val.split(":")[1] };
    if (val === "current") return { mode: "current" };
    if (val === "previous") return { mode: "previous" };
    if (val.startsWith("ws:")) return { mode: "workspace", ws: val.slice(3) };
    return {
      mode: "file",
      source: $(`#${prefix}Source`).value,
      input: $(`#${prefix}Input`).value.trim(),
      jobs: $(`#${prefix}Jobs`).value.trim() || null,
      sheet: $(`#${prefix}Sheet`).value || null,
    };
  }

  async function runDiff() {
    try {
      const res = await apiFetch("/api/diff", {
        method: "POST",
        body: JSON.stringify({
          old: buildDiffSide("diffOld"),
          new: buildDiffSide("diffNew"),
          id_map: $("#diffIdMapPath").value.trim() || null,
          mode: $("#diffCompareMode").value,
        }),
      });
      showDiffResult(res);
    } catch (err) {
      alert("Diff実行エラー: " + err.message);
    }
  }

  function showDiffResult(res) {
    {
      LAST_DIFF = res;
      $("#diffRestoredNote").style.display = res.restored_from ? "" : "none";
      $("#diffRestoredNote").textContent = res.restored_from
        ? `出力履歴から復元: ${res.restored_from}${res.mode === "same" && !res.overlay_ws ? "（この結果は差分図データを保存する前に作られたため、図は表示できません。diff_overview.drawio があればダウンロードできます）" : ""}`
        : "";
      $("#diffResultArea").style.display = "block";
      const s = res.summary;
      $("#diffKpiGrid").innerHTML = `
        <div class="kpi-card kpi-ok"><div>一致ノード</div><div class="kpi-num">${s.matched_nodes}</div></div>
        <div class="kpi-card"><div>追加ノード (Newのみ)</div><div class="kpi-num">${s.added_nodes_count}</div></div>
        <div class="kpi-card ${s.removed_nodes_count ? "kpi-danger" : ""}"><div>欠落ノード (Oldのみ)</div><div class="kpi-num">${s.removed_nodes_count}</div></div>
        ${res.mode === "same" ? `
        <div class="kpi-card ${s.changed_nodes_count ? "kpi-warn" : ""}"><div>変更ノード (属性)</div><div class="kpi-num">${s.changed_nodes_count}</div></div>
        <div class="kpi-card"><div>移動ノード (所属)</div><div class="kpi-num">${s.moved_nodes_count}</div></div>
        <div class="kpi-card ${s.changed_edges_count ? "kpi-warn" : ""}"><div>ラベル変更エッジ</div><div class="kpi-num">${s.changed_edges_count}</div></div>` : ""}
        <div class="kpi-card kpi-ok"><div>一致エッジ</div><div class="kpi-num">${s.matched_edges}</div></div>
        <div class="kpi-card"><div>追加エッジ (Newのみ)</div><div class="kpi-num">${s.added_edges_count}</div></div>
        <div class="kpi-card ${s.removed_edges_count ? "kpi-danger" : ""}"><div>欠落エッジ (Oldのみ)</div><div class="kpi-num">${s.removed_edges_count}</div></div>
      `;
      const dl = $("#diffDownloads");
      dl.innerHTML = "";
      if (res.report_files) {
        if (res.report_files.md_download) {
          const a1 = document.createElement("a");
          a1.className = "out-pill";
          a1.href = downloadUrl(res.report_files.md_download);
          a1.textContent = "diff_report.md をダウンロード";
          dl.appendChild(a1);
        }
        if (res.report_files.json_download) {
          const a2 = document.createElement("a");
          a2.className = "out-pill";
          a2.href = downloadUrl(res.report_files.json_download);
          a2.textContent = "diff_report.json";
          dl.appendChild(a2);
        }
        if (res.report_files.drawio_download) {
          const a4 = document.createElement("a");
          a4.className = "out-pill";
          a4.href = downloadUrl(res.report_files.drawio_download);
          a4.textContent = "差分図 diff_overview.drawio";
          dl.appendChild(a4);
        }
        if (res.report_files.csv_download) {
          const a3 = document.createElement("a");
          a3.className = "out-pill";
          a3.href = downloadUrl(res.report_files.csv_download);
          a3.textContent = "変更一覧 diff_changes.csv（Excel用）";
          dl.appendChild(a3);
        }
      }
      if (res.overlay_ws) {
        const b = document.createElement("button");
        b.className = "btn btn-sm btn-primary";
        b.textContent = "差分を図で見る（新しいウィンドウ）";
        b.addEventListener("click", () => { DIFF_WINDOWS[res.overlay_ws] = openWorkspaceWindow(res.overlay_ws, "&view=nested"); });
        dl.appendChild(b);
      }
      $$("#diffTabs [data-same-only]").forEach((b) => { b.style.display = res.mode === "same" ? "" : "none"; });
      renderDiffTable("removed_edges");
    }
  }

  // OUTPUT HISTORY
  let HISTORY_ITEMS = [];
  const HISTORY_KIND = { run: "変換", diff: "Diff", da: "DA出力" };

  async function refreshHistory() {
    const wrap = $("#historyTableWrap");
    try {
      const res = await apiFetch("/api/history");
      $("#historyRoot").textContent = res.root;
      HISTORY_ITEMS = res.items || [];
    } catch (err) {
      wrap.innerHTML = `<div class="empty-hint">${escapeHtml(err.message)}</div>`;
      return;
    }
    renderHistory();
  }

  function renderHistory() {
    const q = $("#historyFilter").value.trim().toLowerCase();
    const kind = $("#historyKind").value;
    const pinnedOnly = $("#historyPinnedOnly").checked;
    const rows = HISTORY_ITEMS.filter((it) => {
      if (kind && it.kind !== kind) return false;
      if (pinnedOnly && !it.pinned) return false;
      const hay = [it.name, it.memo || "", ...(it.inputs || []).map((i) => `${i.label || ""} ${i.path || ""}`)].join(" ").toLowerCase();
      return !q || hay.includes(q);
    });
    const wrap = $("#historyTableWrap");
    if (!rows.length) {
      wrap.innerHTML = '<div class="empty-hint">該当する出力はありません。</div>';
      updateHistoryCompareBtn();
      return;
    }
    const summaryText = (it) => {
      const s = it.summary || {};
      if (it.legacy) return '<span class="muted">旧形式（記録なし）</span>';
      if (it.status === "error") return `<span class="tree-tag tag-diff-removed">エラー</span> ${escapeHtml(s.error || "")}`;
      if (it.kind === "diff") {
        return `${s.mode === "same" ? "世代比較" : "移行比較"}: 追加 ${s.added_nodes_count ?? 0} / 削除 ${s.removed_nodes_count ?? 0}` +
          (s.mode === "same" ? ` / 変更 ${s.changed_nodes_count ?? 0} / 移動 ${s.moved_nodes_count ?? 0}` : "");
      }
      return `${escapeHtml(s.source_system || "")} ${s.nets ?? 0} Nets${s.jobs !== undefined ? ` / ${s.jobs} Jobs` : ""}`;
    };
    wrap.innerHTML = `<table class="data-table"><thead><tr><th></th><th title="ピン留めした出力は整理の対象になりません">★</th><th>日時</th><th>種類</th><th>入力 / メモ</th><th>内容</th><th>ファイル</th><th>操作</th></tr></thead><tbody>${
      rows.map((it) => {
        const inputs = (it.inputs || []).map((i) => `<div title="${escapeHtml(i.path || "")}${i.sha256 ? `\nSHA-256: ${escapeHtml(i.sha256)}` : ""}">${escapeHtml(i.label || i.path || "")}</div>`).join("") ||
          `<div class="muted">${escapeHtml(it.name)}</div>`;
        const files = (it.main_files || []).map((f) => `<a class="out-pill" href="${downloadUrl(`/api/download?path=${encodeURIComponent(f.path)}`)}">${escapeHtml(f.name)}</a>`).join(" ");
        return `<tr data-path="${escapeHtml(it.path)}">
          <td><input type="checkbox" class="history-pick" ${it.has_ir ? "" : "disabled title=\"ir.json がないため比較できません\""} /></td>
          <td><button class="btn-link history-pin" data-act="pin" title="${it.pinned ? "ピン留めを外す" : "ピン留め（整理の対象外にします）"}" aria-pressed="${it.pinned}">${it.pinned ? "★" : "☆"}</button></td>
          <td>${escapeHtml((it.created_at || "").replace("T", " "))}</td>
          <td>${escapeHtml(HISTORY_KIND[it.kind] || it.kind || "-")}</td>
          <td>${inputs}${it.memo ? `<div class="history-memo">📝 ${escapeHtml(it.memo)}</div>` : ""}</td>
          <td>${summaryText(it)}</td>
          <td>${files}</td>
          <td class="nowrap">
            <button class="btn btn-xs btn-outline" data-act="memo">メモ</button>
            <button class="btn btn-xs btn-outline" data-act="open">フォルダ</button>
            ${it.kind === "diff"
              ? '<button class="btn btn-xs btn-outline" data-act="diff">Diffで開く</button>'
              : `<button class="btn btn-xs btn-outline" data-act="load" ${it.has_ir ? "" : "disabled"}>探索で開く</button>`}
            <button class="btn btn-xs btn-outline" data-act="trash">ごみ箱へ</button>
          </td>
        </tr>`;
      }).join("")
    }</tbody></table>`;
    $$("#historyTableWrap tr[data-path]").forEach((tr) => {
      const p = tr.dataset.path;
      tr.querySelector(".history-pick").addEventListener("change", updateHistoryCompareBtn);
      tr.querySelectorAll("button[data-act]").forEach((b) => b.addEventListener("click", () => historyAction(b.dataset.act, p)));
    });
    updateHistoryCompareBtn();
  }

  function pickedHistory() {
    return $$("#historyTableWrap .history-pick:checked").map((c) => HISTORY_ITEMS.find((it) => it.path === c.closest("tr").dataset.path));
  }

  function updateHistoryCompareBtn() {
    $("#historyCompareBtn").disabled = pickedHistory().length !== 2;
  }

  async function historyAction(act, p) {
    const item = HISTORY_ITEMS.find((it) => it.path === p);
    try {
      if (act === "open") {
        await apiFetch("/api/open-folder", { method: "POST", body: JSON.stringify({ path: p }) });
      } else if (act === "load") {
        const res = await apiFetch("/api/history/load", { method: "POST", body: JSON.stringify({ path: p }) });
        updateLoadedBadge(res.summary);
        switchTab("explorer");
        await refreshExplorerData();
      } else if (act === "diff") {
        const res = await apiFetch("/api/history/diff", { method: "POST", body: JSON.stringify({ path: p }) });
        switchTab("diff");
        showDiffResult(res);
      } else if (act === "pin") {
        await apiFetch("/api/history/meta", { method: "POST", body: JSON.stringify({ path: p, pinned: !item.pinned }) });
        await refreshHistory();
      } else if (act === "memo") {
        const memo = prompt("メモ（500文字まで。空にすると削除）", item.memo || "");
        if (memo === null) return;
        await apiFetch("/api/history/meta", { method: "POST", body: JSON.stringify({ path: p, memo }) });
        await refreshHistory();
      } else if (act === "trash") {
        if (item.pinned && !confirm("この出力はピン留めされています。それでもごみ箱へ移動しますか？")) return;
        if (!confirm(`次の出力フォルダをごみ箱に移動しますか？（ごみ箱から元に戻せます）\n\n${item ? item.name : p}`)) return;
        await apiFetch("/api/history/trash", { method: "POST", body: JSON.stringify({ path: p }) });
        await refreshHistory();
      }
    } catch (err) {
      alert(err.message);
    }
  }

  // Disable a button and show progress while a slow action runs (no double clicks).
  async function withBusy(btn, busyText, fn) {
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = busyText;
    try {
      return await fn();
    } finally {
      btn.textContent = label;
      btn.disabled = false;
      updateHistoryCompareBtn();
    }
  }

  async function cleanupHistory() {
    const btn = $("#historyCleanupBtn");
    if (btn.disabled) return;
    await withBusy(btn, "確認中…", () => cleanupHistoryRun(btn));
  }

  async function cleanupHistoryRun(btn) {
    const days = Number($("#historyCleanupDays").value);
    try {
      const plan = await apiFetch("/api/history/cleanup", { method: "POST", body: JSON.stringify({ days, dry_run: true }) });
      if (!plan.targets.length) {
        alert(`${days}日より前の、ピン留めしていない出力はありません。`);
        return;
      }
      const names = plan.targets.slice(0, 15).map((t) => `・${t.name}`).join("\n");
      const more = plan.targets.length > 15 ? `\n…ほか ${plan.targets.length - 15} 件` : "";
      if (!confirm(`次の ${plan.targets.length} 件をごみ箱へ移動します（ごみ箱から元に戻せます）。\n\n${names}${more}`)) return;
      btn.textContent = "整理中…";
      const res = await apiFetch("/api/history/cleanup", {
        method: "POST",
        body: JSON.stringify({ days, dry_run: false, paths: plan.targets.map((t) => t.path) }),  // exactly what was confirmed
      });
      alert(`${res.trashed.length} 件をごみ箱へ移動しました。` +
        (res.failed.length ? `\n移動できなかったもの: ${res.failed.map((f) => f.name).join(", ")}` : "") +
        (res.skipped && res.skipped.length ? `\n確認後にピン留めされた等で対象外になったもの: ${res.skipped.length} 件` : ""));
      await refreshHistory();
    } catch (err) {
      alert(err.message);
    }
  }

  async function compareHistory() {
    const btn = $("#historyCompareBtn");
    if (btn.disabled) return;
    await withBusy(btn, "比較中…", compareHistoryRun);
  }

  async function compareHistoryRun() {
    const [a, b] = pickedHistory().sort((x, y) => (x.created_at < y.created_at ? -1 : 1));  // older first
    const side = (it) => ({ mode: "file", source: "ir", input: `${it.path}/ir.json`, label: it.name });
    try {
      const res = await apiFetch("/api/diff", { method: "POST", body: JSON.stringify({ old: side(a), new: side(b), mode: "auto" }) });
      switchTab("diff");
      showDiffResult(res);
      refreshHistory();  // the diff itself is a new history entry
    } catch (err) {
      alert("比較エラー: " + err.message);
    }
  }

  // Show old/new values with only the differing middle part marked (common prefix/suffix kept plain).
  function diffPair(oldVal, newVal) {
    const a = String(oldVal ?? ""), b = String(newVal ?? "");
    let p = 0;
    while (p < a.length && p < b.length && a[p] === b[p]) p++;
    let q = 0;
    while (q < a.length - p && q < b.length - p && a[a.length - 1 - q] === b[b.length - 1 - q]) q++;
    const mark = (str, cls) => `${escapeHtml(str.slice(0, p))}<mark class="${cls}">${escapeHtml(str.slice(p, str.length - q))}</mark>${escapeHtml(str.slice(str.length - q))}`;
    return [mark(a, "diff-old"), mark(b, "diff-new")];
  }

  function renderDiffTable(viewKey) {
    if (!LAST_DIFF) return;
    renderDiffTableBody(viewKey);
    // rows that name a unit (or an edge's source) jump to it in the diff window
    $$("#diffTableWrap tr[data-nid]").forEach((tr) => {
      if (!LAST_DIFF.overlay_ws) return;
      tr.style.cursor = "pointer";
      tr.addEventListener("click", () => jumpToDiffNode(tr.dataset.nid));
    });
  }

  function renderDiffTableBody(viewKey) {
    $$("#diffTabs button").forEach((b) => {
      const act = b.dataset.diffview === viewKey;
      b.classList.toggle("btn-primary", act);
      b.classList.toggle("btn-outline", !act);
    });
    const wrap = $("#diffTableWrap");
    if (viewKey === "changed_edges") {
      const list = LAST_DIFF.changed_edges || [];
      wrap.innerHTML = !list.length
        ? '<div class="empty-hint">該当する差分はありません。</div>'
        : `<table class="data-table"><thead><tr><th>Source</th><th>Target</th><th>Type</th><th>変更前ラベル</th><th>変更後ラベル</th></tr></thead><tbody>${
          list.map((c) => { const [o, n] = diffPair(c.old_label, c.new_label); return `<tr data-nid="${escapeHtml(c.source)}"><td><code>${escapeHtml(c.source)}</code></td><td><code>${escapeHtml(c.target)}</code></td><td>${escapeHtml(c.type)}</td><td>${o}</td><td>${n}</td></tr>`; }).join("")
        }</tbody></table>`;
      return;
    }
    if (viewKey === "changed_nodes" || viewKey === "moved_nodes") {
      const list = LAST_DIFF[viewKey] || [];
      if (!list.length) {
        wrap.innerHTML = '<div class="empty-hint">該当する差分はありません。</div>';
        return;
      }
      wrap.title = LAST_DIFF.overlay_ws ? "行をクリックすると差分ウィンドウでそのユニットを表示します" : "";
      wrap.innerHTML = viewKey === "changed_nodes"
        ? `<table class="data-table"><thead><tr><th>ユニット</th><th>項目</th><th>変更前</th><th>変更後</th></tr></thead><tbody>${
          list.flatMap((c) => Object.entries(c.changes).map(([k, v]) => { const [o, n] = diffPair(v.old, v.new); return `<tr data-nid="${escapeHtml(c.id)}"><td><code>${escapeHtml(c.id)}</code></td><td>${escapeHtml(k)}</td><td>${o}</td><td>${n}</td></tr>`; })).join("")
        }</tbody></table>`
        : `<table class="data-table"><thead><tr><th>ユニット</th><th>移動前</th><th>移動後</th></tr></thead><tbody>${
          list.map((m) => `<tr data-nid="${escapeHtml(m.new_id)}"><td><code>${escapeHtml(m.new_id)}</code></td><td><code>${escapeHtml(m.old_parent || m.old_id)}</code></td><td><code>${escapeHtml(m.new_parent)}</code></td></tr>`).join("")
        }</tbody></table>`;
      return;
    }
    if (viewKey.endsWith("edges")) {
      const list = LAST_DIFF[viewKey] || [];
      if (!list.length) {
        wrap.innerHTML = '<div class="empty-hint">該当する差分エッジはありません。</div>';
        return;
      }
      wrap.innerHTML = `<table class="data-table"><thead><tr><th>Source</th><th>Target</th><th>Type</th></tr></thead><tbody>${
        list.map((e) => `<tr data-nid="${escapeHtml(e.source)}"><td><code>${escapeHtml(e.source)}</code></td><td><code>${escapeHtml(e.target)}</code></td><td>${escapeHtml(e.type)}</td></tr>`).join("")
      }</tbody></table>`;
    } else {
      const list = LAST_DIFF[viewKey] || [];
      if (!list.length) {
        wrap.innerHTML = '<div class="empty-hint">該当する差分ノードはありません。</div>';
        return;
      }
      wrap.innerHTML = `<table class="data-table"><thead><tr><th>ノードID</th></tr></thead><tbody>${
        list.map((n) => `<tr data-nid="${escapeHtml(n)}"><td><code>${escapeHtml(n)}</code></td></tr>`).join("")
      }</tbody></table>`;
    }
  }

  // DA VALIDATOR
  async function refreshDaPreview() {
    const warnOnly = $("#daWarningsOnly").checked ? "1" : "0";
    const wrap = $("#daTableWrap");
    try {
      const res = await apiFetch(`/api/da/preview?warnings_only=${warnOnly}`);
      const st = res.stats;
      $("#daKpiGrid").innerHTML = `
        <div class="kpi-card"><div>総DAユニット数</div><div class="kpi-num">${st.total_units}</div></div>
        <div class="kpi-card ${st.warning_rows ? "kpi-warn" : "kpi-ok"}"><div>警告あり行数</div><div class="kpi-num">${st.warning_rows}</div></div>
        <div class="kpi-card ${st.over30b_count ? "kpi-danger" : "kpi-ok"}"><div>30バイト超過</div><div class="kpi-num">${st.over30b_count}</div></div>
        <div class="kpi-card ${st.wait_warning_count ? "kpi-warn" : ""}"><div>待ち合わせ要確認</div><div class="kpi-num">${st.wait_warning_count}</div></div>
      `;
      const headers = res.headers || [];
      const bodyRows = res.rows || [];
      if (!bodyRows.length) {
        wrap.innerHTML = '<div class="empty-hint">表示対象のDA行はありません。</div>';
        return;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>`;
      const tbody = `<tbody>${bodyRows.map((r) => {
        const hasWarn = (r[r.length - 1] || "").trim().length > 0;
        return `<tr class="${hasWarn ? "row-warn" : ""}">${r.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`;
      }).join("")}</tbody>`;
      wrap.innerHTML = `<table class="data-table">${thead}${tbody}</table>`;
    } catch (err) {
      wrap.innerHTML = `<div class="empty-hint">${escapeHtml(err.message)}</div>`;
    }
  }

  async function exportDaFiles() {
    try {
      const res = await postWithOutputGuard("/api/da/export", { out_dir: $("#convOutDir").value.trim() || "" });
      const box = $("#daExportLinks");
      box.innerHTML = "";
      const a1 = document.createElement("a");
      a1.className = "out-pill";
      a1.href = downloadUrl(res.xlsx_download);
      a1.textContent = "da_definitions.xlsx をダウンロード";
      const a2 = document.createElement("a");
      a2.className = "out-pill";
      a2.href = downloadUrl(res.csv_download);
      a2.textContent = "da_definitions.csv";
      box.appendChild(a1);
      box.appendChild(a2);
    } catch (err) {
      alert("DA出力エラー: " + err.message);
    }
  }

  // COLUMN MAPPING MODAL
  const NET_FIELDS = ["network_id", "network_name", "group", "schedule", "preceding_nets", "comment"];
  const JOB_FIELDS = ["network_id", "job_id", "job_name", "job_type", "command", "host", "preceding_jobs", "recovery_flag", "comment"];

  function populateMappingSelects(netHeaders, jobHeaders) {
    const buildRows = (containerSel, fields, headers) => {
      const el = $(containerSel);
      el.innerHTML = "";
      for (const f of fields) {
        const lbl = document.createElement("label");
        lbl.textContent = f;
        const sel = document.createElement("select");
        sel.dataset.field = f;
        sel.innerHTML = '<option value="">（既定エイリアスを使用）</option>';
        for (const h of headers) {
          const opt = document.createElement("option");
          opt.value = h;
          opt.textContent = h;
          sel.appendChild(opt);
        }
        el.appendChild(lbl);
        el.appendChild(sel);
      }
    };
    buildRows("#mapNetFields", NET_FIELDS, netHeaders);
    buildRows("#mapJobFields", JOB_FIELDS, jobHeaders);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function init() {
    VIEWER = new SvgTopologyViewer($("#topoSvg"), {
      onSelectNode: (nid) => selectNode(nid, { center: false }),
      onOpenNet: async (netId) => {
        await showL2(netId);
        await selectNode(netId);
      },
      onOpenNested: (rootId) => showNested(rootId),
      onZoomChange: (s) => {
        $("#zoomPct").textContent = Math.round(s * 100) + "%";
      },
    }, $("#minimapSvg"));

    let AVAILABLE_SAMPLES = new Set(["jp1", "jp1-da", "aauto", "demo-1200"]);
    try {
      const h = await apiFetch("/api/health");
      HAS_TKINTER = Boolean(h.has_tkinter);
      if (!HAS_TKINTER) {
        $$(".browse-btn").forEach((b) => { b.style.display = "none"; });
      }
      if (Array.isArray(h.samples_available)) {
        AVAILABLE_SAMPLES = new Set(h.samples_available);
        $$(".load-sample-btn, .load-sample-go").forEach((b) => {
          const s = b.dataset.sample;
          if (s && !AVAILABLE_SAMPLES.has(s)) {
            b.disabled = true;
            b.title = "サンプルディレクトリが見つからない環境（pipインストール等）では利用できません";
          }
        });
      }
    } catch (err) {
      $("#convertLogs").textContent = "ローカルサーバー接続エラー: " + err.message;
    }

    $$(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $("#newWindowBtn").addEventListener("click", () => openWorkspaceWindow(`w${Date.now().toString(36)}`));
    if (SYNC) {
      SYNC.onmessage = (ev) => {
        const m = ev.data || {};
        if (m.type === "jump") {
          if (m.targetWs === WS && m.nodeId) focusNodeFromOtherWindow(m.nodeId);
          return;
        }
        if (m.ws !== WS && m.nodeId && $("#chkSyncSelect")?.checked) focusNodeFromOtherWindow(m.nodeId);
      };
    }
    try {
      const st = await apiFetch("/api/graph/summary");
      if (st.loaded) {
        updateLoadedBadge(st.summary);
        switchTab("explorer");
        await refreshExplorerData();
        if (URL_PARAMS.get("view") === "nested") await showNested(null);
        if (URL_PARAMS.get("focus")) await focusNodeFromOtherWindow(URL_PARAMS.get("focus"));
      }
    } catch { /* empty workspace */ }
    $("#toggleConvertGuide").addEventListener("click", () => {
      const body = $("#convertGuideBanner .guide-banner-body");
      const hidden = body.style.display === "none";
      body.style.display = hidden ? "flex" : "none";
      $("#toggleConvertGuide").textContent = hidden ? "閉じる" : "開く";
    });

    $$('input[name="convSource"]').forEach((r) => r.addEventListener("change", updateSourceFields));
    setupDropzone("#dropPrimary", "#filePrimary", "#inputPrimaryPath");
    setupDropzone("#dropJobs", "#fileJobs", "#inputJobsPath");

    $$(".browse-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        let res;
        try {
          res = await apiFetch("/api/browse", { method: "POST", body: JSON.stringify({ mode: b.dataset.mode }) });
        } catch (err) {
          alert(err.message);
          return;
        }
        if (res.path) {
          $(`#${b.dataset.target}`).value = res.path;
          $(`#${b.dataset.target}`).dispatchEvent(new Event("input"));
          if (b.dataset.target === "inputPrimaryPath" && getSelectedSource() === "jp1-da") await refreshSheets();
        }
      });
    });

    $("#refreshSheetsBtn").addEventListener("click", refreshSheets);
    $("#quickSampleBtn").addEventListener("click", () => {
      const target = AVAILABLE_SAMPLES.has("aauto") ? "aauto" : "demo-1200";
      loadSample(target, true);
    });
    $$(".load-sample-btn").forEach((b) => b.addEventListener("click", () => loadSample(b.dataset.sample, false)));
    $$(".load-sample-go").forEach((b) => b.addEventListener("click", () => loadSample(b.dataset.sample, true)));

    $("#runConvertBtn").addEventListener("click", runConvert);
    $("#goExplorerBtn").addEventListener("click", () => switchTab("explorer"));
    $("#openOutFolderBtn").addEventListener("click", async () => {
      if (CURRENT_OUT_DIR) await apiFetch("/api/open-folder", { method: "POST", body: JSON.stringify({ path: CURRENT_OUT_DIR }) });
    });

    // Explorer controls
    let searchTimer = null;
    $("#treeSearch").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(loadTree, 180);
    });
    $$("#filterChips .chip").forEach((c) => {
      c.addEventListener("click", () => {
        CURRENT_TREE_FILTER = c.dataset.filter;
        $$("#filterChips .chip").forEach((x) => x.classList.toggle("active", x === c));
        loadTree();
      });
    });
    $("#btnViewL1").addEventListener("click", () => showL1());
    $("#btnViewNested").addEventListener("click", () => showNested());
    $("#btnViewParentNet").addEventListener("click", () => {
      if (CURRENT_PARENT_NET_ID) showL2(CURRENT_PARENT_NET_ID);
    });
    $("#expHideRecovery").addEventListener("change", () => {
      if (CURRENT_VIEW.mode !== "l1") rerenderCurrentView();
    });
    $("#expHideDeprecated")?.addEventListener("change", () => {
      loadTree();
      rerenderCurrentView();
    });
    $("#impactMode").addEventListener("change", applyImpactIfActive);
    $("#chkFocusImpact").addEventListener("change", applyImpactIfActive);
    $("#btnFitFocus").addEventListener("click", () => {
      if (LAST_IMPACT) {
        const ids = [
          LAST_IMPACT.node_id,
          ...(LAST_IMPACT.upstream_nodes || []),
          ...(LAST_IMPACT.downstream_nodes || []),
          ...(LAST_IMPACT.affected_nets || []),
        ];
        VIEWER.fitToNodes(ids);
      } else if (CURRENT_NODE_ID) {
        VIEWER.centerOnNode(CURRENT_NODE_ID);
      } else {
        VIEWER.fitToView();
      }
    });
    $("#btnZoomIn").addEventListener("click", () => VIEWER.zoomBy(1.2));
    $("#btnZoomOut").addEventListener("click", () => VIEWER.zoomBy(0.83));
    $("#btnZoom100").addEventListener("click", () => VIEWER.resetZoom100());
    $("#btnZoomFit").addEventListener("click", () => VIEWER.fitToView());

    document.addEventListener("keydown", (e) => {
      if (!$("#tab-explorer").classList.contains("active")) return;
      const tag = (e.target?.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "ArrowLeft") { e.preventDefault(); VIEWER.panBy(100, 0); }
      else if (e.key === "ArrowRight") { e.preventDefault(); VIEWER.panBy(-100, 0); }
      else if (e.key === "ArrowUp") { e.preventDefault(); VIEWER.panBy(0, 100); }
      else if (e.key === "ArrowDown") { e.preventDefault(); VIEWER.panBy(0, -100); }
      else if (e.key === "+" || e.key === "=") { VIEWER.zoomBy(1.2); }
      else if (e.key === "-") { VIEWER.zoomBy(0.83); }
      else if (e.key === "0") { VIEWER.resetZoom100(); }
    });

    $("#btnToggleMermaid").addEventListener("click", () => {
      const mPanel = $("#mermaidPanel");
      const showM = mPanel.style.display === "none";
      mPanel.style.display = showM ? "flex" : "none";
      $("#svgViewport").style.display = showM ? "none" : "block";
      $("#btnToggleMermaid").textContent = showM ? "SVG図表示" : "Mermaid表示";
    });
    $("#copyMermaidBtn").addEventListener("click", async () => {
      await navigator.clipboard.writeText($("#mermaidCodeBox").textContent || "");
      $("#copyMermaidBtn").textContent = "コピーしました";
      setTimeout(() => { $("#copyMermaidBtn").textContent = "クリップボードへコピー"; }, 1500);
    });

    // Diff controls
    $("#diffOldMode").addEventListener("change", () => { $("#diffOldFileBox").style.display = $("#diffOldMode").value === "file" ? "block" : "none"; });
    $("#diffNewMode").addEventListener("change", () => { $("#diffNewFileBox").style.display = $("#diffNewMode").value === "file" ? "block" : "none"; });
    $$(".diff-file-pick").forEach((inp) => inp.addEventListener("change", async () => {
      const f = inp.files?.[0];
      if (f) {
        await uploadBrowserFile(f, inp.dataset.target);
        $(inp.dataset.target).dispatchEvent(new Event("input"));
      }
    }));
    // Diff: pick the input type from the chosen file's extension (the default "ir" would fail on a CSV).
    for (const side of ["Old", "New"]) {
      $(`#diff${side}Input`).addEventListener("input", () => {
        const ext = ($(`#diff${side}Input`).value.split(".").pop() || "").toLowerCase();
        const guess = { json: "ir", ajs: "jp1", txt: "jp1", xlsx: "jp1-da", xlsm: "jp1-da", csv: "aauto" }[ext];
        if (guess) $(`#diff${side}Source`).value = guess;
        updateDiffJobsVisibility(side);
        refreshDiffSheets(side);
      });
      $(`#diff${side}Source`).addEventListener("change", () => updateDiffJobsVisibility(side));
      updateDiffJobsVisibility(side);
    }
    $("#fileDiffMap").addEventListener("change", async () => {
      const f = $("#fileDiffMap").files?.[0];
      if (f) await uploadBrowserFile(f, "#diffIdMapPath");
    });
    $("#runDiffBtn").addEventListener("click", runDiff);
    $("#historyRefreshBtn").addEventListener("click", refreshHistory);
    $("#historyCompareBtn").addEventListener("click", compareHistory);
    $("#historyFilter").addEventListener("input", renderHistory);
    $("#historyKind").addEventListener("change", renderHistory);
    $("#historyPinnedOnly").addEventListener("change", renderHistory);
    $("#historyCleanupBtn").addEventListener("click", cleanupHistory);
    $$("#diffTabs button").forEach((b) => b.addEventListener("click", () => renderDiffTable(b.dataset.diffview)));

    // DA controls
    $("#daWarningsOnly").addEventListener("change", refreshDaPreview);
    $("#refreshDaBtn").addEventListener("click", refreshDaPreview);
    $("#exportDaBtn").addEventListener("click", exportDaFiles);

    // Mapping Modal
    $("#openMappingModalBtn").addEventListener("click", () => {
      populateMappingSelects([], []);
      $("#mappingModal").style.display = "flex";
    });
    $("#closeMappingModal").addEventListener("click", () => { $("#mappingModal").style.display = "none"; });
    $("#scanCsvHeadersBtn").addEventListener("click", async () => {
      const p1 = $("#inputPrimaryPath").value.trim();
      const p2 = $("#inputJobsPath").value.trim() || p1;
      if (!p1) { alert("先にCSVファイルを指定してください。"); return; }
      try {
        const r1 = await apiFetch("/api/csv-headers", { method: "POST", body: JSON.stringify({ path: p1, encoding: $("#convEncoding").value }) });
        const r2 = p2 === p1 ? r1 : await apiFetch("/api/csv-headers", { method: "POST", body: JSON.stringify({ path: p2, encoding: $("#convEncoding").value }) });
        populateMappingSelects(r1.headers || [], r2.headers || []);
        $("#csvScanStatus").textContent = `読取完了 (Net: ${(r1.headers || []).length}列 / Job: ${(r2.headers || []).length}列)`;
      } catch (err) {
        $("#csvScanStatus").textContent = "エラー: " + err.message;
      }
    });
    $("#saveMappingBtn").addEventListener("click", async () => {
      const mapping = { networks: {}, jobs: {} };
      $$("#mapNetFields select").forEach((s) => { if (s.value) mapping.networks[s.dataset.field] = [s.value]; });
      $$("#mapJobFields select").forEach((s) => { if (s.value) mapping.jobs[s.dataset.field] = [s.value]; });
      const res = await apiFetch("/api/save-mapping", { method: "POST", body: JSON.stringify({ mapping }) });
      $("#inputMappingPath").value = res.path;
      $("#mappingModal").style.display = "none";
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
