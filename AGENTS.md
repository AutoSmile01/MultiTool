---
description: Главная ИИ-документация проекта MultiTool (Windows desktop toolkit на Python + pywebview + vanilla JS). Загружается автоматически при старте чатов в проекте.
---

# MultiTool - ИИ-справочник проекта

Десктопный мультитул под Windows x64 с верхней панелью рабочих пространств (в стиле Blender Workspaces), единым окном настроек, системой CSS-тем и удалённым управлением через Telegram (чат-бот + Mini App через Cloudflare Quick/Named Tunnel).

## 1. Состав инструментов

1. **Blender Рендер (`render`)** - чтение `.blend`, последовательный рендер сцен (под Win32 Job Object), переопределение качества (сэмплы, Adaptive Sampling, разрешение, деноиз, Cycles/EEVEE, GPU/CPU, формат), двухэтапная пауза между кадрами, Frame Checker (поиск пропусков и битых кадров + дорендер), действия после финиша (звук, папка, сон, выключение ПК), Telegram-бот и Mini App.
2. **Аудио в текст (`transcriber`)** - запись с микрофона (`sounddevice`) и расшифровка медиафайлов локально через `faster-whisper` (`CTranslate2`, CUDA/CPU с автовыгрузкой VRAM при простое и перед рендером), режим «Диктовка в курсор» (Push-to-Type: отдельный хоткей, отмена по `Esc`, плавающий HUD `WS_EX_NOACTIVATE`, вставка через `SendInput` с восстановлением буфера), «Карманный Whisper» в Telegram-боте (голосовые/кружки/аудио/видео до 20 МБ, очередь, подписи `ru/en/srt/speakers`, кнопки `TXT/SRT/Спикеры`, `/whisper`), скользящее окно live-предпросмотра (34 сек), диаризация (`WeSpeaker ResNet34-LM` ONNX + fallback), автозамена слов, мульти-хоткей (`Win32 RegisterHotKey`), история (до 300 записей, sidecar `data/history/<id>.json`) и экспорт (`.txt`, `.md`, `.srt`).
3. **Просмотр (`viewer`)** - Lookdev-вьюер: A/B сравнение рендеров (выбор сразу 2 кадров, плавающая кнопка `+ Выбрать кадр B/A`, режимы `Шторка / Рядом / Разница`, blink-переключение `1`/`2`, зум к курсору, переключение каналов `RGB / Alpha matte / Luma`, EXR/HDR tone mapping `Reinhard / Clamp`) и Flipbook-проигрыватель секвенций через защищённый allowlist HTTP-сервер (`/img`, `/media`, `/video_frame`).
4. **Конвертер (`converter`)** - 3 режима (`Фото`, `Видео и секвенции`, `Аудио`), верхняя панель `Из -> В` в стиле онлайн-конвертеров, 29 пресетов с фильтрацией по категориям и закреплением избранных (`converter_favorite_presets`), живой предпросмотр выбранного файла во всех режимах (`Исходник | Результат`, `<video>`, скраббер секвенций, `<audio>`), 12 форматов фото (`PNG/JPEG/WebP/AVIF/TIFF/BMP/ICO/GIF/TGA/DDS/QOI/PDF` + ресайз + удаление фона `u2netp.onnx` + палитра HEX/RGB), 19 пресетов видео/анимации/извлечения аудио (`MP4 H.264/H.265/AV1`, `MKV`, `MOV`, `ProRes 422 HQ/4444` с альфой, `WebM VP9/AV1` с альфой, `AVI`, `GIF`, `WebP anim`, `MP3/WAV/FLAC/M4A/AAC/OGG/Opus`) и 7 форматов пакетной конвертации аудио.
5. **Апскейл (`upscaler`, `Ctrl+5`)** - локальный AI-апскейлер 2x / 4x / точный размер на `onnxruntime-gpu` (`CUDAExecutionProvider` + CPU fallback), 5 базовых моделей ONNX (`RealESRGAN x4plus`, `4x NMKD-Siax`, `4x-UltraSharp`, `RealESRGAN x2plus`, `RealESRGAN x4 Art`) + восстановление лиц 2-м проходом (`RetinaFace 10G` + `CodeFormer` / `GFPGAN v1.4`) с проверкой SHA-256, тайловый инференс с плавным блендингом, бесшовный `wrap`-режим для 3D PBR-текстур, сохранение альфы с очисткой ореолов, превью со шторкой и автовыгрузка VRAM (300 сек + перед Blender-рендером).

## 2. Навигация по глубокой документации

Читай эти файлы по мере задачи, не перегружая контекст лишним:

- `docs/ai/ARCHITECTURE.md` - карта модулей, ответственность сервисов, потоки, блокировки, жизненный цикл запуска/выхода, схемы JSON в `data/`, маршрутизация Drag & Drop.
- `docs/ai/CONTRACTS.md` - белый список `JSBridgeFacade` (`_JS_EXPOSED_METHODS`), все события `window.__onBackendEvent`, протокол Blender `@@RQ@@`, Telegram-бот, REST API Mini App, локальный HTTP-сервер Viewer (`/img`, `/media`, `/video_frame`).
- `docs/ai/TOOLS_AND_UI.md` - устройство фронтенда всех 4 инструментов, откреплённое окно `#settings`, система 10 CSS-тем, Container Queries и `--ui-zoom`, `miniapp.html`, сборка `MultiTool.exe` и GitHub Actions.
- `docs/ai/AUDIT.md` - реестр аудита и статус исправлений (76 открытых пунктов нового аудита: 3 P0, 26 P1, 33 P2, 14 P3; плюс 88 закрытых в архиве).

## 3. Стек, окружение и базовые команды (Windows PowerShell 5.1)

Системный `python` в `PATH` не гарантирован. Всегда используй локальный `.venv` и `uv` (`pyproject.toml`, Python 3.12).

- Установка/синхронизация зависимостей:
  `install.bat` (или `uv sync --frozen --python 3.12`)
- Запуск приложения:
  `MultiTool.exe` или `run.bat` или `.\.venv\Scripts\pythonw.exe -m app.main`
- Запуск с отладкой WebView2 DevTools:
  `$env:MULTITOOL_DEBUG="1"; .\.venv\Scripts\python.exe -m app.main`
- Проверка синтаксиса Python и JS:
  `.\.venv\Scripts\python.exe -m compileall -q app tests`
  `node --check app/web/app.js; node --check app/web/render.js; node --check app/web/transcriber.js; node --check app/web/viewer.js; node --check app/web/converter.js; node --check app/web/upscaler.js`
- Прогон автотестов (46 тестов в `tests/test_motion_tools.py`, `tests/test_audit_fixes.py` и `tests/test_roadmap_features.py`):
  `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- Сборка нативного лаунчера `MultiTool.exe` из `app/assets/launcher.cs`:
  `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /codepage:65001 /target:winexe /optimize /r:System.Windows.Forms.dll /win32icon:app\assets\icon.ico /out:MultiTool.exe app\assets\launcher.cs`
- Перегенерация иконок (`icon.ico`, `icon.png`, `icon.svg`):
  `.\.venv\Scripts\python.exe app\assets\generate_icon.py`

## 4. Карта файлов проекта

```text
MultiTool/
  AGENTS.md                        # Этот файл (автозагрузка ИИ, строго < 24 КБ)
  docs/ai/                         # ARCHITECTURE.md, CONTRACTS.md, TOOLS_AND_UI.md, AUDIT.md
  pyproject.toml / uv.lock         # Зависимости (faster-whisper, av, onnxruntime, pywebview, pillow, sounddevice, pynput)
  install.bat / run.bat            # Установка и запуск
  MultiTool.exe                    # Скомпилированный WinForms-лаунчер (в .gitignore)
  .github/workflows/release.yml    # Сборка Windows x64 zip-релиза по тегу v*
  app/
    main.py                        # Точка входа: CUDA DLL, SingleInstanceGuard, pywebview, TrayManager, DnD
    api.py                         # MultiToolAPI + JSBridgeFacade (_JS_EXPOSED_METHODS)
    config.py                      # Пути, DEFAULT_SETTINGS, атомарная запись JSON, sidecar history, экспорт TXT/MD/SRT
    render_domain.py               # Константы, sanitize_settings_patch, sanitize_remote_scenes, ETA, поиск превью, scan_scene_frames
    render_engine.py               # inspect_blend_file и RenderQueueRunner (subprocess Blender + Job Object + @@RQ@@)
    media_utils.py                 # EXR/HDR->sRGB через PyAV, load_image_pil, probe_image_metadata, парсер секвенций
    audio_recorder.py              # Запись микрофона (sounddevice WASAPI/DS, ресемплинг 16kHz, скользящее окно)
    transcriber.py                 # WhisperEngine (faster-whisper + CUDA/CPU fallback + VRAM unload + overlap-add HPF)
    diarizer.py                    # SpeakerDiarizer (WeSpeaker ResNet34-LM ONNX + UPGMA cosine clustering)
    telegram_bot.py                # TelegramRemoteBot (long-polling, inline-панель, браузер диска, питание ПК)
    telegram_notifier.py           # Клиент Telegram Bot API (HTTPSConnection для getUpdates + multipart + HTML-truncate)
    webapp_server.py               # MiniAppServer (127.0.0.1 HTTP, HMAC-SHA256 initData, REST /api/*, PNG transcode)
    tunnel.py                      # CloudflareTunnelManager (Quick Tunnel + Named Tunnel + Job Object)
    system_utils.py                # SingleInstanceGuard, Win32 Job Object, UNC guard, автозагрузка, сон/выключение, диски
    window_utils.py                # Иконки Win32/WinForms, Taskbar relaunch, буфер обмена, WindowEventDispatcher
    hotkey_manager.py              # HotkeyManager (мульти-хоткей Win32 RegisterHotKey + Esc-отмена диктовки)
    dictation_hud.py               # DictationHUD (плавающий Win32-индикатор WS_EX_NOACTIVATE для диктовки)
    tray.py                        # TrayManager (WinForms NotifyIcon на UI-потоке pywebview)
    blender_scripts/
      inspect_blend.py             # Скрипт внутри Blender (-b -Y) для чтения сцен в JSON
      render_scene.py              # Скрипт внутри Blender (-b) для рендера с паузой/стопом и @@RQ@@
    services/
      appearance_service.py        # Темы CSS, кэш шрифтов base64, безопасное открытие папок
      render_service.py            # Проекты, кэш Blender, запуск RenderQueueRunner, питание ПК, Frame Checker
      transcriber_service.py       # Запись, скользящий live-цикл, Whisper worker, история, спикеры, экспорт
      viewer_service.py            # Локальный HTTP-сервер /img, /media (Range 206), /video_frame (allowlist + LRU 128 MB)
      converter_service.py         # Пакет фото, u2netp.onnx, палитра, PyAV видео/анимации/пакет аудио
      upscaler_service.py          # Локальный AI-апскейлер ONNX GPU/CPU, тайлинг, бесшовный wrap-режим, загрузка моделей
    web/
      index.html                   # Единый HTML для главного окна и окна настроек (#settings)
      styles.css                   # Базовые стили, токены :root, --ui-zoom, Container Queries, раскладка 5 инструментов
      app.js                       # window.MT, __onBackendEvent, настройки, темы, шрифты
      render.js                    # MT.modules.render
      transcriber.js               # MT.modules.transcriber
      viewer.js                    # MT.modules.viewer
      converter.js                 # MT.modules.converter
      upscaler.js                  # MT.modules.upscaler
      miniapp.html                 # Автономный однофайловый клиент Telegram Mini App
    assets/
      launcher.cs / generate_icon.py / icon.{ico,png,svg}
  themes/*.css                     # 10 встроенных CSS-тем с шапкой @name / @category / @desc
  tests/                           # test_motion_tools.py + test_audit_fixes.py (33 теста)
  data/                            # Runtime-данные (в .gitignore): settings.json, projects.json, history.json, history/, models/
```

## 5. Ключевые архитектурные инварианты и правила правок

### Потоки, блокировки и события UI
- **Нельзя вызывать `window.evaluate_js` напрямую из рабочих потоков.** Все события бэкенд -> UI идут через `api._emit(event_name, payload, target)` -> `WindowEventDispatcher` (`app/window_utils.py`). Диспетчер отслеживает `_closed_windows` и коалесцирует частые прогресс-события.
- **WinForms / Tray только на UI-потоке.** `TrayManager` и `bring_window_to_front` обязаны проверять `IsHandleCreated` и использовать `BeginInvoke`.
- **Порядок инициализации CUDA.** В `app/main.py` вызов `register_cuda_dlls()` должен оставаться до импорта `ctranslate2`/`faster-whisper`. DLL регистрируются через `os.add_dll_directory`, а не через `PATH`.
- **Атомарная запись файлов.** Все JSON-файлы и экспортируемые тексты писать только через `write_json_atomic` / `write_text_atomic` (`app/config.py`).

### Контракты между Python и JS
- **Белый список JS-API:** любой новый метод для вызова из JS нужно добавить в `_JS_EXPOSED_METHODS` в `app/api.py`, иначе `JSBridgeFacade` не откроет его для `window.pywebview.api`.
- **Глобальное пространство фронтенда:** `app.js` создаёт `window.MT` и роутер `window.__onBackendEvent(eventName, payload)`. Модули в `MT.modules.{render,transcriber,viewer,converter}` реализуют `init()`, `onBackendEvent()`, опционально `onSettingsUpdated()`, `onActivated()`, `onDeactivated()`.
- **Изменение настроек:** любую новую настройку добавляй сразу в `DEFAULT_SETTINGS` (`config.py`), `sanitize_settings_patch` (`render_domain.py`), при необходимости `ALLOWED_REMOTE_SETTINGS` (`render_domain.py`) и UI (`index.html` + `app.js` / `miniapp.html`).
- **Удалённое изменение сцен:** всегда пропускать через `sanitize_remote_scenes` (`app/render_domain.py`).

### Безопасность
- **Секреты:** в `data/settings.json` хранятся `telegram_bot_token`, `telegram_chat_id`, `cloudflare_tunnel_token`. Никогда не логировать токены в UI/ошибках; `TUNNEL_TOKEN` передаётся в `cloudflared` через env, не в CLI.
- **Mini App Auth:** все `/api/*` эндпоинты `MiniAppServer` требуют валидную HMAC-SHA256 подпись `X-Telegram-Init-Data` и совпадение `user.id == telegram_chat_id`.
- **Viewer HTTP:** слушает `127.0.0.1`, проверяет `token` (`secrets.compare_digest`), блокирует UNC-пути и отдаёт только файлы/папки из allowlist (`_allowed_files` / `_allowed_dirs`). `get_server_info()` не раскрывает `token`.
- **Границы путей:** удалённые файловые операции проверяют `is_unc_path()` и `is_path_within_root()` до обращения к ФС.

### Интерфейс, дизайн-система и темы
- **Базовый визуал:** `Deep Slate` (`#080c14` / `#0f1624` + `#3b82f6`). В десктопном UI и документации только векторные SVG (стиль Lucide), без эмодзи и длинных тире.
- **Иконка приложения:** плоская геометрия `#080c14` + `#3b82f6`, генерируется из `app/assets/generate_icon.py`.
