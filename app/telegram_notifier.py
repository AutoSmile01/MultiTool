from __future__ import annotations

import html
import http.client
import json
import mimetypes
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .render_domain import format_duration_ru

__all__ = [
    "MAX_TG_DOWNLOAD_BYTES",
    "format_duration_ru",
    "escape_html",
    "safe_truncate_telegram_text",
    "split_telegram_chunks",
    "send_telegram_message",
    "edit_telegram_message",
    "delete_telegram_message",
    "answer_callback_query",
    "send_telegram_photo",
    "send_telegram_document",
    "get_telegram_file",
    "download_telegram_file",
    "get_telegram_updates",
    "abort_active_updates_request",
    "set_telegram_commands",
    "set_chat_menu_button",
    "detect_telegram_chat_id",
]

MAX_TG_DOWNLOAD_BYTES = 20 * 1024 * 1024

_TOKEN_URL_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_HTML_TAG_RE = re.compile(r"<(/?)(b|i|u|s|code|pre|a)(?:\s[^>]*)?>", re.IGNORECASE)

_UPDATES_LOCK = threading.Lock()
_ACTIVE_UPDATES_CONN: http.client.HTTPSConnection | None = None


def escape_html(text: Any) -> str:
    return html.escape(str(text if text is not None else ""), quote=False)


def _sanitize_error_text(text: Any) -> str:
    return _TOKEN_URL_RE.sub("bot<TOKEN>", str(text or ""))


def safe_truncate_telegram_text(text: str, limit: int, *, parse_mode: str | None = None) -> str:
    """Truncate text cleanly without breaking Telegram HTML tags."""
    s = str(text or "")
    if len(s) <= limit:
        return s
    cut = s[: max(1, limit - 3)]
    if (parse_mode or "").upper() == "HTML":
        # Drop any partial trailing HTML tag like "<cod" or "</b"
        last_lt = cut.rfind("<")
        last_gt = cut.rfind(">")
        if last_lt > last_gt:
            cut = cut[:last_lt]
        # Close any still-open tags in reverse order
        open_tags: list[str] = []
        for m in _HTML_TAG_RE.finditer(cut):
            is_close = bool(m.group(1))
            tag = m.group(2).lower()
            if not is_close:
                open_tags.append(tag)
            elif tag in open_tags:
                for idx in range(len(open_tags) - 1, -1, -1):
                    if open_tags[idx] == tag:
                        open_tags.pop(idx)
                        break
        closing = "".join(f"</{t}>" for t in reversed(open_tags))
        max_body = max(1, limit - 3 - len(closing))
        if len(cut) > max_body:
            cut = cut[:max_body]
            last_lt = cut.rfind("<")
            last_gt = cut.rfind(">")
            if last_lt > last_gt:
                cut = cut[:last_lt]
            open_tags = []
            for m in _HTML_TAG_RE.finditer(cut):
                is_close = bool(m.group(1))
                tag = m.group(2).lower()
                if not is_close:
                    open_tags.append(tag)
                elif tag in open_tags:
                    for idx in range(len(open_tags) - 1, -1, -1):
                        if open_tags[idx] == tag:
                            open_tags.pop(idx)
                            break
            closing = "".join(f"</{t}>" for t in reversed(open_tags))
        # Avoid cutting an HTML entity like "&amp;" in half
        last_amp = cut.rfind("&")
        if last_amp != -1 and ";" not in cut[last_amp:] and len(cut) - last_amp <= 8:
            cut = cut[:last_amp]
        return cut + "..." + closing
    return cut + "..."


def _collect_open_html_tags(fragment: str) -> list[str]:
    open_tags: list[str] = []
    for m in _HTML_TAG_RE.finditer(fragment):
        is_close = bool(m.group(1))
        tag = m.group(2).lower()
        if not is_close:
            open_tags.append(tag)
        elif tag in open_tags:
            for idx in range(len(open_tags) - 1, -1, -1):
                if open_tags[idx] == tag:
                    open_tags.pop(idx)
                    break
    return open_tags


def split_telegram_chunks(
    text: str,
    limit: int = 3900,
    *,
    parse_mode: str | None = None,
) -> list[str]:
    """Split long text into Telegram-safe chunks preserving line/sentence boundaries and HTML tags."""
    s = str(text or "").strip()
    if not s:
        return []
    max_len = max(128, int(limit or 3900))
    if len(s) <= max_len:
        return [s]

    is_html = (parse_mode or "").upper() == "HTML"
    chunks: list[str] = []
    carry_tags: list[str] = []
    rest = s

    while rest:
        prefix = "".join(f"<{t}>" for t in carry_tags) if is_html and carry_tags else ""
        # Reserve room for potential closing tags
        closing_reserve = sum(len(t) + 3 for t in carry_tags) + (40 if is_html else 0)
        budget = max(64, max_len - len(prefix) - closing_reserve)
        if len(rest) <= budget:
            chunk_body = rest
            rest = ""
        else:
            window = rest[:budget]
            cut = -1
            for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
                pos = window.rfind(sep)
                if pos >= int(budget * 0.45):
                    cut = pos + len(sep)
                    break
            if cut <= 0:
                cut = budget
            chunk_body = rest[:cut]
            if is_html:
                # Never cut inside an HTML tag or entity
                last_lt = chunk_body.rfind("<")
                last_gt = chunk_body.rfind(">")
                if last_lt > last_gt and last_lt > 0:
                    chunk_body = chunk_body[:last_lt]
                last_amp = chunk_body.rfind("&")
                if last_amp != -1 and ";" not in chunk_body[last_amp:] and len(chunk_body) - last_amp <= 8:
                    chunk_body = chunk_body[:last_amp]
                if not chunk_body:
                    chunk_body = rest[:budget]
            rest = rest[len(chunk_body):].lstrip("\n")

        full_chunk = prefix + chunk_body
        if is_html:
            open_tags = _collect_open_html_tags(full_chunk)
            closing = "".join(f"</{t}>" for t in reversed(open_tags))
            chunks.append(full_chunk + closing)
            carry_tags = open_tags
        else:
            chunks.append(full_chunk.strip())

    return [c for c in chunks if c]


def _execute_updates_request(
    token: str,
    payload: dict[str, Any],
    *,
    timeout: int,
) -> dict[str, Any]:
    """Use HTTPSConnection directly so abort_active_updates_request() can interrupt mid-poll."""
    global _ACTIVE_UPDATES_CONN
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=timeout)
    with _UPDATES_LOCK:
        _ACTIVE_UPDATES_CONN = conn
    try:
        conn.request(
            "POST",
            f"/bot{token}/getUpdates",
            body=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        status = int(resp.status)
        if status >= 400:
            retry_after = 0
            desc = f"HTTP {status}"
            try:
                err_body = json.loads(raw)
                if isinstance(err_body, dict):
                    desc = err_body.get("description") or desc
                    params = err_body.get("parameters") or {}
                    if isinstance(params, dict) and params.get("retry_after"):
                        retry_after = int(params["retry_after"])
            except Exception:
                pass
            return {
                "ok": False,
                "error": f"Telegram API ({status}): {_sanitize_error_text(desc)}",
                "status_code": status,
                "retry_after": retry_after,
            }
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("ok"):
            return {"ok": True, "result": data.get("result")}
        desc = data.get("description") if isinstance(data, dict) else "Неизвестная ошибка Telegram"
        return {"ok": False, "error": _sanitize_error_text(desc)}
    except Exception as exc:
        return {"ok": False, "error": f"Ошибка сети: {_sanitize_error_text(exc)}"}
    finally:
        with _UPDATES_LOCK:
            if _ACTIVE_UPDATES_CONN is conn:
                _ACTIVE_UPDATES_CONN = None
        try:
            conn.close()
        except Exception:
            pass


def _execute_tg_request(
    req: urllib.request.Request,
    *,
    timeout: int,
    retry_429: bool = True,
) -> dict[str, Any]:
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp_obj:
                raw = resp_obj.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("ok"):
                return {"ok": True, "result": data.get("result")}
            desc = data.get("description") if isinstance(data, dict) else "Неизвестная ошибка Telegram"
            return {"ok": False, "error": _sanitize_error_text(desc)}
        except urllib.error.HTTPError as exc:
            retry_after = 0
            try:
                err_body = json.loads(exc.read().decode("utf-8", errors="replace"))
                desc = err_body.get("description") or str(exc)
                params = err_body.get("parameters") or {}
                if isinstance(params, dict) and params.get("retry_after"):
                    retry_after = int(params["retry_after"])
            except Exception:
                desc = str(exc)
            if exc.code == 429 and retry_429 and attempt == 0 and 0 < retry_after <= 10:
                time.sleep(retry_after)
                continue
            return {
                "ok": False,
                "error": f"Telegram API ({exc.code}): {_sanitize_error_text(desc)}",
                "status_code": exc.code,
                "retry_after": retry_after,
            }
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка сети: {_sanitize_error_text(exc)}"}
    return {"ok": False, "error": "Превышено число попыток Telegram API"}


def abort_active_updates_request() -> None:
    """Immediately interrupt an in-flight getUpdates long-poll socket on stop/reconfigure."""
    global _ACTIVE_UPDATES_CONN
    with _UPDATES_LOCK:
        conn = _ACTIVE_UPDATES_CONN
        _ACTIVE_UPDATES_CONN = None
    if conn is None:
        return
    try:
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        conn.close()
    except Exception:
        pass


def _tg_request(
    token: str,
    method: str,
    payload: dict[str, Any] | None = None,
    timeout: int = 15,
    *,
    track_as_updates: bool = False,
) -> dict[str, Any]:
    clean_token = str(token or "").strip()
    if not clean_token:
        return {"ok": False, "error": "Не указан Bot Token"}
    if track_as_updates and method == "getUpdates":
        return _execute_updates_request(clean_token, payload or {}, timeout=timeout)
    url = f"https://api.telegram.org/bot{clean_token}/{method}"
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
    else:
        req = urllib.request.Request(url, method="GET")
    return _execute_tg_request(
        req,
        timeout=timeout,
        retry_429=not track_as_updates,
    )


def _tg_multipart_request(
    token: str,
    method: str,
    fields: dict[str, Any],
    file_field: str,
    file_path: Path,
    timeout: int = 60,
    max_file_bytes: int = 50 * 1024 * 1024,
) -> dict[str, Any]:
    clean_token = str(token or "").strip()
    if not clean_token:
        return {"ok": False, "error": "Не указан Bot Token"}
    try:
        if not file_path.is_file():
            return {"ok": False, "error": f"Файл не найден: {file_path.name}"}
        size = file_path.stat().st_size
        if size <= 0:
            return {"ok": False, "error": "Файл пуст"}
        if size > max_file_bytes:
            mb = round(size / (1024 * 1024), 1)
            return {"ok": False, "error": f"Файл слишком большой для Telegram ({mb} МБ)"}
        file_bytes = file_path.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"Не удалось прочитать файл: {exc}"}

    boundary = f"----MultiToolTG{uuid.uuid4().hex}"
    body_buf = bytearray()

    for key, val in fields.items():
        if val is None:
            continue
        str_val = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
        body_buf.extend(f"--{boundary}\r\n".encode("ascii"))
        body_buf.extend(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        body_buf.extend(str_val.encode("utf-8"))
        body_buf.extend(b"\r\n")

    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    safe_name = file_path.name.replace('"', "_")

    body_buf.extend(f"--{boundary}\r\n".encode("ascii"))
    body_buf.extend(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'.encode("utf-8")
    )
    body_buf.extend(f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"))
    body_buf.extend(file_bytes)
    body_buf.extend(f"\r\n--{boundary}--\r\n".encode("ascii"))
    del file_bytes

    url = f"https://api.telegram.org/bot{clean_token}/{method}"
    req = urllib.request.Request(
        url,
        data=bytes(body_buf),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    return _execute_tg_request(req, timeout=timeout)


def send_telegram_message(
    token: str,
    chat_id: str,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
    reply_to_message_id: int | None = None,
) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return {"ok": False, "error": "Не указан Chat ID"}
    safe_text = safe_truncate_telegram_text(text, 4090, parse_mode=parse_mode)
    payload: dict[str, Any] = {
        "chat_id": clean_chat,
        "text": safe_text,
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_to_message_id:
        payload["reply_to_message_id"] = int(reply_to_message_id)
    return _tg_request(token, "sendMessage", payload)


def edit_telegram_message(
    token: str,
    chat_id: str,
    message_id: int,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return {"ok": False, "error": "Не указан Chat ID"}
    safe_text = safe_truncate_telegram_text(text, 4090, parse_mode=parse_mode)
    payload: dict[str, Any] = {
        "chat_id": clean_chat,
        "message_id": int(message_id),
        "text": safe_text,
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if parse_mode:
        payload["parse_mode"] = parse_mode
    res = _tg_request(token, "editMessageText", payload)
    if not res.get("ok") and "message is not modified" in str(res.get("error", "")).lower():
        return {"ok": True, "not_modified": True}
    return res


def delete_telegram_message(token: str, chat_id: str, message_id: int) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat or not message_id:
        return {"ok": False}
    return _tg_request(
        token,
        "deleteMessage",
        {"chat_id": clean_chat, "message_id": int(message_id)},
        timeout=10,
    )


def answer_callback_query(
    token: str,
    callback_query_id: str,
    text: str = "",
    *,
    show_alert: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"callback_query_id": str(callback_query_id)}
    if text:
        payload["text"] = text[:190]
    if show_alert:
        payload["show_alert"] = True
    return _tg_request(token, "answerCallbackQuery", payload, timeout=10)


def send_telegram_photo(
    token: str,
    chat_id: str,
    photo_path: str | Path,
    caption: str = "",
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return {"ok": False, "error": "Не указан Chat ID"}
    fields: dict[str, Any] = {"chat_id": clean_chat}
    if caption:
        fields["caption"] = safe_truncate_telegram_text(caption, 1020, parse_mode=parse_mode)
    if parse_mode:
        fields["parse_mode"] = parse_mode
    if reply_markup is not None:
        fields["reply_markup"] = reply_markup
    return _tg_multipart_request(token, "sendPhoto", fields, "photo", Path(photo_path), timeout=60)


def send_telegram_document(
    token: str,
    chat_id: str,
    file_path: str | Path,
    caption: str = "",
    *,
    reply_markup: dict[str, Any] | None = None,
    parse_mode: str | None = None,
    reply_to_message_id: int | None = None,
) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return {"ok": False, "error": "Не указан Chat ID"}
    fields: dict[str, Any] = {"chat_id": clean_chat}
    if caption:
        fields["caption"] = safe_truncate_telegram_text(caption, 1020, parse_mode=parse_mode)
    if parse_mode:
        fields["parse_mode"] = parse_mode
    if reply_markup is not None:
        fields["reply_markup"] = reply_markup
    if reply_to_message_id:
        fields["reply_to_message_id"] = int(reply_to_message_id)
    return _tg_multipart_request(token, "sendDocument", fields, "document", Path(file_path), timeout=90)


def get_telegram_file(token: str, file_id: str) -> dict[str, Any]:
    """Call Telegram getFile to retrieve file_path and file_size for downloading."""
    clean_id = str(file_id or "").strip()
    if not clean_id:
        return {"ok": False, "error": "Не указан file_id"}
    res = _tg_request(token, "getFile", {"file_id": clean_id}, timeout=20)
    if not res.get("ok"):
        return res
    info = res.get("result") or {}
    if not isinstance(info, dict) or not info.get("file_path"):
        return {"ok": False, "error": "Telegram не вернул путь к файлу"}
    return {
        "ok": True,
        "file_path": str(info["file_path"]),
        "file_size": int(info.get("file_size") or 0),
    }


def download_telegram_file(
    token: str,
    file_path: str,
    dest_path: str | Path,
    *,
    max_bytes: int = MAX_TG_DOWNLOAD_BYTES,
    timeout: int = 60,
) -> dict[str, Any]:
    """Stream-download a Telegram file with strict size cap and token-safe error reporting."""
    clean_token = str(token or "").strip()
    clean_path = str(file_path or "").strip().lstrip("/")
    if not clean_token:
        return {"ok": False, "error": "Не указан Bot Token"}
    if not clean_path:
        return {"ok": False, "error": "Не указан путь файла в Telegram"}

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
    url = f"https://api.telegram.org/file/bot{clean_token}/{clean_path}"
    req = urllib.request.Request(url, method="GET")
    limit = max(1, int(max_bytes))

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            cl_hdr = resp.headers.get("Content-Length")
            if cl_hdr:
                try:
                    if int(cl_hdr) > limit:
                        mb = round(limit / (1024 * 1024), 1)
                        return {"ok": False, "error": f"Файл превышает лимит Telegram ({mb} МБ)"}
                except ValueError:
                    pass
            total = 0
            with tmp.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        mb = round(limit / (1024 * 1024), 1)
                        return {"ok": False, "error": f"Файл превышает лимит Telegram ({mb} МБ)"}
                    fh.write(chunk)
        tmp.replace(dest)
        return {"ok": True, "path": str(dest), "size_bytes": total}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"Ошибка скачивания ({exc.code}): {_sanitize_error_text(exc)}"}
    except Exception as exc:
        return {"ok": False, "error": f"Ошибка скачивания: {_sanitize_error_text(exc)}"}
    finally:
        if tmp.exists():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def get_telegram_updates(
    token: str,
    *,
    offset: int | None = None,
    timeout: int = 12,
    limit: int = 30,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "timeout": max(0, int(timeout)),
        "limit": max(1, min(100, int(limit))),
        "allowed_updates": ["message", "callback_query"],
    }
    if offset is not None:
        payload["offset"] = int(offset)
    return _tg_request(
        token,
        "getUpdates",
        payload,
        timeout=max(8, int(timeout) + 6),
        track_as_updates=True,
    )


def set_telegram_commands(token: str, commands: list[dict[str, str]]) -> dict[str, Any]:
    return _tg_request(token, "setMyCommands", {"commands": commands}, timeout=12)


def set_chat_menu_button(
    token: str,
    chat_id: str | None = None,
    *,
    text: str = "Пульт",
    web_app_url: str | None = None,
) -> dict[str, Any]:
    if web_app_url:
        menu_button: dict[str, Any] = {
            "type": "web_app",
            "text": text[:24],
            "web_app": {"url": web_app_url},
        }
    else:
        menu_button = {"type": "commands"}
    payload: dict[str, Any] = {"menu_button": menu_button}
    if chat_id and str(chat_id).strip():
        try:
            payload["chat_id"] = int(str(chat_id).strip())
        except ValueError:
            payload["chat_id"] = str(chat_id).strip()
    return _tg_request(token, "setChatMenuButton", payload, timeout=12)


def detect_telegram_chat_id(token: str) -> dict[str, Any]:
    # Negative offset fetches the most recent updates instead of the oldest unconfirmed ones
    res = _tg_request(token, "getUpdates", {"offset": -20, "limit": 20})
    if not res.get("ok"):
        return res
    updates = res.get("result") or []
    # Prefer private chats over groups/channels so Mini App user.id matches chat_id
    fallback_hit: dict[str, Any] | None = None
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat") or {}
        if "id" not in chat:
            continue
        name_parts = [chat.get("first_name") or "", chat.get("last_name") or ""]
        label = (
            " ".join(p for p in name_parts if p).strip()
            or chat.get("username")
            or chat.get("title")
            or ""
        )
        hit = {"ok": True, "chat_id": str(chat["id"]), "label": label}
        if chat.get("type") == "private":
            return hit
        if fallback_hit is None:
            fallback_hit = hit
    if fallback_hit is not None:
        return fallback_hit
    return {
        "ok": False,
        "error": "Сообщений боту пока нет. Открой бота в Telegram, нажми Start или напиши любое слово, потом нажми снова.",
    }
