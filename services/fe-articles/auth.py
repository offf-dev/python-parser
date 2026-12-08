"""HTTP Basic Auth на весь веб-интерфейс + access-лог с IP клиента.

Пароль — UI_PASSWORD в .env. Если он не задан, в проде UI отвечает 503
(fail closed): лучше недоступная админка, чем открытая. В dev без пароля
пускает, чтобы не мешать локальной работе.
"""

import hmac
import time

from flask import Response, g, request

import config
from logging_setup import get_logger

logger = get_logger()

_REALM = 'Basic realm="fe-articles", charset="UTF-8"'


def _client_ip() -> str:
    return request.remote_addr or "?"


def _authorized() -> bool:
    auth = request.authorization
    if not auth or auth.type != "basic":
        return False
    user_ok = hmac.compare_digest((auth.username or "").encode(), config.UI_USER.encode())
    pass_ok = hmac.compare_digest((auth.password or "").encode(), config.UI_PASSWORD.encode())
    return user_ok and pass_ok


def init_auth(app):
    @app.before_request
    def _require_auth():
        g.t0 = time.monotonic()
        if not config.UI_PASSWORD:
            if config.is_dev_mode():
                return None
            return Response("UI_PASSWORD не задан — интерфейс отключён.\n", 503)
        if _authorized():
            return None
        if request.authorization:
            logger.warning(f"AUTH FAIL {_client_ip()} {request.method} {request.path}")
        return Response("Нужна авторизация.\n", 401, {"WWW-Authenticate": _REALM})

    @app.after_request
    def _access_log(resp):
        if request.path.startswith("/static/"):
            return resp
        ms = int((time.monotonic() - g.get("t0", time.monotonic())) * 1000)
        extra = ""
        if request.method == "POST" and request.form.get("url"):
            extra = f" url={request.form.get('url')[:200]!r}"
        logger.info(f"HTTP {_client_ip()} {request.method} {request.full_path.rstrip('?')} "
                    f"→ {resp.status_code} {ms}ms{extra}")
        return resp
