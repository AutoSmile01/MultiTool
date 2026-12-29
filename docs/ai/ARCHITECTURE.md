# Архитектура MultiTool

Документ описывает внутреннее устройство приложения, границы модулей, многопоточность, хранение данных и потоки выполнения.

## 1. Общая схема слоёв

```text
MultiTool.exe (C# WinForms launcher)
  -> .venv\Scripts\pythonw.exe -m app.main
       ├── SingleInstanceGuard (Win32 Mutex + 127.0.0.1 wake socket)
       ├── TrayManager (WinForms NotifyIcon на UI-потоке pywebview)
       ├── pywebview Window (Edge WebView2, index.html + #settings)
       └── JSBridgeFacade -> MultiToolAPI (app/api.py)
             ├── WindowEventDispatcher (async очередь событий + _closed_windows -> evaluate_js)
             ├── HotkeyManager (Win32 RegisterHotKey на Windows / pynput fallback)
             ├── AppearanceService (темы CSS, шрифты base64, безопасное открытие папок)
             ├── RenderService -> RenderQueueRunner -> Blender CLI (Job Object + @@RQ@@)
             ├── TranscriberService -> AudioRecorder + WhisperEngine (idle/pre-render VRAM unload) + SpeakerDiarizer
             ├── ViewerService -> HTTP-сервер /img, /media (Range 206), /video_frame (allowlist + LRU 128 MB)
             ├── ConverterService -> Pillow + PyAV (фото/видео/аудио) + u2netp.onnx
             ├── UpscalerService -> ONNX GPU/CPU тайловый AI-апскейлер (2x/4x, бесшовный wrap, автовыгрузка VRAM)
             └── TelegramRemoteBot (HTTPSConnection long-polling, inline-панель, браузер диска, питание ПК, Pocket Whisper, апскейл)
```

## 2. Жизненный цикл запуска и завершения

### Запуск (`app/main.py`)
1. `register_cuda_dlls()` добавляет пути `nvidia/cublas/bin`, `nvidia/cudnn/bin`, `nvidia/cuda_nvrtc/bin` из `.venv` через `os.add_dll_directory`.
2. `set_windows_app_id()` задаёт `AppUserModelID = "MaxP.MultiTool.App.1"`.
3. `ensure_directories()` создаёт `data/`, `data/history/`, `themes/`, `fonts/`, `renders/`, `transcripts/`, `data/recordings/`, `data/models/`.
4. `SingleInstanceGuard.acquire()` захватывает Win32-мьютекс; блок запуска после `acquire()` обёрнут в `try...finally` с освобождением гарда при аварии.
5. `window_ready` гарантирует, что сигнал `SHOW` от второго экземпляра до `on_loaded` выставит `pending_show` и не потеряется.
6. Создаётся `MultiToolAPI` и фасад `api.js_facade` (`JSBridgeFacade`), который передаётся в `js_api` для главного окна и окна `#settings`.

### Закрытие и выход (`app/main.py` + `app/api.py`)
- При `close_to_tray=True` главное окно прячется в трей; баллон уведомляет об активном рендере, расшифровке или конвертации.
- При реальном выходе `api.shutdown()` (идемпотентный, под `_shutdown_lock`) останавливает: `WindowEventDispatcher`, `TelegramRemoteBot` (с мгновенным обрывом `HTTPSConnection`), `RenderService` (`stop(wait=True)`), `HotkeyManager`, `TranscriberService` (включая выгрузку Whisper), `ViewerService`, `ConverterService`, `UpscalerService`, закрывает окно настроек и освобождает Win32 `HICON`.

## 3. Модель потоков и синхронизации

| Поток | Создатель | Назначение | Блокировки / синхронизация |
| :--- | :--- | :--- | :--- |
| Main / WinForms UI | `webview.start` | WebView2, нативные диалоги, `TrayManager` | `BeginInvoke` только при `IsHandleCreated` |
| `MultiTool-EventPump` | `WindowEventDispatcher` | Сериализация и отправка `evaluate_js` | `_lock`, `_cond`, `_closed_windows`, `_critical_queue`, `_noisy_queue` |
| `MultiTool-WakeListener` | `SingleInstanceGuard` | TCP 127.0.0.1 приём `SHOW` | `_lock`, `_stop_event` |
| `MultiTool-Win32Hotkey` | `HotkeyManager` | Цикл `GetMessageW` для `RegisterHotKey` | `_lock`, `PostThreadMessageW(WM_QUIT)` |
| `MultiTool-InspectBlend` | `RenderService` | Фоновый запуск `inspect_blend.py` | `_lock`, флаг `_inspecting` |
| `MultiTool-RenderWorker` | `RenderQueueRunner` | Последовательный рендер сцен | `_lock`, Win32 Job Object, `pause.flag`/`stop.flag` |
| `MultiTool-LiveASR` | `TranscriberService` | Скользящее окно LiveASR (34 сек) | `_live_lock`, `_live_stop`, неблокирующий `_infer_lock` |
| `MultiTool-TranscribeWorker` | `TranscriberService` | Финальная расшифровка + диаризация + таймер выгрузки VRAM (300 сек) | `_lock` (`_transcribing`, `_stopping_rec`), `_infer_lock`, `_cancel_event` |
| `MultiTool-ViewerServer` | `ViewerService` | `ThreadingHTTPServer` на `127.0.0.1:0` | `_lock` (allowlist), `_PreviewCache._lock` |
| `MultiTool-ImageBatch` | `ConverterService` | Пакет фото + ONNX `u2netp` | `_lock` (`_batch_running`), `_batch_cancel`, `_BG_MODEL_DOWNLOAD_LOCK` |
| `MultiTool-VideoEncode` | `ConverterService` | Кодирование видео/анимаций/извлечение аудио (PyAV) | `_lock` (`_video_running`), `_video_cancel` |
| `MultiTool-AudioBatch` | `ConverterService` | Пакетная конвертация аудио (PyAV) | `_lock` (`_audio_running`), `_audio_cancel` |
| `MultiTool-TelegramBot` | `TelegramRemoteBot` | Long-polling `getUpdates` через `HTTPSConnection` | `_lifecycle_lock`, `_lock` (RLock), `_stop_event` |
| `MultiTool-TgWhisperQueue` | `TelegramRemoteBot` | FIFO-очередь расшифровки медиа из Telegram | `_whisper_queue`, `_lock` |
| `MultiTool-TgUpscaleQueue` | `TelegramRemoteBot` | FIFO-очередь апскейла изображений из Telegram | `_upscale_queue`, `_lock` |
| `MultiTool-DictationHUD` | `DictationHUD` | Плавающий Win32-оверлей `WS_EX_NOACTIVATE` | `_lock`, Win32 message loop |
| `MultiTool-UpscaleWorker` | `UpscalerService` | Пакетный тайловый ONNX GPU/CPU апскейл | `_lock`, `_infer_lock`, `_batch_cancel` |

### Важные правила по блокировкам и ресурсам
- `system_utils.create_kill_on_close_job()` / `assign_proc_to_job()` (с 64-битными `argtypes`/`restype`) используются для `blender.exe`.
- `WhisperEngine` выгружает модель через `unload_if_idle()` после 5 минут простоя и автоматически перед стартом рендера Blender, освобождая VRAM. При ошибке CUDA действует cooldown 120 сек (сбрасывается при смене модели).
- `config.write_json_atomic` поддерживает `fast_autosave=True` (компактный JSON без `fsync`) для частого автосохранения текста.

## 4. Файлы данных и схемы (`data/`)

- **`data/settings.json`** - настройки из `DEFAULT_SETTINGS`. При повреждении создаётся резервная копия `.corrupt.<stamp>.bak`.
- **`data/projects.json`** - до 25 недавних Blender-проектов.
- **`data/history.json`** - до `MAX_HISTORY_ITEMS = 300` записей Voice Transcriber. Записи с более чем 200 сегментами хранят массив `segments` в sidecar-файле `data/history/<id>.json` (`segments_sidecar: true`), а при удалении записи sidecar удаляется автоматически.
- **`data/tg_state.json`** - `{"panel_message_id": 12345, "chat_id": "..."}`.
- **`data/instance.port`** - `<port>:<wake_token>` активного экземпляра.
- **`data/models/u2netp.onnx`** - модель удаления фона (~4.7 МБ, проверяется SHA-256).
- **`data/recordings/`** - временные WAV микрофона (удаляются после транскрибации; осиротевшие файлы старше 24 ч чистятся при запуске и кнопкой в настройках).

## 5. Маршрутизация глобального Drag & Drop (`app/main.py` + `MultiToolAPI.handle_dropped_paths`)

Передача путей работает напрямую через нативный канал WebView2 без `pywebview` DOM-сериализации `dragover`/`drop`:
- Фронтенд (`app/web/app.js`) обрабатывает `dragenter`/`dragover`/`dragleave` локально в JS (0 IPC) и на `drop` отправляет `window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", files)`.
- В `app/main.py` (`_bind_drag_and_drop`) лёгкий обработчик `WebMessageReceived` извлекает `CoreWebView2File.Path` и запускает `api.handle_dropped_paths(paths)` в фоновом потоке `MultiTool-DropHandler`.
- Глобально заблокирован `dragstart` (кроме `input`/`textarea`) и `-webkit-user-drag: none` на `img`, чтобы внутреннее перетаскивание превью не вызывало OLE `DoDragDrop`.
- UNC-пути отклоняются до обращения к ФС.

1. `.blend` -> всегда загружается в `render` (при ошибке/занятости шлёт `drop_error`).
2. Активна вкладка `converter` (при занятости конвертера шлёт `drop_error`):
   - папка -> `converter_files_dropped` (`kind="folder"`)
   - изображения -> `converter_files_dropped` (`kind="images"`)
   - видео -> `converter_files_dropped` (`kind="video"`)
   - аудио -> `converter_files_dropped` (`kind="audio"`)
   - прочие медиа -> `transcribe_file_path` + `switch_tool("transcriber")`
3. Активна вкладка `viewer`:
   - папка -> `viewer_files_dropped` (`kind="folder"`)
   - изображения -> `viewer_files_dropped` (`kind="images"`)
4. Активна вкладка `upscaler` (проверяется `is_batch_running()`, загрузка моделей не блокирует перетаскивание):
   - папка -> `upscaler_files_dropped` (`kind="folder"`)
   - изображения -> `upscaler_files_dropped` (`kind="images"`)
5. В остальных случаях (`render` / `transcriber`):
   - аудио/видео -> `transcribe_file_path` + `switch_tool("transcriber")`
   - папка -> `viewer` (`viewer_folder`)
   - изображения: `> 2` -> `converter` (`converter_images`, с проверкой занятости конвертера); `1-2` -> `viewer` (`viewer_images`)
   - иначе -> `drop_error`.
