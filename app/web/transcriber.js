(() => {
  const MT = window.MT;
  const $ = MT.$;

  const SPEAKER_COLORS = [
    "#3b82f6",
    "#10b981",
    "#f59e0b",
    "#ec4899",
    "#8b5cf6",
    "#06b6d4",
    "#f97316",
    "#84cc16",
  ];

  function getSpeakerColor(speakerId) {
    const match = String(speakerId || "").match(/(\d+)$/);
    const idx = match ? Math.max(0, Number(match[1]) - 1) : 0;
    return SPEAKER_COLORS[idx % SPEAKER_COLORS.length];
  }

  const tState = {
    activeItemId: null,
    viewMode: "text",
    recording: false,
    paused: false,
    transcribing: false,
    appendPrefix: "",
    appendTargetId: null,
    pollTimer: null,
    saveTimer: null,
  };

  function updateTabActivity() {
    if (tState.recording) {
      MT.setToolActivity("transcriber", true, "recording");
    } else if (tState.transcribing) {
      MT.setToolActivity("transcriber", true, "normal");
    } else {
      MT.setToolActivity("transcriber", false);
    }
  }

  function updateHeaderPills() {
    const s = MT.state.settings;
    $("pill-model").textContent = s.model || "large-v3-turbo";
    const langLabels = { auto: "Язык: Авто", ru: "Язык: Русский", en: "Язык: English" };
    $("pill-lang").textContent = langLabels[s.language] || s.language;

    const diarPill = $("pill-diar");
    if (diarPill) {
      const diarOn = s.diarization_enabled !== false;
      const spkCount = Number(s.diarization_speakers) || 0;
      diarPill.textContent = !diarOn
        ? "Спикеры: Выкл"
        : spkCount === 1
          ? "1 человек"
          : spkCount > 1
            ? `Спикеры: ${spkCount}`
            : "Спикеры: Авто";
      diarPill.classList.toggle("meta-pill-off", !diarOn);
    }

    if (!tState.recording) {
      drawWaveform(new Array(56).fill(0));
    }
  }

  function updateIdleDockLabel() {
    if (tState.recording) return;
    $("rec-state-label").textContent = tState.activeItemId
      ? "Дозаписать в этот текст"
      : "Готов к записи";
  }

  function resetEditorToEmpty() {
    if (tState.recording || tState.transcribing) {
      MT.showToast("Дождись окончания текущей записи или расшифровки");
      return;
    }
    tState.activeItemId = null;
    tState.appendPrefix = "";
    tState.appendTargetId = null;
    $("transcript-title-input").value = "";
    $("transcript-editor").value = "";
    $("transcript-meta-text").textContent = "";
    $("transcript-segments").innerHTML = "";
    renderSpeakersBar(null);
    $("save-status").textContent = "Готов к работе";
    updateWordStats("");
    setTranscriptMode("text");
    updateIdleDockLabel();
    renderHistory();
  }

  // ------------------------------------------------------------------
  // Waveform Canvas
  // ------------------------------------------------------------------
  function drawWaveform(levels) {
    const canvas = $("waveform-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(120, Math.floor(rect.width || 320));
    const height = Math.max(36, Math.floor(rect.height || 36));

    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const styles = getComputedStyle(document.documentElement);
    const activeColor = styles.getPropertyValue("--wave-color").trim() || "#3b82f6";
    const idleColor = styles.getPropertyValue("--wave-idle").trim() || "rgba(148,163,184,0.22)";

    const count = levels.length || 56;
    const gap = 3;
    const barWidth = Math.max(2, (width - gap * (count - 1)) / count);
    const centerY = height / 2;
    const maxBarH = height - 6;

    for (let i = 0; i < count; i++) {
      const val = Math.max(0, Math.min(1, levels[i] || 0));
      const barH = Math.max(3, val * maxBarH);
      const x = i * (barWidth + gap);
      const y = centerY - barH / 2;

      ctx.fillStyle = tState.recording && !tState.paused && val > 0.02 ? activeColor : idleColor;
      ctx.beginPath();
      ctx.roundRect(x, y, barWidth, barH, barWidth / 2);
      ctx.fill();
    }
  }

  // ------------------------------------------------------------------
  // Recording Flow
  // ------------------------------------------------------------------
  function setShimmer(visible, text = "Расшифровываю...") {
    const el = $("shimmer-status");
    if (!visible) {
      el.classList.add("hidden");
      return;
    }
    $("shimmer-label").textContent = text;
    el.classList.remove("hidden");
  }

  function setRecordingUI(isRecording, isPaused = false) {
    tState.recording = isRecording;
    tState.paused = isPaused;
    updateTabActivity();

    $("btn-rec-main").classList.toggle("recording", isRecording);
    $("rec-timer").classList.toggle("recording", isRecording && !isPaused);
    $("btn-rec-cancel").classList.toggle("hidden", !isRecording);
    $("btn-rec-pause").classList.toggle("hidden", !isRecording);
    $("icon-pause").classList.toggle("hidden", isPaused);
    $("icon-play").classList.toggle("hidden", !isPaused);
    $("pill-live").classList.toggle(
      "hidden",
      !isRecording || isPaused || MT.state.settings.realtime_enabled === false
    );

    if (!isRecording) {
      $("rec-timer").textContent = "00:00";
      updateIdleDockLabel();
      drawWaveform(new Array(56).fill(0));
      setShimmer(false);
    } else if (isPaused) {
      $("rec-state-label").textContent = "На паузе";
      setShimmer(false);
    } else {
      $("rec-state-label").textContent = tState.appendTargetId
        ? "Дозапись..."
        : "Идёт запись...";
      if (MT.state.settings.realtime_enabled !== false) {
        setShimmer(true, "Слушаю...");
      } else {
        setShimmer(true, "Идёт запись...");
      }
    }
  }

  function startStatusPolling() {
    stopStatusPolling();
    tState.pollTimer = setInterval(async () => {
      if (!tState.recording) return;
      try {
        const st = await window.pywebview.api.get_recording_status();
        if (!st.recording) {
          stopStatusPolling();
          setRecordingUI(false);
          return;
        }
        $("rec-timer").textContent = MT.formatDuration(st.elapsed);
        drawWaveform(st.levels || []);
      } catch (_) {}
    }, 55);
  }

  function stopStatusPolling() {
    if (tState.pollTimer) {
      clearInterval(tState.pollTimer);
      tState.pollTimer = null;
    }
  }

  async function handleRecordToggle(fromHotkey = false) {
    if (!tState.recording) {
      if (tState.transcribing) {
        MT.showToast("Дождись окончания текущей расшифровки");
        return;
      }
      const targetId = tState.activeItemId || null;
      tState.appendTargetId = targetId;
      tState.appendPrefix = targetId ? ($("transcript-editor").value || "").trimEnd() : "";

      const res = await window.pywebview.api.start_recording(targetId);
      if (!res.ok) {
        tState.appendTargetId = null;
        tState.appendPrefix = "";
        MT.showToast(res.error || "Не удалось начать запись", "error");
        return;
      }
      setTranscriptMode("text");
      setRecordingUI(true, false);
      startStatusPolling();
    } else {
      stopStatusPolling();
      setRecordingUI(false);
      const res = await window.pywebview.api.stop_recording_and_transcribe(fromHotkey);
      if (!res.ok) {
        MT.showToast(res.error || "Ошибка остановки записи", "error");
      }
    }
  }

  async function handleRecordPause() {
    if (!tState.recording) return;
    const res = await window.pywebview.api.pause_recording();
    if (res.ok) {
      setRecordingUI(true, Boolean(res.paused));
    }
  }

  async function handleRecordCancel() {
    if (!tState.recording) return;
    stopStatusPolling();
    await window.pywebview.api.cancel_recording();
    if (tState.appendTargetId) {
      $("transcript-editor").value = tState.appendPrefix;
      updateWordStats(tState.appendPrefix);
    } else {
      $("transcript-editor").value = "";
      updateWordStats("");
    }
    tState.appendTargetId = null;
    tState.appendPrefix = "";
    setRecordingUI(false);
    MT.showToast("Запись отменена");
  }

  // ------------------------------------------------------------------
  // History & Transcript View
  // ------------------------------------------------------------------
  function renderHistory() {
    const query = ($("history-search").value || "").trim().toLowerCase();
    const list = $("history-list");
    const items = MT.state.history.filter((item) => {
      if (!query) return true;
      const speakerNames = Object.values(item.speakers || {}).join(" ").toLowerCase();
      return (
        (item.title || "").toLowerCase().includes(query) ||
        (item.text || "").toLowerCase().includes(query) ||
        speakerNames.includes(query)
      );
    });

    $("history-count").textContent = String(MT.state.history.length);
    list.innerHTML = "";

    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = query ? "Ничего не найдено" : "Пока нет расшифровок";
      list.appendChild(empty);
      return;
    }

    for (const item of items) {
      const row = document.createElement("div");
      row.className = `history-item${item.id === tState.activeItemId ? " active" : ""}`;
      const iconSvg =
        item.source_type === "file"
          ? '<svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>'
          : '<svg class="history-item-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/></svg>';

      row.innerHTML = `
        <div class="history-item-top">
          ${iconSvg}
          <span class="history-item-title"></span>
        </div>
        <div class="history-item-meta">
          <span class="history-item-date"></span>
          <span class="history-item-dur"></span>
        </div>
        <button class="history-delete" title="Удалить">
          <svg class="icon" style="width:14px;height:14px" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>
          </svg>
        </button>
      `;
      row.querySelector(".history-item-title").textContent = item.title || "Без названия";
      row.querySelector(".history-item-date").textContent = item.created_at || "";
      row.querySelector(".history-item-dur").textContent = MT.formatDuration(item.duration);

      row.addEventListener("click", (e) => {
        if (e.target.closest(".history-delete")) return;
        openHistoryItem(item.id);
      });

      row.querySelector(".history-delete").addEventListener("click", async (e) => {
        e.stopPropagation();
        const res = await window.pywebview.api.delete_history_item(item.id);
        if (res.ok) {
          MT.state.history = res.history || [];
          if (tState.activeItemId === item.id) {
            resetEditorToEmpty();
          } else {
            renderHistory();
          }
          MT.showToast("Удалено из истории");
        }
      });

      list.appendChild(row);
    }
  }

  function openHistoryItem(id, force = false) {
    if (!force && (tState.recording || tState.transcribing)) {
      MT.showToast("Дождись окончания текущей записи или расшифровки");
      return;
    }
    const item = MT.state.history.find((i) => i.id === id);
    if (!item) return;
    tState.activeItemId = item.id;
    renderHistory();

    $("transcript-title-input").value = item.title || "";
    $("transcript-editor").value = item.text || "";

    const metaParts = [];
    if (item.created_at) metaParts.push(item.created_at);
    if (item.duration) metaParts.push(MT.formatDuration(item.duration));
    const spkTotal = Object.keys(item.speakers || {}).length;
    if (spkTotal >= 2) metaParts.push(`Собеседников: ${spkTotal}`);
    if (item.language) metaParts.push(`Язык: ${item.language.toUpperCase()}`);
    if (item.device) metaParts.push(item.device.toUpperCase());
    $("transcript-meta-text").textContent = metaParts.join("  •  ");

    renderSpeakersBar(item);
    renderSegments(item.segments || [], item.speakers || {});
    updateWordStats(item.text || "");
    $("save-status").textContent = item.saved_path
      ? `Файл: ${item.saved_path}`
      : "Сохранено в истории";

    setTranscriptMode(tState.viewMode);
    updateIdleDockLabel();
  }

  function renderSpeakersBar(item) {
    const bar = $("speakers-bar");
    const list = $("speakers-list");
    if (!bar || !list) return;

    const speakers = item && item.speakers && typeof item.speakers === "object" ? item.speakers : {};
    const entries = Object.entries(speakers);
    if (!item || !entries.length) {
      bar.classList.add("hidden");
      list.innerHTML = "";
      return;
    }

    bar.classList.remove("hidden");
    list.innerHTML = "";

    const fitInputWidth = (input) => {
      const len = Math.max(8, Math.min(26, (input.value || "").length + 2));
      input.style.width = `${len}ch`;
    };

    for (const [speakerId, speakerName] of entries) {
      const chip = document.createElement("div");
      chip.className = "speaker-chip";

      const dot = document.createElement("span");
      dot.className = "speaker-dot";
      dot.style.background = getSpeakerColor(speakerId);

      const input = document.createElement("input");
      input.type = "text";
      input.className = "speaker-name-input";
      input.value = speakerName || speakerId;
      input.maxLength = 60;
      input.setAttribute("data-speaker-id", speakerId);
      input.title = "Введи имя и нажми Enter";
      fitInputWidth(input);

      const editIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      editIcon.setAttribute("class", "speaker-edit-icon");
      editIcon.setAttribute("viewBox", "0 0 24 24");
      editIcon.setAttribute("fill", "none");
      editIcon.setAttribute("stroke", "currentColor");
      editIcon.setAttribute("stroke-width", "1.8");
      editIcon.setAttribute("stroke-linecap", "round");
      editIcon.setAttribute("stroke-linejoin", "round");
      editIcon.innerHTML =
        '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>';

      let currentName = speakerName || speakerId;
      let cancelled = false;
      let saving = false;

      const commitRename = async () => {
        if (cancelled) {
          cancelled = false;
          return;
        }
        if (saving) return;
        const proposed = input.value.trim();
        if (proposed === currentName) {
          input.value = currentName;
          fitInputWidth(input);
          return;
        }
        saving = true;
        try {
          await flushAutosave();
          const res = await window.pywebview.api.rename_speaker(item.id, speakerId, proposed);
          if (res && res.ok && res.item) {
            const idx = MT.state.history.findIndex((i) => i.id === item.id);
            if (idx >= 0) MT.state.history[idx] = res.item;
            currentName = (res.item.speakers && res.item.speakers[speakerId]) || currentName;
            input.value = currentName;
            fitInputWidth(input);
            $("transcript-editor").value = res.item.text || "";
            updateWordStats(res.item.text || "");
            renderSegments(res.item.segments || [], res.item.speakers || {});
            renderHistory();
            if (!res.unchanged) {
              $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
              MT.showToast(`«${res.old_name}» → «${res.new_name}»`, "success");
            }
          } else {
            input.value = currentName;
            fitInputWidth(input);
            if (res && res.error) MT.showToast(res.error, "error");
          }
        } finally {
          saving = false;
        }
      };

      input.addEventListener("input", () => fitInputWidth(input));
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          commitRename();
          input.blur();
        } else if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          cancelled = true;
          input.value = currentName;
          fitInputWidth(input);
          input.blur();
        }
      });
      input.addEventListener("blur", commitRename);
      chip.addEventListener("click", (e) => {
        if (e.target !== input) {
          input.focus();
          input.select();
        }
      });

      chip.appendChild(dot);
      chip.appendChild(input);
      chip.appendChild(editIcon);
      list.appendChild(chip);
    }
  }

  function renderSegments(segments, speakers = {}) {
    const container = $("transcript-segments");
    container.innerHTML = "";
    if (!segments.length) {
      const empty = document.createElement("div");
      empty.className = "history-empty";
      empty.textContent = "Таймкоды для этой записи отсутствуют";
      container.appendChild(empty);
      return;
    }
    const spkMap = speakers || {};
    for (const seg of segments) {
      const row = document.createElement("div");
      row.className = "segment-row";
      const time = document.createElement("span");
      time.className = "segment-time";
      time.textContent = `${MT.formatDuration(seg.start)} - ${MT.formatDuration(seg.end)}`;
      row.appendChild(time);

      if (seg.speaker && spkMap[seg.speaker]) {
        const spkBadge = document.createElement("button");
        spkBadge.type = "button";
        spkBadge.className = "segment-speaker";
        spkBadge.title = "Нажми, чтобы переименовать собеседника";
        const dot = document.createElement("span");
        dot.className = "speaker-dot";
        dot.style.background = getSpeakerColor(seg.speaker);
        const lbl = document.createElement("span");
        lbl.textContent = spkMap[seg.speaker];
        spkBadge.appendChild(dot);
        spkBadge.appendChild(lbl);
        spkBadge.addEventListener("click", () => {
          const targetInput = document.querySelector(
            `.speaker-name-input[data-speaker-id="${seg.speaker}"]`
          );
          if (targetInput) {
            targetInput.focus();
            targetInput.select();
          }
        });
        row.appendChild(spkBadge);
      }

      const text = document.createElement("div");
      text.className = "segment-text";
      text.textContent = seg.text || "";
      row.appendChild(text);
      container.appendChild(row);
    }
  }

  function setTranscriptMode(mode) {
    tState.viewMode = mode;
    $("btn-mode-text").classList.toggle("active", mode === "text");
    $("btn-mode-segments").classList.toggle("active", mode === "segments");
    $("vt-transcript-surface").classList.toggle("hidden", mode !== "text");
    $("transcript-segments").classList.toggle("hidden", mode !== "segments");
  }

  function updateWordStats(text) {
    const words = MT.countWords(text);
    const chars = (text || "").length;
    $("word-stats").textContent = `${words} слов  •  ${chars} символов`;
  }

  async function flushAutosave() {
    if (!tState.activeItemId || !tState.saveTimer) return;
    clearTimeout(tState.saveTimer);
    tState.saveTimer = null;
    const id = tState.activeItemId;
    const text = $("transcript-editor").value;
    const title = $("transcript-title-input").value;
    const res = await window.pywebview.api.update_transcript(id, text, title);
    if (res.ok && res.item) {
      const idx = MT.state.history.findIndex((i) => i.id === id);
      if (idx >= 0) MT.state.history[idx] = res.item;
      renderHistory();
      $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
    }
  }

  function scheduleAutosave() {
    if (!tState.activeItemId) return;
    $("save-status").textContent = "Сохранение...";
    clearTimeout(tState.saveTimer);
    tState.saveTimer = setTimeout(() => {
      tState.saveTimer = null;
      const id = tState.activeItemId;
      if (!id) return;
      const text = $("transcript-editor").value;
      const title = $("transcript-title-input").value;
      window.pywebview.api.update_transcript(id, text, title).then((res) => {
        if (res.ok && res.item) {
          const idx = MT.state.history.findIndex((i) => i.id === id);
          if (idx >= 0) MT.state.history[idx] = res.item;
          renderHistory();
          $("save-status").textContent = `Сохранено в ${res.item.updated_at || ""}`;
        }
      });
    }, 450);
  }

  function bindEvents() {
    $("btn-new-session").addEventListener("click", resetEditorToEmpty);
    $("history-search").addEventListener("input", renderHistory);
    $("hw-indicator").addEventListener("click", () => window.pywebview.api.open_settings_window("engine"));

    $("btn-rec-main").addEventListener("click", () => handleRecordToggle(false));
    $("btn-rec-pause").addEventListener("click", handleRecordPause);
    $("btn-rec-cancel").addEventListener("click", handleRecordCancel);

    $("btn-pick-file").addEventListener("click", async () => {
      if (tState.recording) {
        MT.showToast("Сначала останови или отмени текущую запись", "error");
        return;
      }
      const res = await window.pywebview.api.pick_media_file();
      if (!res.ok && !res.cancelled) {
        MT.showToast(res.error || "Не удалось открыть файл", "error");
      }
    });

    $("btn-cancel-transcribe").addEventListener("click", async () => {
      await window.pywebview.api.cancel_transcription();
      $("progress-status").textContent = "Отмена...";
    });

    $("pill-diar").addEventListener("click", async () => {
      const next = MT.state.settings.diarization_enabled === false;
      await MT.patchSettings({ diarization_enabled: next });
      MT.showToast(
        next ? "Разделение по голосам включено" : "Разделение по голосам выключено"
      );
    });

    $("btn-mode-text").addEventListener("click", () => setTranscriptMode("text"));
    $("btn-mode-segments").addEventListener("click", () => setTranscriptMode("segments"));

    $("transcript-editor").addEventListener("input", (e) => {
      updateWordStats(e.target.value);
      scheduleAutosave();
    });
    $("transcript-title-input").addEventListener("input", scheduleAutosave);

    $("btn-copy-text").addEventListener("click", async () => {
      const text = $("transcript-editor").value || "";
      if (!text.trim()) return;
      let copied = false;
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (_) {
        const res = await window.pywebview.api.copy_to_clipboard(text);
        copied = Boolean(res && res.ok);
      }
      if (copied) MT.showToast("Текст скопирован", "success");
      else MT.showToast("Не удалось скопировать текст", "error");
    });

    $("btn-export-menu").addEventListener("click", (e) => {
      e.stopPropagation();
      $("export-dropdown").classList.toggle("hidden");
    });
    document.addEventListener("click", () => {
      $("export-dropdown").classList.add("hidden");
    });

    document.querySelectorAll("[data-export]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!tState.activeItemId) {
          MT.showToast("Сначала выбери или запиши расшифровку");
          return;
        }
        await flushAutosave();
        const kind = btn.getAttribute("data-export");
        let res;
        if (kind.startsWith("quick-")) {
          const raw = kind.replace("quick-", "");
          const forceTs = raw.endsWith("-ts") ? true : null;
          const fmt = raw.replace("-ts", "");
          res = await window.pywebview.api.save_to_default_folder(tState.activeItemId, fmt, forceTs);
          if (res.ok && res.item) {
            const idx = MT.state.history.findIndex((i) => i.id === tState.activeItemId);
            if (idx >= 0) MT.state.history[idx] = res.item;
            $("save-status").textContent = `Сохранено: ${res.path}`;
          }
        } else {
          const forceTs = kind.endsWith("-ts") ? true : null;
          const fmt = kind.replace("-ts", "");
          res = await window.pywebview.api.export_transcript(tState.activeItemId, fmt, forceTs);
        }
        if (res && res.ok) MT.showToast("Файл сохранён", "success");
        else if (res && !res.cancelled) MT.showToast(res.error || "Ошибка сохранения", "error");
      });
    });
  }

  function onBackendEvent(eventName, payload) {
    if (eventName === "apply_replacements_now") {
      if (tState.recording || tState.transcribing) return;
      const rules = MT.state.settings.word_replacements || [];
      let text = $("transcript-editor").value || "";
      if (!rules.length || !text) return;
      for (const r of rules) {
        if (!r.find) continue;
        const escaped = r.find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        text = text.replace(new RegExp(escaped, "gi"), () => r.replace || "");
      }
      $("transcript-editor").value = text;
      updateWordStats(text);
      scheduleAutosave();
      MT.showToast("Замены применены к тексту", "success");
      return;
    }

    if (eventName === "live_state") {
      if (!tState.recording || tState.paused) return;
      if (payload.busy) setShimmer(true, payload.message || "Расшифровываю...");
      else setShimmer(true, "Слушаю...");
      return;
    }

    if (eventName === "live_transcript") {
      if (!tState.recording) return;
      const chunk = (payload.text || "").trim();
      if (!chunk) return;
      const combined = tState.appendPrefix ? `${tState.appendPrefix} ${chunk}` : chunk;
      const editor = $("transcript-editor");
      editor.value = combined;
      editor.scrollTop = editor.scrollHeight;
      updateWordStats(combined);
      $("save-status").textContent = "В реальном времени";
      return;
    }

    if (eventName === "transcribe_start") {
      tState.transcribing = true;
      updateTabActivity();
      const isAppend = Boolean(payload.append_to_id);
      if (!isAppend) {
        tState.activeItemId = null;
        tState.appendPrefix = "";
        renderSpeakersBar(null);
        renderHistory();
        $("transcript-title-input").value = payload.title || "";
        if (!MT.state.settings.realtime_enabled) {
          $("transcript-editor").value = "";
        }
      }
      $("progress-title").textContent = isAppend
        ? "Финальная дозапись..."
        : payload.title || "Расшифровка...";
      $("progress-status").textContent = "Уточнение текста...";
      $("progress-bar-fill").style.width = "10%";
      $("progress-banner").classList.remove("hidden");
      $("transcript-meta-text").textContent = "Обработка...";
      setTranscriptMode("text");
      setShimmer(true, isAppend ? "Уточняю дозаписанный текст..." : "Расшифровываю...");
      return;
    }

    if (eventName === "transcribe_status") {
      const msg = payload.message || "";
      $("progress-status").textContent = msg;
      if (msg) setShimmer(true, msg);
      return;
    }

    if (eventName === "transcribe_progress") {
      const pct = Math.max(10, Math.min(99, Math.round((payload.progress || 0) * 100)));
      $("progress-bar-fill").style.width = `${pct}%`;
      $("progress-status").textContent = `Расшифровка... ${pct}%`;
      setShimmer(true, `Расшифровываю... ${pct}%`);
      if (payload.partial_text) {
        const prefix = payload.append_to_id ? tState.appendPrefix : "";
        const combined = prefix ? `${prefix} ${payload.partial_text}` : payload.partial_text;
        const editor = $("transcript-editor");
        editor.value = combined;
        editor.scrollTop = editor.scrollHeight;
        updateWordStats(combined);
      }
      return;
    }

    if (eventName === "transcribe_done") {
      tState.transcribing = false;
      updateTabActivity();
      const item = payload.item;
      $("progress-banner").classList.add("hidden");
      setShimmer(false);
      tState.appendTargetId = null;
      tState.appendPrefix = "";
      if (item) {
        if (payload.updated) {
          const idx = MT.state.history.findIndex((i) => i.id === item.id);
          if (idx >= 0) MT.state.history[idx] = item;
          else MT.state.history.unshift(item);
          openHistoryItem(item.id, true);
          MT.showToast("Текст дополнен", "success");
        } else {
          MT.state.history.unshift(item);
          openHistoryItem(item.id, true);
          MT.showToast("Готово, можно копировать", "success");
        }
      }
      return;
    }

    if (eventName === "transcribe_error") {
      tState.transcribing = false;
      updateTabActivity();
      $("progress-banner").classList.add("hidden");
      setShimmer(false);
      tState.appendTargetId = null;
      tState.appendPrefix = "";
      MT.showToast(payload.error || "Ошибка расшифровки", "error");
      return;
    }

    if (eventName === "hotkey_start") {
      if (!tState.recording) handleRecordToggle(true);
      return;
    }

    if (eventName === "hotkey_stop") {
      if (tState.recording) handleRecordToggle(true);
    }
  }

  MT.modules.transcriber = {
    init() {
      bindEvents();
      updateHeaderPills();
      renderHistory();

      const hwPill = $("hw-indicator");
      if (MT.state.hardware.cuda_available) {
        hwPill.classList.add("cuda");
        $("hw-label").textContent = "CUDA GPU готов";
      } else {
        hwPill.classList.add("cpu");
        $("hw-label").textContent = "Режим CPU";
      }

      drawWaveform(new Array(56).fill(0));
    },
    onSettingsUpdated() {
      updateHeaderPills();
    },
    onActivated() {
      if (!tState.recording) {
        requestAnimationFrame(() => drawWaveform(new Array(56).fill(0)));
      }
    },
    onBackendEvent,
  };
})();
