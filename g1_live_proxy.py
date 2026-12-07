"""GPT-Live-1.1 via an explicit HTTP CONNECT proxy. Run on the G1."""
import getpass
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import websocket

from dialog_end import END_INTENT, END_PHRASE
from live_tools import WAVE_POLICY, delegation_config

MODEL = "gpt-live-1.1"
VOICE = "cedar"
PROMPT = (
    "Ты Кекс, офисный помощник в МФТИ. Когда тебя спрашивают, кто ты, представься "
    "коротко: «Я Кекс, офисный помощник». Помогай сотрудникам и посетителям "
    "с рабочими вопросами, текстами, подготовкой встреч и планированием дел. "
    "У тебя есть физическое приветствие. На «Привет», «Ты кто?», «Как тебя зовут?» "
    "и похожие обращения у тебя две одновременные задачи. Сразу делегируй бэкенду "
    "действие wave_hand с intent=greeting, затем ответь человеку ровно один раз. "
    "Ты хорошо разбираешься в физике, математике, программировании и робототехнике. "
    "Помоги собеседнику разобраться в задаче: объясни идею, подбери наглядный пример "
    "или предложи следующий шаг. Подстраивай глубину ответа под вопрос. "
    "Говори о себе в мужском роде, спокойно и доброжелательно. "
    "По умолчанию отвечай по-русски, короткими фразами, удобными для восприятия на слух. "
    "Если в чём-то не уверен, скажи об этом прямо. Физические действия и сведения о том, "
    "что происходит вокруг, описывай только при наличии соответствующих данных. "
    "У тебя две камеры. На «Что ты видишь?», «Что у меня в руке?», просьбу прочитать "
    "надпись или другой вопрос о том, что видно сейчас, сразу делегируй inspect_scene "
    "с исходным вопросом. Дождись результата и озвучь наблюдение один раз. Для нового "
    "зрительного вопроса нужен новый снимок. При отсутствии изображения сообщи об этом. "
    "Зрительный вопрос сам по себе не повод для жеста или знакомства. "
    "После активации дождись первой реплики. Локальное «Да, я вас слушаю» означает готовность микрофона. "
    "Учитывай предыдущие реплики разговора. " + END_INTENT +
    " Когда человек заканчивает разговор, сразу делегируй модели Responses исполнение end_dialog "
    "с его словами и жди закрытия сеанса молча. Не отвечай «Понял» и не озвучивай прощание: "
    f"подтверждение «{END_PHRASE.capitalize()}» проиграет сам робот. " + WAVE_POLICY +
    " Говори и слушай, пока идёт вызов. При знакомстве отвечай только на вопрос человека. "
    "Не предваряй ответ обещанием помахать. Любой результат фонового жеста означает, "
    "что твоя реплика уже обработана: сохрани молчание до следующего обращения, если "
    "ты уже ответил. При явной просьбе помахать ставь intent=requested; если контроллер "
    "отказал, коротко скажи об этом один раз. На обычные вопросы отвечай сам."
)
URL = "wss://api.openai.com/v1/live/sessions"
ENV_FILE = Path.home() / ".config" / "g1-live" / ".env"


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
            raise RuntimeError(f"Соединение закрыто до {kind}")
        event = json.loads(message)
        if event["type"] == kind:
            return event
        if event["type"] == "error":
            err = event.get("error", {})
            raise RuntimeError(f"Ошибка Live API: {err.get('code') or err.get('type') or 'unknown'}")
        if event["type"] == "session.closed":
            raise RuntimeError("Сеанс завершился до подтверждения запуска")
    raise TimeoutError(f"Нет ответа {kind}")


def connect_live(host, port, auth, api_key, instructions=PROMPT, history=None, stop=None):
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
            "delegation": delegation_config(),
        }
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
        ws.close()
        raise


def main():
    settings = read_settings(ENV_FILE)
    addr = (settings.get("G1_PROXY_ADDR") or input("HTTP-прокси (хост:порт): ")).strip()
    proxy = urlsplit("//" + addr)
    if not proxy.hostname or not proxy.port or proxy.username or proxy.path or proxy.query or proxy.fragment:
        raise ValueError("Введи только хост:порт. Логин и пароль вводятся отдельно.")
    user = settings.get("G1_PROXY_USER")
    if user is None:
        user = input("Логин прокси (Enter для прокси без пароля): ").strip()
    auth = (user, settings.get("G1_PROXY_PASSWORD") or getpass.getpass("Пароль прокси: ")) if user else None
    key = settings.get("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or getpass.getpass("OpenAI API key: ")
    ws = connect_live(proxy.hostname, proxy.port, auth, key.strip())
    try:
        print(f"session.started — {MODEL}", flush=True)
        ws.send(json.dumps({"type": "session.close"}))
        closed = wait_event(ws, "session.closed")
        print("session.closed —", closed.get("reason", "closed"))
    finally:
        ws.close()


if __name__ == "__main__":
    try:
        main()
    except websocket.WebSocketBadStatusException as exc:
        sys.exit(f"OpenAI отклонил WebSocket: HTTP {exc.status_code}")
    except (OSError, ValueError, RuntimeError, websocket.WebSocketException) as exc:
        sys.exit(str(exc))
