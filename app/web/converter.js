(() => {
  const MT = window.MT;
  const $ = MT.$;

  // Unified preset catalog (all original presets + everyday photo/video/audio + 3D/VFX)
  const PRESET_CATALOG = [
    // Photo
    { id: "jpg85", cat: "photo", mode: "images", title: "JPEG для фото (85%)", desc: "Универсальный компактный JPG", cfg: { fmt: "JPEG", quality: 85, resize: "none", nobg: false, suffix: "_jpg" } },
    { id: "webp85", cat: "photo", mode: "images", title: "WebP для веба (85%)", desc: "Малый вес с сохранением чёткости и альфы", cfg: { fmt: "WEBP", quality: 85, resize: "none", nobg: false, suffix: "_web" } },
    { id: "avif80", cat: "photo", mode: "images", title: "AVIF компактный (80%)", desc: "Современное сжатие для веба и архива", cfg: { fmt: "AVIF", quality: 80, resize: "none", nobg: false, suffix: "_avif" } },
    { id: "png_lossless", cat: "photo", mode: "images", title: "PNG без потерь", desc: "Чистый PNG с прозрачностью", cfg: { fmt: "PNG", resize: "none", nobg: false, suffix: "_png" } },
    { id: "nobg", cat: "photo", mode: "images", title: "Удалить фон (PNG альфа)", desc: "Локальная ONNX-модель u2netp", cfg: { fmt: "PNG", resize: "none", nobg: true, suffix: "_nobg" } },
    { id: "ico_icon", cat: "photo", mode: "images", title: "Иконка Windows (ICO)", desc: "Мультиразмерный квадратный ICO (16..256)", cfg: { fmt: "ICO", resize: "none", nobg: false, suffix: "_icon" } },
    { id: "pdf_page", cat: "photo", mode: "images", title: "Фото в PDF", desc: "Сохранить картинку как страницу PDF", cfg: { fmt: "PDF", resize: "none", nobg: false, suffix: "" } },
    { id: "resize_1080", cat: "photo", mode: "images", title: "Уменьшить до 1920px (JPG)", desc: "По ширине 1920px, качество 88%", cfg: { fmt: "JPEG", quality: 88, resize: "width", resizeVal: 1920, nobg: false, suffix: "_1080p" } },
    // 3D / VFX (images + video)
    { id: "tex2k", cat: "vfx", mode: "images", title: "3D-текстура PNG 2048", desc: "Масштаб до 2K, без потерь", cfg: { fmt: "PNG", resize: "preset", resizeVal: 2048, nobg: false, suffix: "_2k" } },
    { id: "exr2png", cat: "vfx", mode: "images", title: "EXR / HDR в 8-bit PNG", desc: "Мягкий Reinhard tone mapping + sRGB", cfg: { fmt: "PNG", tm: "reinhard", resize: "none", nobg: false, suffix: "_srgb" } },
    { id: "tga_tex", cat: "vfx", mode: "images", title: "Текстура TGA (3D / игры)", desc: "Классический TGA с альфой", cfg: { fmt: "TGA", resize: "none", nobg: false, suffix: "_tga" } },
    { id: "dds_tex", cat: "vfx", mode: "images", title: "Текстура DDS (DirectX)", desc: "Игровой формат DDS", cfg: { fmt: "DDS", resize: "none", nobg: false, suffix: "_dds" } },
    { id: "prores_422_hq", cat: "vfx", mode: "video", title: "ProRes 422 HQ (MOV)", desc: "10-bit для After Effects, Premiere, DaVinci", cfg: { vpreset: "prores_422_hq" } },
    { id: "prores_4444", cat: "vfx", mode: "video", title: "ProRes 4444 (альфа)", desc: "MOV 10-bit с каналом прозрачности", cfg: { vpreset: "prores_4444" } },
    { id: "webm_vp9", cat: "vfx", mode: "video", title: "WebM VP9 (альфа)", desc: "Видео для веба с прозрачностью", cfg: { vpreset: "webm_vp9" } },
    // Video
    { id: "mp4_h264", cat: "video", mode: "video", title: "MP4 (H.264) универсальный", desc: "Высокое качество CRF 20 для всего", cfg: { vpreset: "mp4_h264", crf: 20, useTarget: false, height: 0 } },
    { id: "mp4_h265", cat: "video", mode: "video", title: "MP4 (H.265 / HEVC)", desc: "Компактнее H.264 на 30-40%", cfg: { vpreset: "mp4_h265", crf: 22, useTarget: false, height: 0 } },
    { id: "mp4_tg20", cat: "video", mode: "video", title: "MP4 для Telegram (20 МБ)", desc: "H.264 со сжатием под 20 МБ", cfg: { vpreset: "mp4_h264", useTarget: true, targetMb: 20 } },
    { id: "mp4_discord8", cat: "video", mode: "video", title: "MP4 для Discord (8 МБ)", desc: "H.264 со сжатием под 8 МБ", cfg: { vpreset: "mp4_h264", useTarget: true, targetMb: 8 } },
    { id: "mp4_1080p", cat: "video", mode: "video", title: "MP4 Full HD 1080p", desc: "H.264, высота до 1080p", cfg: { vpreset: "mp4_h264", crf: 20, useTarget: false, height: 1080 } },
    { id: "mkv_h265", cat: "video", mode: "video", title: "MKV (H.265)", desc: "Контейнер MKV с HEVC", cfg: { vpreset: "mkv_h265", crf: 20, useTarget: false } },
    { id: "gif_anim", cat: "video", mode: "video", title: "GIF анимация (15 FPS)", desc: "Адаптивная палитра, ширина 480px", cfg: { vpreset: "gif", gifFps: 15, gifWidth: 480 } },
    { id: "webp_anim", cat: "video", mode: "video", title: "Анимированный WebP", desc: "Легче GIF, с поддержкой альфы", cfg: { vpreset: "webp_anim", gifFps: 15, gifWidth: 640 } },
    // Audio
    { id: "aud_mp3_320", cat: "audio", mode: "audio", title: "MP3 320 кбит/с", desc: "Максимальное качество MP3", cfg: { fmt: "mp3", bitrate: 320, rate: 0, ch: 0 } },
    { id: "aud_mp3_192", cat: "audio", mode: "audio", title: "MP3 192 кбит/с", desc: "Стандартный баланс размера и качества", cfg: { fmt: "mp3", bitrate: 192, rate: 0, ch: 0 } },
    { id: "aud_wav_48", cat: "audio", mode: "audio", title: "WAV 48 кГц (монтаж)", desc: "PCM без сжатия для видеоредакторов", cfg: { fmt: "wav", rate: 48000, ch: 0 } },
    { id: "aud_flac", cat: "audio", mode: "audio", title: "FLAC без потерь", desc: "Архивное сжатие lossless", cfg: { fmt: "flac", rate: 0, ch: 0 } },
    { id: "aud_m4a", cat: "audio", mode: "audio", title: "M4A (AAC 192)", desc: "Для iPhone, macOS и веба", cfg: { fmt: "m4a", bitrate: 192, rate: 0, ch: 0 } },
    { id: "aud_opus_voice", cat: "audio", mode: "audio", title: "Opus голос (96 кбит/с)", desc: "Сверхкомпактное аудио для речи", cfg: { fmt: "opus", bitrate: 96, rate: 48000, ch: 1 } },
  ];

  const TO_OPTIONS_BY_CAT = {
    img: [
      { value: "img:PNG", label: "PNG (без потерь, альфа)" },
      { value: "img:JPEG", label: "JPEG / JPG (компактный)" },
      { value: "img:WEBP", label: "WebP (веб + альфа)" },
      { value: "img:AVIF", label: "AVIF (современное сжатие)" },
      { value: "img:TIFF", label: "TIFF (печать / композ)" },
      { value: "img:BMP", label: "BMP" },
      { value: "img:ICO", label: "ICO (иконка)" },
      { value: "img:GIF", label: "GIF" },
      { value: "img:TGA", label: "TGA (текстуры)" },
      { value: "img:DDS", label: "DDS (DirectX)" },
      { value: "img:QOI", label: "QOI (lossless)" },
      { value: "img:PDF", label: "PDF (документ)" },
    ],
    vid: [
      { value: "vid:mp4_h264", label: "MP4 (H.264)" },
      { value: "vid:mp4_h265", label: "MP4 (H.265 / HEVC)" },
      { value: "vid:mp4_av1", label: "MP4 (AV1)" },
      { value: "vid:mkv_h264", label: "MKV (H.264)" },
      { value: "vid:mkv_h265", label: "MKV (H.265)" },
      { value: "vid:mov_h264", label: "MOV (H.264)" },
      { value: "vid:prores_422_hq", label: "MOV ProRes 422 HQ" },
      { value: "vid:prores_4444", label: "MOV ProRes 4444 (альфа)" },
      { value: "vid:webm_vp9", label: "WebM (VP9 альфа)" },
      { value: "vid:webm_av1", label: "WebM (AV1)" },
      { value: "vid:avi_mpeg4", label: "AVI (MPEG-4)" },
      { value: "vid:gif", label: "GIF анимация" },
      { value: "vid:webp_anim", label: "WebP анимация" },
      { value: "vid:audio_mp3", label: "Извлечь MP3" },
      { value: "vid:audio_wav", label: "Извлечь WAV" },
      { value: "vid:audio_flac", label: "Извлечь FLAC" },
      { value: "vid:audio_m4a", label: "Извлечь M4A (AAC)" },
      { value: "vid:audio_ogg", label: "Извлечь OGG" },
      { value: "vid:audio_opus", label: "Извлечь Opus" },
    ],
    aud: [
      { value: "aud:mp3", label: "MP3" },
      { value: "aud:wav", label: "WAV (без сжатия)" },
      { value: "aud:flac", label: "FLAC (lossless)" },
      { value: "aud:m4a", label: "M4A (AAC)" },
      { value: "aud:aac", label: "AAC" },
      { value: "aud:ogg", label: "OGG (Vorbis)" },
      { value: "aud:opus", label: "Opus" },
    ],
  };

  const cState = {
    mode: "images", // images | video | audio
    presetCategory: "all", // all | favorites | photo | video | audio | vfx
    favoritePresets: [],

    // Images
    imageQueue: [],
    selectedImgIdx: -1,
    imgPreviewMode: "orig", // orig | out
    batchRunning: false,
    lastBatchOutDir: "",
    paletteSourcePath: "",
    bgModelStatus: {},

    // Video / Sequences
    videoSource: null,
    videoPreset: "mp4_h264",
    videoRunning: false,
    videoTimerHandle: null,
    videoStartedAt: 0,
    lastVideoResult: null,

    // Audio
    audioQueue: [],
    selectedAudIdx: -1,
    audPreviewMode: "orig", // orig | out
    audioRunning: false,
    lastAudioOutDir: "",
  };

  function updateConverterActivityDot() {
    MT.setToolActivity(
      "converter",
      cState.batchRunning || cState.videoRunning || cState.audioRunning,
      "normal"
    );
  }

  function loadFavoritesFromSettings() {
    const raw = MT.state.settings?.converter_favorite_presets;
    cState.favoritePresets = Array.isArray(raw) ? raw.map(String) : [];
  }

  // ------------------------------------------------------------------
  // Mode Switching & From -> To Bar Sync
  // ------------------------------------------------------------------
  function populateToDropdown(cat, preferredVal = "") {
    const sel = $("select-conv-to");
    if (!sel) return;
    const opts = TO_OPTIONS_BY_CAT[cat] || TO_OPTIONS_BY_CAT.img;
    sel.innerHTML = opts
      .map((o) => `<option value="${MT.escapeHtml(o.value)}">${MT.escapeHtml(o.label)}</option>`)
      .join("");
    if (preferredVal && opts.some((o) => o.value === preferredVal)) {
      sel.value = preferredVal;
    }
  }

  function syncFromToBarFromCurrentMode() {
    const fromSel = $("select-conv-from");
    const addBtn = $("btn-conv-bar-add");
    if (!fromSel) return;

    if (cState.mode === "images") {
      if (!fromSel.value.startsWith("img:")) fromSel.value = "img:any";
      const fmt = $("select-conv-img-format")?.value || "PNG";
      populateToDropdown("img", `img:${fmt}`);
      if (addBtn) addBtn.textContent = "Выбрать фото";
    } else if (cState.mode === "video") {
      if (!fromSel.value.startsWith("vid:")) fromSel.value = "vid:any";
      populateToDropdown("vid", `vid:${cState.videoPreset}`);
      if (addBtn) addBtn.textContent = fromSel.value === "vid:seq" ? "Выбрать папку" : "Выбрать видео";
    } else {
      if (!fromSel.value.startsWith("aud:")) fromSel.value = "aud:any";
      const fmt = $("select-conv-aud-format")?.value || "mp3";
      populateToDropdown("aud", `aud:${fmt}`);
      if (addBtn) addBtn.textContent = "Выбрать аудио";
    }
  }

  function setConverterMode(mode, { skipBarSync = false } = {}) {
    if (mode !== "images" && mode !== "video" && mode !== "audio") return;
    cState.mode = mode;

    const tabs = [
      ["btn-conv-mode-images", "images"],
      ["btn-conv-mode-video", "video"],
      ["btn-conv-mode-audio", "audio"],
    ];
    for (const [id, m] of tabs) {
      const btn = $(id);
      if (btn) {
        btn.classList.toggle("active", mode === m);
        btn.setAttribute("aria-selected", mode === m ? "true" : "false");
      }
    }

    $("converter-images-pane")?.classList.toggle("hidden", mode !== "images");
    $("converter-video-pane")?.classList.toggle("hidden", mode !== "video");
    $("converter-audio-pane")?.classList.toggle("hidden", mode !== "audio");
    $("conv-blender-scenes-section")?.classList.toggle("hidden", mode !== "video");

    // Update sidebar primary/secondary buttons for current mode
    const primLbl = $("btn-conv-side-primary-label");
    const secLbl = $("btn-conv-side-secondary-label");
    if (primLbl && secLbl) {
      if (mode === "images") {
        primLbl.textContent = "Добавить фото";
        secLbl.textContent = "Очистить очередь";
      } else if (mode === "video") {
        primLbl.textContent = "Папка секвенции";
        secLbl.textContent = "Выбрать видеофайл";
      } else {
        primLbl.textContent = "Добавить аудио";
        secLbl.textContent = "Очистить очередь";
      }
    }

    if (mode === "video") {
      refreshBlenderScenes();
    }
    if (!skipBarSync) {
      syncFromToBarFromCurrentMode();
    }
  }

  // ------------------------------------------------------------------
  // Sidebar Presets (Filtering + Favorites Pinning)
  // ------------------------------------------------------------------
  function toggleFavoritePreset(presetId) {
    const idx = cState.favoritePresets.indexOf(presetId);
    if (idx >= 0) {
      cState.favoritePresets.splice(idx, 1);
    } else {
      cState.favoritePresets.unshift(presetId);
    }
    renderPresetsSidebar();
    window.pywebview.api.update_settings({
      converter_favorite_presets: [...cState.favoritePresets],
    });
  }

  function applyPreset(preset) {
    if (!preset) return;
    if (preset.mode === "images") {
      setConverterMode("images");
      const c = preset.cfg || {};
      if (c.fmt && $("select-conv-img-format")) $("select-conv-img-format").value = c.fmt;
      if (c.quality != null && $("range-conv-quality")) {
        $("range-conv-quality").value = String(c.quality);
        $("val-conv-quality").textContent = `${c.quality}%`;
      }
      if (c.resize && $("select-conv-resize-mode")) $("select-conv-resize-mode").value = c.resize;
      if (c.resizeVal != null && $("num-conv-resize-val")) $("num-conv-resize-val").value = String(c.resizeVal);
      if (c.nobg != null && $("toggle-conv-remove-bg")) $("toggle-conv-remove-bg").checked = Boolean(c.nobg);
      if (c.tm && $("select-conv-exr-tm")) $("select-conv-exr-tm").value = c.tm;
      if (c.suffix !== undefined && $("input-conv-suffix")) $("input-conv-suffix").value = c.suffix;
      syncImageOptionVisibility();
      syncFromToBarFromCurrentMode();
    } else if (preset.mode === "video") {
      setConverterMode("video");
      const c = preset.cfg || {};
      if (c.vpreset) {
        cState.videoPreset = c.vpreset;
        if ($("select-conv-vid-preset")) $("select-conv-vid-preset").value = c.vpreset;
      }
      if (c.crf != null && $("select-conv-crf")) $("select-conv-crf").value = String(c.crf);
      if (c.useTarget != null && $("chk-conv-target-mb")) $("chk-conv-target-mb").checked = Boolean(c.useTarget);
      if (c.targetMb != null && $("num-conv-target-mb")) $("num-conv-target-mb").value = String(c.targetMb);
      if (c.height != null && $("select-conv-vid-height")) $("select-conv-vid-height").value = String(c.height);
      if (c.gifFps != null && $("select-conv-gif-fps")) $("select-conv-gif-fps").value = String(c.gifFps);
      if (c.gifWidth != null && $("select-conv-gif-width")) $("select-conv-gif-width").value = String(c.gifWidth);
      syncVideoPresetOptions();
      syncFromToBarFromCurrentMode();
    } else if (preset.mode === "audio") {
      setConverterMode("audio");
      const c = preset.cfg || {};
      if (c.fmt && $("select-conv-aud-format")) $("select-conv-aud-format").value = c.fmt;
      if (c.bitrate != null && $("select-conv-aud-bitrate")) $("select-conv-aud-bitrate").value = String(c.bitrate);
      if (c.rate != null && $("select-conv-aud-rate")) $("select-conv-aud-rate").value = String(c.rate);
      if (c.ch != null && $("select-conv-aud-channels")) $("select-conv-aud-channels").value = String(c.ch);
      syncAudioOptionVisibility();
      syncFromToBarFromCurrentMode();
    }
    MT.showToast(`Пресет «${preset.title}» применён`);
  }

  function renderPresetsSidebar() {
    const list = $("conv-presets-list");
    const countBadge = $("conv-presets-count");
    if (!list) return;

    const favSet = new Set(cState.favoritePresets);
    let items = PRESET_CATALOG.filter((p) => {
      if (cState.presetCategory === "favorites") return favSet.has(p.id);
      if (cState.presetCategory === "all") return true;
      return p.cat === cState.presetCategory;
    });

    // Pin favorites to top
    items = items.slice().sort((a, b) => {
      const af = favSet.has(a.id) ? 0 : 1;
      const bf = favSet.has(b.id) ? 0 : 1;
      return af - bf;
    });

    if (countBadge) countBadge.textContent = String(items.length);

    if (!items.length) {
      list.innerHTML =
        cState.presetCategory === "favorites"
          ? '<div class="history-empty">Нажми на звёздочку у любого пресета, чтобы закрепить его здесь</div>'
          : '<div class="history-empty">Нет пресетов в этой категории</div>';
      return;
    }

    const catLabels = { photo: "Фото", video: "Видео", audio: "Аудио", vfx: "3D" };
    list.innerHTML = "";
    for (const p of items) {
      const isFav = favSet.has(p.id);
      const row = document.createElement("div");
      row.className = `conv-quick-preset${isFav ? " pinned" : ""}`;
      row.setAttribute("role", "button");
      row.tabIndex = 0;
      row.innerHTML = `
        <div class="conv-qp-head">
          <span class="conv-qp-title">${MT.escapeHtml(p.title)}</span>
          <div class="conv-qp-right">
            <span class="conv-qp-tag">${catLabels[p.cat] || ""}</span>
            <button type="button" class="conv-preset-pin${isFav ? " active" : ""}" title="${isFav ? "Убрать из избранного" : "Закрепить в избранном"}" aria-label="${isFav ? "Убрать из избранного" : "Закрепить"}">
              <svg class="icon icon-sm" viewBox="0 0 24 24" fill="${isFav ? "currentColor" : "none"}" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
                <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
              </svg>
            </button>
          </div>
        </div>
        <span class="conv-qp-desc">${MT.escapeHtml(p.desc)}</span>
      `;
      row.addEventListener("click", (e) => {
        if (e.target.closest(".conv-preset-pin")) return;
        applyPreset(p);
      });
      row.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          applyPreset(p);
        }
      });
      row.querySelector(".conv-preset-pin").addEventListener("click", (e) => {
        e.stopPropagation();
        toggleFavoritePreset(p.id);
      });
      list.appendChild(row);
    }
  }

  // ------------------------------------------------------------------
  // BG Model Status (ONNX u2netp)
  // ------------------------------------------------------------------
  function renderBgModelStatus(st) {
    if (st) cState.bgModelStatus = st;
    const s = cState.bgModelStatus || {};
    const badge = $("conv-bg-model-badge");
    const dlBtn = $("btn-conv-download-model");
    const cancelBtn = $("btn-conv-cancel-model");
    const desc = $("conv-model-progress-text");

    if (!badge) return;
    if (s.downloading) {
      badge.textContent = "Скачивание...";
      badge.classList.add("meta-pill-off");
      dlBtn?.classList.add("hidden");
      cancelBtn?.classList.remove("hidden");
    } else if (s.installed) {
      badge.textContent = `u2netp готова (${s.size_label || "4.7 МБ"})`;
      badge.classList.remove("meta-pill-off");
      dlBtn?.classList.add("hidden");
      cancelBtn?.classList.add("hidden");
      if (desc) desc.textContent = "Модель установлена локально в data/models/u2netp.onnx";
    } else {
      badge.textContent = "Модель u2netp не скачана";
      badge.classList.add("meta-pill-off");
      dlBtn?.classList.remove("hidden");
      cancelBtn?.classList.add("hidden");
      if (desc) desc.textContent = "Скачивается один раз (~4.7 МБ) при первом запуске или кнопкой выше";
    }
  }

  // ------------------------------------------------------------------
  // Images Queue, Options & Live Preview
  // ------------------------------------------------------------------
  function updateImageSummaryPill() {
    const pill = $("conv-img-summary-pill");
    if (!pill) return;
    const fmt = $("select-conv-img-format")?.value || "PNG";
    const parts = [fmt];
    if (fmt === "JPEG" || fmt === "WEBP" || fmt === "AVIF") {
      parts.push(`${$("range-conv-quality")?.value || 90}%`);
    }
    const rMode = $("select-conv-resize-mode")?.value || "none";
    const rVal = $("num-conv-resize-val")?.value || "";
    if (rMode === "width") parts.push(`ширина ${rVal}px`);
    else if (rMode === "height") parts.push(`высота ${rVal}px`);
    else if (rMode === "percent") parts.push(`${rVal}%`);
    else if (rMode === "preset") parts.push(`до ${rVal}px`);
    if ($("toggle-conv-remove-bg")?.checked) parts.push("без фона");
    pill.textContent = parts.join(" · ");
  }

  function syncImageOptionVisibility() {
    const fmt = $("select-conv-img-format")?.value || "PNG";
    const showQuality = fmt === "JPEG" || fmt === "WEBP" || fmt === "AVIF";
    $("conv-quality-wrap")?.classList.toggle("hidden", !showQuality);

    const rMode = $("select-conv-resize-mode")?.value || "none";
    $("conv-resize-value-wrap")?.classList.toggle("hidden", rMode === "none");
    $("conv-texture-chips")?.classList.toggle("hidden", rMode !== "preset");

    const lbl = $("lbl-conv-resize-val");
    const inp = $("num-conv-resize-val");
    if (lbl && inp) {
      if (rMode === "width") {
        lbl.textContent = "Ширина (px)";
        if (Number(inp.value) <= 100) inp.value = "1920";
      } else if (rMode === "height") {
        lbl.textContent = "Высота (px)";
        if (Number(inp.value) <= 100) inp.value = "1080";
      } else if (rMode === "percent") {
        lbl.textContent = "Масштаб (%)";
        if (Number(inp.value) > 400) inp.value = "50";
      } else if (rMode === "preset") {
        lbl.textContent = "Макс. сторона (px)";
        if (![512, 1024, 2048, 4096].includes(Number(inp.value))) inp.value = "2048";
      }
    }

    const outMode = $("select-conv-out-mode")?.value || "same_dir";
    $("input-conv-suffix")?.classList.toggle("hidden", outMode !== "same_dir");
    $("conv-custom-dir-wrap")?.classList.toggle("hidden", outMode !== "custom_dir");

    const removeBg = Boolean($("toggle-conv-remove-bg")?.checked);
    if (removeBg && (fmt === "JPEG" || fmt === "BMP" || fmt === "PDF")) {
      $("select-conv-img-format").value = "PNG";
      $("conv-quality-wrap")?.classList.add("hidden");
    }
    updateImageSummaryPill();
  }

  function renderSelectedImagePreview() {
    const imgEl = $("conv-img-preview-el");
    const emptyEl = $("conv-img-preview-empty");
    const nameEl = $("conv-img-preview-name");
    const metaEl = $("conv-img-preview-meta");
    const swWrap = $("conv-img-prev-switch");
    const upBtn = $("btn-conv-prev-upscale");
    const palBtn = $("btn-conv-prev-palette");
    const cmpBtn = $("btn-conv-prev-compare");
    if (!imgEl || !emptyEl) return;

    const item = cState.imageQueue[cState.selectedImgIdx];
    if (!item) {
      imgEl.classList.add("hidden");
      imgEl.removeAttribute("src");
      emptyEl.classList.remove("hidden");
      if (nameEl) nameEl.textContent = "Файл не выбран";
      if (metaEl) metaEl.textContent = "";
      swWrap?.classList.add("hidden");
      upBtn?.classList.add("hidden");
      palBtn?.classList.add("hidden");
      cmpBtn?.classList.add("hidden");
      return;
    }

    const hasOutPreview = Boolean(item.out_preview_url && item.status === "done");
    if (!hasOutPreview) cState.imgPreviewMode = "orig";

    const url = cState.imgPreviewMode === "out" && hasOutPreview ? item.out_preview_url : item.preview_url;
    if (url) {
      imgEl.src = url;
      imgEl.classList.remove("hidden");
      emptyEl.classList.add("hidden");
    } else {
      imgEl.classList.add("hidden");
      emptyEl.classList.remove("hidden");
    }

    if (nameEl) nameEl.textContent = item.name;
    swWrap?.classList.toggle("hidden", !hasOutPreview);
    $("btn-conv-prev-orig")?.classList.toggle("active", cState.imgPreviewMode === "orig");
    $("btn-conv-prev-out")?.classList.toggle("active", cState.imgPreviewMode === "out");
    upBtn?.classList.remove("hidden");
    palBtn?.classList.remove("hidden");
    cmpBtn?.classList.toggle("hidden", !hasOutPreview);

    if (metaEl) {
      const parts = [
        `${item.width}x${item.height}`,
        item.format,
        item.size_label,
        item.has_alpha ? "Alpha" : "",
      ].filter(Boolean);
      if (item.status === "done" && item.out_size_label) {
        parts.push(`-> ${item.out_size_label}`);
      }
      metaEl.textContent = parts.join(" · ");
    }
  }

  function renderImageQueue() {
    const list = $("conv-images-list");
    const badge = $("conv-img-count-badge");
    if (!list || !badge) return;
    badge.textContent = String(cState.imageQueue.length);
    const clearImgMain = $("btn-conv-clear-images-main");
    if (clearImgMain) clearImgMain.disabled = cState.batchRunning || cState.imageQueue.length === 0;

    if (cState.selectedImgIdx >= cState.imageQueue.length) {
      cState.selectedImgIdx = cState.imageQueue.length - 1;
    }

    if (!cState.imageQueue.length) {
      cState.selectedImgIdx = -1;
      list.innerHTML = `
        <div class="conv-empty-drop">
          Перетащи изображения (PNG, JPG, WebP, AVIF, GIF, TIFF, BMP, ICO, TGA, DDS, PSD, EXR, HDR) сюда или нажми «Добавить файлы»
        </div>
      `;
      renderSelectedImagePreview();
      return;
    }

    if (cState.selectedImgIdx < 0) cState.selectedImgIdx = 0;

    list.innerHTML = "";
    cState.imageQueue.forEach((item, idx) => {
      const row = document.createElement("div");
      const isSelected = idx === cState.selectedImgIdx;
      row.className = `conv-file-row${item.status ? ` ${item.status}` : ""}${isSelected ? " selected" : ""}`;

      let statusText = "Ожидание";
      if (item.status === "processing") statusText = "Обработка...";
      else if (item.status === "done") statusText = `Готово (${item.out_size_label || ""})`;
      else if (item.status === "error") statusText = item.error || "Ошибка";

      row.innerHTML = `
        <div class="conv-file-main">
          <span class="conv-file-name"></span>
          <span class="conv-file-meta">${item.width}x${item.height} · ${MT.escapeHtml(item.format)} · ${MT.escapeHtml(item.size_label)}${item.has_alpha ? " · Alpha" : ""}</span>
        </div>
        <div class="conv-file-right">
          <span class="conv-file-status ${item.status || ""}"></span>
          <button type="button" class="btn-icon btn-icon-xs btn-file-remove" title="Убрать из очереди" ${cState.batchRunning ? "disabled" : ""}>
            <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
      `;
      row.querySelector(".conv-file-name").textContent = item.name;
      const statusSpan = row.querySelector(".conv-file-status");
      statusSpan.textContent = statusText;
      statusSpan.title = statusText;
      row.title = item.path;

      row.addEventListener("click", (e) => {
        if (e.target.closest(".btn-file-remove")) return;
        cState.selectedImgIdx = idx;
        cState.imgPreviewMode = item.status === "done" && item.out_preview_url ? "out" : "orig";
        Array.from(list.children).forEach((el, i) => el.classList.toggle("selected", i === idx));
        renderSelectedImagePreview();
      });
      row.querySelector(".btn-file-remove").addEventListener("click", (e) => {
        e.stopPropagation();
        if (cState.batchRunning) return;
        cState.imageQueue.splice(idx, 1);
        if (cState.selectedImgIdx >= cState.imageQueue.length) {
          cState.selectedImgIdx = cState.imageQueue.length - 1;
        }
        renderImageQueue();
      });
      list.appendChild(row);
    });

    renderSelectedImagePreview();
  }

  function appendImagesToQueue(items) {
    if (!Array.isArray(items) || !items.length) return;
    const existing = new Set(cState.imageQueue.map((i) => i.path.toLowerCase()));
    let added = 0;
    for (const item of items) {
      if (!item?.path) continue;
      if (existing.has(item.path.toLowerCase())) continue;
      existing.add(item.path.toLowerCase());
      cState.imageQueue.push({
        ...item,
        status: "",
        out_path: "",
        out_preview_url: "",
        out_size_label: "",
        error: "",
      });
      added += 1;
    }
    if (added > 0 && cState.selectedImgIdx < 0) cState.selectedImgIdx = 0;
    renderImageQueue();
    if (added > 0) {
      MT.showToast(`Добавлено изображений: ${added}`);
      if (!cState.paletteSourcePath && cState.imageQueue.length) {
        loadPaletteForImage(cState.imageQueue[0].path, cState.imageQueue[0].name);
      }
    }
  }

  async function loadPaletteForImage(imagePath, displayName = "") {
    if (!imagePath) return;
    cState.paletteSourcePath = imagePath;
    const count = Number($("select-palette-count")?.value) || 6;
    const wrap = $("conv-palette-swatches");
    const label = $("conv-palette-file-label");
    if (label) label.textContent = displayName || imagePath;
    if (wrap) wrap.innerHTML = '<div class="conv-empty-drop">Извлекаю цвета...</div>';

    const res = await window.pywebview.api.converter_extract_palette(imagePath, count);
    if (!res?.ok) {
      if (wrap) wrap.innerHTML = `<div class="conv-empty-drop">${MT.escapeHtml(res?.error || "Ошибка анализа")}</div>`;
      return;
    }
    renderPaletteSwatches(res.colors || []);
  }

  function renderPaletteSwatches(colors) {
    const wrap = $("conv-palette-swatches");
    if (!wrap) return;
    if (!colors.length) {
      wrap.innerHTML = '<div class="conv-empty-drop">Не удалось выделить палитру</div>';
      return;
    }
    wrap.innerHTML = "";
    for (const c of colors) {
      const card = document.createElement("div");
      card.className = "palette-swatch";
      card.innerHTML = `
        <div class="palette-color-block" style="background: ${MT.escapeHtml(c.hex)}" title="Кликни, чтобы скопировать HEX"></div>
        <div class="palette-codes">
          <button type="button" class="palette-code-btn palette-hex" title="Скопировать HEX">${MT.escapeHtml(c.hex)}</button>
          <button type="button" class="palette-code-btn palette-rgb" title="Скопировать RGB">${MT.escapeHtml(c.rgb_str)}</button>
          <span class="palette-pct">${c.percent}%</span>
        </div>
      `;
      const copyVal = async (val) => {
        try {
          await navigator.clipboard.writeText(val);
        } catch (_) {
          await window.pywebview.api.copy_to_clipboard(val);
        }
        MT.showToast(`Скопировано: ${val}`, "success");
      };
      card.querySelector(".palette-color-block").addEventListener("click", () => copyVal(c.hex));
      card.querySelector(".palette-hex").addEventListener("click", () => copyVal(c.hex));
      card.querySelector(".palette-rgb").addEventListener("click", () => copyVal(c.rgb_str));
      wrap.appendChild(card);
    }
  }

  function updateBatchDockUI() {
    const startBtn = $("btn-conv-img-start");
    const cancelBtn = $("btn-conv-img-cancel");
    const statusEl = $("conv-img-status-text");
    if (startBtn) startBtn.disabled = cState.batchRunning;
    cancelBtn?.classList.toggle("hidden", !cState.batchRunning);
    statusEl?.classList.toggle("shimmer-active", cState.batchRunning);
    $("btn-conv-img-open-dir")?.classList.toggle("hidden", cState.batchRunning || !cState.lastBatchOutDir);
    const clearImgMain = $("btn-conv-clear-images-main");
    if (clearImgMain) clearImgMain.disabled = cState.batchRunning || cState.imageQueue.length === 0;
    updateConverterActivityDot();
  }

  async function startImageBatch() {
    if (cState.batchRunning) return;
    if (!cState.imageQueue.length) {
      MT.showToast("Добавь хотя бы одно изображение в очередь", "error");
      return;
    }

    const outMode = $("select-conv-out-mode").value;
    const customDir = $("input-conv-out-dir").value.trim();
    if (outMode === "custom_dir" && !customDir) {
      MT.showToast("Выбери папку вывода", "error");
      return;
    }

    cState.imageQueue.forEach((item) => {
      item.status = "";
      item.error = "";
      item.out_path = "";
      item.out_preview_url = "";
    });
    renderImageQueue();

    const options = {
      output_format: $("select-conv-img-format").value,
      quality: Number($("range-conv-quality").value) || 90,
      resize_mode: $("select-conv-resize-mode").value,
      resize_value: Number($("num-conv-resize-val").value) || 0,
      remove_bg: $("toggle-conv-remove-bg").checked,
      tone_map: $("select-conv-exr-tm").value,
      output_mode: outMode,
      suffix: $("input-conv-suffix").value,
      output_dir: customDir,
    };

    const files = cState.imageQueue.map((i) => i.path);
    cState.batchRunning = true;
    $("conv-img-progress-fill").style.width = "0%";
    $("conv-img-status-text").textContent = "Запуск пакетной обработки...";
    $("conv-img-counter").textContent = `0 / ${files.length}`;
    updateBatchDockUI();

    try {
      const res = await window.pywebview.api.converter_start_image_batch(files, options);
      if (!res?.ok) {
        cState.batchRunning = false;
        $("conv-img-status-text").textContent = "Готов к конвертации";
        updateBatchDockUI();
        MT.showToast(res?.error || "Не удалось запустить конвертацию", "error");
        return;
      }
    } catch (err) {
      cState.batchRunning = false;
      $("conv-img-status-text").textContent = "Готов к конвертации";
      updateBatchDockUI();
      MT.showToast(`Ошибка запуска конвертации: ${err?.message || err}`, "error");
    }
  }

  // ------------------------------------------------------------------
  // Video & Sequences + Live Preview
  // ------------------------------------------------------------------
  function refreshBlenderScenes() {
    const list = $("conv-blender-scenes-list");
    const cnt = $("conv-blender-scenes-count");
    if (!list) return;
    const proj = MT.modules.render?.getActiveProject?.();
    const scenes = proj?.scenes || [];
    if (cnt) cnt.textContent = String(scenes.length);
    if (!scenes.length) {
      list.innerHTML = '<div class="history-empty">Сцены из активного .blend проекта появятся здесь</div>';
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
          setConverterMode("video");
          loadVideoSource(sc.output_dir);
        }
      });
      list.appendChild(row);
    }
  }

  function syncVideoPresetOptions() {
    const p = cState.videoPreset;
    if ($("select-conv-vid-preset") && $("select-conv-vid-preset").value !== p) {
      $("select-conv-vid-preset").value = p;
    }

    const isAudio = p.startsWith("audio_");
    const isLosslessAudio = p === "audio_wav" || p === "audio_flac";
    const isCrfCodec = ["mp4_h264", "mp4_h265", "mp4_av1", "mkv_h264", "mkv_h265", "mov_h264", "webm_vp9", "webm_av1", "avi_mpeg4"].includes(p);
    const isAnim = p === "gif" || p === "webp_anim";
    const isSeq = cState.videoSource?.source_type === "sequence";
    const isExrSeq = isSeq && ["EXR", "HDR"].includes(String(cState.videoSource?.format || "").toUpperCase());

    $("conv-opt-fps")?.classList.toggle("hidden", isAudio || !isSeq);
    $("conv-opt-resolution")?.classList.toggle("hidden", isAudio || isAnim);
    $("conv-opt-h264")?.classList.toggle("hidden", !isCrfCodec);
    $("conv-opt-gif")?.classList.toggle("hidden", !isAnim);
    $("conv-opt-vid-audio-br")?.classList.toggle("hidden", !isAudio || isLosslessAudio);
    $("conv-opt-vid-exr")?.classList.toggle("hidden", isAudio || !isExrSeq);

    const useTarget = Boolean($("chk-conv-target-mb")?.checked);
    $("conv-target-mb-wrap")?.classList.toggle("hidden", !isCrfCodec || !useTarget);
    if ($("select-conv-crf")) {
      $("select-conv-crf").disabled = useTarget;
    }
  }

  function renderVideoPreview() {
    const player = $("conv-vid-preview-player");
    const poster = $("conv-vid-preview-poster");
    const empty = $("conv-vid-preview-empty");
    const lbl = $("conv-vid-preview-label");
    const scrubBar = $("conv-seq-scrubber-bar");
    const scrubRange = $("range-conv-seq-scrub");
    const scrubLbl = $("conv-seq-scrub-label");
    const fbBtn = $("btn-conv-vid-flipbook");
    if (!player || !poster || !empty) return;

    const src = cState.videoSource;
    player.onerror = null;
    player.pause();
    player.removeAttribute("src");
    player.load();
    player.classList.add("hidden");
    poster.classList.add("hidden");
    scrubBar?.classList.add("hidden");
    fbBtn?.classList.add("hidden");

    if (!src) {
      empty.classList.remove("hidden");
      if (lbl) lbl.textContent = "Источник не выбран";
      return;
    }

    if (lbl) lbl.textContent = src.name || "";

    if (src.source_type === "sequence") {
      const frames = Array.isArray(src.preview_frames) ? src.preview_frames : [];
      fbBtn?.classList.remove("hidden");
      if (frames.length) {
        empty.classList.add("hidden");
        poster.src = frames[0].url;
        poster.classList.remove("hidden");
        if (frames.length > 1 && scrubBar && scrubRange && scrubLbl) {
          scrubRange.min = "0";
          scrubRange.max = String(frames.length - 1);
          scrubRange.value = "0";
          scrubLbl.textContent = `Кадр ${frames[0].frame}`;
          scrubBar.classList.remove("hidden");
        }
      } else {
        empty.classList.remove("hidden");
      }
      return;
    }

    // Video file preview: native <video> via /media with automatic fallback to PyAV /video_frame poster
    if (src.media_url) {
      empty.classList.add("hidden");
      if (src.poster_url) player.poster = src.poster_url;
      player.onerror = () => {
        player.classList.add("hidden");
        if (src.poster_url) {
          poster.src = src.poster_url;
          poster.classList.remove("hidden");
        } else {
          empty.textContent = "Кодек видео не поддерживается встроенным плеером, но конвертация сработает";
          empty.classList.remove("hidden");
        }
      };
      player.src = src.media_url;
      player.classList.remove("hidden");
    } else if (src.poster_url) {
      empty.classList.add("hidden");
      poster.src = src.poster_url;
      poster.classList.remove("hidden");
    } else {
      empty.classList.remove("hidden");
    }
  }

  function renderVideoSourceCard() {
    const box = $("conv-video-source-box");
    if (!box) return;
    const src = cState.videoSource;
    const clearVidBtn = $("btn-conv-clear-video");
    if (clearVidBtn) {
      clearVidBtn.classList.toggle("hidden", !src);
      clearVidBtn.disabled = cState.videoRunning;
    }
    if (!src) {
      box.innerHTML = `
        <div class="conv-empty-drop">
          Выбери папку с рендером (PNG/JPG/EXR), видеофайл (MP4, MOV, MKV, AVI, WebM, FLV, WMV, TS) или кликни по сцене из Blender слева
        </div>
      `;
      renderVideoPreview();
      return;
    }

    const typeLabel = src.source_type === "sequence" ? "Секвенция кадров" : "Видеофайл";
    const tags = [
      src.width && src.height ? `${src.width}x${src.height}` : "",
      src.format || "",
      src.source_type === "sequence"
        ? `${src.frame_count} к. (${src.frame_start}..${src.frame_end})`
        : `${src.duration || 0} сек${src.fps ? ` · ${src.fps} FPS` : ""}`,
      src.has_alpha ? "Alpha" : "",
      src.has_audio ? "Есть аудио" : "",
      src.size_label || "",
    ].filter(Boolean);

    const missingHtml =
      src.source_type === "sequence" && src.missing_count > 0
        ? `<div class="check-issue-row warn"><strong>Внимание:</strong> пропущено кадров: ${src.missing_count} (${MT.escapeHtml(src.missing_ranges)})</div>`
        : "";

    box.innerHTML = `
      <div class="conv-source-loaded">
        <div class="conv-source-top">
          <span class="meta-pill">${typeLabel}</span>
          <strong class="conv-source-name"></strong>
        </div>
        <div class="conv-source-path"></div>
        <div class="scene-tags">
          ${tags.map((t) => `<span class="scene-tag">${MT.escapeHtml(t)}</span>`).join("")}
        </div>
        ${missingHtml}
      </div>
    `;
    box.querySelector(".conv-source-name").textContent = src.name || "";
    box.querySelector(".conv-source-path").textContent = src.path || "";
    renderVideoPreview();
  }

  function applyInspectedVideoSource(res, fpsOverride = null) {
    cState.videoSource = res;
    if (fpsOverride && [24, 25, 30, 60].includes(Number(fpsOverride))) {
      $("select-conv-seq-fps").value = String(Number(fpsOverride));
    }
    // Sequences have no audio track: reset audio-only preset to MP4 H.264
    if (res.source_type === "sequence" && cState.videoPreset.startsWith("audio_")) {
      cState.videoPreset = "mp4_h264";
    }
    $("conv-video-result-banner")?.classList.add("hidden");
    renderVideoSourceCard();
    syncVideoPresetOptions();
    syncFromToBarFromCurrentMode();
    $("conv-vid-status-text").textContent = `Источник готов: ${res.name}`;
  }

  async function loadVideoSource(pathOrDir, fpsOverride = null) {
    const res = await window.pywebview.api.converter_inspect_video_source(pathOrDir);
    if (!res?.ok) {
      MT.showToast(res?.error || "Не удалось открыть источник", "error");
      return false;
    }
    applyInspectedVideoSource(res, fpsOverride);
    return true;
  }

  function updateVideoDockUI() {
    $("btn-conv-vid-start").disabled = cState.videoRunning;
    $("btn-conv-vid-cancel")?.classList.toggle("hidden", !cState.videoRunning);
    $("conv-vid-status-text")?.classList.toggle("shimmer-active", cState.videoRunning);
    const clearVidBtn = $("btn-conv-clear-video");
    if (clearVidBtn) clearVidBtn.disabled = cState.videoRunning;
    updateConverterActivityDot();
  }

  function startVideoTimer() {
    stopVideoTimer();
    cState.videoStartedAt = Date.now();
    $("conv-vid-timer").textContent = "00:00";
    cState.videoTimerHandle = setInterval(() => {
      const sec = Math.max(0, (Date.now() - cState.videoStartedAt) / 1000);
      $("conv-vid-timer").textContent = MT.formatDuration(sec);
    }, 250);
  }

  function stopVideoTimer() {
    if (cState.videoTimerHandle) {
      clearInterval(cState.videoTimerHandle);
      cState.videoTimerHandle = null;
    }
  }

  async function startVideoJob() {
    if (cState.videoRunning) return;
    if (!cState.videoSource?.path) {
      MT.showToast("Сначала выбери папку секвенции или видеофайл", "error");
      return;
    }

    const opts = {
      source_path: cState.videoSource.path,
      preset: cState.videoPreset,
      fps: Number($("select-conv-seq-fps")?.value) || 24,
      crf: Number($("select-conv-crf")?.value) || 20,
      max_height: Number($("select-conv-vid-height")?.value) || 0,
      mute_audio: Boolean($("chk-conv-mute-audio")?.checked),
      audio_bitrate_kbps: Number($("select-conv-vid-audio-br")?.value) || 192,
      use_target_size: Boolean($("chk-conv-target-mb")?.checked),
      target_size_mb: Number($("num-conv-target-mb")?.value) || 20,
      gif_fps: Number($("select-conv-gif-fps")?.value) || 15,
      gif_width: Number($("select-conv-gif-width")?.value) || 0,
      tone_map: $("select-conv-vid-exr-tm")?.value || $("select-conv-exr-tm")?.value || "reinhard",
      output_name: $("input-conv-vid-name")?.value.trim() || "",
      output_dir: $("input-conv-vid-dir")?.value.trim() || "",
    };

    $("conv-video-result-banner")?.classList.add("hidden");
    cState.videoRunning = true;
    $("conv-vid-progress-fill").style.width = "0%";
    $("conv-vid-status-text").textContent = "Запуск кодирования...";
    $("conv-vid-counter").textContent = "0%";
    startVideoTimer();
    updateVideoDockUI();

    try {
      const res = await window.pywebview.api.converter_start_video_job(opts);
      if (!res?.ok) {
        cState.videoRunning = false;
        stopVideoTimer();
        $("conv-vid-status-text").textContent = "Готов к кодированию";
        updateVideoDockUI();
        MT.showToast(res?.error || "Не удалось запустить задачу", "error");
        return;
      }
    } catch (err) {
      cState.videoRunning = false;
      stopVideoTimer();
      $("conv-vid-status-text").textContent = "Готов к кодированию";
      updateVideoDockUI();
      MT.showToast(`Ошибка запуска задачи: ${err?.message || err}`, "error");
    }
  }

  // ------------------------------------------------------------------
  // Audio Batch Queue, Options & Live Preview
  // ------------------------------------------------------------------
  function syncAudioOptionVisibility() {
    const fmt = $("select-conv-aud-format")?.value || "mp3";
    const isLossless = fmt === "wav" || fmt === "flac";
    $("conv-aud-bitrate-wrap")?.classList.toggle("hidden", isLossless);

    const outMode = $("select-conv-aud-out-mode")?.value || "same_dir";
    $("input-conv-aud-suffix")?.classList.toggle("hidden", outMode !== "same_dir");
    $("conv-aud-custom-dir-wrap")?.classList.toggle("hidden", outMode !== "custom_dir");

    const pill = $("conv-aud-summary-pill");
    if (pill) {
      const br = $("select-conv-aud-bitrate")?.value || "192";
      pill.textContent = isLossless ? fmt.toUpperCase() : `${fmt.toUpperCase()} · ${br} кбит/с`;
    }
  }

  function renderSelectedAudioPreview() {
    const player = $("conv-audio-player");
    const empty = $("conv-aud-preview-empty");
    const nameEl = $("conv-aud-preview-name");
    const metaEl = $("conv-aud-preview-meta");
    const swWrap = $("conv-aud-prev-switch");
    const trBtn = $("btn-conv-aud-transcribe");
    if (!player || !empty) return;

    const item = cState.audioQueue[cState.selectedAudIdx];
    if (!item) {
      player.pause();
      player.removeAttribute("src");
      player.load();
      player.classList.add("hidden");
      empty.classList.remove("hidden");
      if (nameEl) nameEl.textContent = "Файл не выбран";
      if (metaEl) metaEl.textContent = "";
      swWrap?.classList.add("hidden");
      trBtn?.classList.add("hidden");
      return;
    }

    const hasOut = Boolean(item.out_media_url && item.status === "done");
    if (!hasOut) cState.audPreviewMode = "orig";
    const url = cState.audPreviewMode === "out" && hasOut ? item.out_media_url : item.media_url;

    if (url) {
      if (player.getAttribute("src") !== url) {
        player.pause();
        player.src = url;
      }
      player.classList.remove("hidden");
      empty.classList.add("hidden");
    } else {
      player.classList.add("hidden");
      empty.classList.remove("hidden");
    }

    if (nameEl) nameEl.textContent = item.name;
    swWrap?.classList.toggle("hidden", !hasOut);
    $("btn-conv-aud-prev-orig")?.classList.toggle("active", cState.audPreviewMode === "orig");
    $("btn-conv-aud-prev-out")?.classList.toggle("active", cState.audPreviewMode === "out");
    trBtn?.classList.remove("hidden");

    if (metaEl) {
      const parts = [
        item.format,
        item.duration ? MT.formatDuration(item.duration) : "",
        item.sample_rate ? `${Math.round(item.sample_rate / 100) / 10} кГц` : "",
        item.channels === 1 ? "Моно" : item.channels ? `${item.channels} кан.` : "",
        item.size_label,
      ].filter(Boolean);
      if (item.status === "done" && item.out_size_label) {
        parts.push(`-> ${item.out_size_label}`);
      }
      metaEl.textContent = parts.join(" · ");
    }
  }

  function renderAudioQueue() {
    const list = $("conv-audio-list");
    const badge = $("conv-aud-count-badge");
    if (!list || !badge) return;
    badge.textContent = String(cState.audioQueue.length);
    const clearAudMain = $("btn-conv-clear-audio-main");
    if (clearAudMain) clearAudMain.disabled = cState.audioRunning || cState.audioQueue.length === 0;

    if (cState.selectedAudIdx >= cState.audioQueue.length) {
      cState.selectedAudIdx = cState.audioQueue.length - 1;
    }

    if (!cState.audioQueue.length) {
      cState.selectedAudIdx = -1;
      list.innerHTML = `
        <div class="conv-empty-drop">
          Перетащи аудио или видео файлы (MP3, WAV, FLAC, M4A, AAC, OGG, Opus, WMA, AIFF, MP4, MKV) сюда или нажми «Добавить файлы»
        </div>
      `;
      renderSelectedAudioPreview();
      return;
    }

    if (cState.selectedAudIdx < 0) cState.selectedAudIdx = 0;

    list.innerHTML = "";
    cState.audioQueue.forEach((item, idx) => {
      const row = document.createElement("div");
      const isSelected = idx === cState.selectedAudIdx;
      row.className = `conv-file-row${item.status ? ` ${item.status}` : ""}${isSelected ? " selected" : ""}`;

      let statusText = "Ожидание";
      if (item.status === "processing") statusText = "Обработка...";
      else if (item.status === "done") statusText = `Готово (${item.out_size_label || ""})`;
      else if (item.status === "error") statusText = item.error || "Ошибка";

      const durTxt = item.duration ? MT.formatDuration(item.duration) : "--:--";
      row.innerHTML = `
        <div class="conv-file-main">
          <span class="conv-file-name"></span>
          <span class="conv-file-meta">${MT.escapeHtml(item.format)} · ${durTxt} · ${MT.escapeHtml(item.size_label)}</span>
        </div>
        <div class="conv-file-right">
          <span class="conv-file-status ${item.status || ""}"></span>
          <button type="button" class="btn-icon btn-icon-xs btn-file-remove" title="Убрать из очереди" ${cState.audioRunning ? "disabled" : ""}>
            <svg class="icon icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
      `;
      row.querySelector(".conv-file-name").textContent = item.name;
      const statusSpan = row.querySelector(".conv-file-status");
      statusSpan.textContent = statusText;
      statusSpan.title = statusText;
      row.title = item.path;

      row.addEventListener("click", (e) => {
        if (e.target.closest(".btn-file-remove")) return;
        cState.selectedAudIdx = idx;
        cState.audPreviewMode = item.status === "done" && item.out_media_url ? "out" : "orig";
        Array.from(list.children).forEach((el, i) => el.classList.toggle("selected", i === idx));
        renderSelectedAudioPreview();
      });
      row.querySelector(".btn-file-remove").addEventListener("click", (e) => {
        e.stopPropagation();
        if (cState.audioRunning) return;
        cState.audioQueue.splice(idx, 1);
        if (cState.selectedAudIdx >= cState.audioQueue.length) {
          cState.selectedAudIdx = cState.audioQueue.length - 1;
        }
        renderAudioQueue();
      });
      list.appendChild(row);
    });

    renderSelectedAudioPreview();
  }

  function appendAudioToQueue(items) {
    if (!Array.isArray(items) || !items.length) return;
    const existing = new Set(cState.audioQueue.map((i) => i.path.toLowerCase()));
    let added = 0;
    for (const item of items) {
      if (!item?.path) continue;
      if (existing.has(item.path.toLowerCase())) continue;
      existing.add(item.path.toLowerCase());
      cState.audioQueue.push({
        ...item,
        status: "",
        out_path: "",
        out_media_url: "",
        out_size_label: "",
        error: "",
      });
      added += 1;
    }
    if (added > 0 && cState.selectedAudIdx < 0) cState.selectedAudIdx = 0;
    renderAudioQueue();
    if (added > 0) MT.showToast(`Добавлено аудиофайлов: ${added}`);
  }

  function updateAudioDockUI() {
    const startBtn = $("btn-conv-aud-start");
    const cancelBtn = $("btn-conv-aud-cancel");
    const statusEl = $("conv-aud-status-text");
    if (startBtn) startBtn.disabled = cState.audioRunning;
    cancelBtn?.classList.toggle("hidden", !cState.audioRunning);
    statusEl?.classList.toggle("shimmer-active", cState.audioRunning);
    $("btn-conv-aud-open-dir")?.classList.toggle("hidden", cState.audioRunning || !cState.lastAudioOutDir);
    const clearAudMain = $("btn-conv-clear-audio-main");
    if (clearAudMain) clearAudMain.disabled = cState.audioRunning || cState.audioQueue.length === 0;
    updateConverterActivityDot();
  }

  async function startAudioBatch() {
    if (cState.audioRunning) return;
    if (!cState.audioQueue.length) {
      MT.showToast("Добавь хотя бы один аудиофайл в очередь", "error");
      return;
    }

    const outMode = $("select-conv-aud-out-mode").value;
    const customDir = $("input-conv-aud-out-dir").value.trim();
    if (outMode === "custom_dir" && !customDir) {
      MT.showToast("Выбери папку вывода", "error");
      return;
    }

    cState.audioQueue.forEach((item) => {
      item.status = "";
      item.error = "";
      item.out_path = "";
      item.out_media_url = "";
    });
    renderAudioQueue();

    const options = {
      output_format: $("select-conv-aud-format").value,
      bitrate_kbps: Number($("select-conv-aud-bitrate").value) || 192,
      sample_rate: Number($("select-conv-aud-rate").value) || 0,
      channels: Number($("select-conv-aud-channels").value) || 0,
      output_mode: outMode,
      suffix: $("input-conv-aud-suffix").value,
      output_dir: customDir,
    };

    const files = cState.audioQueue.map((i) => i.path);
    cState.audioRunning = true;
    $("conv-aud-progress-fill").style.width = "0%";
    $("conv-aud-status-text").textContent = "Запуск конвертации аудио...";
    $("conv-aud-counter").textContent = `0 / ${files.length}`;
    updateAudioDockUI();

    try {
      const res = await window.pywebview.api.converter_start_audio_batch(files, options);
      if (!res?.ok) {
        cState.audioRunning = false;
        $("conv-aud-status-text").textContent = "Готов к конвертации";
        updateAudioDockUI();
        MT.showToast(res?.error || "Не удалось запустить конвертацию аудио", "error");
        return;
      }
    } catch (err) {
      cState.audioRunning = false;
      $("conv-aud-status-text").textContent = "Готов к конвертации";
      updateAudioDockUI();
      MT.showToast(`Ошибка запуска конвертации аудио: ${err?.message || err}`, "error");
    }
  }

  // ------------------------------------------------------------------
  // Event Binding
  // ------------------------------------------------------------------
  function bindEvents() {
    $("btn-conv-mode-images")?.addEventListener("click", () => setConverterMode("images"));
    $("btn-conv-mode-video")?.addEventListener("click", () => setConverterMode("video"));
    $("btn-conv-mode-audio")?.addEventListener("click", () => setConverterMode("audio"));

    // Pickers
    const pickImages = async () => {
      if (cState.batchRunning) {
        MT.showToast("Дождись окончания пакетной обработки");
        return;
      }
      const res = await window.pywebview.api.converter_pick_images();
      if (res?.ok && res.items) appendImagesToQueue(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    };
    const clearImages = () => {
      if (cState.batchRunning || !cState.imageQueue.length) return;
      cState.imageQueue = [];
      cState.selectedImgIdx = -1;
      cState.lastBatchOutDir = "";
      if ($("conv-img-progress-fill")) $("conv-img-progress-fill").style.width = "0%";
      if ($("conv-img-counter")) $("conv-img-counter").textContent = "";
      if ($("conv-img-status-text")) $("conv-img-status-text").textContent = "Готов к пакетной обработке";
      renderImageQueue();
      updateBatchDockUI();
      MT.showToast("Очередь изображений очищена");
    };
    const clearVideo = () => {
      if (cState.videoRunning || !cState.videoSource) return;
      cState.videoSource = null;
      cState.lastVideoResult = null;
      $("conv-video-result-banner")?.classList.add("hidden");
      if ($("conv-vid-progress-fill")) $("conv-vid-progress-fill").style.width = "0%";
      if ($("conv-vid-status-text")) $("conv-vid-status-text").textContent = "Готов к кодированию";
      if ($("conv-vid-timer")) $("conv-vid-timer").textContent = "";
      renderVideoSourceCard();
      syncVideoPresetOptions();
      updateVideoDockUI();
      MT.showToast("Источник видео очищен");
    };
    const pickSeq = async () => {
      const res = await window.pywebview.api.converter_pick_sequence_folder();
      if (res?.ok) applyInspectedVideoSource(res);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    };
    const pickVid = async () => {
      const res = await window.pywebview.api.converter_pick_video_file();
      if (res?.ok) applyInspectedVideoSource(res);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    };
    const pickAudio = async () => {
      if (cState.audioRunning) {
        MT.showToast("Дождись окончания конвертации аудио");
        return;
      }
      const res = await window.pywebview.api.converter_pick_audio_files();
      if (res?.ok && res.items) appendAudioToQueue(res.items);
      else if (res && !res.cancelled && res.error) MT.showToast(res.error, "error");
    };
    const clearAudio = () => {
      if (cState.audioRunning || !cState.audioQueue.length) return;
      cState.audioQueue = [];
      cState.selectedAudIdx = -1;
      cState.lastAudioOutDir = "";
      if ($("conv-aud-progress-fill")) $("conv-aud-progress-fill").style.width = "0%";
      if ($("conv-aud-counter")) $("conv-aud-counter").textContent = "";
      if ($("conv-aud-status-text")) $("conv-aud-status-text").textContent = "Готов к пакетной конвертации аудио";
      renderAudioQueue();
      updateAudioDockUI();
      MT.showToast("Очередь аудио очищена");
    };

    // Sidebar primary/secondary action buttons
    $("btn-conv-side-primary")?.addEventListener("click", () => {
      if (cState.mode === "images") pickImages();
      else if (cState.mode === "video") pickSeq();
      else pickAudio();
    });
    $("btn-conv-side-secondary")?.addEventListener("click", () => {
      if (cState.mode === "images") clearImages();
      else if (cState.mode === "video") pickVid();
      else clearAudio();
    });

    // Website-style From -> To bar
    $("select-conv-from")?.addEventListener("change", (e) => {
      const val = String(e.target.value || "img:any");
      const [cat] = val.split(":");
      if (cat === "img") {
        setConverterMode("images", { skipBarSync: true });
        populateToDropdown("img", `img:${$("select-conv-img-format")?.value || "PNG"}`);
        if ($("btn-conv-bar-add")) $("btn-conv-bar-add").textContent = "Выбрать фото";
      } else if (cat === "vid") {
        setConverterMode("video", { skipBarSync: true });
        populateToDropdown("vid", `vid:${cState.videoPreset}`);
        if ($("btn-conv-bar-add")) {
          $("btn-conv-bar-add").textContent = val === "vid:seq" ? "Выбрать папку" : "Выбрать видео";
        }
      } else if (cat === "aud") {
        setConverterMode("audio", { skipBarSync: true });
        populateToDropdown("aud", `aud:${$("select-conv-aud-format")?.value || "mp3"}`);
        if ($("btn-conv-bar-add")) $("btn-conv-bar-add").textContent = "Выбрать аудио";
      }
    });

    $("select-conv-to")?.addEventListener("change", (e) => {
      const val = String(e.target.value || "");
      const [cat, target] = val.split(":");
      if (cat === "img" && target) {
        setConverterMode("images", { skipBarSync: true });
        if ($("select-conv-img-format")) $("select-conv-img-format").value = target;
        syncImageOptionVisibility();
      } else if (cat === "vid" && target) {
        setConverterMode("video", { skipBarSync: true });
        cState.videoPreset = target;
        syncVideoPresetOptions();
      } else if (cat === "aud" && target) {
        setConverterMode("audio", { skipBarSync: true });
        if ($("select-conv-aud-format")) $("select-conv-aud-format").value = target;
        syncAudioOptionVisibility();
      }
    });

    $("btn-conv-bar-add")?.addEventListener("click", () => {
      const fromVal = $("select-conv-from")?.value || "img:any";
      if (fromVal === "vid:seq") pickSeq();
      else if (fromVal.startsWith("vid:")) pickVid();
      else if (fromVal.startsWith("aud:")) pickAudio();
      else pickImages();
    });

    // Preset filter chips
    document.querySelectorAll(".conv-filter-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        cState.presetCategory = chip.dataset.pcat || "all";
        document.querySelectorAll(".conv-filter-chip").forEach((c) => {
          c.classList.toggle("active", c === chip);
        });
        renderPresetsSidebar();
      });
    });

    // Images buttons & preview controls
    $("btn-conv-add-images-main")?.addEventListener("click", pickImages);
    $("btn-conv-clear-images-main")?.addEventListener("click", clearImages);
    $("btn-conv-prev-orig")?.addEventListener("click", () => {
      cState.imgPreviewMode = "orig";
      renderSelectedImagePreview();
    });
    $("btn-conv-prev-out")?.addEventListener("click", () => {
      cState.imgPreviewMode = "out";
      renderSelectedImagePreview();
    });
    $("btn-conv-prev-upscale")?.addEventListener("click", () => {
      const item = cState.imageQueue[cState.selectedImgIdx];
      const target = item?.out_path || item?.path;
      if (target && MT.openInUpscaler) {
        MT.openInUpscaler([target]);
      }
    });
    $("btn-conv-prev-palette")?.addEventListener("click", () => {
      const item = cState.imageQueue[cState.selectedImgIdx];
      if (item) loadPaletteForImage(item.path, item.name);
    });
    $("btn-conv-prev-compare")?.addEventListener("click", () => {
      const item = cState.imageQueue[cState.selectedImgIdx];
      if (item?.path && item?.out_path && MT.openInViewerAB) {
        MT.openInViewerAB(item.path, item.out_path);
      }
    });

    $("select-conv-img-format")?.addEventListener("change", () => {
      syncImageOptionVisibility();
      syncFromToBarFromCurrentMode();
    });
    $("select-conv-resize-mode")?.addEventListener("change", syncImageOptionVisibility);
    $("num-conv-resize-val")?.addEventListener("input", updateImageSummaryPill);
    $("select-conv-out-mode")?.addEventListener("change", syncImageOptionVisibility);
    $("toggle-conv-remove-bg")?.addEventListener("change", syncImageOptionVisibility);
    $("select-conv-exr-tm")?.addEventListener("change", (e) => {
      if ($("select-conv-vid-exr-tm")) $("select-conv-vid-exr-tm").value = e.target.value;
    });
    $("select-conv-vid-exr-tm")?.addEventListener("change", (e) => {
      if ($("select-conv-exr-tm")) $("select-conv-exr-tm").value = e.target.value;
    });

    $("range-conv-quality")?.addEventListener("input", (e) => {
      $("val-conv-quality").textContent = `${e.target.value}%`;
      updateImageSummaryPill();
    });

    document.querySelectorAll(".chip[data-tex-size]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("num-conv-resize-val").value = btn.dataset.texSize;
        updateImageSummaryPill();
      });
    });

    $("btn-conv-pick-out-dir")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.converter_pick_output_dir($("input-conv-out-dir").value);
      if (res?.ok && res.path) $("input-conv-out-dir").value = res.path;
    });

    $("btn-conv-download-model")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.converter_download_bg_model();
      if (res?.ok) {
        if (res.already_installed && res.status) renderBgModelStatus(res.status);
        else renderBgModelStatus({ ...cState.bgModelStatus, downloading: true });
      }
    });
    $("btn-conv-cancel-model")?.addEventListener("click", () => {
      window.pywebview.api.converter_cancel_bg_model_download();
    });

    $("select-palette-count")?.addEventListener("change", () => {
      if (cState.paletteSourcePath) {
        loadPaletteForImage(cState.paletteSourcePath, $("conv-palette-file-label")?.textContent || "");
      }
    });

    $("btn-conv-img-start")?.addEventListener("click", startImageBatch);
    $("btn-conv-img-cancel")?.addEventListener("click", () => {
      window.pywebview.api.converter_cancel_image_batch();
      MT.showToast("Отменяю пакетную обработку...");
    });
    $("btn-conv-img-open-dir")?.addEventListener("click", () => {
      if (cState.lastBatchOutDir) window.pywebview.api.open_folder(cState.lastBatchOutDir);
    });

    // Video / Sequences controls
    $("btn-conv-vid-pick-seq")?.addEventListener("click", pickSeq);
    $("btn-conv-vid-pick-file")?.addEventListener("click", pickVid);
    $("btn-conv-clear-video")?.addEventListener("click", clearVideo);
    $("btn-conv-vid-flipbook")?.addEventListener("click", () => {
      if (cState.videoSource?.path && MT.openInViewerFlipbook) {
        MT.openInViewerFlipbook(cState.videoSource.path);
      }
    });

    let _seqScrubRaf = 0;
    let _seqScrubIdx = 0;
    $("range-conv-seq-scrub")?.addEventListener("input", (e) => {
      const frames = cState.videoSource?.preview_frames || [];
      _seqScrubIdx = Math.max(0, Math.min(frames.length - 1, Number(e.target.value) || 0));
      if (!_seqScrubRaf) {
        _seqScrubRaf = requestAnimationFrame(() => {
          _seqScrubRaf = 0;
          const curFrames = cState.videoSource?.preview_frames || [];
          const f = curFrames[_seqScrubIdx];
          if (f && $("conv-vid-preview-poster")) {
            $("conv-vid-preview-poster").src = f.url;
            if ($("conv-seq-scrub-label")) $("conv-seq-scrub-label").textContent = `Кадр ${f.frame}`;
          }
        });
      }
    });

    $("select-conv-vid-preset")?.addEventListener("change", (e) => {
      cState.videoPreset = e.target.value;
      syncVideoPresetOptions();
      syncFromToBarFromCurrentMode();
    });

    $("chk-conv-target-mb")?.addEventListener("change", syncVideoPresetOptions);
    document.querySelectorAll(".chip[data-target-mb]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("chk-conv-target-mb").checked = true;
        $("num-conv-target-mb").value = btn.dataset.targetMb;
        syncVideoPresetOptions();
      });
    });

    $("btn-conv-vid-pick-dir")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.converter_pick_output_dir($("input-conv-vid-dir").value);
      if (res?.ok && res.path) {
        $("input-conv-vid-dir").value = res.path;
        $("btn-conv-vid-clear-dir")?.classList.remove("hidden");
      }
    });
    $("btn-conv-vid-clear-dir")?.addEventListener("click", () => {
      $("input-conv-vid-dir").value = "";
      $("btn-conv-vid-clear-dir")?.classList.add("hidden");
    });

    $("btn-conv-vid-start")?.addEventListener("click", startVideoJob);
    $("btn-conv-vid-cancel")?.addEventListener("click", () => {
      window.pywebview.api.converter_cancel_video_job();
      MT.showToast("Отменяю кодирование...");
    });

    $("btn-conv-result-open-dir")?.addEventListener("click", () => {
      const dir = cState.lastVideoResult?.output_dir;
      if (dir) window.pywebview.api.open_folder(dir);
    });
    $("btn-conv-result-transcribe")?.addEventListener("click", () => {
      const audioPath = cState.lastVideoResult?.output_path;
      if (audioPath) MT.openInTranscriberAudio(audioPath);
    });

    // Audio controls
    $("btn-conv-add-audio-main")?.addEventListener("click", pickAudio);
    $("btn-conv-clear-audio-main")?.addEventListener("click", clearAudio);
    $("btn-conv-aud-prev-orig")?.addEventListener("click", () => {
      cState.audPreviewMode = "orig";
      renderSelectedAudioPreview();
    });
    $("btn-conv-aud-prev-out")?.addEventListener("click", () => {
      cState.audPreviewMode = "out";
      renderSelectedAudioPreview();
    });
    $("btn-conv-aud-transcribe")?.addEventListener("click", () => {
      const item = cState.audioQueue[cState.selectedAudIdx];
      if (item) {
        const p = item.out_path || item.path;
        if (p) MT.openInTranscriberAudio(p);
      }
    });

    $("select-conv-aud-format")?.addEventListener("change", () => {
      syncAudioOptionVisibility();
      syncFromToBarFromCurrentMode();
    });
    $("select-conv-aud-bitrate")?.addEventListener("change", syncAudioOptionVisibility);
    $("select-conv-aud-out-mode")?.addEventListener("change", syncAudioOptionVisibility);

    $("btn-conv-aud-pick-dir")?.addEventListener("click", async () => {
      const res = await window.pywebview.api.converter_pick_output_dir($("input-conv-aud-out-dir").value);
      if (res?.ok && res.path) {
        $("input-conv-aud-out-dir").value = res.path;
        $("btn-conv-aud-clear-dir")?.classList.remove("hidden");
      }
    });
    $("btn-conv-aud-clear-dir")?.addEventListener("click", () => {
      $("input-conv-aud-out-dir").value = "";
      $("btn-conv-aud-clear-dir")?.classList.add("hidden");
    });

    $("btn-conv-aud-start")?.addEventListener("click", startAudioBatch);
    $("btn-conv-aud-cancel")?.addEventListener("click", () => {
      window.pywebview.api.converter_cancel_audio_batch();
      MT.showToast("Отменяю конвертацию аудио...");
    });
    $("btn-conv-aud-open-dir")?.addEventListener("click", () => {
      if (cState.lastAudioOutDir) window.pywebview.api.open_folder(cState.lastAudioOutDir);
    });
  }

  // ------------------------------------------------------------------
  // Backend Event Handling
  // ------------------------------------------------------------------
  async function onBackendEvent(eventName, payload) {
    if (eventName === "converter_model_progress" && payload) {
      if (payload.model_status) {
        renderBgModelStatus(payload.model_status);
      } else if (payload.status === "downloading") {
        renderBgModelStatus({ ...cState.bgModelStatus, downloading: true });
      }
      if (payload.message && $("conv-model-progress-text")) {
        $("conv-model-progress-text").textContent = payload.message;
      }
      if (payload.status === "ready") {
        MT.showToast("Модель удаления фона u2netp скачана", "success");
      } else if (payload.status === "error" && payload.error) {
        MT.showToast(payload.error, "error");
      }
      return;
    }

    if (eventName === "converter_batch_progress" && payload) {
      const pct = Math.max(0, Math.min(100, Number(payload.percent) || 0));
      $("conv-img-progress-fill").style.width = `${pct}%`;
      if (payload.message) $("conv-img-status-text").textContent = payload.message;
      if (payload.total) $("conv-img-counter").textContent = `${payload.done || 0} / ${payload.total}`;

      if (payload.file_index != null && cState.imageQueue[payload.file_index]) {
        const item = cState.imageQueue[payload.file_index];
        const prevStatus = item.status;
        const prevOutPath = item.out_path;
        item.status = payload.file_status || item.status;
        if (payload.output_path) item.out_path = payload.output_path;
        const outPrev = payload.out_preview_url || payload.output_preview_url;
        if (outPrev) item.out_preview_url = outPrev;
        if (payload.size_label) item.out_size_label = payload.size_label;
        if (payload.error) item.error = payload.error;
        if (item.status !== prevStatus || item.out_path !== prevOutPath) {
          renderImageQueue();
        }
      }
      return;
    }

    if (eventName === "converter_batch_done" && payload) {
      cState.batchRunning = false;
      if (payload.output_dir) cState.lastBatchOutDir = payload.output_dir;
      if (Array.isArray(payload.results)) {
        for (const r of payload.results) {
          if (!r?.src) continue;
          const low = String(r.src).toLowerCase();
          const item = cState.imageQueue.find((it) => String(it.path || "").toLowerCase() === low);
          if (!item) continue;
          item.status = r.status || item.status;
          if (r.out) item.out_path = r.out;
          if (r.preview_url) item.out_preview_url = r.preview_url;
          if (r.size_label) item.out_size_label = r.size_label;
          if (r.error) item.error = r.error;
        }
      }
      cState.imageQueue.forEach((item) => {
        if (item.status === "processing") item.status = "";
      });
      if (payload.cancelled) {
        $("conv-img-status-text").textContent = `Отменено (обработано: ${payload.completed || 0})`;
        MT.showToast("Пакетная обработка отменена");
      } else if (payload.failed > 0 && payload.completed === 0) {
        $("conv-img-status-text").textContent = payload.error || "Ошибка пакетной обработки";
        MT.showToast(payload.error || "Ошибка пакетной обработки", "error");
      } else if (payload.failed > 0) {
        $("conv-img-progress-fill").style.width = "100%";
        $("conv-img-status-text").textContent = `Готово: ${payload.completed}, ошибок: ${payload.failed}`;
        MT.showToast(`Готово: ${payload.completed}, ошибок: ${payload.failed}`, "error");
      } else {
        $("conv-img-progress-fill").style.width = "100%";
        $("conv-img-status-text").textContent = `Готово! Обработано файлов: ${payload.completed}`;
        MT.showToast(`Конвертация завершена (${payload.completed})`, "success");
      }
      renderImageQueue();
      updateBatchDockUI();
      return;
    }

    if (eventName === "converter_video_progress" && payload) {
      const pct = Math.max(0, Math.min(100, Number(payload.percent) || 0));
      $("conv-vid-progress-fill").style.width = `${pct}%`;
      if (payload.message) $("conv-vid-status-text").textContent = payload.message;
      $("conv-vid-counter").textContent = `${pct}%`;
      return;
    }

    if (eventName === "converter_video_done" && payload) {
      cState.videoRunning = false;
      stopVideoTimer();
      updateVideoDockUI();

      if (payload.cancelled) {
        $("conv-vid-status-text").textContent = "Кодирование отменено";
        MT.showToast("Кодирование отменено");
        return;
      }
      if (!payload.ok) {
        $("conv-vid-status-text").textContent = payload.error || "Ошибка кодирования";
        MT.showToast(payload.error || "Ошибка кодирования", "error");
        return;
      }

      cState.lastVideoResult = payload;
      $("conv-vid-progress-fill").style.width = "100%";
      $("conv-vid-counter").textContent = "100%";
      $("conv-vid-status-text").textContent = `Готово: ${payload.filename} (${payload.size_label})`;

      const banner = $("conv-video-result-banner");
      if (banner) {
        $("conv-result-title").textContent = `Файл сохранён: ${payload.filename}`;
        $("conv-result-meta").textContent = `${payload.size_label} · Время: ${MT.formatDuration(payload.elapsed || 0)} · ${payload.output_path}`;
        $("btn-conv-result-transcribe")?.classList.toggle("hidden", !payload.is_audio);
        banner.classList.remove("hidden");
      }
      MT.showToast(`Готово: ${payload.filename}`, "success");
      return;
    }

    if (eventName === "converter_audio_progress" && payload) {
      const pct = Math.max(0, Math.min(100, Number(payload.percent) || 0));
      $("conv-aud-progress-fill").style.width = `${pct}%`;
      if (payload.message) $("conv-aud-status-text").textContent = payload.message;
      if (payload.total) $("conv-aud-counter").textContent = `${payload.done || 0} / ${payload.total}`;

      if (payload.file_index != null && cState.audioQueue[payload.file_index]) {
        const item = cState.audioQueue[payload.file_index];
        const prevStatus = item.status;
        const prevOutPath = item.out_path;
        const prevOutMedia = item.out_media_url;
        const prevErr = item.error;
        item.status = payload.file_status || item.status;
        if (payload.output_path) item.out_path = payload.output_path;
        const outMedia = payload.out_media_url || payload.output_media_url;
        if (outMedia) item.out_media_url = outMedia;
        if (payload.size_label) item.out_size_label = payload.size_label;
        if (payload.error) item.error = payload.error;
        if (
          item.status !== prevStatus ||
          item.out_path !== prevOutPath ||
          item.out_media_url !== prevOutMedia ||
          item.error !== prevErr
        ) {
          renderAudioQueue();
        }
      }
      return;
    }

    if (eventName === "converter_audio_done" && payload) {
      cState.audioRunning = false;
      if (payload.output_dir) cState.lastAudioOutDir = payload.output_dir;
      if (Array.isArray(payload.results)) {
        for (const r of payload.results) {
          if (!r?.src) continue;
          const low = String(r.src).toLowerCase();
          const item = cState.audioQueue.find((it) => String(it.path || "").toLowerCase() === low);
          if (!item) continue;
          item.status = r.status || item.status;
          if (r.out) item.out_path = r.out;
          if (r.media_url) item.out_media_url = r.media_url;
          if (r.size_label) item.out_size_label = r.size_label;
          if (r.error) item.error = r.error;
        }
      }
      cState.audioQueue.forEach((item) => {
        if (item.status === "processing") item.status = "";
      });
      if (payload.cancelled) {
        $("conv-aud-status-text").textContent = `Отменено (обработано: ${payload.completed || 0})`;
        MT.showToast("Конвертация аудио отменена");
      } else if (payload.failed > 0 && payload.completed === 0) {
        $("conv-aud-status-text").textContent = payload.error || "Ошибка конвертации аудио";
        MT.showToast(payload.error || "Ошибка конвертации аудио", "error");
      } else if (payload.failed > 0) {
        $("conv-aud-progress-fill").style.width = "100%";
        $("conv-aud-status-text").textContent = `Готово: ${payload.completed}, ошибок: ${payload.failed}`;
        MT.showToast(`Готово: ${payload.completed}, ошибок: ${payload.failed}`, "error");
      } else {
        $("conv-aud-progress-fill").style.width = "100%";
        $("conv-aud-status-text").textContent = `Готово! Обработано файлов: ${payload.completed}`;
        MT.showToast(`Конвертация аудио завершена (${payload.completed})`, "success");
      }
      renderAudioQueue();
      updateAudioDockUI();
      return;
    }

    if (eventName === "converter_files_dropped" && payload) {
      const paths = payload.paths || [];
      if (!paths.length) return;
      if (cState.batchRunning || cState.videoRunning || cState.audioRunning) {
        MT.showToast("Конвертер сейчас занят. Дождись окончания текущей задачи.", "error");
        return;
      }
      try {
        if (payload.kind === "images") {
          setConverterMode("images");
          const res = await window.pywebview.api.converter_inspect_images(paths);
          if (res?.ok && res.items) appendImagesToQueue(res.items);
          else if (res?.error) MT.showToast(res.error, "error");
        } else if (payload.kind === "folder" || payload.kind === "video") {
          setConverterMode("video");
          await loadVideoSource(paths[0]);
        } else if (payload.kind === "audio") {
          setConverterMode("audio");
          const res = await window.pywebview.api.converter_inspect_audio_files(paths);
          if (res?.ok && res.items) appendAudioToQueue(res.items);
          else if (res?.error) MT.showToast(res.error, "error");
        }
      } catch (err) {
        MT.showToast(`Ошибка чтения файлов: ${err?.message || err}`, "error");
      }
    }
  }

  MT.modules.converter = {
    init() {
      loadFavoritesFromSettings();
      bindEvents();
      renderPresetsSidebar();
      syncImageOptionVisibility();
      syncVideoPresetOptions();
      syncAudioOptionVisibility();
      syncFromToBarFromCurrentMode();
      renderBgModelStatus(MT.state.bgModelStatus || {});
      renderImageQueue();
      renderAudioQueue();
      refreshBlenderScenes();
      updateBatchDockUI();
      updateVideoDockUI();
      updateAudioDockUI();
    },
    onActivated() {
      refreshBlenderScenes();
    },
    onDeactivated() {
      // Pause inline media preview players when switching away from Converter
      $("conv-vid-preview-player")?.pause?.();
      $("conv-audio-player")?.pause?.();
    },
    onSettingsUpdated() {
      loadFavoritesFromSettings();
      renderPresetsSidebar();
    },
    async openVideoSource(pathOrDir, fps = 24) {
      setConverterMode("video");
      await loadVideoSource(pathOrDir, fps);
    },
    async openImages(paths) {
      if (!Array.isArray(paths) || !paths.length) return;
      setConverterMode("images");
      const res = await window.pywebview.api.converter_inspect_images(paths);
      if (res?.ok && res.items) appendImagesToQueue(res.items);
    },
    refreshBlenderScenes,
    onBackendEvent,
  };
})();
