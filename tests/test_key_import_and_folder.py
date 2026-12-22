# =========================================================
# tests/test_key_import_and_folder.py
# =========================================================
#
# «Загрузить свой ключ» в форме устройства и папка бэкапов
# нового устройства по его названию.
#
# =========================================================

import paramiko
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from core import context, ssh_keys
from core.context import HOME_DIR


@pytest.fixture
def keys_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "KEYS_DIR", tmp_path / "keys")
    return tmp_path / "keys"


def _pem(key, fmt=serialization.PrivateFormat.OpenSSH, password=None):
    enc = (serialization.BestAvailableEncryption(password) if password
           else serialization.NoEncryption())
    return key.private_bytes(serialization.Encoding.PEM, fmt, enc)


def _rsa(bits=2048):
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


# ---------------------------------------------------------- ядро

@pytest.mark.parametrize("make, fmt, prefix", [
    (_rsa, serialization.PrivateFormat.OpenSSH, "ssh-rsa "),
    (_rsa, serialization.PrivateFormat.PKCS8, "ssh-rsa "),
    (ed25519.Ed25519PrivateKey.generate, serialization.PrivateFormat.OpenSSH, "ssh-ed25519 "),
    (lambda: ec.generate_private_key(ec.SECP256R1()), serialization.PrivateFormat.OpenSSH, "ecdsa-sha2-nistp256 "),
])
def test_import_saves_key_readable_by_plugins(keys_dir, make, fmt, prefix):
    data = _pem(make(), fmt).replace(b"\n", b"\r\n")        # файл из Windows
    created, path, public = ssh_keys.import_key("mikrotik", data, "my.key")
    assert created and path == (keys_dir / "mikrotik" / "my.key").resolve()
    assert public.startswith(prefix)
    key = paramiko.PKey.from_path(str(path))                 # так читают плагины
    assert public.split()[1] == key.get_base64()
    assert (path.parent / "my.key.pub").read_text().strip() == public
    assert b"\r\n" not in path.read_bytes()


def test_rsa_saved_as_classic_pem(keys_dir):
    _, path, _ = ssh_keys.import_key("pfsense", _pem(_rsa()), "id_rsa")
    assert path.read_bytes().startswith(b"-----BEGIN RSA PRIVATE KEY-----")


def test_same_key_is_reused_other_key_gets_suffix(keys_dir):
    first = _pem(_rsa())
    created, path, public = ssh_keys.import_key("mikrotik", first, "id_rsa")
    again = ssh_keys.import_key("mikrotik", first, "id_rsa")
    assert again == (False, path, public)

    created2, path2, public2 = ssh_keys.import_key("mikrotik", _pem(_rsa()), "id_rsa")
    assert created2 and path2.name == "id_rsa-2" and public2 != public
    assert ssh_keys.public_key_of(path) == public            # первый не тронут

    created3, path3, _ = ssh_keys.import_key("mikrotik", _pem(_rsa()), "r1.key")
    ssh_keys.import_key("mikrotik", _pem(_rsa()), "r1.key")
    assert (keys_dir / "mikrotik" / "r1-2.key").is_file()


@pytest.mark.parametrize("data, message", [
    (b"", "пустой"),
    (b"ssh-ed25519 AAAAC3Nza... user@host\n", "открытый ключ"),
    (b"PuTTY-User-Key-File-3: ssh-ed25519\n", "PuTTY"),
    (b"-----BEGIN RSA PRIVATE KEY-----\nmusor\n-----END RSA PRIVATE KEY-----\n", "Не закрытый"),
    (b"x" * 20000, "слишком большой"),
])
def test_bad_files_rejected(keys_dir, data, message):
    with pytest.raises(ssh_keys.SshKeyError, match=message):
        ssh_keys.import_key("mikrotik", data, "k")
    assert not keys_dir.exists() or not any(keys_dir.rglob("*"))


def test_encrypted_and_short_keys_rejected(keys_dir):
    with pytest.raises(ssh_keys.SshKeyError, match="паролем"):
        ssh_keys.import_key("mikrotik", _pem(_rsa(), password=b"secret"), "k")
    with pytest.raises(ssh_keys.SshKeyError, match="короткий"):
        ssh_keys.import_key("mikrotik", _pem(_rsa(1024)), "k")


def test_bad_name_rejected(keys_dir):
    with pytest.raises(ssh_keys.SshKeyError):
        ssh_keys.import_key("mikrotik", _pem(_rsa()), "../x")


# ---------------------------------------------------------- веб

@pytest.fixture
def server(keys_dir, monkeypatch):
    s = pytest.importorskip("web.server")
    pytest.importorskip("httpx2", reason="нужен httpx2 для TestClient")
    from fastapi.testclient import TestClient
    if not s.plugin_manager or "mikrotik" not in s.plugin_manager._plugins:
        pytest.skip("плагин mikrotik не загружен")
    # Реальный devices.json не пишем
    monkeypatch.setattr(s.plugin_manager, "save_routers", lambda t: None)
    s.app.dependency_overrides[s.require_auth] = lambda: "test"
    routers = s.plugin_manager._plugins["mikrotik"]["routers"]
    before = list(routers)
    yield s, TestClient(s.app), routers
    routers[:] = before
    s.app.dependency_overrides.clear()


def test_api_import_uses_file_name(server, keys_dir):
    _, c, _ = server
    text = _pem(ed25519.Ed25519PrivateKey.generate()).decode()
    r = c.post("/api/ssh-keys/import", json={
        "type": "mikrotik", "filename": "id_ed25519", "name": "id_rsa.key", "key": text,
    }).json()
    assert r["ok"] and r["created"] and r["name"] == "id_ed25519"
    assert r["public_key"].startswith("ssh-ed25519 ")
    assert (keys_dir / "mikrotik" / "id_ed25519").is_file()

    # Имя файла не подходит (пробел, кириллица) — берётся из поля
    r2 = c.post("/api/ssh-keys/import", json={
        "type": "mikrotik", "filename": "мой ключ", "name": "office.key",
        "key": _pem(_rsa()).decode(),
    }).json()
    assert r2["ok"] and r2["name"] == "office.key"


def test_api_import_errors(server):
    _, c, _ = server
    assert "Неизвестный тип" in c.post("/api/ssh-keys/import", json={"type": "nope", "key": "x"}).json()["message"]
    assert not c.post("/api/ssh-keys/import", json={"type": "mikrotik"}).json()["ok"]
    r = c.post("/api/ssh-keys/import", json={"type": "mikrotik", "key": "ssh-rsa AAAA x"}).json()
    assert not r["ok"] and "открытый ключ" in r["message"]
    assert not c.post("/api/ssh-keys/import", json=["x"]).json()["ok"]


def test_forms_have_import_button(server):
    s, c, routers = server
    assert "Загрузить свой ключ" in c.get("/add").text
    routers.append({"host": "192.0.2.77", "backup_path": str(HOME_DIR / "Backups" / "_nbm_t_edit")})
    device_id = s.plugin_manager.device_id("mikrotik", len(routers) - 1)
    page = c.get(f"/device/{device_id}/edit")
    assert page.status_code == 200 and "Загрузить свой ключ" in page.text


def _add(c, **fields):
    data = {"device_type": "mikrotik", "ip": "192.0.2.10", **fields}
    return c.post("/save-router", data=data, follow_redirects=False)


def test_empty_folder_follows_name_or_address(server):
    _, c, routers = server
    assert _add(c, name="Склад 2/A", backup_path="").status_code == 303
    assert routers[-1]["backup_path"] == str((HOME_DIR / "backups" / "Склад_2_A").resolve())

    assert _add(c, ip="192.0.2.11").status_code == 303
    assert routers[-1]["backup_path"] == str((HOME_DIR / "backups" / "192.0.2.11").resolve())


def test_add_page_has_no_fixed_default_folder(server):
    _, c, _ = server
    page = c.get("/add").text
    assert "device_main" not in page
    assert 'id="backup_path"' in page and "syncPath" in page


def test_second_device_in_same_folder_rejected(server):
    _, c, routers = server
    assert _add(c, name="nbm-dup-test").status_code == 303
    count = len(routers)
    r = _add(c, ip="192.0.2.12", backup_path="backups/nbm-dup-test")
    assert r.status_code == 400 and "уже используется устройством «nbm-dup-test»" in r.text
    assert len(routers) == count
