# =========================================================
# core/device_addresses.py — несколько адресов устройства
# =========================================================
#
# У устройства один основной адрес ("host") и, по желанию,
# резервные ("alt_hosts": список). Пример — роутер филиала,
# доступный и по внутреннему адресу, и через второй канал.
#
# Бэкап всегда начинается с основного адреса — лишних
# подключений нет (на MikroTik их считают правила защиты
# от перебора). Только если он упал, проверяется порт SSH
# основного адреса: отвечает — ошибка настоящая (пароль,
# команда), резервные не пробуются, чтобы не плодить
# неудачные входы. Не отвечает — бэкап повторяется через
# первый резервный адрес, где порт отвечает. Сами плагины
# о резервных адресах не знают.
#
# Ключ хоста у всех адресов один — тот, что запомнен для
# основного (core/host_keys.address_aliases).
#
# =========================================================

from __future__ import annotations

import socket

# Резервных адресов у одного устройства — не больше
MAX_ALT_HOSTS = 5

# Сколько ждать ответа порта на каждом адресе
PROBE_TIMEOUT = 5.0


def parse_alt_hosts(text: str | list | None) -> list[str]:
    """
    Поле формы («через запятую, пробел или с новой строки»)
    или список из devices.json → список без пустых и повторов.
    """
    if isinstance(text, (list, tuple)):
        parts = [str(p) for p in text]
    else:
        parts = str(text or "").replace(",", " ").replace(";", " ").replace("|", " ").split()
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        host = part.strip()
        if host and host.lower() not in seen:
            seen.add(host.lower())
            result.append(host)
    return result


def device_hosts(router: dict) -> list[str]:
    """Все адреса устройства: основной первым, затем резервные."""
    primary = str(router.get("host") or router.get("ip") or "").strip()
    hosts = [primary] if primary else []
    for host in parse_alt_hosts(router.get("alt_hosts")):
        if host.lower() not in {h.lower() for h in hosts}:
            hosts.append(host)
    return hosts


def probe(host: str, port: int, timeout: float = PROBE_TIMEOUT) -> str:
    """'' — порт отвечает; иначе причина. Подменяется в тестах."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return ""
    except socket.timeout:
        return "нет ответа"
    except socket.gaierror:
        return "имя не найдено"
    except ConnectionRefusedError:
        return "порт закрыт"
    except OSError as exc:
        return exc.strerror or str(exc) or exc.__class__.__name__


def pick_reachable(hosts: list[str], port: int) -> tuple[str | None, list[tuple[str, str]]]:
    """
    Первый адрес, на котором отвечает порт.
    → (адрес или None, [(адрес, причина), …] для неответивших до него)
    """
    failed: list[tuple[str, str]] = []
    for host in hosts:
        reason = probe(host, port)
        if not reason:
            return host, failed
        failed.append((host, reason))
    return None, failed
