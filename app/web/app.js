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

  const LAYOUT_DEFAULTS = {
    sidebar_width: 272,
    sidebar_collapsed: false,
    settings_nav_width: 204,
    conv_split_ratio: 0.57,
    render_log_height: 210,
    up_preview_height: 340,
    up_models_height: 250,
  };
  const LAYOUT_STORAGE_KEY = "mt_layout_v1";

  const $ = (id) => document.getElementById(id);

  const state = {
    settings: {},
    projects: [],
    history: [],
    stats: null,
    themes: [],
    fonts: [],
    blenderInstalls: [],
    devices: [],
    models: [],
    hardware: {},
    renderStatus: {},
    shutdownScheduled: false,
    tgBotStatus: {},
    miniappStatus: {},
    viewerServer: {},
    bgModelStatus: {},
    upscalerModels: {},
    activeTool: "render",
    loadedFonts: new Map(), // id -> FontFace
    lastThemeId: "",
    lastThemeCss: "",
    lastReplacementsKey: "",
    toastTimer: null,
    initialized: false,
    initializing: false,
    settingsEventsBound: false,
    resetConfirmPending: false,
    resetConfirmTimer: null,
  };

  const modules = {};

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function hexToRgba(hex, alpha) {
    const clean = String(hex || "").replace("#", "");
    if (clean.length !== 6) return `rgba(59, 130, 246, ${alpha})`;
    const r = parseInt(clean.slice(0, 2), 16);
    const g = parseInt(clean.slice(2, 4), 16);
    const b = parseInt(clean.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function getContrastTextColor(hex) {
    const clean = String(hex || "").replace("#", "");
    if (clean.length !== 6) return "#ffffff";
    const toLinear = (c) => {
      const v = c / 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    const r = toLinear(parseInt(clean.slice(0, 2), 16));
    const g = toLinear(parseInt(clean.slice(2, 4), 16));
    const b = toLinear(parseInt(clean.slice(4, 6), 16));
    const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    return luminance > 0.42 ? "#09090b" : "#ffffff";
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
    if (isSettingsWindow) {
      syncDependentSettingStates();
    }
    return state.settings;
  }

  // ------------------------------------------------------------------
  // Tool Switcher Tabs
  // ------------------------------------------------------------------
  const VALID_TOOLS = ["render", "transcriber", "viewer", "converter", "upscaler"];

  function updateDragOverlayCopy(tool) {
    const titleEl = $("drag-overlay-title");
    const hintEl = $("drag-overlay-hint");
    if (!titleEl || !hintEl) return;
    if (tool === "viewer") {
      titleEl.textContent = "Отпусти 1-2 изображения (A/B) или папку секвенции (Flipbook)";
      hintEl.textContent = "PNG, JPG, WebP, BMP, TIFF, EXR. Нажми Esc для отмены.";
    } else if (tool === "converter") {
      titleEl.textContent = "Отпусти изображения для пакета, видеофайл или папку секвенции";
      hintEl.textContent = "Пакетная конвертация, удаление фона и сборка видео. Нажми Esc для отмены.";
    } else if (tool === "upscaler") {
      titleEl.textContent = "Отпусти изображения или папку для AI-апскейла (2x / 4x)";
      hintEl.textContent = "PNG, JPG, WebP, TIFF, EXR/HDR. Нажми Esc для отмены.";
    } else {
      titleEl.textContent = "Отпусти .blend, изображения, папку с секвенцией или аудио/видео";
      hintEl.textContent = "Файл откроется в нужном инструменте. Нажми Esc для отмены.";
    }
  }

  function switchTool(tool, persist = true) {
    if (!VALID_TOOLS.includes(tool)) return;
    const prevTool = state.activeTool;
    if (prevTool && prevTool !== tool && modules[prevTool]?.onDeactivated) {
      modules[prevTool].onDeactivated();
    }
    state.activeTool = tool;

    document.querySelectorAll(".tool-tab").forEach((btn) => {
      const isActive = btn.dataset.tool === tool;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });

    for (const t of VALID_TOOLS) {
      const show = t === tool;
      $(`sidebar-${t}`)?.classList.toggle("hidden", !show);
      $(`view-${t}`)?.classList.toggle("hidden", !show);
    }

    $("blender-pill")?.classList.toggle("hidden", tool !== "render");
    $("hw-indicator")?.classList.toggle("hidden", tool !== "transcriber");
    const toolPill = $("tool-footer-pill");
    const toolPillText = $("tool-footer-pill-text");
    if (toolPill && toolPillText) {
      const showOther = tool === "viewer" || tool === "converter" || tool === "upscaler";
      toolPill.classList.toggle("hidden", !showOther);
      if (tool === "viewer") {
        toolPillText.textContent = "Lookdev · A/B + Flipbook";
      } else if (tool === "converter") {
        toolPillText.textContent = "PyAV + ONNX готовы";
      } else if (tool === "upscaler") {
        const gpuLbl = state.upscalerModels?.hardware?.gpu_label || "CPU";
        toolPillText.textContent = `ONNX · ${gpuLbl}`;
      }
    }

    updateDragOverlayCopy(tool);

    if (modules[tool]?.onActivated) {
      modules[tool].onActivated();
    }

    if (persist && state.settings.active_tool !== tool) {
      state.settings.active_tool = tool;
      window.pywebview.api.update_settings({ active_tool: tool });
    }
  }

  function setToolActivity(tool, active, kind = "normal") {
    const idMap = {
      render: "tab-dot-render",
      transcriber: "tab-dot-transcriber",
      converter: "tab-dot-converter",
      upscaler: "tab-dot-upscaler",
    };
    const dot = $(idMap[tool] || "");
    if (!dot) return;
    dot.classList.toggle("hidden", !active);
    dot.classList.toggle("recording", active && kind === "recording");
  }

  // Cross-tool navigation helpers
  async function openInViewerFlipbook(folderOrFilePath) {
    if (!folderOrFilePath) return;
    switchTool("viewer", true);
    if (modules.viewer?.openFlipbook) {
      await modules.viewer.openFlipbook(folderOrFilePath);
    }
  }

  async function openInViewerAB(pathA, pathB) {
    if (!pathA && !pathB) return;
    switchTool("viewer", true);
    if (modules.viewer?.openAB) {
      await modules.viewer.openAB(pathA, pathB);
    }
  }

  async function openInConverterSequence(folderPath, fps = 24) {
    if (!folderPath) return;
    switchTool("converter", true);
    if (modules.converter?.openVideoSource) {
      await modules.converter.openVideoSource(folderPath, fps);
    }
  }

  async function openInTranscriberAudio(audioPath) {
    if (!audioPath) return;
    switchTool("transcriber", true);
    const res = await window.pywebview.api.transcribe_file_path(audioPath);
    if (res && !res.ok && res.error) {
      showToast(res.error, "error");
    }
  }

  async function openInUpscaler(paths) {
    const arr = Array.isArray(paths) ? paths.filter(Boolean) : (paths ? [paths] : []);
    if (!arr.length) return;
    switchTool("upscaler", true);
    if (modules.upscaler?.openImages) {
      await modules.upscaler.openImages(arr);
    }
  }

  async function openInConverterImages(paths) {
    const arr = Array.isArray(paths) ? paths.filter(Boolean) : (paths ? [paths] : []);
    if (!arr.length) return;
    switchTool("converter", true);
    if (modules.converter?.openImages) {
      await modules.converter.openImages(arr);
    }
  }

  // ------------------------------------------------------------------
  // Appearance, Themes & Fonts
  // ------------------------------------------------------------------
  async function registerCustomFonts(fonts) {
    for (const f of fonts) {
      if (state.loadedFonts.has(f.id)) continue;
      try {
        const quotedFamily = `"${String(f.family || "").replace(/"/g, '\\"')}"`;
        const face = new FontFace(quotedFamily, `url(${f.data_url})`);
        await face.load();
        document.fonts.add(face);
        state.loadedFonts.set(f.id, face);
      } catch (_) {}
    }
  }

  function unloadCustomFont(fontId) {
    const face = state.loadedFonts.get(fontId);
    if (face) {
      try {
        document.fonts.delete(face);
      } catch (_) {}
      state.loadedFonts.delete(fontId);
    }
  }

  function resolveFontStack(fontId) {
    const builtin = BUILTIN_FONTS.find((b) => b.id === fontId);
    if (builtin) return builtin.stack;
    const custom = state.fonts.find((f) => f.id === fontId);
    if (custom) return `"${custom.family}", "Segoe UI", sans-serif`;
    return BUILTIN_FONTS[0].stack;
  }

  function getUiZoom() {
    const raw = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--ui-zoom"));
    return Number.isFinite(raw) && raw > 0.2 ? raw : 1;
  }

  function readCachedLayout() {
    try {
      const raw = window.localStorage?.getItem(LAYOUT_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function writeCachedLayout(patch) {
    try {
      const next = { ...readCachedLayout(), ...patch };
      window.localStorage?.setItem(LAYOUT_STORAGE_KEY, JSON.stringify(next));
    } catch (_) {}
  }

  function getMaxSidebarWidth() {
    const bodyEl = $("app-body");
    const avail = bodyEl ? bodyEl.clientWidth : Math.floor(window.innerWidth / getUiZoom());
    if (!avail || avail < 400) return 272;
    const ratioCap = avail < 800 ? 0.38 : 0.52;
    return Math.max(190, Math.min(560, Math.floor(avail * ratioCap), avail - 360));
  }

  function getMaxSettingsNavWidth() {
    const modalBody = document.querySelector(".modal-body");
    const avail = modalBody ? modalBody.clientWidth : Math.floor(window.innerWidth / getUiZoom());
    if (!avail || avail < 360) return 204;
    return Math.max(150, Math.min(320, Math.floor(avail * 0.42), avail - 280));
  }

  function applyLayoutFromSettings(src) {
    const data = src || state.settings || {};
    const root = document.documentElement;

    const prefSidebar = Math.min(560, Math.max(190, Number(data.sidebar_width) || LAYOUT_DEFAULTS.sidebar_width));
    const liveSidebar = Math.min(prefSidebar, getMaxSidebarWidth());
    root.style.setProperty("--sidebar-width", `${Math.round(liveSidebar)}px`);
    const sbResizer = $("sidebar-resizer");
    if (sbResizer) {
      sbResizer.setAttribute("aria-valuenow", String(Math.round(liveSidebar)));
      sbResizer.setAttribute("aria-valuemax", String(getMaxSidebarWidth()));
    }

    const collapsed = Boolean(data.sidebar_collapsed);
    $("app-body")?.classList.toggle("sidebar-collapsed", collapsed);
    const toggleBtn = $("btn-toggle-sidebar");
    if (toggleBtn) {
      toggleBtn.classList.toggle("collapsed", collapsed);
      toggleBtn.setAttribute("aria-expanded", String(!collapsed));
    }

    const prefNav = Math.min(320, Math.max(150, Number(data.settings_nav_width) || LAYOUT_DEFAULTS.settings_nav_width));
    const liveNav = Math.min(prefNav, getMaxSettingsNavWidth());
    root.style.setProperty("--settings-nav-width", `${Math.round(liveNav)}px`);
    const navResizer = $("settings-nav-resizer");
    if (navResizer) {
      navResizer.setAttribute("aria-valuenow", String(Math.round(liveNav)));
      navResizer.setAttribute("aria-valuemax", String(getMaxSettingsNavWidth()));
    }

    const convRatio = Math.min(0.72, Math.max(0.30, Number(data.conv_split_ratio) || LAYOUT_DEFAULTS.conv_split_ratio));
    const convPct = +(convRatio * 100).toFixed(2);
    root.style.setProperty("--conv-split-left", `${convPct}%`);
    document.querySelectorAll(".conv-split-resizer").forEach((el) => {
      el.setAttribute("aria-valuenow", String(Math.round(convPct)));
    });

    const logH = Math.min(560, Math.max(110, Number(data.render_log_height) || LAYOUT_DEFAULTS.render_log_height));
    root.style.setProperty("--render-log-height", `${Math.round(logH)}px`);
    $("render-log-resizer")?.setAttribute("aria-valuenow", String(Math.round(logH)));

    const upPrevH = Math.min(680, Math.max(200, Number(data.up_preview_height) || LAYOUT_DEFAULTS.up_preview_height));
    root.style.setProperty("--up-preview-height", `${Math.round(upPrevH)}px`);
    $("up-preview-resizer")?.setAttribute("aria-valuenow", String(Math.round(upPrevH)));

    const upModH = Math.min(520, Math.max(130, Number(data.up_models_height) || LAYOUT_DEFAULTS.up_models_height));
    root.style.setProperty("--up-models-height", `${Math.round(upModH)}px`);
    $("up-sidebar-resizer")?.setAttribute("aria-valuenow", String(Math.round(upModH)));
  }

  function setupSplitResizer(el, opts) {
    if (!el || el.dataset.resizerBound === "1") return;
    el.dataset.resizerBound = "1";
    const axis = opts.axis === "y" ? "y" : "x";
    const bodyClass = axis === "x" ? "is-resizing-x" : "is-resizing-y";
    let dragging = false;
    let pointerId = null;
    let startClient = 0;
    let startVal = 0;
    let lastRaw = 0;
    let lastClamped = 0;
    let willCollapse = false;

    const finishDrag = (commit) => {
      if (!dragging) return;
      dragging = false;
      el.classList.remove("dragging", "will-collapse");
      document.body.classList.remove(bodyClass);
      if (pointerId != null) {
        try {
          el.releasePointerCapture(pointerId);
        } catch (_) {}
      }
      pointerId = null;
      if (!commit) return;
      if (willCollapse && typeof opts.onCollapse === "function") {
        willCollapse = false;
        opts.onCollapse();
        return;
      }
      willCollapse = false;
      if (typeof opts.onCommit === "function") {
        opts.onCommit(lastClamped);
      }
    };

    el.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      dragging = true;
      pointerId = e.pointerId;
      startClient = axis === "x" ? e.clientX : e.clientY;
      startVal = opts.getValue();
      lastRaw = startVal;
      lastClamped = startVal;
      willCollapse = false;
      el.classList.add("dragging");
      document.body.classList.add(bodyClass);
      try {
        el.setPointerCapture(e.pointerId);
      } catch (_) {}
    });

    el.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const curClient = axis === "x" ? e.clientX : e.clientY;
      const deltaCss = (curClient - startClient) / getUiZoom();
      const raw = typeof opts.deltaToValue === "function"
        ? opts.deltaToValue(startVal, deltaCss, el)
        : startVal + deltaCss;
      const minV = opts.getMin();
      const maxV = opts.getMax();
      lastRaw = raw;
      lastClamped = Math.min(maxV, Math.max(minV, raw));
      willCollapse = typeof opts.collapseThreshold === "number" && raw < opts.collapseThreshold;
      el.classList.toggle("will-collapse", willCollapse);
      if (typeof opts.onChange === "function") {
        opts.onChange(lastClamped);
      }
    });

    el.addEventListener("pointerup", () => finishDrag(true));
    el.addEventListener("pointercancel", () => finishDrag(false));

    el.addEventListener("dblclick", (e) => {
      e.preventDefault();
      const def = opts.defaultValue;
      const clamped = Math.min(opts.getMax(), Math.max(opts.getMin(), def));
      if (typeof opts.onChange === "function") opts.onChange(clamped);
      if (typeof opts.onCommit === "function") opts.onCommit(clamped);
    });

    el.addEventListener("keydown", (e) => {
      const decKey = axis === "x" ? "ArrowLeft" : "ArrowUp";
      const incKey = axis === "x" ? "ArrowRight" : "ArrowDown";
      let next = null;
      const step = e.shiftKey ? (opts.bigStep ?? 32) : (opts.step ?? 12);
      if (e.key === decKey) {
        next = opts.getValue() - step;
      } else if (e.key === incKey) {
        next = opts.getValue() + step;
      } else if (e.key === "Home") {
        next = opts.defaultValue;
      } else {
        return;
      }
      e.preventDefault();
      const clamped = Math.min(opts.getMax(), Math.max(opts.getMin(), next));
      if (typeof opts.onChange === "function") opts.onChange(clamped);
      if (typeof opts.onCommit === "function") opts.onCommit(clamped);
    });
  }

  function persistLayoutPatch(patch) {
    Object.assign(state.settings, patch);
    writeCachedLayout(patch);
    if (window.pywebview?.api?.update_settings) {
      window.pywebview.api.update_settings(patch).catch?.(() => {});
    }
  }

  function setSidebarCollapsed(collapsed) {
    const next = Boolean(collapsed);
    state.settings.sidebar_collapsed = next;
    applyLayoutFromSettings(state.settings);
    persistLayoutPatch({ sidebar_collapsed: next });
  }

  function bindLayoutResizers() {
    if (isSettingsWindow) {
      setupSplitResizer($("settings-nav-resizer"), {
        axis: "x",
        defaultValue: LAYOUT_DEFAULTS.settings_nav_width,
        getMin: () => 150,
        getMax: () => getMaxSettingsNavWidth(),
        getValue: () => {
          const nav = $("settings-nav");
          return nav ? nav.offsetWidth : (Number(state.settings.settings_nav_width) || LAYOUT_DEFAULTS.settings_nav_width);
        },
        onChange: (val) => {
          const v = Math.round(val);
          document.documentElement.style.setProperty("--settings-nav-width", `${v}px`);
          $("settings-nav-resizer")?.setAttribute("aria-valuenow", String(v));
        },
        onCommit: (val) => persistLayoutPatch({ settings_nav_width: Math.round(val) }),
      });

      const modalBody = document.querySelector(".modal-body");
      if (modalBody && typeof ResizeObserver === "function" && !modalBody.dataset.roBound) {
        modalBody.dataset.roBound = "1";
        new ResizeObserver(() => applyLayoutFromSettings(state.settings)).observe(modalBody);
      }
      return;
    }

    // Main Sidebar Resizer
    setupSplitResizer($("sidebar-resizer"), {
      axis: "x",
      defaultValue: LAYOUT_DEFAULTS.sidebar_width,
      collapseThreshold: 120,
      getMin: () => 190,
      getMax: () => getMaxSidebarWidth(),
      getValue: () => {
        const sb = $("app-sidebar");
        return sb ? sb.offsetWidth : (Number(state.settings.sidebar_width) || LAYOUT_DEFAULTS.sidebar_width);
      },
      onChange: (val) => {
        const v = Math.round(val);
        document.documentElement.style.setProperty("--sidebar-width", `${v}px`);
        $("sidebar-resizer")?.setAttribute("aria-valuenow", String(v));
      },
      onCommit: (val) => persistLayoutPatch({ sidebar_width: Math.round(val), sidebar_collapsed: false }),
      onCollapse: () => setSidebarCollapsed(true),
    });

    $("btn-toggle-sidebar")?.addEventListener("click", () => {
      setSidebarCollapsed(!state.settings.sidebar_collapsed);
    });

    const appBody = $("app-body");
    if (appBody && typeof ResizeObserver === "function" && !appBody.dataset.roBound) {
      appBody.dataset.roBound = "1";
      new ResizeObserver(() => applyLayoutFromSettings(state.settings)).observe(appBody);
    }

    // Converter Queue <-> Preview Splitters (all 3 modes share ratio)
    document.querySelectorAll(".conv-split-resizer").forEach((resizerEl) => {
      setupSplitResizer(resizerEl, {
        axis: "x",
        defaultValue: LAYOUT_DEFAULTS.conv_split_ratio,
        step: 0.03,
        bigStep: 0.08,
        getMin: () => 0.30,
        getMax: () => 0.72,
        getValue: () => Number(state.settings.conv_split_ratio) || LAYOUT_DEFAULTS.conv_split_ratio,
        deltaToValue: (startRatio, deltaCss, el) => {
          const parent = el.parentElement;
          const totalW = parent ? Math.max(200, parent.clientWidth) : 800;
          return startRatio + deltaCss / totalW;
        },
        onChange: (ratio) => {
          const pct = +(ratio * 100).toFixed(2);
          document.documentElement.style.setProperty("--conv-split-left", `${pct}%`);
          document.querySelectorAll(".conv-split-resizer").forEach((el) => {
            el.setAttribute("aria-valuenow", String(Math.round(pct)));
          });
        },
        onCommit: (ratio) => persistLayoutPatch({ conv_split_ratio: +ratio.toFixed(3) }),
      });
    });

    // Render Log Vertical Resizer
    setupSplitResizer($("render-log-resizer"), {
      axis: "y",
      defaultValue: LAYOUT_DEFAULTS.render_log_height,
      getMin: () => 110,
      getMax: () => 560,
      getValue: () => {
        const logEl = $("render-log-output");
        return logEl ? logEl.offsetHeight : (Number(state.settings.render_log_height) || LAYOUT_DEFAULTS.render_log_height);
      },
      onChange: (val) => {
        const v = Math.round(val);
        document.documentElement.style.setProperty("--render-log-height", `${v}px`);
        $("render-log-resizer")?.setAttribute("aria-valuenow", String(v));
      },
      onCommit: (val) => persistLayoutPatch({ render_log_height: Math.round(val) }),
    });

    // Upscaler Preview Vertical Resizer
    setupSplitResizer($("up-preview-resizer"), {
      axis: "y",
      defaultValue: LAYOUT_DEFAULTS.up_preview_height,
      getMin: () => 200,
      getMax: () => 680,
      getValue: () => {
        const box = document.querySelector(".up-preview-box");
        return box ? box.offsetHeight : (Number(state.settings.up_preview_height) || LAYOUT_DEFAULTS.up_preview_height);
      },
      onChange: (val) => {
        const v = Math.round(val);
        document.documentElement.style.setProperty("--up-preview-height", `${v}px`);
        $("up-preview-resizer")?.setAttribute("aria-valuenow", String(v));
      },
      onCommit: (val) => persistLayoutPatch({ up_preview_height: Math.round(val) }),
    });

    // Upscaler Sidebar Models <-> Queue Vertical Resizer
    setupSplitResizer($("up-sidebar-resizer"), {
      axis: "y",
      defaultValue: LAYOUT_DEFAULTS.up_models_height,
      getMin: () => 130,
      getMax: () => 520,
      getValue: () => {
        const list = $("upscaler-models-list");
        return list ? list.offsetHeight : (Number(state.settings.up_models_height) || LAYOUT_DEFAULTS.up_models_height);
      },
      onChange: (val) => {
        const v = Math.round(val);
        document.documentElement.style.setProperty("--up-models-height", `${v}px`);
        $("up-sidebar-resizer")?.setAttribute("aria-valuenow", String(v));
      },
      onCommit: (val) => persistLayoutPatch({ up_models_height: Math.round(val) }),
    });
  }

  function applyAppearance(instant = false) {
    if (instant) {
      document.documentElement.classList.add("no-transitions");
    }
    const s = state.settings;
    const theme =
      state.themes.find((t) => t.id === s.theme) ||
      state.themes.find((t) => t.id === "deep-slate") ||
      state.themes[0];
    if (theme && (theme.id !== state.lastThemeId || theme.css !== state.lastThemeCss)) {
      $("active-theme-style").textContent = theme.css;
      state.lastThemeId = theme.id;
      state.lastThemeCss = theme.css;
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
      root.style.setProperty("--on-accent", getContrastTextColor(mainHex));
    } else {
      ["--accent", "--accent-hover", "--accent-soft", "--accent-glow", "--wave-color", "--on-accent"].forEach(
        (prop) => root.style.removeProperty(prop)
      );
    }

    applyLayoutFromSettings(s);

    if (instant) {
      void document.documentElement.offsetHeight;
      requestAnimationFrame(() => document.documentElement.classList.remove("no-transitions"));
    }

    if (!isSettingsWindow) {
      modules.render?.onSettingsUpdated?.();
      modules.transcriber?.onSettingsUpdated?.();
      modules.viewer?.onSettingsUpdated?.();
      modules.converter?.onSettingsUpdated?.();
      modules.upscaler?.onSettingsUpdated?.();
    }
  }

  // ------------------------------------------------------------------
  // Settings Window UI
  // ------------------------------------------------------------------
  function focusSettingsTab(tabName) {
    if (!tabName) return;
    const tab = document.querySelector(`.settings-tab[data-tab="${tabName}"]`);
    if (!tab) return;
    document.querySelectorAll(".settings-tab").forEach((t) => {
      const isActive = t === tab;
      t.classList.toggle("active", isActive);
      t.setAttribute("aria-selected", String(isActive));
    });
    document.querySelectorAll(".settings-pane").forEach((p) => {
      p.classList.toggle("active", p.getAttribute("data-pane") === tabName);
    });
    const content = $("settings-content");
    if (content) content.scrollTop = 0;
    if (tabName === "stats") renderStats();
  }

  function setContainerDisabled(el, disabled) {
    if (!el) return;
    el.classList.toggle("disabled", Boolean(disabled));
    try {
      el.inert = Boolean(disabled);
    } catch (_) {}
  }

  function syncDependentSettingStates() {
    const autostartOn = Boolean($("toggle-autostart-windows")?.checked);
    setContainerDisabled($("row-start-minimized"), !autostartOn);
    if ($("toggle-start-minimized")) $("toggle-start-minimized").disabled = !autostartOn;

    const tgEnabled = Boolean($("toggle-tg-enabled")?.checked);
    setContainerDisabled($("tg-main-fields"), !tgEnabled);
    setContainerDisabled($("tg-remote-block"), !tgEnabled);

    const tgRemote = Boolean($("toggle-tg-remote")?.checked);
    // Avoid compounding opacity when entire remote block is already disabled
    setContainerDisabled($("tg-remote-children"), tgEnabled && !tgRemote);

    const tgWhisperOn = Boolean($("toggle-tg-whisper-enabled")?.checked);
    setContainerDisabled($("tg-whisper-children"), tgEnabled && tgRemote && !tgWhisperOn);

    const autoSaveOn = Boolean($("toggle-auto-save")?.checked);
    setContainerDisabled($("row-auto-format"), !autoSaveOn);
    if ($("select-auto-format")) $("select-auto-format").disabled = !autoSaveOn;

    const diarOn = Boolean($("toggle-diarization")?.checked);
    const spkCount = Number($("select-diarization-speakers")?.value) || 0;
    setContainerDisabled($("row-diar-speakers"), !diarOn);
    if ($("select-diarization-speakers")) $("select-diarization-speakers").disabled = !diarOn;
    const sensDisabled = !diarOn || spkCount > 0;
    if ($("range-diarization-sensitivity")) $("range-diarization-sensitivity").disabled = sensDisabled;
    $("wrap-diarization-sensitivity")?.classList.toggle("disabled", sensDisabled);

    const hotkeyOn = Boolean($("toggle-hotkey")?.checked);
    setContainerDisabled($("hotkey-children"), !hotkeyOn);

    const dictationOn = Boolean($("toggle-dictation-enabled")?.checked);
    setContainerDisabled($("dictation-children"), !dictationOn);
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
          card.dataset.themeId = t.id;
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
            syncActiveThemeCard();
          });
          wrap.appendChild(card);
        }
      }
      grid.appendChild(wrap);
    }
  }

  function syncActiveThemeCard() {
    const activeId = state.settings.theme || "deep-slate";
    document.querySelectorAll(".theme-card[data-theme-id]").forEach((card) => {
      card.classList.toggle("active", card.dataset.themeId === activeId);
    });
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
      btn.dataset.colorId = c.id;
      btn.className = `accent-swatch${activeColor === c.id ? " active" : ""}`;
      btn.style.background = c[shade];
      btn.title = c.id;
      btn.setAttribute("aria-label", `Акцент: ${c.id}`);
      btn.addEventListener("click", async () => {
        await patchSettings({ accent_color: c.id });
        syncAccentPaletteState();
      });
      wrap.appendChild(btn);
    }

    document.querySelectorAll(".shade-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.shade) === shade);
    });
  }

  function syncAccentPaletteState() {
    const shade = [400, 500, 600].includes(Number(state.settings.accent_shade))
      ? Number(state.settings.accent_shade)
      : 500;
    const activeColor = state.settings.accent_color || null;
    document.querySelectorAll(".accent-swatch[data-color-id]").forEach((btn) => {
      const entry = ACCENT_PALETTE.find((c) => c.id === btn.dataset.colorId);
      if (entry) btn.style.background = entry[shade];
      btn.classList.toggle("active", btn.dataset.colorId === activeColor);
    });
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
            <button type="button" class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
          `;
          row.querySelector(".font-item-name").textContent = `${f.family} (${f.filename})`;
          row.querySelector(".font-item-preview").style.fontFamily = `"${f.family}", sans-serif`;
          row.querySelector("button").addEventListener("click", async () => {
            const res = await window.pywebview.api.delete_font(f.filename);
            if (res?.ok) {
              unloadCustomFont(f.id);
              state.fonts = res.fonts || [];
              if (res.settings) state.settings = res.settings;
              renderFontSelectors();
              applyAppearance();
              showToast("Шрифт удалён");
            } else if (res?.error) {
              showToast(res.error, "error");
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
    syncBlenderSelectValue();
  }

  function syncBlenderSelectValue() {
    const sel = $("select-blender-install");
    if (!sel) return;
    const target = String(state.settings.blender_path || "").trim().toLowerCase();
    if (!target) {
      sel.value = "";
      return;
    }
    const matched = state.blenderInstalls.find((i) => String(i.path || "").toLowerCase() === target);
    sel.value = matched ? matched.path : "";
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
    const rules = state.settings.word_replacements || [];
    state.lastReplacementsKey = JSON.stringify(rules);
    list.innerHTML = "";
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
        <button type="button" class="btn btn-ghost btn-sm btn-danger-text">Удалить</button>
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

    let totalCount = 0;
    let micCount = 0;
    let fileCount = 0;
    let totalWords = 0;
    let totalSec = 0;
    let topLang = "-";

    if (state.stats && typeof state.stats === "object") {
      totalCount = Number(state.stats.total_count || 0);
      micCount = Number(state.stats.mic_count || 0);
      fileCount = Number(state.stats.file_count || 0);
      totalWords = Number(state.stats.total_words || 0);
      totalSec = Number(state.stats.total_sec || 0);
      topLang = String(state.stats.top_lang || "-");
    } else {
      const items = state.history || [];
      totalCount = items.length;
      micCount = items.filter((i) => i.source_type === "mic").length;
      fileCount = items.filter((i) => i.source_type === "file").length;
      totalWords = items.reduce((acc, i) => acc + countWords(i.text || ""), 0);
      totalSec = items.reduce((acc, i) => acc + Number(i.duration || 0), 0);
      const langCounts = {};
      for (const i of items) {
        if (i.language) {
          const key = i.language.toUpperCase();
          langCounts[key] = (langCounts[key] || 0) + 1;
        }
      }
      topLang = Object.entries(langCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || "-";
    }

    const totalMin = (totalSec / 60).toFixed(1);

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

  function renderTelegramBotBadge() {
    const badge = $("tg-bot-status-badge");
    if (!badge) return;
    const st = state.tgBotStatus || {};
    const s = state.settings || {};
    const enabled = Boolean(
      s.telegram_enabled && s.telegram_remote_enabled !== false && s.telegram_bot_token && s.telegram_chat_id
    );
    if (!enabled) {
      badge.textContent = "Выключен";
      badge.classList.add("meta-pill-off");
      badge.title = "Включи Telegram, пульт управления и укажи токен + Chat ID";
    } else if (st.connected) {
      badge.textContent = "Пульт онлайн";
      badge.classList.remove("meta-pill-off");
      badge.title = "Бот подключён к Telegram и принимает команды";
    } else if (st.last_error) {
      badge.textContent = "Нет связи";
      badge.classList.add("meta-pill-off");
      badge.title = st.last_error;
    } else if (st.running) {
      badge.textContent = "Подключение...";
      badge.classList.add("meta-pill-off");
      badge.title = "Подключение к Telegram API";
    } else {
      badge.textContent = "Выключен";
      badge.classList.add("meta-pill-off");
      badge.title = "";
    }
    renderMiniAppBadge();
  }

  function renderMiniAppBadge() {
    const badge = $("tg-miniapp-status-badge");
    const desc = $("tg-miniapp-status-desc");
    if (!badge) return;
    const ms = state.miniappStatus || {};
    const status = ms.status || "stopped";
    if (status === "online") {
      badge.textContent = "Онлайн";
      badge.classList.remove("meta-pill-off");
      badge.title = ms.url || "";
      if (desc) desc.textContent = "Кнопка «Пульт» в меню чата активна (доступ защищён подписью Telegram)";
    } else if (status === "downloading" || status === "starting") {
      badge.textContent = status === "downloading" ? "Скачивание..." : "Подключение...";
      badge.classList.add("meta-pill-off");
      badge.title = ms.message || "";
      if (desc && ms.message) desc.textContent = ms.message;
    } else if (status === "error") {
      badge.textContent = "Ошибка";
      badge.classList.add("meta-pill-off");
      badge.title = ms.error || ms.message || "";
      if (desc) desc.textContent = ms.error || "Не удалось поднять туннель Cloudflare";
    } else {
      badge.textContent = "Выключен";
      badge.classList.add("meta-pill-off");
      badge.title = "";
      if (desc) desc.textContent = "Добавляет кнопку «Пульт» в меню чата с мобильным интерфейсом (через бесплатный HTTPS-туннель Cloudflare)";
    }
  }

  function setInputValueIfIdle(id, value) {
    const el = $(id);
    if (!el) return;
    if (document.activeElement !== el) {
      el.value = value;
    }
  }

  function syncSettingsValues() {
    const s = state.settings;

    syncActiveThemeCard();
    syncAccentPaletteState();

    if ($("select-ui-font")) $("select-ui-font").value = s.ui_font || "system";
    if ($("select-transcript-font")) $("select-transcript-font").value = s.transcript_font || "system";
    syncBlenderSelectValue();
    if ($("select-mic")) $("select-mic").value = s.mic_device != null ? String(s.mic_device) : "";
    if ($("select-model")) {
      $("select-model").value = s.model || "large-v3-turbo";
      updateModelDesc();
    }

    const replKey = JSON.stringify(s.word_replacements || []);
    if (replKey !== state.lastReplacementsKey) {
      renderReplacements();
    } else if ($("toggle-replacements")) {
      $("toggle-replacements").checked = s.replacements_enabled !== false;
    }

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

    // System & Tray
    if ($("toggle-autostart-windows")) {
      $("toggle-autostart-windows").checked = Boolean(s.autostart_windows);
    }
    if ($("toggle-start-minimized")) {
      $("toggle-start-minimized").checked = s.start_minimized_to_tray !== false;
    }
    if ($("toggle-close-to-tray")) {
      $("toggle-close-to-tray").checked = Boolean(s.close_to_tray);
    }

    // Blender & Telegram
    setInputValueIfIdle("input-blender-path", s.blender_path || "");
    $("input-output-base-dir").value = s.output_base_dir || "";
    $("toggle-auto-subfolder").checked = s.auto_subfolder_per_scene !== false;
    $("select-after-finish").value = s.after_finish || "sound";

    $("toggle-tg-enabled").checked = Boolean(s.telegram_enabled);
    setInputValueIfIdle("input-tg-token", s.telegram_bot_token || "");
    setInputValueIfIdle("input-tg-chat-id", s.telegram_chat_id || "");
    $("toggle-tg-each-scene").checked = Boolean(s.telegram_notify_each_scene);
    $("toggle-tg-on-error").checked = s.telegram_notify_on_error !== false;
    if ($("toggle-tg-remote")) {
      $("toggle-tg-remote").checked = s.telegram_remote_enabled !== false;
    }
    if ($("toggle-tg-miniapp")) {
      $("toggle-tg-miniapp").checked = s.telegram_miniapp_enabled !== false;
    }
    if ($("toggle-tg-startup")) {
      $("toggle-tg-startup").checked = Boolean(s.telegram_notify_on_startup);
    }
    if ($("toggle-tg-preview-scene")) {
      $("toggle-tg-preview-scene").checked = Boolean(s.telegram_send_preview_on_scene);
    }
    if ($("input-tg-projects-dir")) {
      $("input-tg-projects-dir").value = s.telegram_projects_dir || "";
    }
    setInputValueIfIdle("input-cf-tunnel-token", s.cloudflare_tunnel_token || "");
    setInputValueIfIdle("input-cf-tunnel-url", s.cloudflare_tunnel_url || "");
    if ($("toggle-tg-whisper-enabled")) {
      $("toggle-tg-whisper-enabled").checked = s.tg_whisper_enabled !== false;
    }
    if ($("toggle-tg-whisper-diarize")) {
      $("toggle-tg-whisper-diarize").checked = Boolean(s.tg_whisper_diarize);
    }
    if ($("toggle-tg-whisper-save-history")) {
      $("toggle-tg-whisper-save-history").checked = s.tg_whisper_save_history !== false;
    }
    if ($("select-tg-whisper-reply-mode")) {
      $("select-tg-whisper-reply-mode").value = s.tg_whisper_reply_mode || "text";
    }
    if ($("select-tg-whisper-during-render")) {
      $("select-tg-whisper-during-render").value = s.tg_whisper_during_render || "cpu";
    }
    renderTelegramBotBadge();

    // Voice Transcriber Storage & Engine
    $("input-save-dir").value = s.save_dir || "";
    $("toggle-auto-save").checked = Boolean(s.auto_save);
    $("toggle-save-timestamps").checked = Boolean(s.save_timestamps);
    $("select-auto-format").value = s.auto_save_format || "txt";

    $("select-language").value = s.language || "auto";
    $("select-device").value = s.device || "auto";
    const beamVal = [2, 5, 8].includes(Number(s.beam_size)) ? String(Number(s.beam_size)) : "5";
    $("select-beam-size").value = beamVal;
    setInputValueIfIdle("input-initial-prompt", s.initial_prompt || "");
    $("toggle-realtime").checked = s.realtime_enabled !== false;
    $("toggle-vad").checked = Boolean(s.vad_filter);

    const diarOn = s.diarization_enabled !== false;
    const diarSpk = Number(s.diarization_speakers ?? 0) || 0;
    const diarSens = Math.min(100, Math.max(0, Number(s.diarization_sensitivity ?? 50)));
    $("toggle-diarization").checked = diarOn;
    $("select-diarization-speakers").value = String(diarSpk);
    $("range-diarization-sensitivity").value = String(diarSens);
    $("val-diarization-sensitivity").textContent = `${diarSens}%`;

    $("toggle-hotkey").checked = Boolean(s.hotkey_enabled);
    setInputValueIfIdle("input-hotkey", s.hotkey_combo || "ctrl+alt+r");
    $("toggle-hotkey-copy").checked = Boolean(s.hotkey_auto_copy);

    if ($("toggle-dictation-enabled")) {
      $("toggle-dictation-enabled").checked = Boolean(s.dictation_enabled);
    }
    setInputValueIfIdle("input-dictation-hotkey", s.dictation_hotkey || "ctrl+alt+space");
    if ($("select-dictation-hud")) {
      $("select-dictation-hud").value = s.dictation_hud_position || "bottom";
    }
    if ($("toggle-dictation-sound")) {
      $("toggle-dictation-sound").checked = s.dictation_sound_feedback !== false;
    }
    if ($("toggle-dictation-restore-clip")) {
      $("toggle-dictation-restore-clip").checked = s.dictation_restore_clipboard !== false;
    }
    if ($("toggle-dictation-trailing-space")) {
      $("toggle-dictation-trailing-space").checked = Boolean(s.dictation_trailing_space);
    }
    if ($("toggle-dictation-save-history")) {
      $("toggle-dictation-save-history").checked = Boolean(s.dictation_save_to_history);
    }

    syncDependentSettingStates();
  }

  function populateSettingsUI(rebuildLists = true) {
    if (rebuildLists) {
      renderThemesGrid();
      renderAccentPalette();
      renderFontSelectors();
      renderBlenderInstallations();
      renderDevicesSelect();
      renderModelsSelect();
      renderReplacements();
      renderStats();
    }
    syncSettingsValues();
  }

  function bindSettingsEvents() {
    if (state.settingsEventsBound) return;
    state.settingsEventsBound = true;

    document.querySelectorAll(".settings-tab").forEach((tab) => {
      tab.addEventListener("click", () => focusSettingsTab(tab.dataset.tab));
    });

    $("btn-close-settings")?.addEventListener("click", () => {
      window.pywebview?.api?.close_settings_window();
    });

    window.addEventListener("hashchange", () => {
      if (window.location.hash.startsWith("#settings:")) {
        focusSettingsTab(window.location.hash.split(":")[1]);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && isSettingsWindow) {
        window.pywebview?.api?.close_settings_window();
      }
    });

    // Appearance & Themes
    $("btn-import-theme").addEventListener("click", async () => {
      const res = await window.pywebview.api.import_theme();
      if (res?.ok && res.added?.length) showToast(`Добавлено тем: ${res.added.length}`, "success");
      else if (res && !res.cancelled && res.error) showToast(res.error, "error");
    });
    $("btn-reload-themes").addEventListener("click", async () => {
      if (typeof window.pywebview.api.reload_themes === "function") {
        const res = await window.pywebview.api.reload_themes();
        state.themes = Array.isArray(res) ? res : (res?.themes || (await window.pywebview.api.get_themes()));
      } else {
        state.themes = await window.pywebview.api.get_themes();
      }
      renderThemesGrid();
      applyAppearance();
      showToast("Список тем обновлён");
    });
    $("btn-open-themes-dir").addEventListener("click", () => window.pywebview.api.open_folder("themes"));

    $("btn-reset-accent").addEventListener("click", async () => {
      await patchSettings({ accent_color: null, accent_shade: 500 });
      syncAccentPaletteState();
      showToast("Акцентный цвет сброшен");
    });
    document.querySelectorAll(".shade-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const shade = Number(btn.dataset.shade);
        const patch = { accent_shade: shade };
        if (!state.settings.accent_color) patch.accent_color = "blue";
        await patchSettings(patch);
        syncAccentPaletteState();
      });
    });

    $("range-ui-scale").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("val-ui-scale").textContent = `${val}%`;
    });
    $("range-ui-scale").addEventListener("change", (e) => {
      const val = Number(e.target.value);
      $("val-ui-scale").textContent = `${val}%`;
      patchSettings({ ui_scale: val });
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
      showToast("Размер окна и панелей сброшен");
    });
    $("btn-reset-all-settings").addEventListener("click", async () => {
      const btn = $("btn-reset-all-settings");
      if (!state.resetConfirmPending) {
        state.resetConfirmPending = true;
        btn.textContent = "Точно сбросить?";
        showToast("Нажми ещё раз в течение 4 сек для сброса всех настроек");
        clearTimeout(state.resetConfirmTimer);
        state.resetConfirmTimer = setTimeout(() => {
          state.resetConfirmPending = false;
          btn.textContent = "Сбросить всё";
        }, 4000);
        return;
      }
      clearTimeout(state.resetConfirmTimer);
      state.resetConfirmPending = false;
      btn.textContent = "Сбросить всё";
      await window.pywebview.api.reset_settings("all");
      showToast("Все настройки сброшены", "success");
    });

    // Fonts
    $("select-ui-font").addEventListener("change", (e) => patchSettings({ ui_font: e.target.value }));
    $("select-transcript-font").addEventListener("change", (e) => patchSettings({ transcript_font: e.target.value }));
    $("btn-upload-font").addEventListener("click", async () => {
      const res = await window.pywebview.api.upload_font();
      if (res?.ok && res.added?.length) showToast(`Загружено шрифтов: ${res.added.length}`, "success");
      else if (res && !res.cancelled && res.error) showToast(res.error, "error");
    });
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
    $("btn-pick-blender").addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_blender_exe();
      if (res?.ok) showToast("Путь к Blender обновлён", "success");
      else if (res && !res.cancelled && res.error) showToast(res.error, "error");
    });
    $("btn-pick-output-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_output_base_dir();
      if (res?.ok) showToast("Папка рендеров обновлена", "success");
      else if (res && !res.cancelled && res.error) showToast(res.error, "error");
    });
    $("btn-reset-output-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.reset_output_base_dir();
      if (res?.ok) showToast("Выбрана папка рендеров по умолчанию");
    });
    $("btn-open-output-dir").addEventListener("click", () => window.pywebview.api.open_folder("output"));
    $("toggle-auto-subfolder").addEventListener("change", (e) => {
      patchSettings({ auto_subfolder_per_scene: e.target.checked });
    });
    $("select-after-finish").addEventListener("change", (e) => {
      patchSettings({ after_finish: e.target.value });
    });

    // System & Tray
    $("toggle-autostart-windows")?.addEventListener("change", async (e) => {
      const wanted = e.target.checked;
      const updated = await patchSettings({ autostart_windows: wanted });
      e.target.checked = Boolean(updated.autostart_windows);
      syncDependentSettingStates();
      if (wanted && updated.autostart_windows) {
        showToast("Автозагрузка с Windows включена", "success");
      } else if (!wanted && !updated.autostart_windows) {
        showToast("Автозагрузка с Windows отключена");
      } else {
        showToast("Не удалось изменить запись автозагрузки", "error");
      }
    });
    $("toggle-start-minimized")?.addEventListener("change", (e) => {
      patchSettings({ start_minimized_to_tray: e.target.checked });
    });
    $("toggle-close-to-tray")?.addEventListener("change", (e) => {
      patchSettings({ close_to_tray: e.target.checked });
    });

    // Telegram
    $("toggle-tg-enabled").addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ telegram_enabled: e.target.checked });
    });
    $("input-tg-token").addEventListener("change", (e) => patchSettings({ telegram_bot_token: e.target.value.trim() }));
    $("input-tg-chat-id").addEventListener("change", (e) => patchSettings({ telegram_chat_id: e.target.value.trim() }));
    $("toggle-tg-each-scene").addEventListener("change", (e) => {
      patchSettings({ telegram_notify_each_scene: e.target.checked });
    });
    $("toggle-tg-on-error").addEventListener("change", (e) => {
      patchSettings({ telegram_notify_on_error: e.target.checked });
    });
    $("toggle-tg-remote")?.addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ telegram_remote_enabled: e.target.checked });
    });
    $("toggle-tg-miniapp")?.addEventListener("change", (e) => {
      patchSettings({ telegram_miniapp_enabled: e.target.checked });
    });
    $("btn-tg-miniapp-restart")?.addEventListener("click", async () => {
      await window.pywebview.api.restart_miniapp_tunnel();
      showToast("Перезапускаю туннель Mini App...");
    });
    $("toggle-tg-startup")?.addEventListener("change", (e) => {
      patchSettings({ telegram_notify_on_startup: e.target.checked });
    });
    $("toggle-tg-preview-scene")?.addEventListener("change", (e) => {
      patchSettings({ telegram_send_preview_on_scene: e.target.checked });
    });
    $("btn-pick-tg-projects-dir")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_telegram_projects_dir();
      if (res?.ok && $("input-tg-projects-dir")) {
        $("input-tg-projects-dir").value = res.path || "";
        showToast("Стартовая папка для Telegram обновлена", "success");
      }
    });
    $("btn-clear-tg-projects-dir")?.addEventListener("click", async () => {
      await window.pywebview.api.clear_telegram_projects_dir();
      if ($("input-tg-projects-dir")) $("input-tg-projects-dir").value = "";
      showToast("Папка сброшена (бот покажет список дисков)");
    });
    $("input-cf-tunnel-token")?.addEventListener("change", (e) => {
      patchSettings({ cloudflare_tunnel_token: e.target.value.trim() });
    });
    $("input-cf-tunnel-url")?.addEventListener("change", (e) => {
      patchSettings({ cloudflare_tunnel_url: e.target.value.trim() });
    });
    $("toggle-tg-whisper-enabled")?.addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ tg_whisper_enabled: e.target.checked });
    });
    $("toggle-tg-whisper-diarize")?.addEventListener("change", (e) => {
      patchSettings({ tg_whisper_diarize: e.target.checked });
    });
    $("toggle-tg-whisper-save-history")?.addEventListener("change", (e) => {
      patchSettings({ tg_whisper_save_history: e.target.checked });
    });
    $("select-tg-whisper-reply-mode")?.addEventListener("change", (e) => {
      patchSettings({ tg_whisper_reply_mode: e.target.value });
    });
    $("select-tg-whisper-during-render")?.addEventListener("change", (e) => {
      patchSettings({ tg_whisper_during_render: e.target.value });
    });
    $("btn-tg-detect").addEventListener("click", async () => {
      const btn = $("btn-tg-detect");
      const token = $("input-tg-token").value.trim();
      btn.disabled = true;
      try {
        const res = await window.pywebview.api.telegram_detect_chat_id(token);
        if (res?.ok) {
          $("input-tg-chat-id").value = res.chat_id;
          showToast(`Chat ID найден: ${res.chat_id}${res.label ? ` (${res.label})` : ""}`, "success");
        } else {
          showToast(res?.error || "Не удалось определить Chat ID", "error");
        }
      } finally {
        btn.disabled = false;
      }
    });
    $("btn-tg-test").addEventListener("click", async () => {
      const btn = $("btn-tg-test");
      const token = $("input-tg-token").value.trim();
      const chatId = $("input-tg-chat-id").value.trim();
      btn.disabled = true;
      try {
        const res = await window.pywebview.api.telegram_send_test(token, chatId);
        if (res?.ok) showToast("Тестовое сообщение отправлено в Telegram", "success");
        else showToast(res?.error || "Ошибка отправки в Telegram", "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("btn-clear-temp-recordings")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.clear_temp_recordings();
      if (res?.ok) {
        showToast(res.removed ? `Удалено временных файлов: ${res.removed}` : "Временных записей нет", "success");
      } else if (res?.error) {
        showToast(res.error, "error");
      }
    });

    // Voice Transcriber Storage
    $("btn-pick-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.pick_save_dir();
      if (res?.ok) {
        $("input-save-dir").value = res.save_dir;
        showToast("Папка сохранения обновлена", "success");
      }
    });
    $("btn-reset-save-dir").addEventListener("click", async () => {
      const res = await window.pywebview.api.reset_save_dir();
      if (res?.ok) {
        $("input-save-dir").value = res.save_dir;
        showToast("Выбрана папка проекта по умолчанию", "success");
      }
    });
    $("btn-open-save-dir").addEventListener("click", () => window.pywebview.api.open_folder("save_dir"));
    $("toggle-auto-save").addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ auto_save: e.target.checked });
    });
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
    $("input-repl-find").addEventListener("keydown", (e) => {
      if (e.key === "Enter") addReplacement();
    });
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
      syncDependentSettingStates();
      patchSettings({ diarization_enabled: e.target.checked });
    });
    $("select-diarization-speakers").addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ diarization_speakers: Number(e.target.value) || 0 });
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
      const matched = val != null ? state.devices.find((d) => Number(d.id) === val) : null;
      patchSettings({ mic_device: val, mic_device_name: matched ? matched.name : "" });
    });

    // Global Hotkey
    $("toggle-hotkey").addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ hotkey_enabled: e.target.checked });
    });
    $("input-hotkey").addEventListener("change", (e) => patchSettings({ hotkey_combo: e.target.value.trim() }));
    $("toggle-hotkey-copy").addEventListener("change", (e) => patchSettings({ hotkey_auto_copy: e.target.checked }));

    // Push-to-Type Dictation (F-01)
    $("toggle-dictation-enabled")?.addEventListener("change", (e) => {
      syncDependentSettingStates();
      patchSettings({ dictation_enabled: e.target.checked });
    });
    $("input-dictation-hotkey")?.addEventListener("change", (e) => {
      patchSettings({ dictation_hotkey: e.target.value.trim() });
    });
    $("select-dictation-hud")?.addEventListener("change", (e) => {
      patchSettings({ dictation_hud_position: e.target.value });
    });
    $("toggle-dictation-sound")?.addEventListener("change", (e) => {
      patchSettings({ dictation_sound_feedback: e.target.checked });
    });
    $("toggle-dictation-restore-clip")?.addEventListener("change", (e) => {
      patchSettings({ dictation_restore_clipboard: e.target.checked });
    });
    $("toggle-dictation-trailing-space")?.addEventListener("change", (e) => {
      patchSettings({ dictation_trailing_space: e.target.checked });
    });
    $("toggle-dictation-save-history")?.addEventListener("change", (e) => {
      patchSettings({ dictation_save_to_history: e.target.checked });
    });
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

    // Ctrl+1..9 quick workspace switching, Ctrl+B sidebar toggle & Ctrl+, settings shortcut
    document.addEventListener("keydown", (e) => {
      if (e.ctrlKey && !e.altKey && !e.shiftKey && e.key >= "1" && e.key <= "9") {
        const tabs = Array.from(document.querySelectorAll(".tool-tab"));
        const idx = Number(e.key) - 1;
        if (tabs[idx]?.dataset?.tool) {
          e.preventDefault();
          switchTool(tabs[idx].dataset.tool, true);
        }
      } else if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.code === "KeyB" || e.key.toLowerCase() === "b")) {
        e.preventDefault();
        setSidebarCollapsed(!state.settings.sidebar_collapsed);
      } else if (e.ctrlKey && !e.altKey && !e.shiftKey && (e.key === "," || e.code === "Comma")) {
        e.preventDefault();
        window.pywebview.api.open_settings_window("");
      }
    });

    bindLayoutResizers();

    $("btn-open-settings").addEventListener("click", () => {
      window.pywebview.api.open_settings_window("");
    });

    // Safe Global Drag & Drop Overlay
    let dragDepth = 0;
    const hideDrag = () => {
      dragDepth = 0;
      $("drag-overlay")?.classList.add("hidden");
    };
    const isFileDrag = (e) => {
      const types = e.dataTransfer?.types;
      return types && Array.from(types).includes("Files");
    };

    window.addEventListener("dragenter", (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      dragDepth += 1;
      $("drag-overlay")?.classList.remove("hidden");
    });
    window.addEventListener("dragover", (e) => {
      if (isFileDrag(e)) e.preventDefault();
    });
    window.addEventListener("dragleave", (e) => {
      if (!isFileDrag(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0 || !e.relatedTarget) hideDrag();
    });
    window.addEventListener("drop", (e) => {
      if (isFileDrag(e)) e.preventDefault();
      hideDrag();
    });
    window.addEventListener("dragend", hideDrag);
    window.addEventListener("blur", hideDrag);
    $("btn-close-drag")?.addEventListener("click", hideDrag);
    $("drag-overlay")?.addEventListener("click", (e) => {
      if (e.target === $("drag-overlay")) hideDrag();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        hideDrag();
        const dd = $("export-dropdown");
        if (dd && !dd.classList.contains("hidden")) {
          dd.classList.add("hidden");
          $("btn-export-menu")?.setAttribute("aria-expanded", "false");
        }
      }
    });
  }

  // ------------------------------------------------------------------
  // Unified Backend Event Router
  // ------------------------------------------------------------------
  window.__onBackendEvent = async (eventName, payload) => {
    if (eventName === "settings_updated") {
      if (payload && payload.settings) {
        state.settings = payload.settings;
        const wantedTheme = state.settings.theme;
        if (wantedTheme && !state.themes.some((t) => t.id === wantedTheme)) {
          state.themes = await window.pywebview.api.get_themes();
          if (isSettingsWindow) renderThemesGrid();
        }
        applyAppearance();
        if (isSettingsWindow) syncSettingsValues();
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
      if (payload?.deleted_id) {
        unloadCustomFont(payload.deleted_id);
      }
      state.fonts = payload?.fonts || [];
      await registerCustomFonts(state.fonts);
      applyAppearance();
      if (isSettingsWindow) renderFontSelectors();
      return;
    }

    if (eventName === "blender_installs_updated") {
      state.blenderInstalls = payload?.blender_installations ?? payload?.installations ?? [];
      if (isSettingsWindow) renderBlenderInstallations();
      else modules.render?.onSettingsUpdated?.();
      return;
    }

    if (eventName === "hotkey_error") {
      if (payload?.error) {
        showToast(payload.error, "error");
      }
      return;
    }

    if (eventName === "settings_focus_tab") {
      if (isSettingsWindow && payload?.tab) {
        focusSettingsTab(payload.tab);
      }
      return;
    }

    if (eventName === "telegram_bot_status") {
      state.tgBotStatus = payload || {};
      if (isSettingsWindow) renderTelegramBotBadge();
      else modules.render?.onSettingsUpdated?.();
      return;
    }

    if (eventName === "miniapp_status") {
      state.miniappStatus = payload || {};
      if (isSettingsWindow) renderMiniAppBadge();
      else modules.render?.onSettingsUpdated?.();
      return;
    }

    if (eventName === "shutdown_state_changed") {
      state.shutdownScheduled = Boolean(payload?.scheduled);
      if (!isSettingsWindow) {
        modules.render?.onBackendEvent?.(eventName, payload);
      }
      return;
    }

    if (eventName === "stats_updated") {
      if (payload && payload.stats) {
        state.stats = payload.stats;
        if (isSettingsWindow) renderStats();
      }
      return;
    }

    if (isSettingsWindow) {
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
    modules.viewer?.onBackendEvent?.(eventName, payload);
    modules.converter?.onBackendEvent?.(eventName, payload);
    modules.upscaler?.onBackendEvent?.(eventName, payload);
  };

  // ------------------------------------------------------------------
  // Bootstrap (always wait for DOM + sibling module scripts)
  // ------------------------------------------------------------------
  async function init() {
    if (state.initialized || state.initializing) return;
    if (!window.pywebview || !window.pywebview.api) return;
    state.initializing = true;
    try {
      const api = window.pywebview.api;
      const initial =
        isSettingsWindow && typeof api.get_settings_initial_state === "function"
          ? await api.get_settings_initial_state()
          : await api.get_initial_state();

      state.settings = initial.settings || {};
      state.projects = initial.projects || [];
      state.history = initial.history || [];
      state.stats = initial.stats || null;
      state.themes = initial.themes || [];
      state.fonts = initial.fonts || [];
      state.blenderInstalls = initial.blender_installations || [];
      state.devices = initial.devices || [];
      state.models = initial.models || [];
      state.hardware = initial.hardware || {};
      state.renderStatus = initial.render_status || {};
      state.shutdownScheduled = Boolean(initial.shutdown_scheduled);
      state.tgBotStatus = initial.telegram_bot_status || {};
      state.miniappStatus = initial.miniapp_status || {};
      state.viewerServer = initial.viewer_server || {};
      state.bgModelStatus = initial.bg_model_status || {};
      state.upscalerModels = initial.upscaler_models || {};

      await registerCustomFonts(state.fonts);
      applyAppearance(true);

      if (isSettingsWindow) {
        document.documentElement.classList.add("no-transitions");
        $("settings-modal").classList.remove("hidden");
        populateSettingsUI(true);
        bindSettingsEvents();
        bindLayoutResizers();
        if (initialSettingsTab) focusSettingsTab(initialSettingsTab);
        void document.documentElement.offsetHeight;
        requestAnimationFrame(() => document.documentElement.classList.remove("no-transitions"));
        state.initialized = true;
        return;
      }

      bindSharedMainEvents();
      modules.render?.init?.();
      modules.transcriber?.init?.();
      modules.viewer?.init?.();
      modules.converter?.init?.();
      modules.upscaler?.init?.();

      const savedTool = VALID_TOOLS.includes(state.settings.active_tool)
        ? state.settings.active_tool
        : "render";
      switchTool(savedTool, false);
      state.initialized = true;
    } catch (err) {
      console.error("MultiTool init error:", err);
      showToast(`Ошибка загрузки интерфейса: ${err?.message || err}`, "error");
    } finally {
      state.initializing = false;
    }
  }

  function scheduleInit() {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => scheduleInit(), { once: true });
      return;
    }
    applyLayoutFromSettings(readCachedLayout());
    if (isSettingsWindow) {
      $("settings-modal")?.classList.remove("hidden");
      if (initialSettingsTab) focusSettingsTab(initialSettingsTab);
    }
    if (window.pywebview && window.pywebview.api) {
      init();
      return;
    }
    let attempts = 0;
    const bootPoll = setInterval(() => {
      attempts += 1;
      if (state.initialized || attempts > 100) {
        clearInterval(bootPoll);
        return;
      }
      if (window.pywebview && window.pywebview.api) {
        clearInterval(bootPoll);
        init();
      }
    }, 150);
  }

  window.MT = {
    $,
    state,
    modules,
    isSettingsWindow,
    escapeHtml,
    hexToRgba,
    formatDuration,
    countWords,
    showToast,
    patchSettings,
    switchTool,
    setToolActivity,
    openInViewerFlipbook,
    openInViewerAB,
    openInConverterSequence,
    openInConverterImages,
    openInTranscriberAudio,
    openInUpscaler,
  };

  window.addEventListener("pywebviewready", () => {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => init(), { once: true });
    } else {
      init();
    }
  });

  scheduleInit();
})();
