(() => {
  const MT = window.MT;
  const $ = MT.$;

  const rState = {
    activeProject: null,
    sceneRuntime: {},
    running: false,
    paused: false,
    startedAt: 0,
    frameStartedAt: 0,
    lastFrameTime: null,
    timerHandle: null,
    logLines: [],
  };

  function formatFrameTime(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "--";
    const val = Math.max(0, Number(sec));
    const m = Math.floor(val / 60);
    const s = val - m * 60;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(m)}:${s < 10 ? "0" : ""}${s.toFixed(1)}`;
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
      tgPill.textContent = tgOn ? "TG: Вкл" : "TG: Выкл";
      tgPill.classList.toggle("meta-pill-off", !tgOn);
    }
  }

  function syncQualityControlsFromSettings() {
    const s = MT.state.settings;
    const overrideOn = s.override_render_settings !== false;
    $("toggle-override-render").checked = overrideOn;
    $("quality-controls-grid").classList.toggle("disabled", !overrideOn);

    const samples = Number(s.samples) || 128;
    $("range-samples").value = String(Math.min(1024, Math.max(16, samples)));
    $("num-samples").value = String(samples);

    const threshold = Number(s.adaptive_threshold ?? 0.05);
    $("range-threshold").value = String(Math.min(0.2, Math.max(0.001, threshold)));
    $("val-threshold").textContent = threshold.toFixed(3);
    $("chk-adaptive").checked = s.use_adaptive_sampling !== false;

    const resPct = Number(s.resolution_percentage) || 100;
    $("range-res-pct").value = String(Math.min(200, Math.max(25, resPct)));
    $("val-res-pct").textContent = `${resPct}%`;

    $("toggle-denoise").checked = s.use_denoising !== false;
    $("select-denoiser").value = s.denoiser || "AUTO";
    $("select-engine").value = s.render_engine || "keep";
    $("select-render-device").value = s.cycles_device || "keep";
    $("select-output-format").value = s.output_format || "keep";
  }

  function collectQualityOverrides() {
    return {
      override_render_settings: $("toggle-override-render").checked,
      samples: Math.max(1, Number($("num-samples").value) || 128),
      use_adaptive_sampling: $("chk-adaptive").checked,
      adaptive_threshold: Number($("range-threshold").value) || 0.05,
      resolution_percentage: Number($("range-res-pct").value) || 100,
      use_denoising: $("toggle-denoise").checked,
      denoiser: $("select-denoiser").value,
      render_engine: $("select-engine").value,
      cycles_device: $("select-render-device").value,
      output_format: $("select-output-format").value,
    };
  }

  function applyActiveSceneQualityToUI() {
    if (!rState.activeProject || !rState.activeProject.scenes?.length) return;
    const scenes = rState.activeProject.scenes;
    const active = scenes.find((sc) => sc.is_active) || scenes[0];
    const patch = {
      samples: active.samples || 128,
      use_adaptive_sampling: active.use_adaptive_sampling !== false,
      adaptive_threshold: Number(active.adaptive_threshold ?? 0.01),
      use_denoising: active.use_denoising !== false,
      resolution_percentage: active.resolution_percentage || 100,
      render_engine: "keep",
      cycles_device: "keep",
      output_format: "keep",
    };
    window.pywebview.api.update_settings(patch);
    MT.showToast(`Настройки взяты из сцены «${active.name}»`);
  }

  // ------------------------------------------------------------------
  // Recent Projects Sidebar
  // ------------------------------------------------------------------
  function renderProjectsList() {
    const list = $("projects-list");
    const query = ($("project-search").value || "").trim().toLowerCase();
    const filtered = MT.state.projects.filter(
      (p) => !query || p.name.toLowerCase().includes(query) || p.path.toLowerCase().includes(query)
    );
    $("projects-count").textContent = String(MT.state.projects.length);

    if (!filtered.length) {
      list.innerHTML = `<div class="history-empty">${
        MT.state.projects.length ? "Ничего не найдено" : "Перетащи .blend файл или нажми «Открыть .blend»"
      }</div>`;
      return;
    }

    list.innerHTML = "";
    for (const proj of filtered) {
      const isActive = rState.activeProject && rState.activeProject.path === proj.path;
      const item = document.createElement("div");
      item.className = `history-item${isActive ? " active" : ""}`;
      item.innerHTML = `
        <div class="history-item-top">
          <svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <polygon points="12 2 2 7 12 12 22 7 12 2" />
            <polyline points="2 17 12 22 22 17" />
            <polyline points="2 12 12 17 22 12" />
          </svg>
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span>Сцен: ${proj.scene_count || (proj.scenes ? proj.scenes.length : 0)}</span>
          <span>${proj.updated_at || ""}</span>
        </div>
        <button class="history-delete" title="Убрать из списка">
          <svg class="icon" style="width:14px;height:14px" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      `;
      item.querySelector(".history-item-title").textContent = proj.name;
      item.title = proj.path;

      item.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete")) return;
        if (rState.running) {
          MT.showToast("Сначала останови текущий рендер", "error");
          return;
        }
        window.pywebview.api.load_blend_project(proj.path);
      });

      item.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        const res = await window.pywebview.api.delete_recent_project(proj.path);
        if (res.ok) {
          MT.state.projects = res.projects || [];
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
      const frameCount = Math.max(
        1,
        Math.floor((Number(sc.frame_end) - Number(sc.frame_start)) / Math.max(1, Number(sc.frame_step) || 1)) + 1
      );

      const card = document.createElement("div");
      card.className = `scene-card${sc.enabled ? "" : " unchecked"}${status ? ` ${status}` : ""}`;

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

      const pct =
        rt.total_frames > 0 ? Math.min(100, Math.round(((rt.done_frames || 0) / rt.total_frames) * 100)) : 0;

      card.innerHTML = `
        <div class="scene-top">
          <div class="scene-left">
            <input class="scene-checkbox" type="checkbox" ${sc.enabled ? "checked" : ""} ${rState.running ? "disabled" : ""} />
            <span class="scene-name"></span>
            <div class="scene-tags">
              <span class="scene-tag">${engineShortName(sc.engine)}</span>
              <span class="scene-tag">${sc.resolution_x}x${sc.resolution_y}</span>
              <span class="scene-tag ${sc.camera ? "" : "warn"}">${sc.camera ? `Камера: ${sc.camera}` : "Нет камеры"}</span>
              ${statusBadgeHtml}
            </div>
          </div>
          <div class="scene-order-btns">
            <button class="btn-icon btn-icon-xs btn-move-up" title="Выше в очереди" ${idx === 0 || rState.running ? "disabled" : ""}>
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="18 15 12 9 6 15"/></svg>
            </button>
            <button class="btn-icon btn-icon-xs btn-move-down" title="Ниже в очереди" ${idx === scenes.length - 1 || rState.running ? "disabled" : ""}>
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>
            </button>
          </div>
        </div>

        <div class="scene-controls">
          <div class="frame-range-group">
            <span>Кадры:</span>
            <input class="frame-input input-fstart" type="number" value="${sc.frame_start}" ${rState.running ? "disabled" : ""} />
            <span>..</span>
            <input class="frame-input input-fend" type="number" value="${sc.frame_end}" ${rState.running ? "disabled" : ""} />
            <span>шаг</span>
            <input class="frame-input input-fstep" style="width:48px" type="number" min="1" value="${sc.frame_step || 1}" ${rState.running ? "disabled" : ""} />
            <span class="setting-desc">(${frameCount} к.)</span>
          </div>

          <div class="scene-folder-row">
            <input class="scene-folder-input" type="text" readonly />
            <button class="btn btn-secondary btn-sm btn-pick-scene-dir" ${rState.running ? "disabled" : ""}>Папка</button>
            <button class="btn-icon btn-icon-xs btn-open-scene-dir" title="Открыть папку в Проводнике">
              <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
              </svg>
            </button>
          </div>
        </div>

        ${
          status
            ? `<div class="scene-progress-wrap">
                <div class="scene-progress-meta">
                  <span>${
                    status === "error"
                      ? rt.error || "Ошибка рендера"
                      : `Кадр ${rt.current_frame || sc.frame_start} (${rt.done_frames || 0}/${rt.total_frames || frameCount})${
                          rt.last_frame_time != null ? ` · Прошлый кадр: ${formatFrameTime(rt.last_frame_time)}` : ""
                        }`
                  }</span>
                  <span>${pct}%</span>
                </div>
                <div class="progress-track">
                  <div class="progress-fill ${status === "done" ? "done" : status === "error" ? "error" : ""}" style="width: ${
                    status === "done" ? 100 : pct
                  }%"></div>
                </div>
              </div>`
            : ""
        }
      `;

      card.querySelector(".scene-name").textContent = sc.name;
      const folderInput = card.querySelector(".scene-folder-input");
      folderInput.value = sc.output_dir || "";
      folderInput.title = sc.output_dir || "";

      card.querySelector(".scene-checkbox").addEventListener("change", (e) => {
        sc.enabled = e.target.checked;
        card.classList.toggle("unchecked", !sc.enabled);
        updateSelectedBadge();
        persistScenes();
      });

      card.querySelector(".btn-move-up").addEventListener("click", () => {
        if (idx <= 0) return;
        const arr = rState.activeProject.scenes;
        [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".btn-move-down").addEventListener("click", () => {
        const arr = rState.activeProject.scenes;
        if (idx >= arr.length - 1) return;
        [arr[idx + 1], arr[idx]] = [arr[idx], arr[idx + 1]];
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fstart").addEventListener("change", (e) => {
        sc.frame_start = Number(e.target.value) || 1;
        if (sc.frame_end < sc.frame_start) sc.frame_end = sc.frame_start;
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fend").addEventListener("change", (e) => {
        sc.frame_end = Math.max(sc.frame_start, Number(e.target.value) || sc.frame_start);
        persistScenes();
        renderScenes();
      });

      card.querySelector(".input-fstep").addEventListener("change", (e) => {
        sc.frame_step = Math.max(1, Number(e.target.value) || 1);
        persistScenes();
        renderScenes();
      });

      card.querySelector(".btn-pick-scene-dir").addEventListener("click", async () => {
        const res = await window.pywebview.api.pick_scene_output_dir(sc.output_dir || "");
        if (res.ok && res.path) {
          sc.output_dir = res.path;
          folderInput.value = res.path;
          folderInput.title = res.path;
          persistScenes();
        }
      });

      card.querySelector(".btn-open-scene-dir").addEventListener("click", () => {
        if (sc.output_dir) {
          window.pywebview.api.open_folder(sc.output_dir);
        }
      });

      container.appendChild(card);
    });
  }

  function showProject(project) {
    rState.activeProject = project;
    rState.sceneRuntime = {};
    $("empty-state").classList.add("hidden");
    $("project-workspace").classList.remove("hidden");
    $("btn-reload-project").classList.remove("hidden");

    $("project-title").textContent = project.name;
    $("project-path-sub").textContent = project.path;
    const verPill = $("pill-blender-ver");
    if (project.blender_version) {
      verPill.textContent = `Blender ${project.blender_version}`;
      verPill.classList.remove("hidden");
    }

    renderProjectsList();
    renderScenes();
  }

  function appendLog(line) {
    rState.logLines.push(line);
    if (rState.logLines.length > 400) rState.logLines.shift();
    const el = $("render-log-output");
    el.textContent = rState.logLines.join("\n");
    el.scrollTop = el.scrollHeight;
    $("log-count-badge").textContent = String(rState.logLines.length);
  }

  function updateDockUI() {
    const btn = $("btn-render-start");
    const label = $("btn-render-start-label");
    const stopBtn = $("btn-render-stop");
    const statusText = $("dock-status-text");

    MT.setToolActivity("render", rState.running, "normal");

    if (!rState.running) {
      $("icon-start-play").classList.remove("hidden");
      $("icon-start-pause").classList.add("hidden");
      label.textContent = "Запустить рендер";
      stopBtn.classList.add("hidden");
      statusText.classList.remove("shimmer-active");
      btn.disabled = !rState.activeProject;
    } else if (rState.paused) {
      $("icon-start-play").classList.remove("hidden");
      $("icon-start-pause").classList.add("hidden");
      label.textContent = "Продолжить";
      stopBtn.classList.remove("hidden");
      statusText.classList.remove("shimmer-active");
      statusText.textContent = "На паузе (ожидание продолжения)";
    } else {
      $("icon-start-play").classList.add("hidden");
      $("icon-start-pause").classList.remove("hidden");
      label.textContent = "Пауза";
      stopBtn.classList.remove("hidden");
      statusText.classList.add("shimmer-active");
    }
  }

  function startElapsedTimer() {
    stopElapsedTimer();
    rState.startedAt = Date.now();
    rState.frameStartedAt = Date.now();
    rState.lastFrameTime = null;
    $("dock-frame-times").classList.remove("hidden");
    $("dock-cur-frame-time").textContent = "Кадр: 00:00.0";
    $("dock-last-frame-time").textContent = "Прошлый: --";

    rState.timerHandle = setInterval(() => {
      if (!rState.running) return;
      const now = Date.now();
      $("dock-timer").textContent = MT.formatDuration((now - rState.startedAt) / 1000);
      if (!rState.paused && rState.frameStartedAt > 0) {
        const curFrameSec = (now - rState.frameStartedAt) / 1000;
        $("dock-cur-frame-time").textContent = `Кадр: ${formatFrameTime(curFrameSec)}`;
      }
      if (rState.lastFrameTime !== null) {
        $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
      }
    }, 100);
  }

  function stopElapsedTimer() {
    if (rState.timerHandle) {
      clearInterval(rState.timerHandle);
      rState.timerHandle = null;
    }
  }

  async function handleStartOrPause() {
    if (rState.running) {
      const res = await window.pywebview.api.toggle_pause();
      if (res.ok) {
        rState.paused = Boolean(res.paused);
        updateDockUI();
        MT.showToast(
          rState.paused
            ? "Пауза запрошена: рендер встанет на паузу после текущего кадра"
            : "Рендер продолжен"
        );
      }
      return;
    }

    if (!rState.activeProject) {
      MT.showToast("Сначала открой .blend проект", "error");
      return;
    }

    const overrides = collectQualityOverrides();
    rState.sceneRuntime = {};
    rState.logLines = [];
    appendLog(`Запуск очереди: ${rState.activeProject.name}`);

    const res = await window.pywebview.api.start_render(
      rState.activeProject.path,
      rState.activeProject.scenes,
      overrides
    );
    if (!res.ok) {
      MT.showToast(res.error || "Не удалось запустить рендер", "error");
      return;
    }

    rState.running = true;
    rState.paused = false;
    $("dock-progress-fill").style.width = "0%";
    $("dock-status-text").textContent = "Подготовка Blender...";
    $("dock-sample-text").textContent = "";
    startElapsedTimer();
    updateDockUI();
    renderScenes();
  }

  function bindEvents() {
    $("btn-open-blend").addEventListener("click", () => window.pywebview.api.pick_blend_file());
    $("btn-empty-open").addEventListener("click", () => window.pywebview.api.pick_blend_file());
    $("blender-pill").addEventListener("click", () => window.pywebview.api.open_settings_window("blender"));
    $("pill-tg-status").addEventListener("click", () => window.pywebview.api.open_settings_window("telegram"));
    $("project-search").addEventListener("input", renderProjectsList);

    $("btn-reload-project").addEventListener("click", () => {
      if (rState.activeProject && !rState.running) {
        window.pywebview.api.load_blend_project(rState.activeProject.path);
      }
    });

    const pushOverrides = () => {
      const ov = collectQualityOverrides();
      $("quality-controls-grid").classList.toggle("disabled", !ov.override_render_settings);
      window.pywebview.api.update_settings(ov);
    };

    $("toggle-override-render").addEventListener("change", pushOverrides);
    $("range-samples").addEventListener("input", (e) => {
      $("num-samples").value = e.target.value;
    });
    $("range-samples").addEventListener("change", pushOverrides);
    $("num-samples").addEventListener("change", (e) => {
      const v = Math.max(1, Number(e.target.value) || 128);
      $("range-samples").value = String(Math.min(1024, Math.max(16, v)));
      pushOverrides();
    });

    $("range-threshold").addEventListener("input", (e) => {
      $("val-threshold").textContent = Number(e.target.value).toFixed(3);
    });
    $("range-threshold").addEventListener("change", pushOverrides);
    $("chk-adaptive").addEventListener("change", pushOverrides);

    $("range-res-pct").addEventListener("input", (e) => {
      $("val-res-pct").textContent = `${e.target.value}%`;
    });
    $("range-res-pct").addEventListener("change", pushOverrides);

    $("toggle-denoise").addEventListener("change", pushOverrides);
    $("select-denoiser").addEventListener("change", pushOverrides);
    $("select-engine").addEventListener("change", pushOverrides);
    $("select-render-device").addEventListener("change", pushOverrides);
    $("select-output-format").addEventListener("change", pushOverrides);

    document.querySelectorAll(".chip[data-samples]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("num-samples").value = btn.dataset.samples;
        $("range-samples").value = btn.dataset.samples;
        pushOverrides();
      });
    });
    document.querySelectorAll(".chip[data-threshold]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("range-threshold").value = btn.dataset.threshold;
        $("val-threshold").textContent = Number(btn.dataset.threshold).toFixed(3);
        pushOverrides();
      });
    });
    document.querySelectorAll(".chip[data-res]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("range-res-pct").value = btn.dataset.res;
        $("val-res-pct").textContent = `${btn.dataset.res}%`;
        pushOverrides();
      });
    });

    $("btn-sync-from-blend").addEventListener("click", applyActiveSceneQualityToUI);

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
      if (res.ok && res.scenes) {
        rState.activeProject.scenes = res.scenes;
        renderScenes();
        MT.showToast("Папки вывода обновлены для всех сцен");
      }
    });

    $("btn-copy-log").addEventListener("click", async () => {
      const text = rState.logLines.join("\n");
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

    if (eventName === "scene_progress") {
      const scName = payload.scene;
      if (payload.frame_event === "start") {
        rState.frameStartedAt = Date.now();
      }
      if (payload.last_frame_time !== undefined && payload.last_frame_time !== null) {
        rState.lastFrameTime = Number(payload.last_frame_time);
        $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
      }
      rState.sceneRuntime[scName] = { ...(rState.sceneRuntime[scName] || {}), ...payload };
      renderScenes();

      const totalScenes = payload.total_scenes || 1;
      const scIdx = payload.scene_index || 1;
      const doneF = payload.done_frames || 0;
      const totF = payload.total_frames || 1;
      const sceneFrac = payload.status === "done" ? 1 : doneF / totF;
      const overallPct = Math.min(100, Math.round(((scIdx - 1 + sceneFrac) / totalScenes) * 100));
      $("dock-progress-fill").style.width = `${overallPct}%`;

      if (!rState.paused && payload.status === "rendering") {
        $("dock-status-text").textContent = `Сцена ${scIdx}/${totalScenes}: ${scName} · Кадр ${payload.current_frame || 0} (${doneF}/${totF})`;
      }
      return;
    }

    if (eventName === "render_sample") {
      if (payload.last_frame_time !== undefined && payload.last_frame_time !== null) {
        rState.lastFrameTime = Number(payload.last_frame_time);
        $("dock-last-frame-time").textContent = `Прошлый: ${formatFrameTime(rState.lastFrameTime)}`;
      }
      const parts = [];
      if (payload.sample) parts.push(`Sample ${payload.sample}`);
      if (payload.remaining) parts.push(`Осталось ${payload.remaining}`);
      $("dock-sample-text").textContent = parts.join(" · ");
      return;
    }

    if (eventName === "render_log") {
      if (payload.line) appendLog(payload.line);
      return;
    }

    if (eventName === "render_pause_changed") {
      rState.paused = Boolean(payload.paused);
      updateDockUI();
      return;
    }

    if (eventName === "queue_finished") {
      rState.running = false;
      rState.paused = false;
      stopElapsedTimer();
      $("dock-sample-text").textContent = "";
      $("dock-frame-times").classList.add("hidden");

      const completed = (payload.completed || []).length;
      const failed = (payload.failed || []).length;
      if (payload.stopped) {
        $("dock-status-text").textContent = `Остановлено (готово сцен: ${completed})`;
        MT.showToast("Рендер остановлен");
      } else if (failed > 0) {
        $("dock-status-text").textContent = `Завершено с ошибками (готово: ${completed}, ошибок: ${failed})`;
        MT.showToast(`Рендер завершён, но есть ошибки (${failed})`, "error");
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
      updateDockUI();
    },
    onSettingsUpdated() {
      updateMainStatusPills();
      syncQualityControlsFromSettings();
    },
    onBackendEvent,
  };
})();
