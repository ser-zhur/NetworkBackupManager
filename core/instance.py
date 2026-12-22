# =========================================================
# core/instance.py — оформление этого сервера
# =========================================================
#
# Одна программа на нескольких серверах (разные предприятия):
# чтобы не перепутать вкладки и сообщения, у сервера есть
# название и цвет (config.json: instance_name, instance_color).
#
#   цвет     — фирменный цвет всего интерфейса: полоса над
#              устройством, кнопки, логотип, выделение. В CSS
#              он задан переменными --brand-50…950
#              (tools/build_css.py), _base_head.html подставляет
#              выбранную палитру — пересобирать CSS не нужно.
#   название — плашка в шапке, начало заголовка вкладки
#              браузера и темы уведомлений.
#
# =========================================================

from __future__ import annotations

from core import context

MAX_NAME = 40
DEFAULT_COLOR = "blue"

_SHADES = (50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950)

# Палитры Tailwind. Красной нет: красным в программе
# показываются ошибки.
_HEX = {
    "blue": ("Синий", "eff6ff dbeafe bfdbfe 93c5fd 60a5fa 3b82f6 2563eb 1d4ed8 1e40af 1e3a8a 172554"),
    "emerald": ("Зелёный", "ecfdf5 d1fae5 a7f3d0 6ee7b7 34d399 10b981 059669 047857 065f46 064e3b 022c22"),
    "teal": ("Бирюзовый", "f0fdfa ccfbf1 99f6e4 5eead4 2dd4bf 14b8a6 0d9488 0f766e 115e59 134e4a 042f2e"),
    "violet": ("Фиолетовый", "f5f3ff ede9fe ddd6fe c4b5fd a78bfa 8b5cf6 7c3aed 6d28d9 5b21b6 4c1d95 2e1065"),
    "pink": ("Розовый", "fdf2f8 fce7f3 fbcfe8 f9a8d4 f472b6 ec4899 db2777 be185d 9d174d 831843 500724"),
    "orange": ("Оранжевый", "fff7ed ffedd5 fed7aa fdba74 fb923c f97316 ea580c c2410c 9a3412 7c2d12 431407"),
    "slate": ("Серый", "f8fafc f1f5f9 e2e8f0 cbd5e1 94a3b8 64748b 475569 334155 1e293b 0f172a 020617"),
}


def _rgb(hex6: str) -> str:
    return " ".join(str(int(hex6[i:i + 2], 16)) for i in (0, 2, 4))


PALETTES: dict[str, dict] = {
    key: {"label": label, "shades": dict(zip(_SHADES, (_rgb(h) for h in hexes.split())))}
    for key, (label, hexes) in _HEX.items()
}


def clean_name(value) -> str:
    """Одна строка, без управляющих символов, до MAX_NAME."""
    text = "".join(ch for ch in str(value or "") if ch.isprintable())
    return " ".join(text.split())[:MAX_NAME]


def clean_color(value) -> str:
    value = str(value or "").strip().lower()
    return value if value in PALETTES else DEFAULT_COLOR


def settings(config: dict | None = None) -> dict:
    """{"name", "color", "label"} из config.json."""
    if config is None:
        config = context.load_json(context.CONFIG_FILE, {})
    if not isinstance(config, dict):
        config = {}
    color = clean_color(config.get("instance_color"))
    return {
        "name": clean_name(config.get("instance_name")),
        "color": color,
        "label": PALETTES[color]["label"],
    }


def css_vars(color: str) -> str:
    """«--brand-50:239 246 255;…» для :root."""
    shades = PALETTES[clean_color(color)]["shades"]
    return ";".join(f"--brand-{n}:{rgb}" for n, rgb in shades.items())


def subject_prefix() -> str:
    """«[Завод] » для тем уведомлений; "" — название не задано."""
    try:
        name = settings()["name"]
    except Exception:
        return ""
    return f"[{name}] " if name else ""
