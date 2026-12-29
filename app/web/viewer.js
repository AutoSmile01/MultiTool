(() => {
  const MT = window.MT;
  const $ = MT.$;

  const vState = {
    mode: "ab", // ab | flipbook
    compareMode: "wipe", // wipe | side | diff
    blinkSlot: null, // null | "A" | "B"
    channel: "rgb", // rgb | alpha | luma
    toneMap: "reinhard", // reinhard | clamp
    zoom: 1.0, // 0.05 .. 8.0
    fitMode: true,
    panX: 0,
    panY: 0,
    splitPos: 0.5, // 0 .. 1

    // A/B slots
    slotA: null, // { meta, img, processed: { rgb, alpha, luma } }
    slotB: null,
    diffCanvas: null,
    diffKey: "",
    slotGenA: 0,
    slotGenB: 0,
    recentImages: [], // [{ name, path, width, height, format, size_label }]

    // Flipbook state
    seq: null,
    seqGen: 0,
    curIndex: 0,
    playing: false,
    loop: true,
    fps: 24,
    rafId: null,
    lastFrameTs: 0,
    frameCache: new Map(), // url -> { url, img, processed, bytes, loading, failed }
    scrubbing: false,
    draggingCanvas: false,
    draggingDivider: false,
    dragStartX: 0,
    dragStartY: 0,
    panStartX: 0,
    panStartY: 0,
  };

  const MIN_ZOOM = 0.05;
  const MAX_ZOOM = 8.0;
  const MAX_FRAME_CACHE = 96;
  const MAX_FRAME_CACHE_BYTES = 256 * 1024 * 1024;

  function getUiZoom() {
    const raw = getComputedStyle(document.documentElement).getPropertyValue("--ui-zoom");
    const z = parseFloat(raw);
    return Number.isFinite(z) && z > 0 ? Math.max(0.5, z) : 1.0;
  }

  function getStageCssSize(el) {
    const uiZoom = getUiZoom();
    const rect = el.getBoundingClientRect();
    const cssW = Math.max(1, Math.floor(el.clientWidth || (rect.width ? rect.width / uiZoom : 1)));
    const cssH = Math.max(1, Math.floor(el.clientHeight || (rect.height ? rect.height / uiZoom : 1)));
    const dpr = Math.min(3, (window.devicePixelRatio || 1) * uiZoom);
    return { cssW, cssH, uiZoom, dpr };
  }

  function estimateEntryBytes(entry) {
    if (!entry || !entry.img || entry.img.naturalWidth <= 0 || entry.img.naturalHeight <= 0) {
      return 0;
    }
    const base = entry.img.naturalWidth * entry.img.naturalHeight * 4;
    const processedCount = entry.processed ? Object.keys(entry.processed).length : 0;
    return base * (1 + processedCount);
  }

  function appendToneMapParam(url) {
    if (!url) return url;
    try {
      const u = new URL(url, window.location.href);
      u.searchParams.set("tone_map", vState.toneMap);
      return u.toString();
    } catch (_) {
      return url;
    }
  }

  function isHdrMeta(meta) {
    const fmt = String(meta?.format || "").toUpperCase();
    return fmt === "EXR" || fmt === "HDR";
  }

  // ------------------------------------------------------------------
  // Channel Processing (RGB / Grayscale Alpha Matte / Rec.709 Luma)
  // ------------------------------------------------------------------
  function getProcessedCanvas(entry, channel) {
    if (!entry || !entry.img || !entry.img.complete || entry.img.naturalWidth <= 0) {
      return null;
    }
    if (channel === "rgb") return entry.img;
    if (!entry.processed) entry.processed = {};
    if (entry.processed[channel]) return entry.processed[channel];

    const img = entry.img;
    const w = img.naturalWidth;
    const h = img.naturalHeight;
    const off = document.createElement("canvas");
    off.width = w;
    off.height = h;
    const ctx = off.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);

    try {
      const imgData = ctx.getImageData(0, 0, w, h);
      const d = imgData.data;
      if (channel === "alpha") {
        // True grayscale alpha matte (white = opaque, black = transparent)
        for (let i = 0; i < d.length; i += 4) {
          const a = d[i + 3];
          d[i] = a;
          d[i + 1] = a;
          d[i + 2] = a;
          d[i + 3] = 255;
        }
      } else if (channel === "luma") {
        for (let i = 0; i < d.length; i += 4) {
          const y = Math.round(0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]);
          d[i] = y;
          d[i + 1] = y;
          d[i + 2] = y;
          d[i + 3] = 255;
        }
      }
      ctx.putImageData(imgData, 0, 0);
      entry.processed[channel] = off;
      if (entry.url && vState.frameCache.has(entry.url)) {
        entry.bytes = estimateEntryBytes(entry);
        evictFrameCacheIfNeeded(entry.url);
      }
      return off;
    } catch (_) {
      return img;
    }
  }

  function getDiffCanvas(srcA, srcB) {
    if (!srcA || !srcB) return null;
    const key = `${vState.slotA?.meta?.path || ""}|${vState.slotB?.meta?.path || ""}|${vState.channel}|${vState.toneMap}`;
    if (vState.diffCanvas && vState.diffKey === key) return vState.diffCanvas;

    const origW = srcA.naturalWidth || srcA.width;
    const origH = srcA.naturalHeight || srcA.height;
    if (origW <= 0 || origH <= 0) return null;
    const scale = Math.min(1, 2048 / Math.max(origW, origH));
    const w = Math.max(1, Math.round(origW * scale));
    const h = Math.max(1, Math.round(origH * scale));

    const cA = document.createElement("canvas");
    cA.width = w;
    cA.height = h;
    const ctxA = cA.getContext("2d", { willReadFrequently: true });
    ctxA.drawImage(srcA, 0, 0, w, h);

    const cB = document.createElement("canvas");
    cB.width = w;
    cB.height = h;
    const ctxB = cB.getContext("2d", { willReadFrequently: true });
    ctxB.drawImage(srcB, 0, 0, w, h);

    try {
      const dA = ctxA.getImageData(0, 0, w, h).data;
      const dB = ctxB.getImageData(0, 0, w, h).data;
      const out = ctxA.createImageData(w, h);
      const dO = out.data;
      for (let i = 0; i < dO.length; i += 4) {
        dO[i] = Math.min(255, Math.abs(dA[i] - dB[i]) * 4);
        dO[i + 1] = Math.min(255, Math.abs(dA[i + 1] - dB[i + 1]) * 4);
        dO[i + 2] = Math.min(255, Math.abs(dA[i + 2] - dB[i + 2]) * 4);
        dO[i + 3] = 255;
      }
      ctxA.putImageData(out, 0, 0);
      vState.diffCanvas = cA;
      vState.diffKey = key;
      return cA;
    } catch (_) {
      return null;
    }
  }

  function loadImageElement(url) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => resolve(img);
      img.onerror = (err) => reject(err);
      img.src = url;
    });
  }

  // ------------------------------------------------------------------
  // Zoom / Pan Transform Helpers (with true zoom-toward-cursor)
  // ------------------------------------------------------------------
  function updateZoomLabel() {
    const lbl = $("viewer-zoom-label");
    if (lbl) lbl.textContent = `${Math.round(vState.zoom * 100)}%`;
  }

  function computeFitZoom(stageEl, imgW, imgH, isSideBySide = false) {
    if (!stageEl || !imgW || !imgH) return 1.0;
    const { cssW, cssH } = getStageCssSize(stageEl);
    const pad = 32;
    const availW = Math.max(80, (isSideBySide ? cssW / 2 - 12 : cssW) - pad);
    const availH = Math.max(80, cssH - pad);
    const fit = Math.min(availW / imgW, availH / imgH, 1.0);
    return Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, fit));
  }

  function fitViewport() {
    vState.fitMode = true;
    vState.panX = 0;
    vState.panY = 0;
    const stage = vState.mode === "ab" ? $("ab-stage") : $("fb-stage");
    let w = 0;
    let h = 0;
    const isSide = vState.mode === "ab" && vState.compareMode === "side" && vState.slotA && vState.slotB;
    if (vState.mode === "ab") {
      const ref = vState.slotA?.img || vState.slotB?.img;
      if (ref) {
        w = ref.naturalWidth;
        h = ref.naturalHeight;
      }
    } else if (vState.seq) {
      w = vState.seq.width || 0;
      h = vState.seq.height || 0;
    }
    if (w > 0 && h > 0) {
      vState.zoom = computeFitZoom(stage, w, h, isSide);
    } else {
      vState.zoom = 1.0;
    }
    updateZoomLabel();
    renderActiveCanvas();
  }

  function setZoom(nextZoom, anchorClientX = null, anchorClientY = null, stageEl = null) {
    const oldZoom = vState.zoom;
    const clamped = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Number(nextZoom) || 1.0));
    vState.fitMode = false;

    if (anchorClientX != null && anchorClientY != null && stageEl) {
      const rect = stageEl.getBoundingClientRect();
      const uiZoom = getUiZoom();
      const cx = (anchorClientX - rect.left) / uiZoom - rect.width / (2 * uiZoom);
      const cy = (anchorClientY - rect.top) / uiZoom - rect.height / (2 * uiZoom);
      const ratio = clamped / Math.max(MIN_ZOOM, oldZoom);
      vState.panX = cx - (cx - vState.panX) * ratio;
      vState.panY = cy - (cy - vState.panY) * ratio;
    }

    vState.zoom = clamped;
    updateZoomLabel();
    renderActiveCanvas();
  }

  // ------------------------------------------------------------------
  // Mode, Compare Layout & Channel Switching
  // ------------------------------------------------------------------
  function setViewerMode(mode) {
    if (mode !== "ab" && mode !== "flipbook") return;
    if (mode !== "flipbook") stopPlayback();
    vState.mode = mode;

    const btnAb = $("btn-viewer-mode-ab");
    const btnFb = $("btn-viewer-mode-fb");
    btnAb?.classList.toggle("active", mode === "ab");
    btnFb?.classList.toggle("active", mode === "flipbook");
    btnAb?.setAttribute("aria-selected", mode === "ab" ? "true" : "false");
    btnFb?.setAttribute("aria-selected", mode === "flipbook" ? "true" : "false");

    $("viewer-ab-pane")?.classList.toggle("hidden", mode !== "ab");
    $("viewer-flipbook-pane")?.classList.toggle("hidden", mode !== "flipbook");
    $("viewer-sidebar-ab")?.classList.toggle("hidden", mode !== "ab");
    $("viewer-sidebar-flipbook")?.classList.toggle("hidden", mode !== "flipbook");
    $("viewer-compare-mode-group")?.classList.toggle("hidden", mode !== "ab");

    updateToneMapSelectVisibility();
    updateViewerHeader();
    requestAnimationFrame(() => {
      if (vState.fitMode) fitViewport();
      else renderActiveCanvas();
      if (mode === "flipbook") drawTimeline();
    });
  }

  function setCompareMode(cmp) {
    if (!["wipe", "side", "diff"].includes(cmp)) return;
    vState.compareMode = cmp;
    vState.blinkSlot = null;
    document.querySelectorAll(".viewer-cmp-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.cmp === cmp);
    });
    updateABMetaUI();
    if (vState.fitMode) fitViewport();
    else renderABCanvas();
  }

  function setChannel(ch) {
    if (!["rgb", "alpha", "luma"].includes(ch)) return;
    vState.channel = ch;
    vState.diffCanvas = null;
    document.querySelectorAll(".viewer-chan-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.channel === ch);
    });
    updateAlphaNotice();
    renderActiveCanvas();
  }

  function updateToneMapSelectVisibility() {
    const sel = $("select-viewer-tm");
    if (!sel) return;
    let hasHdr = false;
    if (vState.mode === "ab") {
      hasHdr = isHdrMeta(vState.slotA?.meta) || isHdrMeta(vState.slotB?.meta);
    } else if (vState.seq) {
      const fmt = String(vState.seq.format || "").toUpperCase();
      hasHdr = fmt === "EXR" || fmt === "HDR";
    }
    sel.classList.toggle("hidden", !hasHdr);
  }

  function updateAlphaNotice() {
    const notice = $("ab-alpha-notice");
    if (!notice) return;
    if (vState.mode !== "ab" || vState.channel !== "alpha") {
      notice.classList.add("hidden");
      return;
    }
    const aHas = vState.slotA ? Boolean(vState.slotA.meta?.has_alpha) : true;
    const bHas = vState.slotB ? Boolean(vState.slotB.meta?.has_alpha) : true;
    const anyLoaded = Boolean(vState.slotA || vState.slotB);
    notice.classList.toggle("hidden", !anyLoaded || (aHas && bHas));
  }

  function updateViewerHeader() {
    const title = $("viewer-title");
    const sub = $("viewer-subtitle");
    if (!title || !sub) return;
    if (vState.mode === "ab") {
      title.textContent = "A/B Сравнение кадров";
      if (vState.slotA && vState.slotB) {
        const modeHint = vState.compareMode === "side" ? "Рядом" : vState.compareMode === "diff" ? "Разница" : "Шторка";
        sub.textContent = `${vState.slotA.meta.name}  vs  ${vState.slotB.meta.name} · ${modeHint}`;
      } else if (vState.slotA) {
        sub.textContent = `A: ${vState.slotA.meta.name} · нажми «+ Выбрать кадр B» на сцене или перетащи второй файл`;
      } else if (vState.slotB) {
        sub.textContent = `B: ${vState.slotB.meta.name} · нажми «+ Выбрать кадр A» на сцене или перетащи второй файл`;
      } else {
        sub.textContent = "Загрузи два рендера для сравнения шторкой, рядом или по разнице пикселей";
      }
    } else {
      title.textContent = vState.seq ? `Flipbook: ${vState.seq.folder_name}` : "Flipbook секвенций";
      if (vState.seq) {
        sub.textContent = `${vState.seq.folder} (${vState.seq.found_count}/${vState.seq.expected_count} к., ${vState.seq.format})`;
      } else {
        sub.textContent = "Выбери папку с рендером или перетащи любой кадр секвенции";
      }
    }
  }

  // ------------------------------------------------------------------
  // A/B Slots & Rendering
  // ------------------------------------------------------------------
  function formatMetaLine(meta) {
    if (!meta) return "";
    const parts = [
      meta.name,
      meta.width && meta.height ? `${meta.width}x${meta.height}` : "",
      meta.format || "",
      meta.size_label || "",
      meta.has_alpha ? "Alpha" : "",
    ].filter(Boolean);
    return parts.join(" · ");
  }

  function pushRecentImage(meta) {
    if (!meta || !meta.path) return;
    vState.recentImages = [
      meta,
      ...vState.recentImages.filter((item) => item.path.toLowerCase() !== meta.path.toLowerCase()),
    ].slice(0, 12);
    renderRecentImagesList();
  }

  function renderRecentImagesList() {
    const list = $("viewer-recent-list");
    const cnt = $("viewer-recent-count");
    if (!list || !cnt) return;
    cnt.textContent = String(vState.recentImages.length);
    $("btn-viewer-clear-recent")?.classList.toggle("hidden", vState.recentImages.length === 0);
    if (!vState.recentImages.length) {
      list.innerHTML = '<div class="history-empty">Загрузи изображения в слоты A и B</div>';
      return;
    }
    list.innerHTML = "";
    for (const item of vState.recentImages) {
      const row = document.createElement("div");
      row.className = "history-item viewer-recent-item";
      row.innerHTML = `
        <div class="history-item-top">
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span>${item.width}x${item.height}</span>
          <span>${MT.escapeHtml(item.format)}</span>
          <span>${MT.escapeHtml(item.size_label)}</span>
        </div>
        <div class="recent-slot-btns">
          <button type="button" class="btn btn-ghost btn-xs btn-put-a">A</button>
          <button type="button" class="btn btn-ghost btn-xs btn-put-b">B</button>
        </div>
      `;
      row.querySelector(".history-item-title").textContent = item.name;
      row.title = item.path;
      row.querySelector(".btn-put-a").addEventListener("click", (e) => {
        e.stopPropagation();
        loadABSlot("A", item.path);
      });
      row.querySelector(".btn-put-b").addEventListener("click", (e) => {
        e.stopPropagation();
        loadABSlot("B", item.path);
      });
      row.addEventListener("click", () => {
        loadABSlot(vState.slotA ? "B" : "A", item.path);
      });
      list.appendChild(row);
    }
  }

  function updateABMetaUI() {
    const aMeta = vState.slotA?.meta || null;
    const bMeta = vState.slotB?.meta || null;

    $("ab-slot-info-a").textContent = aMeta
      ? formatMetaLine(aMeta)
      : "Перетащи файл или выбери PNG, JPG, WebP, AVIF, EXR";
    $("ab-slot-info-b").textContent = bMeta
      ? formatMetaLine(bMeta)
      : "Перетащи второй кадр для сравнения";

    $("btn-ab-clear-a")?.classList.toggle("hidden", !aMeta);
    $("btn-ab-clear-b")?.classList.toggle("hidden", !bMeta);
    $("ab-meta-a").textContent = aMeta ? formatMetaLine(aMeta) : "Слот A не загружен (кликни, чтобы выбрать)";
    $("ab-meta-b").textContent = bMeta ? formatMetaLine(bMeta) : "Слот B не загружен (кликни, чтобы выбрать)";

    const hasAny = Boolean(aMeta || bMeta);
    const hasBoth = Boolean(aMeta && bMeta);
    const clearAllBtn = $("btn-ab-clear-all");
    if (clearAllBtn) clearAllBtn.disabled = !hasAny;
    const swapBtn = $("btn-ab-swap");
    if (swapBtn) swapBtn.disabled = !hasAny;
    $("ab-empty-state")?.classList.toggle("hidden", hasAny);
    $("ab-divider")?.classList.toggle("hidden", !hasBoth || vState.compareMode !== "wipe" || Boolean(vState.blinkSlot));

    // On-stage floating CTA when exactly 1 slot is loaded (fixes the "Frame A hides Frame B" UX trap)
    const cta = $("ab-missing-slot-cta");
    const ctaLbl = $("ab-missing-slot-cta-label");
    if (cta && ctaLbl) {
      if (hasAny && !hasBoth) {
        const missingSlot = aMeta ? "B" : "A";
        cta.dataset.targetSlot = missingSlot;
        ctaLbl.textContent = `Выбрать кадр ${missingSlot}`;
        cta.classList.remove("hidden");
      } else {
        cta.classList.add("hidden");
      }
    }

    const badgeA = $("ab-badge-a");
    const badgeB = $("ab-badge-b");
    if (badgeA) {
      badgeA.textContent = aMeta ? `A: ${aMeta.name}` : "A";
      badgeA.classList.toggle("hidden", !aMeta || vState.blinkSlot === "B");
    }
    if (badgeB) {
      badgeB.textContent = bMeta ? `B: ${bMeta.name}` : "B";
      badgeB.classList.toggle("hidden", !bMeta || vState.blinkSlot === "A");
    }

    updateToneMapSelectVisibility();
    updateAlphaNotice();
    updateViewerHeader();
  }

  async function applyABSlotPayload(slot, res) {
    const key = String(slot || "A").toUpperCase() === "B" ? "B" : "A";
    if (!res?.ok) {
      MT.showToast(res?.error || "Не удалось загрузить изображение", "error");
      return;
    }
    const gen = key === "A" ? ++vState.slotGenA : ++vState.slotGenB;
    try {
      const url = isHdrMeta(res) ? appendToneMapParam(res.url) : res.url;
      const img = await loadImageElement(url);
      if ((key === "A" && gen !== vState.slotGenA) || (key === "B" && gen !== vState.slotGenB)) {
        return; // stale load superseded by newer selection
      }
      const entry = { meta: res, img, processed: {} };
      if (key === "A") vState.slotA = entry;
      else vState.slotB = entry;
      vState.diffCanvas = null;
      vState.blinkSlot = null;
      pushRecentImage(res);
      updateABMetaUI();
      if (vState.fitMode) fitViewport();
      else renderABCanvas();
    } catch (_) {
      MT.showToast("Не удалось декодировать превью изображения", "error");
    }
  }

  async function loadABSlot(slot, filePath) {
    const res = await window.pywebview.api.viewer_inspect_image(filePath);
    await applyABSlotPayload(slot, res);
  }

  async function reloadHdrSlotsForToneMap() {
    if (vState.slotA && isHdrMeta(vState.slotA.meta)) {
      applyABSlotPayload("A", vState.slotA.meta);
    }
    if (vState.slotB && isHdrMeta(vState.slotB.meta)) {
      applyABSlotPayload("B", vState.slotB.meta);
    }
    if (vState.seq && ["EXR", "HDR"].includes(String(vState.seq.format || "").toUpperCase())) {
      vState.frameCache.clear();
      prefetchAround(vState.curIndex);
      renderFlipbookCanvas();
    }
  }

  function renderABCanvas() {
    const stage = $("ab-stage");
    const canvas = $("ab-canvas");
    if (!stage || !canvas) return;
    const { cssW, cssH, dpr } = getStageCssSize(stage);

    const backingW = Math.max(1, Math.round(cssW * dpr));
    const backingH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== backingW || canvas.height !== backingH) {
      canvas.width = backingW;
      canvas.height = backingH;
    }

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    const srcA = getProcessedCanvas(vState.slotA, vState.channel);
    const srcB = getProcessedCanvas(vState.slotB, vState.channel);
    if (!srcA && !srcB) {
      ctx.restore();
      return;
    }

    const ref = srcA || srcB;
    const refW = ref.naturalWidth || ref.width;
    const refH = ref.naturalHeight || ref.height;
    const drawW = refW * vState.zoom;
    const drawH = refH * vState.zoom;
    const dx = (cssW - drawW) / 2 + vState.panX;
    const dy = (cssH - drawH) / 2 + vState.panY;

    ctx.imageSmoothingEnabled = vState.zoom < 2.0;

    if (srcA && srcB && vState.blinkSlot === "A") {
      ctx.drawImage(srcA, dx, dy, drawW, drawH);
    } else if (srcA && srcB && vState.blinkSlot === "B") {
      ctx.drawImage(srcB, dx, dy, drawW, drawH);
    } else if (srcA && srcB && vState.compareMode === "side") {
      const halfW = Math.floor(cssW / 2);
      const dxL = (halfW - drawW) / 2 + vState.panX;
      const dxR = halfW + (halfW - drawW) / 2 + vState.panX;
      // Left half: A
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, halfW - 1, cssH);
      ctx.clip();
      ctx.drawImage(srcA, dxL, dy, drawW, drawH);
      ctx.restore();
      // Right half: B
      ctx.save();
      ctx.beginPath();
      ctx.rect(halfW + 1, 0, cssW - halfW - 1, cssH);
      ctx.clip();
      ctx.drawImage(srcB, dxR, dy, drawW, drawH);
      ctx.restore();
      // Center separator
      ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--border-strong").trim() || "rgba(255,255,255,0.2)";
      ctx.fillRect(halfW - 1, 0, 2, cssH);
    } else if (srcA && srcB && vState.compareMode === "diff") {
      const diffImg = getDiffCanvas(srcA, srcB);
      if (diffImg) ctx.drawImage(diffImg, dx, dy, drawW, drawH);
    } else if (srcA && srcB) {
      const splitX = Math.round(cssW * vState.splitPos);
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, 0, splitX, cssH);
      ctx.clip();
      ctx.drawImage(srcA, dx, dy, drawW, drawH);
      ctx.restore();

      ctx.save();
      ctx.beginPath();
      ctx.rect(splitX, 0, cssW - splitX, cssH);
      ctx.clip();
      ctx.drawImage(srcB, dx, dy, drawW, drawH);
      ctx.restore();

      const div = $("ab-divider");
      if (div) div.style.left = `${(vState.splitPos * 100).toFixed(3)}%`;
    } else if (srcA) {
      ctx.drawImage(srcA, dx, dy, drawW, drawH);
    } else if (srcB) {
      ctx.drawImage(srcB, dx, dy, drawW, drawH);
    }

    ctx.restore();
  }

  // ------------------------------------------------------------------
  // Flipbook Sequence Player
  // ------------------------------------------------------------------
  function getSlotUrl(slot) {
    if (!slot || !slot.url) return "";
    const fmt = String(vState.seq?.format || "").toUpperCase();
    return fmt === "EXR" || fmt === "HDR" ? appendToneMapParam(slot.url) : slot.url;
  }

  function evictFrameCacheIfNeeded(protectedUrl = "") {
    let totalBytes = 0;
    for (const item of vState.frameCache.values()) {
      totalBytes += item.bytes || 0;
    }
    const curSlot = vState.seq?.slots?.[vState.curIndex];
    const curUrl = protectedUrl || getSlotUrl(curSlot);
    for (const key of Array.from(vState.frameCache.keys())) {
      if (vState.frameCache.size <= MAX_FRAME_CACHE && totalBytes <= MAX_FRAME_CACHE_BYTES) {
        break;
      }
      if (key === curUrl && vState.frameCache.size > 1) {
        continue;
      }
      const victim = vState.frameCache.get(key);
      totalBytes -= victim?.bytes || 0;
      vState.frameCache.delete(key);
      if (vState.frameCache.size <= 1) break;
    }
  }

  function ensureFrameLoaded(slot) {
    if (!slot || !slot.exists || !slot.url) return null;
    const url = getSlotUrl(slot);
    const existing = vState.frameCache.get(url);
    if (existing) {
      vState.frameCache.delete(url);
      vState.frameCache.set(url, existing);
      return existing;
    }
    const mySeqGen = vState.seqGen;
    const estBytes = Math.max(1, (vState.seq?.width || 1920) * (vState.seq?.height || 1080) * 4);
    const entry = { url, img: null, processed: {}, bytes: estBytes, loading: true, failed: false };
    vState.frameCache.set(url, entry);
    evictFrameCacheIfNeeded(url);

    loadImageElement(url)
      .then((img) => {
        if (mySeqGen !== vState.seqGen) return;
        entry.img = img;
        entry.loading = false;
        entry.bytes = estimateEntryBytes(entry);
        evictFrameCacheIfNeeded(url);
        if (vState.mode === "flipbook" && getSlotUrl(vState.seq?.slots?.[vState.curIndex]) === url) {
          renderFlipbookCanvas();
        }
      })
      .catch(() => {
        entry.loading = false;
        entry.failed = true;
        if (vState.mode === "flipbook" && getSlotUrl(vState.seq?.slots?.[vState.curIndex]) === url) {
          renderFlipbookCanvas();
        }
      });
    return entry;
  }

  function prefetchAround(index) {
    const slots = vState.seq?.slots;
    if (!slots || !slots.length) return;
    const total = slots.length;
    const estFrameBytes = Math.max(1, (vState.seq?.width || 1920) * (vState.seq?.height || 1080) * 4);
    const maxPrefetch = Math.max(2, Math.min(16, Math.floor((MAX_FRAME_CACHE_BYTES * 0.45) / estFrameBytes)));
    for (let offset = 0; offset <= maxPrefetch; offset++) {
      const i = (index + offset) % total;
      if (slots[i]?.exists && slots[i]?.url) {
        ensureFrameLoaded(slots[i]);
      }
    }
  }

  function renderFlipbookCanvas() {
    const stage = $("fb-stage");
    const canvas = $("fb-canvas");
    if (!stage || !canvas) return;

    const { cssW, cssH, dpr } = getStageCssSize(stage);
    const backingW = Math.max(1, Math.round(cssW * dpr));
    const backingH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== backingW || canvas.height !== backingH) {
      canvas.width = backingW;
      canvas.height = backingH;
    }

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    const seq = vState.seq;
    const missingOverlay = $("fb-missing-overlay");
    const badge = $("fb-frame-badge");

    if (!seq || !seq.slots?.length) {
      missingOverlay?.classList.add("hidden");
      badge?.classList.add("hidden");
      ctx.restore();
      return;
    }

    const slot = seq.slots[vState.curIndex] || seq.slots[0];
    if (badge) {
      badge.textContent = `Кадр ${slot.frame} (${vState.curIndex + 1}/${seq.slots.length})`;
      badge.classList.remove("hidden");
    }

    const curText = $("fb-cur-frame-text");
    if (curText) {
      curText.textContent = `Кадр ${slot.frame} / ${seq.frame_start}..${seq.frame_end}${
        slot.exists && !slot.empty ? ` · ${slot.size_label}` : " · ПРОПУЩЕН"
      }`;
    }

    if (!slot.exists || slot.empty) {
      if (missingOverlay) {
        $("fb-missing-text").textContent = slot.empty
          ? `Кадр ${slot.frame} повреждён (0 Б)`
          : `Кадр ${slot.frame} отсутствует на диске`;
        missingOverlay.classList.remove("hidden");
      }
      ctx.restore();
      drawTimeline();
      return;
    }

    const entry = ensureFrameLoaded(slot);
    if (entry?.failed) {
      if (missingOverlay) {
        $("fb-missing-text").textContent = `Не удалось декодировать кадр ${slot.frame} (повреждён или неподдерживаемый формат)`;
        missingOverlay.classList.remove("hidden");
      }
      ctx.restore();
      drawTimeline();
      return;
    }
    missingOverlay?.classList.add("hidden");
    const src = getProcessedCanvas(entry, vState.channel);
    if (src) {
      const refW = src.naturalWidth || src.width;
      const refH = src.naturalHeight || src.height;
      const drawW = refW * vState.zoom;
      const drawH = refH * vState.zoom;
      const dx = (cssW - drawW) / 2 + vState.panX;
      const dy = (cssH - drawH) / 2 + vState.panY;
      ctx.imageSmoothingEnabled = vState.zoom < 2.0;
      ctx.drawImage(src, dx, dy, drawW, drawH);
    }

    ctx.restore();
    drawTimeline();
  }

  function drawTimeline() {
    const canvas = $("fb-timeline-canvas");
    const wrap = $("fb-timeline-wrap");
    if (!canvas || !wrap) return;
    const uiZoom = getUiZoom();
    const rect = wrap.getBoundingClientRect();
    const cssW = Math.max(40, Math.floor(wrap.clientWidth || (rect.width ? rect.width / uiZoom : 40)));
    const cssH = 18;
    const dpr = Math.min(3, (window.devicePixelRatio || 1) * uiZoom);
    const backingW = Math.max(1, Math.round(cssW * dpr));
    const backingH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== backingW || canvas.height !== backingH) {
      canvas.width = backingW;
      canvas.height = backingH;
    }

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    const styles = getComputedStyle(document.documentElement);
    const accent = styles.getPropertyValue("--accent").trim() || "#3b82f6";
    const danger = styles.getPropertyValue("--danger").trim() || "#ef4444";
    const border = styles.getPropertyValue("--border-strong").trim() || "rgba(148,163,184,0.3)";
    const textPrim = styles.getPropertyValue("--text-primary").trim() || "#ffffff";

    ctx.fillStyle = border;
    ctx.fillRect(0, 6, cssW, 6);

    const seq = vState.seq;
    if (!seq || !seq.slots?.length) {
      ctx.restore();
      return;
    }

    const n = seq.slots.length;
    const slotW = cssW / n;

    const playX = n > 1 ? (vState.curIndex / (n - 1)) * cssW : cssW;
    ctx.fillStyle = accent;
    ctx.globalAlpha = 0.45;
    ctx.fillRect(0, 6, playX, 6);
    ctx.globalAlpha = 1.0;

    ctx.fillStyle = danger;
    for (let i = 0; i < n; i++) {
      const sl = seq.slots[i];
      if (!sl.exists || sl.empty) {
        const x = Math.floor(i * slotW);
        const w = Math.max(2.5, Math.ceil(slotW));
        ctx.fillRect(x, 2, w, 14);
      }
    }

    const headX = Math.max(3, Math.min(cssW - 3, playX));
    ctx.fillStyle = textPrim;
    ctx.fillRect(headX - 1.5, 1, 3, 16);

    ctx.restore();
  }

  function setFlipbookIndex(idx) {
    const slots = vState.seq?.slots;
    if (!slots || !slots.length) return;
    const total = slots.length;
    if (vState.loop) {
      vState.curIndex = ((idx % total) + total) % total;
    } else {
      vState.curIndex = Math.max(0, Math.min(total - 1, idx));
    }
    prefetchAround(vState.curIndex);
    renderFlipbookCanvas();
  }

  function updatePlayButtonUI() {
    $("fb-icon-play")?.classList.toggle("hidden", vState.playing);
    $("fb-icon-pause")?.classList.toggle("hidden", !vState.playing);
  }

  function stopPlayback() {
    vState.playing = false;
    if (vState.rafId != null) {
      cancelAnimationFrame(vState.rafId);
      vState.rafId = null;
    }
    updatePlayButtonUI();
  }

  function startPlayback() {
    if (!vState.seq?.slots?.length) return;
    vState.playing = true;
    vState.lastFrameTs = performance.now();
    updatePlayButtonUI();

    const step = (ts) => {
      if (!vState.playing) return;
      const frameMs = 1000 / Math.max(1, vState.fps);
      if (ts - vState.lastFrameTs >= frameMs) {
        const advance = Math.max(1, Math.floor((ts - vState.lastFrameTs) / frameMs));
        vState.lastFrameTs = ts - ((ts - vState.lastFrameTs) % frameMs);
        const nextIdx = vState.curIndex + advance;
        const total = vState.seq.slots.length;
        if (!vState.loop && nextIdx >= total) {
          vState.curIndex = total - 1;
          renderFlipbookCanvas();
          stopPlayback();
          return;
        }
        setFlipbookIndex(nextIdx);
      }
      vState.rafId = requestAnimationFrame(step);
    };
    vState.rafId = requestAnimationFrame(step);
  }

  function togglePlayback() {
    if (vState.playing) stopPlayback();
    else startPlayback();
  }

  async function loadSequence(pathOrDir) {
    stopPlayback();
    const myGen = ++vState.seqGen;
    const res = await window.pywebview.api.viewer_load_sequence(pathOrDir);
    if (myGen !== vState.seqGen) return false;
    if (!res?.ok) {
      MT.showToast(res?.error || "Не удалось загрузить секвенцию", "error");
      return false;
    }
    await applySequencePayload(res);
    return true;
  }

  function refreshBlenderScenes() {
    const list = $("fb-blender-scenes-list");
    if (!list) return;
    const proj = MT.modules.render?.getActiveProject?.();
    const scenes = proj?.scenes || [];
    if (!scenes.length) {
      list.innerHTML = '<div class="history-empty">Открой .blend в «Blender Рендер» для быстрого доступа к папкам сцен</div>';
      return;
    }
    list.innerHTML = "";
    for (const sc of scenes) {
      const row = document.createElement("div");
      row.className = "history-item";
      row.innerHTML = `
        <div class="history-item-top">
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span>${sc.frame_start}..${sc.frame_end}</span>
        </div>
      `;
      row.querySelector(".history-item-title").textContent = sc.name;
      row.title = sc.output_dir || "";
      row.addEventListener("click", () => {
        if (sc.output_dir) {
          setViewerMode("flipbook");
          loadSequence(sc.output_dir);
        }
      });
      list.appendChild(row);
    }
  }

  function renderActiveCanvas() {
    if (vState.mode === "ab") renderABCanvas();
    else renderFlipbookCanvas();
  }

  function releaseAllDrags() {
    vState.draggingDivider = false;
    if (vState.draggingCanvas) {
      vState.draggingCanvas = false;
      $("ab-stage")?.classList.remove("grabbing");
      $("fb-stage")?.classList.remove("grabbing");
    }
    vState.scrubbing = false;
  }

  // ------------------------------------------------------------------
  // Interactions (Zoom-to-Cursor, Pan, Divider Drag, Timeline Scrub, Keys)
  // ------------------------------------------------------------------
  function bindStageInteractions(stageEl) {
    if (!stageEl) return;

    stageEl.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.12 : 0.89;
        setZoom(vState.zoom * factor, e.clientX, e.clientY, stageEl);
      },
      { passive: false }
    );

    stageEl.addEventListener("dblclick", (e) => {
      if (e.target.closest(".ab-divider") || e.target.closest("button")) return;
      fitViewport();
    });

    stageEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest(".ab-divider") || e.target.closest("button")) return;
      vState.draggingCanvas = true;
      vState.dragStartX = e.clientX;
      vState.dragStartY = e.clientY;
      vState.panStartX = vState.panX;
      vState.panStartY = vState.panY;
      stageEl.classList.add("grabbing");
    });
  }

  function bindEvents() {
    $("btn-viewer-mode-ab")?.addEventListener("click", () => setViewerMode("ab"));
    $("btn-viewer-mode-fb")?.addEventListener("click", () => setViewerMode("flipbook"));

    document.querySelectorAll(".viewer-cmp-btn").forEach((btn) => {
      btn.addEventListener("click", () => setCompareMode(btn.dataset.cmp));
    });

    document.querySelectorAll(".viewer-chan-btn").forEach((btn) => {
      btn.addEventListener("click", () => setChannel(btn.dataset.channel));
    });

    $("select-viewer-tm")?.addEventListener("change", (e) => {
      vState.toneMap = e.target.value === "clamp" ? "clamp" : "reinhard";
      reloadHdrSlotsForToneMap();
    });

    $("btn-viewer-zoom-in")?.addEventListener("click", () => setZoom(vState.zoom * 1.25));
    $("btn-viewer-zoom-out")?.addEventListener("click", () => setZoom(vState.zoom / 1.25));
    $("btn-viewer-zoom-100")?.addEventListener("click", () => {
      vState.panX = 0;
      vState.panY = 0;
      setZoom(1.0);
    });
    $("btn-viewer-zoom-fit")?.addEventListener("click", fitViewport);

    const pickSlot = async (slot, allowMultiple = false) => {
      const res = await window.pywebview.api.viewer_pick_image(slot, allowMultiple);
      if (res?.ok && res.multiple && Array.isArray(res.items)) {
        if (res.items[0]) await applyABSlotPayload("A", res.items[0]);
        if (res.items[1]) await applyABSlotPayload("B", res.items[1]);
      } else if (res?.ok && res.url) {
        await applyABSlotPayload(slot, res);
      } else if (res?.ok && res.path) {
        await loadABSlot(slot, res.path);
      } else if (res && !res.cancelled && res.error) {
        MT.showToast(res.error, "error");
      }
    };

    $("btn-ab-pick-a")?.addEventListener("click", () => pickSlot("A", false));
    $("btn-ab-pick-b")?.addEventListener("click", () => pickSlot("B", false));
    $("btn-ab-pick-both")?.addEventListener("click", () => pickSlot("A", true));
    $("btn-ab-empty-both")?.addEventListener("click", () => pickSlot("A", true));
    $("btn-ab-empty-a")?.addEventListener("click", () => pickSlot("A", false));
    $("btn-ab-empty-b")?.addEventListener("click", () => pickSlot("B", false));
    $("btn-ab-meta-a")?.addEventListener("click", () => pickSlot("A", false));
    $("btn-ab-meta-b")?.addEventListener("click", () => pickSlot("B", false));
    $("ab-missing-slot-cta")?.addEventListener("click", (e) => {
      const target = e.currentTarget.dataset.targetSlot || "B";
      pickSlot(target, false);
    });

    $("btn-ab-clear-a")?.addEventListener("click", () => {
      vState.slotGenA += 1;
      vState.slotA = null;
      vState.diffCanvas = null;
      vState.blinkSlot = null;
      updateABMetaUI();
      renderABCanvas();
    });
    $("btn-ab-clear-b")?.addEventListener("click", () => {
      vState.slotGenB += 1;
      vState.slotB = null;
      vState.diffCanvas = null;
      vState.blinkSlot = null;
      updateABMetaUI();
      renderABCanvas();
    });
    $("btn-ab-swap")?.addEventListener("click", () => {
      const tmp = vState.slotA;
      vState.slotA = vState.slotB;
      vState.slotB = tmp;
      vState.diffCanvas = null;
      updateABMetaUI();
      renderABCanvas();
    });
    $("btn-ab-clear-all")?.addEventListener("click", () => {
      if (!vState.slotA && !vState.slotB) return;
      vState.slotGenA += 1;
      vState.slotGenB += 1;
      vState.slotA = null;
      vState.slotB = null;
      vState.diffCanvas = null;
      vState.blinkSlot = null;
      updateABMetaUI();
      renderABCanvas();
      MT.showToast("Слоты A и B очищены");
    });
    $("btn-viewer-clear-recent")?.addEventListener("click", () => {
      if (!vState.recentImages.length) return;
      vState.recentImages = [];
      renderRecentImagesList();
      MT.showToast("История кадров очищена");
    });

    // Divider drag
    const divider = $("ab-divider");
    divider?.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      vState.draggingDivider = true;
    });

    bindStageInteractions($("ab-stage"));
    bindStageInteractions($("fb-stage"));

    // Flipbook buttons
    const pickSeqFolder = async () => {
      const res = await window.pywebview.api.viewer_pick_sequence_folder();
      if (res?.ok) {
        await applySequencePayload(res);
      } else if (res && !res.cancelled && res.error) {
        MT.showToast(res.error, "error");
      }
    };
    const pickSeqFile = async () => {
      const res = await window.pywebview.api.viewer_pick_sequence_file();
      if (res?.ok) {
        await applySequencePayload(res);
      } else if (res && !res.cancelled && res.error) {
        MT.showToast(res.error, "error");
      }
    };

    $("btn-fb-pick-folder")?.addEventListener("click", pickSeqFolder);
    $("btn-fb-empty-folder")?.addEventListener("click", pickSeqFolder);
    $("btn-fb-pick-file")?.addEventListener("click", pickSeqFile);
    $("btn-fb-empty-file")?.addEventListener("click", pickSeqFile);

    $("btn-fb-play")?.addEventListener("click", togglePlayback);
    $("btn-fb-prev")?.addEventListener("click", () => {
      stopPlayback();
      setFlipbookIndex(vState.curIndex - 1);
    });
    $("btn-fb-next")?.addEventListener("click", () => {
      stopPlayback();
      setFlipbookIndex(vState.curIndex + 1);
    });
    $("btn-fb-loop")?.addEventListener("click", () => {
      vState.loop = !vState.loop;
      $("btn-fb-loop")?.classList.toggle("active-toggle", vState.loop);
    });
    $("select-fb-fps")?.addEventListener("change", (e) => {
      vState.fps = Number(e.target.value) || 24;
    });

    const sendToConverter = () => {
      if (!vState.seq?.folder) return;
      MT.openInConverterSequence(vState.seq.folder, vState.fps);
    };
    $("btn-fb-to-converter")?.addEventListener("click", sendToConverter);
    $("btn-fb-to-converter-side")?.addEventListener("click", sendToConverter);
    $("btn-fb-open-folder-side")?.addEventListener("click", async () => {
      if (!vState.seq?.folder) return;
      const res = await window.pywebview.api.open_folder(vState.seq.folder);
      if (res && !res.ok && res.error) MT.showToast(res.error, "error");
    });
    $("btn-fb-clear")?.addEventListener("click", () => {
      if (!vState.seq) return;
      clearFlipbookSequence();
      MT.showToast("Секвенция очищена");
    });

    // Timeline scrubbing
    const scrubFromClientX = (clientX) => {
      const wrap = $("fb-timeline-wrap");
      const slots = vState.seq?.slots;
      if (!wrap || !slots?.length) return;
      const rect = wrap.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
      const targetIdx = Math.round(ratio * (slots.length - 1));
      setFlipbookIndex(targetIdx);
    };

    $("fb-timeline-wrap")?.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      stopPlayback();
      vState.scrubbing = true;
      scrubFromClientX(e.clientX);
    });

    let moveRaf = 0;
    let pendingMoveX = 0;
    let pendingMoveY = 0;
    let cachedZoom = 1;
    let cachedZoomTs = 0;

    window.addEventListener("mousemove", (e) => {
      if (!vState.draggingDivider && !vState.draggingCanvas && !vState.scrubbing) return;
      pendingMoveX = e.clientX;
      pendingMoveY = e.clientY;
      if (moveRaf) return;
      moveRaf = requestAnimationFrame(() => {
        moveRaf = 0;
        if (vState.draggingDivider) {
          const stage = $("ab-stage");
          if (!stage) return;
          const rect = stage.getBoundingClientRect();
          vState.splitPos = Math.max(0.02, Math.min(0.98, (pendingMoveX - rect.left) / Math.max(1, rect.width)));
          renderABCanvas();
          return;
        }
        if (vState.draggingCanvas) {
          const now = performance.now();
          if (now - cachedZoomTs > 300) {
            cachedZoom = getUiZoom();
            cachedZoomTs = now;
          }
          vState.fitMode = false;
          vState.panX = vState.panStartX + (pendingMoveX - vState.dragStartX) / cachedZoom;
          vState.panY = vState.panStartY + (pendingMoveY - vState.dragStartY) / cachedZoom;
          renderActiveCanvas();
          return;
        }
        if (vState.scrubbing) {
          scrubFromClientX(pendingMoveX);
        }
      });
    });

    window.addEventListener("mouseup", releaseAllDrags);
    window.addEventListener("blur", releaseAllDrags);

    // Keyboard shortcuts when Viewer tab is active
    document.addEventListener("keydown", (e) => {
      if (MT.state.activeTool !== "viewer") return;
      if (e.ctrlKey || e.altKey || e.metaKey) return;
      const tag = (e.target?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;

      const code = e.code || "";
      const key = e.key.toLowerCase();
      if (code === "KeyF" || key === "f") {
        e.preventDefault();
        fitViewport();
        return;
      }
      if (code === "KeyR" || key === "r") {
        setChannel("rgb");
        return;
      }
      if (code === "KeyA" || key === "a") {
        setChannel("alpha");
        return;
      }
      if (code === "KeyL" || key === "l") {
        setChannel("luma");
        return;
      }
      if (vState.mode === "ab") {
        if ((code === "KeyS" || key === "s") && (vState.slotA || vState.slotB)) {
          e.preventDefault();
          const tmp = vState.slotA;
          vState.slotA = vState.slotB;
          vState.slotB = tmp;
          vState.diffCanvas = null;
          updateABMetaUI();
          renderABCanvas();
          return;
        }
        if ((code === "Digit1" || key === "1") && vState.slotA && vState.slotB) {
          vState.blinkSlot = vState.blinkSlot === "A" ? null : "A";
          updateABMetaUI();
          renderABCanvas();
          return;
        }
        if ((code === "Digit2" || key === "2") && vState.slotA && vState.slotB) {
          vState.blinkSlot = vState.blinkSlot === "B" ? null : "B";
          updateABMetaUI();
          renderABCanvas();
          return;
        }
      }
      if (vState.mode === "flipbook" && vState.seq?.slots?.length) {
        if (e.code === "Space") {
          e.preventDefault();
          togglePlayback();
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          stopPlayback();
          setFlipbookIndex(vState.curIndex - 1);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          stopPlayback();
          setFlipbookIndex(vState.curIndex + 1);
        }
      }
    });

    const scheduleViewportResize = () => {
      if (vState._resizeRaf) return;
      vState._resizeRaf = requestAnimationFrame(() => {
        vState._resizeRaf = 0;
        if (MT.state.activeTool === "viewer") {
          if (vState.fitMode) fitViewport();
          else renderActiveCanvas();
          if (vState.mode === "flipbook") drawTimeline();
        }
      });
    };

    window.addEventListener("resize", scheduleViewportResize);
    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(scheduleViewportResize);
      [$("ab-stage"), $("fb-stage"), $("fb-timeline-wrap")].forEach((el) => {
        if (el) ro.observe(el);
      });
    }
  }

  function clearFlipbookSequence() {
    stopPlayback();
    vState.seqGen += 1;
    vState.seq = null;
    vState.curIndex = 0;
    vState.frameCache.clear();
    $("fb-empty-state")?.classList.remove("hidden");
    $("fb-sidebar-info")?.classList.add("hidden");
    $("fb-missing-overlay")?.classList.add("hidden");
    $("fb-frame-badge")?.classList.add("hidden");
    $("fb-missing-hint")?.classList.add("hidden");
    const toConvBtn = $("btn-fb-to-converter");
    if (toConvBtn) toConvBtn.disabled = true;
    const curText = $("fb-cur-frame-text");
    if (curText) curText.textContent = "Нет секвенции";
    updateToneMapSelectVisibility();
    updateViewerHeader();
    renderFlipbookCanvas();
    drawTimeline();
  }

  async function applySequencePayload(res) {
    stopPlayback();
    vState.seqGen += 1;
    vState.seq = res;
    vState.curIndex = Math.max(0, Math.min((res.slots?.length || 1) - 1, res.initial_index || 0));
    vState.frameCache.clear();
    $("fb-empty-state")?.classList.add("hidden");
    $("fb-sidebar-info")?.classList.remove("hidden");
    $("btn-fb-to-converter").disabled = false;

    $("fb-info-format").textContent = res.format || "-";
    $("fb-info-res").textContent = res.width && res.height ? `${res.width}x${res.height}` : "-";
    $("fb-info-range").textContent = `${res.frame_start}..${res.frame_end}`;
    $("fb-info-count").textContent = `${res.found_count} / ${res.expected_count}`;
    $("fb-info-missing").textContent = res.missing_count > 0 ? `${res.missing_count} (${res.missing_ranges})` : "0";
    $("fb-info-size").textContent = res.total_size_label || "-";

    const missHint = $("fb-missing-hint");
    if (missHint) {
      if (res.missing_count > 0) {
        missHint.textContent = `Пропущены (${res.missing_count}): ${res.missing_ranges}`;
        missHint.classList.remove("hidden");
      } else {
        missHint.classList.add("hidden");
      }
    }

    updateToneMapSelectVisibility();
    updateViewerHeader();
    prefetchAround(vState.curIndex);
    fitViewport();
    drawTimeline();
  }

  function onBackendEvent(eventName, payload) {
    if (eventName === "viewer_files_dropped" && payload) {
      const paths = payload.paths || [];
      if (!paths.length) return;
      if (payload.kind === "folder") {
        setViewerMode("flipbook");
        loadSequence(paths[0]);
        return;
      }
      if (payload.kind === "images") {
        if (vState.mode === "flipbook" && paths.length === 1) {
          loadSequence(paths[0]);
          return;
        }
        setViewerMode("ab");
        if (paths.length >= 2) {
          loadABSlot("A", paths[0]);
          loadABSlot("B", paths[1]);
        } else {
          const targetSlot = !vState.slotA ? "A" : "B";
          loadABSlot(targetSlot, paths[0]);
        }
      }
    }
  }

  MT.modules.viewer = {
    init() {
      bindEvents();
      updateABMetaUI();
      refreshBlenderScenes();
    },
    onActivated() {
      refreshBlenderScenes();
      requestAnimationFrame(() => {
        if (vState.fitMode) fitViewport();
        else renderActiveCanvas();
        if (vState.mode === "flipbook") drawTimeline();
      });
    },
    onDeactivated() {
      stopPlayback();
      releaseAllDrags();
    },
    onSettingsUpdated() {
      if (MT.state.activeTool === "viewer") {
        requestAnimationFrame(() => {
          if (vState.fitMode) fitViewport();
          else renderActiveCanvas();
          if (vState.mode === "flipbook") drawTimeline();
        });
      }
    },
    async openAB(pathA, pathB) {
      setViewerMode("ab");
      if (pathA) await loadABSlot("A", pathA);
      if (pathB) await loadABSlot("B", pathB);
    },
    async openFlipbook(folderOrFilePath) {
      setViewerMode("flipbook");
      await loadSequence(folderOrFilePath);
    },
    refreshBlenderScenes,
    onBackendEvent,
  };
})();
