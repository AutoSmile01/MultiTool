(() => {
  const MT = window.MT;
  const $ = MT.$;

  const QUALITY_PRESETS = {
    fast: {
      label: "Быстрый",
      kandinsky: {
        creativity: 4,
        overlap: 0.125,
        format: "WEBP",
        quality: 90,
        summary: "Kandinsky: тайлы 1024, перекрытие 128 px, креативность 4, WebP 90% (максимум скорости)",
      },
      onnx: {
        tile_size: "768",
        overlap: 16,
        format: "WEBP",
        quality: 90,
        summary: "ONNX: тайлы 768 px, перекрытие 16 px, WebP 90% (максимум скорости)",
      },
      face_strength: 80,
      face_fidelity: 0.5,
    },
    balanced: {
      label: "Оптимальный",
      kandinsky: {
        creativity: 4,
        overlap: 0.25,
        format: "source",
        quality: 95,
        summary: "Kandinsky: тайлы 1024, перекрытие 256 px, креативность 4, как исходник (быстро и чётко)",
      },
      onnx: {
        tile_size: "auto",
        overlap: 24,
        format: "source",
        quality: 95,
        summary: "ONNX: авто-тайлы 512 px, перекрытие 24 px, формат как исходник (баланс скорости и качества)",
      },
      face_strength: 85,
      face_fidelity: 0.55,
    },
    high: {
      label: "Максимум",
      kandinsky: {
        creativity: 4,
        overlap: 0.375,
        format: "PNG",
        quality: 100,
        summary: "Kandinsky: тайлы 1024, перекрытие 384 px, креативность 4, PNG без потерь",
      },
      onnx: {
        tile_size: "512",
        overlap: 32,
        format: "PNG",
        quality: 100,
        summary: "ONNX: тайлы 512 px, перекрытие 32 px, PNG без потерь",
      },
      face_strength: 90,
      face_fidelity: 0.6,
    },
  };

  const FILTER_PRESETS = {
    subtle: {
      label: "Деликатный",
      strength: 0.28,
      controlnet: 0.90,
      steps: 10,
      guidance: 1.6,
      color_match: 65,
      summary: "Neural Render SDXL: лёгкая полировка текстур и света, геометрия и цвета держатся на ~95%",
    },
    balanced: {
      label: "Оптимальный",
      strength: 0.42,
      controlnet: 0.78,
      steps: 12,
      guidance: 1.8,
      color_match: 45,
      summary: "Neural Render SDXL: заметно богаче материалы, отражения и свет при сохранении 3D-геометрии",
    },
    strong: {
      label: "Сильный",
      strength: 0.58,
      controlnet: 0.65,
      steps: 14,
      guidance: 2.0,
      color_match: 20,
      summary: "Neural Render SDXL: сильный релайт и переработка сырых 3D-рендеров (EEVEE / Cycles) в фотореализм",
    },
  };

  const uState = {
    models: [],
    faceModels: [],
    hardware: {},
    workMode: "upscale", // upscale | filter (filter = Neural Render SDXL only)
    filterPreset: "balanced", // subtle | balanced | strong
    filterStyle: "photoreal", // photoreal | cinematic | clean_photo
    selectedModelId: "kandinsky_sr2_w4a8",
    lastUpscaleModelId: "",
    selectedFaceModelId: "none", // none | codeformer | gfpgan_14
    qualityPreset: "balanced", // fast | balanced | high
    customPreset: false,
    initializedPresets: false,
    modelProgress: {}, // model_id -> { status, percent, message }
    queue: [], // [{ path, name, width, height, format, size_label, has_alpha, is_hdr, preview_url, thumb_url, status, out_path, out_preview_url, out_width, out_height, out_size_label, error }]
    selectedIdx: -1,
    previewMode: "orig", // orig | out | wipe
    wipePos: 0.5,
    draggingWipe: false,
    running: false,
    starting: false,
    lastOutputDir: "",
  };

  function getSelectedModel() {
    return uState.models.find((m) => m.id === uState.selectedModelId) || uState.models[0] || null;
  }

  function isKandinskySelected() {
    const m = getSelectedModel();
    return Boolean(m && m.engine === "kandinsky");
  }

  function isNeuralSelected() {
    const m = getSelectedModel();
    return Boolean(m && m.engine === "neural_sdxl");
  }

  function setSegmentedActive(containerId, attrName, activeVal) {
    document.querySelectorAll(`#${containerId} [data-${attrName}]`).forEach((btn) => {
      const val = btn.getAttribute(`data-${attrName}`);
      const isAct = val === activeVal;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-pressed", String(isAct));
    });
  }

  function markCustomPreset() {
    uState.customPreset = true;
    const badge = $("up-preset-badge");
    if (badge) badge.textContent = "Свой";
    if (uState.workMode === "filter") {
      setSegmentedActive("up-filter-preset-segmented", "up-fpreset", "__custom__");
      const summary = $("up-filter-summary");
      if (summary) summary.textContent = "Настроено вручную в разделе «Тонкие настройки»";
    } else {
      setSegmentedActive("up-preset-segmented", "up-preset", "__custom__");
      const summary = $("up-preset-summary");
      if (summary) summary.textContent = "Настроено вручную в разделе «Тонкие настройки»";
    }
  }

  function pickPreferredUpscaleModelId() {
    if (
      uState.lastUpscaleModelId &&
      uState.models.some((m) => m.id === uState.lastUpscaleModelId && m.engine !== "neural_sdxl")
    ) {
      return uState.lastUpscaleModelId;
    }
    const installedUp = uState.models.find((m) => m.engine !== "neural_sdxl" && m.installed);
    if (installedUp) return installedUp.id;
    const firstUp = uState.models.find((m) => m.engine !== "neural_sdxl");
    return firstUp ? firstUp.id : uState.selectedModelId;
  }

  function setWorkMode(mode, { save = true, applyPreset = true } = {}) {
    const clean = mode === "filter" ? "filter" : "upscale";
    if (uState.workMode === "upscale" && clean === "filter" && !isNeuralSelected()) {
      uState.lastUpscaleModelId = uState.selectedModelId;
    }
    uState.workMode = clean;
    setSegmentedActive("up-work-mode-segmented", "up-work-mode", clean);
    const sufEl = $("input-up-suffix");
    if (clean === "filter") {
      if (uState.models.some((m) => m.id === "neural_sdxl_filter")) {
        uState.selectedModelId = "neural_sdxl_filter";
      }
      if (sufEl && (sufEl.value === "_4x" || sufEl.value === "_2x" || sufEl.value === "_1x" || sufEl.value === "_up" || !sufEl.value.trim())) {
        sufEl.value = "_ai";
      }
      if (applyPreset) {
        applyFilterPreset(uState.filterPreset, { save: false });
      }
    } else {
      if (isNeuralSelected()) {
        uState.selectedModelId = pickPreferredUpscaleModelId();
      }
      if (sufEl && (sufEl.value === "_ai" || !sufEl.value.trim())) {
        const curScale = $("select-up-scale-mode")?.value || "4x";
        sufEl.value = curScale === "exact" ? "_up" : `_${curScale}`;
      }
      if (applyPreset) {
        applyQualityPreset(uState.qualityPreset, { save: false });
      }
    }
    if (save) {
      try {
        window.localStorage.setItem("mt_upscaler_work_mode", clean);
      } catch (_) {}
    }
    renderModelsList();
    renderFaceModelsGrid();
    syncOptionsUI();
  }

  function setFilterStyle(style, { save = true } = {}) {
    const clean = ["photoreal", "cinematic", "clean_photo"].includes(style) ? style : "photoreal";
    uState.filterStyle = clean;
    setSegmentedActive("up-filter-style-segmented", "up-fstyle", clean);
    if (save) {
      try {
        window.localStorage.setItem("mt_upscaler_filter_style", clean);
      } catch (_) {}
    }
  }

  function applyFilterPreset(presetKey, { save = true } = {}) {
    const key = FILTER_PRESETS[presetKey] ? presetKey : "balanced";
    uState.filterPreset = key;
    uState.customPreset = false;
    const cfg = FILTER_PRESETS[key];

    setSegmentedActive("up-filter-preset-segmented", "up-fpreset", key);
    if (uState.workMode === "filter") {
      const badge = $("up-preset-badge");
      if (badge) badge.textContent = cfg.label;
    }
    const summary = $("up-filter-summary");
    if (summary) summary.textContent = cfg.summary;

    const sRange = $("range-up-f-strength");
    if (sRange) {
      sRange.value = String(cfg.strength);
      const sVal = $("val-up-f-strength");
      if (sVal) sVal.textContent = Number(cfg.strength).toFixed(2);
    }
    const cnRange = $("range-up-f-cn");
    if (cnRange) {
      cnRange.value = String(cfg.controlnet);
      const cnVal = $("val-up-f-cn");
      if (cnVal) cnVal.textContent = Number(cfg.controlnet).toFixed(2);
    }
    const colRange = $("range-up-f-color");
    if (colRange) {
      colRange.value = String(cfg.color_match);
      const colVal = $("val-up-f-color");
      if (colVal) colVal.textContent = `${cfg.color_match}%`;
    }
    if (save) {
      try {
        window.localStorage.setItem("mt_upscaler_filter_preset", key);
      } catch (_) {}
    }
    syncOptionsUI();
  }

  function applyQualityPreset(presetKey, { save = true } = {}) {
    const key = QUALITY_PRESETS[presetKey] ? presetKey : "balanced";
    uState.qualityPreset = key;
    uState.customPreset = false;
    const preset = QUALITY_PRESETS[key];
    const isK = isKandinskySelected();
    const cfg = isK ? preset.kandinsky : preset.onnx;

    setSegmentedActive("up-preset-segmented", "up-preset", key);
    if (uState.workMode === "upscale") {
      const badge = $("up-preset-badge");
      if (badge) badge.textContent = preset.label;
    }
    const summary = $("up-preset-summary");
    if (summary) summary.textContent = cfg.summary;

    const fmtSel = $("select-up-format");
    if (fmtSel) fmtSel.value = cfg.format;
    const qRange = $("range-up-quality");
    if (qRange) {
      qRange.value = String(cfg.quality);
      const qVal = $("val-up-quality");
      if (qVal) qVal.textContent = `${cfg.quality}%`;
    }
    if (isK) {
      const cRange = $("range-up-creativity");
      if (cRange) {
        cRange.value = String(cfg.creativity);
        const cVal = $("val-up-creativity");
        if (cVal) cVal.textContent = String(cfg.creativity);
      }
      const kOv = $("select-up-k-overlap");
      if (kOv) kOv.value = String(cfg.overlap);
    } else {
      const tSel = $("select-up-tile-size");
      if (tSel) tSel.value = String(cfg.tile_size);
      const ovSel = $("select-up-overlap");
      if (ovSel) ovSel.value = String(cfg.overlap);
    }
    const fStr = $("range-up-face-strength");
    if (fStr) {
      fStr.value = String(preset.face_strength);
      const fStrVal = $("val-up-face-strength");
      if (fStrVal) fStrVal.textContent = `${preset.face_strength}%`;
    }
    const fFid = $("range-up-face-fidelity");
    if (fFid) {
      fFid.value = String(preset.face_fidelity);
      const fFidVal = $("val-up-face-fidelity");
      if (fFidVal) fFidVal.textContent = Number(preset.face_fidelity).toFixed(2);
    }
    if (save) {
      try {
        window.localStorage.setItem("mt_upscaler_preset", key);
      } catch (_) {}
    }
    syncOptionsUI();
  }

  function setScaleMode(mode) {
    const clean = ["1x", "2x", "4x", "exact"].includes(mode) ? mode : "4x";
    const scaleSel = $("select-up-scale-mode");
    if (scaleSel) scaleSel.value = clean;
    setSegmentedActive("up-scale-segmented", "up-scale", clean);
    const sufEl = $("input-up-suffix");
    if (sufEl && (sufEl.value === "_4x" || sufEl.value === "_2x" || sufEl.value === "_1x")) {
      if (clean !== "exact") sufEl.value = `_${clean}`;
    }
    syncOptionsUI();
  }

  function getSelectedFaceModel() {
    if (!uState.selectedFaceModelId || uState.selectedFaceModelId === "none") return null;
    return uState.faceModels.find((m) => m.id === uState.selectedFaceModelId) || null;
  }

  function updateTabActivity() {
    const anyDl =
      uState.models.some((m) => m.downloading) ||
      uState.faceModels.some((m) => m.downloading) ||
      Object.values(uState.modelProgress).some((p) => p?.status === "downloading");
    MT.setToolActivity("upscaler", uState.running || anyDl, "normal");
  }

  function computePreviewTargetSize(item) {
    if (!item || !item.width || !item.height) return null;
    if (isNeuralSelected()) {
      return { w: item.width, h: item.height };
    }
    const model = getSelectedModel();
    const mScale = model ? Number(model.scale || 4) : 4;
    const mode = $("select-up-scale-mode")?.value || "4x";
    if (mode === "exact") {
      const exact = Math.max(64, Math.min(16384, Number($("num-up-exact-side")?.value) || 2048));
      const longest = Math.max(item.width, item.height);
      const ratio = exact / longest;
      return { w: Math.max(1, Math.round(item.width * ratio)), h: Math.max(1, Math.round(item.height * ratio)) };
    }
    const mult = mode === "1x" ? 1 : mode === "2x" ? 2 : mode === "4x" ? 4 : mScale;
    return { w: item.width * mult, h: item.height * mult };
  }

  function formatEta(sec) {
    if (sec == null || !Number.isFinite(sec) || sec <= 0) return "";
    if (sec < 60) return `~${Math.ceil(sec)} сек`;
    const m = Math.floor(sec / 60);
    const s = Math.ceil(sec % 60);
    return `~${m} мин ${String(s).padStart(2, "0")} сек`;
  }

  // ------------------------------------------------------------------
  // Models List (Sidebar)
  // ------------------------------------------------------------------
  function applyModelsStatus(payload) {
    if (!payload) return;
    if (Array.isArray(payload.models)) {
      uState.models = payload.models;
    }
    if (Array.isArray(payload.face_models)) {
      uState.faceModels = payload.face_models;
    }
    if (payload.hardware) {
      uState.hardware = payload.hardware;
    }
    if (uState.models.length && !uState.models.some((m) => m.id === uState.selectedModelId)) {
      const installed = uState.models.find((m) => m.installed);
      uState.selectedModelId = installed ? installed.id : uState.models[0].id;
    }
    if (
      uState.selectedFaceModelId !== "none" &&
      !uState.faceModels.some((m) => m.id === uState.selectedFaceModelId)
    ) {
      uState.selectedFaceModelId = "none";
    }
    renderModelsList();
    renderFaceModelsGrid();
    if (!uState.initializedPresets) {
      uState.initializedPresets = true;
      if (uState.workMode === "filter") {
        setFilterStyle(uState.filterStyle, { save: false });
        applyFilterPreset(uState.filterPreset, { save: false });
      } else {
        applyQualityPreset(uState.qualityPreset, { save: false });
      }
    } else {
      syncOptionsUI();
    }
    renderModelCallout();
    updateHeaderAndPills();
    updateTabActivity();
  }

  function startModelDownload(modelId) {
    const m = uState.models.find((item) => item.id === modelId);
    if (!m) return;
    uState.modelProgress[m.id] = { status: "downloading", percent: 0 };
    renderModelsList();
    renderModelCallout();
    updateTabActivity();
    window.pywebview.api.upscaler_download_model(m.id).then((res) => {
      if (res?.ok && res.already_installed && res.status) {
        delete uState.modelProgress[m.id];
        applyModelsStatus(res.status);
      } else if (!res?.ok || !res.downloading) {
        if (uState.modelProgress[m.id]?.status === "downloading") {
          delete uState.modelProgress[m.id];
        }
        renderModelsList();
        renderModelCallout();
        updateTabActivity();
        if (res?.error) MT.showToast(res.error, "error");
      }
    }).catch((err) => {
      if (uState.modelProgress[m.id]?.status === "downloading") {
        delete uState.modelProgress[m.id];
      }
      renderModelsList();
      renderModelCallout();
      updateTabActivity();
      MT.showToast(`Ошибка запуска загрузки: ${err?.message || err}`, "error");
    });
  }

  function renderModelCallout() {
    const box = $("up-model-callout");
    if (!box) return;
    const m = getSelectedModel();
    if (!m || m.installed) {
      box.classList.add("hidden");
      return;
    }
    const prog = uState.modelProgress[m.id];
    const isDl = Boolean(m.downloading || (prog && prog.status === "downloading"));
    box.classList.remove("hidden");
    box.classList.toggle("downloading", isDl);

    const titleEl = $("up-model-callout-title");
    const descEl = $("up-model-callout-desc");
    const progWrap = $("up-model-callout-prog");
    const progFill = $("up-model-callout-prog-fill");
    const dlBtn = $("btn-up-callout-download");
    const cancelBtn = $("btn-up-callout-cancel");

    if (isDl) {
      const pct = Math.max(0, Math.min(100, Number(prog?.percent || 0)));
      if (titleEl) titleEl.textContent = `Скачивание ${m.name} (${pct}%)`;
      if (descEl) descEl.textContent = prog?.message || "Загрузка весов модели...";
      progWrap?.classList.remove("hidden");
      if (progFill) progFill.style.width = `${pct}%`;
      dlBtn?.classList.add("hidden");
      cancelBtn?.classList.remove("hidden");
    } else {
      const sizeStr = m.size_label || `~${m.size_mb} МБ`;
      if (titleEl) titleEl.textContent = `Модель ${m.name} (${sizeStr}) не скачана`;
      if (descEl) descEl.textContent = "Скачай веса один раз локально, чтобы запустить обработку без интернета.";
      progWrap?.classList.add("hidden");
      if (dlBtn) {
        dlBtn.classList.remove("hidden");
        dlBtn.textContent = `Скачать (${sizeStr})`;
      }
      cancelBtn?.classList.add("hidden");
    }
  }

  function selectBaseModel(modelId) {
    const m = uState.models.find((item) => item.id === modelId);
    if (!m) return;
    const prevMode = uState.workMode;
    uState.selectedModelId = m.id;
    const isK = m.engine === "kandinsky";
    const isN = m.engine === "neural_sdxl";
    if (isN) {
      setWorkMode("filter", { save: true });
      if (prevMode !== "filter") MT.showToast("Режим переключён: ИИ-Фильтр (Neural Render SDXL)");
      return;
    }
    uState.lastUpscaleModelId = m.id;
    if (uState.workMode === "filter") {
      setWorkMode("upscale", { save: true, applyPreset: false });
      MT.showToast(`Режим переключён: Апскейл (${m.name})`);
    }
    const scaleSel = $("select-up-scale-mode");
    const curScale = scaleSel?.value || "4x";
    if (!isK && curScale === "1x") {
      setScaleMode(`${m.scale}x`);
    } else if (curScale !== "exact" && !isK) {
      setScaleMode(`${m.scale}x`);
    }
    renderModelsList();
    renderFaceModelsGrid();
    applyQualityPreset(uState.qualityPreset, { save: false });
    renderQueueList();
    updateHeaderAndPills();
  }

  function renderModelsList() {
    const list = $("upscaler-models-list");
    if (!list) return;
    list.innerHTML = "";
    for (const m of uState.models) {
      const isSel = m.id === uState.selectedModelId;
      const prog = uState.modelProgress[m.id];
      const isDl = Boolean(m.downloading || (prog && prog.status === "downloading"));
      const matchesMode =
        uState.workMode === "filter"
          ? m.engine === "neural_sdxl"
          : m.engine !== "neural_sdxl";

      const card = document.createElement("div");
      card.className = `up-model-card${isSel ? " active" : ""}${matchesMode ? "" : " mode-other"}`;
      card.dataset.modelId = m.id;

      const statusHtml = isDl
        ? `<span class="up-model-badge downloading">${prog?.percent || 0}%</span>`
        : m.installed
          ? `<span class="up-model-badge installed">Готова</span>`
          : `<span class="up-model-badge missing">${MT.escapeHtml(m.size_label || `~${m.size_mb} МБ`)}</span>`;

      const avoidHtml = m.avoid_for
        ? `<div class="up-model-warn">${MT.escapeHtml(m.avoid_for)}</div>`
        : "";

      card.innerHTML = `
        <div class="up-model-top">
          <span class="up-model-name" title="${MT.escapeHtml(m.name)}">${MT.escapeHtml(m.name)}</span>
          ${statusHtml}
        </div>
        <div class="up-model-desc">${MT.escapeHtml(m.desc || "")}</div>
        ${avoidHtml}
        ${isDl ? `<div class="up-model-prog"><div class="up-model-prog-fill" style="width:${prog?.percent || 0}%"></div></div>` : ""}
        <div class="up-model-footer">
          <span class="up-model-tag">${MT.escapeHtml(m.tag || `${m.scale}x`)}</span>
          <div class="up-model-actions"></div>
        </div>
      `;

      const actionsEl = card.querySelector(".up-model-actions");
      if (isDl) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-ghost btn-xs btn-danger-text";
        cancelBtn.textContent = "Отменить загрузку";
        cancelBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          window.pywebview.api.upscaler_cancel_model_download(m.id);
        });
        actionsEl.appendChild(cancelBtn);
      } else if (!m.installed) {
        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.className = "btn btn-secondary btn-xs";
        dlBtn.textContent = `Скачать (${m.size_label || `~${m.size_mb} МБ`})`;
        dlBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          selectBaseModel(m.id);
          startModelDownload(m.id);
        });
        actionsEl.appendChild(dlBtn);
      } else {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-ghost btn-xs btn-danger-text";
        delBtn.textContent = "Удалить веса";
        delBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const res = await window.pywebview.api.upscaler_delete_model(m.id);
          if (res?.ok && res.models_status) {
            applyModelsStatus(res.models_status);
            MT.showToast(`Модель ${m.name} удалена`);
          } else if (res?.error) {
            MT.showToast(res.error, "error");
          }
        });
        actionsEl.appendChild(delBtn);
      }

      card.addEventListener("click", () => selectBaseModel(m.id));
      list.appendChild(card);
    }
  }

  function renderFaceModelsGrid() {
    const grid = $("up-face-models-grid");
    if (!grid) return;
    grid.innerHTML = "";

    const offCard = document.createElement("div");
    offCard.className = `up-model-card up-face-option${uState.selectedFaceModelId === "none" ? " active" : ""}`;
    offCard.innerHTML = `
      <div class="up-model-top">
        <span class="up-model-name">Выкл</span>
        <span class="up-model-tag">3D / Без людей</span>
      </div>
      <div class="up-model-desc">Только базовый апскейл без доработки лиц. Подходит для 3D-рендеров, текстур, пейзажей и UI.</div>
    `;
    offCard.addEventListener("click", () => {
      uState.selectedFaceModelId = "none";
      renderFaceModelsGrid();
      updateHeaderAndPills();
    });
    grid.appendChild(offCard);

    for (const fm of uState.faceModels) {
      const isSel = fm.id === uState.selectedFaceModelId;
      const prog = uState.modelProgress[fm.id];
      const isDl = Boolean(fm.downloading || (prog && prog.status === "downloading"));

      const card = document.createElement("div");
      card.className = `up-model-card up-face-option${isSel ? " active" : ""}`;
      card.dataset.faceModelId = fm.id;

      const statusHtml = isDl
        ? `<span class="up-model-badge downloading">${prog?.percent || 0}%</span>`
        : fm.installed
          ? `<span class="up-model-badge installed">Готова</span>`
          : `<span class="up-model-badge missing">${MT.escapeHtml(fm.size_label || `~${fm.size_mb} МБ`)}</span>`;

      card.innerHTML = `
        <div class="up-model-top">
          <span class="up-model-name">${MT.escapeHtml(fm.name)}</span>
          <span class="up-model-tag">${MT.escapeHtml(fm.tag || "Лица")}</span>
          ${statusHtml}
        </div>
        <div class="up-model-desc">${MT.escapeHtml(fm.desc || "")}</div>
        ${isDl ? `<div class="up-model-prog"><div class="up-model-prog-fill" style="width:${prog?.percent || 0}%"></div></div>` : ""}
        <div class="up-model-actions"></div>
      `;

      const actionsEl = card.querySelector(".up-model-actions");
      if (isDl) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "btn btn-ghost btn-xs btn-danger-text";
        cancelBtn.textContent = "Отменить";
        cancelBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          window.pywebview.api.upscaler_cancel_model_download(fm.id);
        });
        actionsEl.appendChild(cancelBtn);
      } else if (!fm.installed) {
        const dlBtn = document.createElement("button");
        dlBtn.type = "button";
        dlBtn.className = "btn btn-secondary btn-xs";
        dlBtn.textContent = `Скачать (${fm.size_label || `~${fm.size_mb} МБ`})`;
        dlBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          uState.selectedFaceModelId = fm.id;
          uState.modelProgress[fm.id] = { status: "downloading", percent: 0 };
          renderFaceModelsGrid();
          updateTabActivity();
          try {
            const res = await window.pywebview.api.upscaler_download_model(fm.id);
            if (res?.ok && res.already_installed && res.status) {
              delete uState.modelProgress[fm.id];
              applyModelsStatus(res.status);
            } else if (!res?.ok || !res.downloading) {
              if (uState.modelProgress[fm.id]?.status === "downloading") {
                delete uState.modelProgress[fm.id];
              }
              renderFaceModelsGrid();
              updateTabActivity();
              if (res?.error) MT.showToast(res.error, "error");
            }
          } catch (err) {
            if (uState.modelProgress[fm.id]?.status === "downloading") {
              delete uState.modelProgress[fm.id];
            }
            renderFaceModelsGrid();
            updateTabActivity();
            MT.showToast(`Ошибка запуска загрузки: ${err?.message || err}`, "error");
          }
        });
        actionsEl.appendChild(dlBtn);
      } else {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-ghost btn-xs btn-danger-text";
        delBtn.textContent = "Удалить веса";
        delBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const res = await window.pywebview.api.upscaler_delete_model(fm.id);
          if (res?.ok && res.models_status) {
            applyModelsStatus(res.models_status);
            MT.showToast(`Модель ${fm.name} удалена`);
          } else if (res?.error) {
            MT.showToast(res.error, "error");
          }
        });
        actionsEl.appendChild(delBtn);
      }

      card.addEventListener("click", () => {
        uState.selectedFaceModelId = fm.id;
        renderFaceModelsGrid();
        updateHeaderAndPills();
      });
      grid.appendChild(card);
    }

    const activeFace = getSelectedFaceModel();
    const badge = $("up-face-active-badge");
    if (badge) {
      badge.textContent = activeFace ? activeFace.name : "Выкл";
    }
    $("up-face-controls")?.classList.toggle("hidden", !activeFace);
    $("up-face-fidelity-wrap")?.classList.toggle("hidden", !activeFace?.supports_fidelity);

    // Warn when pairing face restoration with non-photo base models
    const nonPhotoBase = uState.selectedModelId === "4x_ultrasharp" || uState.selectedModelId === "realesrgan_x4_anime";
    $("up-face-combo-warning")?.classList.toggle("hidden", !(activeFace && nonPhotoBase));
  }

  // ------------------------------------------------------------------
  // Queue Management
  // ------------------------------------------------------------------
  function addInspectedItems(items) {
    if (!Array.isArray(items) || !items.length) return;
    const existing = new Set(uState.queue.map((i) => i.path.toLowerCase()));
    let added = 0;
    for (const item of items) {
      if (!item?.path) continue;
      const key = item.path.toLowerCase();
      if (existing.has(key)) continue;
      existing.add(key);
      uState.queue.push({
        ...item,
        status: "pending",
        out_path: "",
        out_preview_url: "",
        out_width: 0,
        out_height: 0,
        out_size_label: "",
        manual_save: false,
        saved: false,
        saved_path: "",
        suggested_name: "",
        error: "",
      });
      added += 1;
    }
    if (uState.selectedIdx < 0 && uState.queue.length > 0) {
      uState.selectedIdx = 0;
    }
    renderQueueList();
    renderPreview();
    updateHeaderAndPills();
    if (added > 0) {
      MT.showToast(`Добавлено в очередь апскейла: ${added}`, "success");
    }
  }

  function renderQueueList() {
    const list = $("upscaler-queue-list");
    const cnt = $("upscaler-queue-count");
    if (cnt) cnt.textContent = String(uState.queue.length);
    const clearBtn = $("btn-up-clear-queue");
    if (clearBtn) clearBtn.disabled = uState.running || uState.queue.length === 0;
    const clearInlineBtn = $("btn-up-clear-queue-inline");
    if (clearInlineBtn) {
      clearInlineBtn.classList.toggle("hidden", uState.queue.length === 0);
      clearInlineBtn.disabled = uState.running;
    }
    if (!list) return;
    list.innerHTML = "";
    if (!uState.queue.length) {
      list.innerHTML = '<div class="history-empty">Перетащи изображения или папку с текстурами и рендерами</div>';
      return;
    }
    const isFilter = isNeuralSelected();
    uState.queue.forEach((item, idx) => {
      const target = computePreviewTargetSize(item);
      let resText = item.format || "";
      if (item.width && item.height) {
        if (isFilter || (target && target.w === item.width && target.h === item.height)) {
          resText = `${item.width}×${item.height} · 1x`;
        } else if (target) {
          resText = `${item.width}×${item.height} → ${target.w}×${target.h}`;
        } else {
          resText = `${item.width}×${item.height}`;
        }
      }
      const stLabels = {
        pending: "Готов",
        processing: "В работе...",
        done: "Готово",
        error: "Ошибка",
      };
      let stClass = item.status || "pending";
      let stText = stLabels[item.status] || "Готов";
      if (item.status === "done" && item.manual_save) {
        if (item.saved) {
          stClass = "done";
          stText = "Сохранено";
        } else {
          stClass = "preview-ready";
          stText = "Скачать";
        }
      }
      const canInlineDownload = Boolean(item.status === "done" && item.manual_save && item.out_path);
      const statusOrDlHtml = canInlineDownload
        ? `<button type="button" class="up-queue-dl${item.saved ? " saved" : ""}" title="${item.saved ? "Скачать ещё раз" : "Скачать файл"}" aria-label="${item.saved ? "Скачать ещё раз" : "Скачать файл"}">
             <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
             <span>${item.saved ? "Сохр." : "Скачать"}</span>
           </button>`
        : `<span class="up-queue-status ${MT.escapeHtml(stClass)}" title="${MT.escapeHtml(item.error || stText)}">${MT.escapeHtml(stText)}</span>`;
      const row = document.createElement("div");
      row.className = `up-queue-item${idx === uState.selectedIdx ? " active" : ""}`;
      row.innerHTML = `
        <img class="up-queue-thumb" src="${MT.escapeHtml(item.thumb_url || item.preview_url || "")}" alt="" loading="lazy" />
        <div class="up-queue-info">
          <div class="up-queue-name" title="${MT.escapeHtml(item.name)}">${MT.escapeHtml(item.name)}</div>
          <div class="up-queue-meta" title="${MT.escapeHtml(item.error || resText)}">${MT.escapeHtml(item.status === "error" && item.error ? item.error : resText)}</div>
        </div>
        ${statusOrDlHtml}
        <button type="button" class="btn-icon btn-icon-xs up-queue-rm" title="Убрать из очереди" aria-label="Убрать из очереди"${uState.running ? " disabled" : ""}>
          <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      `;
      row.addEventListener("click", (e) => {
        if (e.target.closest(".up-queue-rm") || e.target.closest(".up-queue-dl")) return;
        uState.selectedIdx = idx;
        if (!item.out_preview_url && uState.previewMode !== "orig") {
          uState.previewMode = "orig";
        }
        Array.from(list.children).forEach((el, i) => el.classList.toggle("active", i === idx));
        renderPreview();
        updateHeaderAndPills();
      });
      const dlBtn = row.querySelector(".up-queue-dl");
      if (dlBtn) {
        dlBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          downloadManualItem(item);
        });
      }
      row.querySelector(".up-queue-rm").addEventListener("click", (e) => {
        e.stopPropagation();
        if (uState.running) return;
        const removed = uState.queue.splice(idx, 1)[0];
        if (removed?.manual_save && removed.out_path) {
          window.pywebview.api.upscaler_clear_staged([removed.out_path]);
        }
        if (uState.selectedIdx >= uState.queue.length) {
          uState.selectedIdx = uState.queue.length - 1;
        }
        renderQueueList();
        renderPreview();
        updateHeaderAndPills();
      });
      list.appendChild(row);
    });
  }

  // ------------------------------------------------------------------
  // Header, Preview & Wipe Divider
  // ------------------------------------------------------------------
  function updateHeaderAndPills() {
    const item = uState.queue[uState.selectedIdx] || null;
    const model = getSelectedModel();
    const faceModel = getSelectedFaceModel();
    const titleEl = $("up-selected-title");
    const subEl = $("up-selected-sub");
    const modelPill = $("up-pill-model");
    const facePill = $("up-pill-face");
    const hwPill = $("up-pill-hw");

    const isFilter = isNeuralSelected();
    if (titleEl) {
      titleEl.textContent = item
        ? item.name
        : isFilter
          ? "Очередь ИИ-фильтра пуста"
          : "Очередь апскейла пуста";
    }
    if (subEl) {
      if (item) {
        const target = computePreviewTargetSize(item);
        const sameSize = !target || (target.w === item.width && target.h === item.height);
        const dimStr = sameSize
          ? `${item.width}×${item.height} (1x)`
          : `${item.width}×${item.height} → ${target.w}×${target.h}`;
        subEl.textContent = `${dimStr} · ${item.format} · ${item.size_label}`;
      } else {
        subEl.textContent = isFilter
          ? "Добавь фото или 3D-рендер для улучшения света, материалов и микротекстур (1x)"
          : "Добавь 1 или несколько изображений для локального AI-апскейла 2x / 4x";
      }
    }
    const emptyTextEl = $("up-preview-empty-text");
    if (emptyTextEl) {
      emptyTextEl.textContent = isFilter
        ? "Перетащи фото или 3D-рендер, чтобы улучшить материалы, свет и текстуры"
        : "Перетащи изображения или папку с текстурами и рендерами, чтобы начать локальный AI-апскейл";
    }
    const statusEl = $("up-status-text");
    if (
      statusEl &&
      !uState.running &&
      (statusEl.textContent === "Готов к локальному AI-апскейлу" ||
        statusEl.textContent === "Готов к применению ИИ-фильтра")
    ) {
      statusEl.textContent = isFilter ? "Готов к применению ИИ-фильтра" : "Готов к локальному AI-апскейлу";
    }
    const devSel = $("select-up-device");
    if (devSel) {
      const gpuOpt = devSel.querySelector('option[value="gpu"]');
      if (gpuOpt) {
        gpuOpt.textContent = uState.hardware?.gpu_available
          ? `Видеокарта (${uState.hardware.gpu_label || "GPU"})`
          : "Видеокарта (GPU не обнаружена)";
      }
    }
    if (modelPill) {
      modelPill.textContent = model
        ? model.engine === "kandinsky"
          ? `${model.name} (W4A8)`
          : model.engine === "neural_sdxl"
            ? `${model.name} (ИИ-Фильтр)`
            : `${model.name} (${model.scale}x)`
        : "Модель не выбрана";
      modelPill.classList.toggle("meta-pill-off", !model?.installed);
    }
    if (facePill) {
      facePill.classList.toggle("hidden", !faceModel);
      if (faceModel) {
        facePill.textContent = `+ ${faceModel.name}`;
        facePill.classList.toggle("meta-pill-off", !faceModel.installed);
      }
    }
    if (hwPill) {
      const gpuLabel = uState.hardware?.gpu_label || "CPU";
      hwPill.textContent = gpuLabel;
      hwPill.classList.toggle("meta-pill-off", !uState.hardware?.gpu_available);
    }

    const hasOut = Boolean(item?.out_path);
    $("btn-up-to-conv")?.classList.toggle("hidden", !hasOut);
    $("btn-up-stage-ab")?.classList.toggle("hidden", !hasOut);
    renderModelCallout();
    updateDownloadButtons();

    // Sync tool footer pill when upscaler tab is active
    if (MT.state.activeTool === "upscaler") {
      const pillText = $("tool-footer-pill-text");
      if (pillText) {
        const eng = isNeuralSelected()
          ? "Neural SDXL"
          : isKandinskySelected()
            ? "Kandinsky W4A8"
            : "ONNX";
        pillText.textContent = uState.hardware?.gpu_available
          ? `${eng} · ${uState.hardware.gpu_label}`
          : `${eng} · CPU режим`;
      }
    }
  }

  function applyWipePosition() {
    const pct = Math.max(2, Math.min(98, uState.wipePos * 100));
    const beforeImg = $("up-preview-img-before");
    const afterImg = $("up-preview-img-after");
    const handle = $("up-wipe-handle");
    if (uState.previewMode === "wipe") {
      if (beforeImg) beforeImg.style.clipPath = `inset(0 ${100 - pct}% 0 0)`;
      if (afterImg) afterImg.style.clipPath = `inset(0 0 0 ${pct}%)`;
    } else {
      if (beforeImg) beforeImg.style.clipPath = "";
      if (afterImg) afterImg.style.clipPath = "";
    }
    if (handle) {
      handle.style.left = `${pct}%`;
      handle.setAttribute("aria-valuenow", String(Math.round(pct)));
    }
  }

  function renderPreview() {
    const item = uState.queue[uState.selectedIdx] || null;
    const emptyEl = $("up-preview-empty");
    const stageEl = $("up-preview-stage");
    const beforeImg = $("up-preview-img-before");
    const afterImg = $("up-preview-img-after");
    const handle = $("up-wipe-handle");
    const lblBefore = $("up-wipe-label-before");
    const lblAfter = $("up-wipe-label-after");
    const hdrWarn = $("up-hdr-warning");
    const metaPill = $("up-preview-meta");

    const hasOut = Boolean(item?.out_preview_url);
    $("btn-up-prev-out").disabled = !hasOut;
    $("btn-up-prev-wipe").disabled = !hasOut;
    if (!hasOut && uState.previewMode !== "orig") {
      uState.previewMode = "orig";
    }

    const prevBtns = [
      ["btn-up-prev-orig", "orig"],
      ["btn-up-prev-out", "out"],
      ["btn-up-prev-wipe", "wipe"],
    ];
    for (const [id, mode] of prevBtns) {
      const el = $(id);
      if (el) {
        const isAct = uState.previewMode === mode;
        el.classList.toggle("active", isAct);
        el.setAttribute("aria-pressed", String(isAct));
      }
    }

    if (!item) {
      emptyEl?.classList.remove("hidden");
      stageEl?.classList.add("hidden");
      stageEl?.classList.remove("wipe-mode");
      hdrWarn?.classList.add("hidden");
      metaPill?.classList.add("hidden");
      if (beforeImg) beforeImg.removeAttribute("src");
      if (afterImg) afterImg.removeAttribute("src");
      return;
    }

    emptyEl?.classList.add("hidden");
    stageEl?.classList.remove("hidden");
    hdrWarn?.classList.toggle("hidden", !item.is_hdr);

    if (metaPill) {
      if (hasOut && item.out_width && item.out_height) {
        const same = item.out_width === item.width && item.out_height === item.height;
        const dim = same ? `${item.out_width}×${item.out_height}` : `${item.width}×${item.height} → ${item.out_width}×${item.out_height}`;
        metaPill.textContent = item.out_size_label ? `${dim} · ${item.out_size_label}` : dim;
        metaPill.classList.remove("hidden");
      } else if (item.width && item.height) {
        metaPill.textContent = `${item.width}×${item.height} · ${item.size_label || item.format || ""}`.replace(/ · $/, "");
        metaPill.classList.remove("hidden");
      } else {
        metaPill.classList.add("hidden");
      }
    }

    const isWipe = uState.previewMode === "wipe";
    stageEl?.classList.toggle("wipe-mode", isWipe);
    lblBefore?.classList.toggle("hidden", !isWipe);
    lblAfter?.classList.toggle("hidden", !isWipe);

    if (uState.previewMode === "orig") {
      beforeImg.src = item.preview_url || "";
      beforeImg.style.clipPath = "";
      afterImg.style.clipPath = "";
      beforeImg.classList.remove("hidden");
      afterImg.classList.add("hidden");
      handle.classList.add("hidden");
    } else if (uState.previewMode === "out") {
      beforeImg.src = item.out_preview_url || item.preview_url || "";
      beforeImg.style.clipPath = "";
      afterImg.style.clipPath = "";
      beforeImg.classList.remove("hidden");
      afterImg.classList.add("hidden");
      handle.classList.add("hidden");
    } else {
      beforeImg.src = item.preview_url || "";
      afterImg.src = item.out_preview_url || "";
      beforeImg.classList.remove("hidden");
      afterImg.classList.remove("hidden");
      handle.classList.remove("hidden");
      applyWipePosition();
    }
  }

  // ------------------------------------------------------------------
  // Options & Batch Execution
  // ------------------------------------------------------------------
  function getManualReadyItems() {
    return uState.queue.filter((it) => it.manual_save && it.status === "done" && it.out_path);
  }

  function updateDownloadButtons() {
    const item = uState.queue[uState.selectedIdx] || null;
    const manualReady = getManualReadyItems();
    const canDownloadSelected = Boolean(item && item.manual_save && item.status === "done" && item.out_path);

    const prevBtn = $("btn-up-download-current");
    const prevLbl = $("btn-up-download-current-label");
    if (prevBtn) {
      prevBtn.classList.toggle("hidden", !canDownloadSelected);
      prevBtn.classList.toggle("btn-primary", !item?.saved);
      prevBtn.classList.toggle("btn-secondary", Boolean(item?.saved));
      if (prevLbl) {
        prevLbl.textContent = item?.saved ? "Скачать снова" : "Скачать";
      }
    }

    const dockBtn = $("btn-up-dock-download");
    const dockLbl = $("btn-up-dock-download-label");
    const targetItem = canDownloadSelected ? item : (manualReady.length === 1 ? manualReady[0] : null);
    if (dockBtn) {
      dockBtn.classList.toggle("hidden", !targetItem);
      dockBtn.classList.toggle("btn-primary", !targetItem?.saved);
      dockBtn.classList.toggle("btn-secondary", Boolean(targetItem?.saved));
      if (dockLbl) {
        dockLbl.textContent = targetItem?.saved ? "Скачать снова" : "Скачать";
      }
    }

    const dockAllBtn = $("btn-up-dock-download-all");
    if (dockAllBtn) {
      const showAll = manualReady.length > 1;
      dockAllBtn.classList.toggle("hidden", !showAll);
      if (showAll) {
        dockAllBtn.textContent = `Скачать все (${manualReady.length})`;
      }
    }

    $("btn-up-open-dir")?.classList.toggle("hidden", !uState.lastOutputDir);
  }

  async function downloadManualItem(targetItem) {
    if (!targetItem?.out_path || !targetItem.manual_save) return;
    const res = await window.pywebview.api.upscaler_save_result(targetItem.out_path);
    if (res?.ok) {
      targetItem.saved = true;
      targetItem.saved_path = res.saved_path || "";
      if (res.saved_dir) uState.lastOutputDir = res.saved_dir;
      renderQueueList();
      updateHeaderAndPills();
      MT.showToast(`Сохранено: ${res.name || targetItem.suggested_name || targetItem.name}`, "success");
    } else if (res && !res.cancelled && res.error) {
      MT.showToast(res.error, "error");
    }
  }

  async function downloadAllManualItems() {
    const ready = getManualReadyItems();
    if (!ready.length) return;
    const res = await window.pywebview.api.upscaler_save_all_results(ready.map((it) => it.out_path));
    if (res?.ok) {
      const savedMap = res.saved_map || {};
      ready.forEach((it) => {
        if (savedMap[it.out_path]) {
          it.saved = true;
          it.saved_path = savedMap[it.out_path];
        }
      });
      if (res.saved_dir) uState.lastOutputDir = res.saved_dir;
      renderQueueList();
      updateHeaderAndPills();
      MT.showToast(`Сохранено файлов: ${res.saved_count || ready.length}`, "success");
    } else if (res && !res.cancelled && res.error) {
      MT.showToast(res.error, "error");
    }
  }

  function syncOptionsUI() {
    const isK = isKandinskySelected();
    const isN = isNeuralSelected();
    const isFilter = uState.workMode === "filter" && isN;

    $("up-mode-upscale-wrap")?.classList.toggle("hidden", isFilter);
    $("up-mode-filter-wrap")?.classList.toggle("hidden", !isFilter);
    $("up-filter-style-wrap")?.classList.toggle("hidden", !isFilter);

    const startLbl = $("btn-up-start-label");
    if (startLbl) {
      startLbl.textContent = isN ? "Применить ИИ-фильтр" : "Запустить апскейл";
    }

    const perfLbl = $("up-perf-toggle-label");
    if (perfLbl) {
      perfLbl.textContent = isN
        ? "Тонкие настройки (промпт, Denoise, ControlNet, Seed, формат, лица)"
        : isK
          ? "Тонкие настройки (креативность, формат, перекрытие, лица)"
          : "Тонкие настройки (формат, тайлы, PBR, альфа, лица)";
    }

    $("btn-up-scale-1x")?.classList.toggle("hidden", !isK);
    $("up-creativity-wrap")?.classList.toggle("hidden", !isK);
    $("up-kandinsky-overlap-wrap")?.classList.toggle("hidden", !isK);
    $("up-onnx-tile-wrap")?.classList.toggle("hidden", isK || isN);
    $("up-onnx-overlap-wrap")?.classList.toggle("hidden", isK || isN);

    $("up-neural-prompt-wrap")?.classList.toggle("hidden", !isN);
    $("up-neural-strength-wrap")?.classList.toggle("hidden", !isN);
    $("up-neural-cn-wrap")?.classList.toggle("hidden", !isN);
    $("up-neural-color-wrap")?.classList.toggle("hidden", !isN);
    $("up-neural-seed-wrap")?.classList.toggle("hidden", !isN);

    const scaleMode = $("select-up-scale-mode")?.value || "4x";
    setSegmentedActive("up-scale-segmented", "up-scale", scaleMode);
    $("up-exact-side-wrap")?.classList.toggle("hidden", scaleMode !== "exact");
    const fmt = ($("select-up-format")?.value || "source").toUpperCase();
    const showQ = fmt === "JPEG" || fmt === "WEBP" || fmt === "SOURCE";
    $("up-quality-wrap")?.classList.toggle("hidden", !showQ);
    const outMode = $("select-up-out-mode")?.value || "same_dir";
    try {
      window.localStorage.setItem("mt_upscaler_out_mode", outMode);
    } catch (_) {}
    $("up-custom-dir-wrap")?.classList.toggle("hidden", outMode !== "custom_dir");
    $("up-manual-save-hint")?.classList.toggle("hidden", outMode !== "manual");
    renderQueueList();
    updateHeaderAndPills();
  }

  function setRunningUI(running) {
    uState.running = running;
    $("btn-up-start").disabled = running;
    $("btn-up-cancel")?.classList.toggle("hidden", !running);
    const addBtn = $("btn-up-add-images");
    const folderBtn = $("btn-up-add-folder");
    const clearBtn = $("btn-up-clear-queue");
    const clearInlineBtn = $("btn-up-clear-queue-inline");
    if (addBtn) addBtn.disabled = running;
    if (folderBtn) folderBtn.disabled = running;
    if (clearBtn) clearBtn.disabled = running || uState.queue.length === 0;
    if (clearInlineBtn) clearInlineBtn.disabled = running;
    updateTabActivity();
  }

  function findQueueItem(filePath, fileIndex) {
    if (filePath) {
      const low = String(filePath).toLowerCase();
      const byPath = uState.queue.findIndex((it) => String(it.path || "").toLowerCase() === low);
      if (byPath >= 0) return { item: uState.queue[byPath], idx: byPath };
    }
    const idx = Number(fileIndex);
    if (Number.isInteger(idx) && idx >= 0 && idx < uState.queue.length) {
      return { item: uState.queue[idx], idx };
    }
    return { item: null, idx: -1 };
  }

  async function startBatch(forceDevice = null) {
    if (uState.running || uState.starting) return;
    if (!uState.queue.length) {
      MT.showToast("Добавь изображения в очередь апскейла", "error");
      return;
    }
    const model = getSelectedModel();
    if (!model || !model.installed) {
      MT.showToast("Сначала скачай выбранную модель в левой панели", "error");
      return;
    }
    const faceModel = getSelectedFaceModel();
    if (faceModel && !faceModel.installed) {
      MT.showToast(`Сначала скачай модель восстановления лиц ${faceModel.name}`, "error");
      return;
    }

    const isFilter = isNeuralSelected();
    const fPresetCfg = FILTER_PRESETS[uState.filterPreset] || FILTER_PRESETS.balanced;
    const options = {
      model_id: model.id,
      quality_preset: isFilter ? uState.filterPreset : uState.qualityPreset,
      scale_mode: isFilter ? "1x" : ($("select-up-scale-mode")?.value || `${model.scale}x`),
      exact_side: Number($("num-up-exact-side")?.value) || 2048,
      seamless: Boolean($("toggle-up-seamless")?.checked),
      preserve_alpha: $("toggle-up-alpha")?.checked !== false,
      format: $("select-up-format")?.value || "source",
      quality: Number($("range-up-quality")?.value) || 95,
      suffix: ($("input-up-suffix")?.value || (isFilter ? "_ai" : `_${model.scale}x`)).trim(),
      output_mode: $("select-up-out-mode")?.value || "same_dir",
      output_dir: ($("input-up-out-dir")?.value || "").trim(),
      tile_size: $("select-up-tile-size")?.value || "auto",
      overlap: Number($("select-up-overlap")?.value) || 24,
      creativity: Number($("range-up-creativity")?.value ?? 4),
      kandinsky_overlap: Number($("select-up-k-overlap")?.value ?? 0.25),
      filter_style: uState.filterStyle,
      filter_prompt: ($("input-up-filter-prompt")?.value || "").trim(),
      filter_strength: Number($("range-up-f-strength")?.value ?? fPresetCfg.strength),
      filter_controlnet: Number($("range-up-f-cn")?.value ?? fPresetCfg.controlnet),
      filter_steps: fPresetCfg.steps,
      filter_guidance: fPresetCfg.guidance,
      filter_color_match: (Number($("range-up-f-color")?.value ?? fPresetCfg.color_match)) / 100,
      filter_seed: (() => {
        const raw = $("num-up-f-seed")?.value;
        if (raw === undefined || raw === null || String(raw).trim() === "") return 42;
        const parsed = Number(raw);
        return Number.isFinite(parsed) ? Math.max(0, Math.round(parsed)) % 2147483647 : 42;
      })(),
      device: forceDevice || ($("select-up-device")?.value || "auto"),
      face_restore: faceModel ? faceModel.id : "none",
      face_strength: (Number($("range-up-face-strength")?.value) || 85) / 100,
      face_fidelity: Number($("range-up-face-fidelity")?.value ?? 0.55),
    };

    if (options.output_mode === "custom_dir" && !options.output_dir) {
      MT.showToast("Выбери папку для сохранения результатов", "error");
      return;
    }

    const oldStaged = uState.queue
      .filter((it) => it.manual_save && it.out_path)
      .map((it) => it.out_path);
    const prevSnapshots = uState.queue.map((it) => ({
      status: it.status,
      out_path: it.out_path,
      out_preview_url: it.out_preview_url,
      manual_save: it.manual_save,
      saved: it.saved,
      saved_path: it.saved_path,
      suggested_name: it.suggested_name,
      error: it.error,
    }));

    const files = uState.queue.map((i) => i.path);
    uState.starting = true;
    uState.lastOutputDir = "";
    uState.queue.forEach((it) => {
      it.status = "pending";
      it.out_path = "";
      it.out_preview_url = "";
      it.manual_save = options.output_mode === "manual";
      it.saved = false;
      it.saved_path = "";
      it.suggested_name = "";
      it.error = "";
    });
    renderQueueList();
    renderPreview();
    updateHeaderAndPills();
    setRunningUI(true);
    $("up-progress-fill").style.width = "2%";
    $("up-status-text").textContent = `Запуск ${model.name}...`;
    $("up-counter").textContent = `0 / ${files.length}`;
    $("btn-up-open-dir")?.classList.add("hidden");

    let res;
    try {
      res = await window.pywebview.api.upscaler_start_batch(files, options);
    } catch (err) {
      uState.starting = false;
      uState.queue.forEach((it, idx) => {
        if (prevSnapshots[idx]) Object.assign(it, prevSnapshots[idx]);
      });
      setRunningUI(false);
      renderQueueList();
      renderPreview();
      updateHeaderAndPills();
      MT.showToast(`Ошибка запуска апскейла: ${err?.message || err}`, "error");
      return;
    }
    uState.starting = false;
    if (!res?.ok) {
      uState.queue.forEach((it, idx) => {
        if (prevSnapshots[idx]) Object.assign(it, prevSnapshots[idx]);
      });
      setRunningUI(false);
      renderQueueList();
      renderPreview();
      updateHeaderAndPills();
      if (res?.render_busy && !forceDevice) {
        $("up-render-busy-banner")?.classList.remove("hidden");
        MT.showToast(res.error || "Идёт рендер Blender", "error");
      } else {
        MT.showToast(res?.error || "Не удалось запустить апскейл", "error");
      }
      return;
    }
    $("up-render-busy-banner")?.classList.add("hidden");
    if (oldStaged.length) {
      window.pywebview.api.upscaler_clear_staged(oldStaged);
    }
  }

  // ------------------------------------------------------------------
  // Event Binding & Backend Events
  // ------------------------------------------------------------------
  function bindEvents() {
    const pickImages = async () => {
      if (uState.running || uState.starting) {
        MT.showToast("Дождись окончания обработки");
        return;
      }
      const res = await window.pywebview.api.upscaler_pick_images();
      if (res?.ok) addInspectedItems(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    };
    $("btn-up-add-images")?.addEventListener("click", pickImages);
    $("btn-up-empty-pick")?.addEventListener("click", pickImages);

    $("btn-up-callout-download")?.addEventListener("click", () => {
      const m = getSelectedModel();
      if (m && !m.installed) startModelDownload(m.id);
    });
    $("btn-up-callout-cancel")?.addEventListener("click", () => {
      const m = getSelectedModel();
      if (m) window.pywebview.api.upscaler_cancel_model_download(m.id);
    });

    $("btn-up-add-folder")?.addEventListener("click", async () => {
      if (uState.running || uState.starting) {
        MT.showToast("Дождись окончания апскейла");
        return;
      }
      const res = await window.pywebview.api.upscaler_pick_folder();
      if (res?.ok) addInspectedItems(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    });

    const clearUpscalerQueue = () => {
      if (uState.running || !uState.queue.length) return;
      if (uState.queue.some((it) => it.manual_save && it.out_path)) {
        window.pywebview.api.upscaler_clear_staged(null);
      }
      uState.queue = [];
      uState.selectedIdx = -1;
      uState.lastOutputDir = "";
      if ($("up-progress-fill")) $("up-progress-fill").style.width = "0%";
      if ($("up-counter")) $("up-counter").textContent = "";
      if ($("up-status-text")) {
        $("up-status-text").textContent =
          isNeuralSelected() ? "Готов к применению ИИ-фильтра" : "Готов к локальному AI-апскейлу";
      }
      $("btn-up-open-dir")?.classList.add("hidden");
      renderQueueList();
      renderPreview();
      updateHeaderAndPills();
      MT.showToast("Очередь очищена");
    };
    $("btn-up-clear-queue")?.addEventListener("click", clearUpscalerQueue);
    $("btn-up-clear-queue-inline")?.addEventListener("click", clearUpscalerQueue);

    $("btn-up-prev-orig")?.addEventListener("click", () => {
      uState.previewMode = "orig";
      renderPreview();
    });
    $("btn-up-prev-out")?.addEventListener("click", () => {
      uState.previewMode = "out";
      renderPreview();
    });
    $("btn-up-prev-wipe")?.addEventListener("click", () => {
      uState.previewMode = "wipe";
      renderPreview();
    });

    const openAB = () => {
      const item = uState.queue[uState.selectedIdx];
      const outPath = item?.saved_path || item?.out_path;
      if (item?.path && outPath && MT.openInViewerAB) {
        MT.openInViewerAB(item.path, outPath);
      }
    };
    $("btn-up-stage-ab")?.addEventListener("click", openAB);

    $("btn-up-to-conv")?.addEventListener("click", () => {
      const item = uState.queue[uState.selectedIdx];
      const outPath = item?.saved_path || item?.out_path;
      if (outPath && MT.openInConverterImages) {
        MT.openInConverterImages([outPath]);
      }
    });

    $("btn-up-download-current")?.addEventListener("click", () => {
      const item = uState.queue[uState.selectedIdx];
      if (item) downloadManualItem(item);
    });
    $("btn-up-dock-download")?.addEventListener("click", () => {
      const item = uState.queue[uState.selectedIdx];
      if (item?.manual_save && item.status === "done" && item.out_path) {
        downloadManualItem(item);
        return;
      }
      const ready = getManualReadyItems();
      if (ready.length) downloadManualItem(ready[0]);
    });
    $("btn-up-dock-download-all")?.addEventListener("click", () => {
      downloadAllManualItems();
    });

    // Interactive wipe handle + click/drag anywhere on stage in wipe mode
    const stage = $("up-preview-stage");
    let wipeRect = null;
    let wipePendingX = null;
    let wipeRaf = 0;
    const applyWipeClientX = (clientX) => {
      if (!stage) return;
      const rect = wipeRect || stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      uState.wipePos = Math.max(0.02, Math.min(0.98, (clientX - rect.left) / rect.width));
      applyWipePosition();
    };
    const startWipeDrag = (e) => {
      if (uState.previewMode !== "wipe") return;
      e.preventDefault();
      uState.draggingWipe = true;
      wipeRect = stage ? stage.getBoundingClientRect() : null;
      applyWipeClientX(e.clientX);
    };
    stage?.addEventListener("pointerdown", startWipeDrag);
    stage?.addEventListener("dblclick", () => {
      if (uState.previewMode !== "wipe") return;
      uState.wipePos = 0.5;
      applyWipePosition();
    });
    $("up-wipe-handle")?.addEventListener("keydown", (e) => {
      if (uState.previewMode !== "wipe") return;
      const step = e.shiftKey ? 0.1 : 0.02;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        uState.wipePos = Math.max(0.02, uState.wipePos - step);
        applyWipePosition();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        uState.wipePos = Math.min(0.98, uState.wipePos + step);
        applyWipePosition();
      } else if (e.key === "Home") {
        e.preventDefault();
        uState.wipePos = 0.5;
        applyWipePosition();
      }
    });
    window.addEventListener("pointermove", (e) => {
      if (!uState.draggingWipe) return;
      wipePendingX = e.clientX;
      if (!wipeRaf) {
        wipeRaf = requestAnimationFrame(() => {
          wipeRaf = 0;
          if (!uState.draggingWipe || wipePendingX == null) return;
          applyWipeClientX(wipePendingX);
        });
      }
    });
    const endWipeDrag = () => {
      uState.draggingWipe = false;
      wipeRect = null;
      wipePendingX = null;
      if (wipeRaf) {
        cancelAnimationFrame(wipeRaf);
        wipeRaf = 0;
      }
    };
    window.addEventListener("pointerup", endWipeDrag);
    window.addEventListener("pointercancel", endWipeDrag);
    window.addEventListener("blur", endWipeDrag);

    document.querySelectorAll("#up-work-mode-segmented [data-up-work-mode]").forEach((btn) => {
      btn.addEventListener("click", () => setWorkMode(btn.dataset.upWorkMode));
    });
    document.querySelectorAll("#up-filter-preset-segmented [data-up-fpreset]").forEach((btn) => {
      btn.addEventListener("click", () => applyFilterPreset(btn.dataset.upFpreset));
    });
    document.querySelectorAll("#up-filter-style-segmented [data-up-fstyle]").forEach((btn) => {
      btn.addEventListener("click", () => setFilterStyle(btn.dataset.upFstyle));
    });
    document.querySelectorAll("#up-preset-segmented [data-up-preset]").forEach((btn) => {
      btn.addEventListener("click", () => applyQualityPreset(btn.dataset.upPreset));
    });
    document.querySelectorAll("#up-scale-segmented [data-up-scale]").forEach((btn) => {
      btn.addEventListener("click", () => setScaleMode(btn.dataset.upScale));
    });

    $("range-up-f-strength")?.addEventListener("input", (e) => {
      $("val-up-f-strength").textContent = Number(e.target.value).toFixed(2);
      markCustomPreset();
    });
    $("range-up-f-cn")?.addEventListener("input", (e) => {
      $("val-up-f-cn").textContent = Number(e.target.value).toFixed(2);
      markCustomPreset();
    });
    $("range-up-f-color")?.addEventListener("input", (e) => {
      $("val-up-f-color").textContent = `${e.target.value}%`;
      markCustomPreset();
    });
    $("btn-up-f-seed-rand")?.addEventListener("click", () => {
      const seedEl = $("num-up-f-seed");
      if (seedEl) seedEl.value = String(Math.floor(Math.random() * 99999999) + 1);
    });

    $("select-up-scale-mode")?.addEventListener("change", syncOptionsUI);
    $("num-up-exact-side")?.addEventListener("input", syncOptionsUI);
    $("select-up-format")?.addEventListener("change", () => {
      markCustomPreset();
      syncOptionsUI();
    });
    $("select-up-out-mode")?.addEventListener("change", syncOptionsUI);
    $("select-up-tile-size")?.addEventListener("change", markCustomPreset);
    $("select-up-overlap")?.addEventListener("change", markCustomPreset);
    $("select-up-k-overlap")?.addEventListener("change", markCustomPreset);
    $("range-up-creativity")?.addEventListener("input", (e) => {
      $("val-up-creativity").textContent = String(e.target.value);
      markCustomPreset();
    });
    $("range-up-quality")?.addEventListener("input", (e) => {
      $("val-up-quality").textContent = `${e.target.value}%`;
      markCustomPreset();
    });
    $("range-up-face-strength")?.addEventListener("input", (e) => {
      $("val-up-face-strength").textContent = `${e.target.value}%`;
      markCustomPreset();
    });
    $("range-up-face-fidelity")?.addEventListener("input", (e) => {
      $("val-up-face-fidelity").textContent = Number(e.target.value).toFixed(2);
      markCustomPreset();
    });
    $("btn-up-switch-photo-model")?.addEventListener("click", () => {
      selectBaseModel("kandinsky_sr2_w4a8");
    });

    $("btn-up-pick-out-dir")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.upscaler_pick_output_dir($("input-up-out-dir")?.value || "");
      if (res?.ok && res.path) $("input-up-out-dir").value = res.path;
    });

    // Collapsible performance block
    $("btn-up-perf-toggle")?.addEventListener("click", () => {
      const panel = $("up-perf-panel");
      if (!panel) return;
      panel.classList.toggle("collapsed");
      const expanded = !panel.classList.contains("collapsed");
      $("btn-up-perf-toggle").setAttribute("aria-expanded", String(expanded));
    });

    $("btn-up-start")?.addEventListener("click", () => startBatch(null));
    $("btn-up-run-cpu")?.addEventListener("click", () => startBatch("cpu"));
    $("btn-up-cancel")?.addEventListener("click", () => {
      window.pywebview.api.upscaler_cancel_batch();
      $("up-status-text").textContent = "Отмена...";
    });
    $("btn-up-open-dir")?.addEventListener("click", () => {
      if (uState.lastOutputDir) window.pywebview.api.open_folder(uState.lastOutputDir);
    });
  }

  let _lastModelProgressRenderTs = 0;

  function updateModelProgressInPlace(modelId, pct) {
    if (!modelId) return false;
    const safeId = typeof CSS !== "undefined" && CSS.escape ? CSS.escape(modelId) : modelId;
    const card =
      document.querySelector(`.up-model-card[data-model-id="${safeId}"]`) ||
      document.querySelector(`.up-model-card[data-face-model-id="${safeId}"]`);
    if (!card) return false;
    const badge = card.querySelector(".up-model-badge.downloading");
    const fill = card.querySelector(".up-model-prog-fill");
    if (!badge || !fill) return false;
    const clamped = Math.max(0, Math.min(100, Number(pct || 0)));
    badge.textContent = `${clamped}%`;
    fill.style.width = `${clamped}%`;
    return true;
  }

  function onBackendEvent(eventName, payload) {
    if (!payload) return;

    if (eventName === "upscaler_model_progress") {
      const mid = payload.model_id;
      if (mid) {
        uState.modelProgress[mid] = payload;
        if (payload.status !== "downloading") {
          delete uState.modelProgress[mid];
        }
      }
      if (payload.models_status) {
        applyModelsStatus(payload.models_status);
      } else if (payload.status === "downloading" && updateModelProgressInPlace(mid, payload.percent)) {
        renderModelCallout();
      } else {
        const now = Date.now();
        if (payload.status !== "downloading" || now - _lastModelProgressRenderTs >= 220) {
          _lastModelProgressRenderTs = now;
          renderModelsList();
          renderFaceModelsGrid();
          renderModelCallout();
          updateTabActivity();
        }
      }
      if (payload.status === "ready") {
        MT.showToast(payload.message || "Модель готова", "success");
      } else if (payload.status === "error") {
        MT.showToast(payload.error || "Ошибка скачивания модели", "error");
      }
      return;
    }

    if (eventName === "upscaler_progress") {
      const pct = Math.max(0, Math.min(100, Number(payload.percent || 0)));
      $("up-progress-fill").style.width = `${pct}%`;
      const eta = formatEta(payload.eta_sec);
      $("up-status-text").textContent = payload.message || "Апскейл...";
      const counterParts = [];
      if (payload.total_files) {
        counterParts.push(`${payload.done_files || 0}/${payload.total_files}`);
      }
      if (payload.total_tiles > 1) {
        counterParts.push(`тайл ${payload.done_tiles || 0}/${payload.total_tiles}`);
      }
      if (eta) counterParts.push(eta);
      $("up-counter").textContent = counterParts.join(" · ");

      const { item, idx } = findQueueItem(payload.file_path, payload.file_index);
      if (item) {
        const prevStatus = item.status;
        const prevOutPath = item.out_path;
        const prevSaved = item.saved;
        if (payload.file_status) item.status = payload.file_status;
        if (payload.output_path) item.out_path = payload.output_path;
        if (payload.out_preview_url) item.out_preview_url = payload.out_preview_url;
        if (payload.out_width) item.out_width = payload.out_width;
        if (payload.out_height) item.out_height = payload.out_height;
        if (payload.size_label) item.out_size_label = payload.size_label;
        if (typeof payload.manual_save === "boolean") item.manual_save = payload.manual_save;
        if (typeof payload.saved === "boolean") item.saved = payload.saved;
        if (payload.suggested_name) item.suggested_name = payload.suggested_name;
        if (payload.error) item.error = payload.error;
        if (item.status !== prevStatus || item.out_path !== prevOutPath || item.saved !== prevSaved) {
          renderQueueList();
        }
        if (idx === uState.selectedIdx && payload.file_status === "done") {
          uState.previewMode = "wipe";
          renderPreview();
          updateHeaderAndPills();
        } else if (payload.file_status === "done") {
          updateDownloadButtons();
        }
      }
      return;
    }

    if (eventName === "upscaler_done") {
      uState.starting = false;
      setRunningUI(false);
      // Sync final per-file state from payload.results so no item is ever left stuck
      if (Array.isArray(payload.results)) {
        for (const r of payload.results) {
          const { item } = findQueueItem(r?.src_path, -1);
          if (!item) continue;
          if (r.ok) {
            item.status = "done";
            if (r.output_path) item.out_path = r.output_path;
            if (r.out_preview_url) item.out_preview_url = r.out_preview_url;
            if (r.width) item.out_width = r.width;
            if (r.height) item.out_height = r.height;
            if (r.size_label) item.out_size_label = r.size_label;
            if (typeof r.manual_save === "boolean") item.manual_save = r.manual_save;
            if (typeof r.saved === "boolean") item.saved = r.saved;
            if (r.suggested_name) item.suggested_name = r.suggested_name;
            item.error = "";
          } else {
            item.status = "error";
            item.error = r.error || "Ошибка";
          }
        }
      }
      uState.queue.forEach((it) => {
        if (it.status === "processing") {
          it.status = payload.error && !payload.cancelled ? "error" : "pending";
          if (payload.error && !payload.cancelled && !it.error) it.error = payload.error;
        }
      });
      if (uState.selectedIdx >= 0 && uState.queue[uState.selectedIdx]?.status === "done") {
        uState.previewMode = "wipe";
      }
      if (payload.output_dir) {
        uState.lastOutputDir = payload.output_dir;
        $("btn-up-open-dir")?.classList.remove("hidden");
      }
      const isAiFilter = isNeuralSelected();
      const modeWord = isAiFilter ? "ИИ-фильтр" : "Апскейл";
      if (payload.cancelled) {
        $("up-status-text").textContent = `${modeWord} отменён`;
        MT.showToast(`${modeWord} отменён`);
      } else if (payload.error) {
        $("up-status-text").textContent = `Ошибка: ${payload.error}`;
        MT.showToast(payload.error, "error");
      } else {
        $("up-progress-fill").style.width = "100%";
        const okCount = Number(payload.completed || 0);
        const errCount = Number(payload.failed || 0);
        const isManual = Boolean(payload.manual_save);
        if (errCount) {
          const firstErr = (Array.isArray(payload.results) ? payload.results.find((r) => r && !r.ok && r.error)?.error : "") || "";
          $("up-status-text").textContent = firstErr
            ? `Ошибка: ${firstErr}`
            : `Готово: ${okCount}, ошибок: ${errCount}`;
        } else if (isManual) {
          $("up-status-text").textContent = `Предпросмотр готов (${okCount} файл.) за ${payload.elapsed || 0} сек · Нажми «Скачать»`;
        } else {
          $("up-status-text").textContent = `${modeWord} завершён (${okCount} файл.) за ${payload.elapsed || 0} сек`;
        }
        MT.showToast(
          errCount
            ? `${modeWord} завершён с ошибками (${errCount})`
            : isManual
              ? `Предпросмотр готов (${okCount} файл.), можно скачать`
              : isAiFilter
                ? `Готово! Обработано файлов: ${okCount}`
                : `Готово! Увеличено файлов: ${okCount}`,
          errCount ? "error" : "success"
        );
      }
      renderQueueList();
      renderPreview();
      updateHeaderAndPills();
      return;
    }

    if (eventName === "upscaler_files_dropped") {
      const paths = payload.paths || [];
      if (!paths.length) return;
      if (uState.running || uState.starting) {
        MT.showToast("Дождись окончания текущей обработки", "error");
        return;
      }
      window.pywebview.api.upscaler_inspect_images(paths).then((res) => {
        if (res?.ok) addInspectedItems(res.items);
        else if (res?.error) MT.showToast(res.error, "error");
      }).catch((err) => {
        MT.showToast(`Ошибка чтения файлов: ${err?.message || err}`, "error");
      });
    }
  }

  MT.modules.upscaler = {
    init() {
      try {
        const savedOutMode = window.localStorage.getItem("mt_upscaler_out_mode");
        const outSel = $("select-up-out-mode");
        if (outSel && (savedOutMode === "same_dir" || savedOutMode === "custom_dir" || savedOutMode === "manual")) {
          outSel.value = savedOutMode;
        }
        const savedPreset = window.localStorage.getItem("mt_upscaler_preset");
        if (savedPreset && QUALITY_PRESETS[savedPreset]) {
          uState.qualityPreset = savedPreset;
        }
        const savedWorkMode = window.localStorage.getItem("mt_upscaler_work_mode");
        if (savedWorkMode === "filter" || savedWorkMode === "upscale") {
          uState.workMode = savedWorkMode;
        }
        const savedFPreset = window.localStorage.getItem("mt_upscaler_filter_preset");
        if (savedFPreset && FILTER_PRESETS[savedFPreset]) {
          uState.filterPreset = savedFPreset;
        }
        const savedFStyle = window.localStorage.getItem("mt_upscaler_filter_style");
        if (savedFStyle === "photoreal" || savedFStyle === "cinematic" || savedFStyle === "clean_photo") {
          uState.filterStyle = savedFStyle;
        }
      } catch (_) {}
      bindEvents();
      applyModelsStatus(MT.state.upscalerModels || { models: [], hardware: {} });
      setWorkMode(uState.workMode, { save: false });
      renderPreview();
    },
    onActivated() {
      updateHeaderAndPills();
    },
    onDeactivated() {
      uState.draggingWipe = false;
    },
    async openImages(paths) {
      if (uState.running || uState.starting) {
        MT.showToast("Дождись окончания апскейла");
        return;
      }
      if (!Array.isArray(paths) || !paths.length) return;
      const res = await window.pywebview.api.upscaler_inspect_images(paths);
      if (res?.ok) addInspectedItems(res.items);
      else if (res?.error) MT.showToast(res.error, "error");
    },
    onBackendEvent,
  };
})();
