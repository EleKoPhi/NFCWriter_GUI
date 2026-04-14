
from PyQt5 import *
from PyQt5.QtCore import pyqtSignal, QObject
from PyQt5.QtWidgets import QMessageBox, QInputDialog
from PyQt5.QtWidgets import QApplication, QWidget, QInputDialog, QLineEdit

import os
import sqlite3
import serial.tools.list_ports
import random
import time
from datetime import datetime

reply_time = 0.1
unknown_txt = "unknown"
unknown_no = -1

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

    hardware_connected = False

    UpdateUi = pyqtSignal()
    ResetPossible = pyqtSignal()
    ShowPopup = pyqtSignal()
    show_reset = False

    page_setting = 4
    credit_setting = 0.5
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

    def __init__(self):
        super(Terminal, self).__init__()
        self.db_path = os.path.join(os.path.dirname(__file__), "cards.sqlite3")
        self.init_database()

    def __del__(self):
        None
        #self.save_data_base()

    def output(self, txt):
        self.system_output = txt
        self.UpdateUi.emit()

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

    def log_topup(self, card_id, amount, credit_after, topup_type="Normal"):
        timestamp = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(self.db_path) as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO topups(card_id, amount, credit_after, topup_type, created_at)
                VALUES(?, ?, ?, ?, ?)
                """,
                (str(card_id), float(amount), int(credit_after), str(topup_type), timestamp),
            )
            con.commit()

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
                t.created_at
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
        self.service = False

    def setValueService(self):
        self.output("Set value to service")
        self.service = True

    def setPage(self):
        self.output("Set active page to 5")
        self.page_setting = 5

    def connect_to_hardware(self):
        ports = serial.tools.list_ports.comports()
        self.hardware_connected = False
        preferred_port = "COM8"

        if len(ports) == 0:
            self.output("No serial ports found")
            return

        # Try the known reader port first to reduce scan time.
        ordered_ports = sorted(
            ports,
            key=lambda p: 0 if str(p.device).upper() == preferred_port else 1,
        )

        for port in ordered_ports:
            log = "Connect to: " + port.device
            self.output(log)

            try:
                candidate = serial.Serial(
                    port.device,
                    timeout=0.25,
                    write_timeout=0.25,
                    baudrate=115200,
                )
                candidate.reset_input_buffer()
                candidate.reset_output_buffer()

                self.serial_reply = b""
                for _ in range(2):
                    candidate.write(b'ping')
                    time.sleep(0.03)
                    self.serial_reply = self.handle_serial_input(candidate.readline())
                    if self.serial_reply == b"pong":
                        break

                log = "Received: " + self.serial_reply.decode('utf-8', errors='ignore')
                self.output(log)

                if self.serial_reply == b"pong":
                    log = "Card reader found on port: " + port.device
                    self.output(log)
                    self.SerialConnection = candidate
                    self.hardware_connected = True
                    break

                candidate.close()

            except Exception as err:
                log = "Can't connect to port: " + str(port) + " (" + str(err) + ")"
                self.output(log)

    def request_command(self, command):
        self.SerialConnection.flushOutput()
        self.SerialConnection.flushInput()
        self.SerialConnection.write(command)

    def handle_command(self, command):
        check = True
        counter = 0
        while check:
            self.request_command(b'ping')
            time.sleep(reply_time)
            self.serial_reply = self.handle_serial_input(self.SerialConnection.readline())

            if self.serial_reply == b'pong':
                self.output("Connection Active")
                self.request_command(command)
                time.sleep(reply_time)
                self.serial_reply = self.handle_serial_input(self.SerialConnection.readline())
                check = False
            else:
                time.sleep(1)
                counter += 1
                self.output("Synchronize serial connection and retry")
                if counter > 5:
                    self.output("Synchronize serial connection failed")
                    break

        return self.serial_reply

    def trigger_ui_update(self):
        self.UpdateUi.emit()

    def write_to_chip(self):

        self.is_checking = False
        self.output("Write new credit to chip")
        time.sleep(0.5)

        if self.service:
            credit = self.value
        else:
            credit = int(self.ActiveCardCredit_1) + int(self.value / self.credit_setting)

        cmd = (str(self.page_setting) + "_WriteCredit_" + str(credit)).encode('utf-8')
        counter = 0

        while True:

            self.serial_reply = self.handle_command(cmd)
            self.output(self.serial_reply)

            if str(self.serial_reply).endswith("_0'"):
                if self.ActiveCardId != unknown_txt:
                    topup_type = "Service" if self.service else "Normal"
                    self.log_topup(self.ActiveCardId, self.value, credit, topup_type)
                self.output("Write OK!")
                self.is_checking = True
                return True
            else:
                self.output("Writing to card...")
                counter += 1

            if counter >= 5:
                self.output("Write not OK!")
                self.is_checking = True
                return False

    def reset(self):
        self.is_checking = False

        if self.show_reset:
            self.output("Initialize unkown chip")
            self.card_init()
            return

        self.output("Reset Page")
        time.sleep(0.5)

        counter = 0

        while True:

            self.serial_reply = self.handle_command(b'5_Reset')
            self.output(self.serial_reply)

            if str(self.serial_reply).endswith("_0'"):
                self.output("Write OK!")
                self.is_checking = True
                return True
            else:
                self.output("Writing to card...")
                counter += 1

            if counter >= 5:
                self.output("Write not OK!")
                self.is_checking = True
                return False

    def card_init(self):
        self.is_checking = False
        time.sleep(0.5)
        self.serial_reply = self.handle_command(b'Init')
        print(self.serial_reply)
        self.is_checking = True

    def run(self):

        self.connect_to_hardware()

        if self.hardware_connected:
            self.is_running = True
        else:
            self.output("Hardware not found - connected?")

        while self.is_running:
            if self.is_checking:
                self.loopfinished = False
                if self.handle_command(b'IsNewCardPresent'):
                    information = str(self.handle_command(b'GetCardInformation'))
                    information = information.replace('b', "").replace('\'', "")
                    split_information = information.split("_")
                    if len(split_information) != 3 or information.startswith("0_"):
                        continue
                    self.ActiveCardId = split_information[0]
                    stored_name = self.get_card_name(self.ActiveCardId)
                    if stored_name is None:
                        self.ActiveCardIdName = unknown_txt
                    else:
                        self.ActiveCardIdName = stored_name

                    self.ActiveCardCredit_1 = split_information[1]

                    if int(self.ActiveCardCredit_1) == -1:
                        self.show_reset = True
                    else:
                        self.show_reset = False

                    self.UpdateUi.emit()
                self.loopfinished = True

            time.sleep(0.1)
