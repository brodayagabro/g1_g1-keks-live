"""Authenticated GPT Live transport. No credentials in ROS parameters or topics."""
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import websocket

from .prompts import LIVE_PROMPT, MODEL, VOICE, delegation_config

URL = "wss://api.openai.com/v1/live/sessions"
ENV_FILE = Path.home() / ".config" / "g1-voice-dialog" / ".env"


def read_settings(path):
    """Read literal KEY=value lines. Preserve password punctuation and spaces."""
    settings = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return settings
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or name not in {"G1_PROXY_ADDR", "G1_PROXY_USER", "G1_PROXY_PASSWORD", "OPENAI_API_KEY"}:
            raise ValueError(f"{path}, строка {number}: ожидается имя поля из шаблона и знак '='")
        settings[name] = value
    return settings


def wait_event(ws, kind, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ws.settimeout(max(0.01, deadline - time.monotonic()))
        message = ws.recv()
        if not message:
            raise ConnectionError(f"Соединение закрыто до {kind}")
        event = json.loads(message)
        if event["type"] == kind:
            return event
        if event["type"] == "error":
            err = event.get("error", {})
            raise RuntimeError(f"Ошибка Live API: {err.get('code') or err.get('type') or 'unknown'}")
        if event["type"] == "session.closed":
            if event.get("reason") in {"connection_lost", "expired"}:
                raise ConnectionError("Соединение потеряно при запуске сеанса")
            raise RuntimeError("Сеанс завершился до подтверждения запуска")
    raise TimeoutError(f"Нет ответа {kind}")


def connect_live(host, port, auth, api_key, instructions=LIVE_PROMPT, history=None, stop=None,
                 *, presentation=False, question=None):
    """Return a started, authenticated Live socket. Caller owns its lifetime."""
    if not host or not port or not api_key or '\r' in api_key or '\n' in api_key:
        raise ValueError("Нужны адрес и порт прокси и действительный ключ API")
    ws = websocket.create_connection(
        URL, timeout=15, header={"Authorization": "Bearer " + api_key},
        http_proxy_host=host, http_proxy_port=port, http_proxy_auth=auth,
        proxy_type="http", http_no_proxy=["localhost"], redirect_limit=0,
        suppress_origin=True,
    )
    try:
        if stop is not None and stop.is_set():
            raise InterruptedError("Диалог уже завершён")
        session = {
            "model": MODEL,
            "audio": {"format": {"type": "audio/pcm", "rate": 16000}, "output": {"voice": VOICE}},
            "delegation": ({"type": "client"} if presentation else
                           delegation_config(resume=bool(question), navigate=bool(question))),
        }
        if presentation or question:
            session["store"] = False
        if question:
            instructions += question.instructions
        if instructions:
            session["instructions"] = instructions
        if history:
            session["input"] = history
        ws.send(json.dumps({"type": "session.start", "session": session}))
        started = wait_event(ws, "session.started")
        if started["session"]["model"] != MODEL:
            raise RuntimeError("Сервер подтвердил другую модель")
        ws.settimeout(None)
        return ws
    except BaseException:
        ws.close(timeout=1)
        raise


def open_live(settings, history, stop=None, *, narration_prompt=None, question=None):
    proxy = urlsplit("//" + settings["G1_PROXY_ADDR"])
    auth = (settings["G1_PROXY_USER"], settings["G1_PROXY_PASSWORD"])
    return connect_live(proxy.hostname, proxy.port, auth, settings["OPENAI_API_KEY"].strip(),
                         history=list(history), stop=stop, instructions=narration_prompt or LIVE_PROMPT,
                         presentation=narration_prompt is not None, question=question)


def close_live(ws):
    try:
        if ws.connected:
            ws.settimeout(3)
            ws.send(json.dumps({"type": "session.close"}))
            wait_event(ws, "session.closed", 3)
            print("[LIVE] Сеанс закрыт.")
    except (OSError, RuntimeError, ValueError, websocket.WebSocketException):
        print("[NET] Подтверждение закрытия сеанса не получено.")
    finally:
        try:
            ws.close(timeout=1)
        except (OSError, websocket.WebSocketException):
            pass
        finally:
            try:
                ws.shutdown()
            except (OSError, websocket.WebSocketException):
                pass  # A broken transport can already have discarded its file descriptor.


def load_settings():
    path = Path(os.getenv("G1_DIALOG_ENV", ENV_FILE)).expanduser()
    settings = read_settings(path)
    for key in ("G1_PROXY_ADDR", "G1_PROXY_USER", "G1_PROXY_PASSWORD", "OPENAI_API_KEY"):
        if not settings.get(key):
            raise ValueError(f"Заполните {key} в {path}")
    address = urlsplit("//" + settings["G1_PROXY_ADDR"])
    if (not address.hostname or not address.port or address.username is not None
            or address.path or address.query or address.fragment):
        raise ValueError("G1_PROXY_ADDR должен содержать только хост и порт")
    return settings
