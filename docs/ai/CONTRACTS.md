# Контракты и протоколы MultiTool

Полный справочник всех интерфейсов между подсистемами: pywebview JS-API (`JSBridgeFacade`), шина событий, протокол Blender, Telegram-бот, Mini App HTTP API и локальный медиа-сервер Viewer/Converter.

## 1. JS-API (`window.pywebview.api` -> `JSBridgeFacade` в `app/api.py`)

`pywebview` получает не сам `MultiToolAPI`, а объект `api.js_facade` (`JSBridgeFacade`), который публикует строго методы из белого списка `_JS_EXPOSED_METHODS`. Внутренние методы координации (`bind_window`, `bind_tray`, `shutdown`, `schedule_pc_shutdown_action`, `put_pc_to_sleep_action` и др.) недоступны из JS.

### Общие, настройки, темы и шрифты
- `get_initial_state()` -> полный снэпшот для главного окна (`settings`, `projects`, `history` compact, `stats`, `themes`, `fonts`, `blender_installations`, `render_status`, `shutdown_scheduled`, `shutdown_kind`, `telegram_bot_status`, `miniapp_status`, `hardware`, `viewer_server`, `bg_model_status`, `paths`).
- `get_settings_initial_state()` -> облегчённый снэпшот для окна `#settings` (с `devices`, `models`, без `projects`/`history`).
- `update_settings(patch)` -> валидирует через `sanitize_settings_patch`, синхронизирует `mic_device_name`, автозагрузку реестра, `HotkeyManager`, Telegram/Mini App (включая Named Cloudflare Tunnel), шлёт `settings_updated` (`target="all"`).
- `reset_settings(scope="all"|"appearance")`, `reset_window_size()`, `open_folder(target_or_key)`.
- `open_settings_window(initial_tab="")`, `close_settings_window()`.
- `get_themes()`, `reload_themes()`, `import_theme()`.
- `get_fonts()`, `upload_font()`, `delete_font(filename)`.
- `copy_to_clipboard(text)` -> Win32 `CF_UNICODETEXT`.

### Инструмент 1: Blender Рендер
- `refresh_blender_installations()`, `pick_blender_exe()`.
- `pick_output_base_dir()`, `reset_output_base_dir()`, `pick_scene_output_dir(current_dir="")`.
- `pick_blend_file()`, `load_blend_project(blend_path)` (асинхронно, возвращает `{ok: True, loading: True}`).
- `save_project_scenes(blend_path, scenes, notify_ui=False)`, `delete_recent_project(blend_path)`, `apply_base_folder_to_scenes(blend_path, scenes)`.
- `start_render(blend_path, scenes, render_overrides)`, `toggle_pause()`, `stop_render()`, `get_render_status()`.
- `check_scene_frames(output_dir, frame_start, frame_end, frame_step=1, scene_name="")`.
- `render_specific_frames(blend_path, scene_data, frames_list, render_overrides=None)`.
- `cancel_pc_shutdown()`.
- Telegram из настроек: `pick_telegram_projects_dir()`, `clear_telegram_projects_dir()`, `telegram_detect_chat_id(token)`, `telegram_send_test(token, chat_id)`, `restart_miniapp_tunnel()`, `get_miniapp_status()`, `get_telegram_bot_status()`.

### Инструмент 2: Аудио в текст
- `list_devices()`, `apply_replacements_to_open_text()`, `apply_replacements_to_item(item_id, text_override=None)`.
- `pick_save_dir()`, `reset_save_dir()`, `clear_temp_recordings()`.
- `start_recording(append_to_id=None)`, `pause_recording()`, `cancel_recording()`, `get_recording_status()`, `stop_recording_and_transcribe(from_hotkey=False)`.
- `pick_media_file()`, `transcribe_file_path(file_path)`, `cancel_transcription()`.
- `get_history_item(item_id)` (при наличии sidecar `data/history/<id>.json` подгружает сегменты), `update_transcript(item_id, text=None, title=None)`, `rename_speaker(item_id, speaker_id, new_name)`, `delete_history_item(item_id)`.
- `save_to_default_folder(item_id, fmt="txt", include_timestamps=None)`, `export_transcript(item_id, fmt="txt", include_timestamps=None)`.

### Инструмент 3: Просмотр (Viewer)
- `get_viewer_server_info()` -> `{port, running}` (токен намеренно не возвращается).
- `viewer_inspect_image(file_path)`, `viewer_pick_image(slot="A", allow_multiple=False)` (при `allow_multiple=True` и выборе 2 файлов возвращает `{ok: True, multiple: True, items: [A, B]}`).
- `viewer_load_sequence(path_or_dir)`, `viewer_pick_sequence_folder()`, `viewer_pick_sequence_file()`.

### Инструмент 4: Конвертер
- `converter_get_bg_model_status()`, `converter_download_bg_model()`, `converter_cancel_bg_model_download()`.
- `converter_pick_images()`, `converter_inspect_images(paths)` (возвращает `preview_url` и `thumb_url`), `converter_extract_palette(image_path, color_count=6)`, `converter_pick_output_dir(current_dir="")`.
- `converter_start_image_batch(files, options)`, `converter_cancel_image_batch()`.
- `converter_pick_sequence_folder()`, `converter_pick_video_file()`, `converter_inspect_video_source(path_or_dir)` (возвращает `media_url`, `poster_url`, `mid_poster_url` для видео или `preview_frames` для секвенций).
- `converter_start_video_job(options)`, `converter_cancel_video_job()`.
- `converter_pick_audio_files()`, `converter_inspect_audio_files(paths)` (возвращает `media_url`, `duration`, `sample_rate`, `channels`), `converter_start_audio_batch(files, options)`, `converter_cancel_audio_batch()`.

### Инструмент 5: Апскейл (Upscaler)
- `upscaler_get_models_status()`, `upscaler_download_model(model_id)`, `upscaler_cancel_model_download(model_id)`, `upscaler_delete_model(model_id)`.
- `upscaler_pick_images()`, `upscaler_pick_folder()`, `upscaler_inspect_images(paths)`, `upscaler_pick_output_dir(current_dir="")`.
- `upscaler_start_batch(files, options)`, `upscaler_cancel_batch()`, `upscaler_save_result(staged_path)`, `upscaler_save_all_results(staged_paths)`, `upscaler_clear_staged(staged_paths=None)`.

### Глобальный Drag & Drop
- `handle_dropped_paths(paths)` -> контекстная маршрутизация в активный инструмент (включая `converter_audio` и `drop_error` при занятости или неподдерживаемом расширении).

## 2. Новые ключи настроек (`DEFAULT_SETTINGS` в `app/config.py`)

Все ключи проходят валидацию через `sanitize_settings_patch` (`app/render_domain.py`):
- `converter_favorite_presets`: `list[str]` (до 64 ID закреплённых пресетов конвертера).
- `cloudflare_tunnel_token`: `str` (токен Cloudflare Named Tunnel, передаётся в `cloudflared` через env `TUNNEL_TOKEN`).
- `cloudflare_tunnel_url`: `str` (`https://...` публичный URL Named Tunnel).
- Диктовка в курсор (F-01): `dictation_enabled`, `dictation_hotkey`, `dictation_sound_feedback`, `dictation_restore_clipboard`, `dictation_trailing_space`, `dictation_save_to_history`, `dictation_hud_position` (`bottom|top|hidden`).
- Карманный Whisper в Telegram (F-02): `tg_whisper_enabled`, `tg_whisper_diarize`, `tg_whisper_save_history`, `tg_whisper_reply_mode` (`text|text_and_txt|srt`), `tg_whisper_during_render` (`cpu|ask|defer`).

## 3. Шина событий Backend -> Frontend (`window.__onBackendEvent`)

Отправка идёт через `MultiToolAPI._emit(event_name, payload, target)` (`target`: `"main"`, `"settings"`, `"all"`).
Коалесцируемые события: `render_sample`, `transcribe_progress`, `live_transcript`, `converter_video_progress`, `converter_batch_progress`, `converter_audio_progress`, `converter_model_progress`, `upscaler_model_progress`, `upscaler_progress`.
Шумные события (отдельная очередь до 120): `render_log`.

| Событие | Target | Источник | Обработчик JS | Основные поля payload |
| :--- | :--- | :--- | :--- | :--- |
| `settings_updated` | `all` | `api.py` | `app.js` | `{settings}` |
| `themes_updated` | `all` | `api.py` | `app.js` | `{themes}` |
| `fonts_updated` | `all` | `api.py` | `app.js` | `{fonts, deleted_id?}` |
| `blender_installs_updated` | `all` | `api.py` | `app.js` | `{blender_installations}` |
| `hotkey_error` | `all` | `api.py` | `app.js` | `{error}` |
| `settings_focus_tab` | `settings` | `api.py` | `app.js` | `{tab}` |
| `telegram_bot_status` | `all` | `api.py`, `telegram_bot.py` | `app.js` | `{running, connected, last_error}` |
| `miniapp_status` | `all` | `api.py` | `app.js` | `{status, url, message, error, has_binary, mode?, local_port?}` |
| `shutdown_state_changed` | `all` | `render_service.py` | `app.js` -> `render.js` | `{scheduled, kind?, delay_sec?}` |
| `stats_updated` | `settings` | `transcriber_service.py` | `app.js` | `{stats}` |
| `switch_tool` | `main` | `api.py` (DnD) | `app.js` | `{tool}` |
| `drop_error` | `main` | `api.py` (DnD) | `app.js` | `{error}` |
| `project_loading` | `main` | `render_service.py` | `render.js` | `{blend_path, name}` |
| `project_load_error` | `main` | `render_service.py` | `render.js` | `{error}` |
| `project_loaded` | `main` | `render_service.py` | `render.js` | `{project, projects}` |
| `project_scenes_updated` | `main` | `render_service.py` | `render.js` | `{blend_path, scenes, projects}` |
| `render_started` | `main` | `render_service.py` | `render.js` | `{blend_path, blend_name, project, partial_frames?}` |
| `scene_progress` | `main` | `render_engine.py` | `render.js` | `{scene, status, scene_index, total_scenes, current_frame?, done_frames, total_frames, frame_event?, last_frame_time?, elapsed?, error?}` |
| `render_sample` | `main` | `render_engine.py` | `render.js` | `{scene, frame, sample, remaining, last_frame_time}` |
| `render_log` | `main` | `render_engine.py` | `render.js` | `{line}` |
| `render_pause_changed` | `main` | `render_engine.py` | `render.js` | `{paused, pause_requested}` |
| `queue_finished` | `main` | `render_engine.py` | `render.js` | `{blend_path, blend_name, completed, failed, stopped, total_elapsed}` |
| `telegram_result` | `main` | `render_service.py` | `render.js` | `{ok, error?}` |
| `apply_replacements_now` | `main` | `api.py` | `transcriber.js` | `{}` |
| `live_state` | `main` | `transcriber_service.py` | `transcriber.js` | `{busy, message?}` |
| `live_transcript` | `main` | `transcriber_service.py` | `transcriber.js` | `{text, append_to_id, windowed?}` |
| `transcribe_start` | `all` | `transcriber_service.py` | `transcriber.js` | `{title, source_type, source_name, append_to_id}` |
| `transcribe_status` | `main` | `transcriber_service.py` | `transcriber.js` | `{message}` |
| `transcribe_progress` | `main` | `transcriber_service.py` | `transcriber.js` | `{progress, partial_text, append_to_id}` |
| `transcribe_done` | `main` | `transcriber_service.py` | `transcriber.js` | `{item, updated}` |
| `transcribe_error` | `all` | `transcriber_service.py` | `transcriber.js` | `{error}` |
| `hotkey_start` / `hotkey_stop` | `main` | `api.py` | `transcriber.js` | `{}` |
| `viewer_files_dropped` | `main` | `api.py` | `viewer.js` | `{kind: "folder"|"images", paths}` |
| `converter_files_dropped` | `main` | `api.py` | `converter.js` | `{kind: "folder"|"images"|"video"|"audio", paths}` |
| `converter_model_progress` | `main` | `converter_service.py` | `converter.js` | `{status, percent, message?, error?, model_status?}` |
| `converter_batch_progress` | `main` | `converter_service.py` | `converter.js` | `{done, total, percent, message, file_index?, file_path?, file_status?, output_path?, out_preview_url?, size_label?, error?}` |
| `converter_batch_done` | `main` | `converter_service.py` | `converter.js` | `{ok, cancelled, completed, failed, output_dir, results, error?}` |
| `converter_video_progress` | `main` | `converter_service.py` | `converter.js` | `{done_frames, total_frames, percent, message, elapsed}` |
| `converter_video_done` | `main` | `converter_service.py` | `converter.js` | `{ok, cancelled, output_path?, output_dir?, filename?, size_bytes?, size_label?, frames?, preset?, is_audio?, media_url?, poster_url?, elapsed?, error?}` |
| `converter_audio_progress` | `main` | `converter_service.py` | `converter.js` | `{done, total, percent, message, file_index?, file_path?, file_status?, output_path?, out_media_url?, size_label?, error?}` |
| `converter_audio_done` | `main` | `converter_service.py` | `converter.js` | `{ok, cancelled, completed, failed, output_dir, results, error?}` |
| `upscaler_files_dropped` | `main` | `api.py` | `upscaler.js` | `{kind: "folder"|"images", paths}` |
| `upscaler_model_progress` | `main` | `upscaler_service.py` | `upscaler.js` | `{model_id, status, percent, message?, error?, models_status?}` |
| `upscaler_progress` | `main` | `upscaler_service.py` | `upscaler.js` | `{file_index, file_path, file_status, done_files, total_files, done_tiles, total_tiles, percent, eta_sec?, output_path?, suggested_name?, manual_save?, saved?, out_preview_url?, size_label?, error?, message, provider?}` |
| `upscaler_done` | `main` | `upscaler_service.py` | `upscaler.js` | `{ok, cancelled, completed, failed, manual_save?, output_dir, elapsed, results, error?}` |

## 4. Протокол Blender CLI (`app/render_engine.py` <-> `app/blender_scripts/`)

- **Инспекция:** `blender.exe -b -Y <blend> --python-exit-code 1 --python inspect_blend.py -- <out.json>`.
- **Рендер:** `blender.exe -b <blend> --python-exit-code 1 --python render_scene.py -- <job.json>` (привязан к Win32 Job Object).
- **Проверки в `render_scene.py`:** диапазон кадров через ленивый `range(...)` (лимит `500_000`), проверка `"FINISHED" in res` у `bpy.ops.render.render(...)`.
- **Структурированный вывод (`@@RQ@@<json>`):** `scene_start` (включая `media_type`), `frame_start`, `frame_done`, `paused`, `resumed`, `stopped`, `scene_done`, `error`.
- **Парсинг stdout:** `Sample (\d+)/(\d+)`, `Fra:(-?\d+)`, `Remaining:\s*([0-9:.]+)`, `Time:\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)`, `Saved:\s*'(.+)'$`, `Append frame (-?\d+)`.

## 5. Telegram Remote Bot (`app/telegram_bot.py`) и Mini App (`app/webapp_server.py`)

- Доступ: строго один `chat_id` из `settings.json`; сообщения старше 600 сек игнорируются; UNC-пути блокируются до обращения к ФС; ручные кадры ограничиваются `[-1_000_000, 1_000_000]`.
- `getUpdates` выполняется через `http.client.HTTPSConnection`, прерывается мгновенно при `stop()`. При HTTP 429 бот выдерживает `retry_after`.
- `send_latest_preview` запускается в фоновом потоке; `send_telegram_photo` используется только для `.png/.jpg/.jpeg/.webp` с fallback на `send_telegram_document`.
- **Mini App Server (`127.0.0.1:<random_port>`):**
  - Публичные: `GET /`, `/index.html`, `/health` (и `HEAD`).
  - Защищённые (`/api/*`, заголовок `X-Telegram-Init-Data`, `validate_telegram_init_data` проверяет ASCII `hash` и HMAC-SHA256):
    - `GET /api/state` -> включает `shutdown_kind` и `latest_preview.preview_key`.
    - `GET /api/browse?path=...`
    - `GET /api/preview` -> потоковая отдача с отслеживанием `headers_sent` (лимит 120 МБ); файлы `.exr/.hdr/.tif/.tiff/.tga/.dds/.psd` транскодируются в PNG (`max_side=1920`).
    - `POST /api/render/{start|pause|stop}`, `/api/project/{load|reload}`, `/api/scenes/update`, `/api/settings/update`, `/api/preview/send_chat`, `/api/power`.
- **Cloudflare Tunnel (`app/tunnel.py`):** поддерживает Quick Tunnel (`trycloudflare.com`, backoff при HTTP 429: 120/300/600/900 сек) и Named Tunnel (`cloudflared tunnel run` с `TUNNEL_TOKEN` в env).

## 6. Локальный HTTP-сервер Viewer / Converter (`app/services/viewer_service.py`)

Слушает `127.0.0.1:<random_port>`. Все маршруты требуют валидный `token` (`secrets.compare_digest`) и проверяют путь по allowlist (`_allowed_files` / `_allowed_dirs`), отклоняя UNC-пути и неразрешённые файлы кодом `403`.
- `GET /img?token=...&path=...&v=<mtime_ns>&max_side=<0..4096>&tone_map=<reinhard|clamp>` - отдача изображений с учётом EXIF-ориентации и кэшем `_PreviewCache` (LRU 128 МБ).
- `GET /media?token=...&path=...&v=<mtime_ns>` - потоковая отдача видео/аудио с поддержкой `Accept-Ranges: bytes` и `HTTP 206 Partial Content` для `<video>` и `<audio>` предпросмотра.
- `GET /video_frame?token=...&path=...&v=<mtime_ns>&t=<sec>&max_side=<64..2048>` - извлечение одиночного кадра видео в PNG через PyAV (fallback-постер для кодеков, не поддерживаемых WebView2).
