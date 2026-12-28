(() => {
  const MT = window.MT;
  const $ = MT.$;

  const uState = {
    models: [],
    faceModels: [],
    hardware: {},
    selectedModelId: "realesrgan_x4plus",
    selectedFaceModelId: "none", // none | codeformer | gfpgan_14
    modelProgress: {}, // model_id -> { status, percent, message }
    queue: [], // [{ path, name, width, height, format, size_label, has_alpha, is_hdr, preview_url, thumb_url, status, out_path, out_preview_url, out_width, out_height, out_size_label, error }]
    selectedIdx: -1,
    previewMode: "orig", // orig | out | wipe
    wipePos: 0.5,
    draggingWipe: false,
    running: false,
    lastOutputDir: "",
  };

  function getSelectedModel() {
    return uState.models.find((m) => m.id === uState.selectedModelId) || uState.models[0] || null;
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
    const model = getSelectedModel();
    const mScale = model ? Number(model.scale || 4) : 4;
    const mode = $("select-up-scale-mode")?.value || "4x";
    if (mode === "exact") {
      const exact = Math.max(64, Math.min(16384, Number($("num-up-exact-side")?.value) || 2048));
      const longest = Math.max(item.width, item.height);
      const ratio = exact / longest;
      return { w: Math.max(1, Math.round(item.width * ratio)), h: Math.max(1, Math.round(item.height * ratio)) };
    }
    const mult = mode === "2x" ? 2 : mode === "4x" ? 4 : mScale;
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
    updateHeaderAndPills();
    updateTabActivity();
  }

  function selectBaseModel(modelId) {
    const m = uState.models.find((item) => item.id === modelId);
    if (!m) return;
    uState.selectedModelId = m.id;
    const sufEl = $("input-up-suffix");
    if (sufEl && (sufEl.value === "_4x" || sufEl.value === "_2x")) {
      sufEl.value = `_${m.scale}x`;
    }
    const scaleSel = $("select-up-scale-mode");
    if (scaleSel && scaleSel.value !== "exact") {
      scaleSel.value = `${m.scale}x`;
    }
    renderModelsList();
    renderFaceModelsGrid();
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

      const card = document.createElement("div");
      card.className = `up-model-card${isSel ? " active" : ""}`;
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
          <span class="up-model-name">${MT.escapeHtml(m.name)}</span>
          <span class="up-model-tag">${MT.escapeHtml(m.tag || `${m.scale}x`)}</span>
          ${statusHtml}
        </div>
        <div class="up-model-desc">${MT.escapeHtml(m.desc || "")}</div>
        ${avoidHtml}
        ${isDl ? `<div class="up-model-prog"><div class="up-model-prog-fill" style="width:${prog?.percent || 0}%"></div></div>` : ""}
        <div class="up-model-actions"></div>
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
        dlBtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          uState.selectedModelId = m.id;
          const res = await window.pywebview.api.upscaler_download_model(m.id);
          if (res?.ok && res.already_installed && res.status) {
            applyModelsStatus(res.status);
          } else if (res && !res.ok && res.error) {
            MT.showToast(res.error, "error");
          } else {
            uState.modelProgress[m.id] = { status: "downloading", percent: 0 };
            renderModelsList();
            updateTabActivity();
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
          const res = await window.pywebview.api.upscaler_download_model(fm.id);
          if (res?.ok && res.already_installed && res.status) {
            applyModelsStatus(res.status);
          } else if (res && !res.ok && res.error) {
            MT.showToast(res.error, "error");
          } else {
            uState.modelProgress[fm.id] = { status: "downloading", percent: 0 };
            renderFaceModelsGrid();
            updateTabActivity();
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
    if (!list) return;
    list.innerHTML = "";
    if (!uState.queue.length) {
      list.innerHTML = '<div class="history-empty">Перетащи изображения или папку с текстурами/рендерами</div>';
      return;
    }
    uState.queue.forEach((item, idx) => {
      const target = computePreviewTargetSize(item);
      const resText = item.width && item.height
        ? `${item.width}×${item.height}` + (target ? ` → ${target.w}×${target.h}` : "")
        : item.format || "";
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
      const dlBtnHtml = canInlineDownload
        ? `<button type="button" class="btn-icon btn-icon-xs up-queue-dl${item.saved ? " saved" : ""}" title="${item.saved ? "Скачать ещё раз" : "Скачать файл"}" aria-label="Скачать файл">
             <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
           </button>`
        : "";
      const row = document.createElement("div");
      row.className = `up-queue-item${idx === uState.selectedIdx ? " active" : ""}`;
      row.innerHTML = `
        <img class="up-queue-thumb" src="${MT.escapeHtml(item.thumb_url || item.preview_url || "")}" alt="" loading="lazy" />
        <div class="up-queue-info">
          <div class="up-queue-name" title="${MT.escapeHtml(item.name)}">${MT.escapeHtml(item.name)}</div>
          <div class="up-queue-meta">${MT.escapeHtml(resText)}</div>
        </div>
        <span class="up-queue-status ${MT.escapeHtml(stClass)}">${MT.escapeHtml(stText)}</span>
        ${dlBtnHtml}
        <button type="button" class="btn-icon btn-icon-xs up-queue-rm" title="Убрать из очереди" aria-label="Убрать из очереди">
          <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      `;
      row.addEventListener("click", (e) => {
        if (e.target.closest(".up-queue-rm") || e.target.closest(".up-queue-dl")) return;
        uState.selectedIdx = idx;
        if (!item.out_preview_url && uState.previewMode !== "orig") {
          uState.previewMode = "orig";
        }
        renderQueueList();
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

    if (titleEl) titleEl.textContent = item ? item.name : "Очередь апскейла пуста";
    if (subEl) {
      if (item) {
        const target = computePreviewTargetSize(item);
        const targetStr = target ? `${target.w}×${target.h}` : "";
        subEl.textContent = `${item.width}×${item.height} → ${targetStr} · ${item.format} · ${item.size_label}`;
      } else {
        subEl.textContent = "Добавь 1 или несколько изображений для локального AI-апскейла 2x / 4x";
      }
    }
    if (modelPill) {
      modelPill.textContent = model ? `${model.name} (${model.scale}x)` : "Модель не выбрана";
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
    $("btn-up-open-ab")?.classList.toggle("hidden", !hasOut);
    $("btn-up-to-conv")?.classList.toggle("hidden", !hasOut);
    $("btn-up-stage-ab")?.classList.toggle("hidden", !hasOut);
    updateDownloadButtons();

    // Sync tool footer pill when upscaler tab is active
    if (MT.state.activeTool === "upscaler") {
      const pillText = $("tool-footer-pill-text");
      if (pillText) {
        pillText.textContent = uState.hardware?.gpu_available
          ? `ONNX · ${uState.hardware.gpu_label}`
          : "ONNX · CPU режим";
      }
    }
  }

  function applyWipePosition() {
    const pct = Math.max(2, Math.min(98, uState.wipePos * 100));
    const afterImg = $("up-preview-img-after");
    const handle = $("up-wipe-handle");
    if (afterImg && uState.previewMode === "wipe") {
      afterImg.style.clipPath = `inset(0 0 0 ${pct}%)`;
    } else if (afterImg) {
      afterImg.style.clipPath = "";
    }
    if (handle) {
      handle.style.left = `${pct}%`;
    }
  }

  function renderPreview() {
    const item = uState.queue[uState.selectedIdx] || null;
    const emptyEl = $("up-preview-empty");
    const stageEl = $("up-preview-stage");
    const beforeImg = $("up-preview-img-before");
    const afterImg = $("up-preview-img-after");
    const handle = $("up-wipe-handle");
    const hdrWarn = $("up-hdr-warning");

    const hasOut = Boolean(item?.out_preview_url);
    $("btn-up-prev-out").disabled = !hasOut;
    $("btn-up-prev-wipe").disabled = !hasOut;
    if (!hasOut && uState.previewMode !== "orig") {
      uState.previewMode = "orig";
    }

    $("btn-up-prev-orig")?.classList.toggle("active", uState.previewMode === "orig");
    $("btn-up-prev-out")?.classList.toggle("active", uState.previewMode === "out");
    $("btn-up-prev-wipe")?.classList.toggle("active", uState.previewMode === "wipe");

    if (!item) {
      emptyEl?.classList.remove("hidden");
      stageEl?.classList.add("hidden");
      hdrWarn?.classList.add("hidden");
      return;
    }

    emptyEl?.classList.add("hidden");
    stageEl?.classList.remove("hidden");
    hdrWarn?.classList.toggle("hidden", !item.is_hdr);

    if (uState.previewMode === "orig") {
      beforeImg.src = item.preview_url || "";
      beforeImg.classList.remove("hidden");
      afterImg.classList.add("hidden");
      handle.classList.add("hidden");
    } else if (uState.previewMode === "out") {
      beforeImg.src = item.out_preview_url || item.preview_url || "";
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
    const scaleMode = $("select-up-scale-mode")?.value || "4x";
    $("up-exact-side-wrap")?.classList.toggle("hidden", scaleMode !== "exact");
    const fmt = ($("select-up-format")?.value || "source").toUpperCase();
    const showQ = fmt === "JPEG" || fmt === "WEBP" || fmt === "SOURCE";
    $("up-quality-wrap")?.classList.toggle("hidden", !showQ);
    const outMode = $("select-up-out-mode")?.value || "same_dir";
    try {
      window.localStorage.setItem("mt_upscaler_out_mode", outMode);
    } catch (_) {}
    $("up-custom-dir-wrap")?.classList.toggle("hidden", outMode !== "custom_dir");
    $("input-up-suffix")?.classList.toggle("hidden", outMode === "custom_dir");
    $("up-manual-save-hint")?.classList.toggle("hidden", outMode !== "manual");
    renderQueueList();
    updateHeaderAndPills();
  }

  function setRunningUI(running) {
    uState.running = running;
    $("btn-up-start").disabled = running;
    $("btn-up-cancel")?.classList.toggle("hidden", !running);
    updateTabActivity();
  }

  async function startBatch(forceDevice = null) {
    if (uState.running) return;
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

    const options = {
      model_id: model.id,
      scale_mode: $("select-up-scale-mode")?.value || `${model.scale}x`,
      exact_side: Number($("num-up-exact-side")?.value) || 2048,
      seamless: Boolean($("toggle-up-seamless")?.checked),
      preserve_alpha: $("toggle-up-alpha")?.checked !== false,
      format: $("select-up-format")?.value || "source",
      quality: Number($("range-up-quality")?.value) || 92,
      suffix: ($("input-up-suffix")?.value || `_${model.scale}x`).trim(),
      output_mode: $("select-up-out-mode")?.value || "same_dir",
      output_dir: ($("input-up-out-dir")?.value || "").trim(),
      tile_size: $("select-up-tile-size")?.value || "auto",
      overlap: Number($("select-up-overlap")?.value) || 24,
      device: forceDevice || ($("select-up-device")?.value || "auto"),
      face_restore: faceModel ? faceModel.id : "none",
      face_strength: (Number($("range-up-face-strength")?.value) || 85) / 100,
      face_fidelity: Number($("range-up-face-fidelity")?.value ?? 0.55),
    };

    const oldStaged = uState.queue
      .filter((it) => it.manual_save && it.out_path)
      .map((it) => it.out_path);
    if (oldStaged.length) {
      window.pywebview.api.upscaler_clear_staged(oldStaged);
    }

    const files = uState.queue.map((i) => i.path);
    const res = await window.pywebview.api.upscaler_start_batch(files, options);
    if (!res?.ok) {
      if (res?.render_busy && !forceDevice) {
        $("up-render-busy-banner")?.classList.remove("hidden");
        MT.showToast(res.error || "Идёт рендер Blender", "error");
      } else {
        MT.showToast(res?.error || "Не удалось запустить апскейл", "error");
      }
      return;
    }
    $("up-render-busy-banner")?.classList.add("hidden");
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
  }

  // ------------------------------------------------------------------
  // Event Binding & Backend Events
  // ------------------------------------------------------------------
  function bindEvents() {
    $("btn-up-add-images")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.upscaler_pick_images();
      if (res?.ok) addInspectedItems(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    });

    $("btn-up-add-folder")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.upscaler_pick_folder();
      if (res?.ok) addInspectedItems(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    });

    $("btn-up-clear-queue")?.addEventListener("click", () => {
      if (uState.running) return;
      if (uState.queue.some((it) => it.manual_save && it.out_path)) {
        window.pywebview.api.upscaler_clear_staged(null);
      }
      uState.queue = [];
      uState.selectedIdx = -1;
      uState.lastOutputDir = "";
      renderQueueList();
      renderPreview();
      updateHeaderAndPills();
    });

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
    $("btn-up-open-ab")?.addEventListener("click", openAB);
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

    // Interactive wipe handle
    const stage = $("up-preview-stage");
    const updateWipeFromPointer = (clientX) => {
      if (!stage) return;
      const rect = stage.getBoundingClientRect();
      if (rect.width <= 0) return;
      uState.wipePos = Math.max(0.02, Math.min(0.98, (clientX - rect.left) / rect.width));
      applyWipePosition();
    };
    $("up-wipe-handle")?.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      uState.draggingWipe = true;
      updateWipeFromPointer(e.clientX);
    });
    window.addEventListener("pointermove", (e) => {
      if (!uState.draggingWipe) return;
      updateWipeFromPointer(e.clientX);
    });
    window.addEventListener("pointerup", () => {
      uState.draggingWipe = false;
    });

    $("select-up-scale-mode")?.addEventListener("change", syncOptionsUI);
    $("num-up-exact-side")?.addEventListener("input", syncOptionsUI);
    $("select-up-format")?.addEventListener("change", syncOptionsUI);
    $("select-up-out-mode")?.addEventListener("change", syncOptionsUI);
    $("range-up-quality")?.addEventListener("input", (e) => {
      $("val-up-quality").textContent = `${e.target.value}%`;
    });
    $("range-up-face-strength")?.addEventListener("input", (e) => {
      $("val-up-face-strength").textContent = `${e.target.value}%`;
    });
    $("range-up-face-fidelity")?.addEventListener("input", (e) => {
      $("val-up-face-fidelity").textContent = Number(e.target.value).toFixed(2);
    });
    $("btn-up-switch-photo-model")?.addEventListener("click", () => {
      selectBaseModel("realesrgan_x4plus");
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
      } else {
        renderModelsList();
        renderFaceModelsGrid();
        updateTabActivity();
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

      const idx = Number(payload.file_index);
      if (Number.isInteger(idx) && idx >= 0 && idx < uState.queue.length) {
        const item = uState.queue[idx];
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
        renderQueueList();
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
      setRunningUI(false);
      if (payload.output_dir) {
        uState.lastOutputDir = payload.output_dir;
        $("btn-up-open-dir")?.classList.remove("hidden");
      }
      if (payload.cancelled) {
        $("up-status-text").textContent = "Апскейл отменён";
        MT.showToast("Апскейл отменён");
      } else if (payload.error) {
        $("up-status-text").textContent = `Ошибка: ${payload.error}`;
        MT.showToast(payload.error, "error");
      } else {
        $("up-progress-fill").style.width = "100%";
        const okCount = Number(payload.completed || 0);
        const errCount = Number(payload.failed || 0);
        const isManual = Boolean(payload.manual_save);
        if (errCount) {
          $("up-status-text").textContent = `Готово: ${okCount}, ошибок: ${errCount}`;
        } else if (isManual) {
          $("up-status-text").textContent = `Предпросмотр готов (${okCount} файл.) за ${payload.elapsed || 0} сек · Нажми «Скачать»`;
        } else {
          $("up-status-text").textContent = `Апскейл завершён (${okCount} файл.) за ${payload.elapsed || 0} сек`;
        }
        MT.showToast(
          errCount
            ? `Апскейл завершён с ошибками (${errCount})`
            : isManual
              ? `Предпросмотр готов (${okCount} файл.), можно скачать`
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
      window.pywebview.api.upscaler_inspect_images(paths).then((res) => {
        if (res?.ok) addInspectedItems(res.items);
        else if (res?.error) MT.showToast(res.error, "error");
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
      } catch (_) {}
      bindEvents();
      applyModelsStatus(MT.state.upscalerModels || { models: [], hardware: {} });
      syncOptionsUI();
      renderPreview();
    },
    onActivated() {
      updateHeaderAndPills();
    },
    async openImages(paths) {
      if (!Array.isArray(paths) || !paths.length) return;
      const res = await window.pywebview.api.upscaler_inspect_images(paths);
      if (res?.ok) addInspectedItems(res.items);
      else if (res?.error) MT.showToast(res.error, "error");
    },
    onBackendEvent,
  };
})();
