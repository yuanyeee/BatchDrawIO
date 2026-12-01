/* Pure JS offline SVG Topology Viewer with pan, zoom, drilldown, and impact highlighting */

class SvgTopologyViewer {
  constructor(svgEl, callbacks, minimapEl = null) {
    this.svg = svgEl;
    this.minimap = minimapEl;
    this.cb = callbacks || {};
    this.scale = 1;
    this.tx = 20;
    this.ty = 20;
    this.pointerDown = false;
    this.dragging = false;
    this.justDragged = false;
    this.downPos = { x: 0, y: 0 };
    this.dragStart = { x: 0, y: 0 };
    this.contentBounds = { width: 1000, height: 600 };
    this.nodeBoxes = [];
    this.impactState = null;
    this.selectedId = null;

    this.rootG = document.createElementNS("http://www.w3.org/2000/svg", "g");
    this.defs = document.createElementNS("http://www.w3.org/2000/svg", "defs");
    this._initMarkers();
    this.svg.appendChild(this.defs);
    this.svg.appendChild(this.rootG);
    this._bindPanZoom();
    if (this.minimap) this._bindMinimap();
  }

  _initMarkers() {
    const colors = [
      ["arrow-normal", "#475569"],
      ["arrow-recovery", "#b85450"],
      ["arrow-cond", "#d97706"],
      ["arrow-cross", "#0066cc"],
      ["arrow-impact", "#dc2626"],
      ["arrow-impact-up", "#d97706"],
      ["arrow-impact-down", "#dc2626"],
      ["arrow-diff-added", "#1e8449"],
      ["arrow-diff-removed", "#c0392b"],
    ];
    for (const [id, color] of colors) {
      const m = document.createElementNS("http://www.w3.org/2000/svg", "marker");
      m.setAttribute("id", id);
      m.setAttribute("viewBox", "0 0 10 10");
      m.setAttribute("refX", "9");
      m.setAttribute("refY", "5");
      m.setAttribute("markerWidth", "7");
      m.setAttribute("markerHeight", "7");
      m.setAttribute("orient", "auto-start-reverse");
      const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      p.setAttribute("d", "M 0 1 L 10 5 L 0 9 z");
      p.setAttribute("fill", color);
      m.appendChild(p);
      this.defs.appendChild(m);
    }
  }

  _bindPanZoom() {
    this.svg.addEventListener("mousedown", (e) => {
      if (e.button !== 0 && e.button !== 1) return;
      this.pointerDown = true;
      this.dragging = false;
      this.downPos = { x: e.clientX, y: e.clientY };
      this.dragStart = { x: e.clientX - this.tx, y: e.clientY - this.ty };
    });
    window.addEventListener("mousemove", (e) => {
      if (!this.pointerDown) return;
      const dist = Math.hypot(e.clientX - this.downPos.x, e.clientY - this.downPos.y);
      if (!this.dragging && dist >= 5) {
        this.dragging = true;
        this.svg.style.cursor = "grabbing";
      }
      if (this.dragging) {
        this.tx = e.clientX - this.dragStart.x;
        this.ty = e.clientY - this.dragStart.y;
        this._applyTransform();
      }
    });
    window.addEventListener("mouseup", () => {
      if (this.dragging) {
        this.justDragged = true;
        setTimeout(() => { this.justDragged = false; }, 0);
      }
      this.pointerDown = false;
      this.dragging = false;
      this.svg.style.cursor = "";
    });
    this.svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.14 : 0.88;
      this.zoomBy(factor, e.offsetX, e.offsetY);
    }, { passive: false });
  }

  _bindMinimap() {
    let miniDragging = false;
    const jumpToPointer = (e) => {
      const rect = this.minimap.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const rx = (e.clientX - rect.left) / rect.width;
      const ry = (e.clientY - rect.top) / rect.height;
      const wx = rx * Math.max(200, this.contentBounds.width);
      const wy = ry * Math.max(200, this.contentBounds.height);
      const vw = this.svg.clientWidth || 800;
      const vh = this.svg.clientHeight || 500;
      this.tx = vw / 2 - wx * this.scale;
      this.ty = vh / 2 - wy * this.scale;
      this._applyTransform();
    };
    this.minimap.addEventListener("mousedown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      miniDragging = true;
      jumpToPointer(e);
    });
    window.addEventListener("mousemove", (e) => {
      if (miniDragging) jumpToPointer(e);
    });
    window.addEventListener("mouseup", () => { miniDragging = false; });
  }

  _applyTransform() {
    this.rootG.setAttribute("transform", `translate(${this.tx}, ${this.ty}) scale(${this.scale})`);
    if (this.cb.onZoomChange) this.cb.onZoomChange(this.scale);
    this._updateMinimapViewport();
  }

  panBy(dx, dy) {
    this.tx += dx;
    this.ty += dy;
    this._applyTransform();
  }

  resetZoom100() {
    const cx = (this.svg.clientWidth || 800) / 2;
    const cy = (this.svg.clientHeight || 500) / 2;
    this.zoomBy(1 / this.scale, cx, cy);
  }

  zoomBy(factor, cx, cy) {
    const next = Math.max(0.1, Math.min(3.5, this.scale * factor));
    const ratio = next / this.scale;
    const x = cx ?? this.svg.clientWidth / 2;
    const y = cy ?? this.svg.clientHeight / 2;
    this.tx = x - (x - this.tx) * ratio;
    this.ty = y - (y - this.ty) * ratio;
    this.scale = next;
    this._applyTransform();
  }

  fitToView() {
    const vw = this.svg.clientWidth || 800;
    const vh = this.svg.clientHeight || 500;
    const bw = Math.max(200, this.contentBounds.width);
    const bh = Math.max(200, this.contentBounds.height);
    const s = Math.min(1.2, Math.min((vw - 40) / bw, (vh - 60) / bh));
    this.scale = Math.max(0.1, s);
    this.tx = 20;
    this.ty = 20;
    this._applyTransform();
  }

  fitToNodes(nodeIds) {
    const idSet = new Set(nodeIds || []);
    const targets = this.nodeBoxes.filter((n) => idSet.has(n.id));
    if (!targets.length) {
      this.fitToView();
      return;
    }
    const minX = Math.min(...targets.map((n) => n.x));
    const minY = Math.min(...targets.map((n) => n.y));
    const maxX = Math.max(...targets.map((n) => n.x + n.width));
    const maxY = Math.max(...targets.map((n) => n.y + n.height));
    const vw = this.svg.clientWidth || 800;
    const vh = this.svg.clientHeight || 500;
    const bw = Math.max(120, maxX - minX + 80);
    const bh = Math.max(100, maxY - minY + 100);
    this.scale = Math.max(0.15, Math.min(1.15, Math.min(vw / bw, vh / bh)));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    this.tx = vw / 2 - cx * this.scale;
    this.ty = (vh - 28) / 2 - cy * this.scale;
    this._applyTransform();
  }

  getViewport() {
    return { scale: this.scale, tx: this.tx, ty: this.ty };
  }

  setViewport(vp) {
    if (!vp) return;
    this.scale = vp.scale;
    this.tx = vp.tx;
    this.ty = vp.ty;
    this._applyTransform();
  }

  isNodeInViewport(nodeId) {
    const box = this.nodeBoxes.find((n) => n.id === nodeId);
    if (!box) return false;
    const vw = this.svg.clientWidth || 800;
    const vh = this.svg.clientHeight || 500;
    const sx = (box.x + box.width / 2) * this.scale + this.tx;
    const sy = (box.y + box.height / 2) * this.scale + this.ty;
    return sx >= 20 && sx <= vw - 20 && sy >= 20 && sy <= vh - 36;
  }

  centerOnNode(nodeId) {
    const box = this.nodeBoxes.find((n) => n.id === nodeId);
    if (!box) return;
    if (this.scale < 0.7) this.scale = 0.85;
    const vw = this.svg.clientWidth || 800;
    const vh = this.svg.clientHeight || 500;
    const cx = box.x + box.width / 2;
    const cy = box.y + box.height / 2;
    this.tx = vw / 2 - cx * this.scale;
    this.ty = (vh - 28) / 2 - cy * this.scale;
    this._applyTransform();
  }

  _renderMinimap() {
    if (!this.minimap) return;
    const bw = Math.max(200, this.contentBounds.width);
    const bh = Math.max(200, this.contentBounds.height);
    this.minimap.setAttribute("viewBox", `0 0 ${bw} ${bh}`);
    this.minimap.innerHTML = "";

    const up = new Set(this.impactState?.upstream_nodes || []);
    const down = new Set(this.impactState?.downstream_nodes || []);
    const upNets = new Set(this.impactState?.upstream_nets || []);
    const downNets = new Set(this.impactState?.downstream_nets || []);
    const activeNets = new Set(this.impactState?.affected_nets || []);
    const startRoot = this.impactState?.start_root_net || null;
    const hasExactStart = this.impactState ? this.nodeBoxes.some((b) => b.id === this.impactState.node_id) : false;

    for (const n of this.nodeBoxes) {
      let fill = "#cbd5e1";
      if (this.impactState) {
        const isUp = up.has(n.id) || upNets.has(n.id);
        const isDown = down.has(n.id) || downNets.has(n.id);
        if (n.id === this.impactState.node_id || (!hasExactStart && startRoot && n.id === startRoot)) fill = "#1d4ed8";
        else if (isUp && isDown) fill = "#7c3aed";
        else if (isUp) fill = "#d97706";
        else if (isDown) fill = "#dc2626";
        else if (activeNets.has(n.id)) fill = "#94a3b8";
      } else if (n.id === this.selectedId) {
        fill = "#1d4ed8";
      }
      this.minimap.appendChild(this._el("rect", {
        x: n.x, y: n.y, width: Math.max(20, n.width), height: Math.max(14, n.height), fill,
      }));
    }

    this.minimapVpRect = this._el("rect", {
      fill: "rgba(29, 78, 216, 0.14)",
      stroke: "#1d4ed8",
      "stroke-width": Math.max(6, Math.round(bw / 100)),
    });
    this.minimap.appendChild(this.minimapVpRect);
    this._updateMinimapViewport();
  }

  _updateMinimapViewport() {
    if (!this.minimapVpRect) return;
    const vw = (this.svg.clientWidth || 800) / this.scale;
    const vh = (this.svg.clientHeight || 500) / this.scale;
    const vx = -this.tx / this.scale;
    const vy = -this.ty / this.scale;
    this.minimapVpRect.setAttribute("x", String(vx));
    this.minimapVpRect.setAttribute("y", String(vy));
    this.minimapVpRect.setAttribute("width", String(Math.max(20, vw)));
    this.minimapVpRect.setAttribute("height", String(Math.max(20, vh)));
  }

  _el(tag, attrs = {}) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined && v !== null) el.setAttribute(k, String(v));
    }
    return el;
  }

  // Generation diff (metadata.diff_status) colors, same palette as the draw.io diff page.
  _diffStyle(meta) {
    const st = meta && meta.diff_status;
    if (st === "added") return { fill: "#d5f5e3", stroke: "#1e8449", dash: null };
    if (st === "removed") return { fill: "#fadbd8", stroke: "#c0392b", dash: "6,3" };
    if (st === "changed") return { fill: "#fdebd0", stroke: "#d35400", dash: null };
    if (st === "moved") return { fill: "#d6eaf8", stroke: "#1f618d", dash: null };
    return null;
  }

  _diffTitle(meta) {
    if (!meta || !meta.diff_status || meta.diff_status === "same") return "";
    const label = { added: "追加", removed: "削除", changed: "変更", moved: "移動" }[meta.diff_status] || meta.diff_status;
    const extra = meta.diff_changes || (meta.diff_moved_from ? `移動前: ${meta.diff_moved_from}` : "");
    return `[差分: ${label}] ${extra}`.trim();
  }

  _isDeprecated(meta) {
    return Boolean(meta && (meta.old_master || meta.pending_delete));
  }

  _trunc(str, maxLen = 22) {
    if (!str) return "";
    return str.length > maxLen ? str.slice(0, maxLen - 1) + "…" : str;
  }

  setImpact(impact, selectedId) {
    this.impactState = impact;
    this.selectedId = selectedId;
    this._applyHighlightClasses();
    this._renderMinimap();
  }

  _applyHighlightClasses() {
    const allNodes = this.rootG.querySelectorAll("[data-node-id]");
    const allEdges = this.rootG.querySelectorAll("[data-edge-key]");
    if (!this.impactState) {
      allNodes.forEach((el) => {
        el.style.opacity = "1";
        const isSel = el.getAttribute("data-node-id") === this.selectedId;
        const box = el.querySelector(".node-box");
        if (box) {
          box.setAttribute("stroke", box.getAttribute("data-orig-stroke") || "#6c8ebf");
          box.setAttribute("stroke-width", isSel ? "3" : "1.5");
        }
      });
      allEdges.forEach((el) => {
        el.style.opacity = "1";
        el.setAttribute("stroke", el.getAttribute("data-orig-stroke") || "#475569");
        el.setAttribute("stroke-width", el.getAttribute("data-orig-stroke-width") || "1.6");
        el.setAttribute("marker-end", el.getAttribute("data-orig-marker") || "url(#arrow-normal)");
      });
      return;
    }

    const up = new Set(this.impactState.upstream_nodes || []);
    const down = new Set(this.impactState.downstream_nodes || []);
    const upNets = new Set(this.impactState.upstream_nets || []);
    const downNets = new Set(this.impactState.downstream_nets || []);
    const activeNets = new Set(this.impactState.affected_nets || []);
    const startRoot = this.impactState.start_root_net || null;
    const hasExactStart = this.nodeBoxes.some((b) => b.id === this.impactState.node_id);
    // Nested view: a frame (e.g. GROUP) that contains anything highlighted stays fully visible.
    const litFrames = new Set();
    if (this.nestedParents) {
      for (const id of [this.impactState.node_id, ...up, ...down, ...upNets, ...downNets, ...activeNets]) {
        let p = this.nestedParents.get(id);
        while (p && !litFrames.has(p)) { litFrames.add(p); p = this.nestedParents.get(p); }
      }
    }

    const edgeDirMap = new Map();
    for (const e of [...(this.impactState.highlight_edges || []), ...(this.impactState.l1_highlight_edges || [])]) {
      const k = `${e.source_id}->${e.target_id}`;
      const dir = e.direction || "down";
      const prev = edgeDirMap.get(k);
      if (!prev) edgeDirMap.set(k, dir);
      else if (prev !== dir) edgeDirMap.set(k, "both");
    }

    allNodes.forEach((el) => {
      const nid = el.getAttribute("data-node-id");
      const isStart = nid === this.impactState.node_id || (!hasExactStart && startRoot && nid === startRoot);
      const isUp = up.has(nid) || upNets.has(nid);
      const isDown = down.has(nid) || downNets.has(nid);
      const hit = isStart || isUp || isDown || activeNets.has(nid) || litFrames.has(nid);
      el.style.opacity = hit ? "1" : "0.2";
      const box = el.querySelector(".node-box");
      if (box) {
        if (isStart) {
          box.setAttribute("stroke", "#1d4ed8");
          box.setAttribute("stroke-width", "3.5");
        } else if (isUp && isDown) {
          box.setAttribute("stroke", "#7c3aed");
          box.setAttribute("stroke-width", "2.8");
        } else if (isUp) {
          box.setAttribute("stroke", "#d97706");
          box.setAttribute("stroke-width", "2.8");
        } else if (isDown) {
          box.setAttribute("stroke", "#dc2626");
          box.setAttribute("stroke-width", "2.8");
        } else {
          box.setAttribute("stroke", box.getAttribute("data-orig-stroke") || "#6c8ebf");
          box.setAttribute("stroke-width", "1.5");
        }
      }
    });

    allEdges.forEach((el) => {
      const key = el.getAttribute("data-edge-key");
      const dir = edgeDirMap.get(key);
      el.style.opacity = dir ? "1" : "0.15";
      if (dir) {
        const color = dir === "up" ? "#d97706" : dir === "both" ? "#7c3aed" : "#dc2626";
        const marker = dir === "up" ? "url(#arrow-impact-up)" : dir === "both" ? "url(#arrow-impact)" : "url(#arrow-impact-down)";
        el.setAttribute("stroke", color);
        el.setAttribute("stroke-width", "2.5");
        el.setAttribute("marker-end", marker);
      } else {
        el.setAttribute("stroke", el.getAttribute("data-orig-stroke") || "#475569");
        el.setAttribute("stroke-width", el.getAttribute("data-orig-stroke-width") || "1.6");
        el.setAttribute("marker-end", el.getAttribute("data-orig-marker") || "url(#arrow-normal)");
      }
    });
  }

  renderL1(data, opts = {}) {
    this.nestedParents = null;
    this.rootG.innerHTML = "";
    const containersLayer = this._el("g");
    const edgesLayer = this._el("g");
    const nodesLayer = this._el("g");
    this.rootG.appendChild(containersLayer);
    this.rootG.appendChild(edgesLayer);
    this.rootG.appendChild(nodesLayer);

    const posMap = {};
    let maxX = 400, maxY = 300;

    for (const grp of data.groups || []) {
      const g = this._el("g");
      g.appendChild(this._el("rect", {
        x: grp.x, y: grp.y, width: grp.width, height: grp.height, rx: 6,
        fill: "#f0f4f8", stroke: "#4a6fa5", "stroke-width": 1.5,
      }));
      g.appendChild(this._el("rect", {
        x: grp.x, y: grp.y, width: grp.width, height: 28, rx: 6,
        fill: "#dbeafe", stroke: "#4a6fa5", "stroke-width": 1,
      }));
      const txt = this._el("text", { x: grp.x + 10, y: grp.y + 18, "font-weight": "700", "font-size": 12, fill: "#1e3a8a" });
      txt.textContent = grp.name;
      g.appendChild(txt);
      containersLayer.appendChild(g);
      maxX = Math.max(maxX, grp.x + grp.width);
      maxY = Math.max(maxY, grp.y + grp.height);
    }

    const drawNodes = [...(data.nets || []), ...(data.externals || [])];
    for (const n of drawNodes) {
      posMap[n.id] = n;
      maxX = Math.max(maxX, n.x + n.width);
      maxY = Math.max(maxY, n.y + n.height);
      const isExt = n.node_type === "external";
      const isDep = this._isDeprecated(n.metadata);
      const strokeColor = isDep ? "#6b7280" : (isExt ? "#666" : "#9673a6");
      const fillColor = isDep ? "#e5e7eb" : (isExt ? "#f5f5f5" : "#e1d5e7");
      const dashArr = isDep ? "5,3" : (isExt ? "5,4" : null);
      const dl = this._diffStyle(n.metadata);
      const g = this._el("g", { "data-node-id": n.id, style: "cursor:pointer" });
      g.appendChild(this._el("rect", {
        class: "node-box",
        "data-orig-stroke": dl ? dl.stroke : strokeColor,
        x: n.x, y: n.y, width: n.width, height: n.height, rx: 6,
        fill: dl ? dl.fill : fillColor,
        stroke: dl ? dl.stroke : strokeColor,
        "stroke-width": dl ? 2.2 : 1.5,
        "stroke-dasharray": dl ? dl.dash : dashArr,
      }));
      const t1 = this._el("text", { x: n.x + n.width / 2, y: n.y + 24, "text-anchor": "middle", "font-size": 12, "font-weight": "700", fill: isDep ? "#374151" : "#1f2937" });
      t1.textContent = this._trunc(n.name, 20);
      g.appendChild(t1);
      const t2 = this._el("text", { x: n.x + n.width / 2, y: n.y + 42, "text-anchor": "middle", "font-size": 10.5, fill: isDep ? "#4b5563" : "#4b5563" });
      const cmt = (n.metadata?.comment || "").trim();
      const statusPrefix = isDep ? (n.metadata?.old_master ? "[旧マスタ] " : "[削除まち] ") : "";
      t2.textContent = isExt
        ? "(External)"
        : (cmt ? `${statusPrefix}${this._trunc(cmt, isDep ? 12 : 16)} [${n.child_count || 0}]` : `${statusPrefix}Jobs: ${n.child_count || 0}`);
      g.appendChild(t2);
      if (cmt || isDep) {
        const titleEl = this._el("title");
        titleEl.textContent = [n.name, n.metadata?.status_label, cmt, n.metadata?.status_detail].filter(Boolean).join("\n");
        g.appendChild(titleEl);
      }

      g.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.justDragged) return;
        if (this.cb.onSelectNode) this.cb.onSelectNode(n.id);
      });
      if (!isExt) {
        g.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          if (this.justDragged) return;
          if (this.cb.onOpenNet) this.cb.onOpenNet(n.id);
        });
      }
      nodesLayer.appendChild(g);
    }

    this.nodeBoxes = drawNodes;
    const detourState = { horizLane: 0, vertLane: 0 };
    for (const e of data.edges || []) {
      const s = posMap[e.source_id];
      const t = posMap[e.target_id];
      if (!s || !t) continue;
      this._drawEdge(s, t, e, drawNodes, detourState, 36, edgesLayer);
    }

    this.contentBounds = { width: maxX + 60, height: maxY + 60 };
    this._renderMinimap();
    if (opts && opts.restoreViewport) {
      this.setViewport(opts.restoreViewport);
    } else {
      this.fitToView();
    }
    this._applyHighlightClasses();
  }

  renderL2(data) {
    this.nestedParents = null;
    this.rootG.innerHTML = "";
    const containersLayer = this._el("g");
    const edgesLayer = this._el("g");
    const nodesLayer = this._el("g");
    this.rootG.appendChild(containersLayer);
    this.rootG.appendChild(edgesLayer);
    this.rootG.appendChild(nodesLayer);

    const net = data.net;
    const netDep = this._isDeprecated(net.metadata);
    let maxX = net.x + net.width, maxY = net.y + net.height;

    const cg = this._el("g");
    cg.appendChild(this._el("rect", {
      x: net.x, y: net.y, width: net.width, height: net.height, rx: 6,
      fill: netDep ? "#f3f4f6" : "#f8fafc",
      stroke: netDep ? "#6b7280" : "#4a6fa5",
      "stroke-width": 1.5,
      "stroke-dasharray": netDep ? "6,3" : null,
    }));
    cg.appendChild(this._el("rect", {
      x: net.x, y: net.y, width: net.width, height: 28, rx: 6,
      fill: netDep ? "#d1d5db" : "#dbeafe",
      stroke: netDep ? "#6b7280" : "#4a6fa5",
      "stroke-width": 1,
    }));
    const ct = this._el("text", { x: net.x + 12, y: net.y + 18, "font-weight": "700", "font-size": 12.5, fill: netDep ? "#374151" : "#1e3a8a" });
    const netComment = (net.metadata?.comment || "").trim();
    const depBannerPrefix = netDep ? `【${net.metadata?.status_label || "旧マスタ"}】 ` : "";
    if (netComment) {
      ct.textContent = `${depBannerPrefix}${net.name} (${netComment})`;
    } else if (net.id && net.id !== net.name) {
      ct.textContent = `${depBannerPrefix}${net.name} (${net.id})`;
    } else {
      ct.textContent = `${depBannerPrefix}${net.name}`;
    }
    cg.appendChild(ct);
    containersLayer.appendChild(cg);

    const posMap = { [net.id]: net };  // net-level dependencies attach to the container frame
    const allNodes = [...(data.nodes || []), ...(data.external_nodes || [])];
    for (const n of allNodes) {
      posMap[n.id] = n;
      maxX = Math.max(maxX, n.x + n.width);
      maxY = Math.max(maxY, n.y + n.height);

      const nDep = netDep || this._isDeprecated(n.metadata);
      let fill = "#dae8fc", stroke = "#6c8ebf", dash = null;
      if (nDep) { fill = "#e5e7eb"; stroke = "#6b7280"; dash = "5,3"; }
      else if (n.node_type === "net") { fill = "#e1d5e7"; stroke = "#9673a6"; }
      else if (n.node_type === "recovery") { fill = "#f8cecc"; stroke = "#b85450"; dash = "5,3"; }
      else if (n.node_type === "condition") { fill = "#fff2cc"; stroke = "#d6b656"; }
      else if (n.node_type === "external") { fill = "#f5f5f5"; stroke = "#666666"; dash = "5,4"; }
      const dl = this._diffStyle(n.metadata);
      if (dl) ({ fill, stroke, dash } = dl);

      const g = this._el("g", { "data-node-id": n.id, style: "cursor:pointer" });
      g.appendChild(this._el("rect", {
        class: "node-box",
        "data-orig-stroke": stroke,
        x: n.x, y: n.y, width: n.width, height: n.height, rx: 7,
        fill, stroke, "stroke-width": 1.5, "stroke-dasharray": dash,
      }));
      const cmt = (n.metadata?.comment || "").trim();
      const host = (n.metadata?.host || "").trim();
      const t1 = this._el("text", { x: n.x + n.width / 2, y: n.y + 24, "text-anchor": "middle", "font-size": 12, "font-weight": "700", fill: nDep ? "#374151" : "#1f2937" });
      t1.textContent = this._trunc(n.name, 20);
      g.appendChild(t1);
      const t2 = this._el("text", { x: n.x + n.width / 2, y: n.y + 42, "text-anchor": "middle", "font-size": 10.5, fill: "#4b5563" });
      t2.textContent = n.node_type === "net"
        ? (cmt ? `${this._trunc(cmt, 16)} [${n.child_count || 0}]` : `SubNet: ${n.child_count || 0}`)
        : (cmt ? this._trunc(cmt, 20) : host);
      g.appendChild(t2);
      const titleEl = this._el("title");
      titleEl.textContent = [n.name, cmt, host, this._diffTitle(n.metadata)].filter(Boolean).join("\n");
      g.appendChild(titleEl);

      g.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.justDragged) return;
        if (this.cb.onSelectNode) this.cb.onSelectNode(n.id);
      });
      if (n.node_type === "net") {
        g.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          if (this.justDragged) return;
          if (this.cb.onOpenNet) this.cb.onOpenNet(n.id);
        });
      }
      nodesLayer.appendChild(g);
    }

    this.nodeBoxes = allNodes;
    const topFloorY = net.y + 34;
    const detourState = { horizLane: 0, vertLane: 0 };
    for (const e of data.edges || []) {
      const s = posMap[e.source_id];
      const t = posMap[e.target_id];
      if (!s || !t) continue;
      if (e.points && e.points.length >= 2) this._appendEdgePath(e.points, s, t, e, edgesLayer);
      else this._drawEdge(s, t, e, allNodes, detourState, topFloorY, edgesLayer);
    }

    this.contentBounds = { width: maxX + 60, height: maxY + 60 };
    this._renderMinimap();
    this.fitToView();
    this._applyHighlightClasses();
  }

  // Whole hierarchy as nested boxes; coordinates and edge routes come precomputed from the server.
  renderNested(data) {
    this.rootG.innerHTML = "";
    const containersLayer = this._el("g");
    const edgesLayer = this._el("g");
    const nodesLayer = this._el("g");
    this.rootG.appendChild(containersLayer);
    this.rootG.appendChild(edgesLayer);
    this.rootG.appendChild(nodesLayer);

    const containers = [...(data.containers || [])].sort((a, b) => a.depth - b.depth);
    for (const c of containers) {
      const isNet = c.node_type === "net";
      const dep = Boolean(c.deprecated);
      const dl = this._diffStyle(c.metadata);
      const stroke = dl ? dl.stroke : (dep ? "#6b7280" : (isNet ? "#9673a6" : "#4a6fa5"));
      const g = this._el("g", { "data-node-id": c.id, style: "cursor:pointer" });
      g.appendChild(this._el("rect", {
        class: "node-box", "data-orig-stroke": stroke,
        x: c.x, y: c.y, width: c.width, height: c.height, rx: 6,
        fill: dl ? dl.fill : (dep ? "#f3f4f6" : (isNet ? "#faf7fc" : "#f8fafc")),
        stroke, "stroke-width": dl ? 2.2 : 1.5, "stroke-dasharray": dl ? dl.dash : (dep ? "6,3" : null),
      }));
      g.appendChild(this._el("rect", {
        x: c.x, y: c.y, width: c.width, height: 28, rx: 6,
        fill: dep ? "#d1d5db" : (isNet ? "#e1d5e7" : "#dbeafe"), stroke, "stroke-width": 1,
      }));
      const cmt = (c.metadata?.comment || "").trim();
      const t = this._el("text", { x: c.x + 10, y: c.y + 18, "font-weight": "700", "font-size": 12, fill: dep ? "#374151" : "#1e3a8a" });
      t.textContent = this._trunc(cmt ? `${c.name} (${cmt})` : c.name, Math.max(8, Math.floor((c.width - 20) / 7)));
      g.appendChild(t);
      const titleEl = this._el("title");
      titleEl.textContent = [c.name, cmt, this._diffTitle(c.metadata), "ダブルクリックでこの範囲だけ表示"].filter(Boolean).join("\n");
      g.appendChild(titleEl);
      g.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.justDragged) return;
        if (this.cb.onSelectNode) this.cb.onSelectNode(c.id);
      });
      g.addEventListener("dblclick", (e) => {
        e.stopPropagation();
        if (this.justDragged) return;
        if (this.cb.onOpenNested) this.cb.onOpenNested(c.id);
      });
      containersLayer.appendChild(g);
    }

    const posMap = {};
    for (const c of containers) posMap[c.id] = c;
    for (const n of data.nodes || []) {
      posMap[n.id] = n;
      const nDep = Boolean(n.deprecated);
      let fill = "#dae8fc", stroke = "#6c8ebf", dash = null;
      if (nDep) { fill = "#e5e7eb"; stroke = "#6b7280"; dash = "5,3"; }
      else if (n.node_type === "net") { fill = "#e1d5e7"; stroke = "#9673a6"; }
      else if (n.node_type === "recovery") { fill = "#f8cecc"; stroke = "#b85450"; dash = "5,3"; }
      else if (n.node_type === "condition") { fill = "#fff2cc"; stroke = "#d6b656"; }
      else if (n.node_type === "external") { fill = "#f5f5f5"; stroke = "#666666"; dash = "5,4"; }
      const dl = this._diffStyle(n.metadata);
      if (dl) ({ fill, stroke, dash } = dl);
      const g = this._el("g", { "data-node-id": n.id, style: "cursor:pointer" });
      g.appendChild(this._el("rect", {
        class: "node-box", "data-orig-stroke": stroke,
        x: n.x, y: n.y, width: n.width, height: n.height, rx: 7,
        fill, stroke, "stroke-width": 1.5, "stroke-dasharray": dash,
      }));
      const cmt = (n.metadata?.comment || "").trim();
      const host = (n.metadata?.host || "").trim();
      const t1 = this._el("text", { x: n.x + n.width / 2, y: n.y + 26, "text-anchor": "middle", "font-size": 12, "font-weight": "700", fill: nDep ? "#374151" : "#1f2937" });
      t1.textContent = this._trunc(n.name, 22);
      g.appendChild(t1);
      const t2 = this._el("text", { x: n.x + n.width / 2, y: n.y + 44, "text-anchor": "middle", "font-size": 10.5, fill: "#4b5563" });
      t2.textContent = n.node_type === "external" ? "(External)" : (cmt ? this._trunc(cmt, 22) : host);
      g.appendChild(t2);
      const titleEl = this._el("title");
      titleEl.textContent = [n.name, cmt, host, this._diffTitle(n.metadata)].filter(Boolean).join("\n");
      g.appendChild(titleEl);
      g.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.justDragged) return;
        if (this.cb.onSelectNode) this.cb.onSelectNode(n.id);
      });
      nodesLayer.appendChild(g);
    }

    for (const e of data.edges || []) {
      const s = posMap[e.source_id];
      const t = posMap[e.target_id];
      if (!s || !t || !e.points || e.points.length < 2) continue;
      this._appendEdgePath(e.points, s, t, e, edgesLayer);
    }

    this.nodeBoxes = [...containers, ...(data.nodes || [])];
    this.nestedParents = new Map(this.nodeBoxes.map((b) => [b.id, b.parent_id]));
    this.contentBounds = { width: (data.width || 400) + 60, height: (data.height || 300) + 60 };
    this._renderMinimap();
    this.fitToView();
    this._applyHighlightClasses();
  }

  _roundedOrthoPath(pts, radius = 6) {
    if (pts.length < 2) return "";
    if (pts.length === 2) return `M ${pts[0][0]} ${pts[0][1]} L ${pts[1][0]} ${pts[1][1]}`;
    const cmds = [`M ${pts[0][0]} ${pts[0][1]}`];
    for (let i = 1; i < pts.length - 1; i++) {
      const [px, py] = pts[i - 1];
      const [cx, cy] = pts[i];
      const [nx, ny] = pts[i + 1];
      const d1 = Math.hypot(cx - px, cy - py);
      const d2 = Math.hypot(nx - cx, ny - cy);
      const r = Math.min(radius, d1 / 2, d2 / 2);
      if (r < 1) {
        cmds.push(`L ${cx} ${cy}`);
        continue;
      }
      const x1 = cx - ((cx - px) / d1) * r;
      const y1 = cy - ((cy - py) / d1) * r;
      const x2 = cx + ((nx - cx) / d2) * r;
      const y2 = cy + ((ny - cy) / d2) * r;
      cmds.push(`L ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}`);
    }
    const last = pts[pts.length - 1];
    cmds.push(`L ${last[0]} ${last[1]}`);
    return cmds.join(" ");
  }

  _drawEdge(s, t, e, allNodes, detourState, topFloorY, targetLayer) {
    const sx = s.x + s.width;
    const sy = s.y + s.height / 2;
    const tx = t.x;
    const ty = t.y + t.height / 2;

    let pts;
    if (tx >= sx + 10) {
      const sameRow = Math.abs(sy - ty) <= 28;
      const bandTop = Math.min(sy, ty) - 10;
      const bandBottom = Math.max(sy, ty) + 10;
      const obstacles = (allNodes || []).filter((obs) => (
        obs.id !== s.id
        && obs.id !== t.id
        && obs.x < tx - 4
        && (obs.x + obs.width) > sx + 4
        && obs.y <= bandBottom
        && (obs.y + obs.height) >= bandTop
      ));

      if (sameRow && obstacles.length > 0) {
        const lane = detourState ? detourState.horizLane++ : 0;
        const minObsY = Math.min(s.y, t.y, ...obstacles.map((o) => o.y));
        const maxObsY = Math.max(s.y + s.height, t.y + t.height, ...obstacles.map((o) => o.y + o.height));
        const upperY = minObsY - 18 - lane * 10;

        if (upperY >= topFloorY) {
          const sxTop = s.x + s.width / 2;
          const txTop = t.x + t.width / 2;
          pts = [[sxTop, s.y], [sxTop, upperY], [txTop, upperY], [txTop, t.y]];
        } else {
          const lowerY = maxObsY + 18 + lane * 10;
          const sxBot = s.x + s.width / 2;
          const txBot = t.x + t.width / 2;
          pts = [[sxBot, s.y + s.height], [sxBot, lowerY], [txBot, lowerY], [txBot, t.y + t.height]];
        }
      } else {
        const mx = (sx + tx) / 2;
        pts = Math.abs(sy - ty) < 1
          ? [[sx, sy], [tx, ty]]
          : [[sx, sy], [mx, sy], [mx, ty], [tx, ty]];
      }
    } else {
      // Vertical or backward routing
      const sx2 = s.x + s.width / 2;
      const sy2 = s.y + s.height;
      const tx2 = t.x + t.width / 2;
      const ty2 = t.y;
      const sameCol = Math.abs(sx2 - tx2) <= 30 && ty2 >= sy2 + 10;
      const bandLeft = Math.min(sx2, tx2) - 10;
      const bandRight = Math.max(sx2, tx2) + 10;
      const vObs = (allNodes || []).filter((obs) => (
        obs.id !== s.id
        && obs.id !== t.id
        && obs.y < ty2 - 4
        && (obs.y + obs.height) > sy2 + 4
        && obs.x <= bandRight
        && (obs.x + obs.width) >= bandLeft
      ));

      if (sameCol && vObs.length > 0) {
        const lane = detourState ? detourState.vertLane++ : 0;
        const maxObsX = Math.max(s.x + s.width, t.x + t.width, ...vObs.map((o) => o.x + o.width));
        const detourX = maxObsX + 18 + lane * 10;
        pts = [[s.x + s.width, sy], [detourX, sy], [detourX, ty], [t.x + t.width, ty]];
      } else if (ty2 >= sy2 + 10) {
        const my = (sy2 + ty2) / 2;
        pts = Math.abs(sx2 - tx2) < 1
          ? [[sx2, sy2], [tx2, ty2]]
          : [[sx2, sy2], [sx2, my], [tx2, my], [tx2, ty2]];
      } else {
        const loopY = Math.max(s.y + s.height, t.y + t.height) + 22;
        pts = [[sx2, sy2], [sx2, loopY], [tx2, loopY], [tx2, t.y + t.height]];
      }
    }

    this._appendEdgePath(pts, s, t, e, targetLayer);
  }

  _appendEdgePath(pts, s, t, e, targetLayer) {
    const d = this._roundedOrthoPath(pts, 6);
    const edgeDep = Boolean(e.deprecated || this._isDeprecated(s.metadata) || this._isDeprecated(t.metadata));
    let stroke = "#475569", marker = "url(#arrow-normal)", dash = null, width = "1.6";
    if (edgeDep) { stroke = "#9ca3af"; marker = "url(#arrow-normal)"; dash = "4,3"; width = "1.5"; }
    else if (e.edge_type === "recovery") { stroke = "#b85450"; marker = "url(#arrow-recovery)"; dash = "5,3"; }
    else if (e.edge_type === "cond") { stroke = "#d97706"; marker = "url(#arrow-cond)"; dash = "4,3"; }
    else if (e.edge_type === "cross_net") { stroke = "#0066cc"; marker = "url(#arrow-cross)"; width = "2"; }
    const edgeDiff = e.metadata && e.metadata.diff_status;
    if (edgeDiff === "added") { stroke = "#1e8449"; marker = "url(#arrow-diff-added)"; dash = null; width = "2.2"; }
    else if (edgeDiff === "removed") { stroke = "#c0392b"; marker = "url(#arrow-diff-removed)"; dash = "6,3"; width = "2.2"; }
    else if (edgeDiff === "changed") { stroke = "#d35400"; marker = "url(#arrow-cond)"; dash = null; width = "2.2"; }

    const p = this._el("path", {
      "data-edge-key": `${e.source_id}->${e.target_id}`,
      "data-orig-stroke": stroke,
      "data-orig-stroke-width": width,
      "data-orig-marker": marker,
      d, fill: "none", stroke, "stroke-width": width, "stroke-dasharray": dash, "marker-end": marker,
    });
    (targetLayer || this.rootG).appendChild(p);
  }
}
