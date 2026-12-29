(() => {
  const MT = window.MT;
  const $ = MT.$;

  const rState = {
    activeProject: null,
    sceneRuntime: {},
    frameChecks: {},
    checkSeq: {},
    running: false,
    starting: false,
    paused: false,
    pauseRequested: false,
    pausedAt: 0,
    pausedTotalMs: 0,
    startedAt: 0,
    frameStartedAt: 0,
    lastFrameTime: null,
    lastStatusLine: "",
    lastCompletedOutDir: "",
    timerHandle: null,
    logLines: [],
  };

  function parseFrame(raw, fallback) {
    const n = Number.parseInt(String(raw ?? "").trim(), 10);
    return Number.isFinite(n) ? n : fallback;
  }

  function formatFrameTime(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "--";
    const val = Math.max(0, Number(sec));
    const m = Math.floor(val / 60);
    const s = val - m * 60;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(m)}:${s < 10 ? "0" : ""}${s.toFixed(1)}`;
  }

  function setContainerInert(el, disabled) {
    if (!el) return;
    el.classList.toggle("disabled", Boolean(disabled));
    try {
      el.inert = Boolean(disabled);
    } catch (_) {}
  }

  function updateMainStatusPills() {
    const s = MT.state.settings;
    const bPill = $("blender-pill");
    const bText = $("blender-pill-text");
    if (bPill && bText) {
      const bPath = (s.blender_path || "").trim();
      if (bPath) {
        const match = MT.state.blenderInstalls.find(
          (i) => i.path.toLowerCase() === bPath.toLowerCase()
        );
        if (match && match.label) {
          bText.textContent = match.label;
        } else {
          const parts = bPath.split(/[\\/]/);
          bText.textContent = parts.length >= 2 ? parts[parts.length - 2] : "Blender";
        }
        bPill.title = bPath;
        bPill.classList.add("ok");
        bPill.classList.remove("warn");
      } else {
        bText.textContent = "Blender не указан";
        bPill.title = "Нажми, чтобы указать blender.exe";
        bPill.classList.add("warn");
        bPill.classList.remove("ok");
      }
    }

    const tgPill = $("pill-tg-status");
    if (tgPill) {
      const tgOn = Boolean(s.telegram_enabled && s.telegram_bot_token && s.telegram_chat_id);
      const remoteOn = tgOn && s.telegram_remote_enabled !== false;
      const botState = MT.state.tgBotStatus || {};
      if (remoteOn && botState.connected) {
        tgPill.textContent = "TG: Пульт";
      } else if (remoteOn) {
        tgPill.textContent = "TG: Пульт...";
      } else if (tgOn) {
        tgPill.textContent = "TG: Вкл";
      } else {
        tgPill.textContent = "TG: Выкл";
      }
      tgPill.classList.toggle("meta-pill-off", !tgOn);
    }

    const afterSel = $("select-after-finish-main");
    const afterPill = $("after-finish-pill");
    if (afterSel) {
      const afterVal = s.after_finish || "sound";
      if (afterSel.value !== afterVal) afterSel.value = afterVal;
      if (afterPill) {
        afterPill.classList.toggle("power-sleep", afterVal === "sleep");
        afterPill.classList.toggle("power-shutdown", afterVal === "shutdown" || afterVal === "restart");
      }
    }
  }

  function updateShutdownBanner(scheduled, delaySec = null, kind = "shutdown") {
    const banner = $("shutdown-alert-banner");
    const label = $("shutdown-alert-label");
    const cancelBtn = $("btn-cancel-shutdown");
    if (!banner) return;
    banner.classList.toggle("hidden", !scheduled);
    if (scheduled && label) {
      const isSleep = kind === "sleep";
      const isRestart = kind === "restart";
      const delayTxt = delaySec ? MT.formatDuration(delaySec) : "";
      if (cancelBtn) {
        cancelBtn.textContent = isSleep
          ? "Отменить сон"
          : isRestart
            ? "Отменить перезагрузку"
            : "Отменить выключение";
      }
      if (isSleep) {
        label.textContent = delayTxt
          ? `ПК перейдёт в сон через ${delayTxt}. Нажми кнопку, чтобы отменить.`
          : "Запланирован переход ПК в сон. Нажми кнопку, чтобы отменить.";
      } else if (isRestart) {
        label.textContent = delayTxt
          ? `ПК перезагрузится через ${delayTxt}. Нажми кнопку, чтобы отменить.`
          : "Запланирована перезагрузка ПК. Нажми кнопку, чтобы отменить.";
      } else {
        label.textContent = delayTxt
          ? `ПК выключится через ${delayTxt}. Нажми кнопку, чтобы отменить.`
          : "Запланировано выключение ПК. Нажми кнопку, чтобы отменить.";
      }
    }
  }

  function syncRunningLockState() {
    const locked = rState.running || rState.starting;
    const overrideOn = MT.state.settings.override_render_settings !== false;
    const lockIds = [
      "btn-open-blend",
      "btn-empty-open",
      "btn-reload-project",
      "toggle-override-render",
      "btn-sync-from-blend",
      "btn-check-all-frames",
      "btn-select-all",
      "btn-select-none",
      "btn-apply-base-folders",
    ];
    for (const id of lockIds) {
      const el = $(id);
      if (el) el.disabled = locked;
    }
    setContainerInert($("quality-controls-grid"), !overrideOn || locked);
  }

  function syncQualityControlsFromSettings() {
    const s = MT.state.settings;
    const overrideOn = s.override_render_settings !== false;
    $("toggle-override-render").checked = overrideOn;

    const samples = Math.min(16384, Math.max(1, Number(s.samples) || 128));
    $("range-samples").value = String(Math.min(1024, Math.max(16, samples)));
    if (document.activeElement !== $("num-samples")) {
      $("num-samples").value = String(samples);
    }

    const threshold = Math.min(1.0, Math.max(0.001, Number(s.adaptive_threshold ?? 0.05)));
    $("range-threshold").value = String(Math.min(0.2, threshold));
    $("val-threshold").textContent = threshold.toFixed(3);
    const adaptiveOn = s.use_adaptive_sampling !== false;
    $("chk-adaptive").checked = adaptiveOn;
    $("range-threshold").disabled = !adaptiveOn;
    $("q-item-threshold")?.classList.toggle("sub-disabled", !adaptiveOn);
    document.querySelectorAll(".chip[data-threshold]").forEach((btn) => {
      btn.disabled = !adaptiveOn;
    });

    const rawResPct = Math.min(400, Math.max(10, Number(s.resolution_percentage) || 100));
    const sliderResPct = Math.min(200, Math.max(25, rawResPct));
    $("range-res-pct").value = String(sliderResPct);
    $("val-res-pct").textContent = `${rawResPct}%`;

    const denoiseOn = s.use_denoising !== false;
    $("toggle-denoise").checked = denoiseOn;
    $("select-denoiser").value = s.denoiser || "AUTO";
    $("select-denoiser").disabled = !denoiseOn;

    $("select-engine").value = s.render_engine || "keep";
    $("select-render-device").value = s.cycles_device || "keep";
    $("select-output-format").value = s.output_format || "keep";

    syncRunningLockState();
  }

  function collectQualityOverrides() {
    const s = MT.state.settings || {};
    const samplesVal = Math.min(16384, Math.max(1, Math.round(Number($("num-samples").value) || 128)));
    const sliderThr = Number($("range-threshold").value) || 0.05;
    const savedThr = Number(s.adaptive_threshold ?? 0.05);
    const adaptiveThr = savedThr > 0.2 && sliderThr >= 0.2 ? Math.min(1.0, savedThr) : sliderThr;
    const sliderRes = Math.min(200, Math.max(25, Number($("range-res-pct").value) || 100));
    const savedRes = Number(s.resolution_percentage ?? 100);
    const resPct =
      (savedRes > 200 && sliderRes >= 200) || (savedRes < 25 && sliderRes <= 25)
        ? Math.min(400, Math.max(10, Math.round(savedRes)))
        : sliderRes;
    return {
      override_render_settings: $("toggle-override-render").checked,
      samples: samplesVal,
      use_adaptive_sampling: $("chk-adaptive").checked,
      adaptive_threshold: adaptiveThr,
      resolution_percentage: resPct,
      use_denoising: $("toggle-denoise").checked,
      denoiser: $("select-denoiser").value,
      render_engine: $("select-engine").value,
      cycles_device: $("select-render-device").value,
      output_format: $("select-output-format").value,
    };
  }

  function applyActiveSceneQualityToUI() {
    if (rState.running || !rState.activeProject || !rState.activeProject.scenes?.length) return;
    const scenes = rState.activeProject.scenes;
    const active = scenes.find((sc) => sc.is_active) || scenes[0];
    const patch = {
      override_render_settings: true,
      samples: active.samples || 128,
      use_adaptive_sampling: active.use_adaptive_sampling !== false,
      adaptive_threshold: Number(active.adaptive_threshold ?? 0.01),
      use_denoising: active.use_denoising !== false,
      denoiser: active.denoiser || "AUTO",
      resolution_percentage: active.resolution_percentage || 100,
      render_engine: "keep",
      cycles_device: "keep",
      output_format: "keep",
    };
    MT.patchSettings(patch);
    MT.showToast(`Настройки взяты из сцены «${active.name}»`);
  }

  // ------------------------------------------------------------------
  // Recent Projects Sidebar
  // ------------------------------------------------------------------
  function clearActiveProjectUI() {
    rState.activeProject = null;
    rState.sceneRuntime = {};
    rState.frameChecks = {};
    $("project-workspace").classList.add("hidden");
    $("empty-state").classList.remove("hidden");
    $("btn-reload-project").classList.add("hidden");
    $("pill-blender-ver").classList.add("hidden");
    $("project-title").textContent = "Проект не выбран";
    $("project-path-sub").textContent = "Выбери или перетащи .blend файл для загрузки сцен";
    $("dock-progress-fill").style.width = "0%";
    $("dock-status-text").textContent = "Готов к запуску";
    $("dock-sample-text").textContent = "";
    $("dock-timer").textContent = "00:00";
    $("dock-frame-times").classList.add("hidden");
    updateDockUI();
  }

  function renderProjectsList() {
    const list = $("projects-list");
    const query = ($("project-search").value || "").trim().toLowerCase();
    const filtered = MT.state.projects.filter(
      (p) => !query || p.name.toLowerCase().includes(query) || p.path.toLowerCase().includes(query)
    );
    $("projects-count").textContent = String(MT.state.projects.length);
    const clearProjBtn = $("btn-clear-projects");
    if (clearProjBtn) {
      clearProjBtn.classList.toggle("hidden", MT.state.projects.length === 0);
      clearProjBtn.disabled = rState.running && MT.state.projects.length <= 1;
    }

    if (!filtered.length) {
      list.innerHTML = `<div class="history-empty">${
        MT.state.projects.length ? "Ничего не найдено" : "Перетащи .blend файл или нажми «Открыть .blend»"
      }</div>`;
      return;
    }

    list.innerHTML = "";
    for (const proj of filtered) {
      const isActive = rState.activeProject && rState.activeProject.path.toLowerCase() === proj.path.toLowerCase();
      const sceneCount = Number(proj.scene_count || (proj.scenes ? proj.scenes.length : 0)) || 0;
      const item = document.createElement("div");
      item.className = `history-item${isActive ? " active" : ""}`;
      item.innerHTML = `
        <div class="history-item-top">
          <svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <polygon points="12 2 2 7 12 12 22 7 12 2" />
            <polyline points="2 17 12 22 22 17" />
            <polyline points="2 12 12 17 22 12" />
          </svg>
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span>Сцен: ${sceneCount}</span>
          <span class="project-updated-at"></span>
        </div>
        <button type="button" class="history-delete" title="Убрать из списка" aria-label="Убрать проект из списка">
          <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      `;
      item.querySelector(".history-item-title").textContent = proj.name;
      item.querySelector(".project-updated-at").textContent = proj.updated_at || "";
      item.title = proj.path;

      item.addEventListener("click", async (e) => {
        if (e.target.closest(".history-delete")) return;
        if (rState.running) {
          MT.showToast("Сначала останови текущий рендер", "error");
          return;
        }
        const res = await window.pywebview.api.load_blend_project(proj.path);
        if (res && !res.ok && res.error) {
          MT.showToast(res.error, "error");
        }
      });

      item.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        if (isActive && rState.running) {
          MT.showToast("Нельзя удалить проект во время рендера", "error");
          return;
        }
        const res = await window.pywebview.api.delete_recent_project(proj.path);
        if (res?.ok) {
          MT.state.projects = res.projects || [];
          if (isActive) {
            clearActiveProjectUI();
          }
          renderProjectsList();
        }
      });

      list.appendChild(item);
    }
  }

  // ------------------------------------------------------------------
  // Scenes Queue Rendering
  // ------------------------------------------------------------------
  function persistScenes() {
    if (!rState.activeProject) return;
    window.pywebview.api.save_project_scenes(rState.activeProject.path, rState.activeProject.scenes);
  }

  function updateSelectedBadge() {
    const scenes = rState.activeProject?.scenes || [];
    const selected = scenes.filter((s) => s.enabled).length;
    $("scenes-selected-badge").textContent = `Выбрано ${selected} из ${scenes.length}`;
  }

  function engineShortName(engine) {
    if (engine === "CYCLES") return "Cycles";
    if (engine === "BLENDER_EEVEE_NEXT" || engine === "BLENDER_EEVEE") return "EEVEE";
    if (engine === "BLENDER_WORKBENCH") return "Workbench";
    return engine || "Blender";
  }

  function renderScenes() {
    const container = $("scenes-list");
    const scenes = rState.activeProject?.scenes || [];
    updateSelectedBadge();

    if (!scenes.length) {
      container.innerHTML = '<div class="history-empty">В проекте не найдено сцен</div>';
      return;
    }

    container.innerHTML = "";
    scenes.forEach((sc, idx) => {
      const rt = rState.sceneRuntime[sc.name] || {};
      const status = rt.status || "";
      const fStart = parseFrame(sc.frame_start, 1);
      const fEnd = Math.max(fStart, parseFrame(sc.frame_end, fStart));
      const fStep = Math.max(1, parseFrame(sc.frame_step, 1));
      const frameCount = Math.max(1, Math.floor((fEnd - fStart) / fStep) + 1);
      const resX = Number(sc.resolution_x) || 0;
      const resY = Number(sc.resolution_y) || 0;

      const card = document.createElement("div");
      card.className = `scene-card${sc.enabled ? "" : " unchecked"}${status ? ` ${status}` : ""}`;
      card.dataset.sceneName = sc.name;
      card.dataset.status = status;

      let statusBadgeHtml = "";
      if (status === "rendering") {
        statusBadgeHtml = `<span class="scene-status-badge rendering">Рендер...</span>`;
      } else if (status === "done") {
        statusBadgeHtml = `<span class="scene-status-badge done">Готово (${MT.formatDuration(rt.elapsed || 0)})</span>`;
      } else if (status === "error") {
        statusBadgeHtml = `<span class="scene-status-badge error">Ошибка</span>`;
      } else if (status === "stopped") {
        statusBadgeHtml = `<span class="scene-status-badge stopped">Остановлено</span>`;
      }

      const totF = Math.max(1, Number(rt.total_frames) || frameCount);
      const doneF = Math.max(0, Number(rt.done_frames) || 0);
      const pct = Math.min(100, Math.round((doneF / totF) * 100));

      const camLabel = sc.camera ? `Камера: ${MT.escapeHtml(sc.camera)}` : "Нет камеры";
      const resTagHtml = resX > 0 && resY > 0 ? `<span class="scene-tag">${resX}x${resY}</span>` : "";
      const curFrameNum = rt.current_frame !== undefined && rt.current_frame !== null ? rt.current_frame : fStart;
      const progressText =
        status === "error"
          ? MT.escapeHtml(rt.error || "Ошибка рендера")
          : `Кадр ${curFrameNum} (${doneF}/${totF})${
              rt.last_frame_time != null ? ` · Прошлый кадр: ${formatFrameTime(rt.last_frame_time)}` : ""
            }`;

      const checkEntry = rState.frameChecks[sc.name] || null;
      let checkHtml = "";
      if (checkEntry) {
        if (checkEntry.checking) {
          checkHtml = `
            <div class="scene-check-panel">
              <div class="scene-check-head">
                <span class="shimmer-dot"></span>
                <span class="scene-check-summary">Сканирую папку сцены...</span>
              </div>
            </div>
          `;
        } else if (checkEntry.data) {
          const d = checkEntry.data;
          const stClass = d.status === "ok" ? "ok" : (d.status === "empty" ? "empty" : "issues");
          const stLabel = d.status === "ok" ? "Все на месте" : (d.status === "empty" ? "Нет кадров" : "Есть проблемы");
          const medHint = d.median_size_label ? ` · Медиана: ${MT.escapeHtml(d.median_size_label)}` : "";
          const corruptItems = (d.corrupt_details || []).slice(0, 8).map((c) => {
            const reason = c.reason === "empty" ? "0 Б" : c.size_label;
            return `${c.frame} (${MT.escapeHtml(reason)})`;
          });
          const moreCorrupt = (d.corrupt_details || []).length > 8 ? ` и ещё ${(d.corrupt_details || []).length - 8}` : "";
          const collapsed = checkEntry.expanded === false;

          checkHtml = `
            <div class="scene-check-panel ${stClass}${collapsed ? " collapsed" : ""}">
              <div class="scene-check-head">
                <button type="button" class="panel-collapse-btn btn-toggle-check" aria-expanded="${!collapsed}">
                  <svg class="icon icon-sm panel-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
                  <span class="check-status-pill ${stClass}">${stLabel}</span>
                  <span class="scene-check-summary">${MT.escapeHtml(d.summary || "")}${medHint}</span>
                </button>
                <div class="scene-check-head-right">
                  <button type="button" class="btn-icon btn-icon-xs btn-recheck-scene" title="Проверить ещё раз" aria-label="Повторить проверку">
                    <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
                  </button>
                  <button type="button" class="btn-icon btn-icon-xs btn-close-check" title="Скрыть результат" aria-label="Скрыть проверку">
                    <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                  </button>
                </div>
              </div>
              <div class="scene-check-body">
                ${
                  d.missing_count > 0
                    ? `<div class="check-issue-row warn"><strong>Пропущены (${d.missing_count}):</strong> <span>${MT.escapeHtml(d.missing_ranges)}</span></div>`
                    : ""
                }
                ${
                  d.corrupt_count > 0
                    ? `<div class="check-issue-row danger"><strong>Битые / пустые (${d.corrupt_count}):</strong> <span>${corruptItems.join(", ")}${moreCorrupt}</span></div>`
                    : ""
                }
                <div class="scene-check-actions">
                  ${
                    d.missing_count > 0
                      ? `<button type="button" class="btn btn-primary btn-xs btn-rerender-missing" ${rState.running ? "disabled" : ""}>Дорендерить пропущенные (${d.missing_count})</button>`
                      : ""
                  }
                  ${
                    d.corrupt_count > 0
                      ? `<button type="button" class="btn btn-secondary btn-xs btn-rerender-corrupt" ${rState.running ? "disabled" : ""}>Перерендерить битые (${d.corrupt_count})</button>`
                      : ""
                  }
                  ${
                    d.missing_count > 0 && d.corrupt_count > 0
                      ? `<button type="button" class="btn btn-secondary btn-xs btn-rerender-all-bad" ${rState.running ? "disabled" : ""}>Дорендерить все (${d.missing_count + d.corrupt_count})</button>`
                      : ""
                  }
                  ${
                    d.has_sequence
                      ? `<button type="button" class="btn btn-secondary btn-xs btn-check-open-viewer">Открыть в просмотре</button>
                         <button type="button" class="btn btn-ghost btn-xs btn-check-to-video">Собрать в видео</button>`
                      : ""
                  }
                </div>
              </div>
            </div>
          `;
        }
      }

      card.innerHTML = `
        <div class="scene-top">
          <div class="scene-left">
            <input class="scene-checkbox" type="checkbox" aria-label="Включить сцену" ${sc.enabled ? "checked" : ""} ${rState.running ? "disabled" : ""} />
            <span class="scene-name"></span>
            <div class="scene-tags">
              <span class="scene-tag">${MT.escapeHtml(engineShortName(sc.engine))}</span>
              ${resTagHtml}
              <span class="scene-tag ${sc.camera ? "" : "warn"}">${camLabel}</span>
              ${statusBadgeHtml}
            </div>
          </div>
          <div class="scene-order-btns">
            <button type="button" class="btn btn-ghost btn-xs btn-check-frames" title="Проверить пропущенные и битые кадры в папке сцены">Проверить кадры</button>
            <button type="button" class="btn btn-ghost btn-xs btn-scene-to-video" title="Собрать секвенцию сцены в видео в Конвертере">В видео</button>
            <button type="button" class="btn-icon btn-icon-xs btn-scene-flipbook" title="Открыть секвенцию во Flipbook" aria-label="Открыть во Flipbook">
              <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><polygon points="10 9 15 12 10 15 10 9"/></svg>
            </button>
            <button type="button" class="btn-icon btn-icon-xs btn-move-up" title="Выше в очереди" aria-label="Поднять сцену выше" ${idx === 0 || rState.running ? "disabled" : ""}>
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>
            </button>
            <button type="button" class="btn-icon btn-icon-xs btn-move-down" title="Ниже в очереди" aria-label="Опустить сцену ниже" ${idx === scenes.length - 1 || rState.running ? "disabled" : ""}>
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
            </button>
          </div>
        </div>

        <div class="scene-controls">
          <div class="frame-range-group">
            <span>Кадры:</span>
            <input class="frame-input input-fstart" type="number" aria-label="Начальный кадр" value="${fStart}" ${rState.running ? "disabled" : ""} />
            <span>..</span>
            <input class="frame-input input-fend" type="number" aria-label="Конечный кадр" value="${fEnd}" ${rState.running ? "disabled" : ""} />
            <span>шаг</span>
            <input class="frame-input frame-input-step input-fstep" type="number" min="1" aria-label="Шаг кадров" value="${fStep}" ${rState.running ? "disabled" : ""} />
            <span class="setting-desc">(${frameCount} к.)</span>
          </div>

          <div class="scene-folder-row">
            <input class="scene-folder-input" type="text" readonly aria-label="Папка вывода сцены" />
            <button type="button" class="btn btn-secondary btn-sm btn-pick-scene-dir" ${rState.running ? "disabled" : ""}>Папка</button>
            <button type="button" class="btn-icon btn-icon-xs btn-open-scene-dir" title="Открыть папку в Проводнике" aria-label="Открыть папку вывода">
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
              </svg>
            </button>
          </div>
        </div>

        ${
          status
            ? `<div class="scene-progress-wrap">
                <div class="scene-progress-meta">
                  <span class="scene-progress-text">${progressText}</span>
                  <span class="scene-progress-pct">${status === "done" ? 100 : pct}%</span>
                </div>
                <div class="progress-track">
                  <div class="progress-fill ${status === "done" ? "done" : status === "error" ? "error" : ""}" style="width: ${
                    status === "done" ? 100 : pct
                  }%"></div>
                </div>
              </div>`
            : ""
        }
        ${checkHtml}
      `;

      const nameEl = card.querySelector(".scene-name");
      nameEl.textContent = sc.name;
      nameEl.title = "Кликни, чтобы включить или выключить сцену";
      const folderInput = card.querySelector(".scene-folder-input");
      folderInput.value = sc.output_dir || "";
      folderInput.title = sc.output_dir || "";

      const chkEl = card.querySelector(".scene-checkbox");
      chkEl.addEventListener("change", (e) => {
        sc.enabled = e.target.checked;
        card.classList.toggle("unchecked", !sc.enabled);
        updateSelectedBadge();
        persistScenes();
      });
      nameEl.addEventListener("click", () => {
        if (rState.running) return;
        chkEl.checked = !chkEl.checked;
        sc.enabled = chkEl.checked;
        card.classList.toggle("unchecked", !sc.enabled);
        updateSelectedBadge();
        persistScenes();
      });

      card.querySelector(".btn-move-up").addEventListener("click", () => {
        if (idx <= 0 || rState.running) return;
        const arr = rState.activeProject.scenes;
        [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".btn-move-down").addEventListener("click", () => {
        const arr = rState.activeProject.scenes;
        if (idx >= arr.length - 1 || rState.running) return;
        [arr[idx + 1], arr[idx]] = [arr[idx], arr[idx + 1]];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fstart").addEventListener("change", (e) => {
        sc.frame_start = parseFrame(e.target.value, 1);
        if (parseFrame(sc.frame_end, sc.frame_start) < sc.frame_start) {
          sc.frame_end = sc.frame_start;
        }
        delete rState.frameChecks[sc.name];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fend").addEventListener("change", (e) => {
        const start = parseFrame(sc.frame_start, 1);
        sc.frame_end = Math.max(start, parseFrame(e.target.value, start));
        delete rState.frameChecks[sc.name];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fstep").addEventListener("change", (e) => {
        sc.frame_step = Math.max(1, parseFrame(e.target.value, 1));
        delete rState.frameChecks[sc.name];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".btn-pick-scene-dir").addEventListener("click", async () => {
        if (rState.running) return;
        const res = await window.pywebview.api.pick_scene_output_dir(sc.output_dir || "");
        if (res?.ok && res.path) {
          sc.output_dir = res.path;
          folderInput.value = res.path;
          folderInput.title = res.path;
          delete rState.frameChecks[sc.name];
          persistScenes();
          renderScenes();
        }
      });

      card.querySelector(".btn-open-scene-dir").addEventListener("click", async () => {
        if (sc.output_dir) {
          const res = await window.pywebview.api.open_folder(sc.output_dir);
          if (res && !res.ok && res.error) MT.showToast(res.error, "error");
        }
      });

      card.querySelector(".btn-check-frames")?.addEventListener("click", () => {
        checkSceneFrames(sc);
      });

      card.querySelector(".btn-scene-flipbook")?.addEventListener("click", () => {
        if (sc.output_dir) {
          MT.openInViewerFlipbook(sc.output_dir);
        }
      });

      card.querySelector(".btn-scene-to-video")?.addEventListener("click", () => {
        if (sc.output_dir) {
          MT.openInConverterSequence(sc.output_dir);
        }
      });

      card.querySelector(".btn-toggle-check")?.addEventListener("click", () => {
        const entry = rState.frameChecks[sc.name];
        if (entry) {
          entry.expanded = entry.expanded === false ? true : false;
          renderScenes();
        }
      });

      card.querySelector(".btn-recheck-scene")?.addEventListener("click", () => {
        checkSceneFrames(sc);
      });

      card.querySelector(".btn-close-check")?.addEventListener("click", () => {
        delete rState.frameChecks[sc.name];
        renderScenes();
      });

      card.querySelector(".btn-rerender-missing")?.addEventListener("click", () => {
        const d = rState.frameChecks[sc.name]?.data;
        if (d?.missing_frames?.length) {
          startPartialFramesRender(sc, d.missing_frames, "пропущенные кадры");
        }
      });

      card.querySelector(".btn-rerender-corrupt")?.addEventListener("click", () => {
        const d = rState.frameChecks[sc.name]?.data;
        if (d?.corrupt_frames?.length) {
          startPartialFramesRender(sc, d.corrupt_frames, "битые кадры");
        }
      });

      card.querySelector(".btn-rerender-all-bad")?.addEventListener("click", () => {
        const d = rState.frameChecks[sc.name]?.data;
        const combined = [...(d?.missing_frames || []), ...(d?.corrupt_frames || [])];
        if (combined.length) {
          startPartialFramesRender(sc, combined, "пропущенные и битые кадры");
        }
      });

      card.querySelector(".btn-check-open-viewer")?.addEventListener("click", () => {
        if (sc.output_dir) MT.openInViewerFlipbook(sc.output_dir);
      });

      card.querySelector(".btn-check-to-video")?.addEventListener("click", () => {
        if (sc.output_dir) MT.openInConverterSequence(sc.output_dir);
      });

      container.appendChild(card);
    });
  }

  async function checkSceneFrames(sc, quiet = false) {
    if (!sc) return;
    const projPath = rState.activeProject?.path || "";
    const mySeq = (rState.checkSeq[sc.name] || 0) + 1;
    rState.checkSeq[sc.name] = mySeq;
    const fStart = parseFrame(sc.frame_start, 1);
    const fEnd = Math.max(fStart, parseFrame(sc.frame_end, fStart));
    const fStep = Math.max(1, parseFrame(sc.frame_step, 1));
    rState.frameChecks[sc.name] = { checking: true, expanded: true, data: null };
    renderScenes();

    const res = await window.pywebview.api.check_scene_frames(
      sc.output_dir || "",
      fStart,
      fEnd,
      fStep,
      sc.name
    );
    if (rState.checkSeq[sc.name] !== mySeq || (rState.activeProject?.path || "") !== projPath) {
      return; // stale response superseded by newer check or project switch
    }
    if (!res?.ok) {
      delete rState.frameChecks[sc.name];
      renderScenes();
      if (!quiet) MT.showToast(res?.error || "Ошибка проверки кадров", "error");
      return;
    }
    rState.frameChecks[sc.name] = { checking: false, expanded: true, data: res };
    renderScenes();
    if (!quiet) {
      if (res.status === "ok") {
        MT.showToast(`${sc.name}: все ${res.total_expected} кадров на месте`, "success");
      } else if (res.status === "empty") {
        MT.showToast(`${sc.name}: кадры в папке не найдены`);
      } else {
        MT.showToast(`${sc.name}: ${res.summary}`);
      }
    }
  }

  async function startPartialFramesRender(sc, framesList, label) {
    if (rState.running || rState.starting) {
      MT.showToast("Сначала дождись завершения текущего рендера", "error");
      return;
    }
    if (!rState.activeProject) return;
    rState.starting = true;
    updateDockUI();
    const prevRuntime = rState.sceneRuntime;
    const prevLogs = [...rState.logLines];
    try {
      const overrides = collectQualityOverrides();
      rState.sceneRuntime = {};
      rState.logLines = [];
      rState.lastStatusLine = `Дорендер (${label}): ${sc.name}...`;
      appendLog(`Дорендер сцены ${sc.name}: ${framesList.length} кадр(ов) (${label})`);

      const res = await window.pywebview.api.render_specific_frames(
        rState.activeProject.path,
        sc,
        framesList,
        overrides
      );
      if (!res?.ok) {
        rState.sceneRuntime = prevRuntime;
        rState.logLines = prevLogs;
        $("render-log-output").textContent = rState.logLines.length ? rState.logLines.join("\n") : "Лог появится после запуска рендера.";
        $("log-count-badge").textContent = String(rState.logLines.length);
        renderScenes();
        MT.showToast(res?.error || "Не удалось запустить дорендер кадров", "error");
        return;
      }
      if (!rState.running) {
        rState.running = true;
        rState.paused = false;
        rState.pausedAt = 0;
        $("dock-progress-fill").style.width = "0%";
        $("dock-status-text").textContent = rState.lastStatusLine;
        $("dock-sample-text").textContent = "";
        startElapsedTimer();
        renderScenes();
      }
    } catch (err) {
      rState.sceneRuntime = prevRuntime;
      rState.logLines = prevLogs;
      $("render-log-output").textContent = rState.logLines.length ? rState.logLines.join("\n") : "Лог появится после запуска рендера.";
      $("log-count-badge").textContent = String(rState.logLines.length);
      renderScenes();
      MT.showToast(`Ошибка запуска дорендера: ${err?.message || err}`, "error");
    } finally {
      rState.starting = false;
      updateDockUI();
    }
  }

  function updateSceneProgressInPlace(scName) {
    const rt = rState.sceneRuntime[scName] || {};
    const status = rt.status || "";
    const container = $("scenes-list");
    if (!container) return false;
    const cards = Array.from(container.children);
    const card = cards.find((el) => el.dataset && el.dataset.sceneName === scName);
    if (!card || card.dataset.status !== status || status !== "rendering") {
      return false;
    }
    const sc = (rState.activeProject?.scenes || []).find((s) => s.name === scName);
    if (!sc) return false;
    const fStart = parseFrame(sc.frame_start, 1);
    const fEnd = Math.max(fStart, parseFrame(sc.frame_end, fStart));
    const fStep = Math.max(1, parseFrame(sc.frame_step, 1));
    const frameCount = Math.max(1, Math.floor((fEnd - fStart) / fStep) + 1);
    const totF = Math.max(1, Number(rt.total_frames) || frameCount);
    const doneF = Math.max(0, Number(rt.done_frames) || 0);
    const pct = Math.min(100, Math.round((doneF / totF) * 100));
    const textEl = card.querySelector(".scene-progress-text");
    const pctEl = card.querySelector(".scene-progress-pct");
    const fillEl = card.querySelector(".progress-fill");
    if (!textEl || !pctEl || !fillEl) return false;
    const curFrameNum = rt.current_frame !== undefined && rt.current_frame !== null ? rt.current_frame : fStart;
    textEl.textContent = `Кадр ${curFrameNum} (${doneF}/${totF})${
      rt.last_frame_time != null ? ` · Прошлый кадр: ${formatFrameTime(rt.last_frame_time)}` : ""
    }`;
    pctEl.textContent = `${pct}%`;
    fillEl.style.width = `${pct}%`;
    return true;
  }

  function showProject(project) {
    rState.activeProject = project;
    rState.sceneRuntime = {};
    rState.frameChecks = {};
    $("empty-state").classList.add("hidden");
    $("project-workspace").classList.remove("hidden");
    $("btn-reload-project").classList.remove("hidden");

    $("project-title").textContent = project.name;
    $("project-path-sub").textContent = project.path;
    const verPill = $("pill-blender-ver");
    if (project.blender_version) {
      verPill.textContent = `Файл: ${project.blender_version}`;
      verPill.classList.remove("hidden");
    } else {
      verPill.classList.add("hidden");
    }

    if (!rState.running) {
      $("dock-progress-fill").style.width = "0%";
      $("dock-status-text").textContent = "Готов к запуску";
      $("dock-sample-text").textContent = "";
      $("dock-timer").textContent = "00:00";
      $("dock-frame-times").classList.add("hidden");
    }

    renderProjectsList();
    renderScenes();
    syncRunningLockState();
    MT.modules.viewer?.refreshBlenderScenes?.();
    MT.modules.converter?.refreshBlenderScenes?.();
  }

  let _logFlushRaf = 0;

  function flushLogOutput() {
    _logFlushRaf = 0;
    const el = $("render-log-output");
    if (!el) return;
    el.textContent = rState.logLines.join("\n");
    el.scrollTop = el.scrollHeight;
    const badge = $("log-count-badge");
    if (badge) badge.textContent = String(rState.logLines.length);
  }

  function appendLog(line) {
    rState.logLines.push(line);
    if (rState.logLines.length > 400) rState.logLines.shift();
    if (!_logFlushRaf) {
      _logFlushRaf = requestAnimationFrame(flushLogOutput);
    }
  }

  function updateDockUI() {
    const btn = $("btn-render-start");
    const label = $("btn-render-start-label");
    const stopBtn = $("btn-render-stop");
    const statusText = $("dock-status-text");

    MT.setToolActivity("render", rState.running, "normal");
    syncRunningLockState();
    $("btn-render-open-folder")?.classList.toggle("hidden", rState.running || !rState.lastCompletedOutDir);

    if (!rState.running) {
      $("icon-start-play").classList.remove("hidden");
      $("icon-start-pause").classList.add("hidden");
      label.textContent = "Запустить рендер";
      stopBtn.classList.add("hidden");
      statusText.classList.remove("shimmer-active");
      btn.disabled = !rState.activeProject || rState.starting;
    } else if (rState.paused) {
      $("icon-start-play").classList.remove("hidden");
      $("icon-start-pause").classList.add("hidden");
      label.textContent = "Продолжить";
      stopBtn.classList.remove("hidden");
      statusText.classList.remove("shimmer-active");
      statusText.textContent = "На паузе (ожидание продолжения)";
      btn.disabled = false;
    } else if (rState.pauseRequested) {
      $("icon-start-play").classList.remove("hidden");
      $("icon-start-pause").classList.add("hidden");
      label.textContent = "Отменить паузу";
      stopBtn.classList.remove("hidden");
      statusText.classList.add("shimmer-active");
      statusText.textContent = "Пауза после текущего кадра...";
      btn.disabled = false;
    } else {
      $("icon-start-play").classList.add("hidden");
      $("icon-start-pause").classList.remove("hidden");
      label.textContent = "Пауза";
      stopBtn.classList.remove("hidden");
      statusText.classList.add("shimmer-active");
      if (rState.lastStatusLine) {
        statusText.textContent = rState.lastStatusLine;
      }
      btn.disabled = false;
    }
  }

  function startElapsedTimer() {
    stopElapsedTimer();
    rState.startedAt = Date.now();
    rState.frameStartedAt = Date.now();
    rState.pausedTotalMs = 0;
    rState.lastFrameTime = null;
    $("dock-frame-times").classList.remove("hidden");
    $("dock-cur-frame-time").textContent = "Кадр: 00:00.0";
    $("dock-last-frame-time").textContent = "Прошлый: --";

    let lastTimerText = "";
    let lastCurFrameText = "";
    let lastPrevFrameText = "";
    rState.timerHandle = setInterval(() => {
      if (!rState.running) return;
      const now = Date.now();
      const effectiveNow = rState.paused && rState.pausedAt > 0 ? rState.pausedAt : now;
      const elapsedSec = Math.max(0, (effectiveNow - rState.startedAt - rState.pausedTotalMs) / 1000);
      const timerText = MT.formatDuration(elapsedSec);
      if (timerText !== lastTimerText) {
        lastTimerText = timerText;
        $("dock-timer").textContent = timerText;
      }
      if (!rState.paused && rState.frameStartedAt > 0) {
        const curFrameSec = Math.max(0, (now - rState.frameStartedAt) / 1000);
        const curText = `Кадр: ${formatFrameTime(curFrameSec)}`;
        if (curText !== lastCurFrameText) {
          lastCurFrameText = curText;
          $("dock-cur-frame-time").textContent = curText;
        }
      }
      if (rState.lastFrameTime !== null) {
        const prevText = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
        if (prevText !== lastPrevFrameText) {
          lastPrevFrameText = prevText;
          $("dock-last-frame-time").textContent = prevText;
        }
      }
    }, 250);
  }

  function stopElapsedTimer() {
    if (rState.timerHandle) {
      clearInterval(rState.timerHandle);
      rState.timerHandle = null;
    }
  }

  function applyPauseState(isPaused, pauseRequested = isPaused) {
    const prevPaused = rState.paused;
    rState.paused = Boolean(isPaused);
    rState.pauseRequested = Boolean(pauseRequested || isPaused);
    if (rState.paused && !prevPaused) {
      rState.pausedAt = Date.now();
    } else if (!rState.paused && prevPaused && rState.pausedAt > 0) {
      const pauseDelta = Math.max(0, Date.now() - rState.pausedAt);
      rState.pausedTotalMs += pauseDelta;
      if (rState.frameStartedAt > 0) {
        rState.frameStartedAt += pauseDelta;
      }
      rState.pausedAt = 0;
    }
    updateDockUI();
  }

  async function handleStartOrPause() {
    if (rState.running) {
      const res = await window.pywebview.api.toggle_pause();
      if (res?.ok) {
        applyPauseState(Boolean(res.paused), Boolean(res.pause_requested));
        MT.showToast(
          res.paused
            ? "Рендер на паузе"
            : res.pause_requested
              ? "Пауза запрошена: встанет на паузу после текущего кадра"
              : "Рендер продолжен"
        );
      } else if (res?.error) {
        MT.showToast(res.error, "error");
      }
      return;
    }

    if (rState.starting) return;
    if (!rState.activeProject) {
      MT.showToast("Сначала открой .blend проект", "error");
      return;
    }

    rState.starting = true;
    updateDockUI();
    const prevRuntime = rState.sceneRuntime;
    const prevLogs = [...rState.logLines];
    try {
      const overrides = collectQualityOverrides();
      rState.sceneRuntime = {};
      rState.logLines = [];
      rState.lastStatusLine = "Подготовка Blender...";
      appendLog(`Запуск очереди: ${rState.activeProject.name}`);

      const res = await window.pywebview.api.start_render(
        rState.activeProject.path,
        rState.activeProject.scenes,
        overrides
      );
      if (!res?.ok) {
        rState.sceneRuntime = prevRuntime;
        rState.logLines = prevLogs;
        $("render-log-output").textContent = rState.logLines.length ? rState.logLines.join("\n") : "Лог появится после запуска рендера.";
        $("log-count-badge").textContent = String(rState.logLines.length);
        renderScenes();
        MT.showToast(res?.error || "Не удалось запустить рендер", "error");
        return;
      }

      if (!rState.running) {
        rState.running = true;
        rState.paused = false;
        rState.pausedAt = 0;
        $("dock-progress-fill").style.width = "0%";
        $("dock-status-text").textContent = rState.lastStatusLine;
        $("dock-sample-text").textContent = "";
        startElapsedTimer();
        renderScenes();
      }
    } catch (err) {
      rState.sceneRuntime = prevRuntime;
      rState.logLines = prevLogs;
      $("render-log-output").textContent = rState.logLines.length ? rState.logLines.join("\n") : "Лог появится после запуска рендера.";
      $("log-count-badge").textContent = String(rState.logLines.length);
      renderScenes();
      MT.showToast(`Ошибка запуска рендера: ${err?.message || err}`, "error");
    } finally {
      rState.starting = false;
      updateDockUI();
    }
  }

  function bindCollapsiblePanel(btnId, panelId) {
    const btn = $(btnId);
    const panel = $(panelId);
    if (!btn || !panel) return;
    btn.addEventListener("click", () => {
      const isCollapsed = panel.classList.toggle("collapsed");
      btn.setAttribute("aria-expanded", String(!isCollapsed));
    });
  }

  function bindEvents() {
    const pickBlend = async () => {
      if (rState.running) {
        MT.showToast("Сначала останови текущий рендер", "error");
        return;
      }
      const res = await window.pywebview.api.pick_blend_file();
      if (res && !res.ok && !res.cancelled && res.error) {
        MT.showToast(res.error, "error");
      }
    };
    $("btn-open-blend").addEventListener("click", pickBlend);
    $("btn-empty-open").addEventListener("click", pickBlend);
    $("blender-pill").addEventListener("click", () => window.pywebview.api.open_settings_window("blender"));
    $("pill-tg-status").addEventListener("click", () => window.pywebview.api.open_settings_window("telegram"));
    $("project-search").addEventListener("input", renderProjectsList);
    $("btn-clear-projects")?.addEventListener("click", async () => {
      if (!MT.state.projects.length) return;
      if (rState.running && MT.state.projects.length <= 1) {
        MT.showToast("Нельзя удалить активный проект во время рендера", "error");
        return;
      }
      const res = await window.pywebview.api.clear_recent_projects();
      if (res?.ok) {
        MT.state.projects = res.projects || [];
        if (!res.kept_active) {
          clearActiveProjectUI();
        }
        renderProjectsList();
        MT.showToast(
          res.kept_active
            ? "Остальные проекты убраны из списка"
            : "Список недавних проектов очищен"
        );
      } else if (res?.error) {
        MT.showToast(res.error, "error");
      }
    });

    bindCollapsiblePanel("btn-toggle-quality-panel", "panel-quality");
    bindCollapsiblePanel("btn-toggle-log-panel", "panel-log");

    $("select-after-finish-main")?.addEventListener("change", async (e) => {
      const val = e.target.value;
      await MT.patchSettings({ after_finish: val });
      const labels = {
        none: "После рендера: ничего",
        sound: "После рендера: звуковой сигнал",
        open_folder: "После рендера: открыть папку",
        sleep: "После рендера: ПК уйдёт в сон",
        shutdown: "После рендера: выключение ПК (через 60 сек)",
      };
      MT.showToast(labels[val] || "Настройка сохранена");
    });

    $("btn-cancel-shutdown")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.cancel_pc_shutdown();
      updateShutdownBanner(false);
      if (res?.ok) MT.showToast(res.message || "Таймер питания ПК отменён", "success");
      else MT.showToast(res?.error || "Таймер питания не был запланирован");
    });

    $("btn-reload-project").addEventListener("click", async () => {
      if (rState.activeProject && !rState.running) {
        const res = await window.pywebview.api.load_blend_project(rState.activeProject.path);
        if (res && !res.ok && res.error) {
          MT.showToast(res.error, "error");
        }
      }
    });

    const pushOverridePatch = (patch) => {
      if (!patch || typeof patch !== "object") return;
      MT.state.settings = { ...MT.state.settings, ...patch };
      syncQualityControlsFromSettings();
      window.pywebview.api.update_settings(patch);
    };

    $("toggle-override-render").addEventListener("change", (e) => {
      pushOverridePatch({ override_render_settings: e.target.checked });
    });
    $("range-samples").addEventListener("input", (e) => {
      $("num-samples").value = e.target.value;
    });
    $("range-samples").addEventListener("change", (e) => {
      const v = Math.min(16384, Math.max(1, Math.round(Number(e.target.value) || 128)));
      $("num-samples").value = String(v);
      pushOverridePatch({ samples: v });
    });
    $("num-samples").addEventListener("change", (e) => {
      const v = Math.min(16384, Math.max(1, Math.round(Number(e.target.value) || 128)));
      $("num-samples").value = String(v);
      $("range-samples").value = String(Math.min(1024, Math.max(16, v)));
      pushOverridePatch({ samples: v });
    });

    $("range-threshold").addEventListener("input", (e) => {
      $("val-threshold").textContent = Number(e.target.value).toFixed(3);
    });
    $("range-threshold").addEventListener("change", (e) => {
      pushOverridePatch({ adaptive_threshold: Number(e.target.value) || 0.05 });
    });
    $("chk-adaptive").addEventListener("change", (e) => {
      pushOverridePatch({ use_adaptive_sampling: e.target.checked });
    });

    $("range-res-pct").addEventListener("input", (e) => {
      $("val-res-pct").textContent = `${e.target.value}%`;
    });
    $("range-res-pct").addEventListener("change", (e) => {
      pushOverridePatch({ resolution_percentage: Math.min(400, Math.max(10, Number(e.target.value) || 100)) });
    });

    $("toggle-denoise").addEventListener("change", (e) => {
      pushOverridePatch({ use_denoising: e.target.checked });
    });
    $("select-denoiser").addEventListener("change", (e) => {
      pushOverridePatch({ denoiser: e.target.value });
    });
    $("select-engine").addEventListener("change", (e) => {
      pushOverridePatch({ render_engine: e.target.value });
    });
    $("select-render-device").addEventListener("change", (e) => {
      pushOverridePatch({ cycles_device: e.target.value });
    });
    $("select-output-format").addEventListener("change", (e) => {
      pushOverridePatch({ output_format: e.target.value });
    });

    document.querySelectorAll(".chip[data-samples]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const v = Number(btn.dataset.samples) || 128;
        $("num-samples").value = String(v);
        $("range-samples").value = String(Math.min(1024, Math.max(16, v)));
        pushOverridePatch({ samples: v });
      });
    });
    document.querySelectorAll(".chip[data-threshold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const v = Number(btn.dataset.threshold) || 0.05;
        $("range-threshold").value = String(Math.min(0.2, v));
        $("val-threshold").textContent = v.toFixed(3);
        pushOverridePatch({ adaptive_threshold: v });
      });
    });
    document.querySelectorAll(".chip[data-res]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const v = Number(btn.dataset.res) || 100;
        $("range-res-pct").value = String(Math.min(200, Math.max(25, v)));
        $("val-res-pct").textContent = `${v}%`;
        pushOverridePatch({ resolution_percentage: v });
      });
    });

    $("btn-sync-from-blend").addEventListener("click", applyActiveSceneQualityToUI);

    $("btn-check-all-frames")?.addEventListener("click", async () => {
      const scenes = rState.activeProject?.scenes || [];
      if (!scenes.length) return;
      for (const sc of scenes) {
        await checkSceneFrames(sc, true);
      }
      MT.showToast(`Проверено сцен: ${scenes.length}`);
    });

    $("btn-select-all").addEventListener("click", () => {
      if (!rState.activeProject || rState.running) return;
      rState.activeProject.scenes.forEach((s) => (s.enabled = true));
      persistScenes();
      renderScenes();
    });

    $("btn-select-none").addEventListener("click", () => {
      if (!rState.activeProject || rState.running) return;
      rState.activeProject.scenes.forEach((s) => (s.enabled = false));
      persistScenes();
      renderScenes();
    });

    $("btn-apply-base-folders").addEventListener("click", async () => {
      if (!rState.activeProject || rState.running) return;
      const res = await window.pywebview.api.apply_base_folder_to_scenes(
        rState.activeProject.path,
        rState.activeProject.scenes
      );
      if (res?.ok && res.scenes) {
        rState.activeProject.scenes = res.scenes;
        renderScenes();
        MT.showToast("Папки вывода обновлены для всех сцен");
      }
    });

    $("btn-copy-log").addEventListener("click", async () => {
      const text = rState.logLines.join("\n");
      if (!text.trim()) return;
      try {
        await navigator.clipboard.writeText(text);
      } catch (_) {
        await window.pywebview.api.copy_to_clipboard(text);
      }
      MT.showToast("Лог скопирован в буфер");
    });

    $("btn-clear-log").addEventListener("click", () => {
      rState.logLines = [];
      $("render-log-output").textContent = "Лог очищен.";
      $("log-count-badge").textContent = "0";
    });

    $("btn-render-start").addEventListener("click", handleStartOrPause);
    $("btn-render-stop").addEventListener("click", async () => {
      await window.pywebview.api.stop_render();
      MT.showToast("Останавливаю рендер...");
    });
    $("btn-render-open-folder")?.addEventListener("click", async () => {
      if (!rState.lastCompletedOutDir) return;
      const res = await window.pywebview.api.open_folder(rState.lastCompletedOutDir);
      if (res && !res.ok && res.error) MT.showToast(res.error, "error");
    });
  }

  function onBackendEvent(eventName, payload) {
    if (eventName === "project_loading") {
      $("shimmer-banner-text").textContent = `Читаю сцены из ${payload.name}...`;
      $("shimmer-banner").classList.remove("hidden");
      return;
    }

    if (eventName === "project_load_error") {
      $("shimmer-banner").classList.add("hidden");
      MT.showToast(payload.error || "Ошибка загрузки .blend", "error");
      return;
    }

    if (eventName === "project_loaded") {
      $("shimmer-banner").classList.add("hidden");
      MT.state.projects = payload.projects || MT.state.projects;
      if (payload.project) {
        showProject(payload.project);
        MT.showToast(`Загружено сцен: ${payload.project.scenes.length}`, "success");
      }
      updateDockUI();
      return;
    }

    if (eventName === "project_scenes_updated") {
      if (payload?.projects) {
        MT.state.projects = payload.projects;
      }
      if (
        rState.activeProject &&
        payload?.blend_path &&
        rState.activeProject.path.toLowerCase() === String(payload.blend_path).toLowerCase() &&
        Array.isArray(payload.scenes)
      ) {
        rState.activeProject.scenes = payload.scenes;
        renderScenes();
      }
      renderProjectsList();
      return;
    }

    if (eventName === "render_started") {
      if (payload?.project) {
        if (
          !rState.activeProject ||
          rState.activeProject.path.toLowerCase() !== String(payload.project.path || "").toLowerCase()
        ) {
          showProject(payload.project);
        }
      }
      if (!rState.running) {
        rState.running = true;
        rState.paused = false;
        rState.pausedAt = 0;
        rState.lastStatusLine = "Подготовка Blender...";
        if (!rState.starting) {
          rState.sceneRuntime = {};
          rState.logLines = [];
          appendLog(`Запуск очереди: ${payload?.blend_name || rState.activeProject?.name || ""}`);
        }
        $("dock-progress-fill").style.width = "0%";
        $("dock-status-text").textContent = rState.lastStatusLine;
        $("dock-sample-text").textContent = "";
        startElapsedTimer();
        updateDockUI();
        renderScenes();
      }
      return;
    }

    if (eventName === "shutdown_state_changed") {
      updateShutdownBanner(
        Boolean(payload?.scheduled),
        payload?.delay_sec || null,
        payload?.kind || "shutdown"
      );
      return;
    }

    if (eventName === "scene_progress") {
      const scName = payload.scene;
      if (payload.frame_event === "start" || payload.frame_event === "done") {
        rState.frameStartedAt = Date.now();
      }
      if (payload.last_frame_time !== undefined && payload.last_frame_time !== null) {
        rState.lastFrameTime = Number(payload.last_frame_time);
        $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
      }
      const prevRt = rState.sceneRuntime[scName] || {};
      const merged = { ...prevRt, ...payload };
      if (payload.status === "error") {
        if (payload.done_frames === undefined && prevRt.done_frames !== undefined) {
          merged.done_frames = prevRt.done_frames;
        }
        if ((!payload.total_frames || payload.total_frames <= 0) && prevRt.total_frames) {
          merged.total_frames = prevRt.total_frames;
        }
      }
      rState.sceneRuntime[scName] = merged;
      if (!updateSceneProgressInPlace(scName)) {
        renderScenes();
      }

      const totalScenes = merged.total_scenes || 1;
      const scIdx = merged.scene_index || 1;
      const doneF = merged.done_frames || 0;
      const totF = Math.max(1, merged.total_frames || 1);
      const sceneFrac = merged.status === "done" ? 1 : doneF / totF;
      const overallPct = Math.min(100, Math.round(((scIdx - 1 + sceneFrac) / totalScenes) * 100));
      $("dock-progress-fill").style.width = `${overallPct}%`;

      if (merged.status === "rendering") {
        const curF = merged.current_frame !== undefined && merged.current_frame !== null ? merged.current_frame : 0;
        rState.lastStatusLine = `Сцена ${scIdx}/${totalScenes}: ${scName} · Кадр ${curF} (${doneF}/${totF})`;
        if (!rState.paused && !rState.pauseRequested) {
          $("dock-status-text").textContent = rState.lastStatusLine;
        }
      }
      return;
    }

    if (eventName === "render_sample") {
      if (payload.last_frame_time !== undefined && payload.last_frame_time !== null) {
        rState.lastFrameTime = Number(payload.last_frame_time);
        $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
      }
      const parts = [];
      if (payload.sample) parts.push(`Сэмплы ${payload.sample}`);
      if (payload.remaining) parts.push(`Осталось ${payload.remaining}`);
      $("dock-sample-text").textContent = parts.join(" · ");
      return;
    }

    if (eventName === "render_log") {
      if (payload.line) appendLog(payload.line);
      return;
    }

    if (eventName === "render_pause_changed") {
      applyPauseState(Boolean(payload.paused), Boolean(payload.pause_requested));
      return;
    }

    if (eventName === "queue_finished") {
      rState.running = false;
      rState.paused = false;
      rState.pauseRequested = false;
      rState.pausedAt = 0;
      rState.pausedTotalMs = 0;
      rState.lastStatusLine = "";
      stopElapsedTimer();
      $("dock-sample-text").textContent = "";
      $("dock-frame-times").classList.add("hidden");

      const completedList = payload.completed || [];
      const completed = completedList.length;
      const failed = (payload.failed || []).length;
      if (completedList.length && completedList[0]?.output_dir) {
        rState.lastCompletedOutDir = completedList[0].output_dir;
      }
      if (payload.stopped) {
        $("dock-status-text").textContent = `Остановлено (готово сцен: ${completed})`;
        MT.showToast("Рендер остановлен");
      } else if (failed > 0) {
        $("dock-status-text").textContent = `Завершено с ошибками (готово: ${completed}, ошибок: ${failed})`;
        MT.showToast(`Рендер завершён, но есть ошибки (${failed})`, "error");
      } else if (completed === 0) {
        $("dock-status-text").textContent = "Очередь завершена (нет выполненных сцен)";
        MT.showToast("Очередь завершена без отрендеренных сцен");
      } else {
        $("dock-progress-fill").style.width = "100%";
        $("dock-status-text").textContent = `Готово! Отрендерено сцен: ${completed} за ${MT.formatDuration(payload.total_elapsed || 0)}`;
        MT.showToast(`Все сцены отрендерены (${completed})`, "success");
      }
      appendLog(
        `Очередь завершена. Готово: ${completed}, ошибок: ${failed}, время: ${MT.formatDuration(payload.total_elapsed || 0)}`
      );
      updateDockUI();
      renderScenes();
      // Re-scan any scenes that already had open Frame Checker panels
      if (rState.activeProject?.scenes?.length) {
        for (const sc of rState.activeProject.scenes) {
          if (rState.frameChecks[sc.name]) {
            checkSceneFrames(sc, true);
          }
        }
      }
      return;
    }

    if (eventName === "telegram_result") {
      if (payload.ok) appendLog("Уведомление отправлено в Telegram.");
      else if (payload.error) appendLog(`Ошибка Telegram: ${payload.error}`);
    }
  }

  MT.modules.render = {
    init() {
      bindEvents();
      updateMainStatusPills();
      syncQualityControlsFromSettings();
      renderProjectsList();
      const ps = MT.state.powerState || {};
      updateShutdownBanner(
        Boolean(ps.scheduled ?? MT.state.shutdownScheduled),
        ps.remaining_sec || null,
        ps.kind || "shutdown"
      );
      const rs = MT.state.renderStatus || {};
      if (rs.running) {
        const matched = (MT.state.projects || []).find(
          (p) => p.path && rs.blend_path && p.path.toLowerCase() === String(rs.blend_path).toLowerCase()
        );
        if (matched) showProject(matched);
        rState.running = true;
        rState.paused = Boolean(rs.paused);
        rState.pauseRequested = Boolean(rs.pause_requested || rs.paused);
        startElapsedTimer();
        if (rs.started_at > 0) {
          rState.startedAt = Number(rs.started_at) * 1000;
        }
        if (rState.paused) {
          rState.pausedAt = Date.now();
        }
        if (rs.last_frame_time != null) {
          rState.lastFrameTime = Number(rs.last_frame_time);
          $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
        }
        const totSc = rs.total_scenes || 1;
        const scIdx = rs.scene_index || 1;
        const doneF = rs.done_frames || 0;
        const totF = Math.max(1, rs.total_frames || 1);
        const overallPct = Math.min(100, Math.round(((scIdx - 1 + doneF / totF) / totSc) * 100));
        $("dock-progress-fill").style.width = `${overallPct}%`;
        if (rs.current_scene) {
          const curF = rs.current_frame !== undefined && rs.current_frame !== null ? rs.current_frame : 0;
          rState.lastStatusLine = `Сцена ${scIdx}/${totSc}: ${rs.current_scene} · Кадр ${curF} (${doneF}/${totF})`;
          rState.sceneRuntime[rs.current_scene] = {
            scene: rs.current_scene,
            status: "rendering",
            scene_index: scIdx,
            total_scenes: totSc,
            current_frame: curF,
            done_frames: doneF,
            total_frames: totF,
            last_frame_time: rs.last_frame_time,
          };
          renderScenes();
        }
      }
      updateDockUI();
    },
    onSettingsUpdated() {
      updateMainStatusPills();
      syncQualityControlsFromSettings();
    },
    getActiveProject() {
      return rState.activeProject;
    },
    onBackendEvent,
  };
})();
