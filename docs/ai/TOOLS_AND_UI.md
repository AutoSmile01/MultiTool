# Инструменты, UI, темы и сборка MultiTool

Справочник по фронтенд-модулям, системе оформления, Mini App и процессу сборки релизов.

## 1. Устройство десктопного фронтенда (`app/web/`)

Стек: чистый HTML + CSS + модульный vanilla JS без сборщиков (работает внутри Edge WebView2 через `pywebview`).
Контейнеры `.main-area`, `.sidebar` и `.settings-content` используют CSS Container Queries (`@container main`, `@container sidebar`, `@container settings`) для адаптивных сеток, доков и элементов управления независимо от ширины боковой панели и `--ui-zoom`.
Минимальный размер главного окна снижен до `640x520` (окна настроек - до `560x460`).

### Перетаскиваемые границы панелей (Splitters) и сворачивание сайдбара
- **Боковая панель (`#sidebar-resizer`, `sidebar_width`)**: плавное изменение ширины (`190..560 px`, с учётом `--ui-zoom` и авто-зажимом на узких окнах), сворачивание при перетаскивании левее `120 px`, кнопкой `#btn-toggle-sidebar` в верхней панели или хоткеем `Ctrl+B` (`sidebar_collapsed`).
- **Внутренние разделители**:
  - Навигация окна настроек (`#settings-nav-resizer`, `settings_nav_width`, `150..320 px`).
  - Разделитель между очередью и предпросмотром в Конвертере (`.conv-split-resizer`, `conv_split_ratio`, `0.30..0.72`, в узких контейнерах складывается в колонку).
  - Высота лога Blender (`#render-log-resizer`, `render_log_height`, `110..560 px`).
  - Высота списка моделей и окна предпросмотра в Апскейлере (`#up-sidebar-resizer`, `up_models_height`, `130..520 px`; `#up-preview-resizer`, `up_preview_height`, `200..680 px`).
- Все разделители поддерживают двойной клик для сброса, клавиатурное управление (`Arrow*`, `Shift+Arrow*`, `Home`) и сохраняются в `data/settings.json` + `localStorage`. Сброс размеров окна в настройках (`reset_window_size`) также возвращает исходные пропорции панелей.
- В `viewer.js` и `transcriber.js` подключён `ResizeObserver`, поэтому холсты A/B, таймлайн Flipbook и звуковая волна перерисовываются мгновенно при перетаскивании границ.

Порядок подключения скриптов в `app/web/index.html`:
1. `app.js` - инициализирует `window.MT`, управляет вкладками (`Ctrl+1..5`, `Ctrl+B` для боковой панели, `Ctrl+,` для настроек, колесо мыши по верхней панели), вызывает `onDeactivated()` у предыдущей вкладки, управляет перетаскиваемыми границами панелей, общим Drag & Drop overlay, темами (с fallback на `deep-slate`), шрифтами (экранированный `FontFace` и `document.fonts.delete`), акцентами, окном настроек (`#settings`) и роутингом `window.__onBackendEvent`.
2. `render.js` (`MT.modules.render`) - очередь Blender, слайдеры качества, клик по имени сцены переключает чекбокс, 2-шаговая пауза (`Пауза после кадра...` -> `На паузе`), кнопка «Открыть папку» в доке после завершения рендера, Frame Checker с защитой от устаревших ответов (`checkSeq`) и сбросом при смене диапазона/папки, баннер отмены выключения/сна ПК.
3. `transcriber.js` (`MT.modules.transcriber`) - запись с микрофона, адаптивная canvas-волна, явный чип переключения режима «Дозапись / Новая» в доке, блокировка редактора (`readOnly`) во время записи/расшифровки, `flushAutosave()` перед действиями, инлайн-переименование спикеров с проверкой `activeItemId`, точечное обновление заголовка в списке истории.
4. `viewer.js` (`MT.modules.viewer`) - переработанный Lookdev-вьюер:
   - Выбор сразу 2 кадров («Выбрать 2 кадра (A и B)»), плавающая кнопка `+ Выбрать кадр B / A` прямо на сцене при 1 загруженном слоте, интерактивная нижняя панель `.ab-meta-bar` (клик по A или B открывает выбор файла).
   - 3 режима сравнения: `Шторка` (`wipe`), `Рядом` (`side`), `Разница` (`diff` `|A - B| x 4`), плюс быстрое переключение клавишами `1`/`2` (blink-compare).
   - Горячие клавиши: `S` (поменять A/B), `F` (вписать), `R`/`A`/`L` (каналы RGB / grayscale Alpha matte / Rec.709 Luma).
   - Масштабирование колесом к точке под курсором, переключатель `EXR: Reinhard / Clamp` для EXR/HDR.
   - Flipbook с байтовым окном prefetch, `seqGen` и автопаузой при уходе со вкладки (`onDeactivated`).
5. `converter.js` (`MT.modules.converter`) - переработанный конвертер с 3 режимами (`Фото`, `Видео и секвенции`, `Аудио`):
   - Верхняя панель в стиле онлайн-конвертеров `Из [формат] -> В [формат]` + кнопка выбора файла, двусторонне синхронизированная с активным режимом.
   - Единая боковая панель с каталогом из 29 пресетов, фильтрацией по категориям (`Все`, `Избранные`, `Фото`, `Видео`, `Аудио`, `3D / VFX`) и закреплением избранных пресетов звёздочкой (сохраняется в `settings.json -> converter_favorite_presets`, избранные поднимаются наверх).
   - Живой предпросмотр выбранного файла во всех 3 режимах:
     - **Фото:** превью на шахматке, переключатель `Исходник | Результат` и сравнение размера после конвертации, кнопки `Апскейл`, `Палитра`, `Сравнить A/B` (`MT.openInViewerAB`). 12 выходных форматов: `PNG`, `JPEG`, `WEBP`, `AVIF`, `TIFF`, `BMP`, `ICO`, `GIF`, `TGA`, `DDS`, `QOI`, `PDF`.
     - **Видео и секвенции:** встроенный `<video controls>` через `/media` (HTTP Range 206) с fallback на `/video_frame` PNG-постер; для секвенций слайдер-скраббер по ключевым кадрам и кнопка «Открыть во Flipbook». 19 выходных пресетов (`MP4 H.264/H.265/AV1`, `MKV H.264/H.265`, `MOV H.264`, `ProRes 422 HQ/4444`, `WebM VP9/AV1`, `AVI`, `GIF`, `WebP anim`, извлечение `MP3/WAV/FLAC/M4A/AAC/OGG/Opus`), выбор разрешения (`480p..4K`), «Без звука», целевой размер МБ и сброс папки вывода.
     - **Аудио:** пакетная очередь, встроенный `<audio controls>` с переключением `Исходник | Результат`, кнопка передачи в «Аудио в текст». 7 выходных форматов: `MP3`, `WAV`, `FLAC`, `M4A`, `AAC`, `OGG`, `Opus` с настройкой битрейта, частоты и каналов.
6. `upscaler.js` (`MT.modules.upscaler`, `Ctrl+5`) - 5-я вкладка локального AI-апскейла:
   - Боковая панель с карточками 5 базовых ONNX-моделей (`RealESRGAN x4plus`, `4x NMKD-Siax`, `4x-UltraSharp`, `RealESRGAN x2plus`, `RealESRGAN x4 Art`) с пометками назначения/ограничений, загрузкой с прогрессом и SHA-256 проверкой, и очередью изображений.
   - Блок восстановления лиц (`CodeFormer` с ползунком Fidelity и `GFPGAN v1.4` поверх `RetinaFace 10G`) с предупреждением при выборе нефотографической базовой модели.
   - Живой предпросмотр `Исходник | Результат | Шторка`, бесшовный режим для 3D PBR-текстур (`wrap`), сохранение альфы, свернутый блок тайлинга и координация VRAM с Blender.

### Кросс-инструментальные переходы (`window.MT`)
- `MT.openInViewerAB(pathA, pathB)` - из Converter / Upscaler -> Viewer (A/B).
- `MT.openInViewerFlipbook(folderOrFilePath)` - из RenderQueue / Converter -> Viewer (Flipbook).
- `MT.openInConverterSequence(folderPath, fps)` - из RenderQueue / Viewer -> Converter (Видео и секвенции).
- `MT.openInConverterImages(paths)` - из Upscaler -> Converter (Фото).
- `MT.openInTranscriberAudio(audioPath)` - из Converter (аудио/извлечённая дорожка) -> Transcriber.
- `MT.openInUpscaler(paths)` - из Converter -> Upscaler.

## 2. Откреплённое окно настроек (`#settings`)

- Второе нативное окно `pywebview` (`840x660`), работающее через `JSBridgeFacade` и загружающее `index.html#settings:<tab>`.
- Вкладки: `appearance`, `fonts`, `system`, `blender`, `telegram` (включая поля Cloudflare Named Tunnel), `engine`, `replacements`, `storage` (включая кнопку очистки временных записей `data/recordings`), `stats`.
- Зависимые контролы блокируются через `setContainerDisabled(el, disabled)` (`.disabled` + `inert`).

## 3. Система CSS-тем, акцентов и масштаба

10 встроенных тем в `themes/*.css`:
- `standard`: `deep-slate` (базовая), `obsidian-mono`, `midnight-violet`
- `style`: `cyber`, `detroit`, `fox`, `frutiger-aero`, `marathone`, `spider-verse`, `subject-a34`
- `custom`: пользовательские `.css` (валидация UTF-8 и лимит 2 МБ при импорте).
- В `subject-a34.css` скан-луч анимируется через GPU `transform: translateY(...)`, шрифты берут `var(--font-ui)` / `var(--font-transcript)`.
- В `frutiger-aero.css` повышена контрастность `--danger`/`--success`/`--warning` и `.rec-core`.
- В `detroit.css` `.btn-primary` использует `var(--on-accent)` и имеет явное состояние `:hover`.

## 4. Telegram Mini App (`app/web/miniapp.html`)

- Автономный однофайловый HTML+CSS+JS, подключающий `telegram-web-app.js`.
- Отслеживает изменения превью по `preview_key`, отображает `shutdown_kind` (выключение или сон), поддерживает двухэтапную паузу (`pause_requested`) и блокирует повторные нажатия (`actionBusy`).

## 5. Сборка, установка и релизы

- **`install.bat`**: проверяет/ставит `uv`, выполняет `uv sync --frozen --python 3.12` (при наличии `uv.lock`), компилирует `MultiTool.exe`.
- **`app/assets/launcher.cs`**: WinForms-лаунчер без окна консоли.
- **`.github/workflows/release.yml`**: проверяет `compileall -q app tests`, прогоняет `unittest discover -s tests -v`, компилирует `MultiTool.exe` и публикует Windows x64 zip-релиз.
