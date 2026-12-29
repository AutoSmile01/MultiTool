"""Lookdev Viewer & Media Preview service: allowlisted local HTTP server (/img, /media, /video_frame) and Flipbook loader."""
from __future__ import annotations

import io
import mimetypes
import re
import secrets
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import av
from PIL import Image

from ..media_utils import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    MAX_SEQUENCE_SLOTS,
    VIDEO_EXTENSIONS,
    detect_sequence_in_folder,
    format_file_size,
    load_image_pil,
    probe_image_metadata,
)
from ..system_utils import is_unc_path

_MAX_CACHE_BYTES = 128 * 1024 * 1024  # 128 MB in-memory preview cache
_DIRECT_BROWSER_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".avif", ".ico"}
_MEDIA_STREAM_EXTS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | {".gif"}
_STREAM_CHUNK = 64 * 1024
_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)", re.IGNORECASE)

_MIME_OVERRIDES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wma": "audio/x-ms-wma",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
}


class _PreviewCache:
    """Thread-safe byte-bounded LRU cache for decoded/resized image previews."""

    def __init__(self, max_bytes: int = _MAX_CACHE_BYTES) -> None:
        self._lock = threading.Lock()
        self._max_bytes = max_bytes
        self._total_bytes = 0
        self._store: OrderedDict[tuple[Any, ...], tuple[bytes, str]] = OrderedDict()

    def get(self, key: tuple[Any, ...]) -> tuple[bytes, str] | None:
        with self._lock:
            val = self._store.get(key)
            if val is not None:
                self._store.move_to_end(key)
            return val

    def put(self, key: tuple[Any, ...], data: bytes, content_type: str) -> None:
        size = len(data)
        if size > self._max_bytes // 2:
            return
        with self._lock:
            old = self._store.pop(key, None)
            if old is not None:
                self._total_bytes -= len(old[0])
            self._store[key] = (data, content_type)
            self._total_bytes += size
            while self._total_bytes > self._max_bytes and self._store:
                _, evicted = self._store.popitem(last=False)
                self._total_bytes -= len(evicted[0])

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._total_bytes = 0


class ViewerService:
    """Serves allowlisted local images, video frames, and Range-capable media streams for Viewer & Converter."""

    def __init__(self, host_api: Any) -> None:
        self._api = host_api
        self._lock = threading.Lock()
        self._token = secrets.token_urlsafe(16)
        self._allowed_files: OrderedDict[str, None] = OrderedDict()
        self._allowed_dirs: OrderedDict[str, None] = OrderedDict()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port = 0
        self._cache = _PreviewCache()
        self._start_server()

    # ------------------------------------------------------------------
    # Allowlist Security (blocks arbitrary disk read & UNC/SMB probes)
    # ------------------------------------------------------------------
    def allow_file(self, path: str | Path) -> None:
        raw = str(path or "").strip()
        if not raw or is_unc_path(raw):
            return
        try:
            norm = str(Path(raw).resolve()).lower()
        except OSError:
            return
        with self._lock:
            self._allowed_files[norm] = None
            self._allowed_files.move_to_end(norm)
            while len(self._allowed_files) > 16000:
                self._allowed_files.popitem(last=False)

    def allow_dir(self, directory: str | Path) -> None:
        raw = str(directory or "").strip()
        if not raw or is_unc_path(raw):
            return
        try:
            norm = str(Path(raw).resolve()).lower()
        except OSError:
            return
        with self._lock:
            self._allowed_dirs[norm] = None
            self._allowed_dirs.move_to_end(norm)
            while len(self._allowed_dirs) > 512:
                self._allowed_dirs.popitem(last=False)

    def _resolve_allowed_path(self, raw_path: str) -> Path | None:
        raw = str(raw_path or "").strip()
        if not raw or is_unc_path(raw):
            return None
        try:
            p = Path(raw).resolve()
        except OSError:
            return None
        key = str(p).lower()
        with self._lock:
            if key in self._allowed_files:
                return p
            if self._allowed_dirs:
                for parent in p.parents:
                    if str(parent).lower() in self._allowed_dirs:
                        return p
        return None

    # ------------------------------------------------------------------
    # Local HTTP Server (/img, /media, /video_frame)
    # ------------------------------------------------------------------
    def _start_server(self) -> None:
        service = self

        class _MediaHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 10

            def setup(self) -> None:
                super().setup()
                self.close_connection = True

            def end_headers(self) -> None:
                self.send_header("Connection", "close")
                super().end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Range")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_HEAD(self) -> None:
                self._handle_request(head_only=True)

            def do_GET(self) -> None:
                self._handle_request(head_only=False)

            def _handle_request(self, *, head_only: bool) -> None:
                parsed = urlparse(self.path)
                route = parsed.path
                if route not in ("/img", "/media", "/video_frame"):
                    self._send_err(404, "Not found", head_only=head_only)
                    return

                qs = parse_qs(parsed.query)
                token = (qs.get("token") or [""])[0]
                if not secrets.compare_digest(token, service._token):
                    self._send_err(403, "Forbidden", head_only=head_only)
                    return

                raw_path = (qs.get("path") or [""])[0]
                if not raw_path:
                    self._send_err(400, "Missing path", head_only=head_only)
                    return

                p = service._resolve_allowed_path(raw_path)
                if p is None:
                    self._send_err(403, "Path not allowed", head_only=head_only)
                    return

                if route == "/img":
                    self._serve_img(p, qs, head_only=head_only)
                elif route == "/video_frame":
                    self._serve_video_frame(p, qs, head_only=head_only)
                else:
                    self._serve_media(p, head_only=head_only)

            def _serve_img(self, p: Path, qs: dict[str, list[str]], *, head_only: bool) -> None:
                if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                    self._send_err(404, "Image not found", head_only=head_only)
                    return
                try:
                    max_side = int((qs.get("max_side") or ["0"])[0] or 0)
                except ValueError:
                    max_side = 0
                max_side = max(0, min(4096, max_side))
                tone_map = (qs.get("tone_map") or qs.get("tm") or ["reinhard"])[0]
                if tone_map not in ("reinhard", "clamp"):
                    tone_map = "reinhard"

                try:
                    data, content_type = service._render_image_bytes(
                        p, max_side=max_side, tone_map=tone_map
                    )
                except Exception as exc:
                    self._send_err(500, f"Decode error: {exc}", head_only=head_only)
                    return

                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "private, max-age=120")
                self.end_headers()
                if not head_only:
                    try:
                        self.wfile.write(data)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass

            def _serve_video_frame(self, p: Path, qs: dict[str, list[str]], *, head_only: bool) -> None:
                if not p.is_file() or p.suffix.lower() not in (VIDEO_EXTENSIONS | {".gif", ".webp"}):
                    self._send_err(404, "Video not found", head_only=head_only)
                    return
                try:
                    max_side = int((qs.get("max_side") or ["960"])[0] or 960)
                except ValueError:
                    max_side = 960
                max_side = max(64, min(2048, max_side))
                try:
                    t_sec = max(0.0, float((qs.get("t") or ["0"])[0] or 0.0))
                except ValueError:
                    t_sec = 0.0

                try:
                    data, content_type = service._render_video_frame_bytes(
                        p, t_sec=t_sec, max_side=max_side
                    )
                except Exception as exc:
                    self._send_err(500, f"Frame decode error: {exc}", head_only=head_only)
                    return

                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "private, max-age=120")
                self.end_headers()
                if not head_only:
                    try:
                        self.wfile.write(data)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass

            def _serve_media(self, p: Path, *, head_only: bool) -> None:
                ext = p.suffix.lower()
                if not p.is_file() or ext not in _MEDIA_STREAM_EXTS:
                    self._send_err(404, "Media not found", head_only=head_only)
                    return
                try:
                    total_size = p.stat().st_size
                except OSError:
                    self._send_err(404, "Media unreadable", head_only=head_only)
                    return

                mime = _MIME_OVERRIDES.get(ext) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                range_hdr = self.headers.get("Range") or ""
                start = 0
                end = max(0, total_size - 1)
                status_code = 200

                if range_hdr and total_size > 0:
                    m = _RANGE_RE.match(range_hdr.strip())
                    if m:
                        s_raw, e_raw = m.group(1), m.group(2)
                        if s_raw == "" and e_raw != "":
                            suffix_len = int(e_raw)
                            start = max(0, total_size - suffix_len)
                            end = total_size - 1
                        else:
                            start = int(s_raw) if s_raw else 0
                            end = int(e_raw) if e_raw else (total_size - 1)
                        if start >= total_size or start > end:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{total_size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        end = min(end, total_size - 1)
                        status_code = 206

                content_length = (end - start + 1) if total_size > 0 else 0
                headers_sent = False
                try:
                    with p.open("rb") as fh:
                        if start > 0:
                            fh.seek(start)
                        self.send_response(status_code)
                        self.send_header("Content-Type", mime)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Length", str(content_length))
                        if status_code == 206:
                            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Cache-Control", "private, max-age=60")
                        self.end_headers()
                        headers_sent = True
                        if head_only or content_length <= 0:
                            return
                        remaining = content_length
                        while remaining > 0:
                            chunk = fh.read(min(_STREAM_CHUNK, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except OSError as exc:
                    if not headers_sent:
                        self._send_err(500, f"Read error: {exc}", head_only=head_only)

            def _send_err(self, code: int, msg: str, *, head_only: bool = False) -> None:
                body = msg.encode("utf-8", errors="replace")
                self.send_response(code)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                if not head_only:
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

        try:
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _MediaHandler)
            srv.daemon_threads = True
            self._server = srv
            self._port = int(srv.server_address[1])
            self._thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.4},
                daemon=True,
                name="MultiTool-ViewerServer",
            )
            self._thread.start()
        except Exception:
            self._server = None
            self._port = 0

    def shutdown(self) -> None:
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self._cache.clear()
        with self._lock:
            self._allowed_files.clear()
            self._allowed_dirs.clear()

    def get_server_info(self) -> dict[str, Any]:
        # Never expose the server token to JS global state
        return {
            "base_url": f"http://127.0.0.1:{self._port}" if self._port else "",
            "port": self._port,
        }

    def build_image_url(
        self,
        path: str | Path,
        *,
        max_side: int = 0,
        tone_map: str = "reinhard",
        allow: bool = True,
    ) -> str:
        if not self._port:
            return ""
        p = Path(path)
        if allow:
            self.allow_file(p)
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            mtime = 0
        q_path = quote(str(p), safe="")
        url = f"http://127.0.0.1:{self._port}/img?token={self._token}&path={q_path}&v={mtime}"
        if max_side > 0:
            url += f"&max_side={int(max_side)}"
        if tone_map != "reinhard":
            url += f"&tone_map={tone_map}"
        return url

    def build_media_url(self, path: str | Path) -> str:
        if not self._port:
            return ""
        p = Path(path)
        self.allow_file(p)
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            mtime = 0
        q_path = quote(str(p), safe="")
        return f"http://127.0.0.1:{self._port}/media?token={self._token}&path={q_path}&v={mtime}"

    def build_video_frame_url(
        self,
        path: str | Path,
        *,
        t_sec: float = 0.0,
        max_side: int = 960,
    ) -> str:
        if not self._port:
            return ""
        p = Path(path)
        self.allow_file(p)
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            mtime = 0
        q_path = quote(str(p), safe="")
        return (
            f"http://127.0.0.1:{self._port}/video_frame?token={self._token}"
            f"&path={q_path}&v={mtime}&t={t_sec:.2f}&max_side={int(max_side)}"
        )

    def _render_image_bytes(
        self,
        path: Path,
        *,
        max_side: int = 0,
        tone_map: str = "reinhard",
    ) -> tuple[bytes, str]:
        st = path.stat()
        ext = path.suffix.lower()

        # Fast path: serve native browser formats directly when no resize or EXIF transpose is needed
        if max_side == 0 and ext in _DIRECT_BROWSER_EXTS:
            needs_exif = False
            if ext in (".jpg", ".jpeg", ".webp"):
                try:
                    with Image.open(path) as probe:
                        orient = probe.getexif().get(274)
                        if orient in (2, 3, 4, 5, 6, 7, 8):
                            needs_exif = True
                except Exception:
                    pass
            if not needs_exif:
                mime = _MIME_OVERRIDES.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                return path.read_bytes(), mime

        cache_key = ("img", str(path).lower(), st.st_mtime_ns, st.st_size, max_side, tone_map)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        img, _meta = load_image_pil(path, max_side=max_side or None, tone_map=tone_map)
        try:
            buf = io.BytesIO()
            img.save(buf, format="PNG", compress_level=1)
            data = buf.getvalue()
        finally:
            try:
                img.close()
            except Exception:
                pass
        content_type = "image/png"
        self._cache.put(cache_key, data, content_type)
        return data, content_type

    def _render_video_frame_bytes(
        self,
        path: Path,
        *,
        t_sec: float = 0.0,
        max_side: int = 960,
    ) -> tuple[bytes, str]:
        st = path.stat()
        cache_key = ("vframe", str(path).lower(), st.st_mtime_ns, st.st_size, round(t_sec, 1), max_side)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        pil_img: Image.Image | None = None
        with av.open(str(path)) as container:
            v_stream = next((s for s in container.streams if s.type == "video"), None)
            if v_stream is None:
                raise ValueError("Видеопоток не найден")
            use_vpx_alpha = (
                str(v_stream.codec_context.name or "") == "vp9"
                and str((v_stream.metadata or {}).get("alpha_mode") or "") == "1"
                and "libvpx-vp9" in av.codecs_available
            )

            def _decode_first_frame() -> Image.Image | None:
                if use_vpx_alpha:
                    dec = av.CodecContext.create("libvpx-vp9", "r")
                    for pkt in container.demux(v_stream):
                        if pkt.dts is None:
                            continue
                        for frame in dec.decode(pkt):
                            return Image.fromarray(frame.to_ndarray(format="rgba"), mode="RGBA")
                    for frame in dec.decode(None):
                        return Image.fromarray(frame.to_ndarray(format="rgba"), mode="RGBA")
                    return None
                for frame in container.decode(v_stream):
                    fmt_name = str(frame.format.name or "")
                    if "a" in fmt_name and not fmt_name.startswith("gray"):
                        return Image.fromarray(frame.to_ndarray(format="rgba"), mode="RGBA")
                    return frame.to_image()
                return None

            if t_sec > 0 and v_stream.time_base:
                try:
                    target_pts = int(t_sec / float(v_stream.time_base))
                    container.seek(target_pts, stream=v_stream, backward=True)
                except Exception:
                    pass
            pil_img = _decode_first_frame()
            if pil_img is None and t_sec > 0:
                container.seek(0)
                pil_img = _decode_first_frame()

        if pil_img is None:
            raise ValueError("Не удалось извлечь кадр видео")

        try:
            w, h = pil_img.size
            longest = max(w, h)
            if max_side > 0 and longest > max_side:
                scale = max_side / float(longest)
                resized = pil_img.resize(
                    (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                    Image.Resampling.LANCZOS,
                )
                try:
                    pil_img.close()
                except Exception:
                    pass
                pil_img = resized

            buf = io.BytesIO()
            pil_img.save(buf, format="PNG", compress_level=1)
            data = buf.getvalue()
        finally:
            try:
                pil_img.close()
            except Exception:
                pass
        content_type = "image/png"
        self._cache.put(cache_key, data, content_type)
        return data, content_type

    # ------------------------------------------------------------------
    # Public API Operations
    # ------------------------------------------------------------------
    def inspect_image(self, file_path: str, *, tone_map: str = "reinhard") -> dict[str, Any]:
        raw = str(file_path or "").strip()
        if not raw or is_unc_path(raw):
            return {"ok": False, "error": "Недопустимый путь к файлу"}
        p = Path(raw)
        if not p.is_file():
            return {"ok": False, "error": f"Файл не найден: {file_path}"}
        if p.suffix.lower() not in IMAGE_EXTENSIONS:
            return {
                "ok": False,
                "error": f"Неподдерживаемый формат изображения ({p.suffix or 'без расширения'})",
            }
        try:
            meta = probe_image_metadata(p)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось прочитать изображение: {exc}"}

        tm = tone_map if tone_map in ("reinhard", "clamp") else "reinhard"
        meta["url"] = self.build_image_url(p, max_side=0, tone_map=tm)
        meta["thumb_url"] = self.build_image_url(p, max_side=240, tone_map=tm)
        meta["ok"] = True
        stats_svc = getattr(self._api, "_stats", None)
        if stats_svc is not None:
            try:
                is_hdr = bool(meta.get("is_hdr")) or str(meta.get("format") or "").upper() in ("EXR", "HDR")
                stats_svc.record_viewer_image(1, is_hdr=is_hdr)
            except Exception:
                pass
        return meta

    def load_sequence(self, path_or_dir: str, *, tone_map: str = "reinhard") -> dict[str, Any]:
        raw = str(path_or_dir or "").strip()
        if not raw or is_unc_path(raw):
            return {"ok": False, "error": "Сетевые UNC-пути не поддерживаются" if raw else "Путь не указан"}
        info = detect_sequence_in_folder(raw)
        if not info.get("ok"):
            return info
        if not info.get("has_sequence"):
            return {
                "ok": False,
                "error": "В выбранной папке не найдена последовательность кадров (PNG, JPG, EXR, TIFF, WebP).",
            }

        self.allow_dir(info["folder"])
        frames_map: dict[int, dict[str, Any]] = info["frames_map"]
        f_start = int(info["frame_start"])
        f_end = int(info["frame_end"])
        f_step = max(1, int(info["frame_step"]))
        ext = str(info["ext"]).lower()
        slot_count = ((f_end - f_start) // f_step) + 1
        if slot_count > MAX_SEQUENCE_SLOTS:
            return {
                "ok": False,
                "error": (
                    f"Слишком большой разрыв номеров кадров ({f_start}..{f_end}, шаг {f_step}: "
                    f"{slot_count} слотов, максимум {MAX_SEQUENCE_SLOTS})."
                ),
            }

        width = 0
        height = 0
        has_alpha = False
        for num in sorted(frames_map.keys()):
            item = frames_map[num]
            if item["size_bytes"] > 0:
                try:
                    m = probe_image_metadata(Path(item["path"]))
                    width = int(m.get("width") or 0)
                    height = int(m.get("height") or 0)
                    has_alpha = bool(m.get("has_alpha"))
                    break
                except Exception:
                    continue

        playback_max_side = 1600 if ext in (".exr", ".hdr", ".tif", ".tiff") else 0
        tm = tone_map if tone_map in ("reinhard", "clamp") else "reinhard"

        slots: list[dict[str, Any]] = []
        for f_num in range(f_start, f_end + 1, f_step):
            hit = frames_map.get(f_num)
            if hit is not None:
                is_empty = hit["size_bytes"] <= 0
                slots.append(
                    {
                        "frame": f_num,
                        "exists": True,
                        "empty": is_empty,
                        "filename": hit["filename"],
                        "path": hit["path"],
                        "size_bytes": hit["size_bytes"],
                        "size_label": format_file_size(hit["size_bytes"]),
                        "url": ""
                        if is_empty
                        else self.build_image_url(
                            hit["path"], max_side=playback_max_side, tone_map=tm, allow=False
                        ),
                    }
                )
            else:
                slots.append(
                    {
                        "frame": f_num,
                        "exists": False,
                        "empty": False,
                        "filename": "",
                        "path": "",
                        "size_bytes": 0,
                        "size_label": "",
                        "url": "",
                    }
                )

        initial_index = 0
        target_p = Path(path_or_dir)
        if target_p.is_file():
            target_low = str(target_p).lower()
            for i, sl in enumerate(slots):
                if sl["path"] and sl["path"].lower() == target_low:
                    initial_index = i
                    break

        stats_svc = getattr(self._api, "_stats", None)
        if stats_svc is not None:
            try:
                stats_svc.record_viewer_sequence(int(info.get("found_count") or 0))
            except Exception:
                pass

        return {
            "ok": True,
            "folder": info["folder"],
            "folder_name": Path(info["folder"]).name,
            "prefix": info["prefix"],
            "format": info["format"],
            "ext": info["ext"],
            "width": width,
            "height": height,
            "has_alpha": has_alpha,
            "frame_start": f_start,
            "frame_end": f_end,
            "frame_step": f_step,
            "found_count": info["found_count"],
            "expected_count": info["expected_count"],
            "missing_frames": info["missing_frames"],
            "missing_count": len(info["missing_frames"]),
            "missing_ranges": info["missing_ranges"],
            "total_size_bytes": info["total_size_bytes"],
            "total_size_label": info["total_size_label"],
            "initial_index": initial_index,
            "slots": slots,
        }
