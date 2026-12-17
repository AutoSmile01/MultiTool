from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def format_duration_ru(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours} ч {minutes:02d} мин {secs:02d} сек"
    if minutes > 0:
        return f"{minutes} мин {secs:02d} сек"
    return f"{secs} сек"


def _tg_request(token: str, method: str, payload: dict[str, Any] | None = None, timeout: int = 12) -> dict[str, Any]:
    clean_token = token.strip()
    if not clean_token:
        return {"ok": False, "error": "Не указан Bot Token"}
    url = f"https://api.telegram.org/bot{clean_token}/{method}"
    try:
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
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("ok"):
                return {"ok": True, "result": data.get("result")}
            desc = data.get("description") if isinstance(data, dict) else "Неизвестная ошибка Telegram"
            return {"ok": False, "error": str(desc)}
    except urllib.error.HTTPError as exc:
        try:
            err_body = json.loads(exc.read().decode("utf-8", errors="replace"))
            desc = err_body.get("description") or str(exc)
        except Exception:
            desc = str(exc)
        return {"ok": False, "error": f"Telegram API ({exc.code}): {desc}"}
    except Exception as exc:
        return {"ok": False, "error": f"Ошибка сети: {exc}"}


def send_telegram_message(token: str, chat_id: str, text: str) -> dict[str, Any]:
    clean_chat = str(chat_id or "").strip()
    if not clean_chat:
        return {"ok": False, "error": "Не указан Chat ID"}
    return _tg_request(
        token,
        "sendMessage",
        {
            "chat_id": clean_chat,
            "text": text,
            "disable_web_page_preview": True,
        },
    )


def detect_telegram_chat_id(token: str) -> dict[str, Any]:
    res = _tg_request(token, "getUpdates", {"limit": 20})
    if not res.get("ok"):
        return res
    updates = res.get("result") or []
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            name_parts = [chat.get("first_name") or "", chat.get("last_name") or ""]
            label = " ".join(p for p in name_parts if p).strip() or chat.get("username") or chat.get("title") or ""
            return {
                "ok": True,
                "chat_id": str(chat["id"]),
                "label": label,
            }
    return {
        "ok": False,
        "error": "Сообщений боту пока нет. Открой бота в Telegram, нажми Start или напиши любое слово, потом нажми снова.",
    }
