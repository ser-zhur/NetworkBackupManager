# =========================================================
# tests/test_device_addresses.py — несколько адресов устройства
# =========================================================
#
# Резервные адреса (alt_hosts): разбор поля, выбор первого
# отвечающего адреса перед бэкапом, общий ключ хоста для всех
# адресов, форма, карточка устройства, импорт CSV.
#
# =========================================================

import json
import socket

import paramiko
import pytest

from core import csv_import, device_addresses, device_status, host_keys
from core import plugin_manager as pm_module
from core.plugin_manager import PluginManager


# ---- разбор ----

@pytest.mark.parametrize("raw, expected", [
    ("", []),
    ("192.0.2.2", ["192.0.2.2"]),
    ("192.0.2.2, 198.51.100.1", ["192.0.2.2", "198.51.100.1"]),
    ("192.0.2.2\n198.51.100.1;r1.example.net", ["192.0.2.2", "198.51.100.1", "r1.example.net"]),
    ("192.0.2.2 | 192.0.2.2 ,R1.example.net r1.example.net", ["192.0.2.2", "R1.example.net"]),
    (["192.0.2.2", " ", "192.0.2.3"], ["192.0.2.2", "192.0.2.3"]),
])
def test_parse_alt_hosts(raw, expected):
    assert device_addresses.parse_alt_hosts(raw) == expected


def test_device_hosts_primary_first_without_duplicates():
    router = {"host": "192.0.2.1", "alt_hosts": ["192.0.2.1", "192.0.2.2"]}
    assert device_addresses.device_hosts(router) == ["192.0.2.1", "192.0.2.2"]
    assert device_addresses.device_hosts({"host": "192.0.2.1"}) == ["192.0.2.1"]


def test_probe_real_sockets():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    port = srv.getsockname()[1]
    try:
        assert device_addresses.probe("127.0.0.1", port, timeout=2) == ""
    finally:
        srv.close()
    assert device_addresses.probe("127.0.0.1", port, timeout=2) != ""     # закрыт


# ---- выбор адреса перед бэкапом ----

@pytest.fixture
def pm(tmp_path, monkeypatch):
    monkeypatch.setattr(pm_module, "STATE_FILE", tmp_path / "state.json")
    m = PluginManager()
    m.state_path = tmp_path / "state.json"
    return m


@pytest.fixture
def reachable(monkeypatch):
    """Какие адреса «отвечают»; probes — кого и на каком порту проверяли."""
    up: set = set()
    probes: list = []

    def fake_probe(host, port, timeout=0):
        probes.append((host, port))
        return "" if host in up else "нет ответа"

    monkeypatch.setattr(device_addresses, "probe", fake_probe)
    fake_probe.up, fake_probe.probes = up, probes
    return fake_probe


def _device(pm, tmp_path, reachable, error="", **extra):
    """Плагин «подключается» только к отвечающим адресам; error — ошибка уже после входа."""
    seen = []

    def plugin(router):
        seen.append(router["host"])
        if router["host"] not in reachable.up:
            raise TimeoutError("timed out")
        if error:
            raise RuntimeError(error)
        return []

    router = {"id": "0000000000a1", "host": "192.0.2.1", "backup_path": str(tmp_path / "d"), **extra}
    pm._plugins["fake"] = {"func": plugin, "routers": [router]}
    return router, seen


def _attempt(pm, router):
    return json.loads(pm.state_path.read_text(encoding="utf-8"))[router["id"]]["attempt"]


def test_single_address_is_not_probed(pm, tmp_path, reachable):
    router, seen = _device(pm, tmp_path, reachable)
    out = pm.backup_device("fake", router, 0)
    assert out["ok"] is False and out["error"] == "timed out"
    assert seen == ["192.0.2.1"] and reachable.probes == []
    assert "host" not in _attempt(pm, router)


def test_primary_works_without_extra_connections(pm, tmp_path, reachable):
    router, seen = _device(pm, tmp_path, reachable, alt_hosts=["192.0.2.2"], port=2222)
    reachable.up.update({"192.0.2.1", "192.0.2.2"})
    out = pm.backup_device("fake", router, 0)
    assert out["ok"] and seen == ["192.0.2.1"]
    assert reachable.probes == []                            # ни одной лишней проверки
    assert _attempt(pm, router)["host"] == "192.0.2.1"


def test_falls_back_to_first_answering(pm, tmp_path, reachable):
    router, seen = _device(pm, tmp_path, reachable, alt_hosts=["192.0.2.2", "192.0.2.3"], port=2222)
    reachable.up.add("192.0.2.3")
    out = pm.backup_device("fake", router, 0)
    assert out["ok"] and out["host"] == "192.0.2.3"
    assert seen == ["192.0.2.1", "192.0.2.3"]                # на 192.0.2.2 вход не пробовали
    assert reachable.probes == [("192.0.2.1", 2222), ("192.0.2.2", 2222), ("192.0.2.3", 2222)]
    assert router["host"] == "192.0.2.1"                     # настройки не меняются
    assert _attempt(pm, router)["host"] == "192.0.2.3"

    summary = device_status.summarize(json.loads(pm.state_path.read_text(encoding="utf-8"))[router["id"]])
    assert summary["last_host"] == "192.0.2.3"


def test_real_error_on_reachable_primary_is_not_retried(pm, tmp_path, reachable):
    router, seen = _device(pm, tmp_path, reachable, error="Authentication failed", alt_hosts=["192.0.2.2"])
    reachable.up.update({"192.0.2.1", "192.0.2.2"})
    out = pm.backup_device("fake", router, 0)
    assert out["ok"] is False and out["error"] == "Authentication failed"
    assert seen == ["192.0.2.1"]                             # не плодим неудачные входы


def test_host_key_error_is_not_retried(pm, tmp_path, reachable, monkeypatch):
    def plugin(router):
        raise paramiko.BadHostKeyException("192.0.2.1", paramiko.ECDSAKey.generate(),
                                           paramiko.ECDSAKey.generate())

    router = {"id": "0000000000a2", "host": "192.0.2.1", "alt_hosts": ["192.0.2.2"],
              "backup_path": str(tmp_path / "d")}
    pm._plugins["fake"] = {"func": plugin, "routers": [router]}
    reachable.up.add("192.0.2.2")
    assert pm.backup_device("fake", router, 0)["ok"] is False
    assert reachable.probes == []


def test_no_address_answers(pm, tmp_path, reachable):
    router, seen = _device(pm, tmp_path, reachable, alt_hosts=["192.0.2.2"])
    out = pm.backup_device("fake", router, 0)
    assert out["ok"] is False and seen == ["192.0.2.1"]
    assert out["error"] == (
        "192.0.2.1: timed out; резервные адреса не отвечают на порту 22: 192.0.2.2 — нет ответа"
    )


# ---- ключ хоста общий для всех адресов ----

@pytest.fixture
def known_hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(host_keys, "KNOWN_HOSTS_FILE", tmp_path / "known_hosts")
    monkeypatch.setattr(host_keys, "SSH_EXE_KNOWN_HOSTS_FILE", tmp_path / "known_hosts_ssh")
    return tmp_path / "known_hosts"


def test_alt_address_checked_against_primary_key(known_hosts):
    key = paramiko.ECDSAKey.generate()
    other = paramiko.ECDSAKey.generate()
    host_keys.check_and_remember("192.0.2.1", 2222, key)

    with host_keys.address_aliases("192.0.2.1", ["192.0.2.2"]):
        host_keys.check_and_remember("192.0.2.2", 2222, key)        # тот же ключ — ок
        with pytest.raises(paramiko.BadHostKeyException):
            host_keys.check_and_remember("192.0.2.2", 2222, other)  # подмена на резервном

    text = known_hosts.read_text()
    assert "192.0.2.2" not in text                                  # отдельной записи нет

    # Вне бэкапа устройства резервный адрес — просто другой хост
    host_keys.check_and_remember("192.0.2.2", 2222, other)


def test_first_contact_via_alt_is_stored_under_primary(known_hosts):
    key = paramiko.ECDSAKey.generate()
    with host_keys.address_aliases("192.0.2.1", ["192.0.2.2"]):
        host_keys.check_and_remember("192.0.2.2", 22, key)
    assert known_hosts.read_text().startswith("192.0.2.1 ")
    host_keys.check_and_remember("192.0.2.1", 22, key)


def test_ssh_exe_uses_host_key_alias(known_hosts):
    assert not any("HostKeyAlias" in o for o in host_keys.ssh_exe_options("192.0.2.2", 2222))
    with host_keys.address_aliases("192.0.2.1", ["192.0.2.2"]):
        opts = host_keys.ssh_exe_options("192.0.2.2", 2222)
        assert "-oHostKeyAlias=[192.0.2.1]:2222" in opts
        assert not any("HostKeyAlias" in o for o in host_keys.ssh_exe_options("192.0.2.1", 2222))


def test_backup_runs_plugin_with_aliases(pm, tmp_path, reachable):
    entries = []

    def plugin(router):
        entries.append(host_keys._key_entry(router["host"], 22))
        if router["host"] == "192.0.2.1":
            raise ConnectionRefusedError("refused")
        return []

    router = {"id": "0000000000b1", "host": "192.0.2.1", "alt_hosts": ["192.0.2.2"],
              "backup_path": str(tmp_path / "d")}
    pm._plugins["fake"] = {"func": plugin, "routers": [router]}
    reachable.up.add("192.0.2.2")
    assert pm.backup_device("fake", router, 0)["ok"]
    assert entries == ["192.0.2.1", "192.0.2.1"]        # и резервный — под записью основного
    assert host_keys._key_entry("192.0.2.2", 22) == "192.0.2.2"      # после бэкапа — сброшено


# ---- импорт CSV ----

def test_csv_alt_ip_column():
    rows = csv_import.read_rows("type;ip;Резервные адреса;name\nssh;192.0.2.1;192.0.2.2|192.0.2.3;R1\n")
    (_, row), = rows
    info = type("I", (), {"default_port": 22, "default_username": "admin", "type": "ssh", "fields": []})()
    form = csv_import.to_form(row, info, {})
    assert device_addresses.parse_alt_hosts(form["alt_hosts"]) == ["192.0.2.2", "192.0.2.3"]


# ---- форма и карточка ----

s = pytest.importorskip("web.server")


from tests.test_delete_safety import client, fake_devices  # noqa: E402,F401


def _update(client, dev_id, tmp_path, **fields):
    data = {"ip": "192.0.2.1", "backup_path": str(tmp_path / "d"), "username": "admin", **fields}
    return client.post(f"/device/{dev_id}/update", data=data, follow_redirects=False)


def test_edit_form_saves_and_clears_alt_hosts(client, fake_devices, tmp_path):
    fake_devices("192.0.2.1", tmp_path / "d")
    routers = s.plugin_manager._plugins["fake"]["routers"]
    dev_id = s.plugin_manager.device_id("fake", 0)

    r = _update(client, dev_id, tmp_path, alt_hosts="192.0.2.2, 192.0.2.1 198.51.100.1")
    assert r.status_code == 303, r.text
    assert routers[0]["alt_hosts"] == ["192.0.2.2", "198.51.100.1"]   # основной убран

    page = client.get(f"/api/device/{dev_id}")
    assert "резерв: 192.0.2.2, 198.51.100.1" in page.text

    r = _update(client, dev_id, tmp_path, alt_hosts="")
    assert r.status_code == 303 and "alt_hosts" not in routers[0]


@pytest.mark.parametrize("bad, message", [
    ("-oProxyCommand=calc", "«-»"),
    ("192.0.2.2/24", "«@» и «/»"),
    (" ".join(f"192.0.2.{i}" for i in range(10, 16)), "не больше 5"),
])
def test_edit_form_rejects_bad_alt_hosts(client, fake_devices, tmp_path, bad, message):
    fake_devices("192.0.2.1", tmp_path / "d")
    dev_id = s.plugin_manager.device_id("fake", 0)
    r = _update(client, dev_id, tmp_path, alt_hosts=bad)
    assert r.status_code == 400 and message in r.text
    assert "alt_hosts" not in s.plugin_manager._plugins["fake"]["routers"][0]


def test_card_warns_when_backup_went_via_alt(client, fake_devices, tmp_path):
    router = fake_devices("192.0.2.1", tmp_path / "d", alt_hosts=["192.0.2.2"])
    dev_id = s.plugin_manager.device_id("fake", 0)
    state = {s.plugin_manager.router_id(router): device_status.record_attempt(None, True, host="192.0.2.2")}
    s.STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    page = client.get(f"/api/device/{dev_id}")
    assert "последний бэкап — через 192.0.2.2" in page.text


# ---- сквозная проверка: настоящий плагин SSH и SSH-сервер ----

def test_real_ssh_plugin_via_alt_address(pm, tmp_path, known_hosts):
    import importlib.util

    from core import plugin_api
    from core.context import PLUGINS_DIR
    from tests.fake_ssh import FakeSSHServer

    spec = importlib.util.spec_from_file_location("nbm_test_ssh_alt", PLUGINS_DIR / "SSH" / "plugin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    handler = lambda cmd: ("config interface 'lan'\n", 0) if cmd == "uci export" else ("", 127)
    with FakeSSHServer(username="root", exec_handler=handler) as srv:
        router = {
            "id": "0000000000c1", "host": "127.0.0.2", "alt_hosts": ["127.0.0.1"],
            "port": srv.port, "username": "root",
            "ssh_pass": pm.storage.encrypt(srv.password),
            "ssh_key": str(tmp_path / "keys" / "id_rsa.key"),
            "backup_path": str(tmp_path / "backup"), "profile": "openwrt",
        }
        pm._plugins["ssh"] = {"func": module.run_backup, "routers": [router],
                              "info": plugin_api.load_info(module, "SSH")}
        out = pm.backup_device("ssh", router, 0)

    assert out["ok"], out["error"]
    assert out["host"] == "127.0.0.1"
    assert (tmp_path / "backup" / "uci-export.txt").read_text(encoding="utf-8") == "config interface 'lan'\n"
    # Ключ сервера записан под основным адресом
    assert known_hosts.read_text().startswith(f"[127.0.0.2]:{srv.port} ")


def test_add_form_has_alt_hosts_field():
    pytest.importorskip("httpx2", reason="нужен httpx2 для TestClient")
    from fastapi.testclient import TestClient

    s.app.dependency_overrides[s.require_auth] = lambda: "test"
    try:
        page = TestClient(s.app).get("/add")
    finally:
        s.app.dependency_overrides.clear()
    assert page.status_code == 200 and 'name="alt_hosts"' in page.text


def test_edit_form_shows_alt_hosts(client, fake_devices, tmp_path):
    fake_devices("192.0.2.1", tmp_path / "d", alt_hosts=["192.0.2.2", "192.0.2.3"])
    dev_id = s.plugin_manager.device_id("fake", 0)
    edit = client.get(f"/device/{dev_id}/edit")
    assert edit.status_code == 200
    assert 'name="alt_hosts"' in edit.text and 'value="192.0.2.2, 192.0.2.3"' in edit.text
