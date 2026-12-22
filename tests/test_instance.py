# =========================================================
# tests/test_instance.py — название и цвет этого сервера
# =========================================================

import json

import pytest

from core import context, instance, notifications
from core.notify_channels import Message


def test_palettes_are_complete_rgb_triplets():
    assert instance.DEFAULT_COLOR == "blue"
    for key, p in instance.PALETTES.items():
        assert set(p["shades"]) == {50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950}
        for rgb in p["shades"].values():
            parts = [int(x) for x in rgb.split()]
            assert len(parts) == 3 and all(0 <= x <= 255 for x in parts)
    assert instance.PALETTES["blue"]["shades"][600] == "37 99 235"     # #2563eb
    assert "rose" not in instance.PALETTES and "red" not in instance.PALETTES


def test_clean_values():
    assert instance.clean_name("  Завод \n №1\t ") == "Завод №1"
    assert instance.clean_name("x" * 100) == "x" * instance.MAX_NAME
    assert instance.clean_color("VIOLET") == "violet"
    assert instance.clean_color("red; } body {") == "blue"
    assert instance.css_vars("evil}") == instance.css_vars("blue")
    assert instance.css_vars("emerald").startswith("--brand-50:236 253 245;")


def test_settings_from_config():
    assert instance.settings({}) == {"name": "", "color": "blue", "label": "Синий"}
    assert instance.settings({"instance_name": "Офис", "instance_color": "teal"})["label"] == "Бирюзовый"
    assert instance.settings(["not a dict"])["color"] == "blue"


def test_built_css_uses_variables_with_blue_default():
    css = (context.BASE_DIR / "web" / "static" / "css" / "tailwind.css").read_text(encoding="utf-8")
    assert ":root{" + instance.css_vars("blue") + "}" in css
    assert "rgb(var(--brand-600)" in css and "#2563eb" not in css


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(context, "CONFIG_FILE", path)
    return path


def test_notification_subject_gets_server_name(config_file, monkeypatch):
    sent = []

    class Fake:
        def secret_fields(self):
            return []

        def validate(self, settings):
            return ""

        def send(self, settings, message):
            sent.append(message.subject)

    monkeypatch.setitem(notifications.CHANNELS, "fake", Fake())
    channel = {"id": "x", "type": "fake", "name": "F", "settings": {}}
    d = notifications.Dispatcher()

    d.send(channel, Message("Тема", "t"), retries=())
    config_file.write_text(json.dumps({"instance_name": "Завод"}), encoding="utf-8")
    d.send(channel, Message("Тема", "t"), retries=())
    assert sent == ["Тема", "[Завод] Тема"]


# ---------------------------------------------------------- веб

@pytest.fixture
def client(config_file):
    s = pytest.importorskip("web.server")
    pytest.importorskip("httpx2", reason="нужен httpx2 для TestClient")
    from fastapi.testclient import TestClient
    s.app.dependency_overrides[s.require_auth] = lambda: "test"
    yield s, TestClient(s.app)
    s.app.dependency_overrides.clear()


def test_default_page_has_blue_and_no_badge(client):
    s, c = client
    page = c.get("/settings?tab=general").text
    assert ":root{" + instance.css_vars("blue") + "}" in page
    assert "data-instance-name" not in page and "document.title" not in page
    import re
    assert 'id="instance"' in page
    checked = re.findall(r'name="instance_color" value="(\w+)"[^>]*?checked', page, re.S)
    assert checked == ["blue"]


def test_save_name_and_color(client, config_file, monkeypatch):
    s, c = client
    from core import settings as nbm_settings
    host, port = nbm_settings.web_config()          # те же — без проверки адреса
    form = {"host": host, "port": str(port), "max_parallel_backups": "5",
            "backup_timeout_seconds": "300", "tag_rows": "2",
            "instance_name": "  ООО <Ромашка>  ", "instance_color": "violet"}
    monkeypatch.setattr(s, "CONFIG_FILE", config_file)
    r = c.post("/settings/general/save", data=form, follow_redirects=False)
    assert r.status_code == 303 and "saved" in r.headers["location"], r.headers.get("location")
    saved = json.loads(config_file.read_text(encoding="utf-8"))
    assert saved["instance_name"] == "ООО <Ромашка>" and saved["instance_color"] == "violet"

    page = c.get("/").text
    assert ":root{" + instance.css_vars("violet") + "}" in page
    assert "data-instance-name" in page and "ООО &lt;Ромашка&gt;" in page
    assert "<Ромашка>" not in page.split("<body", 1)[1]               # экранировано
    title = json.dumps("[ООО <Ромашка>] ").replace("<", "\\u003c").replace(">", "\\u003e")
    assert "document.title = " + title + " + document.title" in page    # заголовок вкладки

    # Пустое название и синий — ключи убираются из файла
    c.post("/settings/general/save", data={**form, "instance_name": "", "instance_color": "blue"})
    saved = json.loads(config_file.read_text(encoding="utf-8"))
    assert "instance_name" not in saved and "instance_color" not in saved
    assert "data-instance-name" not in c.get("/").text
