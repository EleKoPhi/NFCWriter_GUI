import json
import os


DEFAULT_TERMINAL_CONFIG = {
    "value_1": 0.5,
    "value_2": 0.3,
    "service": "Service",
    "ChipPage_1": "1. OG",
    "ChipPage_2": "Enabled",
    "last_serial_port": "",
}

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "terminal_config.json")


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
