
from PyQt5 import *
from PyQt5.QtCore import pyqtSignal, QObject
from PyQt5.QtWidgets import QMessageBox, QInputDialog
from PyQt5.QtWidgets import QApplication, QWidget, QInputDialog, QLineEdit

import os
import sqlite3
import serial
import serial.tools.list_ports
import random
import time
import threading
import hashlib
import json
import shutil
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as xml_escape
from .config import APP_ROOT, DATA_DIR, DEFAULT_TERMINAL_CONFIG, terminal_config, save_terminal_config, ensure_terminal_id
from .version import APP_NAME, APP_VERSION, SYNC_SCHEMA_VERSION
from .protocol_utils import (
    build_init_card_command,
    build_reset_credit_command,
    build_set_mill_config_command,
    build_write_credit_command,
    parse_card_info_response,
)

reply_time = 0.1
unknown_txt = "unknown"
unknown_no = -1
DEBUG_MILL_LOGS = True
MILL_DEFAULT_SSID = "MillControl"
MILL_DEFAULT_PW = "mill1234"
MILL_DEFAULT_KEY = "mill_secret_key"
PRICE_TIER_1 = "Tarif 1"
PRICE_TIER_2 = "Tarif 2"
MONTHLY_ACCOUNTING_SCHEMA = 1
DEFAULT_MONTHLY_ACCOUNTING_SETTINGS = {
    "schema": MONTHLY_ACCOUNTING_SCHEMA,
    "currency": "EUR",
    "price_tier_1": 0.5,
    "price_tier_2": 0.3,
    "dallmayr_espresso_price": 1.0,
    "invoice_export_format": ["xlsx", "pdf"],
    "invoice_folder": "rechnungen",
}
UNDO_SNAPSHOT_TABLES = (
    "cards",
    "topups",
    "mill_consumption",
    "mill_resets",
    "paypal_imports",
    "paypal_match_rules",
    "paypal_match_rule_deletions",
)

# noinspection PyBroadException
class Terminal(QObject):
    SerialConnection = None
    is_running = False
    is_checking = True
    serial_reply = None
    system_output = ""
    activeID = "Unkown"
    write_to_chip_flag = False
    loopfinished = False
    ActiveCardId_old = None
    information_known = False

    card_is_present = False
    card_is_present_counter = 0

    ActiveCardCredit_1 = unknown_no

    ActiveCardId = unknown_txt
    ActiveCardIdName = unknown_txt
    ActiveCardUidHex = ""

    hardware_connected = False

    UpdateUi = pyqtSignal()
    ResetPossible = pyqtSignal()
    ShowPopup = pyqtSignal()
    show_reset = False

    page_setting = 4
    credit_setting = 0.5
    credit_setting_2 = 0.3
    active_credit_setting = 0.5
    service = False
    value = 0

    store = False
    saveSql = False
    connection = None
    cursor = None
    databaseclosed = False

    msg = None

    user_name = "???"
    db_path = None
    shutdown_requested = False

    @staticmethod
    def handle_serial_input(stream):
        return stream.replace(b"\r", b"").replace(b"\n", b"")

    @staticmethod
    def _sanitize_serial_text(text):
        return str(text or "").replace("\r", "").replace("\n", "").strip()

    def _debug(self, text):
        if not DEBUG_MILL_LOGS:
            return
        msg = "[DBG] " + str(text)
        print(msg)

    @contextmanager
    def _db_connection(self):
        con = sqlite3.connect(self.db_path)
        try:
            yield con
        finally:
            con.close()

    def _write_line(self, connection, text):
        payload = text if isinstance(text, bytes) else str(text).encode("utf-8")
        if not payload.endswith(b"\n"):
            payload += b"\n"
        connection.write(payload)

    def _read_line(self, connection, timeout=None):
        old_timeout = connection.timeout
        if timeout is not None:
            connection.timeout = timeout
        try:
            raw = connection.readline()
            if not raw:
                return ""
            return self._sanitize_serial_text(raw.decode("utf-8", errors="ignore"))
        finally:
            if timeout is not None:
                connection.timeout = old_timeout

    def _await_pong(self, connection, timeout=0.6):
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            if self.shutdown_requested:
                return False
            text = self._read_line(connection, timeout=min(0.2, max(0.05, deadline - time.time())))
            if not text:
                continue
            if text == "pong":
                return True
            # Late replies from previous commands (e.g. CARD|... or ERR|...)
            # can appear while we are waiting for pong. Ignore them and keep
            # waiting briefly instead of dropping the serial connection.
            continue
        return False

    def _probe_terminal(self, connection, pong_timeout=0.2, followup_timeout=0.25):
        self._write_line(connection, "ping")
        if not self._await_pong(connection, timeout=max(0.2, float(pong_timeout))):
            return False
        self._write_line(connection, "Noop")
        self._read_line(connection, timeout=followup_timeout)
        return True

    def _mark_connection_lost(self, reason):
        message = self._sanitize_serial_text(reason) or "Terminal-Verbindung verloren"
        self._debug("serial connection lost: " + message)

        with self._serial_lock:
            if self.SerialConnection is not None:
                try:
                    self.SerialConnection.close()
                except Exception:
                    pass
            self.SerialConnection = None
            self.hardware_connected = False

        self._set_no_card_state()
        self.system_output = message
        self.UpdateUi.emit()

    def _set_no_card_state(self):
        self.card_is_present = False
        self.ActiveCardId = unknown_txt
        self.ActiveCardCredit_1 = unknown_no
        self.ActiveCardIdName = unknown_txt
        self.ActiveCardUidHex = ""
        self.show_reset = False

    def set_default_mill_config(self) -> bool:
        """Write default MillControl WiFi/auth config to terminal EEPROM."""
        if not self.ensure_hardware_connection():
            self._debug("set_default_mill_config: no serial connection")
            return False

        cmd = build_set_mill_config_command(
            MILL_DEFAULT_SSID,
            MILL_DEFAULT_PW,
            MILL_DEFAULT_KEY,
        )
        self._debug("set_default_mill_config: start")

        try:
            with self._serial_lock:
                if self.SerialConnection is None:
                    self._debug("set_default_mill_config: serial is None")
                    return False

                self.SerialConnection.flushInput()
                self.SerialConnection.flushOutput()
                self._write_line(self.SerialConnection, "ping")

                pong_ok = False
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    text = self._read_line(self.SerialConnection, timeout=0.4)
                    if not text:
                        continue
                    self._debug("set_default_mill_config: handshake recv='" + text + "'")
                    if text == "pong":
                        pong_ok = True
                        break

                if not pong_ok:
                    self._debug("set_default_mill_config: no pong")
                    return False

                self._write_line(self.SerialConnection, cmd)
                self._debug("set_default_mill_config: command sent")

                text = self._read_line(self.SerialConnection, timeout=3)
                self._debug("set_default_mill_config: recv='" + text + "'")
                return text == "MILL_CONFIG_OK"
        except Exception as err:
            self._debug("set_default_mill_config: exception=" + str(err))
            self._mark_connection_lost("Terminal-Verbindung verloren: " + str(err))
            return False
        finally:
            try:
                if self.SerialConnection is not None:
                    self.SerialConnection.timeout = 0.25
            except Exception:
                pass

    def __init__(self):
        super(Terminal, self).__init__()
        self.db_path = os.path.join(DATA_DIR, "cards.sqlite3")
        _legacy_db = os.path.join(APP_ROOT, "cards.sqlite3")
        if os.path.exists(_legacy_db) and not os.path.exists(self.db_path):
            shutil.move(_legacy_db, self.db_path)
        self.last_mill_error = ""
        self.last_mill_reset_stats = None
        self.last_serial_port = ""
        self.shutdown_requested = False
        self.terminal_id = ensure_terminal_id()
        self._serial_lock = threading.RLock()
        self._restore_last_mill_reset_stats_from_config()
        self.init_database()

    def __del__(self):
        None
        #self.save_data_base()

    def output(self, txt):
        self.system_output = txt
        self.UpdateUi.emit()

    @staticmethod
    def _parse_mill_reset_stats(text):
        msg = str(text or "").strip()
        prefix = "MILL_LOG_INFO:ResetStats "
        if not msg.startswith(prefix):
            return None

        payload = msg[len(prefix):]
        values = {}
        for part in payload.split(";"):
            if "=" not in part:
                continue
            key, value = part.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key not in ("with_pull", "no_pull"):
                continue
            try:
                values[key] = int(value)
            except Exception:
                return None

        if "with_pull" not in values or "no_pull" not in values:
            return None
        return values

    def get_last_mill_reset_stats(self):
        if not isinstance(self.last_mill_reset_stats, dict):
            return None
        return dict(self.last_mill_reset_stats)

    def _restore_last_mill_reset_stats_from_config(self):
        stats = terminal_config.get("mill_last_reset_stats")
        if not isinstance(stats, dict):
            self.last_mill_reset_stats = None
            return
        try:
            with_pull = int(stats.get("with_pull"))
            no_pull = int(stats.get("no_pull"))
        except Exception:
            self.last_mill_reset_stats = None
            return
        self.last_mill_reset_stats = {
            "with_pull": with_pull,
            "no_pull": no_pull,
        }

    def _persist_last_mill_reset_stats(self):
        if isinstance(self.last_mill_reset_stats, dict):
            terminal_config["mill_last_reset_stats"] = {
                "with_pull": int(self.last_mill_reset_stats.get("with_pull", 0)),
                "no_pull": int(self.last_mill_reset_stats.get("no_pull", 0)),
            }
        else:
            terminal_config["mill_last_reset_stats"] = None
        save_terminal_config(terminal_config)

    @staticmethod
    def humanize_mill_message(text):
        msg = str(text or "").strip()
        if msg == "":
            return ""
        if msg == "MILL_RESET_OK":
            return "Mill-Logs erfolgreich zurückgesetzt"
        if msg == "MILL_CONFIG_OK":
            return "Mill-Konfiguration erfolgreich gespeichert"
        if msg == "MILL_CONFIG_ERROR":
            return "Mill-Konfiguration konnte nicht gespeichert werden"
        if msg.startswith("MILL_RESET_INFO:UsingDefaultConfig") or msg.startswith("MILL_LOG_INFO:UsingDefaultConfig"):
            return "Standard-Mill-Konfiguration wird verwendet"
        if msg.startswith("MILL_RESET_INFO:WiFiConnect ssid=") or msg.startswith("MILL_LOG_INFO:WiFiConnect ssid="):
            return "Verbinde mit MillControl-WLAN (SSID: " + msg.split("ssid=", 1)[1] + ")"
        if msg.startswith("MILL_LOG_INFO:Retry attempt="):
            return "Erneuter Abrufversuch " + msg.split("attempt=", 1)[1]
        if msg.startswith("MILL_RESET_INFO:Retry attempt="):
            return "Erneuter Reset-Versuch " + msg.split("attempt=", 1)[1]
        if msg.startswith("MILL_LOG_INFO:RetryWiFiFailed status="):
            return "WLAN-Neuverbindung fehlgeschlagen (Status: " + msg.split("status=", 1)[1] + ")"
        if msg.startswith("MILL_RESET_INFO:RetryWiFiFailed status="):
            return "WLAN-Neuverbindung für Reset fehlgeschlagen (Status: " + msg.split("status=", 1)[1] + ")"
        if msg.startswith("MILL_LOG_INFO:BaseURL="):
            return "MillControl-API gefunden: " + msg.split("BaseURL=", 1)[1]
        if msg.startswith("MILL_RESET_INFO:BaseURL="):
            return "MillControl-Reset-API gefunden: " + msg.split("BaseURL=", 1)[1]
        if msg.startswith("MILL_LOG_INFO:FallbackBaseURL="):
            return "Verwende Fallback-API: " + msg.split("FallbackBaseURL=", 1)[1]
        if msg.startswith("MILL_RESET_INFO:FallbackBaseURL="):
            return "Verwende Fallback-Reset-API: " + msg.split("FallbackBaseURL=", 1)[1]
        if msg.startswith("MILL_LOG_INFO:PingCodeFallback="):
            code = msg.split("PingCodeFallback=", 1)[1]
            if code.startswith("-"):
                return "MillControl-Ping (Fallback) ohne verwertbare HTTP-Antwort"
            return "MillControl-Ping (Fallback): HTTP " + code
        if msg.startswith("MILL_RESET_INFO:PingCodeFallback="):
            code = msg.split("PingCodeFallback=", 1)[1]
            if code.startswith("-"):
                return "MillControl-Reset-Ping (Fallback) ohne verwertbare HTTP-Antwort"
            return "MillControl-Reset-Ping (Fallback): HTTP " + code
        if msg.startswith("MILL_LOG_INFO:PingCode="):
            code = msg.split("PingCode=", 1)[1]
            if code.startswith("-"):
                return "MillControl-Ping ohne verwertbare HTTP-Antwort"
            return "MillControl-Ping: HTTP " + code
        if msg.startswith("MILL_RESET_INFO:PingCode="):
            code = msg.split("PingCode=", 1)[1]
            if code.startswith("-"):
                return "MillControl-Reset-Ping ohne verwertbare HTTP-Antwort"
            return "MillControl-Reset-Ping: HTTP " + code
        if msg.startswith("MILL_LOG_INFO:PingUnclearDirectLogs"):
            return "Ping nicht eindeutig, Log-Abruf wird direkt versucht"
        if msg.startswith("MILL_RESET_INFO:PingUnclearDirectReset"):
            return "Ping nicht eindeutig, Reset wird direkt versucht"
        if msg.startswith("MILL_LOG_INFO:STA local=") or msg.startswith("MILL_RESET_INFO:STA local="):
            return "Netzwerkverbindung zu MillControl steht"
        if msg.startswith("MILL_LOG_ERROR:WiFiTimeout"):
            status = ""
            if "status=" in msg:
                status = msg.split("status=", 1)[1].strip()
            return "Zeitüberschreitung bei der WLAN-Verbindung zu MillControl" + (" (Status: " + status + ")" if status else "")
        if msg.startswith("MILL_LOG_ERROR:HTTP"):
            return "MillControl-API antwortet nicht korrekt (" + msg.split(":", 1)[1] + ")"
        if msg.startswith("MILL_RESET_ERROR:WiFiTimeout"):
            status = ""
            if "status=" in msg:
                status = msg.split("status=", 1)[1].strip()
            return "Zeitüberschreitung beim Verbinden zum MillControl-WLAN" + (" (Status: " + status + ")" if status else "")
        if msg.startswith("MILL_RESET_ERROR:HTTP"):
            return "Mill-Logs konnten nicht zurückgesetzt werden (" + msg.split(":", 1)[1] + ")"
        return msg

    @staticmethod
    def humanize_terminal_message(text):
        msg = str(text or "").strip()
        if msg == "":
            return ""
        if msg.startswith("ERR|CARD_MISMATCH"):
            return "Karte wurde gewechselt. Bitte dieselbe Karte erneut auflegen."
        if msg == "ERR|NO_CARD":
            return "Keine Karte erkannt. Bitte Karte erneut auflegen."
        if msg == "ERR|READ_UID":
            return "Kartendaten konnten nicht gelesen werden."
        if msg.startswith("ERR|WRITE_STATUS|"):
            parts = msg.split("|")
            status = parts[2] if len(parts) > 2 else "?"
            return "Schreiben auf Karte fehlgeschlagen (Status " + str(status) + ")."
        if msg == "ERR|INVALID_CREDIT":
            return "Ungültiger Credit-Wert."
        if msg == "ERR|INIT_TIMEOUT":
            return "Initialisierung abgebrochen: keine Karte innerhalb des Zeitlimits erkannt."
        if msg.startswith("INIT_OK|"):
            return "Karte erfolgreich initialisiert."
        if msg.startswith("WRITE_OK|"):
            return "Schreiben erfolgreich."
        if msg.startswith("RESET_OK|"):
            return "Karte erfolgreich zurückgesetzt."
        return msg

    def init_database(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cards (
                    card_id TEXT PRIMARY KEY,
                    card_name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    pricing_tier TEXT NOT NULL DEFAULT 'Tarif 1',
                    account_start_balance REAL NOT NULL DEFAULT 0
                )
                """
            )
            cur.execute("PRAGMA table_info(cards)")
            card_columns = [row[1] for row in cur.fetchall()]
            if "pricing_tier" not in card_columns:
                cur.execute(
                    "ALTER TABLE cards ADD COLUMN pricing_tier TEXT NOT NULL DEFAULT 'Tarif 1'"
                )
            if "account_start_balance" not in card_columns:
                cur.execute(
                    "ALTER TABLE cards ADD COLUMN account_start_balance REAL NOT NULL DEFAULT 0"
                )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    card_id TEXT NOT NULL,
                    amount REAL NOT NULL,
                    credit_delta INTEGER,
                    credit_after INTEGER,
                    topup_type TEXT NOT NULL DEFAULT 'Normal',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(card_id) REFERENCES cards(card_id)
                )
                """
            )
            cur.execute("PRAGMA table_info(topups)")
            columns = [row[1] for row in cur.fetchall()]
            if "topup_type" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN topup_type TEXT NOT NULL DEFAULT 'Normal'")
            if "credit_delta" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN credit_delta INTEGER")
            if "account_delta" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN account_delta REAL")
            if "note" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN note TEXT")
            if "sync_origin_terminal" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN sync_origin_terminal TEXT")
            if "sync_origin_id" not in columns:
                cur.execute("ALTER TABLE topups ADD COLUMN sync_origin_id TEXT")
            cur.execute(
                """
                UPDATE topups
                SET account_delta = CASE
                    WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                    WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                    ELSE amount
                END
                WHERE account_delta IS NULL
                """
            )
            cur.execute(
                """
                UPDATE topups
                SET account_delta = -ABS(amount)
                WHERE COALESCE(topup_type, 'Normal') = 'Kredit'
                  AND COALESCE(account_delta, 0) = 0
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mill_consumption (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id        TEXT    NOT NULL,
                    card_id         TEXT    NOT NULL,
                    uid_hex         TEXT    NOT NULL,
                    credits_debited INTEGER NOT NULL,
                    refunds_given   INTEGER NOT NULL,
                    net_consumption INTEGER NOT NULL,
                    latest_credit   INTEGER,
                    imported_at     TEXT    NOT NULL
                )
                """
            )
            cur.execute("PRAGMA table_info(mill_consumption)")
            mill_cols = [row[1] for row in cur.fetchall()]
            if "latest_credit" not in mill_cols:
                cur.execute("ALTER TABLE mill_consumption ADD COLUMN latest_credit INTEGER")
            if "sync_origin_terminal" not in mill_cols:
                cur.execute("ALTER TABLE mill_consumption ADD COLUMN sync_origin_terminal TEXT")
            if "sync_origin_id" not in mill_cols:
                cur.execute("ALTER TABLE mill_consumption ADD COLUMN sync_origin_id TEXT")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mill_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reset_at TEXT NOT NULL,
                    response_text TEXT
                )
                """
            )
            cur.execute("PRAGMA table_info(mill_resets)")
            reset_cols = [row[1] for row in cur.fetchall()]
            if "sync_origin_terminal" not in reset_cols:
                cur.execute("ALTER TABLE mill_resets ADD COLUMN sync_origin_terminal TEXT")
            if "sync_origin_id" not in reset_cols:
                cur.execute("ALTER TABLE mill_resets ADD COLUMN sync_origin_id TEXT")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS paypal_imports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    paypal_txn_key TEXT NOT NULL UNIQUE,
                    paypal_transaction_id TEXT,
                    transaction_time TEXT NOT NULL,
                    payer_name TEXT,
                    payer_email TEXT,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL,
                    card_id TEXT NOT NULL,
                    note TEXT,
                    imported_at TEXT NOT NULL
                )
                """
            )
            cur.execute("PRAGMA table_info(paypal_imports)")
            paypal_cols = [row[1] for row in cur.fetchall()]
            if "sync_origin_terminal" not in paypal_cols:
                cur.execute("ALTER TABLE paypal_imports ADD COLUMN sync_origin_terminal TEXT")
            if "sync_origin_id" not in paypal_cols:
                cur.execute("ALTER TABLE paypal_imports ADD COLUMN sync_origin_id TEXT")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS paypal_match_rules (
                    payer_key TEXT PRIMARY KEY,
                    card_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS paypal_match_rule_deletions (
                    payer_key TEXT PRIMARY KEY,
                    deleted_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ui_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action_label TEXT NOT NULL,
                    details_text TEXT,
                    snapshot_json TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_events (
                    event_id TEXT PRIMARY KEY,
                    terminal_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    applied_at TEXT,
                    file_path TEXT,
                    payload_hash TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_conflicts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    detected_at TEXT NOT NULL,
                    source_event_id TEXT,
                    table_name TEXT NOT NULL,
                    object_key TEXT NOT NULL,
                    local_json TEXT,
                    remote_json TEXT,
                    note TEXT,
                    resolved INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            con.commit()
        self.ensure_ui_history_initialized()

    def _capture_ui_snapshot(self):
        snapshot = {
            "config": {
                key: terminal_config.get(key, DEFAULT_TERMINAL_CONFIG.get(key))
                for key in DEFAULT_TERMINAL_CONFIG
            },
            "tables": {},
            "sync_artifacts": self._capture_sync_artifacts_snapshot(),
        }
        with self._db_connection() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            for table_name in UNDO_SNAPSHOT_TABLES:
                cur.execute("SELECT * FROM " + table_name + " ORDER BY rowid")
                snapshot["tables"][table_name] = [dict(row) for row in cur.fetchall()]
        return snapshot

    @staticmethod
    def _normalized_config_snapshot(config_data):
        restored = dict(DEFAULT_TERMINAL_CONFIG)
        if isinstance(config_data, dict):
            for key in DEFAULT_TERMINAL_CONFIG:
                if key in config_data:
                    restored[key] = config_data[key]
        return restored

    def ensure_ui_history_initialized(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT COUNT(*) FROM ui_history")
            row = cur.fetchone()
            if row is not None and int(row[0]) > 0:
                return
        self.record_ui_history("Startzustand", "Automatisch angelegter Ausgangszustand")

    def record_ui_history(self, action_label, details=None):
        label = str(action_label or "").strip() or "Änderung"
        detail_text = str(details).strip() if details is not None else ""
        timestamp = datetime.now().isoformat(timespec="seconds")
        snapshot_json = json.dumps(self._capture_ui_snapshot(), ensure_ascii=True, separators=(",", ":"))
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO ui_history(created_at, action_label, details_text, snapshot_json)
                VALUES(?, ?, ?, ?)
                """,
                (timestamp, label, detail_text, snapshot_json),
            )
            con.commit()
            return int(cur.lastrowid)

    def get_ui_history(self, limit=200):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT id, created_at, action_label, details_text
                FROM ui_history
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            )
            return cur.fetchall()

    def get_ui_history_stats(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(snapshot_json)), 0) FROM ui_history")
            row = cur.fetchone()
        return {
            "count": int(row[0] or 0) if row is not None else 0,
            "snapshot_bytes": int(row[1] or 0) if row is not None else 0,
            "db_bytes": int(os.path.getsize(self.db_path)) if os.path.exists(self.db_path) else 0,
        }

    @staticmethod
    def _safe_timestamp():
        return datetime.now().isoformat(timespec="microseconds").replace(":", "").replace("-", "").replace(".", "")

    @staticmethod
    def _json_hash(payload):
        encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _atomic_write_json(path, payload):
        folder = os.path.dirname(path)
        os.makedirs(folder, exist_ok=True)
        tmp_path = path + ".tmp-" + uuid.uuid4().hex
        with open(tmp_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=True, indent=2, sort_keys=True)
        os.replace(tmp_path, path)

    def _sync_root(self, sync_root=None):
        root = str(sync_root if sync_root is not None else terminal_config.get("sync_root", "")).strip()
        if root == "":
            return ""
        return os.path.abspath(root)

    def _ensure_sync_dirs(self, sync_root):
        for relative in (
            "events/active",
            "events/archive",
            "snapshots",
            "checkpoints",
            "acks",
            "terminals",
            "settings",
            "closings",
            "rechnungen",
            "paypal/importiert",
        ):
            os.makedirs(os.path.join(sync_root, relative), exist_ok=True)

    def _capture_sync_artifacts_snapshot(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "" or not os.path.isdir(root):
            return {"sync_root": root, "closings": []}

        closings = []
        closings_root = os.path.join(root, "closings")
        if os.path.isdir(closings_root):
            for folder, _dirs, files in os.walk(closings_root):
                for name in files:
                    if not name.endswith("_close.json"):
                        continue
                    path = os.path.join(folder, name)
                    try:
                        with open(path, "r", encoding="utf-8") as fp:
                            payload = json.load(fp)
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    closings.append(
                        {
                            "path": path,
                            "month": str(payload.get("month") or name[:7]),
                            "closed_at": str(payload.get("closed_at") or ""),
                            "terminal_id": str(payload.get("terminal_id") or ""),
                            "invoice_files": dict(payload.get("invoice_files") or {}),
                            "paypal": dict(payload.get("paypal") or {}),
                        }
                    )
        closings.sort(key=lambda item: (item.get("month") or "", item.get("closed_at") or "", item.get("path") or ""))
        return {"sync_root": root, "closings": closings}

    @staticmethod
    def _safe_remove_file(path):
        target = str(path or "").strip()
        if target == "" or not os.path.isfile(target):
            return False
        os.remove(target)
        return True

    def _cleanup_sync_artifacts_for_restored_history(self, restored_config, snapshot, restored_at, history_created_at):
        roots = []
        for candidate in (
            terminal_config.get("sync_root", ""),
            restored_config.get("sync_root", "") if isinstance(restored_config, dict) else "",
            (snapshot.get("sync_artifacts") or {}).get("sync_root", "") if isinstance(snapshot, dict) else "",
        ):
            root = self._sync_root(candidate)
            if root and root not in roots:
                roots.append(root)

        restored_dt = self._parse_iso_datetime(restored_at)
        if restored_dt is None:
            restored_dt = self._parse_iso_datetime(history_created_at)
        if restored_dt is None:
            return {"closings_removed": [], "files_removed": []}

        removed_closings = []
        removed_files = []
        for root in roots:
            closings_root = os.path.join(root, "closings")
            if not os.path.isdir(closings_root):
                continue
            for folder, _dirs, files in os.walk(closings_root):
                for name in files:
                    if not name.endswith("_close.json"):
                        continue
                    path = os.path.join(folder, name)
                    try:
                        with open(path, "r", encoding="utf-8") as fp:
                            closing = json.load(fp)
                    except Exception:
                        continue
                    if not isinstance(closing, dict):
                        continue
                    if str(closing.get("terminal_id") or "") != str(self.terminal_id or ""):
                        continue
                    closed_dt = self._parse_iso_datetime(closing.get("closed_at"))
                    if closed_dt is None or closed_dt <= restored_dt:
                        continue

                    invoice_files = dict(closing.get("invoice_files") or {})
                    paypal_info = dict(closing.get("paypal") or {})
                    for candidate in (
                        invoice_files.get("xlsx"),
                        invoice_files.get("pdf"),
                        paypal_info.get("copied_to"),
                    ):
                        try:
                            if self._safe_remove_file(candidate):
                                removed_files.append(str(candidate))
                        except Exception:
                            pass

                    try:
                        if self._safe_remove_file(path):
                            removed_closings.append(str(path))
                    except Exception:
                        pass

        return {
            "closings_removed": removed_closings,
            "files_removed": removed_files,
        }

    @staticmethod
    def _parse_iso_datetime(value):
        text = str(value or "").strip()
        if text == "":
            return None
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            return datetime.fromisoformat(text)
        except ValueError:
            return None

    @staticmethod
    def _month_key(year, month):
        return str(int(year)).zfill(4) + "-" + str(int(month)).zfill(2)

    def _monthly_settings_path(self, sync_root):
        return os.path.join(sync_root, "settings", "monthly_accounting.json")

    def _default_monthly_accounting_settings(self):
        settings = dict(DEFAULT_MONTHLY_ACCOUNTING_SETTINGS)
        settings["price_tier_1"] = float(terminal_config.get("value_1", settings["price_tier_1"]) or settings["price_tier_1"])
        settings["price_tier_2"] = float(terminal_config.get("value_2", settings["price_tier_2"]) or settings["price_tier_2"])
        settings["dallmayr_espresso_price"] = float(
            terminal_config.get("dallmayr_espresso_price", settings["dallmayr_espresso_price"])
            or settings["dallmayr_espresso_price"]
        )
        settings["currency"] = str(terminal_config.get("paypal_currency", settings["currency"]) or settings["currency"]).upper()
        return settings

    def read_monthly_accounting_settings(self, sync_root=None):
        root = self._sync_root(sync_root)
        settings = self._default_monthly_accounting_settings()
        if root == "":
            return settings
        path = self._monthly_settings_path(root)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    stored = json.load(fp)
                if isinstance(stored, dict):
                    for key in DEFAULT_MONTHLY_ACCOUNTING_SETTINGS:
                        if key in stored:
                            settings[key] = stored[key]
                    settings["updated_at"] = str(stored.get("updated_at") or "")
                    settings["updated_by_terminal"] = str(stored.get("updated_by_terminal") or "")
            except Exception:
                pass
        return settings

    def write_monthly_accounting_settings(self, sync_root=None, settings=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        merged = self._default_monthly_accounting_settings()
        if isinstance(settings, dict):
            for key in DEFAULT_MONTHLY_ACCOUNTING_SETTINGS:
                if key in settings:
                    merged[key] = settings[key]
        merged["schema"] = MONTHLY_ACCOUNTING_SCHEMA
        merged["updated_at"] = datetime.now().isoformat(timespec="seconds")
        merged["updated_by_terminal"] = ensure_terminal_id()
        self._atomic_write_json(self._monthly_settings_path(root), merged)
        return merged

    def ensure_monthly_accounting_settings(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        path = self._monthly_settings_path(root)
        if not os.path.exists(path):
            return self.write_monthly_accounting_settings(root)
        return self.read_monthly_accounting_settings(root)

    def get_monthly_settings_differences(self, sync_root=None):
        settings = self.read_monthly_accounting_settings(sync_root)
        local = self._default_monthly_accounting_settings()
        result = {}
        for key in ("currency", "price_tier_1", "price_tier_2", "dallmayr_espresso_price"):
            left = settings.get(key)
            right = local.get(key)
            if str(left) != str(right):
                result[key] = {"sync": left, "local": right}
        return result

    def _closing_path(self, sync_root, year, month):
        month_key = self._month_key(year, month)
        return os.path.join(sync_root, "closings", month_key[:4], month_key + "_close.json")

    def read_monthly_closing(self, sync_root=None, year=None, month=None):
        root = self._sync_root(sync_root)
        if root == "" or year is None or month is None:
            return None
        path = self._closing_path(root, year, month)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fp:
                closing = json.load(fp)
            return closing if isinstance(closing, dict) else None
        except Exception:
            return None

    def _previous_closing(self, sync_root, year, month):
        root = self._sync_root(sync_root)
        if root == "":
            return None
        best = None
        closings_root = os.path.join(root, "closings")
        if not os.path.isdir(closings_root):
            return None
        current_key = self._month_key(year, month)
        for folder, _dirs, files in os.walk(closings_root):
            for name in files:
                if not name.endswith("_close.json"):
                    continue
                path = os.path.join(folder, name)
                try:
                    with open(path, "r", encoding="utf-8") as fp:
                        closing = json.load(fp)
                except Exception:
                    continue
                month_key = str(closing.get("month") or name[:7])
                if month_key >= current_key:
                    continue
                if best is None or month_key > str(best.get("month") or ""):
                    best = closing
        return best

    def get_monthly_period(self, sync_root=None, year=None, month=None, closing_time=None):
        if year is None or month is None:
            now = datetime.now()
            year = now.year
            month = now.month
        start_dt = datetime(int(year), int(month), 1, 0, 0, 0)
        previous = self._previous_closing(sync_root, year, month)
        if previous is not None:
            prev_end = self._parse_iso_datetime(previous.get("period_end_effective") or previous.get("closed_at"))
            if prev_end is not None:
                start_dt = prev_end + timedelta(seconds=1)
        next_month = datetime(int(year) + (1 if int(month) == 12 else 0), 1 if int(month) == 12 else int(month) + 1, 1)
        end_dt = next_month - timedelta(seconds=1)
        existing = self.read_monthly_closing(sync_root, year, month)
        if existing is not None:
            existing_end = self._parse_iso_datetime(existing.get("period_end_effective") or existing.get("closed_at"))
            if existing_end is not None:
                end_dt = existing_end
        elif closing_time is not None:
            parsed = self._parse_iso_datetime(closing_time) if isinstance(closing_time, str) else closing_time
            if parsed is not None and parsed < end_dt:
                end_dt = parsed
        calendar_end = next_month - timedelta(seconds=1)
        return {
            "month": self._month_key(year, month),
            "period_start": start_dt.isoformat(timespec="seconds"),
            "period_end_effective": end_dt.isoformat(timespec="seconds"),
            "calendar_end": calendar_end.isoformat(timespec="seconds"),
            "is_closed": existing is not None,
            "closing": existing,
            "previous_closing": previous,
        }

    def _prune_backup_dir(self, folder, keep_count):
        keep = max(1, int(keep_count or 1))
        if not os.path.isdir(folder):
            return 0
        files = [
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.lower().endswith(".sqlite3")
        ]
        files.sort(key=lambda path: os.path.getmtime(path), reverse=True)
        deleted = 0
        for path in files[keep:]:
            try:
                os.remove(path)
                deleted += 1
            except Exception:
                pass
        return deleted

    def create_local_backup(self, reason="manual", backup_root=None):
        category = str(reason or "manual").strip().lower()
        if category not in ("manual", "daily", "weekly", "restore", "pre_sync"):
            category = "manual"
        root = str(backup_root or os.path.join(os.path.dirname(self.db_path), "backups")).strip()
        folder = os.path.join(root, category)
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "cards_" + self._safe_timestamp() + ".sqlite3")

        source = sqlite3.connect(self.db_path)
        try:
            dest = sqlite3.connect(target)
            try:
                source.backup(dest)
            finally:
                dest.close()
        finally:
            source.close()

        if category == "daily":
            self._prune_backup_dir(folder, terminal_config.get("backup_daily_keep", 7))
        elif category == "weekly":
            self._prune_backup_dir(folder, terminal_config.get("backup_weekly_keep", 8))
        elif category in ("restore", "pre_sync"):
            self._prune_backup_dir(folder, terminal_config.get("backup_restore_keep", 5))
        return target

    def _select_table_rows(self, table_name, columns, where_clause="", params=()):
        query = "SELECT " + ", ".join(columns) + " FROM " + table_name
        if where_clause:
            query += " WHERE " + where_clause
        with self._db_connection() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            cur.execute(query, tuple(params))
            return [dict(row) for row in cur.fetchall()]

    def _build_sync_bundle(self):
        terminal_id = ensure_terminal_id()
        self.terminal_id = terminal_id
        local_origin = "(sync_origin_terminal IS NULL OR sync_origin_terminal = '' OR sync_origin_terminal = ?)"
        return {
            "schema": 1,
            "event_type": "state_bundle",
            "event_id": uuid.uuid4().hex,
            "terminal_id": terminal_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "tables": {
                "cards": self._select_table_rows(
                    "cards",
                    ["card_id", "card_name", "created_at", "pricing_tier", "account_start_balance"],
                ),
                "topups": self._select_table_rows(
                    "topups",
                    [
                        "id", "card_id", "amount", "credit_delta", "credit_after",
                        "topup_type", "created_at", "account_delta", "note",
                    ],
                    local_origin,
                    (terminal_id,),
                ),
                "mill_consumption": self._select_table_rows(
                    "mill_consumption",
                    [
                        "id", "batch_id", "card_id", "uid_hex", "credits_debited",
                        "refunds_given", "net_consumption", "latest_credit", "imported_at",
                    ],
                    local_origin,
                    (terminal_id,),
                ),
                "mill_resets": self._select_table_rows(
                    "mill_resets",
                    ["id", "reset_at", "response_text"],
                    local_origin,
                    (terminal_id,),
                ),
                "paypal_imports": self._select_table_rows(
                    "paypal_imports",
                    [
                        "id", "paypal_txn_key", "paypal_transaction_id", "transaction_time",
                        "payer_name", "payer_email", "amount", "currency", "card_id",
                        "note", "imported_at",
                    ],
                    local_origin,
                    (terminal_id,),
                ),
                "paypal_match_rules": self._select_table_rows(
                    "paypal_match_rules",
                    ["payer_key", "card_id", "updated_at"],
                ),
                "paypal_match_rule_deletions": self._select_table_rows(
                    "paypal_match_rule_deletions",
                    ["payer_key", "deleted_at"],
                ),
            },
        }

    def _last_exported_bundle_hash(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT payload_hash
                FROM sync_events
                WHERE terminal_id = ? AND event_type = 'state_bundle'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (str(self.terminal_id),),
            )
            row = cur.fetchone()
        return "" if row is None else str(row[0] or "")

    def get_current_sync_bundle_hash(self):
        return self._json_hash(self._build_sync_bundle().get("tables", {}))

    def has_local_sync_pending(self):
        root = self._sync_root()
        if root == "":
            return False
        if not os.path.isdir(root):
            return self.get_current_sync_bundle_hash() != ""
        return self.get_current_sync_bundle_hash() != self._last_exported_bundle_hash()

    def _record_sync_event(self, event_id, terminal_id, event_type, created_at, file_path, payload_hash, applied=True):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT OR IGNORE INTO sync_events(
                    event_id, terminal_id, event_type, created_at, applied_at, file_path, payload_hash
                )
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(event_id),
                    str(terminal_id),
                    str(event_type),
                    str(created_at),
                    datetime.now().isoformat(timespec="seconds") if applied else None,
                    str(file_path or ""),
                    str(payload_hash or ""),
                ),
            )
            con.commit()
            return int(cur.rowcount or 0) > 0

    def _write_terminal_presence(self, sync_root):
        terminal_id = ensure_terminal_id()
        self.terminal_id = terminal_id
        payload = {
            "terminal_id": terminal_id,
            "last_seen": datetime.now().isoformat(timespec="seconds"),
            "app": APP_NAME,
            "app_version": APP_VERSION,
            "sync_schema": SYNC_SCHEMA_VERSION,
        }
        self._atomic_write_json(os.path.join(sync_root, "terminals", terminal_id + ".json"), payload)

    def export_sync_bundle(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        bundle = self._build_sync_bundle()
        payload_hash = self._json_hash(bundle.get("tables", {}))
        if payload_hash == self._last_exported_bundle_hash():
            return None
        bundle["payload_hash"] = payload_hash
        file_name = bundle["created_at"].replace(":", "").replace("-", "") + "_" + bundle["terminal_id"] + "_" + bundle["event_id"] + ".json"
        file_path = os.path.join(root, "events", "active", file_name)
        self._atomic_write_json(file_path, bundle)
        self._record_sync_event(
            bundle["event_id"],
            bundle["terminal_id"],
            bundle["event_type"],
            bundle["created_at"],
            file_path,
            payload_hash,
            applied=True,
        )
        return file_path

    def _latest_json_file(self, folder):
        if not os.path.isdir(folder):
            return "", {}
        candidates = []
        for name in os.listdir(folder):
            if not name.lower().endswith(".json"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    payload = json.load(fp)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            created_at = str(payload.get("created_at") or payload.get("ack_at") or "")
            candidates.append((created_at, os.path.getmtime(path), path, payload))
        if not candidates:
            return "", {}
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[-1][2], candidates[-1][3]

    def _latest_snapshot_info(self, sync_root):
        path, payload = self._latest_json_file(os.path.join(sync_root, "snapshots"))
        if not path:
            return {"path": "", "created_at": "", "snapshot_id": "", "checkpoint_id": ""}
        return {
            "path": path,
            "created_at": str(payload.get("created_at") or ""),
            "snapshot_id": str(payload.get("snapshot_id") or os.path.splitext(os.path.basename(path))[0]),
            "checkpoint_id": str(payload.get("checkpoint_id") or ""),
        }

    def _latest_checkpoint_info(self, sync_root):
        path, payload = self._latest_json_file(os.path.join(sync_root, "checkpoints"))
        if not path:
            return {"path": "", "created_at": "", "checkpoint_id": ""}
        return {
            "path": path,
            "created_at": str(payload.get("created_at") or ""),
            "checkpoint_id": str(payload.get("checkpoint_id") or os.path.splitext(os.path.basename(path))[0]),
        }

    def get_local_table_counts(self):
        counts = {}
        with self._db_connection() as con:
            cur = con.cursor()
            for table_name in UNDO_SNAPSHOT_TABLES:
                cur.execute("SELECT COUNT(*) FROM " + table_name)
                row = cur.fetchone()
                counts[table_name] = int(row[0] or 0) if row is not None else 0
        return counts

    def is_local_data_empty(self):
        counts = self.get_local_table_counts()
        return sum(int(value or 0) for value in counts.values()) == 0

    def _restore_tables_from_snapshot_state(self, state, snapshot_terminal_id):
        table_data = state.get("tables") if isinstance(state, dict) else {}
        if not isinstance(table_data, dict):
            raise ValueError("Snapshot enthaelt keine Tabellen")

        delete_order = [
            "paypal_imports",
            "paypal_match_rules",
            "paypal_match_rule_deletions",
            "topups",
            "mill_consumption",
            "mill_resets",
            "cards",
        ]
        insert_order = [
            "cards",
            "topups",
            "mill_consumption",
            "mill_resets",
            "paypal_imports",
            "paypal_match_rules",
            "paypal_match_rule_deletions",
        ]
        origin_tables = {"topups", "mill_consumption", "mill_resets", "paypal_imports"}

        with self._db_connection() as con:
            cur = con.cursor()
            for table_name in delete_order:
                cur.execute("DELETE FROM " + table_name)

            for table_name in insert_order:
                rows = list(table_data.get(table_name) or [])
                if not rows:
                    continue
                cur.execute("PRAGMA table_info(" + table_name + ")")
                columns = [col[1] for col in cur.fetchall()]
                cleaned_rows = []
                for row_data in rows:
                    row_copy = dict(row_data)
                    if table_name in origin_tables:
                        if "sync_origin_terminal" in columns and not str(row_copy.get("sync_origin_terminal") or "").strip():
                            row_copy["sync_origin_terminal"] = str(snapshot_terminal_id)
                        if "sync_origin_id" in columns and not str(row_copy.get("sync_origin_id") or "").strip():
                            row_copy["sync_origin_id"] = str(row_copy.get("id") or "")
                    cleaned_rows.append(row_copy)
                placeholders = ",".join(["?" for _ in columns])
                query = "INSERT INTO " + table_name + "(" + ",".join(columns) + ") VALUES(" + placeholders + ")"
                cur.executemany(
                    query,
                    [[row_data.get(column) for column in columns] for row_data in cleaned_rows],
                )
            con.commit()

    def bootstrap_from_latest_snapshot(self, sync_root=None, force=False):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        if not force and not self.is_local_data_empty():
            raise ValueError("Lokale Datenbank ist nicht leer. Bootstrap wird nicht automatisch ausgefuehrt.")

        snapshot_info = self._latest_snapshot_info(root)
        if not snapshot_info.get("path"):
            raise ValueError("Kein Snapshot im Sync-Ordner gefunden")
        with open(snapshot_info["path"], "r", encoding="utf-8") as fp:
            snapshot = json.load(fp)
        if not isinstance(snapshot, dict):
            raise ValueError("Snapshot ist ungueltig")
        schema = int(snapshot.get("sync_schema", snapshot.get("schema", 1)) or 1)
        if schema > SYNC_SCHEMA_VERSION:
            raise ValueError("Snapshot-Schema ist neuer als diese Programmversion")

        backup_path = self.create_local_backup(reason="pre_sync")
        snapshot_terminal_id = str(snapshot.get("terminal_id") or "snapshot")
        state = snapshot.get("state")
        if not isinstance(state, dict):
            raise ValueError("Snapshot enthaelt keinen Zustand")
        self._restore_tables_from_snapshot_state(state, snapshot_terminal_id)

        checkpoint_id = str(snapshot.get("checkpoint_id") or "")
        included_event_ids = set()
        if checkpoint_id:
            checkpoint_path = os.path.join(root, "checkpoints", checkpoint_id + ".json")
            if os.path.exists(checkpoint_path):
                try:
                    with open(checkpoint_path, "r", encoding="utf-8") as fp:
                        checkpoint = json.load(fp)
                    included_event_ids = {str(event_id) for event_id in list(checkpoint.get("included_event_ids") or [])}
                except Exception:
                    included_event_ids = set()

        for path in self._active_event_files(root):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    event = json.load(fp)
                event_id = str(event.get("event_id") or "")
                if event_id not in included_event_ids:
                    continue
                self._record_sync_event(
                    event_id,
                    str(event.get("terminal_id") or ""),
                    str(event.get("event_type") or "state_bundle"),
                    str(event.get("created_at") or snapshot_info.get("created_at") or ""),
                    path,
                    str(event.get("payload_hash") or self._json_hash(event.get("tables", {}))),
                    applied=True,
                )
            except Exception:
                continue

        imported = self.import_sync_events(root, exclude_event_ids=included_event_ids)
        if checkpoint_id:
            self._write_checkpoint_ack(root, checkpoint_id)
        self._write_terminal_presence(root)
        self.record_ui_history(
            "Sync-Snapshot uebernommen",
            "Snapshot: " + str(snapshot_info.get("snapshot_id") or "") + " | " + str(snapshot_info.get("created_at") or ""),
        )
        return {
            "backup_path": backup_path,
            "snapshot_path": snapshot_info.get("path", ""),
            "snapshot_id": snapshot_info.get("snapshot_id", ""),
            "snapshot_created_at": snapshot_info.get("created_at", ""),
            "checkpoint_id": checkpoint_id,
            "imported_rows": int(imported.get("imported", 0)),
            "skipped_events": int(imported.get("skipped", 0)),
            "conflicts": int(imported.get("conflicts", 0)),
            "status": self.get_sync_status(root),
        }

    def _insert_sync_conflict(self, cur, event_id, table_name, object_key, local_data, remote_data, note):
        cur.execute(
            """
            INSERT INTO sync_conflicts(
                detected_at, source_event_id, table_name, object_key,
                local_json, remote_json, note, resolved
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                datetime.now().isoformat(timespec="seconds"),
                str(event_id or ""),
                str(table_name),
                str(object_key),
                json.dumps(local_data, ensure_ascii=True, sort_keys=True),
                json.dumps(remote_data, ensure_ascii=True, sort_keys=True),
                str(note or ""),
            ),
        )

    def _apply_card_sync_row(self, cur, event_id, row):
        card_id = str(row.get("card_id") or "")
        if not self._is_valid_card_id(card_id):
            return 0
        remote = {
            "card_name": str(row.get("card_name") or "unbekannt"),
            "pricing_tier": self.normalize_pricing_tier(row.get("pricing_tier")),
            "account_start_balance": float(row.get("account_start_balance") or 0.0),
            "created_at": str(row.get("created_at") or datetime.now().isoformat(timespec="seconds")),
        }
        cur.execute(
            "SELECT card_name, pricing_tier, account_start_balance, created_at FROM cards WHERE card_id = ?",
            (card_id,),
        )
        existing = cur.fetchone()
        if existing is None:
            cur.execute(
                """
                INSERT INTO cards(card_id, card_name, created_at, pricing_tier, account_start_balance)
                VALUES(?, ?, ?, ?, ?)
                """,
                (card_id, remote["card_name"], remote["created_at"], remote["pricing_tier"], remote["account_start_balance"]),
            )
            return 1

        local = {
            "card_name": str(existing[0] or "unbekannt"),
            "pricing_tier": self.normalize_pricing_tier(existing[1]),
            "account_start_balance": float(existing[2] or 0.0),
            "created_at": str(existing[3] or ""),
        }
        if local == remote:
            return 0
        if local["card_name"] in ("", "unbekannt") and remote["card_name"] not in ("", "unbekannt"):
            cur.execute(
                """
                UPDATE cards
                SET card_name = ?, pricing_tier = ?, account_start_balance = ?
                WHERE card_id = ?
                """,
                (remote["card_name"], remote["pricing_tier"], remote["account_start_balance"], card_id),
            )
            return 1
        self._insert_sync_conflict(cur, event_id, "cards", card_id, local, remote, "Abweichende Kartendaten")
        return 0

    def _has_origin_row(self, cur, table_name, origin_terminal, origin_id):
        cur.execute(
            "SELECT 1 FROM " + table_name + " WHERE sync_origin_terminal = ? AND sync_origin_id = ? LIMIT 1",
            (str(origin_terminal), str(origin_id)),
        )
        return cur.fetchone() is not None

    def import_sync_event_file(self, file_path):
        with open(file_path, "r", encoding="utf-8") as fp:
            event = json.load(fp)
        if not isinstance(event, dict) or event.get("event_type") != "state_bundle":
            return {"imported": 0, "skipped": 1, "conflicts": 0}

        event_id = str(event.get("event_id") or "")
        origin_terminal = str(event.get("terminal_id") or "")
        created_at = str(event.get("created_at") or "")
        if event_id == "" or origin_terminal == "":
            return {"imported": 0, "skipped": 1, "conflicts": 0}
        if origin_terminal == str(self.terminal_id):
            return {"imported": 0, "skipped": 1, "conflicts": 0}
        payload_hash = str(event.get("payload_hash") or self._json_hash(event.get("tables", {})))

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT 1 FROM sync_events WHERE event_id = ?", (event_id,))
            if cur.fetchone() is not None:
                return {"imported": 0, "skipped": 1, "conflicts": 0}

            before_conflicts = 0
            cur.execute("SELECT COUNT(*) FROM sync_conflicts")
            row = cur.fetchone()
            if row is not None:
                before_conflicts = int(row[0] or 0)

            imported = 0
            tables = event.get("tables") if isinstance(event.get("tables"), dict) else {}
            for card_row in list(tables.get("cards") or []):
                imported += self._apply_card_sync_row(cur, event_id, dict(card_row))

            for row_data in list(tables.get("topups") or []):
                source_id = str(row_data.get("id") or "")
                if source_id == "" or self._has_origin_row(cur, "topups", origin_terminal, source_id):
                    continue
                card_id = str(row_data.get("card_id") or "")
                if not self._is_valid_card_id(card_id):
                    continue
                cur.execute(
                    """
                    INSERT INTO topups(
                        card_id, amount, credit_delta, credit_after, topup_type,
                        created_at, account_delta, note, sync_origin_terminal, sync_origin_id
                    )
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        card_id,
                        float(row_data.get("amount") or 0.0),
                        None if row_data.get("credit_delta") is None else int(row_data.get("credit_delta")),
                        None if row_data.get("credit_after") is None else int(row_data.get("credit_after")),
                        str(row_data.get("topup_type") or "Normal"),
                        str(row_data.get("created_at") or created_at),
                        None if row_data.get("account_delta") is None else float(row_data.get("account_delta")),
                        None if row_data.get("note") is None else str(row_data.get("note")),
                        origin_terminal,
                        source_id,
                    ),
                )
                imported += 1

            for row_data in list(tables.get("paypal_imports") or []):
                source_id = str(row_data.get("id") or "")
                txn_key = str(row_data.get("paypal_txn_key") or "")
                if source_id == "" or txn_key == "" or self._has_origin_row(cur, "paypal_imports", origin_terminal, source_id):
                    continue
                cur.execute("SELECT 1 FROM paypal_imports WHERE paypal_txn_key = ?", (txn_key,))
                if cur.fetchone() is not None:
                    continue
                cur.execute(
                    """
                    INSERT INTO paypal_imports(
                        paypal_txn_key, paypal_transaction_id, transaction_time,
                        payer_name, payer_email, amount, currency, card_id, note,
                        imported_at, sync_origin_terminal, sync_origin_id
                    )
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        txn_key,
                        str(row_data.get("paypal_transaction_id") or ""),
                        str(row_data.get("transaction_time") or ""),
                        str(row_data.get("payer_name") or ""),
                        str(row_data.get("payer_email") or ""),
                        float(row_data.get("amount") or 0.0),
                        str(row_data.get("currency") or ""),
                        str(row_data.get("card_id") or ""),
                        None if row_data.get("note") is None else str(row_data.get("note")),
                        str(row_data.get("imported_at") or created_at),
                        origin_terminal,
                        source_id,
                    ),
                )
                imported += 1

            for row_data in list(tables.get("paypal_match_rule_deletions") or []):
                payer_key = str(row_data.get("payer_key") or "")
                deleted_at = str(row_data.get("deleted_at") or created_at)
                if payer_key == "":
                    continue
                cur.execute("SELECT deleted_at FROM paypal_match_rule_deletions WHERE payer_key = ?", (payer_key,))
                existing_deletion = cur.fetchone()
                if existing_deletion is None or str(existing_deletion[0] or "") < deleted_at:
                    cur.execute(
                        """
                        INSERT INTO paypal_match_rule_deletions(payer_key, deleted_at)
                        VALUES(?, ?)
                        ON CONFLICT(payer_key) DO UPDATE SET deleted_at=excluded.deleted_at
                        """,
                        (payer_key, deleted_at),
                    )
                cur.execute("DELETE FROM paypal_match_rules WHERE payer_key = ? AND updated_at <= ?", (payer_key, deleted_at))
                imported += 1

            for row_data in list(tables.get("paypal_match_rules") or []):
                payer_key = str(row_data.get("payer_key") or "")
                card_id = str(row_data.get("card_id") or "")
                if payer_key == "" or not self._is_valid_card_id(card_id):
                    continue
                updated_at = str(row_data.get("updated_at") or created_at)
                cur.execute("SELECT deleted_at FROM paypal_match_rule_deletions WHERE payer_key = ?", (payer_key,))
                deletion = cur.fetchone()
                if deletion is not None and str(deletion[0] or "") >= updated_at:
                    continue
                cur.execute("SELECT card_id FROM paypal_match_rules WHERE payer_key = ?", (payer_key,))
                existing = cur.fetchone()
                if existing is None:
                    cur.execute(
                        "INSERT INTO paypal_match_rules(payer_key, card_id, updated_at) VALUES(?, ?, ?)",
                        (payer_key, card_id, updated_at),
                    )
                    cur.execute("DELETE FROM paypal_match_rule_deletions WHERE payer_key = ? AND deleted_at < ?", (payer_key, updated_at))
                    imported += 1
                elif str(existing[0]) != card_id:
                    self._insert_sync_conflict(
                        cur,
                        event_id,
                        "paypal_match_rules",
                        payer_key,
                        {"card_id": str(existing[0])},
                        {"card_id": card_id},
                        "Abweichende PayPal-Zuordnung",
                    )

            for row_data in list(tables.get("mill_resets") or []):
                source_id = str(row_data.get("id") or "")
                if source_id == "" or self._has_origin_row(cur, "mill_resets", origin_terminal, source_id):
                    continue
                cur.execute(
                    """
                    INSERT INTO mill_resets(reset_at, response_text, sync_origin_terminal, sync_origin_id)
                    VALUES(?, ?, ?, ?)
                    """,
                    (
                        str(row_data.get("reset_at") or created_at),
                        str(row_data.get("response_text") or ""),
                        origin_terminal,
                        source_id,
                    ),
                )
                imported += 1

            for row_data in list(tables.get("mill_consumption") or []):
                source_id = str(row_data.get("id") or "")
                if source_id == "" or self._has_origin_row(cur, "mill_consumption", origin_terminal, source_id):
                    continue
                cur.execute(
                    """
                    INSERT INTO mill_consumption(
                        batch_id, card_id, uid_hex, credits_debited, refunds_given,
                        net_consumption, latest_credit, imported_at,
                        sync_origin_terminal, sync_origin_id
                    )
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(row_data.get("batch_id") or ""),
                        str(row_data.get("card_id") or ""),
                        str(row_data.get("uid_hex") or ""),
                        int(row_data.get("credits_debited") or 0),
                        int(row_data.get("refunds_given") or 0),
                        int(row_data.get("net_consumption") or 0),
                        None if row_data.get("latest_credit") is None else int(row_data.get("latest_credit")),
                        str(row_data.get("imported_at") or created_at),
                        origin_terminal,
                        source_id,
                    ),
                )
                imported += 1

            cur.execute(
                """
                INSERT INTO sync_events(event_id, terminal_id, event_type, created_at, applied_at, file_path, payload_hash)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    origin_terminal,
                    "state_bundle",
                    created_at,
                    datetime.now().isoformat(timespec="seconds"),
                    str(file_path),
                    payload_hash,
                ),
            )
            cur.execute("SELECT COUNT(*) FROM sync_conflicts")
            row = cur.fetchone()
            after_conflicts = int(row[0] or 0) if row is not None else before_conflicts
            con.commit()
        return {
            "imported": int(imported),
            "skipped": 0,
            "conflicts": max(0, after_conflicts - before_conflicts),
        }

    def _active_event_files(self, sync_root):
        active_dir = os.path.join(sync_root, "events", "active")
        if not os.path.isdir(active_dir):
            return []
        files = [
            os.path.join(active_dir, name)
            for name in os.listdir(active_dir)
            if name.lower().endswith(".json")
        ]
        files.sort()
        return files

    def import_sync_events(self, sync_root=None, exclude_event_ids=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        excluded = {str(event_id) for event_id in list(exclude_event_ids or [])}
        totals = {"imported": 0, "skipped": 0, "conflicts": 0, "files": 0}
        for path in self._active_event_files(root):
            if excluded:
                try:
                    with open(path, "r", encoding="utf-8") as fp:
                        event = json.load(fp)
                    if str(event.get("event_id") or "") in excluded:
                        totals["files"] += 1
                        totals["skipped"] += 1
                        continue
                except Exception:
                    pass
            try:
                result = self.import_sync_event_file(path)
            except Exception as err:
                result = {"imported": 0, "skipped": 0, "conflicts": 1}
                with self._db_connection() as con:
                    cur = con.cursor()
                    self._insert_sync_conflict(
                        cur,
                        "",
                        "sync_event",
                        os.path.basename(path),
                        {},
                        {},
                        "Sync-Datei konnte nicht importiert werden: " + str(err),
                    )
                    con.commit()
            totals["files"] += 1
            totals["imported"] += int(result.get("imported", 0))
            totals["skipped"] += int(result.get("skipped", 0))
            totals["conflicts"] += int(result.get("conflicts", 0))
        return totals

    def _known_sync_terminals(self, sync_root):
        terminal_dir = os.path.join(sync_root, "terminals")
        terminals = set()
        if os.path.isdir(terminal_dir):
            for name in os.listdir(terminal_dir):
                if name.lower().endswith(".json"):
                    terminals.add(os.path.splitext(name)[0])
        terminals.add(str(self.terminal_id))
        return sorted(terminals)

    def _write_sync_snapshot_and_checkpoint(self, sync_root):
        event_ids = []
        for path in self._active_event_files(sync_root):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    event = json.load(fp)
                event_id = str(event.get("event_id") or "")
                if event_id:
                    event_ids.append(event_id)
            except Exception:
                continue

        checkpoint_id = "checkpoint-" + self._safe_timestamp() + "-" + uuid.uuid4().hex[:8]
        snapshot = {
            "schema": 1,
            "sync_schema": SYNC_SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "snapshot_id": "snapshot-" + self._safe_timestamp() + "-" + uuid.uuid4().hex[:8],
            "checkpoint_id": checkpoint_id,
            "terminal_id": str(self.terminal_id),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "state": self._capture_ui_snapshot(),
        }
        snapshot_path = os.path.join(sync_root, "snapshots", snapshot["snapshot_id"] + ".json")
        self._atomic_write_json(snapshot_path, snapshot)

        checkpoint = {
            "schema": 1,
            "sync_schema": SYNC_SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "checkpoint_id": checkpoint_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "created_by": str(self.terminal_id),
            "included_event_ids": sorted(set(event_ids)),
            "included_event_ids_hash": self._json_hash(sorted(set(event_ids))),
            "known_terminals": self._known_sync_terminals(sync_root),
        }
        checkpoint_path = os.path.join(sync_root, "checkpoints", checkpoint_id + ".json")
        self._atomic_write_json(checkpoint_path, checkpoint)
        self._write_checkpoint_ack(sync_root, checkpoint_id)
        return snapshot_path, checkpoint_path

    def _write_checkpoint_ack(self, sync_root, checkpoint_id):
        ack_dir = os.path.join(sync_root, "acks", str(checkpoint_id))
        payload = {
            "checkpoint_id": str(checkpoint_id),
            "terminal_id": str(self.terminal_id),
            "ack_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._atomic_write_json(os.path.join(ack_dir, str(self.terminal_id) + ".json"), payload)

    def _ack_applicable_checkpoints(self, sync_root):
        checkpoint_dir = os.path.join(sync_root, "checkpoints")
        if not os.path.isdir(checkpoint_dir):
            return 0
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT event_id FROM sync_events")
            seen = {str(row[0]) for row in cur.fetchall()}
        acked = 0
        for name in os.listdir(checkpoint_dir):
            if not name.lower().endswith(".json"):
                continue
            path = os.path.join(checkpoint_dir, name)
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    checkpoint = json.load(fp)
            except Exception:
                continue
            event_ids = {str(event_id) for event_id in list(checkpoint.get("included_event_ids") or [])}
            if event_ids and not event_ids.issubset(seen):
                continue
            checkpoint_id = str(checkpoint.get("checkpoint_id") or os.path.splitext(name)[0])
            self._write_checkpoint_ack(sync_root, checkpoint_id)
            acked += 1
        return acked

    def cleanup_sync_events(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "":
            return 0
        checkpoint_dir = os.path.join(root, "checkpoints")
        if not os.path.isdir(checkpoint_dir):
            return 0
        known_terminals = set(self._known_sync_terminals(root))
        candidates = []
        for name in os.listdir(checkpoint_dir):
            if not name.lower().endswith(".json"):
                continue
            path = os.path.join(checkpoint_dir, name)
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    checkpoint = json.load(fp)
            except Exception:
                continue
            checkpoint_id = str(checkpoint.get("checkpoint_id") or os.path.splitext(name)[0])
            ack_dir = os.path.join(root, "acks", checkpoint_id)
            acked = set()
            if os.path.isdir(ack_dir):
                acked = {
                    os.path.splitext(ack_name)[0]
                    for ack_name in os.listdir(ack_dir)
                    if ack_name.lower().endswith(".json")
                }
            if known_terminals.issubset(acked):
                candidates.append((str(checkpoint.get("created_at") or ""), checkpoint))
        if not candidates:
            return 0
        candidates.sort(key=lambda item: item[0])
        checkpoint = candidates[-1][1]
        removable = {str(event_id) for event_id in list(checkpoint.get("included_event_ids") or [])}
        if not removable:
            return 0

        cutoff_seconds = max(1, int(terminal_config.get("sync_active_event_days", 30) or 30)) * 24 * 60 * 60
        now = datetime.now().timestamp()
        moved = 0
        for path in self._active_event_files(root):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    event = json.load(fp)
                event_id = str(event.get("event_id") or "")
                if event_id not in removable:
                    continue
                if now - os.path.getmtime(path) < cutoff_seconds:
                    continue
                created_at = str(event.get("created_at") or "")
                month = created_at[:7] if len(created_at) >= 7 else "unknown"
                archive_dir = os.path.join(root, "events", "archive", month)
                os.makedirs(archive_dir, exist_ok=True)
                shutil.move(path, os.path.join(archive_dir, os.path.basename(path)))
                moved += 1
            except Exception:
                continue
        return moved

    def get_sync_status(self, sync_root=None):
        root = self._sync_root(sync_root)
        status = {
            "terminal_id": str(self.terminal_id),
            "sync_root": root,
            "db_path": str(self.db_path),
            "sync_available": False,
            "active_events": 0,
            "known_terminals": 0,
            "conflicts": 0,
            "last_event": "",
            "last_import": "",
            "last_export": "",
            "latest_snapshot": "",
            "latest_snapshot_id": "",
            "latest_snapshot_path": "",
            "latest_checkpoint": "",
            "latest_checkpoint_id": "",
            "last_total_sync": str(terminal_config.get("sync_last_total_at", "") or ""),
            "last_auto_sync": str(terminal_config.get("sync_last_auto_at", "") or ""),
            "local_counts": {},
            "local_data_empty": False,
        }
        if root and os.path.isdir(root):
            status["sync_available"] = True
            status["active_events"] = len(self._active_event_files(root))
            status["known_terminals"] = len(self._known_sync_terminals(root))
            snapshot_info = self._latest_snapshot_info(root)
            checkpoint_info = self._latest_checkpoint_info(root)
            status["latest_snapshot"] = snapshot_info.get("created_at", "")
            status["latest_snapshot_id"] = snapshot_info.get("snapshot_id", "")
            status["latest_snapshot_path"] = snapshot_info.get("path", "")
            status["latest_checkpoint"] = checkpoint_info.get("created_at", "")
            status["latest_checkpoint_id"] = checkpoint_info.get("checkpoint_id", "")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT COUNT(*) FROM sync_conflicts WHERE resolved = 0")
            row = cur.fetchone()
            status["conflicts"] = int(row[0] or 0) if row is not None else 0
            cur.execute("SELECT MAX(applied_at) FROM sync_events")
            row = cur.fetchone()
            status["last_event"] = "" if row is None or row[0] is None else str(row[0])
            cur.execute("SELECT MAX(applied_at) FROM sync_events WHERE terminal_id != ?", (str(self.terminal_id),))
            row = cur.fetchone()
            status["last_import"] = "" if row is None or row[0] is None else str(row[0])
            cur.execute(
                "SELECT MAX(created_at) FROM sync_events WHERE terminal_id = ? AND event_type = 'state_bundle'",
                (str(self.terminal_id),),
            )
            row = cur.fetchone()
            status["last_export"] = "" if row is None or row[0] is None else str(row[0])
        status["local_counts"] = self.get_local_table_counts()
        status["local_data_empty"] = self.is_local_data_empty()
        return status

    def run_total_sync(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        os.makedirs(root, exist_ok=True)
        self._ensure_sync_dirs(root)
        self.terminal_id = ensure_terminal_id()
        terminal_config["sync_root"] = root
        save_terminal_config(terminal_config)

        backup_path = self.create_local_backup(reason="pre_sync")
        self._write_terminal_presence(root)
        imported = self.import_sync_events(root)
        exported_path = self.export_sync_bundle(root)
        self._ack_applicable_checkpoints(root)
        snapshot_path, checkpoint_path = self._write_sync_snapshot_and_checkpoint(root)
        archived_count = self.cleanup_sync_events(root)
        terminal_config["sync_last_total_at"] = datetime.now().isoformat(timespec="seconds")
        save_terminal_config(terminal_config)
        return {
            "backup_path": backup_path,
            "imported_rows": int(imported.get("imported", 0)),
            "skipped_events": int(imported.get("skipped", 0)),
            "conflicts": int(imported.get("conflicts", 0)),
            "exported": exported_path is not None,
            "exported_path": "" if exported_path is None else str(exported_path),
            "snapshot_path": snapshot_path,
            "checkpoint_path": checkpoint_path,
            "archived_events": int(archived_count),
            "status": self.get_sync_status(root),
        }

    def run_background_sync(self, sync_root=None):
        root = self._sync_root(sync_root)
        if root == "":
            return {
                "skipped": True,
                "reason": "Kein Sync-Ordner konfiguriert",
                "imported_rows": 0,
                "skipped_events": 0,
                "conflicts": 0,
                "exported": False,
                "archived_events": 0,
                "status": self.get_sync_status(root),
            }
        os.makedirs(root, exist_ok=True)

        self._ensure_sync_dirs(root)
        self.terminal_id = ensure_terminal_id()
        terminal_config["sync_root"] = root
        save_terminal_config(terminal_config)
        self._write_terminal_presence(root)
        imported = self.import_sync_events(root)
        exported_path = self.export_sync_bundle(root)
        self._ack_applicable_checkpoints(root)
        archived_count = self.cleanup_sync_events(root)
        terminal_config["sync_last_auto_at"] = datetime.now().isoformat(timespec="seconds")
        save_terminal_config(terminal_config)
        return {
            "skipped": False,
            "reason": "",
            "imported_rows": int(imported.get("imported", 0)),
            "skipped_events": int(imported.get("skipped", 0)),
            "conflicts": int(imported.get("conflicts", 0)),
            "exported": exported_path is not None,
            "exported_path": "" if exported_path is None else str(exported_path),
            "archived_events": int(archived_count),
            "status": self.get_sync_status(root),
        }

    def prune_ui_history(self, keep_last=100):
        keep_count = max(1, int(keep_last or 1))
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT COUNT(*) FROM ui_history")
            row = cur.fetchone()
            total_count = int(row[0] or 0) if row is not None else 0
            if total_count <= keep_count:
                return 0
            delete_count = total_count - keep_count
            cur.execute(
                """
                DELETE FROM ui_history
                WHERE id IN (
                    SELECT id FROM ui_history
                    ORDER BY id ASC
                    LIMIT ?
                )
                """,
                (delete_count,),
            )
            con.commit()
            return int(cur.rowcount or 0)

    def restore_ui_history(self, history_id):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT id, created_at, action_label, details_text, snapshot_json
                FROM ui_history
                WHERE id = ?
                """,
                (int(history_id),),
            )
            row = cur.fetchone()

        if row is None:
            return None

        snapshot = json.loads(str(row[4] or "{}"))
        table_data = snapshot.get("tables") if isinstance(snapshot, dict) else {}
        if not isinstance(table_data, dict):
            table_data = {}

        delete_order = [
            "paypal_imports",
            "paypal_match_rules",
            "paypal_match_rule_deletions",
            "topups",
            "mill_consumption",
            "mill_resets",
            "cards",
        ]
        insert_order = [
            "cards",
            "topups",
            "mill_consumption",
            "mill_resets",
            "paypal_imports",
            "paypal_match_rules",
            "paypal_match_rule_deletions",
        ]

        with self._db_connection() as con:
            cur = con.cursor()
            for table_name in delete_order:
                cur.execute("DELETE FROM " + table_name)

            for table_name in insert_order:
                rows = list(table_data.get(table_name) or [])
                if not rows:
                    continue
                cur.execute("PRAGMA table_info(" + table_name + ")")
                columns = [col[1] for col in cur.fetchall()]
                placeholders = ",".join(["?" for _ in columns])
                query = (
                    "INSERT INTO "
                    + table_name
                    + "("
                    + ",".join(columns)
                    + ") VALUES("
                    + placeholders
                    + ")"
                )
                cur.executemany(
                    query,
                    [[row_data.get(column) for column in columns] for row_data in rows],
                )
            con.commit()

        restored_config = self._normalized_config_snapshot(snapshot.get("config"))
        terminal_config.clear()
        terminal_config.update(restored_config)
        save_terminal_config(terminal_config)
        sync_cleanup = self._cleanup_sync_artifacts_for_restored_history(
            restored_config,
            snapshot,
            restored_at=row[1],
            history_created_at=row[1],
        )

        self.record_ui_history(
            "Historie wiederhergestellt",
            "Stand vom " + str(row[1]) + " | " + str(row[2] or ""),
        )
        return {
            "id": int(row[0]),
            "created_at": str(row[1] or ""),
            "action_label": str(row[2] or ""),
            "details_text": str(row[3] or ""),
            "sync_cleanup": sync_cleanup,
        }

    @staticmethod
    def normalize_pricing_tier(value):
        text = str(value or "").strip()
        if text == PRICE_TIER_2:
            return PRICE_TIER_2
        return PRICE_TIER_1

    def _is_valid_card_id(self, card_id):
        return str(card_id) not in ("", unknown_txt, "0")

    @staticmethod
    def _consumption_charge_after_credit_topups(consumed_eur, credit_topup_eur):
        remaining = float(consumed_eur or 0.0) - float(credit_topup_eur or 0.0)
        return round(max(0.0, remaining), 2)

    def ensure_card_record(self, card_id, card_name=None):
        if not self._is_valid_card_id(card_id):
            return

        card_id = str(card_id)
        fallback_name = str(card_name or "").strip()
        if fallback_name == "":
            existing_name = self.get_card_name(card_id)
            fallback_name = str(existing_name or "").strip() or "unbekannt"

        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO cards(card_id, card_name, created_at)
                VALUES(?, ?, ?)
                ON CONFLICT(card_id) DO NOTHING
                """,
                (card_id, fallback_name, timestamp),
            )
            con.commit()

    def get_card_name(self, card_id):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT card_name FROM cards WHERE card_id = ?", (str(card_id),))
            row = cur.fetchone()
            if row is None:
                return None
            return row[0]

    def set_card_name(self, card_id, card_name):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO cards(card_id, card_name, created_at)
                VALUES(?, ?, ?)
                ON CONFLICT(card_id) DO UPDATE SET card_name=excluded.card_name
                """,
                (str(card_id), str(card_name), timestamp),
            )
            con.commit()

    def get_card_account_settings(self, card_id):
        card_id = str(card_id)
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT card_name, pricing_tier, account_start_balance
                FROM cards
                WHERE card_id = ?
                """,
                (card_id,),
            )
            row = cur.fetchone()

        if row is None:
            return {
                "card_id": card_id,
                "card_name": self.get_card_name(card_id) or "unbekannt",
                "pricing_tier": PRICE_TIER_1,
                "account_start_balance": 0.0,
            }

        return {
            "card_id": card_id,
            "card_name": row[0] or "unbekannt",
            "pricing_tier": self.normalize_pricing_tier(row[1]),
            "account_start_balance": float(row[2] or 0.0),
        }

    def save_card_account_settings(self, card_id, card_name=None, pricing_tier=None, account_start_balance=None):
        if not self._is_valid_card_id(card_id):
            return

        current = self.get_card_account_settings(card_id)
        merged_name = str(card_name).strip() if card_name is not None else str(current["card_name"])
        if merged_name == "":
            merged_name = "unbekannt"

        merged_tier = self.normalize_pricing_tier(
            pricing_tier if pricing_tier is not None else current["pricing_tier"]
        )
        merged_balance = float(
            account_start_balance
            if account_start_balance is not None
            else current["account_start_balance"]
        )

        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO cards(card_id, card_name, created_at, pricing_tier, account_start_balance)
                VALUES(?, ?, ?, ?, ?)
                ON CONFLICT(card_id) DO UPDATE SET
                    card_name=excluded.card_name,
                    pricing_tier=excluded.pricing_tier,
                    account_start_balance=excluded.account_start_balance
                """,
                (str(card_id), merged_name, timestamp, merged_tier, merged_balance),
            )
            con.commit()

    def set_card_pricing_tier(self, card_id, pricing_tier):
        if not self._is_valid_card_id(card_id):
            return
        settings = self.get_card_account_settings(card_id)
        self.save_card_account_settings(
            card_id,
            card_name=settings["card_name"],
            pricing_tier=pricing_tier,
            account_start_balance=settings["account_start_balance"],
        )

    def get_price_for_card(self, card_id):
        settings = self.get_card_account_settings(card_id)
        if settings["pricing_tier"] == PRICE_TIER_2:
            return float(self.credit_setting_2)
        return float(self.credit_setting)

    def log_topup(self, card_id, amount, credit_after, topup_type="Normal", credit_delta=None, account_delta=None, note=None):
        self.ensure_card_record(card_id)
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO topups(card_id, amount, credit_delta, credit_after, topup_type, account_delta, note, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(card_id),
                    float(amount),
                    None if credit_delta is None else int(credit_delta),
                    None if credit_after is None else int(credit_after),
                    str(topup_type),
                    None if account_delta is None else float(account_delta),
                    None if note is None else str(note),
                    timestamp,
                ),
            )
            con.commit()

    def get_latest_known_credit(self, card_id):
        card_id = str(card_id)
        if str(self.ActiveCardId) == card_id and int(self.ActiveCardCredit_1) >= 0:
            return int(self.ActiveCardCredit_1)

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT credit_after
                FROM topups
                WHERE card_id = ?
                  AND credit_after IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (card_id,),
            )
            row = cur.fetchone()

        if row is None:
            return None
        return int(row[0])

    def book_account_payment(self, card_id, amount, note=None, topup_type="Zahlung"):
        card_id = str(card_id)
        payment_amount = float(amount)
        if not self._is_valid_card_id(card_id):
            return False
        if payment_amount <= 0:
            return False

        latest_credit = self.get_latest_known_credit(card_id)
        payment_note = str(note).strip() if note is not None else ""
        if payment_note == "":
            payment_note = "Online-Zahlung"

        self.log_topup(
            card_id,
            payment_amount,
            latest_credit,
            str(topup_type or "Zahlung"),
            credit_delta=0,
            account_delta=payment_amount,
            note=payment_note,
        )
        return True

    def get_paypal_imported_keys(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT paypal_txn_key FROM paypal_imports")
            return {str(row[0]) for row in cur.fetchall()}

    def get_paypal_match_rules(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT payer_key, card_id FROM paypal_match_rules")
            return {str(row[0]): str(row[1]) for row in cur.fetchall()}

    def save_paypal_match_rule(self, payer_key, card_id):
        if str(payer_key or "").strip() == "" or not self._is_valid_card_id(card_id):
            return
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO paypal_match_rules(payer_key, card_id, updated_at)
                VALUES(?, ?, ?)
                ON CONFLICT(payer_key) DO UPDATE SET
                    card_id=excluded.card_id,
                    updated_at=excluded.updated_at
                """,
                (str(payer_key), str(card_id), timestamp),
            )
            cur.execute("DELETE FROM paypal_match_rule_deletions WHERE payer_key = ?", (str(payer_key),))
            con.commit()

    def list_paypal_match_rules(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT
                    r.payer_key,
                    r.card_id,
                    COALESCE(c.card_name, 'unbekannt') AS card_name,
                    r.updated_at
                FROM paypal_match_rules r
                LEFT JOIN cards c ON c.card_id = r.card_id
                ORDER BY LOWER(COALESCE(c.card_name, '')), r.payer_key
                """
            )
            return cur.fetchall()

    def delete_paypal_match_rule(self, payer_key):
        key = str(payer_key or "").strip()
        if key == "":
            return False
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("DELETE FROM paypal_match_rules WHERE payer_key = ?", (key,))
            deleted_count = int(cur.rowcount or 0)
            cur.execute(
                """
                INSERT INTO paypal_match_rule_deletions(payer_key, deleted_at)
                VALUES(?, ?)
                ON CONFLICT(payer_key) DO UPDATE SET deleted_at=excluded.deleted_at
                """,
                (key, datetime.now().isoformat(timespec="seconds")),
            )
            con.commit()
            return deleted_count > 0

    def make_paypal_alias_key(self, alias_text):
        text = str(alias_text or "").strip()
        if text == "":
            return ""
        normalized = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
        normalized = " ".join(normalized.split())
        if "@" in text and normalized:
            return "email:" + normalized
        return "alias:" + normalized

    def save_paypal_alias(self, alias_text, card_id):
        key = self.make_paypal_alias_key(alias_text)
        if key == "":
            return ""
        self.save_paypal_match_rule(key, card_id)
        return key

    def record_paypal_import(self, transaction, card_id, note=None):
        txn_key = str(transaction.get("transaction_key") or "")
        if txn_key == "" or not self._is_valid_card_id(card_id):
            return False
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO paypal_imports(
                    paypal_txn_key,
                    paypal_transaction_id,
                    transaction_time,
                    payer_name,
                    payer_email,
                    amount,
                    currency,
                    card_id,
                    note,
                    imported_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    txn_key,
                    str(transaction.get("transaction_id") or ""),
                    str(transaction.get("initiated_at") or ""),
                    str(transaction.get("payer_name") or ""),
                    str(transaction.get("payer_email") or ""),
                    float(transaction.get("amount") or 0.0),
                    str(transaction.get("currency") or ""),
                    str(card_id),
                    None if note is None else str(note),
                    timestamp,
                ),
            )
            con.commit()
        return True

    def import_paypal_payment(self, transaction, card_id, note=None, payer_keys=None):
        txn_key = str(transaction.get("transaction_key") or "")
        if txn_key == "" or txn_key in self.get_paypal_imported_keys():
            return False

        import_note = str(note).strip() if note is not None else ""
        if import_note == "":
            import_note = "PayPal-Zahlung"

        payment_ok = self.book_account_payment(
            card_id,
            float(transaction.get("amount") or 0.0),
            note=import_note,
            topup_type="PayPal",
        )
        if not payment_ok:
            return False

        if not self.record_paypal_import(transaction, card_id, note=import_note):
            return False

        for payer_key in list(payer_keys or []):
            self.save_paypal_match_rule(payer_key, card_id)
        return True

    def get_paypal_user_directory(self, limit=5000):
        rows = self.get_accounting_overview(limit=limit)
        result = []
        for row in rows:
            result.append(
                {
                    "card_id": str(row[0]),
                    "card_name": str(row[1] or "unbekannt"),
                    "pricing_tier": str(row[2]),
                    "current_balance": float(row[7]),
                    "available_credits": row[9],
                    "last_activity": str(row[10] or ""),
                }
            )
        return result

    def write_credit_value_safely(self, expected_uid_hex, credit):
        self.is_checking = False
        try:
            time.sleep(0.25)
            return self.write_credit_value(expected_uid_hex, credit)
        finally:
            self.is_checking = True
            self.UpdateUi.emit()

    def log_mill_reset(self, response_text=""):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                "INSERT INTO mill_resets(reset_at, response_text) VALUES(?, ?)",
                (timestamp, str(response_text or "")),
            )
            con.commit()

    def get_latest_mill_reset(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                "SELECT reset_at, response_text FROM mill_resets ORDER BY id DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row is None:
                return None
            return row

    def get_mill_plausibility(self, card_id=None, limit=500):
        latest_reset = self.get_latest_mill_reset()
        if latest_reset is None:
            return []

        reset_at, reset_response = latest_reset
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT batch_id FROM mill_consumption ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            latest_batch_id = row[0] if row is not None else None

            mill_rows = {}
            if latest_batch_id is not None:
                query = (
                    """
                    SELECT
                        m.card_id,
                        c.card_name,
                        m.net_consumption,
                        m.latest_credit,
                        m.credits_debited,
                        m.refunds_given,
                        m.imported_at,
                        m.batch_id
                    FROM mill_consumption m
                    LEFT JOIN cards c ON c.card_id = m.card_id
                    WHERE m.batch_id = ?
                    """
                )
                params = [latest_batch_id]
                if card_id is not None and str(card_id) not in ("", unknown_txt, "0"):
                    query += " AND m.card_id = ?"
                    params.append(str(card_id))
                cur.execute(query, tuple(params))
                for mill_row in cur.fetchall():
                    mill_rows[str(mill_row[0])] = mill_row

            mill_history_by_card = {}
            query = (
                """
                SELECT
                    m.card_id,
                    m.imported_at,
                    m.net_consumption,
                    m.latest_credit,
                    m.batch_id
                FROM mill_consumption m
                WHERE m.imported_at >= ?
                """
            )
            params = [reset_at]
            if card_id is not None and str(card_id) not in ("", unknown_txt, "0"):
                query += " AND m.card_id = ?"
                params.append(str(card_id))
            query += " ORDER BY m.card_id ASC, m.imported_at ASC, m.id ASC"
            cur.execute(query, tuple(params))
            for hist_row in cur.fetchall():
                mill_history_by_card.setdefault(str(hist_row[0]), []).append(hist_row)

            query = (
                """
                SELECT
                    t.card_id,
                    c.card_name,
                    t.amount,
                    t.credit_delta,
                    t.credit_after,
                    t.topup_type,
                    t.created_at
                FROM topups t
                LEFT JOIN cards c ON c.card_id = t.card_id
                WHERE t.created_at >= ?
                """
            )
            params = [reset_at]
            if card_id is not None and str(card_id) not in ("", unknown_txt, "0"):
                query += " AND t.card_id = ?"
                params.append(str(card_id))
            query += " ORDER BY t.created_at ASC, t.id ASC"
            cur.execute(query, tuple(params))
            topup_rows = cur.fetchall()

        topups_by_card = {}
        for topup_row in topup_rows:
            topups_by_card.setdefault(str(topup_row[0]), []).append(topup_row)

        all_card_ids = set(mill_rows.keys()) | set(topups_by_card.keys()) | set(mill_history_by_card.keys())
        results = []
        for current_card_id in all_card_ids:
            current_topups = topups_by_card.get(current_card_id, [])
            credit_topups = [
                topup for topup in current_topups
                if topup[3] is not None and int(topup[3]) != 0
            ]
            current_mill = mill_rows.get(current_card_id)
            current_history = mill_history_by_card.get(current_card_id, [])
            card_name = None
            if current_mill is not None and current_mill[1] not in (None, ""):
                card_name = current_mill[1]
            elif current_topups and current_topups[0][1] not in (None, ""):
                card_name = current_topups[0][1]
            else:
                card_name = self.get_card_name(current_card_id) or "unbekannt"

            topup_count = len(credit_topups)
            total_credit_delta = 0
            has_unknown_delta = False
            first_topup_at = "-"
            last_topup_at = "-"
            expected_credit = None
            diff_credit = None
            plausibility = "Offen"
            note = ""

            if topup_count > 0:
                first_topup_at = str(credit_topups[0][6])
                last_topup_at = str(credit_topups[-1][6])
                for topup in credit_topups:
                    total_credit_delta += int(topup[3])

            for topup in current_topups:
                if topup[3] is None:
                    has_unknown_delta = True

            mill_net_consumption = 0
            mill_latest_credit = None
            mill_imported_at = "-"
            mill_batch_id = "-"
            if current_mill is not None:
                mill_net_consumption = int(current_mill[2])
                mill_latest_credit = None if current_mill[3] is None else int(current_mill[3])
                mill_imported_at = str(current_mill[6])
                mill_batch_id = str(current_mill[7])

            if topup_count == 0 and current_mill is None:
                continue

            baseline_credit = None
            if topup_count > 0 and not has_unknown_delta:
                baseline_credit = int(credit_topups[0][4]) - int(credit_topups[0][3])

            # Topups after last import are expected asynchronous lag and should not
            # be interpreted as anomaly when comparing with mill_latest_credit.
            topup_lag_delta = 0
            if mill_imported_at != "-":
                for topup in credit_topups:
                    if str(topup[6]) > mill_imported_at:
                        topup_lag_delta += int(topup[3])

            expected_at_import = None
            if baseline_credit is not None and current_mill is not None:
                credited_until_import = total_credit_delta - topup_lag_delta
                expected_at_import = baseline_credit + credited_until_import - mill_net_consumption

            recoverable_now = None
            if mill_latest_credit is not None:
                recoverable_now = int(mill_latest_credit) + int(topup_lag_delta)
            elif baseline_credit is not None and current_mill is not None:
                recoverable_now = int(baseline_credit + total_credit_delta - mill_net_consumption)

            expected_credit = recoverable_now
            if expected_at_import is not None and mill_latest_credit is not None:
                diff_credit = int(expected_at_import - mill_latest_credit)

            # Long-term irregularity detection over consecutive imports.
            residuals = []
            if len(current_history) >= 2:
                for idx in range(1, len(current_history)):
                    prev_entry = current_history[idx - 1]
                    curr_entry = current_history[idx]
                    prev_import = str(prev_entry[1])
                    curr_import = str(curr_entry[1])
                    prev_net = int(prev_entry[2])
                    curr_net = int(curr_entry[2])
                    prev_latest = prev_entry[3]
                    curr_latest = curr_entry[3]
                    if prev_latest is None or curr_latest is None:
                        continue

                    topup_delta_window = 0
                    unknown_window_delta = False
                    for topup in credit_topups:
                        topup_ts = str(topup[6])
                        if topup_ts <= prev_import or topup_ts > curr_import:
                            continue
                        topup_delta_window += int(topup[3])

                    if unknown_window_delta:
                        continue

                    expected_delta = int(topup_delta_window - (curr_net - prev_net))
                    observed_delta = int(curr_latest) - int(prev_latest)
                    residuals.append(expected_delta - observed_delta)

            abs_residuals = [abs(v) for v in residuals]
            intervals_checked = len(abs_residuals)
            large_residual_count = sum(1 for v in abs_residuals if v >= 2)
            mean_abs_residual = (sum(abs_residuals) / intervals_checked) if intervals_checked > 0 else 0.0
            persistent_drift = intervals_checked >= 3 and large_residual_count >= 2 and mean_abs_residual >= 1.5

            if topup_count == 0:
                plausibility = "Offen"
                note = "Keine Aufladung seit letztem Mill-Reset"
            elif has_unknown_delta:
                plausibility = "Offen"
                note = "Historische Aufladung ohne gespeicherte Credit-Differenz"
            elif current_mill is None:
                plausibility = "Offen"
                note = "Keine Mill-Logs im letzten Import für diese Karte"
            elif mill_latest_credit is None:
                plausibility = "Offen"
                note = "MillControl liefert keinen letzten Creditstand"
            elif persistent_drift:
                plausibility = "Abweichung"
                note = (
                    "Langzeit-Drift über "
                    + str(intervals_checked)
                    + " Intervalle (mittlere Abweichung "
                    + str(round(mean_abs_residual, 2))
                    + " Credits)"
                )
            elif topup_lag_delta != 0:
                plausibility = "Offen"
                note = "Asynchron normal: +" + str(topup_lag_delta) + " Credits seit letztem Mill-Import"
            elif diff_credit is None:
                plausibility = "Offen"
                note = "Noch nicht genug Daten für belastbaren Vergleich"
            elif abs(diff_credit) <= 1:
                plausibility = "Plausibel"
                note = "Synchron am letzten Importzeitpunkt"
            else:
                plausibility = "Offen"
                note = "Einzelabweichung am Snapshot (asynchron häufig normal)"

            if recoverable_now is not None:
                note += " | Rekonstruktion: " + str(int(recoverable_now)) + " Credits"

            results.append(
                (
                    current_card_id,
                    str(card_name),
                    str(reset_at),
                    topup_count,
                    total_credit_delta,
                    None if expected_credit is None else int(expected_credit),
                    mill_net_consumption,
                    mill_latest_credit,
                    None if diff_credit is None else int(diff_credit),
                    plausibility,
                    note,
                    first_topup_at,
                    last_topup_at,
                    mill_imported_at,
                    mill_batch_id,
                    str(reset_response or ""),
                )
            )

        results.sort(key=lambda item: (item[9] != "Abweichung", item[1].lower(), item[0]))
        return results[: int(limit)]

    def get_topups(self, card_id=None, limit=200, include_id=False):
        select_prefix = "SELECT t.id, " if include_id else "SELECT "
        query = (
            """
            """
            + select_prefix
            + """
            t.card_id, c.card_name, t.amount, t.credit_after, t.topup_type, t.note, t.created_at
            FROM topups t
            LEFT JOIN cards c ON c.card_id = t.card_id
            """
        )
        params = []

        if card_id is not None and str(card_id) not in ("", unknown_txt, "0"):
            query += " WHERE t.card_id = ?"
            params.append(str(card_id))

        query += " ORDER BY t.id DESC LIMIT ?"
        params.append(int(limit))

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(query, tuple(params))
            return cur.fetchall()

    def _get_mill_batches_ascending(self):
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT batch_id, MIN(imported_at) AS imported_at
                FROM mill_consumption
                GROUP BY batch_id
                ORDER BY imported_at ASC, batch_id ASC
                """
            )
            return [(str(row[0]), str(row[1])) for row in cur.fetchall()]

    def _get_mill_batch_reference_for_period(self, start_at=None, end_at=None):
        batches = self._get_mill_batches_ascending()
        if len(batches) == 0:
            return None, None

        end_ref = None
        if end_at is None:
            end_ref = batches[-1]
        else:
            for batch_id, imported_at in batches:
                if imported_at <= str(end_at):
                    end_ref = (batch_id, imported_at)
                else:
                    break

        if end_ref is None:
            return None, None

        start_ref = None
        if start_at is not None:
            for batch_id, imported_at in batches:
                if imported_at < str(start_at):
                    start_ref = (batch_id, imported_at)
                else:
                    break
            if start_ref is None:
                for batch_id, imported_at in batches:
                    if imported_at >= str(start_at):
                        start_ref = (batch_id, imported_at)
                        break

        return start_ref, end_ref

    def get_mill_delta_by_batches(self, start_batch_id=None, end_batch_id=None, limit=500):
        if end_batch_id is None:
            return []

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT
                    m.batch_id,
                    m.card_id,
                    c.card_name,
                    m.credits_debited,
                    m.refunds_given,
                    m.net_consumption,
                    m.latest_credit,
                    m.imported_at
                FROM mill_consumption m
                LEFT JOIN cards c ON c.card_id = m.card_id
                WHERE m.batch_id = ?
                """,
                (str(end_batch_id),),
            )
            end_rows = cur.fetchall()

            start_rows = []
            if start_batch_id is not None:
                cur.execute(
                    """
                    SELECT
                        m.batch_id,
                        m.card_id,
                        c.card_name,
                        m.credits_debited,
                        m.refunds_given,
                        m.net_consumption,
                        m.latest_credit,
                        m.imported_at
                    FROM mill_consumption m
                    LEFT JOIN cards c ON c.card_id = m.card_id
                    WHERE m.batch_id = ?
                    """,
                    (str(start_batch_id),),
                )
                start_rows = cur.fetchall()

        end_map = {str(row[1]): row for row in end_rows}
        start_map = {str(row[1]): row for row in start_rows}
        all_card_ids = set(end_map.keys()) | set(start_map.keys())
        results = []

        for card_id in all_card_ids:
            end_row = end_map.get(card_id)
            start_row = start_map.get(card_id)
            if end_row is None:
                continue

            card_name = str(end_row[2] or "")
            if card_name == "" and start_row is not None:
                card_name = str(start_row[2] or "")
            if card_name == "":
                card_name = str(self.get_card_name(card_id) or "unbekannt")

            start_debited = int(start_row[3] or 0) if start_row is not None else 0
            start_refunds = int(start_row[4] or 0) if start_row is not None else 0
            start_net = int(start_row[5] or 0) if start_row is not None else 0

            debit_delta = int(end_row[3] or 0) - start_debited
            refund_delta = int(end_row[4] or 0) - start_refunds
            net_delta = int(end_row[5] or 0) - start_net

            results.append(
                (
                    str(card_id),
                    str(card_name),
                    None if end_row[6] is None else int(end_row[6]),
                    int(debit_delta),
                    int(refund_delta),
                    int(net_delta),
                    str(end_row[7] or ""),
                    str(end_row[0] or ""),
                    "" if start_row is None else str(start_row[7] or ""),
                    "" if start_row is None else str(start_row[0] or ""),
                )
            )

        results.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return results[: int(limit)]

    def get_mill_delta_for_period(self, start_at=None, end_at=None, limit=500):
        start_ref, end_ref = self._get_mill_batch_reference_for_period(start_at=start_at, end_at=end_at)
        if end_ref is None:
            return []
        return self.get_mill_delta_by_batches(
            start_batch_id=None if start_ref is None else start_ref[0],
            end_batch_id=end_ref[0],
            limit=limit,
        )

    def correct_topup_billing_mode(self, topup_id, new_mode):
        normalized_mode = str(new_mode or "").strip()
        if normalized_mode not in ("Vorkasse", "Kredit"):
            raise ValueError("Ungültige Abrechnungsart")

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT id, card_id, amount, credit_delta, credit_after, topup_type, note, created_at
                FROM topups
                WHERE id = ?
                """,
                (int(topup_id),),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError("Aufladung nicht gefunden")

            previous_mode = str(row[5] or "Normal")
            if previous_mode not in ("Vorkasse", "Kredit", "Service"):
                raise ValueError("Nur Vorkasse-, Kredit- und Service-Aufladungen sind änderbar")

            amount = abs(float(row[2] or 0.0))
            account_delta = amount if normalized_mode == "Vorkasse" else -amount
            update_amount = amount

            if previous_mode == "Service":
                credit_delta = None if row[3] is None else int(row[3])
                if credit_delta is None or credit_delta <= 0:
                    raise ValueError("Diese Service-Buchung kann nicht sinnvoll in Geld umgerechnet werden")
                price_per_credit = float(self.get_price_for_card(row[1]))
                if price_per_credit <= 0:
                    raise ValueError("Für diese Karte ist kein gültiger Tarif hinterlegt")
                update_amount = round(float(credit_delta) * price_per_credit, 2)
                account_delta = update_amount if normalized_mode == "Vorkasse" else -update_amount

            cur.execute(
                """
                UPDATE topups
                SET amount = ?, topup_type = ?, account_delta = ?
                WHERE id = ?
                """,
                (float(update_amount), normalized_mode, float(account_delta), int(topup_id)),
            )
            con.commit()

        return {
            "id": int(row[0]),
            "card_id": str(row[1]),
            "card_name": str(self.get_card_name(row[1]) or "unbekannt"),
            "amount": float(update_amount),
            "credit_after": None if row[4] is None else int(row[4]),
            "old_mode": previous_mode,
            "new_mode": normalized_mode,
            "note": "" if row[6] is None else str(row[6]),
            "created_at": str(row[7] or ""),
        }

    def get_user_credit_overview(self, limit=500):
        query = (
            """
            SELECT
                c.card_id,
                c.card_name,
                t.credit_after,
                t.created_at,
                c.pricing_tier
            FROM cards c
            LEFT JOIN topups t ON t.id = (
                SELECT t2.id
                FROM topups t2
                WHERE t2.card_id = c.card_id
                ORDER BY t2.id DESC
                LIMIT 1
            )
            ORDER BY c.card_name COLLATE NOCASE ASC, c.card_id ASC
            LIMIT ?
            """
        )

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(query, (int(limit),))
            return cur.fetchall()

    def get_accounting_overview(self, limit=500):
        with self._db_connection() as con:
            cur = con.cursor()

            cur.execute(
                """
                SELECT card_id, card_name, pricing_tier, account_start_balance, created_at
                FROM cards
                """
            )
            card_rows = {
                str(row[0]): {
                    "card_name": str(row[1] or "unbekannt"),
                    "pricing_tier": self.normalize_pricing_tier(row[2]),
                    "account_start_balance": float(row[3] or 0.0),
                    "created_at": str(row[4] or ""),
                }
                for row in cur.fetchall()
            }

            cur.execute(
                """
                SELECT
                    card_id,
                    SUM(COALESCE(account_delta, CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                        WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                        ELSE amount
                    END)) AS prepaid_sum,
                    SUM(CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN ABS(amount)
                        ELSE 0
                    END) AS credit_topup_eur,
                    MAX(created_at) AS last_topup_at
                FROM topups
                GROUP BY card_id
                """
            )
            topup_rows = {
                str(row[0]): {
                    "prepaid_sum": float(row[1] or 0.0),
                    "credit_topup_eur": float(row[2] or 0.0),
                    "last_topup_at": str(row[3] or ""),
                }
                for row in cur.fetchall()
            }

            cur.execute(
                """
                SELECT
                    card_id,
                    credit_delta,
                    credit_after,
                    created_at
                FROM topups
                ORDER BY card_id ASC, created_at ASC, id ASC
                """
            )
            topup_credit_history = {}
            for row in cur.fetchall():
                topup_credit_history.setdefault(str(row[0]), []).append(
                    (
                        None if row[1] is None else int(row[1]),
                        None if row[2] is None else int(row[2]),
                        str(row[3] or ""),
                    )
                )

            cur.execute("SELECT batch_id FROM mill_consumption ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            latest_batch_id = str(row[0]) if row is not None and row[0] is not None else None

            mill_rows = {}
            if latest_batch_id is not None:
                cur.execute(
                    """
                    SELECT
                        card_id,
                        net_consumption,
                        latest_credit,
                        imported_at
                    FROM mill_consumption
                    WHERE batch_id = ?
                    """,
                    (latest_batch_id,),
                )
                mill_rows = {
                    str(row[0]): {
                        "consumed_credits": int(row[1] or 0),
                        "latest_credit": None if row[2] is None else int(row[2]),
                        "last_import_at": str(row[3] or ""),
                    }
                    for row in cur.fetchall()
                }

        all_card_ids = set(card_rows.keys()) | set(topup_rows.keys()) | set(mill_rows.keys()) | set(topup_credit_history.keys())
        results = []
        for card_id in all_card_ids:
            card_info = card_rows.get(card_id, {})
            topup_info = topup_rows.get(card_id, {})
            mill_info = mill_rows.get(card_id, {})
            credit_history = topup_credit_history.get(card_id, [])

            card_name = str(card_info.get("card_name") or self.get_card_name(card_id) or "unbekannt")
            pricing_tier = self.normalize_pricing_tier(card_info.get("pricing_tier"))
            account_start_balance = float(card_info.get("account_start_balance", 0.0) or 0.0)
            prepaid_sum = float(topup_info.get("prepaid_sum", 0.0) or 0.0)
            credit_topup_eur = float(topup_info.get("credit_topup_eur", 0.0) or 0.0)
            consumed_credits = int(mill_info.get("consumed_credits", 0) or 0)
            price_per_credit = float(self.credit_setting_2) if pricing_tier == PRICE_TIER_2 else float(self.credit_setting)
            consumed_eur = float(consumed_credits) * price_per_credit
            chargeable_consumed_eur = self._consumption_charge_after_credit_topups(consumed_eur, credit_topup_eur)
            current_balance = account_start_balance + prepaid_sum - chargeable_consumed_eur
            available_credits = None

            if str(self.ActiveCardId) == str(card_id) and int(self.ActiveCardCredit_1) >= 0:
                available_credits = int(self.ActiveCardCredit_1)
            elif mill_info.get("latest_credit") is not None:
                lag_delta = 0
                last_import_at = str(mill_info.get("last_import_at") or "")
                for credit_delta, _credit_after, created_at in credit_history:
                    if credit_delta is None or int(credit_delta) == 0:
                        continue
                    if created_at > last_import_at:
                        lag_delta += int(credit_delta)
                available_credits = int(mill_info.get("latest_credit") or 0) + lag_delta
            else:
                for credit_delta, credit_after, _created_at in reversed(credit_history):
                    if credit_after is None:
                        continue
                    if credit_delta is None or int(credit_delta) == 0:
                        continue
                    available_credits = int(credit_after)
                    break

            last_activity = max(
                str(card_info.get("created_at") or ""),
                str(topup_info.get("last_topup_at") or ""),
                str(mill_info.get("last_import_at") or ""),
            )

            results.append(
                (
                    str(card_id),
                    card_name,
                    pricing_tier,
                    round(account_start_balance, 2),
                    round(prepaid_sum, 2),
                    int(consumed_credits),
                    round(chargeable_consumed_eur, 2),
                    round(current_balance, 2),
                    round(price_per_credit, 2),
                    "-" if available_credits is None else int(available_credits),
                    last_activity,
                )
            )

        results.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return results[: int(limit)]

    def get_accounting_overview_for_period(self, start_at=None, end_at=None, limit=500):
        start_text = str(start_at or "")
        end_text = str(end_at or "")
        mill_rows = self.get_mill_delta_for_period(start_at=start_text, end_at=end_text, limit=5000)
        mill_by_card = {
            str(row[0]): {
                "consumed_credits": int(row[5] or 0),
                "last_import_at": str(row[6] or ""),
            }
            for row in mill_rows
        }

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT card_id, card_name, pricing_tier
                FROM cards
                """
            )
            card_rows = {
                str(row[0]): {
                    "card_name": str(row[1] or "unbekannt"),
                    "pricing_tier": self.normalize_pricing_tier(row[2]),
                }
                for row in cur.fetchall()
            }

            cur.execute(
                """
                SELECT
                    card_id,
                    SUM(COALESCE(account_delta, CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                        WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                        ELSE amount
                    END)) AS prepaid_sum,
                    SUM(CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN ABS(amount)
                        ELSE 0
                    END) AS credit_topup_eur,
                    MAX(created_at) AS last_topup_at
                FROM topups
                WHERE created_at >= ? AND created_at <= ?
                GROUP BY card_id
                """,
                (start_text, end_text),
            )
            topup_rows = {
                str(row[0]): {
                    "prepaid_sum": float(row[1] or 0.0),
                    "credit_topup_eur": float(row[2] or 0.0),
                    "last_topup_at": str(row[3] or ""),
                }
                for row in cur.fetchall()
            }

        active_card_ids = set(topup_rows.keys()) | set(mill_by_card.keys())
        results = []
        for card_id in active_card_ids:
            card_info = card_rows.get(card_id, {})
            topup_info = topup_rows.get(card_id, {})
            mill_info = mill_by_card.get(card_id, {})
            pricing_tier = self.normalize_pricing_tier(card_info.get("pricing_tier"))
            price_per_credit = float(self.credit_setting_2) if pricing_tier == PRICE_TIER_2 else float(self.credit_setting)
            booked_eur = round(float(topup_info.get("prepaid_sum", 0.0) or 0.0), 2)
            credit_topup_eur = float(topup_info.get("credit_topup_eur", 0.0) or 0.0)
            consumed_credits = int(mill_info.get("consumed_credits", 0) or 0)
            consumed_eur = round(float(consumed_credits) * price_per_credit, 2)
            chargeable_consumed_eur = self._consumption_charge_after_credit_topups(consumed_eur, credit_topup_eur)
            period_balance = round(booked_eur - chargeable_consumed_eur, 2)
            last_activity = max(
                str(topup_info.get("last_topup_at") or ""),
                str(mill_info.get("last_import_at") or ""),
            )
            results.append(
                (
                    str(card_id),
                    str(card_info.get("card_name") or self.get_card_name(card_id) or "unbekannt"),
                    pricing_tier,
                    booked_eur,
                    consumed_credits,
                    round(chargeable_consumed_eur, 2),
                    period_balance,
                    round(price_per_credit, 2),
                    last_activity,
                )
            )

        results.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return results[: int(limit)]

    def get_accounting_overview_as_of(self, end_at=None, limit=500):
        end_text = str(end_at or datetime.now().isoformat(timespec="seconds"))
        mill_rows = self.get_mill_delta_for_period(start_at=None, end_at=end_text, limit=5000)
        mill_by_card = {
            str(row[0]): {
                "consumed_credits": int(row[5] or 0),
                "latest_credit": None if row[2] is None else int(row[2]),
                "last_import_at": str(row[6] or ""),
            }
            for row in mill_rows
        }

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT card_id, card_name, pricing_tier, account_start_balance, created_at FROM cards")
            card_rows = {
                str(row[0]): {
                    "card_name": str(row[1] or "unbekannt"),
                    "pricing_tier": self.normalize_pricing_tier(row[2]),
                    "account_start_balance": float(row[3] or 0.0),
                    "created_at": str(row[4] or ""),
                }
                for row in cur.fetchall()
            }

            cur.execute(
                """
                SELECT
                    card_id,
                    SUM(COALESCE(account_delta, CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                        WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                        ELSE amount
                    END)) AS booking_sum,
                    SUM(CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN ABS(amount)
                        ELSE 0
                    END) AS credit_topup_eur,
                    MAX(created_at) AS last_topup_at
                FROM topups
                WHERE created_at <= ?
                GROUP BY card_id
                """,
                (end_text,),
            )
            topup_rows = {
                str(row[0]): {
                    "booking_sum": float(row[1] or 0.0),
                    "credit_topup_eur": float(row[2] or 0.0),
                    "last_topup_at": str(row[3] or ""),
                }
                for row in cur.fetchall()
            }

        all_card_ids = set(card_rows.keys()) | set(topup_rows.keys()) | set(mill_by_card.keys())
        results = []
        for card_id in all_card_ids:
            card_info = card_rows.get(card_id, {})
            topup_info = topup_rows.get(card_id, {})
            mill_info = mill_by_card.get(card_id, {})
            pricing_tier = self.normalize_pricing_tier(card_info.get("pricing_tier"))
            price_per_credit = float(self.credit_setting_2) if pricing_tier == PRICE_TIER_2 else float(self.credit_setting)
            consumed_credits = int(mill_info.get("consumed_credits", 0) or 0)
            consumed_eur = round(float(consumed_credits) * price_per_credit, 2)
            chargeable_consumed_eur = self._consumption_charge_after_credit_topups(
                consumed_eur,
                float(topup_info.get("credit_topup_eur", 0.0) or 0.0),
            )
            start_balance = float(card_info.get("account_start_balance", 0.0) or 0.0)
            booking_sum = float(topup_info.get("booking_sum", 0.0) or 0.0)
            balance = round(start_balance + booking_sum - chargeable_consumed_eur, 2)
            last_activity = max(
                str(card_info.get("created_at") or ""),
                str(topup_info.get("last_topup_at") or ""),
                str(mill_info.get("last_import_at") or ""),
            )
            results.append(
                (
                    str(card_id),
                    str(card_info.get("card_name") or self.get_card_name(card_id) or "unbekannt"),
                    pricing_tier,
                    round(start_balance, 2),
                    round(booking_sum, 2),
                    int(consumed_credits),
                    round(chargeable_consumed_eur, 2),
                    balance,
                    round(price_per_credit, 2),
                    "-" if mill_info.get("latest_credit") is None else int(mill_info.get("latest_credit") or 0),
                    last_activity,
                )
            )

        results.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return results[: int(limit)]

    def get_monthly_accounting_overview(self, start_at=None, end_at=None, limit=500):
        start_text = str(start_at or "")
        end_text = str(end_at or "")
        period_rows = self.get_accounting_overview_for_period(start_at=start_text, end_at=end_text, limit=5000)
        as_of_rows = {
            str(row[0]): row
            for row in self.get_accounting_overview_as_of(end_at=end_text, limit=5000)
        }

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT
                    card_id,
                    SUM(CASE
                        WHEN COALESCE(account_delta, CASE
                            WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                            WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                            ELSE amount
                        END) > 0
                        THEN COALESCE(account_delta, CASE
                            WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                            WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                            ELSE amount
                        END)
                        ELSE 0
                    END) AS positive_bookings,
                    SUM(CASE
                        WHEN COALESCE(account_delta, CASE
                            WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                            WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                            ELSE amount
                        END) < 0
                        THEN ABS(COALESCE(account_delta, CASE
                            WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                            WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                            ELSE amount
                        END))
                        ELSE 0
                    END) AS negative_bookings,
                    SUM(CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN ABS(amount)
                        ELSE 0
                    END) AS credit_topup_eur
                FROM topups
                WHERE created_at >= ? AND created_at <= ?
                GROUP BY card_id
                """,
                (start_text, end_text),
            )
            booking_rows = {
                str(row[0]): {
                    "positive": float(row[1] or 0.0),
                    "negative": float(row[2] or 0.0),
                    "credit_topup_eur": float(row[3] or 0.0),
                }
                for row in cur.fetchall()
            }

        period_by_card = {str(row[0]): row for row in period_rows}
        all_card_ids = set(as_of_rows.keys()) | set(period_by_card.keys()) | set(booking_rows.keys())

        results = []
        for card_id in all_card_ids:
            period_row = period_by_card.get(card_id)
            as_of_row = as_of_rows.get(card_id)
            if period_row is None and as_of_row is None:
                continue

            base_row = period_row or as_of_row
            booking_info = booking_rows.get(card_id, {})
            kontostand = float(as_of_row[7]) if as_of_row is not None else float(period_row[6])
            remaining_credits = "-" if as_of_row is None else as_of_row[9]
            aufladungen = round(float(booking_info.get("positive", 0.0) or 0.0), 2)
            consumed_credits = int(period_row[4] if period_row is not None else 0)
            abbuchungen = round(
                float(period_row[5] if period_row is not None else 0.0)
                + float(booking_info.get("negative", 0.0) or 0.0),
                2,
            )
            price_per_credit = float(period_row[7] if period_row is not None else as_of_row[8])
            last_activity = str(period_row[8] if period_row is not None else as_of_row[10])
            results.append(
                (
                    card_id,
                    str(base_row[1]),
                    str(base_row[2]),
                    abbuchungen,
                    aufladungen,
                    consumed_credits,
                    remaining_credits,
                    round(kontostand, 2),
                    round(price_per_credit, 2),
                    last_activity,
                )
            )

        results.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return results[: int(limit)]

    def get_monthly_accounting_overview_for_month(self, sync_root=None, year=None, month=None, closing_time=None, limit=5000):
        period = self.get_monthly_period(sync_root, year, month, closing_time=closing_time)
        rows = self.get_monthly_accounting_overview(
            period["period_start"],
            period["period_end_effective"],
            limit=limit,
        )
        return period, rows

    @staticmethod
    def _invoice_headers():
        return [
            "karten_id", "name", "tarif", "abbuchungen_eur", "aufladungen_eur",
            "verbrauch_credits", "verbrauch_credits_eur", "verbleibende_credits",
            "verbleibende_credits_eur", "kontostand_eur", "preis_pro_kaffee_eur",
            "letzte_aktivitaet",
        ]

    @staticmethod
    def _invoice_table_rows(rows):
        table = []
        total_debits = sum(float(row[3]) for row in rows)
        total_topups = sum(float(row[4]) for row in rows)
        total_credits = sum(int(row[5]) for row in rows)
        total_credits_eur = sum(float(row[5]) * float(row[8]) for row in rows)
        total_remaining = sum(int(row[6]) for row in rows if str(row[6]) != "-")
        total_remaining_eur = sum(float(row[6]) * float(row[8]) for row in rows if str(row[6]) != "-")
        total_balance = sum(float(row[7]) for row in rows)
        table.append([
            "SUMME", str(len(rows)) + " Nutzer", "", round(total_debits, 2), round(total_topups, 2),
            int(total_credits), round(total_credits_eur, 2), int(total_remaining),
            round(total_remaining_eur, 2), round(total_balance, 2), "", "",
        ])
        for row in rows:
            table.append([
                row[0],
                row[1],
                row[2],
                round(float(row[3]), 2),
                round(float(row[4]), 2),
                int(row[5]),
                round(float(row[5]) * float(row[8]), 2),
                row[6],
                "" if str(row[6]) == "-" else round(float(row[6]) * float(row[8]), 2),
                round(float(row[7]), 2),
                round(float(row[8]), 2),
                row[9],
            ])
        return table

    @staticmethod
    def _unique_path(path, overwrite=False):
        if overwrite or not os.path.exists(path):
            return path
        base, ext = os.path.splitext(path)
        idx = 2
        while True:
            candidate = base + "_v" + str(idx) + ext
            if not os.path.exists(candidate):
                return candidate
            idx += 1

    @staticmethod
    def _xlsx_col_name(index):
        name = ""
        index += 1
        while index:
            index, remainder = divmod(index - 1, 26)
            name = chr(65 + remainder) + name
        return name

    @staticmethod
    def _xlsx_cell_text(value):
        return xml_escape("" if value is None else str(value))

    @staticmethod
    def _excel_datetime_serial(value):
        if isinstance(value, datetime):
            dt = value
        else:
            text = str(value or "").strip()
            if text == "":
                return None
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except Exception:
                return None
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        excel_epoch = datetime(1899, 12, 30)
        delta = dt - excel_epoch
        return round(delta.days + ((delta.seconds + (delta.microseconds / 1000000.0)) / 86400.0), 10)

    def _write_invoice_xlsx(self, path, title, subtitle, headers, rows):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        table_rows = [[title], [subtitle], [], headers] + rows
        currency_columns = {
            idx for idx, header in enumerate(headers)
            if str(header or "").strip().lower().endswith("_eur")
        }
        date_columns = {
            idx for idx, header in enumerate(headers)
            if str(header or "").strip().lower() in ("letzte_aktivitaet", "datum", "zeitpunkt")
        }
        max_columns = max([len(headers)] + [len(row) for row in rows] + [1, 1])
        max_lengths = [0] * max_columns
        sheet_rows = []
        for row_idx, row in enumerate(table_rows, start=1):
            cells = []
            for col_idx, value in enumerate(row):
                ref = self._xlsx_col_name(col_idx) + str(row_idx)
                text_value = "" if value is None else str(value)
                if col_idx < len(max_lengths):
                    max_lengths[col_idx] = max(max_lengths[col_idx], len(text_value))
                style_id = "0"
                if row_idx == 1:
                    style_id = "1"
                elif row_idx == 2:
                    style_id = "2"
                elif row_idx == 4:
                    style_id = "3"
                elif row_idx > 4 and col_idx in currency_columns:
                    style_id = "4"
                elif row_idx > 4 and col_idx in date_columns:
                    style_id = "5"

                if row_idx > 4 and col_idx in date_columns:
                    serial = self._excel_datetime_serial(value)
                    if serial is not None:
                        cells.append('<c r="' + ref + '" s="' + style_id + '"><v>' + str(serial) + '</v></c>')
                    else:
                        cells.append('<c r="' + ref + '" s="0" t="inlineStr"><is><t>' + self._xlsx_cell_text(value) + '</t></is></c>')
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    cells.append('<c r="' + ref + '" s="' + style_id + '"><v>' + str(value) + '</v></c>')
                else:
                    cells.append('<c r="' + ref + '" s="' + style_id + '" t="inlineStr"><is><t>' + self._xlsx_cell_text(value) + '</t></is></c>')
            sheet_rows.append('<row r="' + str(row_idx) + '">' + "".join(cells) + '</row>')
        col_defs = []
        for idx, length in enumerate(max_lengths, start=1):
            width = min(40, max(10, length + 2))
            if idx == 1:
                width = max(width, 14)
            col_defs.append('<col min="' + str(idx) + '" max="' + str(idx) + '" width="' + str(width) + '" customWidth="1"/>')
        last_col = self._xlsx_col_name(max(0, len(headers) - 1))
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="4" topLeftCell="A5" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            '<cols>' + "".join(col_defs) + '</cols>'
            '<sheetData>' + "".join(sheet_rows) + '</sheetData>'
            '<autoFilter ref="A4:' + last_col + str(max(4, len(table_rows))) + '"/>'
            '</worksheet>'
        )
        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="2">'
            '<numFmt numFmtId="164" formatCode="DD.MM.YYYY HH:MM"/>'
            '<numFmt numFmtId="165" formatCode="#,##0.00 [$EUR-407]"/>'
            '</numFmts>'
            '<fonts count="3">'
            '<font><sz val="11"/><color rgb="FF111827"/><name val="Calibri"/><family val="2"/></font>'
            '<font><b/><sz val="16"/><color rgb="FF6B3A2A"/><name val="Calibri"/><family val="2"/></font>'
            '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font>'
            '</fonts>'
            '<fills count="3">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FF8B4513"/><bgColor indexed="64"/></patternFill></fill>'
            '</fills>'
            '<borders count="2">'
            '<border><left/><right/><top/><bottom/><diagonal/></border>'
            '<border><left style="thin"><color rgb="FFD1D5DB"/></left><right style="thin"><color rgb="FFD1D5DB"/></right><top style="thin"><color rgb="FFD1D5DB"/></top><bottom style="thin"><color rgb="FFD1D5DB"/></bottom><diagonal/></border>'
            '</borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="6">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>'
            '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            '</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>'
        )
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                '</Types>'
            ))
            zf.writestr("_rels/.rels", (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                '</Relationships>'
            ))
            zf.writestr("xl/workbook.xml", (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Monatsrechnung" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ))
            zf.writestr("xl/_rels/workbook.xml.rels", (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                '</Relationships>'
            ))
            zf.writestr("xl/styles.xml", styles_xml)
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    @staticmethod
    def _pdf_escape(value):
        return str(value).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _write_invoice_pdf(self, path, title, subtitle, headers, rows):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines = [title, subtitle, "", " | ".join(headers)]
        for row in rows:
            lines.append(" | ".join(str(value) for value in row))
        pages = []
        for start in range(0, len(lines), 38):
            commands = ["BT", "/F1 10 Tf", "40 800 Td", "14 TL"]
            for line in lines[start:start + 38]:
                commands.append("(" + self._pdf_escape(line[:150]) + ") Tj")
                commands.append("T*")
            commands.append("ET")
            pages.append("\n".join(commands).encode("latin-1", errors="replace"))
        objects = []
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(str(3 + idx * 2) + " 0 R" for idx in range(len(pages)))
        objects.append(("<< /Type /Pages /Kids [" + kids + "] /Count " + str(len(pages)) + " >>").encode("ascii"))
        for idx, stream in enumerate(pages):
            page_obj = 3 + idx * 2
            content_obj = page_obj + 1
            objects.append((
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> "
                "/Contents " + str(content_obj) + " 0 R >>"
            ).encode("ascii"))
            objects.append(b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream")
        content = bytearray(b"%PDF-1.4\n")
        offsets = [0]
        for idx, obj in enumerate(objects, start=1):
            offsets.append(len(content))
            content.extend(str(idx).encode("ascii") + b" 0 obj\n" + obj + b"\nendobj\n")
        xref_at = len(content)
        content.extend(("xref\n0 " + str(len(objects) + 1) + "\n").encode("ascii"))
        content.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            content.extend((str(offset).zfill(10) + " 00000 n \n").encode("ascii"))
        content.extend(("trailer << /Size " + str(len(objects) + 1) + " /Root 1 0 R >>\nstartxref\n" + str(xref_at) + "\n%%EOF\n").encode("ascii"))
        with open(path, "wb") as fp:
            fp.write(content)

    def export_monthly_invoice(self, sync_root=None, year=None, month=None, closing_time=None, overwrite=False):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        settings = self.ensure_monthly_accounting_settings(root)
        old_price_1 = self.credit_setting
        old_price_2 = self.credit_setting_2
        try:
            self.credit_setting = float(settings.get("price_tier_1", self.credit_setting) or self.credit_setting)
            self.credit_setting_2 = float(settings.get("price_tier_2", self.credit_setting_2) or self.credit_setting_2)
            period, rows = self.get_monthly_accounting_overview_for_month(root, year, month, closing_time=closing_time, limit=5000)
        finally:
            self.credit_setting = old_price_1
            self.credit_setting_2 = old_price_2
        month_key = str(period["month"])
        invoice_root = os.path.join(root, str(settings.get("invoice_folder") or "rechnungen"), month_key[:4])
        os.makedirs(invoice_root, exist_ok=True)
        base = os.path.join(invoice_root, month_key + "_Monatsrechnung")
        xlsx_path = self._unique_path(base + ".xlsx", overwrite=overwrite)
        pdf_path = self._unique_path(base + ".pdf", overwrite=overwrite)
        title = "Monatsrechnung " + month_key
        subtitle = "Zeitraum: " + str(period["period_start"]) + " bis " + str(period["period_end_effective"])
        headers = self._invoice_headers()
        table_rows = self._invoice_table_rows(rows)
        self._write_invoice_xlsx(xlsx_path, title, subtitle, headers, table_rows)
        self._write_invoice_pdf(pdf_path, title, subtitle, headers, table_rows)
        return {
            "period": period,
            "row_count": len(rows),
            "xlsx_path": xlsx_path,
            "pdf_path": pdf_path,
            "settings": settings,
        }

    def write_monthly_closing(self, sync_root=None, year=None, month=None, closed_at=None, invoice_result=None, sync_result=None, paypal_result=None):
        root = self._sync_root(sync_root)
        if root == "":
            raise ValueError("Kein Sync-Ordner konfiguriert")
        self._ensure_sync_dirs(root)
        now_text = str(closed_at or datetime.now().isoformat(timespec="seconds"))
        period = self.get_monthly_period(root, year, month, closing_time=now_text)
        payload = {
            "schema": 1,
            "month": period["month"],
            "closed_at": now_text,
            "period_start": period["period_start"],
            "period_end_effective": period["period_end_effective"],
            "app_version": APP_VERSION,
            "terminal_id": ensure_terminal_id(),
            "invoice_files": {
                "xlsx": "" if not isinstance(invoice_result, dict) else str(invoice_result.get("xlsx_path") or ""),
                "pdf": "" if not isinstance(invoice_result, dict) else str(invoice_result.get("pdf_path") or ""),
            },
            "sync": sync_result if isinstance(sync_result, dict) else {},
            "paypal": paypal_result if isinstance(paypal_result, dict) else {},
        }
        path = self._closing_path(root, year, month)
        self._atomic_write_json(path, payload)
        payload["path"] = path
        return payload

    def get_coffee_statistics(self, year=None, dallmayr_price=None, limit=500):
        stat_year = int(year or datetime.now().year)
        year_start = str(stat_year) + "-01-01T00:00:00"
        year_end = str(stat_year) + "-12-31T23:59:59"
        dallmayr = float(dallmayr_price if dallmayr_price is not None else terminal_config.get("dallmayr_espresso_price", 1.0))

        year_rows = self.get_accounting_overview_for_period(start_at=year_start, end_at=year_end, limit=5000)
        total_rows = self.get_accounting_overview_as_of(end_at=datetime.now().isoformat(timespec="seconds"), limit=5000)
        total_by_card = {str(row[0]): row for row in total_rows}
        year_by_card = {str(row[0]): row for row in year_rows}
        all_card_ids = set(total_by_card.keys()) | set(year_by_card.keys())

        active_year_count = sum(1 for row in year_rows if int(row[4] or 0) > 0)
        total_user_count = sum(1 for row in total_rows if int(row[5] or 0) > 0)
        total_year_crosses = sum(int(row[4] or 0) for row in year_rows)
        total_crosses = sum(int(row[5] or 0) for row in total_rows)
        year_surplus = round(sum(float(row[6] or 0.0) for row in year_rows), 2)
        total_surplus = round(sum(float(row[7] or 0.0) for row in total_rows), 2)
        credit_sum = round(sum(max(0.0, float(row[7] or 0.0)) for row in total_rows), 2)
        receivable_sum = round(sum(abs(min(0.0, float(row[7] or 0.0))) for row in total_rows), 2)

        year_ranking = sorted(
            [(str(row[0]), int(row[4] or 0)) for row in year_rows if int(row[4] or 0) > 0],
            key=lambda item: (-item[1], item[0]),
        )
        total_ranking = sorted(
            [(str(row[0]), int(row[5] or 0)) for row in total_rows if int(row[5] or 0) > 0],
            key=lambda item: (-item[1], item[0]),
        )
        year_ranks = {card_id: idx + 1 for idx, (card_id, _value) in enumerate(year_ranking)}
        total_ranks = {card_id: idx + 1 for idx, (card_id, _value) in enumerate(total_ranking)}

        rows = []
        total_saving = 0.0
        for card_id in all_card_ids:
            total_row = total_by_card.get(card_id)
            year_row = year_by_card.get(card_id)
            base_row = total_row or year_row
            price_per_credit = float(base_row[8] if total_row is not None else year_row[7])
            year_crosses = int(year_row[4] if year_row is not None else 0)
            all_crosses = int(total_row[5] if total_row is not None else 0)
            saving = round(float(all_crosses) * max(0.0, dallmayr - price_per_credit), 2)
            total_saving += saving
            balance = float(total_row[7]) if total_row is not None else 0.0
            rows.append(
                (
                    str(card_id),
                    str(base_row[1]),
                    int(year_crosses),
                    "-" if card_id not in year_ranks else int(year_ranks[card_id]),
                    int(active_year_count),
                    int(all_crosses),
                    "-" if card_id not in total_ranks else int(total_ranks[card_id]),
                    int(total_user_count),
                    round(max(0.0, balance), 2),
                    round(abs(min(0.0, balance)), 2),
                    saving,
                )
            )

        rows.sort(key=lambda row: (str(row[1]).lower(), str(row[0])))
        return {
            "year": stat_year,
            "dallmayr_price": round(dallmayr, 2),
            "rows": rows[: int(limit)],
            "summary": {
                "active_year_users": int(active_year_count),
                "total_users": int(total_user_count),
                "year_crosses": int(total_year_crosses),
                "total_crosses": int(total_crosses),
                "year_surplus": year_surplus,
                "total_surplus": total_surplus,
                "credit_sum": credit_sum,
                "receivable_sum": receivable_sum,
                "saving_vs_dallmayr": round(total_saving, 2),
            },
        }

    def get_card_pending_topup_balance(self, card_id):
        if not self._is_valid_card_id(card_id):
            return None

        card_id = str(card_id)
        settings = self.get_card_account_settings(card_id)
        pricing_tier = self.normalize_pricing_tier(settings.get("pricing_tier"))
        account_start_balance = float(settings.get("account_start_balance", 0.0) or 0.0)
        price_per_credit = float(self.credit_setting_2) if pricing_tier == PRICE_TIER_2 else float(self.credit_setting)

        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT
                    SUM(COALESCE(account_delta, CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN -ABS(amount)
                        WHEN COALESCE(topup_type, 'Normal') = 'Service' THEN 0
                        ELSE amount
                    END)) AS prepaid_sum,
                    SUM(CASE
                        WHEN COALESCE(topup_type, 'Normal') = 'Kredit' THEN ABS(amount)
                        ELSE 0
                    END) AS credit_topup_eur,
                    MAX(created_at) AS last_topup_at
                FROM topups
                WHERE card_id = ?
                """,
                (card_id,),
            )
            row = cur.fetchone()
            prepaid_sum = float(row[0] or 0.0) if row is not None else 0.0
            credit_topup_eur = float(row[1] or 0.0) if row is not None else 0.0
            last_topup_at = str(row[2] or "") if row is not None else ""

            cur.execute(
                """
                SELECT credit_delta, credit_after, created_at
                FROM topups
                WHERE card_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (card_id,),
            )
            credit_history = [
                (
                    None if hist_row[0] is None else int(hist_row[0]),
                    None if hist_row[1] is None else int(hist_row[1]),
                    str(hist_row[2] or ""),
                )
                for hist_row in cur.fetchall()
            ]

            cur.execute("SELECT batch_id FROM mill_consumption ORDER BY id DESC LIMIT 1")
            batch_row = cur.fetchone()
            latest_batch_id = str(batch_row[0]) if batch_row is not None and batch_row[0] is not None else None

            mill_info = {}
            if latest_batch_id is not None:
                cur.execute(
                    """
                    SELECT net_consumption, latest_credit, imported_at
                    FROM mill_consumption
                    WHERE batch_id = ? AND card_id = ?
                    """,
                    (latest_batch_id, card_id),
                )
                mill_row = cur.fetchone()
                if mill_row is not None:
                    mill_info = {
                        "consumed_credits": int(mill_row[0] or 0),
                        "latest_credit": None if mill_row[1] is None else int(mill_row[1]),
                        "last_import_at": str(mill_row[2] or ""),
                    }

        consumed_credits = int(mill_info.get("consumed_credits", 0) or 0)
        consumed_eur = float(consumed_credits) * price_per_credit
        chargeable_consumed_eur = self._consumption_charge_after_credit_topups(consumed_eur, credit_topup_eur)
        current_balance = round(account_start_balance + prepaid_sum - chargeable_consumed_eur, 2)

        available_credits = None
        if str(self.ActiveCardId) == card_id and int(self.ActiveCardCredit_1) >= 0:
            available_credits = int(self.ActiveCardCredit_1)
        elif mill_info.get("latest_credit") is not None:
            lag_delta = 0
            last_import_at = str(mill_info.get("last_import_at") or "")
            for credit_delta, _credit_after, created_at in credit_history:
                if credit_delta is None or int(credit_delta) == 0:
                    continue
                if created_at > last_import_at:
                    lag_delta += int(credit_delta)
            available_credits = int(mill_info.get("latest_credit") or 0) + lag_delta
        else:
            for credit_delta, credit_after, _created_at in reversed(credit_history):
                if credit_after is None:
                    continue
                if credit_delta is None or int(credit_delta) == 0:
                    continue
                available_credits = int(credit_after)
                break

        loaded_credit_value = 0.0 if available_credits is None else round(float(available_credits) * price_per_credit, 2)
        unloaded_prepaid_eur = round(max(0.0, current_balance - loaded_credit_value), 2)
        if unloaded_prepaid_eur < 0.01:
            unloaded_prepaid_eur = 0.0

        loadable_credits = int(unloaded_prepaid_eur / price_per_credit) if price_per_credit > 0 else 0
        remainder_eur = round(unloaded_prepaid_eur - (float(loadable_credits) * price_per_credit), 2) if price_per_credit > 0 else unloaded_prepaid_eur

        return {
            "card_id": card_id,
            "card_name": str(settings.get("card_name") or "unbekannt"),
            "pricing_tier": pricing_tier,
            "price_per_credit": round(price_per_credit, 2),
            "current_balance": current_balance,
            "available_credits": available_credits,
            "loaded_credit_value": loaded_credit_value,
            "unloaded_prepaid_eur": unloaded_prepaid_eur,
            "loadable_credits": int(loadable_credits),
            "remainder_eur": remainder_eur,
            "last_topup_at": last_topup_at,
        }

    def setValue(self):
        self.active_credit_setting = float(self.credit_setting)
        self.service = False
        if self._is_valid_card_id(self.ActiveCardId):
            self.set_card_pricing_tier(self.ActiveCardId, PRICE_TIER_1)
        self.output("Set value to " + str(self.credit_setting) + " pro Kaffee")

    def setValue2(self):
        self.active_credit_setting = float(self.credit_setting_2)
        self.service = False
        if self._is_valid_card_id(self.ActiveCardId):
            self.set_card_pricing_tier(self.ActiveCardId, PRICE_TIER_2)
        self.output("Set value to " + str(self.credit_setting_2) + " pro Kaffee")

    def setValueService(self):
        self.service = True
        self.output("Set value to service")

    def setPage(self):
        self.output("Set active page to 5")
        self.page_setting = 5

    def connect_to_hardware(self):
        with self._serial_lock:
            if self.shutdown_requested:
                return False
            ports = serial.tools.list_ports.comports()
            self.hardware_connected = False
            self.SerialConnection = None
            preferred_port = "COM8"

            if len(ports) == 0:
                self.output("No serial ports found")
                return False

            # Try the known reader port first to reduce scan time.
            hint = str(self.last_serial_port).upper()

            def port_prio(p):
                dev = str(p.device).upper()
                if hint and dev == hint:
                    return 0
                if dev == preferred_port:
                    return 1
                return 2

            ordered_ports = sorted(ports, key=port_prio)

            for port in ordered_ports:
                if self.shutdown_requested:
                    break
                self.output("Connect to: " + port.device)

                try:
                    candidate = serial.Serial(
                        port.device,
                        timeout=0.12,
                        write_timeout=0.12,
                        baudrate=115200,
                    )
                    candidate.reset_input_buffer()
                    candidate.reset_output_buffer()

                    self.serial_reply = ""
                    for _ in range(2):
                        if self.shutdown_requested:
                            break
                        candidate.reset_input_buffer()
                        candidate.reset_output_buffer()
                        time.sleep(0.02)
                        if self._probe_terminal(candidate, pong_timeout=0.2, followup_timeout=0.2):
                            self.serial_reply = "pong"
                            break

                    if self.serial_reply == "pong":
                        self.output("Card reader found on port: " + port.device)
                        self.SerialConnection = candidate
                        self.hardware_connected = True
                        self.last_serial_port = str(port.device)
                        try:
                            terminal_config["last_serial_port"] = self.last_serial_port
                            save_terminal_config(terminal_config)
                        except Exception:
                            pass
                        break

                    candidate.close()

                except Exception as err:
                    self.output("Can't connect to port: " + str(port) + " (" + str(err) + ")")

            return self.hardware_connected

    def ensure_hardware_connection(self) -> bool:
        if self.shutdown_requested:
            return False
        # Re-check live connection and reconnect if needed.
        with self._serial_lock:
            if self.hardware_connected and self.SerialConnection is not None:
                old_timeout = self.SerialConnection.timeout
                try:
                    self.SerialConnection.flushInput()
                    self.SerialConnection.flushOutput()
                    if self._probe_terminal(self.SerialConnection, pong_timeout=0.12, followup_timeout=0.18):
                        self._debug("ensure_hardware_connection: probe='pong'")
                        return True
                except Exception as err:
                    self._debug("ensure_hardware_connection: probe failed=" + str(err))
                    self._mark_connection_lost("Terminal-Verbindung verloren: " + str(err))
                finally:
                    try:
                        self.SerialConnection.timeout = old_timeout
                    except Exception:
                        pass

                self.hardware_connected = False
                self.SerialConnection = None

        self._debug("ensure_hardware_connection: reconnect start")
        ok = self.connect_to_hardware()
        if not ok:
            self.output("Terminal nicht verbunden (kein pong auf allen COM-Ports)")
        return ok

    def request_command(self, command):
        if self.SerialConnection is None:
            raise RuntimeError("SerialConnection is None")
        self.SerialConnection.flushOutput()
        self.SerialConnection.flushInput()
        self._write_line(self.SerialConnection, command)

    def handle_command(self, command):
        with self._serial_lock:
            if self.SerialConnection is None:
                self.hardware_connected = False
                self.output("Serial connection not available")
                return ""

            try:
                self.request_command("ping")
                if not self._await_pong(self.SerialConnection, timeout=0.7):
                    self._mark_connection_lost("Synchronize serial connection failed")
                    return ""

                self.output("Connection Active")
                self.request_command(command)
                self.serial_reply = self._read_line(self.SerialConnection, timeout=max(reply_time, 0.25))
                return self.serial_reply
            except Exception as err:
                self._mark_connection_lost("Terminal-Verbindung verloren: " + str(err))
                return ""

    def trigger_ui_update(self):
        self.UpdateUi.emit()

    def read_card_snapshot(self):
        response = self.handle_command("GetCardInformationV2")
        snapshot = parse_card_info_response(response)
        if snapshot is None:
            return None
        return snapshot

    def write_credit_value(self, expected_uid_hex, credit):
        cmd = build_write_credit_command(expected_uid_hex, credit)
        self.serial_reply = self.handle_command(cmd)
        if str(self.serial_reply).startswith("WRITE_OK|"):
            return True
        return False

    @staticmethod
    def _uid_matches(left, right):
        return str(left or "").strip().upper() == str(right or "").strip().upper()

    def _wait_for_expected_card_snapshot(self, expected_uid_hex, timeout=1.5):
        expected = str(expected_uid_hex or "").strip().upper()
        deadline = time.time() + float(timeout)
        last_seen_uid = ""
        while time.time() < deadline:
            snapshot = self.read_card_snapshot()
            if snapshot is not None:
                last_seen_uid = str(snapshot.uid_hex or "").strip().upper()
                if self._uid_matches(last_seen_uid, expected):
                    return snapshot, ""
            time.sleep(0.12)
        return None, last_seen_uid

    @staticmethod
    def _is_transient_write_reply(reply):
        text = str(reply or "")
        return text == "" or text == "ERR|NO_CARD" or text.startswith("ERR|WRITE_STATUS|")

    def _confirm_expected_credit(self, expected_uid_hex, target_credit, timeout=0.8):
        expected = str(expected_uid_hex or "").strip().upper()
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            snapshot = self.read_card_snapshot()
            if snapshot is not None and self._uid_matches(str(snapshot.uid_hex or "").strip().upper(), expected):
                if int(snapshot.credit) == int(target_credit):
                    return True
            time.sleep(0.12)
        return False

    def _write_credit_value_confirmed(self, expected_uid_hex, target_credit, attempts=3, known_current_credit=None):
        expected = str(expected_uid_hex or "").strip().upper()
        last_reply = ""
        for attempt in range(max(1, int(attempts))):
            if known_current_credit is not None:
                if int(known_current_credit) == int(target_credit):
                    self.serial_reply = "WRITE_OK|" + str(expected) + "|" + str(int(target_credit)) + "|CONFIRMED"
                    return True

                cmd = build_write_credit_command(expected, int(target_credit))
                last_reply = self.handle_command(cmd)
                if str(last_reply).startswith("WRITE_OK|"):
                    self.serial_reply = last_reply
                    return True
                if str(last_reply or "") != "ERR|NO_CARD" and self._confirm_expected_credit(expected, int(target_credit), timeout=0.7):
                    self.serial_reply = "WRITE_OK|" + str(expected) + "|" + str(int(target_credit)) + "|CONFIRMED"
                    return True
                if not self._is_transient_write_reply(last_reply):
                    break

                time.sleep(0.2 + (attempt * 0.15))
                continue

            snapshot, seen_uid = self._wait_for_expected_card_snapshot(
                expected,
                timeout=1.4 if attempt == 0 else 0.9,
            )
            if snapshot is None:
                if seen_uid:
                    last_reply = "ERR|CARD_MISMATCH|" + str(seen_uid) + "|" + str(expected)
                    break
                last_reply = "ERR|NO_CARD"
            elif int(snapshot.credit) == int(target_credit):
                self.serial_reply = "WRITE_OK|" + str(expected) + "|" + str(int(target_credit)) + "|CONFIRMED"
                return True
            else:
                cmd = build_write_credit_command(expected, int(target_credit))
                last_reply = self.handle_command(cmd)
                if str(last_reply).startswith("WRITE_OK|"):
                    self.serial_reply = last_reply
                    return True
                if self._confirm_expected_credit(expected, int(target_credit), timeout=0.7):
                    self.serial_reply = "WRITE_OK|" + str(expected) + "|" + str(int(target_credit)) + "|CONFIRMED"
                    return True
                if not self._is_transient_write_reply(last_reply):
                    break

            time.sleep(0.2 + (attempt * 0.15))

        self.serial_reply = last_reply
        return False

    def write_topup_with_snapshot(self, card_id, uid_hex, current_credit, amount_eur, billing_mode="Vorkasse"):
        expected_card_id = str(card_id or "")
        expected_uid_hex = str(uid_hex or "")
        if expected_card_id in ("", unknown_txt, "0") or expected_uid_hex == "":
            self.output("Keine Karte erkannt. Bitte Karte erneut auflegen.")
            return False

        self.is_checking = False
        try:
            self.output("Schreibe auf erkannte Karte...")
            time.sleep(0.5)

            active_price = self.get_price_for_card(expected_card_id)
            if active_price <= 0:
                active_price = float(self.credit_setting)
            credit_delta = int(float(amount_eur) / active_price)
            remainder_eur = round(float(amount_eur) - (float(credit_delta) * float(active_price)), 2)
            topup_type = "Kredit" if str(billing_mode) == "Kredit" else "Vorkasse"
            if topup_type == "Vorkasse":
                account_delta = float(amount_eur)
                kredit_amount_to_log = float(amount_eur)
            else:
                # Full amount booked as debt. Remainder logged separately as Vorkasse
                # so it is available as pending balance for the next top-up.
                kredit_amount_to_log = float(amount_eur)
                account_delta = -float(amount_eur)

            base_credit = int(current_credit)
            if base_credit < 0:
                self.serial_reply = "ERR|READ_UID"
                self.output("Aktueller Kartenstand ist ungültig. Bitte Karte erneut auflegen.")
                return False

            credit = int(base_credit) + int(credit_delta)
            self.output("Schreibe " + str(int(credit_delta)) + " Credits auf Karte...")
            if remainder_eur > 0:
                self.output("Nicht ladbarer Restbetrag: " + str(remainder_eur) + " EUR")

            if self._write_credit_value_confirmed(
                expected_uid_hex,
                credit,
                attempts=3,
                known_current_credit=base_credit,
            ):
                self.log_topup(
                    expected_card_id,
                    kredit_amount_to_log,
                    credit,
                    topup_type,
                    credit_delta,
                    account_delta=account_delta,
                )
                if topup_type == "Kredit" and remainder_eur > 0:
                    self.log_topup(
                        expected_card_id,
                        remainder_eur,
                        credit,
                        "Vorkasse",
                        0,
                        account_delta=remainder_eur,
                        note="Restbetrag aus Kredit-Aufladung",
                    )
                self.record_ui_history(
                    "Karte aufgeladen",
                    "ID: "
                    + expected_card_id
                    + " | Typ: "
                    + str(topup_type)
                    + " | Betrag: "
                    + str(float(amount_eur))
                    + " EUR | Credits: "
                    + str(int(credit_delta)),
                )
                self.ActiveCardId = expected_card_id
                self.ActiveCardCredit_1 = int(credit)
                self.ActiveCardUidHex = expected_uid_hex
                self.card_is_present = True
                stored_name = self.get_card_name(expected_card_id)
                self.ActiveCardIdName = stored_name if stored_name is not None else unknown_txt
                success_text = "Write OK!"
                if remainder_eur > 0:
                    success_text += " Nicht ladbarer Restbetrag: " + str(remainder_eur) + " EUR"
                self.output(success_text)
                self.UpdateUi.emit()
                return True

            self.output(self.humanize_terminal_message(self.serial_reply) or "Write not OK!")
            return False
        finally:
            self.is_checking = True

    def write_to_chip(self, billing_mode="Vorkasse"):
        if not self.card_is_present or self.ActiveCardUidHex == "":
            self.output("Keine Karte erkannt. Bitte Karte erneut auflegen.")
            return False

        self.is_checking = False
        self.output("Write new credit to chip")
        time.sleep(0.5)

        if self.service:
            credit = self.value
            credit_delta = int(credit) - int(self.ActiveCardCredit_1)
            topup_type = "Service"
            account_delta = 0.0
        else:
            self.is_checking = True
            return self.write_topup_with_snapshot(
                self.ActiveCardId,
                self.ActiveCardUidHex,
                self.ActiveCardCredit_1,
                self.value,
                billing_mode=billing_mode,
            )

        if self._write_credit_value_confirmed(
            self.ActiveCardUidHex,
            credit,
            attempts=3,
            known_current_credit=self.ActiveCardCredit_1,
        ):
            if self.ActiveCardId != unknown_txt:
                self.log_topup(
                    self.ActiveCardId,
                    self.value,
                    credit,
                    topup_type,
                    credit_delta,
                    account_delta=account_delta,
                )
                self.record_ui_history(
                    "Karte aufgeladen",
                    "ID: "
                    + str(self.ActiveCardId)
                    + " | Typ: "
                    + str(topup_type)
                    + " | Betrag: "
                    + str(float(self.value))
                    + " EUR | Credits: "
                    + str(int(credit_delta)),
                )
            self.ActiveCardCredit_1 = int(credit)
            self.output("Write OK!")
            self.is_checking = True
            return True

        self.output(self.humanize_terminal_message(self.serial_reply) or "Write not OK!")
        self.is_checking = True
        return False

    def reset(self):
        if not self.card_is_present or self.ActiveCardUidHex == "":
            self.output("Keine Karte erkannt. Bitte Karte erneut auflegen.")
            return False

        self.is_checking = False

        if self.show_reset:
            self.output("Karte initialisieren")
            self.card_init()
            return

        self.output("Page zurücksetzen")
        time.sleep(0.5)

        self.serial_reply = self.handle_command(
            build_reset_credit_command(self.ActiveCardUidHex)
        )
        if str(self.serial_reply).startswith("RESET_OK|"):
            self.ActiveCardCredit_1 = 0
            if self.ActiveCardId != unknown_txt:
                self.record_ui_history(
                    "Karte zurückgesetzt",
                    "ID: " + str(self.ActiveCardId),
                )
            self.output("Zurücksetzen erfolgreich.")
            self.is_checking = True
            return True

        self.output(self.humanize_terminal_message(self.serial_reply) or "Write not OK!")
        self.is_checking = True
        return False

    def card_init(self):
        self.is_checking = False
        time.sleep(0.5)
        self.serial_reply = self.handle_command(build_init_card_command())
        if str(self.serial_reply).startswith("INIT_OK|"):
            self.record_ui_history("Karte initialisiert", str(self.serial_reply))
        self.output(self.humanize_terminal_message(self.serial_reply))
        self.is_checking = True

    @staticmethod
    def uid_hex_to_card_id(uid_hex: str) -> str:
        """Reimplementierung von GetCardId() aus UserHandler.cpp."""
        uid_bytes = bytes.fromhex(uid_hex)
        code = 0
        for b in uid_bytes:
            code = (code + b) * 10
        return str(code)

    @staticmethod
    def is_valid_mill_log_line(line: str) -> bool:
        parts = line.split(";")
        if len(parts) not in (3, 4):
            return False

        uid_hex = parts[0].strip()
        if len(uid_hex) < 8 or (len(uid_hex) % 2) != 0:
            return False

        try:
            bytes.fromhex(uid_hex)
            int(parts[1])
            int(parts[2])
            if len(parts) == 4:
                int(parts[3])
        except Exception:
            return False

        return True

    def _store_mill_consumption(self, lines: list, batch_id: str):
        imported_at = datetime.now().isoformat(timespec="seconds")
        inserted = 0
        with self._db_connection() as con:
            cur = con.cursor()
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(";")
                if len(parts) not in (3, 4):
                    continue
                try:
                    uid_hex         = parts[0].strip()
                    credits_debited = int(parts[1])
                    refunds_given   = int(parts[2])
                    net_consumption = credits_debited - refunds_given
                    latest_credit   = None
                    if len(parts) == 4:
                        latest_credit = int(parts[3])
                        if latest_credit < 0:
                            latest_credit = None
                    card_id         = self.uid_hex_to_card_id(uid_hex)
                    cur.execute(
                        """
                        INSERT INTO mill_consumption
                            (batch_id, card_id, uid_hex, credits_debited, refunds_given, net_consumption, latest_credit, imported_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (batch_id, card_id, uid_hex, credits_debited, refunds_given, net_consumption, latest_credit, imported_at),
                    )
                    inserted += 1
                except (ValueError, IndexError):
                    continue
            con.commit()
        return inserted

    @staticmethod
    def _lines_signature(lines: list) -> str:
        normalized = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if not Terminal.is_valid_mill_log_line(line):
                continue
            parts = line.split(";")
            latest_credit = "-1"
            if len(parts) == 4:
                latest_credit = str(int(parts[3]))
            normalized.append(parts[0].strip() + ";" + str(int(parts[1])) + ";" + str(int(parts[2])) + ";" + latest_credit)
        normalized.sort()
        payload = "\n".join(normalized).encode("utf-8")
        return hashlib.sha1(payload).hexdigest()

    def _latest_batch_signature(self) -> str:
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute("SELECT batch_id FROM mill_consumption ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
            if row is None:
                return ""
            batch_id = str(row[0])
            cur.execute(
                """
                SELECT uid_hex, credits_debited, refunds_given, COALESCE(latest_credit, -1)
                FROM mill_consumption
                WHERE batch_id = ?
                ORDER BY uid_hex ASC, credits_debited ASC, refunds_given ASC, COALESCE(latest_credit, -1) ASC
                """,
                (batch_id,),
            )
            latest_lines = []
            for uid_hex, credits_debited, refunds_given, latest_credit in cur.fetchall():
                latest_lines.append(
                    str(uid_hex)
                    + ";"
                    + str(int(credits_debited))
                    + ";"
                    + str(int(refunds_given))
                    + ";"
                    + str(int(latest_credit))
                )
            return self._lines_signature(latest_lines)

    def fetch_mill_logs(self, retry_on_wifi_timeout=True, retry_on_http_error=True, progress=None) -> list:
        """Fetch logs from MillControl via Terminal. Returns list of raw log lines.

        progress: optional callable(str) that receives user-friendly German status messages.
        """
        def _prog(msg):
            if progress:
                progress(msg)

        self.last_mill_error = ""
        self._debug("fetch_mill_logs: start")
        self._debug("fetch_mill_logs: hardware_connected=" + str(self.hardware_connected))
        self._debug("fetch_mill_logs: serial_ready=" + str(self.SerialConnection is not None))

        def _extract_http_code(reason_text):
            text = str(reason_text or "")
            prefix = "MILL_LOG_ERROR:HTTP"
            if not text.startswith(prefix):
                return None
            tail = text[len(prefix):]
            code_chars = []
            for ch in tail:
                if ch in "-0123456789":
                    code_chars.append(ch)
                else:
                    break
            if len(code_chars) == 0:
                return None
            try:
                return int("".join(code_chars))
            except ValueError:
                return None

        _prog("Verbindung zum Terminal wird geprüft…")
        if not self.ensure_hardware_connection():
            self.output("Kein Terminal verbunden")
            self.last_mill_error = "Kein Terminal verbunden"
            self._debug("fetch_mill_logs: aborted, no serial connection")
            return []

        self.is_checking = False
        self.output("Verbinde mit MillControl...")
        _prog("Terminal verbunden – Anfrage wird gesendet…")

        lines = []
        last_error = ""
        saw_default_config_info = False
        wifi_status_code = None
        try:
            with self._serial_lock:
                if self.SerialConnection is None:
                    self.last_mill_error = "Kein Terminal verbunden"
                    self.output("Kein Terminal verbunden")
                    return []

                # Terminal-Firmware erwartet den Folge-Befehl direkt im Ping-Handshake-Fenster.
                self.SerialConnection.flushInput()
                self.SerialConnection.flushOutput()
                self._debug("fetch_mill_logs: serial buffers flushed")

                self._write_line(self.SerialConnection, "ping")
                self._debug("fetch_mill_logs: sent ping")

                # Wait explicitly for pong, then send FetchMillLogs.
                self.SerialConnection.timeout = 0.4
                pong_ok = False
                handshake_deadline = time.time() + 3.0
                while time.time() < handshake_deadline:
                    raw = self.SerialConnection.readline()
                    if not raw:
                        continue
                    text = raw.decode("utf-8", errors="ignore").strip()
                    self._debug("fetch_mill_logs: handshake recv='" + text + "'")
                    if text == "pong":
                        pong_ok = True
                        break

                if not pong_ok:
                    self.output("Ping fehlgeschlagen")
                    self.last_mill_error = "Ping fehlgeschlagen"
                    self._debug("fetch_mill_logs: no pong during handshake")
                    self.is_checking = True
                    return []

                _prog("Terminal antwortet – Verbindung zu MillControl wird aufgebaut…")
                self._write_line(self.SerialConnection, "FetchMillLogs")
                self._debug("fetch_mill_logs: sent FetchMillLogs")

                # Read lines until MILL_LOG_END or timeout (60 s for WiFi connect + fetch).
                # Some Terminal firmware versions emit ResetStats just after MILL_LOG_END,
                # so keep a short post-END window for trailing info lines.
                self.SerialConnection.timeout = 60
                in_log = False
                post_end_deadline = None
                deadline = time.time() + 60
                while time.time() < deadline:
                    if post_end_deadline is not None and time.time() >= post_end_deadline:
                        break
                    raw = self.SerialConnection.readline()
                    if not raw:
                        if post_end_deadline is not None:
                            break
                        continue
                    text = raw.decode("utf-8", errors="ignore").strip()
                    if text == "pong":
                        continue
                    self._debug("fetch_mill_logs: recv='" + text + "'")
                    if text.startswith("MILL_LOG_INFO:UsingDefaultConfig"):
                        saw_default_config_info = True
                    reset_stats = self._parse_mill_reset_stats(text)
                    if reset_stats is not None:
                        self.last_mill_reset_stats = reset_stats
                        self._persist_last_mill_reset_stats()
                        self._debug("fetch_mill_logs: reset_stats=" + str(reset_stats))
                        continue
                    if text.startswith("MILL_LOG_ERROR"):
                        if text.startswith("MILL_LOG_ERROR:WiFiTimeout") and "status=" in text:
                            try:
                                wifi_status_code = int(text.split("status=")[-1].strip())
                            except Exception:
                                wifi_status_code = None
                        last_error = text
                        self.last_mill_error = text
                        self.output(self.humanize_mill_message(text))
                        self._debug("fetch_mill_logs: terminal reported error")
                        break
                    if text == "MILL_LOG_START":
                        in_log = True
                        _prog("MillControl verbunden – Daten werden übertragen…")
                        self._debug("fetch_mill_logs: log stream started")
                    elif text == "MILL_LOG_END":
                        _prog("Übertragung abgeschlossen – Daten werden gespeichert…")
                        self._debug("fetch_mill_logs: log stream ended")
                        in_log = False
                        post_end_deadline = time.time() + 3.0
                        self.SerialConnection.timeout = 0.4
                        continue
                    elif in_log and text:
                        if self.is_valid_mill_log_line(text):
                            lines.append(text)
                            if len(lines) % 10 == 0:
                                _prog("Daten werden übertragen… (" + str(len(lines)) + " Einträge bisher)")
                            if len(lines) <= 3:
                                self._debug("fetch_mill_logs: sample log line=" + text)
                        else:
                            self._debug("fetch_mill_logs: ignored non-data line='" + text + "'")

            if not in_log:
                self._debug("fetch_mill_logs: no MILL_LOG_START received")
            self._debug("fetch_mill_logs: collected_lines=" + str(len(lines)))
        except Exception as err:
            self.output("Fehler beim Abrufen: " + str(err))
            self.last_mill_error = "Fehler beim Abrufen: " + str(err)
            self._debug("fetch_mill_logs: exception=" + str(err))
            self.is_checking = True
            return []
        finally:
            try:
                if self.SerialConnection is not None:
                    self.SerialConnection.timeout = 0.25
            except Exception:
                pass
            self._debug("fetch_mill_logs: timeout reset to 0.25")

        if last_error.startswith("MILL_LOG_ERROR:WiFiTimeout") and retry_on_wifi_timeout:
            if saw_default_config_info:
                # Default credentials are already in use; writing the same config again will not fix auth failures.
                reason = "WiFiTimeout mit DefaultConfig"
                if wifi_status_code == 4:
                    reason = reason + " (status=4: Auth fehlgeschlagen - SSID/PW auf MillControl stimmt nicht)"
                elif wifi_status_code == 1:
                    reason = reason + " (status=1: SSID nicht gefunden)"
                elif wifi_status_code is not None:
                    reason = reason + " (status=" + str(wifi_status_code) + ")"
                self.last_mill_error = reason
                self._debug("fetch_mill_logs: skip set_default_mill_config because defaults already active")
                self.output(reason)
            else:
                self._debug("fetch_mill_logs: wifi timeout -> apply default config and retry once")
                self.output("WiFiTimeout erkannt, setze Default-Mill-Konfiguration und versuche erneut...")
                _prog("WLAN-Timeout – Standardkonfiguration wird gesetzt, erneuter Versuch…")
                if self.set_default_mill_config():
                    return self.fetch_mill_logs(
                        retry_on_wifi_timeout=False,
                        retry_on_http_error=retry_on_http_error,
                        progress=progress,
                    )
                self._debug("fetch_mill_logs: default config failed")
                self.output("Default-Mill-Konfiguration konnte nicht gesetzt werden")
                self.last_mill_error = "Default-Mill-Konfiguration konnte nicht gesetzt werden"

        http_error_code = _extract_http_code(last_error)
        if http_error_code in (-1, -11) and retry_on_http_error:
            self._debug("fetch_mill_logs: HTTP" + str(http_error_code) + " -> retry once after short delay")
            self.output("HTTP" + str(http_error_code) + " erkannt, versuche Abruf erneut...")
            _prog("Verbindungsfehler – Abruf wird wiederholt…")
            time.sleep(0.6)
            return self.fetch_mill_logs(
                retry_on_wifi_timeout=False,
                retry_on_http_error=False,
                progress=progress,
            )

        if lines:
            current_sig = self._lines_signature(lines)
            previous_sig = self._latest_batch_signature()
            if previous_sig != "" and current_sig == previous_sig:
                self.output("Keine neuen Mill-Logs seit letztem Import")
                self.last_mill_error = "Keine neuen Mill-Logs seit letztem Import"
                self._debug("fetch_mill_logs: unchanged snapshot, skip import")
                self.is_checking = True
                self._debug("fetch_mill_logs: done")
                return []

            _prog("Daten werden in Datenbank gespeichert…")
            batch_id = datetime.now().isoformat(timespec="seconds")
            inserted_count = self._store_mill_consumption(lines, batch_id)
            self.output(f"{inserted_count} Einträge von MillControl importiert")
            self._debug("fetch_mill_logs: stored batch_id=" + batch_id)
        else:
            self.output("Keine Einträge empfangen")
            if self.last_mill_error == "":
                self.last_mill_error = "Keine Einträge empfangen"
            self._debug("fetch_mill_logs: nothing to store")

        self.is_checking = True
        self._debug("fetch_mill_logs: done")
        return lines

    def reset_mill_logs(self):
        """Reset logs on MillControl via Terminal."""
        self.last_mill_error = ""
        self._debug("reset_mill_logs: start")
        self._debug("reset_mill_logs: hardware_connected=" + str(self.hardware_connected))
        self._debug("reset_mill_logs: serial_ready=" + str(self.SerialConnection is not None))

        if not self.ensure_hardware_connection():
            self.output("Kein Terminal verbunden")
            self._debug("reset_mill_logs: aborted, no serial connection")
            return

        self.is_checking = False
        self.output("Setze Mill-Logs zurück...")
        time.sleep(0.3)

        try:
            with self._serial_lock:
                if self.SerialConnection is None:
                    self.output("Kein Terminal verbunden")
                    return

                self.SerialConnection.flushInput()
                self.SerialConnection.flushOutput()
                self._debug("reset_mill_logs: serial buffers flushed")

                self._write_line(self.SerialConnection, "ping")
                self._debug("reset_mill_logs: sent ping")

                self.SerialConnection.timeout = 0.4
                pong_ok = False
                handshake_deadline = time.time() + 3.0
                while time.time() < handshake_deadline:
                    raw = self.SerialConnection.readline()
                    if not raw:
                        continue
                    text = raw.decode("utf-8", errors="ignore").strip()
                    self._debug("reset_mill_logs: handshake recv='" + text + "'")
                    if text == "pong":
                        pong_ok = True
                        break

                if not pong_ok:
                    self.output("Ping fehlgeschlagen")
                    self._debug("reset_mill_logs: no pong during handshake")
                    self.is_checking = True
                    return

                self._write_line(self.SerialConnection, "ResetMillLogs")
                self._debug("reset_mill_logs: sent ResetMillLogs")

                self.SerialConnection.timeout = 60
                deadline = time.time() + 60
                response = ""
                while time.time() < deadline:
                    raw = self.SerialConnection.readline()
                    if not raw:
                        continue
                    text = raw.decode("utf-8", errors="ignore").strip()
                    if text == "pong":
                        continue
                    self._debug("reset_mill_logs: recv='" + text + "'")
                    if text.startswith("MILL_RESET_INFO:"):
                        self.output(self.humanize_mill_message(text))
                        continue
                    response = text
                    break
            if response == "MILL_RESET_OK":
                self.last_mill_error = ""
                self.log_mill_reset(response)
            elif response:
                self.last_mill_error = response
            self.output(self.humanize_mill_message(response) if response else "Keine Antwort vom Terminal")
            if not response:
                self.last_mill_error = "Keine Antwort vom Terminal"
                self._debug("reset_mill_logs: timeout without response")
        except Exception as err:
            self.output("Fehler beim Zurücksetzen: " + str(err))
            self.last_mill_error = "Fehler beim Zurücksetzen: " + str(err)
            self._debug("reset_mill_logs: exception=" + str(err))
        finally:
            try:
                if self.SerialConnection is not None:
                    self.SerialConnection.timeout = 0.25
            except Exception:
                pass
            self._debug("reset_mill_logs: timeout reset to 0.25")

        self.is_checking = True
        self._debug("reset_mill_logs: done")

    def get_mill_consumption(self, limit=500, batch_id=None):
        query = """
            SELECT
                m.batch_id,
                m.card_id,
                c.card_name,
                m.uid_hex,
                m.credits_debited,
                m.refunds_given,
                m.net_consumption,
                m.latest_credit,
                m.imported_at
            FROM mill_consumption m
            LEFT JOIN cards c ON c.card_id = m.card_id
        """
        params = []
        if batch_id is not None:
            query += " WHERE m.batch_id = ?"
            params.append(str(batch_id))
        query += " ORDER BY m.id DESC LIMIT ?"
        params.append(int(limit))
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(query, tuple(params))
            return cur.fetchall()

    def get_mill_batches(self):
        """Return list of (batch_id, imported_at) ordered newest first."""
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                """
                SELECT batch_id, MIN(imported_at) AS imported_at
                FROM mill_consumption
                GROUP BY batch_id
                ORDER BY batch_id DESC
                """
            )
            return cur.fetchall()

    def delete_mill_batches(self, batch_ids):
        """Delete mill_consumption rows for the given batch_ids. Returns deleted row count."""
        if not batch_ids:
            return 0
        placeholders = ",".join(["?" for _ in batch_ids])
        with self._db_connection() as con:
            cur = con.cursor()
            cur.execute(
                "DELETE FROM mill_consumption WHERE batch_id IN (" + placeholders + ")",
                list(batch_ids),
            )
            con.commit()
            return cur.rowcount

    def reset_local_tables(self, table_names):
        allowed_tables = [
            "cards", "topups", "mill_consumption", "mill_resets",
            "paypal_imports", "paypal_match_rules", "paypal_match_rule_deletions",
        ]
        selected = [name for name in allowed_tables if name in set(table_names or [])]
        if len(selected) == 0:
            return {}

        delete_order = [
            "paypal_imports",
            "paypal_match_rules",
            "paypal_match_rule_deletions",
            "topups",
            "mill_consumption",
            "mill_resets",
            "cards",
        ]

        deleted_counts = {}
        with self._db_connection() as con:
            cur = con.cursor()
            for table_name in delete_order:
                if table_name not in selected:
                    continue
                cur.execute("SELECT COUNT(*) FROM " + table_name)
                row = cur.fetchone()
                deleted_counts[table_name] = int(row[0]) if row is not None else 0
                cur.execute("DELETE FROM " + table_name)

            if len(selected) > 0:
                cur.execute(
                    "DELETE FROM sqlite_sequence WHERE name IN ('topups', 'mill_consumption', 'mill_resets', 'paypal_imports')"
                )

            con.commit()

        return deleted_counts

    def shutdown(self):
        self.shutdown_requested = True
        self.is_running = False
        self.is_checking = False
        with self._serial_lock:
            if self.SerialConnection is not None:
                try:
                    self.SerialConnection.close()
                except Exception:
                    pass
            self.SerialConnection = None
            self.hardware_connected = False

    def run(self):
        self.shutdown_requested = False
        self.is_running = True
        if not self.connect_to_hardware():
            self.output("Hardware not found - connected?")

        while self.is_running:
            try:
                if self.shutdown_requested:
                    break
                if not self.hardware_connected:
                    self.ensure_hardware_connection()
                    time.sleep(0.3)
                    continue

                if self.is_checking:
                    self.loopfinished = False
                    snapshot = self.read_card_snapshot()
                    if snapshot is None:
                        self.card_is_present_counter += 1
                        if self.card_is_present_counter >= 3 and self.card_is_present:
                            self._set_no_card_state()
                            self.UpdateUi.emit()
                    else:
                        self.card_is_present_counter = 0
                        self.card_is_present = True
                        self.ActiveCardId = str(snapshot.card_id)
                        self.ActiveCardCredit_1 = int(snapshot.credit)
                        self.ActiveCardUidHex = str(snapshot.uid_hex)
                        stored_name = self.get_card_name(self.ActiveCardId)
                        self.ActiveCardIdName = stored_name if stored_name is not None else unknown_txt
                        self.show_reset = int(self.ActiveCardCredit_1) == -1
                        self.UpdateUi.emit()
                    self.loopfinished = True
            except Exception as err:
                self._mark_connection_lost("Terminal polling error: " + str(err))
                time.sleep(0.5)

            time.sleep(0.1)
