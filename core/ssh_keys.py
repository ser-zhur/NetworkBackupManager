# =========================================================
# core/ssh_keys.py — пара SSH-ключей для входа на устройство
# =========================================================
#
# Кнопка «Создать пару ключей» в форме устройства: закрытый
# ключ остаётся в data/keys/<тип>/<имя>, открытый (одна строка
# «ssh-rsa AAAA… комментарий») показывается, чтобы вставить его
# на устройство (pfSense: «Authorized SSH Keys»).
#
# RSA 2048: его понимают все поддерживаемые устройства, включая
# RouterOS 6.
# Закрытый ключ — PEM без пароля: его читают и paramiko, и
# системный ssh (MikroTik на RouterOS 6).
#
# Существующий файл никогда не перезаписывается: для него
# только вычисляется открытый ключ.
#
# «Загрузить свой ключ» (import_key): закрытый ключ RSA,
# Ed25519 или ECDSA без пароля из файла пользователя.
# Сохраняется заново (RSA — PEM, остальные — формат OpenSSH):
# так файл точно читается и paramiko, и системным ssh, а
# переводы строк Windows не мешают. Имя занято другим
# ключом — берётся «имя-2», «имя-3»…
#
# =========================================================

from __future__ import annotations

import os
import re
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from core import devices

KEY_BITS = 2048
MIN_RSA_BITS = 2048
COMMENT = "network-backup-manager"
MAX_KEY_FILE = 16 * 1024

# Только имя файла: латиница, цифры, «.», «_», «-»
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class SshKeyError(ValueError):
    """Понятная пользователю ошибка (имя, чужой формат ключа)."""


def key_path(device_type: str, name: str) -> Path:
    name = (name or devices.DEFAULT_KEY_NAME).strip()
    if not _NAME_RE.match(name) or name.endswith(".pub"):
        raise SshKeyError(
            "Имя файла ключа: латиница, цифры, «.», «_», «-» (до 64 символов), "
            "без пути и не .pub"
        )
    path = devices.local_key_path(device_type, name)
    if path is None:
        raise SshKeyError("Недопустимое имя файла ключа")
    return path


def _public_line(private_key) -> str:
    public = private_key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH,
    ).decode("ascii")
    return f"{public} {COMMENT}"


def _load_private(data: bytes):
    if b"OPENSSH PRIVATE KEY" in data:
        return serialization.load_ssh_private_key(data, password=None)
    return serialization.load_pem_private_key(data, password=None)


def public_key_of(path: Path) -> str:
    """Открытый ключ (строка OpenSSH) для существующего закрытого."""
    try:
        key = _load_private(path.read_bytes())
    except (ValueError, TypeError) as exc:
        raise SshKeyError(
            f"Файл {path.name} — не закрытый SSH-ключ без пароля ({exc})"
        ) from None
    return _public_line(key)


def _parse_uploaded(data: bytes):
    """Закрытый ключ из файла пользователя или SshKeyError."""
    if not data.strip():
        raise SshKeyError("Файл ключа пустой")
    if len(data) > MAX_KEY_FILE:
        raise SshKeyError("Файл слишком большой для SSH-ключа")
    head = data.lstrip()[:40]
    if head.startswith((b"ssh-", b"ecdsa-", b"---- BEGIN SSH2 PUBLIC")):
        raise SshKeyError(
            "Это открытый ключ (.pub). Нужен закрытый — файл без .pub, "
            "который начинается с «-----BEGIN … PRIVATE KEY-----»"
        )
    if b"PuTTY-User-Key-File" in data[:64]:
        raise SshKeyError(
            "Ключ PuTTY (.ppk) не подходит. В PuTTYgen: Conversions → "
            "Export OpenSSH key — и загрузите полученный файл"
        )
    try:
        key = _load_private(data)
    except TypeError:
        # cryptography: пароль не передан, а ключ зашифрован
        raise SshKeyError(
            "Ключ защищён паролем. Снимите пароль с копии ключа: "
            "ssh-keygen -p -N \"\" -f <файл> — и загрузите её"
        ) from None
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise SshKeyError(f"Не закрытый SSH-ключ ({exc})") from None
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < MIN_RSA_BITS:
            raise SshKeyError(
                f"Ключ RSA {key.key_size} бит — слишком короткий "
                f"(нужно от {MIN_RSA_BITS})"
            )
    elif not isinstance(key, (ed25519.Ed25519PrivateKey, ec.EllipticCurvePrivateKey)):
        raise SshKeyError("Поддерживаются ключи RSA, Ed25519 и ECDSA")
    return key


def _serialize(key) -> bytes:
    if isinstance(key, rsa.RSAPrivateKey):
        fmt = serialization.PrivateFormat.TraditionalOpenSSL
    else:
        fmt = serialization.PrivateFormat.OpenSSH
    return key.private_bytes(serialization.Encoding.PEM, fmt, serialization.NoEncryption())


def _write_new(path: Path, pem: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Создаём сразу с правами 600 (Linux/Docker); «x» — не затереть
    # файл, появившийся между проверкой и записью
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)


def _candidate_names(name: str):
    yield name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    for n in range(2, 21):
        yield f"{stem}-{n}.{ext}" if ext else f"{stem}-{n}"


def import_key(device_type: str, data: bytes, name: str) -> tuple[bool, Path, str]:
    """
    Сохранить закрытый ключ пользователя в data/keys/<тип>/.
    (сохранён ли новый файл, путь, открытый ключ). Тот же
    ключ уже лежит под этим именем (или «имя-N») — он и
    возвращается, второй копии нет.
    """
    key_path(device_type, name)                   # проверка имени
    key = _parse_uploaded(data)
    public = _public_line(key)
    pem = _serialize(key)

    for candidate in _candidate_names((name or devices.DEFAULT_KEY_NAME).strip()):
        try:
            path = key_path(device_type, candidate)
        except SshKeyError:
            break                                 # «имя-N» вышло длиннее 64
        if path.exists():
            try:
                same = public_key_of(path) == public
            except (SshKeyError, OSError):
                same = False
            if same:
                return False, path, public
            continue
        try:
            _write_new(path, pem)
        except FileExistsError:
            continue
        pub = path.with_name(path.name + ".pub")
        pub.write_text(public + "\n", encoding="ascii")
        return True, path, public
    raise SshKeyError(
        "В папке ключей уже есть другие ключи с таким именем — "
        "переименуйте файл и загрузите снова"
    )


def ensure_key_pair(device_type: str, name: str) -> tuple[bool, Path, str]:
    """
    (создан ли сейчас, путь закрытого ключа, открытый ключ).
    Есть файл — новый не создаётся.
    """
    path = key_path(device_type, name)
    if path.exists():
        return False, path, public_key_of(path)

    key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public = _public_line(key)

    _write_new(path, pem)
    pub = path.with_name(path.name + ".pub")
    if not pub.exists():
        pub.write_text(public + "\n", encoding="ascii")
    return True, path, public
