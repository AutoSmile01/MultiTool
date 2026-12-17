(() => {
  const BUILTIN_FONTS = [
    { id: "system", label: "Системный (Segoe UI)", stack: '"Segoe UI", system-ui, -apple-system, sans-serif' },
    { id: "mono", label: "Моноширинный (Consolas)", stack: '"Cascadia Code", "JetBrains Mono", Consolas, monospace' },
    { id: "serif", label: "С засечками (Georgia)", stack: 'Georgia, "Times New Roman", serif' },
  ];

  const ACCENT_PALETTE = [
    { id: "slate",   400: "#94a3b8", 500: "#64748b", 600: "#475569" },
    { id: "zinc",    400: "#a1a1aa", 500: "#71717a", 600: "#52525b" },
    { id: "red",     400: "#f87171", 500: "#ef4444", 600: "#dc2626" },
    { id: "orange",  400: "#fb923c", 500: "#f97316", 600: "#ea580c" },
    { id: "amber",   400: "#fbbf24", 500: "#f59e0b", 600: "#d97706" },
    { id: "lime",    400: "#a3e635", 500: "#84cc16", 600: "#65a30d" },
    { id: "emerald", 400: "#34d399", 500: "#10b981", 600: "#059669" },
    { id: "teal",    400: "#2dd4bf", 500: "#14b8a6", 600: "#0d9488" },
    { id: "cyan",    400: "#22d3ee", 500: "#06b6d4", 600: "#0891b2" },
    { id: "sky",     400: "#38bdf8", 500: "#0ea5e9", 600: "#0284c7" },
    { id: "blue",    400: "#60a5fa", 500: "#3b82f6", 600: "#2563eb" },
    { id: "indigo",  400: "#818cf8", 500: "#6366f1", 600: "#4f46e5" },
    { id: "violet",  400: "#a78bfa", 500: "#8b5cf6", 600: "#7c3aed" },
    { id: "purple",  400: "#c084fc", 500: "#a855f7", 600: "#9333ea" },
    { id: "fuchsia", 400: "#e879f9", 500: "#d946ef", 600: "#c026d3" },
    { id: "rose",    400: "#fb7185", 500: "#f43f5e", 600: "#e11d48" },
  ];

  const isSettingsWindow = window.location.hash.startsWith("#settings");
  const initialSettingsTab = isSettingsWindow && window.location.hash.includes(":")
    ? window.location.hash.split(":")[1]
    : "";

  const $ = (id) => document.getElementById(id);

  const state = {
    settings: {},
    projects: [],
    history: [],
    themes: [],
    fonts: [],
    blenderInstalls: [],
    devices: [],
    models: [],
    hardware: {},
    activeTool: "render",
    loadedFonts: new Set(),
    toastTimer: null,
  };

  const modules = {};

  function hexToRgba(hex, alpha) {
    const clean = hex.replace("#", "");
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function formatDuration(sec) {
    const total = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function countWords(text) {
    const trimmed = (text || "").trim();
    if (!trimmed) return 0;
    return trimmed.split(/\s+/).length;
  }

  function showToast(message, type = "info") {
    const el = $("toast");
    if (!el) return;
    el.textContent = message;
    el.className = `toast ${type}`;
    el.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  async function patchSettings(patch) {
    state.settings = await window.pywebview.api.update_settings(patch);
    applyAppearance();
    return state.settings;
  }

  // ------------------------------------------------------------------
  // Tool Switcher Tabs
  // ------------------------------------------------------------------
  function switchTool(tool, persist = true) {
    if (tool !== "render" && tool !== "transcriber") return;
    state.activeTool = tool;

    document.querySelectorAll(".tool-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tool === tool);
    });

    const isRender = tool === "render";
    $("sidebar-render")?.classList.toggle("hidden", !isRender);
    $("sidebar-transcriber")?.classList.toggle("hidden", isRender);
    $("view-render")?.classList.toggle("hidden", !isRender);
    $("view-transcriber")?.classList.toggle("hidden", isRender);
    $("blender-pill")?.classList.toggle("hidden", !isRender);
    $("hw-indicator")?.classList.toggle("hidden", isRender);

    if (!isRender && modules.transcriber?.onActivated) {
      modules.transcriber.onActivated();
    }

    if (persist && state.settings.active_tool !== tool) {
      state.settings.active_tool = tool;
      window.pywebview.api.update_settings({ active_tool: tool });
    }
  }

  function setToolActivity(tool, active, kind = "normal") {
    const dot = $(tool === "render" ? "tab-dot-render" : "tab-dot-transcriber");
    if (!dot) return;
    dot.classList.toggle("hidden", !active);
    dot.classList.toggle("recording", active && kind === "recording");
  }

  // ------------------------------------------------------------------
  // Appearance, Themes & Fonts
  // ------------------------------------------------------------------
  async function registerCustomFonts(fonts) {
    for (const f of fonts) {
      if (state.loadedFonts.has(f.id)) continue;
      try {
        const face = new FontFace(f.family, `url(${f.data_url})`);
        await face.load();
        document.fonts.add(face);
        state.loadedFonts.add(f.id);
      } catch (_) {}
    }
  }

  function resolveFontStack(fontId) {
    const builtin = BUILTIN_FONTS.find((b) => b.id === fontId);
    if (builtin) return builtin.stack;
    const custom = state.fonts.find((f) => f.id === fontId);
    if (custom) return `"${custom.family}", "Segoe UI", sans-serif`;
    return BUILTIN_FONTS[0].stack;
  }

  function applyAppearance() {
    const s = state.settings;
    const theme = state.themes.find((t) => t.id === s.theme) || state.themes[0];
    if (theme) {
      $("active-theme-style").textContent = theme.css;
    }

    const root = document.documentElement;
    const scale = Math.min(130, Math.max(85, Number(s.ui_scale) || 100));
    const fontSize = Math.min(28, Math.max(12, Number(s.transcript_font_size) || 15));
    const lineHeight = Math.min(2.1, Math.max(1.2, Number(s.transcript_line_height) || 1.6));

    root.style.setProperty("--ui-zoom", (scale / 100).toFixed(2));
    root.style.setProperty("--transcript-size", `${fontSize}px`);
    root.style.setProperty("--transcript-lh", String(lineHeight));
    root.style.setProperty("--font-ui", resolveFontStack(s.ui_font));
    root.style.setProperty("--font-transcript", resolveFontStack(s.transcript_font));

    const accentEntry = ACCENT_PALETTE.find((c) => c.id === s.accent_color);
    const shade = [400, 500, 600].includes(Number(s.accent_shade)) ? Number(s.accent_shade) : 500;
    if (accentEntry) {
      const mainHex = accentEntry[shade];
      const hoverHex = accentEntry[shade === 400 ? 500 : 600];
      root.style.setProperty("--accent", mainHex);
      root.style.setProperty("--accent-hover", hoverHex);
      root.style.setProperty("--accent-soft", hexToRgba(mainHex, 0.15));
      root.style.setProperty("--accent-glow", hexToRgba(mainHex, 0.36));
      root.style.setProperty("--wave-color", mainHex);
    } else {
      ["--accent", "--accent-hover", "--accent-soft", "--accent-glow", "--wave-color"].forEach(
        (prop) => root.style.removeProperty(prop)
      );
    }

    if (!isSettingsWindow) {
      modules.render?.onSettingsUpdated?.();
      modules.transcriber?.onSettingsUpdated?.();
    }
  }

  // ------------------------------------------------------------------
  // Settings Window UI
  // ------------------------------------------------------------------
  function focusSettingsTab(tabName) {
    if (!tabName) return;
    const tab = document.querySelector(`.settings-tab[data-tab="${tabName}"]`);
    if (!tab) return;
    document.querySelectorAll(".settings-tab").forEach((t) => t.classList.toggle("active", t === tab));
    document.querySelectorAll(".settings-pane").forEach((p) => {
      p.classList.toggle("active", p.getAttribute("data-pane") === tabName);
    });
    if (tabName === "stats") renderStats();
  }

  function renderThemesGrid() {
    const grid = $("themes-grid");
    if (!grid) return;
    grid.innerHTML = "";
    const activeId = state.settings.theme || "deep-slate";
    const groups = [
      { key: "standard", title: "Стандартные" },
      { key: "style", title: "Стили" },
      { key: "custom", title: "Свои" },
    ];

    for (const grp of groups) {
      const items = state.themes.filter((t) => (t.category || "custom") === grp.key);
      const wrap = document.createElement("div");
      wrap.className = "theme-group";
      const header = document.createElement("div");
      header.className = "theme-group-title";
      header.textContent = grp.title;
      wrap.appendChild(header);

      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "theme-group-empty";
        empty.textContent = "Пока нет тем. Нажми «Загрузить .css» выше.";
        wrap.appendChild(empty);
      } else {
        for (const t of items) {
          const card = document.createElement("button");
          card.type = "button";
          card.className = `theme-card${t.id === activeId ? " active" : ""}`;
          card.innerHTML = `
            <div class="theme-swatch">
              <span class="theme-swatch-dot"></span>
            </div>
            <div class="theme-card-text">
              <span class="theme-card-name"></span>
              <span class="theme-card-desc"></span>
            </div>
          `;
          card.querySelector(".theme-swatch").style.background = t.bg;
          card.querySelector(".theme-swatch-dot").style.background = t.accent;
          card.querySelector(".theme-card-name").textContent = t.name;
          card.querySelector(".theme-card-desc").textContent = t.desc || `${t.id}.css`;
          card.addEventListener("click", async () => {
            await patchSettings({ theme: t.id });
            renderThemesGrid();
          });
          wrap.appendChild(card);
        }
      }
      grid.appendChild(wrap);
    }
  }

  function renderAccentPalette() {
    const wrap = $("accent-swatches");
    if (!wrap) return;
    wrap.innerHTML = "";
    const shade = [400, 500, 600].includes(Number(state.settings.accent_shade))
      ? Number(state.settings.accent_shade)
      : 500;
    const activeColor = state.settings.accent_color || null;

    for (const c of ACCENT_PALETTE) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `accent-swatch${activeColor === c.id ? " active" : ""}`;
      btn.style.background = c[shade];
      btn.title = c.id;
      btn.addEventListener("click", async () => {
        await patchSettings({ accent_color: c.id });
        renderAccentPalette();
      });
      wrap.appendChild(btn);
    }

    document.querySelectorAll(".shade-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.shade) === shade);
    });
  }

  function renderFontSelectors() {
    const uiSel = $("select-ui-font");
    const trSel = $("select-transcript-font");
    const list = $("custom-fonts-list");
    if (!uiSel || !trSel) return;

    const allOptions = [
      ...BUILTIN_FONTS.map((f) => ({ id: f.id, label: f.label })),
      ...state.fonts.map((f) => ({ id: f.id, label: `${f.family} (свой)` })),
    ];

    for (const sel of [uiSel, trSel]) {
      sel.innerHTML = "";
      for (const opt of allOptions) {
        const o = document.createElement("option");
        o.value = opt.id;
        o.textContent = opt.label;
        sel.appendChild(o);
      }
    }
    uiSel.value = state.settings.ui_font || "system";
    trSel.value = state.settings.transcript_font || "system";

    if (list) {
      list.innerHTML = "";
      if (!state.fonts.length) {
        list.innerHTML = '<div class="theme-group-empty">Пользовательские шрифты не загружены</div>';
      } else {
        for (const f of state.fonts) {
          const row = document.createElement("div");
          row.className = "font-item";
          row.innerHTML = `
            <div class="font-item-info">
              <span class="font-item-name"></span>
              <span class="font-item-preview">MultiTool 0123456789</span>
            </div>
            <button class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
          `;
          row.querySelector(".font-item-name").textContent = `${f.family} (${f.filename})`;
          row.querySelector(".font-item-preview").style.fontFamily = `"${f.family}", sans-serif`;
          row.querySelector("button").addEventListener("click", async () => {
            const res = await window.pywebview.api.delete_font(f.filename);
            if (res.ok) {
              state.fonts = res.fonts || [];
              state.settings = res.settings || state.settings;
              renderFontSelectors();
              applyAppearance();
              showToast("Шрифт удалён");
            }
          });
          list.appendChild(row);
        }
      }
    }
  }

  function renderBlenderInstallations() {
    const sel = $("select-blender-install");
    if (!sel) return;
    sel.innerHTML = "";
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = state.blenderInstalls.length
      ? "Выбрать найденную версию..."
      : "Не найдено автоматически";
    sel.appendChild(defOpt);

    for (const item of state.blenderInstalls) {
      const o = document.createElement("option");
      o.value = item.path;
      o.textContent = `${item.label} (${item.path})`;
      sel.appendChild(o);
    }
    if (state.settings.blender_path) {
      sel.value = state.settings.blender_path;
    }
  }

  function renderDevicesSelect() {
    const sel = $("select-mic");
    if (!sel) return;
    sel.innerHTML = "";
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = "Системный микрофон по умолчанию";
    sel.appendChild(defOpt);

    for (const d of state.devices) {
      const o = document.createElement("option");
      o.value = String(d.id);
      o.textContent = d.is_default ? `${d.name} (по умолчанию)` : d.name;
      sel.appendChild(o);
    }
    sel.value = state.settings.mic_device != null ? String(state.settings.mic_device) : "";
  }

  function renderModelsSelect() {
    const sel = $("select-model");
    if (!sel) return;
    sel.innerHTML = "";
    for (const m of state.models) {
      const o = document.createElement("option");
      o.value = m.id;
      o.textContent = m.label;
      sel.appendChild(o);
    }
    sel.value = state.settings.model || "large-v3-turbo";
    updateModelDesc();
  }

  function updateModelDesc() {
    const sel = $("select-model");
    const desc = $("model-desc");
    if (!sel || !desc) return;
    const found = state.models.find((m) => m.id === sel.value);
    desc.textContent = found ? found.desc : "";
  }

  function renderReplacements() {
    const tog = $("toggle-replacements");
    const list = $("replacements-list");
    if (!tog || !list) return;
    tog.checked = state.settings.replacements_enabled !== false;
    list.innerHTML = "";
    const rules = state.settings.word_replacements || [];
    if (!rules.length) {
      list.innerHTML = '<div class="theme-group-empty">Правила замены пока не добавлены</div>';
      return;
    }

    rules.forEach((rule, idx) => {
      const row = document.createElement("div");
      row.className = "font-item";
      row.innerHTML = `
        <div class="font-item-info">
          <span class="font-item-name">
            <span class="repl-from"></span>
            <span class="repl-arrow">→</span>
            <span class="repl-to"></span>
          </span>
        </div>
        <button class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
      `;
      row.querySelector(".repl-from").textContent = rule.find || "";
      row.querySelector(".repl-to").textContent = rule.replace || "";
      row.querySelector("button").addEventListener("click", async () => {
        const next = rules.filter((_, i) => i !== idx);
        await patchSettings({ word_replacements: next });
        renderReplacements();
      });
      list.appendChild(row);
    });
  }

  function renderStats() {
    const grid = $("stats-grid");
    if (!grid) return;
    const items = state.history || [];
    const totalCount = items.length;
    const micCount = items.filter((i) => i.source_type === "mic").length;
    const fileCount = items.filter((i) => i.source_type === "file").length;
    const totalWords = items.reduce((acc, i) => acc + countWords(i.text || ""), 0);
    const totalSec = items.reduce((acc, i) => acc + Number(i.duration || 0), 0);
    const totalMin = (totalSec / 60).toFixed(1);

    const langCounts = {};
    for (const i of items) {
      if (i.language) {
        const key = i.language.toUpperCase();
        langCounts[key] = (langCounts[key] || 0) + 1;
      }
    }
    const topLang = Object.entries(langCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || "-";

    const cards = [
      { value: String(totalCount), label: "Всего расшифровок" },
      { value: String(totalWords), label: "Слов распознано" },
      { value: `${totalMin} мин`, label: "Аудио обработано" },
      { value: `${micCount} / ${fileCount}`, label: "Микрофон / Файлы" },
      { value: topLang, label: "Основной язык" },
    ];

    grid.innerHTML = "";
    for (const c of cards) {
      const el = document.createElement("div");
      el.className = "stat-card";
      el.innerHTML = `<div class="stat-value"></div><div class="stat-label"></div>`;
      el.querySelector(".stat-value").textContent = c.value;
      el.querySelector(".stat-label").textContent = c.label;
      grid.appendChild(el);
    }
  }

  function populateSettingsUI() {
    const s = state.settings;
    renderThemesGrid();
    renderAccentPalette();
    renderFontSelectors();
    renderBlenderInstallations();
    renderDevicesSelect();
    renderModelsSelect();
    renderReplacements();
    renderStats();

    // Appearance
    const scale = Number(s.ui_scale) || 100;
    $("range-ui-scale").value = String(scale);
    $("val-ui-scale").textContent = `${scale}%`;

    const fSize = Number(s.transcript_font_size) || 15;
    $("range-font-size").value = String(fSize);
    $("val-font-size").textContent = `${fSize} px`;

    const lh = Number(s.transcript_line_height) || 1.6;
    $("range-line-height").value = String(lh);
    $("val-line-height").textContent = lh.toFixed(2);

    // Blender & Telegram
    $("input-blender-path").value = s.blender_path || "";
    $("input-output-base-dir").value = s.output_base_dir || "";
    $("toggle-auto-subfolder").checked = s.auto_subfolder_per_scene !== false;
    $("select-after-finish").value = s.after_finish || "sound";

    $("toggle-tg-enabled").checked = Boolean(s.telegram_enabled);
    $("input-tg-token").value = s.telegram_bot_token || "";
    $("input-tg-chat-id").value = s.telegram_chat_id || "";
    $("toggle-tg-each-scene").checked = Boolean(s.telegram_notify_each_scene);
    $("toggle-tg-on-error").checked = s.telegram_notify_on_error !== false;

    // Voice Transcriber Storage & Engine
    $("input-save-dir").value = s.save_dir || "";
    $("toggle-auto-save").checked = Boolean(s.auto_save);
    $("toggle-save-timestamps").checked = Boolean(s.save_timestamps);
    $("select-auto-format").value = s.auto_save_format || "txt";

    $("select-language").value = s.language || "auto";
    $("select-device").value = s.device || "auto";
    const beamVal = [2, 5, 8].includes(Number(s.beam_size)) ? String(Number(s.beam_size)) : "5";
    $("select-beam-size").value = beamVal;
    $("input-initial-prompt").value = s.initial_prompt || "";
    $("toggle-realtime").checked = s.realtime_enabled !== false;
    $("toggle-vad").checked = Boolean(s.vad_filter);

    const diarOn = s.diarization_enabled !== false;
    const diarSpk = Number(s.diarization_speakers ?? 0) || 0;
    const diarSens = Math.min(100, Math.max(0, Number(s.diarization_sensitivity ?? 50)));
    $("toggle-diarization").checked = diarOn;
    $("select-diarization-speakers").value = String(diarSpk);
    $("select-diarization-speakers").disabled = !diarOn;
    $("range-diarization-sensitivity").value = String(diarSens);
    $("val-diarization-sensitivity").textContent = `${diarSens}%`;
    const sensDisabled = !diarOn || diarSpk > 0;
    $("range-diarization-sensitivity").disabled = sensDisabled;
    $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);

    $("toggle-hotkey").checked = Boolean(s.hotkey_enabled);
    $("input-hotkey").value = s.hotkey_combo || "ctrl+alt+r";
    $("toggle-hotkey-copy").checked = Boolean(s.hotkey_auto_copy);
  }

  function bindSettingsEvents() {
    document.querySelectorAll(".settings-tab").forEach((tab) => {
      tab.addEventListener("click", () => focusSettingsTab(tab.dataset.tab));
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && isSettingsWindow) {
        window.pywebview.api.close_settings_window();
      }
    });

    // Appearance & Themes
    $("btn-import-theme").addEventListener("click", async () => {
      const res = await window.pywebview.api.import_theme();
      if (res.ok && res.added?.length) showToast(`Добавлено тем: ${res.added.length}`, "success");
    });
    $("btn-reload-themes").addEventListener("click", async () => {
      state.themes = await window.pywebview.api.get_themes();
      renderThemesGrid();
      applyAppearance();
      showToast("Список тем обновлён");
    });
    $("btn-open-themes-dir").addEventListener("click", () => window.pywebview.api.open_folder("themes"));

    $("btn-reset-accent").addEventListener("click", async () => {
      await patchSettings({ accent_color: null, accent_shade: 500 });
      renderAccentPalette();
      showToast("Акцентный цвет сброшен");
    });
    document.querySelectorAll(".shade-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const shade = Number(btn.dataset.shade);
        const patch = { accent_shade: shade };
        if (!state.settings.accent_color) patch.accent_color = "blue";
        await patchSettings(patch);
        renderAccentPalette();
      });
    });

    $("range-ui-scale").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-ui-scale").textContent = `${val}%`;
      state.settings.ui_scale = val;
      applyAppearance();
    });
    $("range-ui-scale").addEventListener("change", (e) => {
      patchSettings({ ui_scale: Number(e.target.value) });
    });

    $("range-font-size").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-font-size").textContent = `${val} px`;
      state.settings.transcript_font_size = val;
      applyAppearance();
    });
    $("range-font-size").addEventListener("change", (e) => {
      patchSettings({ transcript_font_size: Number(e.target.value) });
    });

    $("range-line-height").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-line-height").textContent = val.toFixed(2);
      state.settings.transcript_line_height = val;
      applyAppearance();
    });
    $("range-line-height").addEventListener("change", (e) => {
      patchSettings({ transcript_line_height: Number(e.target.value) });
    });

    $("btn-reset-appearance").addEventListener("click", async () => {
      await window.pywebview.api.reset_settings("appearance");
      showToast("Оформление сброшено", "success");
    });
    $("btn-reset-window-size").addEventListener("click", async () => {
      await window.pywebview.api.reset_window_size();
      showToast("Размер окна сброшен (1240 x 820)");
    });
    $("btn-reset-all-settings").addEventListener("click", async () => {
      await window.pywebview.api.reset_settings("all");
      showToast("Все настройки сброшены", "success");
    });

    // Fonts
    $("select-ui-font").addEventListener("change", (e) => patchSettings({ ui_font: e.target.value }));
    $("select-transcript-font").addEventListener("change", (e) => patchSettings({ transcript_font: e.target.value }));
    $("btn-upload-font").addEventListener("click", () => window.pywebview.api.upload_font());
    $("btn-open-fonts-dir").addEventListener("click", () => window.pywebview.api.open_folder("fonts"));

    // Blender & Folders
    $("btn-refresh-blenders").addEventListener("click", async () => {
      state.blenderInstalls = await window.pywebview.api.refresh_blender_installations();
      renderBlenderInstallations();
      showToast(`Найдено версий Blender: ${state.blenderInstalls.length}`);
    });
    $("select-blender-install").addEventListener("change", (e) => {
      if (e.target.value) {
        patchSettings({ blender_path: e.target.value, blender_path_custom: true });
      }
    });
    $("input-blender-path").addEventListener("change", (e) => {
      patchSettings({ blender_path: e.target.value.trim(), blender_path_custom: true });
    });
    $("btn-pick-blender").addEventListener("click", () => window.pywebview.api.pick_blender_exe());
    $("btn-pick-output-dir").addEventListener("click", () => window.pywebview.api.pick_output_base_dir());
    $("btn-reset-output-dir").addEventListener("click", () => window.pywebview.api.reset_output_base_dir());
    $("btn-open-output-dir").addEventListener("click", () => window.pywebview.api.open_folder("output"));
    $("toggle-auto-subfolder").addEventListener("change", (e) => {
      patchSettings({ auto_subfolder_per_scene: e.target.checked });
    });
    $("select-after-finish").addEventListener("change", (e) => {
      patchSettings({ after_finish: e.target.value });
    });

    // Telegram
    $("toggle-tg-enabled").addEventListener("change", (e) => patchSettings({ telegram_enabled: e.target.checked }));
    $("input-tg-token").addEventListener("change", (e) => patchSettings({ telegram_bot_token: e.target.value.trim() }));
    $("input-tg-chat-id").addEventListener("change", (e) => patchSettings({ telegram_chat_id: e.target.value.trim() }));
    $("toggle-tg-each-scene").addEventListener("change", (e) => {
      patchSettings({ telegram_notify_each_scene: e.target.checked });
    });
    $("toggle-tg-on-error").addEventListener("change", (e) => {
      patchSettings({ telegram_notify_on_error: e.target.checked });
    });
    $("btn-tg-detect").addEventListener("click", async () => {
      const token = $("input-tg-token").value.trim();
      const res = await window.pywebview.api.telegram_detect_chat_id(token);
      if (res.ok) {
        $("input-tg-chat-id").value = res.chat_id;
        showToast(`Chat ID найден: ${res.chat_id}${res.label ? ` (${res.label})` : ""}`, "success");
      } else {
        showToast(res.error || "Не удалось определить Chat ID", "error");
      }
    });
    $("btn-tg-test").addEventListener("click", async () => {
      const token = $("input-tg-token").value.trim();
      const chatId = $("input-tg-chat-id").value.trim();
      const res = await window.pywebview.api.telegram_send_test(token, chatId);
      if (res.ok) showToast("Тестовое сообщение отправлено в Telegram", "success");
      else showToast(res.error || "Ошибка отправки в Telegram", "error");
    });

    // Voice Transcriber Storage
    $("btn-pick-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_save_dir();
      if (res.ok) {
        $("input-save-dir").value = res.save_dir;
        showToast("Папка сохранения обновлена", "success");
      }
    });
    $("btn-reset-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.reset_save_dir();
      if (res.ok) {
        $("input-save-dir").value = res.save_dir;
        showToast("Выбрана папка проекта по умолчанию", "success");
      }
    });
    $("btn-open-save-dir").addEventListener("click", () => window.pywebview.api.open_folder("save_dir"));
    $("toggle-auto-save").addEventListener("change", (e) => patchSettings({ auto_save: e.target.checked }));
    $("toggle-save-timestamps").addEventListener("change", (e) => patchSettings({ save_timestamps: e.target.checked }));
    $("select-auto-format").addEventListener("change", (e) => patchSettings({ auto_save_format: e.target.value }));

    // Word Replacements
    $("toggle-replacements").addEventListener("change", (e) => {
      patchSettings({ replacements_enabled: e.target.checked });
    });
    const addReplacement = async () => {
      const find = ($("input-repl-find").value || "").trim();
      const replace = ($("input-repl-to").value || "").trim();
      if (!find) return;
      const next = [...(state.settings.word_replacements || []), { find, replace }];
      $("input-repl-find").value = "";
      $("input-repl-to").value = "";
      await patchSettings({ word_replacements: next });
      renderReplacements();
      showToast("Правило замены добавлено", "success");
    };
    $("btn-add-replacement").addEventListener("click", addReplacement);
    $("input-repl-to").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addReplacement();
    });
    $("btn-apply-replacements-now").addEventListener("click", async () => {
      const rules = state.settings.word_replacements || [];
      if (!rules.length) {
        showToast("Сначала добавь хотя бы одно правило");
        return;
      }
      await window.pywebview.api.apply_replacements_to_open_text();
      showToast("Замены применены к тексту", "success");
    });

    // Whisper Engine & Audio
    $("select-model").addEventListener("change", (e) => {
      updateModelDesc();
      patchSettings({ model: e.target.value });
    });
    $("select-language").addEventListener("change", (e) => patchSettings({ language: e.target.value }));
    $("select-device").addEventListener("change", (e) => patchSettings({ device: e.target.value }));
    $("select-beam-size").addEventListener("change", (e) => patchSettings({ beam_size: Number(e.target.value) || 5 }));
    $("input-initial-prompt").addEventListener("change", (e) => patchSettings({ initial_prompt: e.target.value.trim() }));
    $("toggle-realtime").addEventListener("change", (e) => patchSettings({ realtime_enabled: e.target.checked }));
    $("toggle-vad").addEventListener("change", (e) => patchSettings({ vad_filter: e.target.checked }));
    $("toggle-diarization").addEventListener("change", (e) => {
      const enabled = e.target.checked;
      const spkCount = Number($("select-diarization-speakers").value) || 0;
      $("select-diarization-speakers").disabled = !enabled;
      const sensDisabled = !enabled || spkCount > 0;
      $("range-diarization-sensitivity").disabled = sensDisabled;
      $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);
      patchSettings({ diarization_enabled: enabled });
    });
    $("select-diarization-speakers").addEventListener("change", (e) => {
      const spkCount = Number(e.target.value) || 0;
      const sensDisabled = !$("toggle-diarization").checked || spkCount > 0;
      $("range-diarization-sensitivity").disabled = sensDisabled;
      $("wrap-diarization-sensitivity").classList.toggle("disabled", sensDisabled);
      patchSettings({ diarization_speakers: spkCount });
    });
    $("range-diarization-sensitivity").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-diarization-sensitivity").textContent = `${val}%`;
      state.settings.diarization_sensitivity = val;
    });
    $("range-diarization-sensitivity").addEventListener("change", (e) => {
      patchSettings({ diarization_sensitivity: Number(e.target.value) });
    });

    $("btn-refresh-mics").addEventListener("click", async () => {
      state.devices = await window.pywebview.api.list_devices();
      renderDevicesSelect();
      showToast("Список микрофонов обновлён");
    });
    $("select-mic").addEventListener("change", (e) => {
      const val = e.target.value === "" ? null : Number(e.target.value);
      patchSettings({ mic_device: val });
    });

    // Global Hotkey
    $("toggle-hotkey").addEventListener("change", (e) => patchSettings({ hotkey_enabled: e.target.checked }));
    $("input-hotkey").addEventListener("change", (e) => patchSettings({ hotkey_combo: e.target.value.trim() }));
    $("toggle-hotkey-copy").addEventListener("change", (e) => patchSettings({ hotkey_auto_copy: e.target.checked }));
  }

  // ------------------------------------------------------------------
  // Shared Main Window Events (Tabs, Settings Button, Drag-and-Drop)
  // ------------------------------------------------------------------
  function bindSharedMainEvents() {
    document.querySelectorAll(".tool-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTool(btn.dataset.tool, true));
    });

    // Horizontal mouse-wheel scroll on top workspace bar when many tabs exist
    const tabsBar = $("workspace-tabs");
    if (tabsBar) {
      tabsBar.addEventListener("wheel", (e) => {
        if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
          tabsBar.scrollLeft += e.deltaY;
          e.preventDefault();
        }
      }, { passive: false });
    }

    // Ctrl+1..9 quick workspace switching
    document.addEventListener("keydown", (e) => {
      if (e.ctrlKey && !e.altKey && !e.shiftKey && e.key >= "1" && e.key <= "9") {
        const tabs = Array.from(document.querySelectorAll(".tool-tab"));
        const idx = Number(e.key) - 1;
        if (tabs[idx]?.dataset?.tool) {
          e.preventDefault();
          switchTool(tabs[idx].dataset.tool, true);
        }
      }
    });

    $("btn-open-settings").addEventListener("click", () => {
      window.pywebview.api.open_settings_window("");
    });

    // Safe Global Drag & Drop Overlay
    let dragDepth = 0;
    const hideDrag = () => {
      dragDepth = 0;
      $("drag-overlay").classList.add("hidden");
    };
    const isFileDrag = (e) => {
      const types = e.dataTransfer?.types;
      return types && Array.from(types).includes("Files");
    };

    window.addEventListener("dragenter", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      dragDepth += 1;
      $("drag-overlay").classList.remove("hidden");
    });
    window.addEventListener("dragover", (e) => {
      if (isFileDrag(e)) e.preventDefault();
    });
    window.addEventListener("dragleave", (e) => {
      if (!isFileDrag(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) hideDrag();
    });
    window.addEventListener("drop", (e) => {
      if (isFileDrag(e)) e.preventDefault();
      hideDrag();
    });
    window.addEventListener("dragend", hideDrag);
    window.addEventListener("blur", hideDrag);
    $("btn-close-drag").addEventListener("click", hideDrag);
    $("drag-overlay").addEventListener("click", (e) => {
      if (e.target === $("drag-overlay")) hideDrag();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hideDrag();
    });
  }

  // ------------------------------------------------------------------
  // Unified Backend Event Router
  // ------------------------------------------------------------------
  window.__onBackendEvent = async (eventName, payload) => {
    if (eventName === "settings_updated") {
      if (payload && payload.settings) {
        const prevTheme = state.settings.theme;
        state.settings = payload.settings;
        if (prevTheme !== state.settings.theme) {
          state.themes = await window.pywebview.api.get_themes();
        }
        applyAppearance();
        if (isSettingsWindow) populateSettingsUI();
      }
      return;
    }

    if (eventName === "themes_updated") {
      state.themes = payload?.themes || [];
      applyAppearance();
      if (isSettingsWindow) renderThemesGrid();
      return;
    }

    if (eventName === "fonts_updated") {
      state.fonts = payload?.fonts || [];
      await registerCustomFonts(state.fonts);
      applyAppearance();
      if (isSettingsWindow) renderFontSelectors();
      return;
    }

    if (eventName === "settings_focus_tab") {
      if (isSettingsWindow && payload?.tab) {
        focusSettingsTab(payload.tab);
      }
      return;
    }

    if (eventName === "history_updated") {
      if (payload && Array.isArray(payload.history)) {
        state.history = payload.history;
        if (isSettingsWindow) renderStats();
      }
      return;
    }

    if (isSettingsWindow) {
      if (eventName === "transcribe_done" && payload?.item) {
        const item = payload.item;
        const idx = state.history.findIndex((i) => i.id === item.id);
        if (idx >= 0) state.history[idx] = item;
        else state.history.unshift(item);
        renderStats();
      }
      return;
    }

    if (eventName === "switch_tool" && payload?.tool) {
      switchTool(payload.tool, true);
      return;
    }

    if (eventName === "drop_error") {
      showToast(payload?.error || "Неподдерживаемый файл", "error");
      return;
    }

    // Route to tool modules
    modules.render?.onBackendEvent?.(eventName, payload);
    modules.transcriber?.onBackendEvent?.(eventName, payload);
  };

  // ------------------------------------------------------------------
  // Bootstrap
  // ------------------------------------------------------------------
  async function init() {
    const initial = await window.pywebview.api.get_initial_state();
    state.settings = initial.settings || {};
    state.projects = initial.projects || [];
    state.history = initial.history || [];
    state.themes = initial.themes || [];
    state.fonts = initial.fonts || [];
    state.blenderInstalls = initial.blender_installations || [];
    state.devices = initial.devices || [];
    state.models = initial.models || [];
    state.hardware = initial.hardware || {};

    await registerCustomFonts(state.fonts);
    applyAppearance();

    if (isSettingsWindow) {
      $("settings-modal").classList.remove("hidden");
      populateSettingsUI();
      bindSettingsEvents();
      if (initialSettingsTab) focusSettingsTab(initialSettingsTab);
      return;
    }

    bindSharedMainEvents();
    modules.render?.init?.();
    modules.transcriber?.init?.();

    const savedTool = state.settings.active_tool === "transcriber" ? "transcriber" : "render";
    switchTool(savedTool, false);
  }

  window.MT = {
    $,
    state,
    modules,
    isSettingsWindow,
    hexToRgba,
    formatDuration,
    countWords,
    showToast,
    patchSettings,
    switchTool,
    setToolActivity,
  };

  window.addEventListener("pywebviewready", init);
})();
