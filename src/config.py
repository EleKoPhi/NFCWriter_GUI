import json
import os
import shutil
import uuid
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = os.path.join(APP_ROOT, "data")
os.makedirs(DATA_DIR, exist_ok=True)


DEFAULT_TERMINAL_CONFIG = {
    "value_1": 0.5,
    "value_2": 0.3,
    "service": "Service",
    "ChipPage_1": "1. OG",
    "ChipPage_2": "Enabled",
    "last_serial_port": "",
    "paypal_currency": "EUR",
    "paypal_last_sync_at": "",
    "mill_view_mode": "Auslesung",
    "mill_last_reset_stats": None,
    "dallmayr_espresso_price": 1.0,
    "terminal_id": "",
    "sync_root": "",
    "sync_auto_enabled": True,
    "sync_interval_minutes": 10,
    "sync_active_event_days": 30,
    "sync_last_total_at": "",
    "sync_last_auto_at": "",
    "backup_daily_keep": 7,
    "backup_weekly_keep": 8,
    "backup_restore_keep": 5,
}

CONFIG_PATH = os.path.join(DATA_DIR, "terminal_config.json")

# Migrate config from legacy location (next to the script) on first run.
_LEGACY_CONFIG = os.path.join(APP_ROOT, "terminal_config.json")
if os.path.exists(_LEGACY_CONFIG) and not os.path.exists(CONFIG_PATH):
    try:
        shutil.copy2(_LEGACY_CONFIG, CONFIG_PATH)
        try:
            os.remove(_LEGACY_CONFIG)
        except OSError:
            pass
    except OSError:
        CONFIG_PATH = _LEGACY_CONFIG


def load_terminal_config():
    config = dict(DEFAULT_TERMINAL_CONFIG)
    if not os.path.exists(CONFIG_PATH):
        return config

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
            stored = json.load(fp)
        if isinstance(stored, dict):
            for key in DEFAULT_TERMINAL_CONFIG:
                if key in stored:
                    config[key] = stored[key]
    except Exception:
        # Fall back to defaults when the config file is missing/corrupt.
        pass

    return config


def save_terminal_config(config=None):
    data = dict(DEFAULT_TERMINAL_CONFIG)
    if isinstance(config, dict):
        for key in DEFAULT_TERMINAL_CONFIG:
            if key in config:
                data[key] = config[key]

    with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=True, indent=2)


terminal_config = load_terminal_config()


def ensure_terminal_id():
    terminal_id = str(terminal_config.get("terminal_id", "") or "").strip()
    if terminal_id == "":
        terminal_id = "terminal-" + uuid.uuid4().hex[:12]
        terminal_config["terminal_id"] = terminal_id
        save_terminal_config(terminal_config)
    return terminal_id
