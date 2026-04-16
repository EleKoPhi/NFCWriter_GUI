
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
from datetime import datetime
from config import terminal_config, save_terminal_config
from protocol_utils import (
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

    def _probe_terminal(self, connection, pong_timeout=0.2, followup_timeout=0.25):
        self._write_line(connection, "ping")
        pong = self._read_line(connection, timeout=pong_timeout)
        if pong != "pong":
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
        self.db_path = os.path.join(os.path.dirname(__file__), "cards.sqlite3")
        self.last_mill_error = ""
        self.last_serial_port = ""
        self._serial_lock = threading.RLock()
        self.init_database()

    def __del__(self):
        None
        #self.save_data_base()

    def output(self, txt):
        self.system_output = txt
        self.UpdateUi.emit()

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
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cards (
                    card_id TEXT PRIMARY KEY,
                    card_name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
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
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mill_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reset_at TEXT NOT NULL,
                    response_text TEXT
                )
                """
            )
            con.commit()

    def get_card_name(self, card_id):
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute("SELECT card_name FROM cards WHERE card_id = ?", (str(card_id),))
            row = cur.fetchone()
            if row is None:
                return None
            return row[0]

    def set_card_name(self, card_id, card_name):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self.db_path) as con:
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

    def log_topup(self, card_id, amount, credit_after, topup_type="Normal", credit_delta=None):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO topups(card_id, amount, credit_delta, credit_after, topup_type, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (
                    str(card_id),
                    float(amount),
                    None if credit_delta is None else int(credit_delta),
                    int(credit_after),
                    str(topup_type),
                    timestamp,
                ),
            )
            con.commit()

    def log_mill_reset(self, response_text=""):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(
                "INSERT INTO mill_resets(reset_at, response_text) VALUES(?, ?)",
                (timestamp, str(response_text or "")),
            )
            con.commit()

    def get_latest_mill_reset(self):
        with sqlite3.connect(self.db_path) as con:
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
        with sqlite3.connect(self.db_path) as con:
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
            current_mill = mill_rows.get(current_card_id)
            current_history = mill_history_by_card.get(current_card_id, [])
            card_name = None
            if current_mill is not None and current_mill[1] not in (None, ""):
                card_name = current_mill[1]
            elif current_topups and current_topups[0][1] not in (None, ""):
                card_name = current_topups[0][1]
            else:
                card_name = self.get_card_name(current_card_id) or "unbekannt"

            topup_count = len(current_topups)
            total_credit_delta = 0
            has_unknown_delta = False
            first_topup_at = "-"
            last_topup_at = "-"
            expected_credit = None
            diff_credit = None
            plausibility = "Offen"
            note = ""

            if topup_count > 0:
                first_topup_at = str(current_topups[0][6])
                last_topup_at = str(current_topups[-1][6])
                for topup in current_topups:
                    if topup[3] is None:
                        has_unknown_delta = True
                    else:
                        total_credit_delta += int(topup[3])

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
                baseline_credit = int(current_topups[0][4]) - int(current_topups[0][3])

            # Topups after last import are expected asynchronous lag and should not
            # be interpreted as anomaly when comparing with mill_latest_credit.
            topup_lag_delta = 0
            if mill_imported_at != "-":
                for topup in current_topups:
                    if topup[3] is None:
                        continue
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
                    for topup in current_topups:
                        topup_ts = str(topup[6])
                        if topup_ts <= prev_import or topup_ts > curr_import:
                            continue
                        if topup[3] is None:
                            unknown_window_delta = True
                            break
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

    def get_topups(self, card_id=None, limit=200):
        query = (
            """
            SELECT t.card_id, c.card_name, t.amount, t.credit_after, t.topup_type, t.created_at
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

        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(query, tuple(params))
            return cur.fetchall()

    def get_user_credit_overview(self, limit=500):
        query = (
            """
            SELECT
                c.card_id,
                c.card_name,
                t.credit_after,
                t.created_at,
                t.topup_type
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

        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(query, (int(limit),))
            return cur.fetchall()

    def setValue(self):
        self.output("Set value to " + str(self.credit_setting) + " pro Kaffee")
        self.active_credit_setting = float(self.credit_setting)
        self.service = False

    def setValue2(self):
        self.output("Set value to " + str(self.credit_setting_2) + " pro Kaffee")
        self.active_credit_setting = float(self.credit_setting_2)
        self.service = False

    def setValueService(self):
        self.output("Set value to service")
        self.service = True

    def setPage(self):
        self.output("Set active page to 5")
        self.page_setting = 5

    def connect_to_hardware(self):
        with self._serial_lock:
            ports = serial.tools.list_ports.comports()
            self.hardware_connected = False
            self.SerialConnection = None
            preferred_port = "COM8"
            self._debug("connect_to_hardware: found_ports=" + str([p.device for p in ports]))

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
            self._debug("connect_to_hardware: port_order=" + str([p.device for p in ordered_ports]))

            for port in ordered_ports:
                log = "Connect to: " + port.device
                self.output(log)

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
                        candidate.reset_input_buffer()
                        candidate.reset_output_buffer()
                        time.sleep(0.02)
                        if self._probe_terminal(candidate, pong_timeout=0.2, followup_timeout=0.2):
                            self.serial_reply = "pong"
                            break

                    log = "Received: " + str(self.serial_reply)
                    self.output(log)

                    if self.serial_reply == "pong":
                        log = "Card reader found on port: " + port.device
                        self.output(log)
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
                    log = "Can't connect to port: " + str(port) + " (" + str(err) + ")"
                    self.output(log)

            self._debug("connect_to_hardware: connected=" + str(self.hardware_connected))
            return self.hardware_connected

    def ensure_hardware_connection(self) -> bool:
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
                pong = self._read_line(self.SerialConnection, timeout=0.4)
                if pong != "pong":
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

    def write_to_chip(self):
        if not self.card_is_present or self.ActiveCardUidHex == "":
            self.output("Keine Karte erkannt. Bitte Karte erneut auflegen.")
            return False

        self.is_checking = False
        self.output("Write new credit to chip")
        time.sleep(0.5)

        if self.service:
            credit = self.value
            credit_delta = int(credit) - int(self.ActiveCardCredit_1)
        else:
            active_price = float(self.active_credit_setting) if float(self.active_credit_setting) > 0 else float(self.credit_setting)
            credit_delta = int(self.value / active_price)
            credit = int(self.ActiveCardCredit_1) + credit_delta

        cmd = build_write_credit_command(self.ActiveCardUidHex, credit)
        self.serial_reply = self.handle_command(cmd)

        if str(self.serial_reply).startswith("WRITE_OK|"):
            if self.ActiveCardId != unknown_txt:
                topup_type = "Service" if self.service else "Normal"
                self.log_topup(self.ActiveCardId, self.value, credit, topup_type, credit_delta)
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
        with sqlite3.connect(self.db_path) as con:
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
        with sqlite3.connect(self.db_path) as con:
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

                # Read lines until MILL_LOG_END or timeout (60 s for WiFi connect + fetch)
                self.SerialConnection.timeout = 60
                in_log = False
                deadline = time.time() + 60
                while time.time() < deadline:
                    raw = self.SerialConnection.readline()
                    if not raw:
                        continue
                    text = raw.decode("utf-8", errors="ignore").strip()
                    if text == "pong":
                        continue
                    self._debug("fetch_mill_logs: recv='" + text + "'")
                    if text.startswith("MILL_LOG_INFO:UsingDefaultConfig"):
                        saw_default_config_info = True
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
                        break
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
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(query, tuple(params))
            return cur.fetchall()

    def get_mill_batches(self):
        """Return list of (batch_id, imported_at) ordered newest first."""
        with sqlite3.connect(self.db_path) as con:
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
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(
                "DELETE FROM mill_consumption WHERE batch_id IN (" + placeholders + ")",
                list(batch_ids),
            )
            con.commit()
            return cur.rowcount

    def reset_local_tables(self, table_names):
        allowed_tables = ["cards", "topups", "mill_consumption", "mill_resets"]
        selected = [name for name in allowed_tables if name in set(table_names or [])]
        if len(selected) == 0:
            return {}

        delete_order = [
            "topups",
            "mill_consumption",
            "mill_resets",
            "cards",
        ]

        deleted_counts = {}
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            for table_name in delete_order:
                if table_name not in selected:
                    continue
                cur.execute("SELECT COUNT(*) FROM " + table_name)
                row = cur.fetchone()
                deleted_counts[table_name] = int(row[0]) if row is not None else 0
                cur.execute("DELETE FROM " + table_name)

            if len(selected) > 0:
                cur.execute("DELETE FROM sqlite_sequence WHERE name IN ('topups', 'mill_consumption', 'mill_resets')")

            con.commit()

        return deleted_counts

    def shutdown(self):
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
        self.is_running = True
        if not self.connect_to_hardware():
            self.output("Hardware not found - connected?")

        while self.is_running:
            try:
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
