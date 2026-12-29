# Полный аудит проекта MultiTool

Дата обновления: 2026-12-29.
Базовые проверки на момент аудита:
- `.\.venv\Scripts\python.exe -m compileall -q app tests`: OK (0 ошибок)
- `node --check app/web/*.js` + inline JS `app/web/miniapp.html`: OK (6/6 + Mini App)
- `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`: 92/92 OK
- Статические проверки DOM/CSS/API: дубликатов `id` в `index.html` и `miniapp.html` нет, все ссылки JS -> HTML ID, `label[for]`, `aria-*`, CSS-переменные и `_JS_EXPOSED_METHODS` совпадают.

Сводка по дефектам аудита:
- **Раунд 3 (2026-12-29, Drag & Drop + полный аудит всех 5 инструментов, Kandinsky, Neural Render SDXL, Stats, Power Timer):** все найденные баги (включая критическое зависание Drag & Drop в WebView2) исправлены (0 открытых).
- **Раунд 2 (2026-12-28):** 76/76 пунктов закрыты (0 P0, 0 P1, 0 P2, 0 P3 открытых).
- **Раунд 1 (архив):** 88/88 пунктов закрыты.

---

## Исправления Раунда 3 (2026-12-29)

- [x] **R3-P0-1 [Ядро / Drag & Drop] Мёртвое зависание окна при перетаскивании файлов (WebView2 DOM serialization storm)**
  - Файлы: `app/main.py`, `app/web/app.js`, `app/web/styles.css`, `app/api.py`, `app/web/upscaler.js`, `app/web/converter.js`, `app/web/transcriber.js`.
  - Причина: `window.dom.document.events.dragover += DOMEventHandler(...)` и `drop` в `pywebview` вызывали `pywebview.domJSON.toJSON(document)` на каждом тике `dragover` (60-120 раз/сек), сериализуя весь DOM (2200+ строк HTML) в многомегабайтный JSON на UI-потоке WebView2/WinForms; кроме того, незаблокированный `dragstart` на `<img>` провоцировал OLE `DoDragDrop`, а `.drag-overlay-box` без `pointer-events: none` ломал счётчик `dragDepth`.
  - Исправление: удалены `pywebview` DOM-обработчики `dragover`/`drop`; переведено на прямой нативный канал WebView2 `window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", files)` -> `WebMessageReceived` в `app/main.py` с обработкой в фоновом потоке `MultiTool-DropHandler`; добавлена глобальная блокировка `dragstart` и `-webkit-user-drag: none` на `img`, защита `#settings` от навигации при drop, `pointer-events: none` на `.drag-overlay-box`, `z-index: 98`, UNC-фильтр, проверка `is_batch_running()` в Апскейлере и `is_busy()` при кросс-табовом drop в Конвертер.
- [x] **R3-P1-1 [Окна / Win32]** `app/window_utils.py`: заданы 64-битные `argtypes`/`restype` для `user32.PostMessageW`, кэширование одной пары `(hicon_big, hicon_small)` на процесс.
- [x] **R3-P1-2 [Питание ПК / RenderService]** `app/services/render_service.py`: сериализация под `_power_lock`, проверка `self._sleep_timer is not t` в `_do_sleep`, сброс UI при ошибке перепланирования, повтор после `cancel_pc_shutdown()`, планирование сна до отправки Telegram-кнопки «Отмена».
- [x] **R3-P1-3 [Ядро / API]** `app/api.py`: `save_settings` перенесён под `_state_lock` (закрыта потеря обновлений при конкурентных `update_settings`), `_tg_config_lock` сериализует `_configure_telegram_bot` и `telegram_detect_chat_id`, в `shutdown()` транскрибер останавливается до `_tg_bot`.
- [x] **R3-P1-4 [Апскейлер / Neural Render SDXL & Kandinsky]** `app/services/neural_filter_worker.py`, `app/services/kandinsky_worker.py`, `app/services/upscaler_service.py`, `app/services/face_restorer.py`: `variant="fp16"` для CPU-загрузки, защита `steps * strength >= 2`, edge-padding для узких/панорамных картинок без искажения пропорций, изоляция `sys.stdout` (`_PROTO_OUT`) от логов библиотек, выгрузка `_face_restorer` перед запуском PyTorch-воркеров, безопасная отмена без закрытия чужих `TextIOWrapper`, проверка `accelerate`, `Image.MAX_IMAGE_PIXELS = 300_000_000`, ROI uint8-блендинг в `FaceRestorer` (~16x меньше RAM), in-place нормализация в `upscale_rgb_tiled`, убийство воркеров и закрытие `_worker_job` в `shutdown()`, авто-восстановление при GPU OOM (`tile_size` пополам -> CPU fallback), проверка `_file_installed` перед `"ready"`, корректный `ort_gpu_provider` для DirectML.
- [x] **R3-P2-1 [Конфиг / История / Статистика / Сервисы]** `app/config.py`, `app/media_utils.py`, `app/services/stats_service.py`, `app/services/viewer_service.py`, `app/services/converter_service.py`, `app/services/transcriber_service.py`, `app/render_engine.py`, `app/telegram_bot.py`, `app/webapp_server.py`: защита sidecar от удаления при ошибке чтения (`None`), безопасный парсинг `None`-таймкодов и non-dict сегментов в `build_export_content`, `copy.deepcopy(DEFAULT_SETTINGS)`, `math.isfinite` в `StatsService`, `is_hdr` в `probe_image_metadata`, `allow=False` в `ViewerService.load_sequence` (не вытесняет `_allowed_files`), `libvpx-vp9` альфа-постеры, счётчик `_model_dl_active_count` и лимит RAM для GIF/WebP анимаций (512 МБ / 600 кадров), клэмп `src_fps`, UNC/empty проверки во всех `inspect_*`, `_starting_rec` против TOCTOU PortAudio, `stop_event` в `transcribe_external_file`, Job Object для `inspect_blend_file`, чистка `tg_exp_*`, поддержка `restart` в `/api/power` и подписи кнопки отмены в Telegram.
- [x] **R3-P2-2 [Фронтенд и Mini App]** `app/web/app.js`, `app/web/render.js`, `app/web/transcriber.js`, `app/web/viewer.js`, `app/web/converter.js`, `app/web/upscaler.js`, `app/web/miniapp.html`: `try/catch` откаты во всех `patchSettings` и `*_start_*` (исключена вечная блокировка кнопок), точечные патчи в `render.js`, `inFlightSave` и проверка `activeItemId` в `transcriber.js`, пропорциональный `getDiffCanvas` + `e.code` хоткеи + ошибка кадра Flipbook в `viewer.js`, `player.onerror = null` + in-place выделение строк и прогресс аудио в `converter.js`, двусторонний `clipPath` шторки + in-place прогресс моделей + валидация seed в `upscaler.js`, `timeoutMs: 95000`, блок двойного клика отправки превью, защита слайдеров при драге, кнопка «Вверх» и текст `restart` в `miniapp.html`.

---

## Закрытые дефекты (Раунд 2, 2026-12-28)

### P0 - Критические (3)

- [x] **P0-1 [Ядро / Event Pump] Потеря финальных и пофайловых событий из-за слепого коалесцинга в `WindowEventDispatcher`**
  - Файл: `app/window_utils.py:732-742, 809-816` (`_COALESCIBLE_EVENTS`, `WindowEventDispatcher.enqueue`), `app/web/upscaler.js:953-990`, `app/web/converter.js:1554-1580, 1656-1680`.
  - Суть: `upscaler_progress`, `upscaler_model_progress`, `converter_batch_progress`, `converter_audio_progress` и `converter_model_progress` коалесцируются строго по ключу `(window, event_name)`. При пакетной обработке событие старта следующего файла (`file_status: "processing"`) вытесняет из очереди ещё не доставленное финальное событие предыдущего файла (`file_status: "done"` / `"error"` с `out_path`, `out_preview_url`, `out_media_url`, `suggested_name`), а при параллельной загрузке моделей тик одной модели вытесняет `"ready"` / `"error"` другой. Обработчики `upscaler_done`, `converter_batch_done` и `converter_audio_done` не восстанавливают состояние файлов из `payload.results`.
  - Воспроизведение: запустить пакет из 5+ небольших фото в Апскейлере (режим «Вручную») или Конвертере (или скачать 2 модели параллельно). Часть файлов навсегда остаётся в статусе «В работе...» без превью и кнопки «Скачать».
  - Исправление: коалесцировать только промежуточные тики прогресса (`file_status == "processing"` / `status == "downloading"`) и учитывать ключ сущности (`file_index` / `model_id`), никогда не вытесняя терминальные события (`done`, `error`, `ready`, `cancelled`); дополнительно синхронизировать элементы очереди из `payload.results` в `*_done`.

- [x] **P0-2 [Диктовка / Win32] Усечение 64-битных Win32-хэндлов до `c_int` в `DictationHUD`**
  - Файл: `app/dictation_hud.py:219-250, 272-278, 454-464, 502` (`DictationHUD._run_win32_loop`, `_paint`).
  - Суть: вызовы `kernel32.GetModuleHandleW`, `user32.CreateWindowExW`, `user32.BeginPaint`, `gdi32.CreateCompatibleDC`, `gdi32.CreateCompatibleBitmap` и сопутствующие Win32/GDI-функции выполняются без объявления `argtypes`/`restype`, поэтому `ctypes` обрезает возвращаемый 64-битный адрес/хэндл до знакового 32-битного `c_int`. На 64-битном Windows `GetModuleHandleW(None)` возвращает отрицательное число, которое при записи в `WNDCLASSEXW.hInstance` расширяется знаком (`0xffffffff...`), что ломает совпадение `hInstance` в `CreateWindowExW`/`UnregisterClassW` и GDI-операции при установленном 31-м бите хэндла.
  - Воспроизведение: запуск на 64-битном Python (`.venv`) - `kernel32.GetModuleHandleW(None)` возвращает отрицательный `int`, превращая `HINSTANCE` в невалидный адрес.
  - Исправление: явно задать `argtypes` и `restype` (`wintypes.HMODULE`, `wintypes.HWND`, `wintypes.HDC`, `wintypes.HBITMAP`, `wintypes.BOOL` и т.д.) для всех используемых Win32/GDI-функций в `app/dictation_hud.py`.

- [x] **P0-3 [Апскейлер] AB-BA deadlock и гонка `_batch_running` в `UpscalerService.delete_model`**
  - Файл: `app/services/upscaler_service.py:800-814` (`delete_model`), `593-622` (`unload_model`, `unload_if_idle`), `854-880, 1044` (`_ensure_session`, `start_batch._worker`).
  - Суть: `unload_model`, `unload_if_idle` и `_worker` захватывают блокировки в порядке `_infer_lock -> _lock`. В `delete_model` проверка `self._batch_running` идёт вне `_lock` (TOCTOU), затем захватывается `_lock` и внутри вызывается `self.unload_model()`, который ждёт `_infer_lock`. При пересечении с таймером `unload_if_idle()` или стартом батча возникает взаимная блокировка, замораживающая API-поток и воркер.
  - Воспроизведение: удалить установленную модель в момент срабатывания 5-минутного `_idle_timer` или старта батча.
  - Исправление: соблюдать единый порядок блокировок `_infer_lock -> _lock` (проверку `_batch_running`, проверку `_session_key` и выгрузку делать под `_infer_lock`, затем `_lock`, либо вызывать `unload_model()` строго вне `_lock`).

---

### P1 - Высокий приоритет (26)

#### Blender Рендер (3)

- [x] **P1-1 [Рендер] Дедлок паузы между сценами при рендере видеоформата (`FFMPEG`/`AVI`)**
  - Файл: `app/render_engine.py:222, 381-403, 500, 553-560` (`toggle_pause`, `_run_worker`).
  - Суть: если запросить паузу в первые секунды запуска Blender до события `@@RQ@@ scene_start`, `pause_requested` становится `True` и пишется `pause.flag`. При получении `scene_start` с видеоформатом `_current_is_video` становится `True`, но `pause_requested` и `pause.flag` не сбрасываются. Отменить паузу нельзя (`toggle_pause` возвращает ошибку для видео), а при переходе к следующей сцене `_current_is_video` сбрасывается только на строке 500 (после цикла паузы 381-403): очередь намертво встаёт на паузу без возможности продолжения.
  - Воспроизведение: запустить очередь из 2 сцен с `output_format = FFMPEG_MP4` и нажать «Пауза» в первые 1-2 секунды запуска Blender.
  - Исправление: при `is_vid == True` в `scene_start` сбрасывать `_pause_requested = False`, `_paused = False`, удалять `pause.flag` и эмитить `render_pause_changed`; дополнительно сбрасывать `_current_is_video = False` сразу после завершения процесса сцены (до цикла паузы следующей сцены).

- [x] **P1-2 [Рендер / Telegram] Ошибка ветки `elif` для `on_render_finished()` при `after_finish == "sleep"` и `"shutdown"`**
  - Файл: `app/services/render_service.py:222-238, 487-490, 552-558` (`_on_queue_done`, `cancel_pc_shutdown_action`).
  - Суть: `self._api._tg_bot.on_render_finished()` вызывается в `elif` от `will_sleep`. При `will_sleep == True` отложенные голосовые Telegram (`_whisper_deferred`) не запускаются никогда (даже если пользователь отменил сон). При `will_shutdown == True` ветка `elif` наоборот срабатывает и запускает тяжёлую расшифровку Whisper во время 60-секундного отсчёта выключения ПК.
  - Воспроизведение: отложить голосовое в Telegram во время рендера при `after_finish = sleep` -> отменить сон -> голосовое остаётся в `_whisper_deferred` навсегда; при `after_finish = shutdown` расшифровка стартует перед выключением ПК.
  - Исправление: вызывать `on_render_finished()` только при `not will_sleep and not will_shutdown`, а также вызывать `on_render_finished()` из `cancel_pc_shutdown_action()` после отмены сна/выключения.

- [x] **P1-3 [Рендер] TOCTOU-гонка между `start_render`, `render_specific_frames` и `load_blend_project`**
  - Файл: `app/services/render_service.py:340, 567-619, 655-715` (`load_blend_project`, `start_render`, `render_specific_frames`).
  - Суть: проверки `is_inspecting()` и `running` выполняются без общей блокировки; до захвата `self._runner._lock` уже изменяются `_active_project_path`, `projects.json` и `settings.json`, и выгружаются модели. Параллельные вызовы (UI + Telegram/Mini App) или одновременный `load_blend_project` могут перезаписать состояние проекта или запустить инспекцию параллельно с рендером.
  - Воспроизведение: одновременно запустить рендер из UI и Mini App, либо загрузить `.blend` во время выгрузки Whisper/Upscaler перед стартом рендера.
  - Исправление: синхронизировать переход состояний инспекции и старта рендера под общим `_lock` (например, флагом `_starting_render`), выполняя мутации проекта/настроек только после эксклюзивного резервирования запуска.

#### Аудио в текст, запись, хоткеи и диктовка (9)

- [x] **P1-4 [Транскрибер] Новая запись при открытом элементе истории портит/обнуляет старую запись при отмене или ошибке**
  - Файл: `app/web/transcriber.js:211-274, 863-875` (`handleRecordToggle`, `handleRecordCancel`, `onBackendEvent("live_transcript")`).
  - Суть: при старте новой записи (`forceNewRecording` или фоновый хоткей с другой вкладки) `tState.appendTargetId` ставится в `null`, но `tState.activeItemId` остаётся указывать на открытую ранее запись. `live_transcript` перезаписывает `#transcript-editor`, а `handleRecordCancel()` обнуляет поле редактора при старом `activeItemId`, после чего автосохранение затирает старую расшифровку и файл на диске пустым текстом. При ошибке `stop_recording_and_transcribe` также не восстанавливается состояние и не сбрасываются `appendTargetId`/`appendPrefix`.
  - Воспроизведение: открыть сохранённую расшифровку -> переключить чип «Дозапись» на «Новая» -> записать 2 сек -> нажать Отмена -> редактор пуст, `activeItemId` старый.
  - Исправление: при старте не-дозаписи сбрасывать `tState.activeItemId = null` (или сохранять `prevActiveItemId` и восстанавливать элемент при отмене/ошибке), а также корректно откатывать состояние при `!res.ok` у `stop_recording_and_transcribe`.

- [x] **P1-5 [Транскрибер / Telegram] `transcribe_external_file` и `is_busy` игнорируют `_stopping_rec` - риск потери WAV-записи микрофона**
  - Файл: `app/services/transcriber_service.py:161-165, 469-491, 735-741` (`is_busy`, `stop_recording_and_transcribe`, `transcribe_external_file`).
  - Суть: в `stop_recording_and_transcribe()` сначала выставляется `_stopping_rec = True`, затем `stop_and_save()` переводит `recording = False` и сохраняет WAV, и только после этого `_start_transcription_job()` ставит `_transcribing = True`. Цикл ожидания в `transcribe_external_file()` не проверяет `not self._stopping_rec`, перехватывает `_transcribing = True`, после чего `stop_recording_and_transcribe()` получает отказ и удаляет (`wav_path.unlink`) записанный WAV пользователя. `is_busy()` также не включает `_stopping_rec`, открывая окно для `clear_temp_recordings()`/`unload_if_idle()`.
  - Воспроизведение: во время записи с микрофона отправить голосовое в Telegram-бот, затем остановить десктопную запись - в момент ресемплинга WAV Telegram перехватывает движок и десктопная запись удаляется.
  - Исправление: добавить `self._stopping_rec` в `is_busy()` и `not self._stopping_rec` в `transcribe_external_file()`, а переход `_stopping_rec -> _transcribing` выполнять атомарно под `self._lock`.

- [x] **P1-6 [Транскрибер / Диктовка] Отсутствуют проверки `_dictation_active` и `_dictation_transcribing` в методах записи и расшифровки**
  - Файл: `app/services/transcriber_service.py:422-429, 460-467, 493-500, 881-887` (`start_recording`, `cancel_recording`, `transcribe_file_path`, `_start_transcription_job`).
  - Суть: перечисленные методы не проверяют `_dictation_active` / `_dictation_transcribing` (а `transcribe_file_path` и `_stopping_rec`). Пока диктовка распознаётся, можно запустить расшифровку файла или обычную запись, параллельно дёргая общий `self._engine._cancel_event`, а `cancel_recording()` во время активной диктовки останавливает `AudioRecorder`, оставляя `_dictation_active=True`, глобальный `Esc` и HUD зависшими.
  - Воспроизведение: закончить диктовку на CPU и сразу перетащить аудиофайл в окно MultiTool.
  - Исправление: проверять `_dictation_active` и `_dictation_transcribing` (плюс `_stopping_rec`) во всех точках входа `start_recording`, `cancel_recording`, `transcribe_file_path`, `_start_transcription_job`.

- [x] **P1-7 [Транскрибер] Застревание на CPU навсегда после временного CUDA-fallback при загрузке модели**
  - Файл: `app/transcriber.py:312-366` (`WhisperEngine._ensure_model`).
  - Суть: при ошибке загрузки модели на CUDA (например, занята VRAM) `_ensure_model` переходит на CPU, ставит 120-секундный cooldown и записывает `self._requested_key = req_key`. После окончания cooldown проверка `self._loaded_key == key or self._requested_key == req_key` (строка 325) всё равно возвращает `True` из-за второго условия, навсегда возвращая CPU-модель до полной выгрузки.
  - Воспроизведение: запустить расшифровку при нехватке VRAM -> освободить VRAM -> подождать >120 сек (меньше 300 сек) -> следующая расшифровка снова идёт на CPU.
  - Исправление: убрать `or self._requested_key == req_key` из строки 325 (проверять только `self._loaded_key == key`), а в `_resolve_device_and_compute` учитывать cooldown и для `device == "cuda"`.

- [x] **P1-8 [Диктовка / HUD] Режим `dictation_hud_position = "hidden"` всё равно показывает HUD на этапах распознавания и статуса**
  - Файл: `app/dictation_hud.py:39, 74-132` (`show_recording`, `show_transcribing`, `show_status`).
  - Суть: в `show_recording()` при `position == "hidden"` происходит ранний `return` до обновления `self._position = "hidden"`. Позднее `show_transcribing()` и `show_status()` проверяют `self._position`, видят дефолтное `"bottom"` и отображают окно HUD.
  - Воспроизведение: выставить «Положение HUD: Скрыть» и продиктовать фразу - после остановки появляется плашка «Распознавание...» и статусные уведомления.
  - Исправление: обновлять `self._position = "hidden"` под `self._lock` перед `self.hide(); return`.

- [x] **P1-9 [Диктовка / Win32] Проверка UIPI-прав выполняется для старого окна вместо текущего активного окна**
  - Файл: `app/window_utils.py:536-556` (`paste_text_to_active_window`), `app/services/transcriber_service.py:538, 681`.
  - Суть: `toggle_dictation` сохраняет `fg_hwnd` в момент старта диктовки, а `paste_text_to_active_window` проверяет `is_window_elevated(target_hwnd)`, хотя `SendInput` всегда отправляет `Ctrl+V` в текущее окно фокуса. Переключение из обычного окна в окно от имени Администратора приводит к тихой потере текста (UIPI дропает `Ctrl+V`, а таймер через 0.25 сек возвращает старый буфер); обратное переключение ложно отказывается вставлять текст.
  - Воспроизведение: начать диктовку в браузере, кликнуть в PowerShell (Администратор), остановить диктовку -> текст потерян.
  - Исправление: проверять `is_window_elevated()` на `cur_fg = get_foreground_window()` (с fallback на `target_hwnd` только при `cur_fg == 0`).

- [x] **P1-10 [Запись аудио] Гонка публикации и старта `sd.InputStream` в `AudioRecorder.start`**
  - Файл: `app/audio_recorder.py:163-226` (`AudioRecorder.start`).
  - Суть: `self._stream = stream` сохраняется под `self._lock`, а `stream.start()` вызывается уже вне лока. Параллельный `cancel()`/`stop` успевает закрыть поток -> `stream.start()` бросает `PortAudioError`, fallback не проверяет `self._recording` и может перезаписать/утечь открытый `InputStream` уже новой записи.
  - Воспроизведение: быстро запустить и отменить/перезапустить запись во время инициализации PortAudio.
  - Исправление: добавить отдельный `self._lifecycle_lock` (не используемый в realtime `_callback`) для сериализации `start`/`cancel`/`stop_and_*` и проверять `if not self._recording: return` перед fallback.

- [x] **P1-11 [Хоткеи] Взаимная блокировка `HotkeyManager._lock` и `Thread.join()` при смене настроек во время диктовки**
  - Файл: `app/hotkey_manager.py:249-262, 317-320, 462-475` (`_Win32HotkeyThread._run`, `configure_all`, `set_dictation_cancel_active`, `_stop_unlocked`).
  - Суть: `_Win32HotkeyThread` вызывает `toggle_dictation`/`cancel_dictation` синхронно на потоке цикла сообщений, а они вызывают `set_dictation_cancel_active()`, берущий `_lock`. Одновременно `configure_all()` держит `_lock` и вызывает `_thread.join(1.5)` -> зависание на 1.5 сек и ошибочная регистрация `VK_ESCAPE` на новом listener.
  - Воспроизведение: нажать хоткей диктовки одновременно с сохранением настроек хоткеев.
  - Исправление: выполнять коллбеки хоткеев в отдельном рабочем потоке и/или освобождать `_lock` перед `old_listener.stop()`/`join()`.

- [x] **P1-12 [Транскрибер / История] `save_history()` обрезает только локальную копию списка, оставляя `self._history` > 300 при удалённых sidecar**
  - Файл: `app/config.py:659-666` (`save_history`), `app/services/transcriber_service.py:662, 848, 1043`.
  - Суть: `items = items[:MAX_HISTORY_ITEMS]` перепривязывает локальный параметр, не изменяя `self._history` вызывающего сервиса, хотя sidecar-файлы для вытесненных элементов уже удалены. Вытесненные записи остаются в памяти и UI до перезапуска, их правки теряются, а при удалении новых записей старые возвращаются в `history.json` без сегментов.
  - Воспроизведение: при 300 записях добавить 301-ю и попытаться редактировать или открыть 301-ю.
  - Исправление: обрезать список на месте (`del items[MAX_HISTORY_ITEMS:]`) под `_lock` и обрезать `MT.state.history` до 300 в `transcriber.js`.

#### Апскейлер и восстановление лиц (8)

- [x] **P1-13 [Апскейлер] Падение `RealESRGAN x2plus` на любых изображениях/тайлах с нечётной шириной или высотой**
  - Файл: `app/services/upscaler_service.py:884-917` (`_make_session_runner`).
  - Суть: модель `2x-realesrgan-x2plus.onnx` использует `pixel_unshuffle(2)` и требует чётные `H` и `W`. При подаче нечётного тайла (проверено на `(1, 3, 32, 33)`) ORT падает с `RUNTIME_EXCEPTION` на узле `/model/Reshape`. `_make_session_runner` дополняет размеры только при статических `fixed_h`/`fixed_w`.
  - Воспроизведение: апскейлить моделью `RealESRGAN x2plus` картинку размером меньше тайла с нечётной стороной (например, `401x300` или `511x511`).
  - Исправление: в `_make_session_runner` при динамических осях дополнять нечётные `th % 2` / `tw % 2` через `np.pad(..., mode="edge")` и обрезать выход до `th * scale, tw * scale`.

- [x] **P1-14 [Апскейлер] Cache-hit в `_ensure_session` на CPU возвращает `"cpu"` вместо `"CPUExecutionProvider"` (ломает FaceRestorer и размер тайла)**
  - Файл: `app/services/upscaler_service.py:841-881, 1045-1052` (`_ensure_session`, `start_batch._worker`).
  - Суть: на 2-м запуске в CPU-режиме cache-hit возвращает `(self._session, "cpu")`. Проверка `is_gpu = active_provider != "CPUExecutionProvider"` даёт `True`, из-за чего тайл на CPU вырастает до 512px, а в `FaceRestorer` передаётся `["cpu", "CPUExecutionProvider"]`, что вызывает `EP Error Unknown Provider Type: cpu` в ORT 1.23. При тихом fallback ORT с CUDA на CPU кэш также ошибочно хранит `"CUDAExecutionProvider"`.
  - Воспроизведение: дважды подряд запустить апскейл на CPU с включённым восстановлением лиц в пределах 5 минут.
  - Исправление: хранить `self._actual_provider = sess.get_providers()[0]` и возвращать его на cache-hit.

- [x] **P1-15 [Апскейлер] `startBatch` удаляет staged-файлы до успешного старта + асинхронная гонка блокирует кнопку Старт**
  - Файл: `app/web/upscaler.js:708-745` (`startBatch`).
  - Суть: `upscaler_clear_staged` вызывается до `upscaler_start_batch`: при отказе (например, `render_busy`) предыдущие готовые результаты уже удалены с диска. Кроме того, `setRunningUI(true)` и сброс статусов очереди идут ПОСЛЕ `await`: двойной клик или быстрый `upscaler_done` до возврата промиса перезаписывают прогресс и оставляют кнопку Старт навсегда отключённой.
  - Воспроизведение: завершить батч в ручном режиме, запустить рендер Blender, нажать «Запустить апскейл» -> старые кнопки «Скачать» перестают работать.
  - Исправление: ввести флаг `starting` до `await`, удалять старые staged-файлы только после `res.ok`, отслеживать `batch_id` (или включать `running` до `await` с откатом на `!res.ok`).

- [x] **P1-16 [Апскейлер] `upscaler_progress` индексирует очередь по `file_index`, который сдвигается при отсутствующих файлах**
  - Файл: `app/services/upscaler_service.py:989` (`start_batch`), `app/web/upscaler.js:928-950` (`onBackendEvent`).
  - Суть: `start_batch` отфильтровывает несуществующие файлы в `clean_files`, сдвигая `file_index`, а `upscaler.js` обновляет `uState.queue[payload.file_index]`, игнорируя `payload.file_path`.
  - Воспроизведение: добавить `A.png` и `B.png`, удалить `A.png` с диска, запустить батч -> результат `B.png` записывается в строку `A.png`.
  - Исправление: искать элемент очереди в `upscaler.js` по `payload.file_path.toLowerCase()` (с fallback на `file_index`), а на бэкенде сообщать об отсутствующих файлах как об ошибке элемента.

- [x] **P1-17 [Апскейлер] Тихая перезапись одноимённых выходных файлов и тихий fallback при пустом `custom_dir`**
  - Файл: `app/services/upscaler_service.py:1195-1210` (`start_batch._worker`), `app/web/upscaler.js:689-706`.
  - Суть: цикл дедупликации проверяет только совпадение с исходником (`out_path.resolve() == src_path.resolve()`), поэтому `dirA/tex.png` и `dirB/tex.png` в `custom_dir` (или `a.jpg` + `a.png` -> PNG) перезаписывают друг друга. При `output_mode == "custom_dir"` и пустом `output_dir` файлы молча пишутся рядом с исходниками.
  - Воспроизведение: добавить два `tex.png` из разных папок, выбрать `custom_dir` и запустить батч.
  - Исправление: валидировать непустой `output_dir` при `custom_dir` и уникализировать `out_path` при `out_path.exists()` (как в `save_all_staged_to_dir`).

- [x] **P1-18 [Апскейлер] Гонка удаления и параллельной загрузки общей модели `retinaface_10g.onnx`**
  - Файл: `app/services/upscaler_service.py:736-785, 800-827` (`download_model`, `delete_model`).
  - Суть: `delete_model` не проверяет `self._downloads` и может удалить `retinaface_10g.onnx` пока скачивается вторая модель лиц; параллельный запуск загрузки `codeformer` и `gfpgan_14` одновременно скачивает `retinaface_10g.onnx` с гонкой на `tmp.replace(dest)`.
  - Воспроизведение: при установленном `codeformer` начать загрузку `gfpgan_14` и сразу удалить `codeformer` -> `gfpgan_14` шлёт «готово», но остаётся неустановленным.
  - Исправление: запрещать удаление модели из `_downloads` и не удалять `retinaface_10g.onnx`, пока в `_downloads` есть любая face-модель; сериализовать скачивание по имени файла.

- [x] **P1-19 [Апскейлер] Карточка модели застревает на «0%» при быстрой ошибке сети; рассинхрон выбора базовой модели**
  - Файл: `app/web/upscaler.js:158-174, 252-268` (`renderModelsList`, `renderFaceModelsGrid`).
  - Суть: ветка `else` после `await upscaler_download_model()` безусловно ставит `{ status: "downloading", percent: 0 }`, перезатирая уже пришедшее событие `error` (или пустой `res`), из-за чего карточка навсегда висит на `0%`. В строке 160 `uState.selectedModelId` присваивается напрямую вместо `selectBaseModel(m.id)`.
  - Воспроизведение: отключить интернет и нажать «Скачать» на любой модели.
  - Исправление: явно проверять `else if (res?.ok && res.downloading)` и выставлять временный статус до `await` с проверкой терминального события; использовать `selectBaseModel(m.id)`.

- [x] **P1-20 [Апскейлер] TOCTOU-гонка и вечная блокировка `_batch_running` при ошибке парсинга опций в `start_batch`**
  - Файл: `app/services/upscaler_service.py:984-1038` (`start_batch`).
  - Суть: `_lock` отпускается между проверкой и установкой `_batch_running = True` (можно запустить 2 воркера), а `_batch_running = True` ставится до `int(opts.get(...))`: при `ValueError`/`TypeError` флаг остаётся `True` навсегда.
  - Воспроизведение: передать в `start_batch` нецелое `exact_side="2048.5"` или сделать два параллельных вызова.
  - Исправление: парсить все опции до захвата `_lock`, повторно проверять `_batch_running` внутри того же блока лока и сбрасывать флаг в `except` при ошибке старта потока.

#### Конвертер (2)

- [x] **P1-21 [Конвертер] «Целевой размер (МБ)» доступен в UI для 9 видеопресетов, но работает только для `mp4_h264`**
  - Файл: `app/web/converter.js:741-764` (`syncVideoPresetOptions`), `app/services/converter_service.py:1866-1878` (`_encode_video`).
  - Суть: чекбокс `#chk-conv-target-mb` и поле МБ показываются для всех 9 CRF-пресетов (`mp4_h265`, `mp4_av1`, `mkv_h264`, `mkv_h265`, `mov_h264`, `webm_vp9`, `webm_av1`, `avi_mpeg4`) и отключают селектор CRF, но бэкенд проверяет `if use_target_size and preset == "mp4_h264":`, молча игнорируя целевой размер на остальных 8 пресетах.
  - Воспроизведение: выбрать `MP4 (H.265)` или `MKV (H.264)`, отметить «По размеру (8 МБ)» и сконвертировать длинное видео -> файл кодируется по CRF без ограничения размера.
  - Исправление: либо поддержать расчёт целевого битрейта для всех CRF-кодеков в `_encode_video`, либо показывать опцию `#chk-conv-target-mb` только при `preset === "mp4_h264"`.

- [x] **P1-22 [Конвертер] Гонка двойного клика / быстрого завершения в `startImageBatch`, `startVideoJob`, `startAudioBatch` и изменение очереди во время батча**
  - Файл: `app/web/converter.js:659-684, 948-964, 1162-1193, 1200-1240`.
  - Суть: ни одна из 3 функций старта не ставит флаг `starting` до `await`, а `cState.*Running = true` присваивается ПОСЛЕ `await`: быстрое завершение или ошибка (`*_done` раньше возврата промиса) навсегда блокирует кнопку Старт. Кнопки добавления фото/аудио (`pickImages`/`pickAudio`) не заблокированы во время активного батча.
  - Воспроизведение: быстро дважды нажать Старт или запустить батч с битым/отсутствующим файлом.
  - Исправление: ввести флаги `starting` / устанавливать `running = true` до `await` с откатом при `!res?.ok`; блокировать добавление файлов во время активной обработки.

#### Telegram, туннель и Mini App (4)

- [x] **P1-23 [Mini App / Туннель] Режим Cloudflare Named Tunnel неработоспособен из-за случайного порта `0` у `MiniAppServer`**
  - Файл: `app/webapp_server.py:537` (`MiniAppServer.start`), `app/tunnel.py:308-318` (`CloudflareTunnelManager._run_loop`).
  - Суть: `MiniAppServer.start()` всегда биндится на `("127.0.0.1", 0)` (случайный порт при каждом запуске), тогда как удалённо управляемый Named Tunnel Cloudflare Zero Trust маршрутизирует домен строго на фиксированный локальный порт из панели Cloudflare.
  - Воспроизведение: настроить Named Tunnel на `http://127.0.0.1:8765`, указать токен и URL в настройках -> статус «Онлайн», но любой запрос даёт 502 Bad Gateway.
  - Исправление: добавить настройку `miniapp_local_port` (фиксированный порт для Named Tunnel, например `18765`, и `0` для Quick Tunnel), передавать её в `MiniAppServer.start(port=...)` и показывать целевой origin в подсказке настроек.

- [x] **P1-24 [Mini App] HTTP 502/503/500 воспринимаются как валидный `/api/state` (обнуляя UI); сетевая ошибка на старте даёт пустой экран**
  - Файл: `app/web/miniapp.html:721, 734, 1176-1201, 1759-1785` (`apiFetch`, `pollState`).
  - Суть: `apiFetch` бросает исключение только на 401; для 502/503 возвращает `{ ok: false, error: "HTTP 502" }`. `pollState()` не проверяет `data.ok`, перезаписывает `appState.data`, показывает зелёный статус «ПК онлайн» и очищает проект/сцены/превью. При сетевом сбое первого запроса оба экрана (`#lock-screen` и `#app-shell`) остаются `.hidden` -> пустой тёмный экран.
  - Воспроизведение: перезапустить MultiTool при открытом Mini App (502 -> UI очищается и показывает «ПК онлайн») или открыть Mini App при недоступном туннеле -> пустой экран.
  - Исправление: проверять `if (!data || !data.ok) throw new Error(...)` в `pollState()`, а в `catch` при `!appState.data && !appState.authFailed` показывать `#lock-screen` с кнопкой повтора.

- [x] **P1-25 [Telegram-бот] Нажатие кнопок Whisper или отчёта рендера при `_panel_message_id is None` захватывает сообщение как панель и удаляет/перезаписывает его**
  - Файл: `app/telegram_bot.py:503-515, 779-785, 1263-1270` (`_handle_callback`, `_send_new_panel`).
  - Суть: в `_handle_callback` при `_panel_message_id is None` и `!is_media_msg` текущий `effective_msg_id` безусловно назначается `_panel_message_id`. Если до первого `/panel` нажать `TXT`/`SRT`/`Спикеры` на расшифровке, следующий `/panel` удаляет расшифровку (`delete_telegram_message`); нажатие отмены выключения на отчёте рендера перезаписывает отчёт экраном питания.
  - Воспроизведение: очистить `tg_state.json`, отправить голосовое, нажать `TXT`, затем `/panel` -> расшифровка удалена из чата.
  - Исправление: привязывать `_panel_message_id` только для callback-ов навигации/управления самой панелью (исключить `tw:*`, `r:preview`, `pow:shut_cancel`).

- [x] **P1-26 [Telegram-бот / Pocket Whisper] Кнопка «После рендера» (`tw:def`) подвешивает задачу навсегда, если рендер уже завершился, и обходит лимит 20 задач**
  - Файл: `app/telegram_bot.py:2023-2040, 2085-2092, 2366-2378` (`_handle_whisper_callback`, `_handle_media_message`, `on_render_finished`).
  - Суть: при `action == "def"` не проверяется `get_render_status().get("running")` и не проверяется лимит `len(_whisper_deferred) >= 20`. Если рендер закончился до клика пользователя, `on_render_finished()` уже прошёл и задача остаётся в `_whisper_deferred` навсегда.
  - Воспроизведение: включить `tg_whisper_during_render = "ask"`, прислать голосовое во время короткого рендера, дождаться финиша и нажать «После рендера».
  - Исправление: если рендер уже не идёт, сразу ставить задачу в `_enqueue_whisper_job(job)`; проверять лимит 20 элементов и повторно проверять `running` после добавления (закрывая TOCTOU-окно).

---

### P2 - Средний приоритет и техдолг (33)

#### Ядро, конфигурация и интерфейс (4)

- [x] **P2-1 [Конфиг] `load_settings()` не санитизирует загруженный `settings.json`**
  - Файл: `app/config.py:507-542` (`load_settings`).
  - Суть: `settings.update(stored)` вливает сырые значения из `settings.json` без прогона через `sanitize_settings_patch()`. Ручные правки или устаревшие типы (`samples: "abc"`, `ui_scale: 999`, `word_replacements: "bad"`) попадают напрямую в `self._settings` и ломают расчёты/UI.
  - Воспроизведение: записать невалидный тип в `data/settings.json` и запустить приложение.
  - Исправление: прогонять `stored` через `sanitize_settings_patch(stored)` (или объединять с `DEFAULT_SETTINGS` после валидации).

- [x] **P2-2 [Ядро / API] Потеря ошибки `set_autostart()` и гонка устаревшего `snapshot` в `update_settings()`**
  - Файл: `app/api.py:678-680, 694-717` (`update_settings`).
  - Суть: ошибка реестра/пути из `set_autostart()` молча проглатывается без передачи текста ошибки в UI; кроме того, `self._emit("settings_updated", {"settings": snapshot})` выполняется вне `_state_lock` с локальным `snapshot`, что при пересекающихся вызовах из двух окон может откатить UI к более старому снимку.
  - Воспроизведение: одновременно изменить настройки в главном окне и окне настроек; либо включить автозагрузку при отсутствии `MultiTool.exe` и `.venv`.
  - Исправление: читать актуальный `self.get_settings_snapshot()` прямо перед `_emit("settings_updated", ...)`, а ошибку `set_autostart()` возвращать/эмитить в UI.

- [x] **P2-3 [Настройки / Telegram] Гонка `change` на `#input-tg-token` и клика «Определить Chat ID» (`409 Conflict`)**
  - Файл: `app/web/app.js:1583-1595` (`bindSettingsEvents`).
  - Суть: при вводе нового токена бота и прямом клике на «Определить Chat ID» событие `change` на `#input-tg-token` запускает `patchSettings()` (`_configure_telegram_bot()` -> long-polling) одновременно с `telegram_detect_chat_id()`, вызывая `409 Conflict` от Telegram API.
  - Воспроизведение: вставить новый токен в `#input-tg-token` и сразу нажать «Определить Chat ID» без предварительного blur.
  - Исправление: в `btn-tg-detect` не запускать параллельный `patchSettings` либо сериализовать `telegram_detect_chat_id` и `_configure_telegram_bot` под общим локом на бэкенде.

- [x] **P2-4 [Темы / UI] Нечитаемый контраст `.btn-primary` в теме `Detroit` при светлом пользовательском акценте**
  - Файл: `themes/detroit.css:106-111`, `app/web/app.js:97-109, 646-657`.
  - Суть: в `detroit.css` у `.btn-primary` зашит тёмно-синий градиент (`#105591 -> #1d82d4`), но цвет текста задан как `color: var(--on-accent) !important`. При выборе светлого акцента (amber, lime, cyan, sky) `getContrastTextColor` выставляет `--on-accent: #09090b`, делая текст чёрным на тёмно-синей кнопке.
  - Воспроизведение: выбрать тему `Детройт` и акцент `lime` или `amber`.
  - Исправление: либо зафиксировать `color: #ffffff !important` на хардкодном градиенте в `detroit.css`, либо перевести фон `.btn-primary` в `detroit.css` на `var(--accent)` / `var(--accent-hover)`.

#### Blender Рендер (3)

- [x] **P2-5 [Рендер / UI] `collectQualityOverrides()` молча обрезает `adaptive_threshold > 0.2` и `resolution_percentage` вне `25..200`**
  - Файл: `app/web/render.js:159-170, 187-199` (`syncQualityControlsFromSettings`, `collectQualityOverrides`).
  - Суть: `render_domain.py` и `render_scene.py` допускают `adaptive_threshold` в `0.001..1.0` и `resolution_percentage` в `10..400`, но `render.js` зажимает ползунок `#range-threshold` до `0.2` (`max="0.200"`) и `#range-res-pct` до `25..200`, а `collectQualityOverrides()` считывает значения прямо из этих ползунков. Изменение любой другой настройки качества молча сбрасывает значения, пришедшие из `.blend` или Mini App.
  - Воспроизведение: загрузить `.blend` с `adaptive_threshold = 0.5` -> «Взять из .blend» -> переключить Denoise -> порог шума молча сбрасывается до `0.200`.
  - Исправление: расширить диапазоны или не перезаписывать в `pushOverrides()` поля, которые пользователь не трогал (отправлять точечный патч изменённого контрола).

- [x] **P2-6 [Рендер] Клик по проекту в «Недавние проекты» сбрасывает сохранённые `frame_start`/`frame_end`/`frame_step`**
  - Файл: `app/services/render_service.py:390-415` (`load_blend_project`), `app/web/render.js:285`.
  - Суть: клик по проекту в списке недавних вызывает `load_blend_project()`, который перечитывает `.blend` и перезаписывает `frame_start`, `frame_end`, `frame_step` значениями из файла, уничтожая сохранённые в `projects.json` правки пользователя.
  - Воспроизведение: изменить диапазон кадров сцены, переключиться на другой недавний проект и вернуться обратно -> диапазон сброшен.
  - Исправление: различать переключение на сохранённый проект (или сохранять пользовательские `frame_start`/`frame_end`/`frame_step` из `prev`, если не запрошен явный `force_reload`).

- [x] **P2-7 [Рендер / Инициализация] Потеря `shutdown_kind` и `pause_requested` при старте `render.js`**
  - Файл: `app/web/app.js:1825, 1867`, `app/web/render.js:1388-1404` (`MT.modules.render.init`).
  - Суть: `app.js` не сохраняет `initial.shutdown_kind` в `MT.state`, а `render.js` вызывает `updateShutdownBanner(Boolean(MT.state.shutdownScheduled))` без `kind` и не восстанавливает `rState.pauseRequested = Boolean(rs.pause_requested)`. При перезагрузке во время таймера сна показывается баннер выключения ПК.
  - Воспроизведение: перезагрузить окно во время активного 15-секундного таймера сна или запрошенной паузы.
  - Исправление: сохранять `state.shutdownKind = initial.shutdown_kind || ""` в `app.js`, передавать его в `updateShutdownBanner`, и восстанавливать `rState.pauseRequested = Boolean(rs.pause_requested)`.

#### Аудио в текст, запись и диктовка (6)

- [x] **P2-8 [Транскрибер] Фоновый `transcribe_done` (диктовка / Telegram) перехватывает редактор во время активной записи**
  - Файл: `app/web/transcriber.js:933-957` (`onBackendEvent("transcribe_done")`), `app/services/transcriber_service.py:669, 854`.
  - Суть: `_finish_dictation` (при `dictation_save_to_history=True`) и `transcribe_external_file` (Telegram) шлют `transcribe_done` без `transcribe_start`. Обработчик в `transcriber.js` безусловно обнуляет `appendTargetId`/`appendPrefix` и вызывает `openHistoryItem(item.id, true)` (`force=true`), перебивая текущую запись с микрофона или редактирование.
  - Воспроизведение: начать запись в UI, пока заканчивается расшифровка голосового из Telegram -> редактор переключается на Telegram-запись.
  - Исправление: помечать фоновые источники флагом `background: true` и при активной записи/редактировании только обновлять список истории без принудительного открытия.

- [x] **P2-9 [Транскрибер / История] Рассинхрон ключа `segments_sidecar` vs `segments_external` и сиротские файлы `data/history/<id>.json`**
  - Файл: `app/services/transcriber_service.py:319, 328` (`compact_history_list`, `get_history_item`), `app/config.py:654, 675, 680-682` (`load_history`, `save_history`).
  - Суть: `config.py` сохраняет `"segments_external": True`, а `transcriber_service.py` проверяет `"segments_sidecar"`, что ломает ленивую дозагрузку после временной ошибки чтения. При замене элемента на <= 200 сегментов (через `replace_item_id`) флаг `segments_external` снимается без удаления старого `data/history/<id>.json`.
  - Воспроизведение: заменить запись с >200 сегментами более короткой расшифровкой через `replace_item_id` -> файл `data/history/<id>.json` остаётся сиротой.
  - Исправление: использовать `"segments_external"` единообразно и вызывать `delete_history_item_segments(item_id)` при переходе обратно на inline-сегменты.

- [x] **P2-10 [Транскрибер / UI] Пять асинхронных гонок состояния в `transcriber.js`**
  - Файл: `app/web/transcriber.js:87-92, 354-367, 449-488, 562-615, 783-797, 826-845`.
  - Суть: (1) `openHistoryItem` не имеет счётчика последовательности `openSeq` (быстрый клик B -> C после `await flushAutosave()` откатывает редактор на B); (2) `flushAutosave()` не ждёт уже отправленный `update_transcript`; (3) quick-export `[data-export]` обновляет `MT.state.history` по текущему `activeItemId` вместо `res.item.id`; (4) `apply_replacements_now` отменяет `saveTimer` без сохранения заголовка и не сверяет `activeItemId`; (5) `setEditorReadOnly(true)` не блокирует `.speaker-name-input` во время дозаписи.
  - Воспроизведение: быстро переключить записи B -> C после редактирования A; либо изменить заголовок и нажать «Применить замены» в пределах 450 мс.
  - Исправление: добавить `openSeq` и повторную проверку `recording || transcribing` в `openHistoryItem`; отслеживать `inFlightSavePromise`; проверять `res.item.id === tState.activeItemId`; блокировать `.speaker-name-input` в `setEditorReadOnly`.

- [x] **P2-11 [Диктовка] `_finish_dictation()` не применяет автозамены слов (`word_replacements`) к сохранённым `segments`**
  - Файл: `app/services/transcriber_service.py:649-668` (`_finish_dictation`).
  - Суть: автозамены применяются только к `final_text` через `clean_dictation_text()`, а в `new_item["segments"]` пишутся сырые сегменты. В режиме «Таймкоды» и при экспорте SRT/TXT с таймкодами остаются необработанные слова.
  - Воспроизведение: включить `dictation_save_to_history` и правило замены, продиктовать фразу, переключиться в «Таймкоды».
  - Исправление: прогонять `seg["text"]` через `self.apply_word_replacements()` перед сохранением `new_item["segments"]`.

- [x] **P2-12 [Транскрибер] CUDA-fallback в `transcribe_live_chunk()` игнорирует `stop_event` и может ложно отправлять CUDA в cooldown**
  - Файл: `app/transcriber.py:494-505, 616-625` (`WhisperEngine.transcribe`, `transcribe_live_chunk`).
  - Суть: при исключении на CUDA в `transcribe_live_chunk()` код выгружает GPU-модель, загружает CPU-модель и повторно гоняет live-проход под `_infer_lock` без проверки `stop_event.is_set()`, задерживая финальную расшифровку после остановки записи. Перехват голого `Exception` отправляет CUDA в 120-секундный cooldown даже при не-CUDA ошибках.
  - Воспроизведение: остановить запись в момент ошибки live-превью на CUDA.
  - Исправление: проверять `if stop_event is not None and stop_event.is_set(): return ""` в начале `except` и сузить классификацию CUDA-ошибок.

- [x] **P2-13 [Транскрибер / UI] `handleRecordToggle` разблокирует редактор во время ресемплинга и записи WAV**
  - Файл: `app/web/transcriber.js:241-248` (`handleRecordToggle`).
  - Суть: при нажатии Стоп сразу вызывается `setRecordingUI(false)` до завершения `stop_recording_and_transcribe()` и до прихода `transcribe_start`. На длинных 48 кГц записях в этом окне пользователь может удалить или переключить `appendTargetId`.
  - Воспроизведение: записать длинную дозапись, нажать Стоп и сразу нажать Удалить на активной записи.
  - Исправление: ввести флаг `tState.stopping = true`, удерживая блокировку редактора/действий до прихода `transcribe_start` или отказа `stop_recording_and_transcribe`.

#### Конвертер и Просмотр (6)

- [x] **P2-14 [Конвертер / Конфиг] Несуществующие ID в `DEFAULT_SETTINGS["converter_favorite_presets"]`**
  - Файл: `app/config.py:114` vs `app/web/converter.js:7-38` (`PRESET_CATALOG`).
  - Суть: по умолчанию указаны `["img_webp85", "vid_mp4_h264", "aud_mp3_320"]`, но в `PRESET_CATALOG` первые два пресета имеют ID `"webp85"` и `"mp4_h264"`. После чистой установки или сброса настроек 2 из 3 избранных пресетов пропадают.
  - Воспроизведение: сбросить настройки и открыть вкладку «Избранные» в Конвертере -> виден только `MP3 320`.
  - Исправление: заменить в `DEFAULT_SETTINGS` на `["webp85", "mp4_h264", "aud_mp3_320"]`.

- [x] **P2-15 [Конвертер] Буферизация всех кадров GIF / анимированного WebP в RAM без лимита (риск OOM)**
  - Файл: `app/services/converter_service.py:1699-1740` (`_encode_animated_image`).
  - Суть: все декодированные кадры накапливаются в списке `frames_out` в оперативной памяти без ограничения числа кадров. На 60-секундном 1080p видео при 15 FPS и `anim_width=0` буфер RGBA для `webp_anim` занимает ~7.5 ГБ RAM.
  - Воспроизведение: сконвертировать длинное Full HD видео в `webp_anim` без уменьшения ширины.
  - Исправление: ввести разумный лимит кадров/памяти для GIF/WebP анимации (с понятным предупреждением пользователю) либо стримить через PyAV (`libwebp_anim` / `gif`).

- [x] **P2-16 [Конвертер] Суффикс `"."`/`"..."` превращается в `"item"`, а пустой `custom_dir` на бэкенде молча пишет в `src.parent`**
  - Файл: `app/services/converter_service.py:818-825, 1363-1370` (`start_image_batch`, `start_audio_batch`).
  - Суть: если пользователь ввёл суффикс из точек/пробелов (`"."`), `sanitize_filename` возвращает fallback `"item"`, добавляя `item` к каждому имени файла. При `output_mode == "custom_dir"` и пустом `output_dir` бэкенд не возвращает ошибку и пишет в `src.parent`.
  - Воспроизведение: ввести `"."` в поле суффикса фото/аудио и запустить пакет.
  - Исправление: чистить суффикс без fallback на `"item"` (пустой суффикс после очистки = `""`) и валидировать непустой `custom_dir` на бэкенде.

- [x] **P2-17 [Конвертер / UI] Полная пересборка DOM списка файлов на каждом тике прогресса и зависание `"processing"` при ошибке батча**
  - Файл: `app/web/converter.js:1544, 1572, 1651, 1670` (`onBackendEvent`).
  - Суть: `converter_batch_progress` и `converter_audio_progress` вызывают `renderImageQueue()` / `renderAudioQueue()` (полный `innerHTML = ""` и перерисовка превью) на каждом тике (в аудио 5 раз/сек). В `converter_batch_done` и `converter_audio_done` сброс статуса `"processing"` выполняется только при `payload.cancelled`, но не при фатальной ошибке.
  - Воспроизведение: запустить пакетную конвертацию 20+ аудиофайлов (мерцание/лаги списка) или прервать батч ошибкой.
  - Исправление: обновлять строку прогресса in-place без `innerHTML = ""` при неизменном статусе, и сбрасывать зависшие `"processing"` в `*_done` при любом завершении.

- [x] **P2-18 [Просмотр] `getDiffCanvas()` искажает пропорции 4K-изображений в режиме «Разница»**
  - Файл: `app/web/viewer.js:119-128` (`getDiffCanvas`).
  - Суть: `w = Math.min(2048, origW)` и `h = Math.min(2048, origH)` ограничивают ширину и высоту независимо. Изображение `3840x2160` (16:9) сжимается в квадрат `2048x2048`, а затем растягивается обратно в 16:9 с потерей горизонтальной детализации.
  - Воспроизведение: открыть два 4K-рендера в Просмотре и включить режим «Разница».
  - Исправление: масштабировать пропорционально через `const scale = Math.min(1, 2048 / Math.max(origW, origH))`.

- [x] **P2-19 [Просмотр] Горячие клавиши не работают на русской раскладке + тихий чёрный экран при битом кадре Flipbook**
  - Файл: `app/web/viewer.js:659-684, 750-758, 1165-1198` (`ensureFrameLoaded`, `renderFlipbookCanvas`, `keydown`).
  - Суть: хоткеи `F`, `R`, `A`, `L`, `S` проверяют `e.key.toLowerCase()` вместо `e.code`, поэтому на русской раскладке Windows они не срабатывают. В Flipbook при ошибке декодирования непустого кадра (`entry.failed = true`, HTTP 500 от `/img`) холст остаётся пустым без оверлея ошибки и без возможности повтора.
  - Воспроизведение: переключить раскладку на RU и нажать `F` / `A` / `L` в Просмотре; открыть секвенцию с повреждённым непустым PNG.
  - Исправление: использовать `e.code` (`KeyF`, `KeyR`, `KeyA`, `KeyL`, `KeyS`) и показывать `#fb-missing-overlay` с текстом ошибки при `entry.failed === true`.

#### Апскейлер и восстановление лиц (8)

- [x] **P2-20 [Апскейлер / UI] Шторка не клиппит `beforeImg` (искажение прозрачных PNG/WebP) + залипание драга на `pointercancel`/`blur`**
  - Файл: `app/web/upscaler.js:463-474, 495-520, 829-838` (`applyWipePosition`, `renderPreview`, `bindEvents`).
  - Суть: `applyWipePosition()` клиппит только `afterImg`, оставляя `beforeImg` видимым на всю ширину. На изображениях с альфой исходник просвечивает сквозь правую половину «Результат». Перетаскивание шторки не сбрасывается на `pointercancel` и `window.blur`.
  - Воспроизведение: увеличить прозрачный PNG с альфой и посмотреть правую часть шторки.
  - Исправление: задавать `beforeImg.style.clipPath = inset(0 ${100 - pct}% 0 0)` в режиме `wipe` (и очищать в остальных), сбрасывать `draggingWipe` на `pointercancel`/`blur`.

- [x] **P2-21 [Апскейлер] Проверка пустого пути `if not str(dest):` не работает из-за `str(Path("")) == "."`**
  - Файл: `app/services/upscaler_service.py:510-511, 542-544` (`save_staged_to_path`, `save_all_staged_to_dir`).
  - Суть: `str(Path(""))` возвращает `"."` (истинное значение). Вызов `save_all_staged_to_dir(paths, "")` пишет файлы в корень проекта (CWD), а `save_staged_to_path(staged, "")` падает с `ValueError: Path('.') has an empty name`.
  - Воспроизведение: передать пустую строку в `save_all_staged_to_dir` или `save_staged_to_path`.
  - Исправление: проверять `raw_dest = str(dest_path or "").strip(); if not raw_dest:` ДО вызова `Path(raw_dest)`.

- [x] **P2-22 [Апскейлер / FaceRestorer] Повторная перезагрузка 359 МБ модели на каждом кадре батча при CUDA-fallback**
  - Файл: `app/services/face_restorer.py:166-225` (`_create_session`, `_ensure_detector`, `_ensure_restorer`), `app/services/upscaler_service.py:855, 870-880`.
  - Суть: при ошибке создания CUDA-сессии `_ensure_restorer` кэширует `(model_id, "cpu")`, но на следующем кадре батча снова сравнивает с `"CUDAExecutionProvider"`, уничтожает CPU-сессию, повторно падает на CUDA и перезагружает CodeFormer (~359 МБ) заново на каждом изображении. В `_ensure_detector` также отсутствует `del` + `gc.collect()`.
  - Воспроизведение: запустить батч из 5+ фото с CodeFormer при нехватке VRAM / сбое CUDA.
  - Исправление: кэшировать по `(model_id, requested_dev)` с сохранением фактического провайдера `sess.get_providers()[0]` и вызывать `del old; gc.collect()` в `_ensure_detector`.

- [x] **P2-23 [Апскейлер] Нет восстановления при GPU OOM во время `session.run(...)`**
  - Файл: `app/services/upscaler_service.py:884-917, 1044-1174` (`_make_session_runner`, `start_batch._worker`).
  - Суть: fallback CUDA -> CPU ловит ошибки только при создании `InferenceSession`, но не при выделении буферов в `session.run(...)`. На 4-8 ГБ GPU при больших тайлах или одновременных сессиях RealESRGAN + RetinaFace + CodeFormer задача падает с сырым исключением ORT и оставляет сессии в VRAM.
  - Воспроизведение: запустить тайлы 768px + CodeFormer на видеокарте 6-8 ГБ с занятой VRAM.
  - Исправление: перехватывать OOM в `_worker`, уменьшать `tile_size` вдвое (512 -> 256 -> 128), а при повторном OOM выгружать GPU-сессии и переключаться на `CPUExecutionProvider`.

- [x] **P2-24 [Апскейлер / Рендер] Гонка `unload_upscaler_if_idle()` при старте рендера + нет проверки `is_upscaler_busy()` в `RenderService`**
  - Файл: `app/services/upscaler_service.py:606-622, 1255-1283` (`unload_if_idle`, `_worker`), `app/services/render_service.py:586-590, 681-685`.
  - Суть: `_worker` эмитит `upscaler_done` до сброса `self._batch_running = False` в `finally`, поэтому мгновенный старт рендера пропускает выгрузку VRAM. Кроме того, `RenderService` не проверяет `is_upscaler_busy()` и позволяет запустить GPU-рендер Blender параллельно с активным GPU-апскейлом.
  - Воспроизведение: запустить рендер Blender во время или в момент окончания GPU-апскейла.
  - Исправление: сбрасывать `self._batch_running = False` до эмита `upscaler_done`; предупреждать/блокировать старт GPU-рендера при активном GPU-апскейле.

- [x] **P2-25 [Апскейлер] Снятие «Сохранять альфа-канал» (`preserve_alpha = False`) проявляет скрытый RGB-мусор под прозрачными пикселями**
  - Файл: `app/services/upscaler_service.py:1093-1102` (`start_batch._worker`).
  - Суть: при `has_alpha and not preserve_alpha` берутся сырые RGB-каналы без композитинга на фон (в отличие от `_flatten_rgb` в `converter_service.py`), и `pil_img.convert("RGB")` для `FaceRestorer` тоже отбрасывает альфу без сведения.
  - Воспроизведение: апскейлить RGBA PNG с ненулевым RGB под `alpha == 0` при снятой галочке «Сохранять альфа-канал».
  - Исправление: сводить RGBA на фон через `_flatten_rgb` перед переводом в `rgb_f` и `src_rgb_pil`.

- [x] **P2-26 [Апскейлер / UI] Отмена батча оставляет прерванный элемент очереди в статусе «В работе...»**
  - Файл: `app/services/upscaler_service.py:1239-1241`, `app/web/upscaler.js:953-990` (`onBackendEvent("upscaler_done")`).
  - Суть: при отмене посреди файла `_worker` выходит из цикла без сброса статуса файла, а `upscaler_done` в `upscaler.js` не сбрасывает элементы с `status === "processing"`.
  - Воспроизведение: запустить апскейл, нажать «Отмена» во время обработки -> бейдж «В работе...» висит бесконечно.
  - Исправление: в `upscaler_done` сбрасывать все элементы с `status === "processing"` в `"pending"` (или `"error"` при наличии `payload.error`).

- [x] **P2-27 [Апскейлер / UI] Полная пересборка DOM (`innerHTML = ""`) очереди на каждом тайле и списка моделей каждые 150 мс**
  - Файл: `app/web/upscaler.js:104-306, 344-410, 901-904, 943`.
  - Суть: `upscaler_progress` перестраивает всю очередь (до 500 строк и миниатюр `<img>`) на каждом тайле, а `upscaler_model_progress` очищает `innerHTML` списков моделей каждые 150 мс, уничтожая кнопку «Отменить загрузку» между `mousedown` и `mouseup`.
  - Воспроизведение: кликнуть «Отменить загрузку» во время скачивания модели или запустить батч из 50+ фото.
  - Исправление: обновлять прогресс-бар и бейдж статуса in-place, перестраивая список только при фактической смене статуса элемента.

#### Telegram, туннель и Mini App (6)

- [x] **P2-28 [Mini App / Безопасность] Авторизованный UNC-путь и исходящий SMB-запрос в `/api/project/load` и `/api/browse`**
  - Файл: `app/webapp_server.py:368-396, 452-467`, `app/system_utils.py:407-426` (`list_directory_blend_entries`).
  - Суть: `/api/project/load` не вызывает `is_unc_path(path)` (при пустом `telegram_projects_dir` UNC-путь доходит до Blender), а `list_directory_blend_entries()` вызывает `Path(directory).resolve()` ДО проверки `is_unc_path` и `allowed_root` (строка 424), инициируя исходящий SMB-запрос и блокируя поток на 20-45 сек даже при заданном `telegram_projects_dir`.
  - Воспроизведение: авторизованный запрос `GET /api/browse?path=\\192.0.2.1\share` или `POST /api/project/load` с UNC-путём.
  - Исправление: отклонять `is_unc_path()` в самом начале `/api/project/load`, `/api/browse` и `list_directory_blend_entries()` ДО `Path(...).resolve()`.

- [x] **P2-29 [Mini App] Превью OpenEXR недоступны (`is_image` без `.exr`), транскодирование обходит лимит 120 МБ и отдаёт сырой бинарник без `onerror`**
  - Файл: `app/webapp_server.py:33, 277, 399-415`, `app/render_domain.py:22-23`, `app/web/miniapp.html:1384-1455`.
  - Суть: `_build_state_payload` проверяет `IMAGE_PREVIEW_EXTS` (где нет `.exr`), поэтому `miniapp.html` скрывает `#preview-img` и не запрашивает `/api/preview` для EXR. В `/api/preview` транскодирование не проверяет `_MAX_PREVIEW_STREAM_BYTES` (120 МБ), а при сбое `load_image_pil` проваливается в отдачу сырого TIFF/EXR с HTTP 200 при отсутствии `onerror` у `#preview-img`.
  - Воспроизведение: отрендерить сцену в `OPEN_EXR` и открыть Dashboard в Mini App.
  - Исправление: считать `is_image` по `IMAGE_PREVIEW_EXTS | _TRANSCODE_PREVIEW_EXTS`, проверять лимит 120 МБ до `load_image_pil`, возвращать HTTP 422/500 при ошибке транскодирования и добавить `onerror` на `#preview-img`.

- [x] **P2-30 [Туннель] Подстрока `"429" in lower` даёт ложный backoff 2-15 минут (в том числе в Named Tunnel)**
  - Файл: `app/tunnel.py:375-416, 465-477` (`CloudflareTunnelManager._run_loop`).
  - Суть: проверка `"429" in lower` срабатывает на портах (`54291`), датах (`2026-04-29`), UUID `connId`, не сбрасывается после успешного старта `url_found` и не отключена при `use_named == True`.
  - Воспроизведение: запустить туннель 29 апреля или на порту с `429` и кратковременно разорвать сеть -> пауза 2 минуты вместо 4 сек.
  - Исправление: проверять rate-limit только при `not use_named and not url_found` точным regex (`status(?: code)?[:=\s]+429|http 429|too many requests`) и сбрасывать `saw_rate_limit = False` при `url_found`.

- [x] **P2-31 [Telegram] `safe_truncate_telegram_text` в режиме HTML может превысить `limit` и 1024-символьный лимит caption**
  - Файл: `app/telegram_notifier.py:56-105` (`safe_truncate_telegram_text`).
  - Суть: после второго среза `cut[:max_body]` закрывающие теги пересчитываются один раз без проверки итоговой длины. Если второй срез попал внутрь ранее закрытого тега (например, `<code>`), добавление `</code>` увеличивает длину сверх `limit=1020` (до >1024) и Telegram отвечает HTTP 400.
  - Воспроизведение: передать строку >1020 символов с `<code>...</code>` в хвосте внутри `<b>...</b>`.
  - Исправление: сжимать `cut` в цикле `while len(cut) + 3 + len(closing) > limit`.

- [x] **P2-32 [Telegram / Pocket Whisper] Коллизия детерминированного имени временного файла в `_send_whisper_export_doc`**
  - Файл: `app/telegram_bot.py:2211-2214, 2275-2291, 2322-2327`.
  - Суть: воркер прикрепляет кнопки `TXT`/`SRT` до загрузки авто-экспорта, а временный файл имеет фиксированный путь `RECORDINGS_DIR / f"tg_{safe_stem}_{wid}.{fmt}"`. Клик по кнопке во время загрузки вызывает параллельную запись/удаление одного файла (`PermissionError`/`FileNotFoundError` на Windows).
  - Воспроизведение: отправить длинное голосовое (>3500 символов) и сразу нажать кнопку `TXT` до прихода авто-документа.
  - Исправление: писать экспорт во временную подпапку с уникальным `uuid.uuid4().hex[:8]` и удалять её в `finally`.

- [x] **P2-33 [Telegram] Остановленный воркер Pocket Whisper шлёт ответы в старый чат; `abort_active_updates_request` без `sock.shutdown()`**
  - Файл: `app/telegram_bot.py:229-256, 2094-2235`, `app/telegram_notifier.py:282-298`.
  - Суть: `_process_whisper_job` не проверяет `stop_event`, поэтому после отключения бота или смены `token`/`chat_id` активная расшифровка дописывает ответ в старый чат. В `abort_active_updates_request()` вызов `sock.close()` без `sock.shutdown(socket.SHUT_RDWR)` на Windows не всегда мгновенно прерывает блокирующий `recv()` на `SSLSocket`, что провоцирует `409 Conflict` при `configure()`/`detect_chat_id`.
  - Воспроизведение: во время 1-минутной расшифровки из Telegram сменить `chat_id` или отключить бота.
  - Исправление: передавать `stop_event` в `_process_whisper_job` и прерывать отправку при `stop_event.is_set()`; в `abort_active_updates_request` вызывать `sock.shutdown(socket.SHUT_RDWR)` перед `sock.close()`.

---

### P3 - Мелкие недочёты (14)

- [x] **P3-1 [Система]** `app/system_utils.py:168-174` (`is_autostart_enabled`): подстрочная проверка `str(BASE_DIR).lower() in val_str.lower()` даёт ложный `True` для соседней папки с общим префиксом (например, `MultiTool` и `MultiTool2`). Исправление: парсить путь исполняемого файла из команды реестра и сравнивать `Path(...).resolve()`.
- [x] **P3-2 [Окна / GDI]** `app/window_utils.py:194-225` (`apply_window_icon`): каждое открытие окна настроек выделяет 2 новых `HICON`, которые не освобождаются до выхода из приложения (а при >32 элементах `_ICON_APPLIED_WINDOWS.clear()` перевыделяет иконки и для главного окна). Исправление: кэшировать одну пару `(hicon_big, hicon_small)` на весь процесс.
- [x] **P3-3 [UI / Раскладка]** `app/web/app.js:1766-1778` (`settings_updated`): при `reset_settings("all")` или изменении размеров панелей из другого окна `localStorage` (`mt_layout_v1`) не обновляется, вызывая кратковременный скачок раскладки при следующем запуске. Исправление: синхронизировать layout-ключи в `writeCachedLayout()` при получении `settings_updated`.
- [x] **P3-4 [Рендер / UI]** `app/web/render.js:1289-1297` (`scene_progress`): условие `if (!rState.paused)` не проверяет `!rState.pauseRequested`, поэтому следующий `scene_progress` затирает текст «Пауза после текущего кадра...». Исправление: проверять `if (!rState.paused && !rState.pauseRequested)`.
- [x] **P3-5 [Рендер / UI]** `app/web/render.js:1049-1052` (`btn-cancel-shutdown`): при отмене запланированного сна тост жёстко пишет «Выключение ПК отменено» вместо `res.message`. Исправление: выводить `res.message || "Действие питания ПК отменено"`.
- [x] **P3-6 [Транскрибер]** `app/services/transcriber_service.py:1165-1171` (`rename_speaker`): regex поиска `(?m)^Name:\s*` шире regex замены `(?m)^Name:(?=\s|$)`, поэтому строка `Человек 1:Привет` без пробела после двоеточия остаётся со старым именем. Исправление: использовать один и тот же regex для поиска и замены.
- [x] **P3-7 [Диаризация]** `app/diarizer.py:325-348` (`_agglomerative_cosine_cluster`): цикл слияния фантомных кластеров проверяет только один минимальный кластер (`argmin`) и завершается, не проверяя остальные малые кластеры <1.8 сек. Исправление: перебирать кандидатов в порядке возрастания веса.
- [x] **P3-8 [Транскрибер / UI]** `app/web/transcriber.js:894-897, 965-967` (`transcribe_start`, `transcribe_error`): проверка `if (tState.appendTargetId && tState.appendPrefix)` не очищает live-текст при дозаписи в изначально пустую запись; при короткой новой записи (<0.8 сек) с realtime в редакторе остаётся старый текст. Исправление: проверять `if (tState.appendTargetId)` и очищать редактор при старте новой записи.
- [x] **P3-9 [Апскейлер]** `app/services/upscaler_service.py:513-526` (`save_staged_to_path`): сравнение расширений `.jpg != .jpeg` и `.tif != .tiff` запускает лишнее перекодирование JPEG с потерями и неатомарную запись вместо `shutil.copy2` + `os.replace`. Исправление: сравнивать нормализованный формат через `ext_to_fmt.get(...)`.
- [x] **P3-10 [Апскейлер / UI]** `app/web/upscaler.js:750-760, 1019-1024`: кнопки добавления фото/папки и `MT.modules.upscaler.openImages` не проверяют `uState.running`, позволяя менять очередь во время активного апскейла. Исправление: добавить проверку `if (uState.running)`.
- [x] **P3-11 [Апскейлер]** `app/services/upscaler_service.py:707-731` (`_download_single_verified_file`): после выхода из цикла чтения последнего чанка `cancel_ev.is_set()` не перепроверяется, поэтому отмена в самом конце загрузки всё равно коммитит файл и шлёт `"ready"`. Исправление: проверять `cancel_ev.is_set()` сразу после цикла перед `tmp.replace(dest)`.
- [x] **P3-12 [Telegram-бот]** `app/telegram_bot.py:643-715, 1049, 1150`: `_pending_input` не имеет тайм-аута и не сбрасывается при невалидном вводе, перехватывая последующие сообщения и вставленные `.blend`-пути даже спустя часы. Исправление: хранить `ts = time.monotonic()` и сбрасывать ожидание через 300 сек.
- [x] **P3-13 [Mini App]** `app/web/miniapp.html:1178, 1622, 1702-1715, 1804, 1863, 1883`: 12-секундный таймаут `apiFetch` обрывает загрузку тяжёлых превью в `/api/preview/send_chat`; 2-секундный опрос сбрасывает `#cfg-samples-range` и `#cfg-res-range` прямо во время перетаскивания; кнопка «Вверх» остаётся видимой и нерабочей в корне `telegram_projects_dir`. Исправление: увеличить `timeoutMs` до 95000 (или слать в фоне), пропускать обновление слайдеров во время pointer-драга, скрывать «Вверх» при `!res.parent && telegram_projects_dir`.
- [x] **P3-14 [Просмотр]** `app/services/viewer_service.py:587-615` (`load_sequence`): не отклоняет `is_unc_path(path_or_dir)` до сканирования и возвращает слоты с URL, отдающими HTTP 403 вместо понятной ошибки. Исправление: проверять `is_unc_path(path_or_dir)` в начале `load_sequence`.

---

## Архив закрытых дефектов (предыдущий аудит, 88/88)

### P0 - Критические (1/1 исправлен)
- **P0-1 (Альфа-канал видео в PyAV):** В `app/services/converter_service.py` кодирование `ProRes 4444` и `WebM VP9` с альфой переведено на `av.VideoFrame.from_ndarray(np.asarray(rgba, dtype=np.uint8), format="rgba")`, а декодирование в `_FrameSourceIterator` использует `libvpx-vp9` (при `alpha_mode=1`) и `frame.to_ndarray(format="rgba")`. Покрыто регрессионным тестом `test_p0_1_webm_alpha_roundtrip_and_new_formats`.

### P1 - Высокий приоритет (46/46 исправлены)
- **Ядро, окна и жизненный цикл (P1-1..P1-6):**
  - `blender.exe` привязывается к Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` из `app/system_utils.py`); `RenderQueueRunner.stop(wait=True)` вызывается из `RenderService.shutdown()`.
  - `bring_window_to_front` не вызывает WinForms `_restore()` напрямую из фонового потока при `IsHandleCreated == False`; в `app/main.py` добавлен `window_ready` для отложенной обработки `SHOW`.
  - `WindowEventDispatcher` хранит `_closed_windows` и проверяет готовность окна строго под `self._cond`; добавлен коалесцинг событий конвертера.
  - `MultiToolAPI.handle_dropped_paths` при отказе/занятости отправляет `drop_error` вместо `project_load_error`/`transcribe_error`, не сбрасывая UI активных задач.
  - В `app/web/app.js` имена шрифтов в `new FontFace(...)` берутся в кавычки, а удалённые шрифты выгружаются через `document.fonts.delete(face)`.
  - Ползунок `#range-ui-scale` обновляет `--ui-zoom` на `change`, исключая скачки бегунка при перетаскивании.
- **Blender Рендер (P1-7..P1-14):**
  - `app/blender_scripts/render_scene.py` проверяет `"FINISHED" in res` у `bpy.ops.render.render(...)`.
  - Подготовка сцены (`output_dir`, `mkdir`, `job_*.json`) обёрнута в индивидуальный `try/except`; `render.js` не считает `completed === 0 && failed === 0` успешным прогоном.
  - `scan_scene_frames` в `app/render_domain.py` приоритизирует совпадение префикса сцены `(pref_bonus, in_range, len(fmap))`.
  - В `RenderService.start_render` и `render_specific_frames` проверки занятости/путей выполняются до записи настроек, `render_started` эмитится до старта потока (`on_before_thread_start`), а в `render.js` лог/статусы восстанавливаются при ошибке старта.
  - `_TIME_RE` допускает пробел после `Time:`; `sample_progress` и `remaining` очищаются на `frame_start` и стадиях `Finished`/`Denoising`/`Compositing`/`Saving`.
  - `last_frame_time` сбрасывается на старте каждой сцены; `compute_render_eta` возвращает `None` на паузе; таймер кадра в `render.js` обновляется и на `frame_event === "done"` (видеорежим).
  - Разделены состояния `pause_requested` и `paused`; пауза отклоняется для видеоформатов и при запрошенной остановке.
  - Для автодействия `sleep` сначала отправляется Telegram-отчёт, затем ставится таймер сна (15 сек) с событием `shutdown_state_changed {scheduled, kind: "sleep", delay_sec}` и баннером отмены.
- **Конвертер и Просмотр (P1-15..P1-22):**
  - В `ConverterService` флаг `_model_downloading` и флаги `_*_running` сбрасываются до финальных событий; `_unique_output_path` применяется всегда; `_FrameSourceIterator` закрывает контейнер через `close()`; в `converter.js` очередь перерисовывается на `*_done` и сбрасывает `processing` при отмене.
  - В `ViewerService` и `viewer.js`: остановка Flipbook и сброс драгов в `onDeactivated()`; байтовый расчёт окна prefetch; перерисовка canvas при `onSettingsUpdated()`.
- **Аудио в текст, запись и хоткеи (P1-23..P1-29):**
  - В `TranscriberService` добавлена защита `_stopping_rec` и удаление временного WAV при раннем отказе.
  - Выгрузка модели Whisper из VRAM: `WhisperEngine.unload()` / `unload_if_idle()` (через `unload_model()` CTranslate2), автовыгрузка через 5 минут простоя и перед стартом рендера Blender, `_ensure_model()` перенесён внутрь `_infer_lock`.
  - `HotkeyManager` на Windows переведён на `RegisterHotKey` (независимо от раскладки EN/RU); при автокопировании копируется только новая фраза `final_text`; фоновый хоткей с других вкладок начинает новую запись.
  - В `transcriber.js` редактор блокируется (`readOnly`) во время записи/расшифровки, вызывается `flushAutosave()` перед действиями, очищается поле при старте файла и восстанавливается текст при ошибке дозаписи; `commitRename` проверяет актуальный `activeItemId`.
  - Исправлен экспорт SRT (`build_export_content`) и монотонность `cur_end` в `app/diarizer.py`.
  - Введён лимит `MAX_HISTORY_ITEMS = 300`, быстрый `fast_autosave` и sidecar-хранение длинных сегментов (`> 200`) в `data/history/<id>.json`.
- **Telegram, туннель и Mini App (P1-30..P1-37):**
  - `CloudflareTunnelManager` распознаёт HTTP 429 с длинным backoff (120 -> 900 сек), добавлена поддержка Named Tunnel (`TUNNEL_TOKEN` через env + `cloudflare_tunnel_url`); при отключении сбрасывается кнопка меню чата с использованием сохранённых `(prev_token, prev_chat_id)`.
  - `getUpdates` в `telegram_notifier.py` использует `http.client.HTTPSConnection`, что позволяет `abort_active_updates_request()` мгновенно прерывать long-poll.
  - Win32 Job Object вынесен в `app/system_utils.py` с явными 64-битными `argtypes`/`restype`.
  - `TelegramRemoteBot` учитывает `retry_after` при 429, отправляет фото только для `.png/.jpg/.jpeg/.webp` с fallback на документ; `MiniAppServer` транскодирует `.exr/.hdr/.tif/.tiff` превью в PNG, безопасно закрывает поток в `_send_file_stream`, отдаёт `preview_key` и `shutdown_kind`, и безопасно валидирует non-ASCII `hash` в `validate_telegram_init_data`.
- **Безопасность и верстка (P1-38..P1-46):**
  - `ViewerService` переведён на allowlist путей (`_allowed_files` / `_allowed_dirs`), блокирует UNC-пути и не возвращает `token` в `get_server_info()`.
  - `.main-area` переведена на CSS Container Queries (`@container main`); выставлены корректные `z-index` для `.tool-view` поверх декоративных пузырей `Frutiger Aero`; повышена контрастность статусов и `.rec-core` в `frutiger-aero.css`, `.meta-pill.meta-pill-live`, `.btn-primary:hover` в `detroit.css` и возвращена поддержка пользовательских шрифтов в `subject-a34.css`.

### P2 и P3 (41/41 исправлены)
- Исправлены: блокировка `get_blender_installs` вне `_state_lock`, обработка `OSError` в диалогах `api.py`, `sanitize_filename` (хвостовые точки/пробелы), бэкап битого `settings.json`, `try/finally` в `main.py`, независимая валидация полей в `sanitize_remote_scenes`, `stderr+stdout` в `inspect_blend_file`, гонка Frame Checker в `render.js`, отключение сна/выключения на дорендере отдельных кадров, синхронизация `denoiser` и диапазона `adaptive_threshold`, лимит `500_000` кадров в `render_scene.py`, `suffix=""` и кнопка сброса папки вывода в конвертере, `I;16` и EXIF-ориентация в `media_utils.py` и `/img`, `slotGen` и `window.blur` в `viewer.js`, `resolve_device` и `get_recent_audio` (скользящее окно LiveASR 34 сек) в `audio_recorder.py`, reflect-padding и 120s CUDA cooldown в `transcriber.py`, `_lifecycle_lock` и очистка `_pending_input` в `telegram_bot.py` и `tunnel.py`, формат `txt/md/srt` и уникализация имён при сохранении в `transcriber_service.py`, `open_folder` только для директорий, защита от UNC до `Path.is_file()`, `JSBridgeFacade` (`_JS_EXPOSED_METHODS`), автоочистка временных `rec_*.wav` (>24 ч) + кнопка очистки в настройках, `install.bat` (`--frozen`), `.github/workflows/release.yml` (`compileall app tests`), `strict_int`/`strict_float` в `sanitize_settings_patch`, `crt-beam` на `transform` в `subject-a34.css`, отступ `.viewer-recent-item`, grayscale alpha matte в `viewer.js`, блокировка двойных кликов в `miniapp.html`.
