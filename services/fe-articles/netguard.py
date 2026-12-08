"""Защита от SSRF: парсер ходит только в публичный интернет.

Любой URL от пользователя или из БД проходит здесь: схема только http/https,
а хост после резолва должен быть публичным адресом (не loopback / private /
link-local / reserved).

Проверка до goto() недостаточна: страница может сделать редирект или
подтянуть ресурс с внутреннего адреса. Поэтому `guard_context` вешает
route-перехватчик на весь контекст Playwright и проверяет каждый запрос.
"""

import asyncio
import ipaddress
import logging
import socket
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = {"http", "https"}
# Внутренние схемы самого браузера: не сетевые, на файлы и сеть не выходят.
_BROWSER_INTERNAL = {"data", "blob", "about"}


class UnsafeURL(ValueError):
    pass


def _ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def _split(url: str):
    parts = urlsplit((url or "").strip())
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeURL(f"схема {scheme or '(пусто)'!r} запрещена — только http/https")
    host = parts.hostname
    if not host:
        raise UnsafeURL("в URL нет хоста")
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        raise UnsafeURL("некорректный порт")
    return host, port


def _check_addrs(host: str, infos) -> None:
    if not infos:
        raise UnsafeURL(f"{host}: не резолвится")
    for info in infos:
        ip = info[4][0]
        if not _ip_is_public(ip):
            raise UnsafeURL(f"{host} → {ip}: внутренний адрес, запрещено")


def check_url(url: str) -> str:
    """Синхронная проверка. Бросает UnsafeURL, иначе возвращает url."""
    host, port = _split(url)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeURL(f"{host}: не резолвится ({e})")
    _check_addrs(host, infos)
    return url


async def check_url_async(url: str) -> str:
    host, port = _split(url)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeURL(f"{host}: не резолвится ({e})")
    _check_addrs(host, infos)
    return url


async def guard_context(context) -> None:
    """Режет в контексте Playwright все запросы на запрещённые адреса,
    включая редиректы и подгружаемые страницей ресурсы."""
    verdicts: dict = {}

    async def _handler(route):
        url = route.request.url
        scheme = urlsplit(url).scheme.lower()
        if scheme in _BROWSER_INTERNAL:
            return await route.continue_()
        try:
            key = (scheme, urlsplit(url).netloc.lower())
        except ValueError:
            key = None
        ok = verdicts.get(key) if key else None
        if ok is None:
            try:
                await check_url_async(url)
                ok = True
            except UnsafeURL as e:
                logger.warning(f"SSRF-guard: заблокирован запрос {url[:200]}: {e}")
                ok = False
            if key:
                verdicts[key] = ok
        if ok:
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    await context.route("**/*", _handler)
