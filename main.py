from PyQt5 import QtWidgets
from pathlib import Path
from config import terminal_config
from terminal import *
from GUI import *

import sys
import os
import threading
import csv

class ApplicationWindow(QtWidgets.QMainWindow):
    closeApp = pyqtSignal()

    def __init__(self):
        self.name = 0
        self.last_prompted_card_id = None
        super(ApplicationWindow, self).__init__()

        self.ui = Ui_UpdateGUI()
        self.ui.setupUi(self)
        self.apply_modern_theme()
        self.CardReader = Terminal()
        self.CardReader.credit_setting = float(terminal_config["value_1"])

        self.ui.value_1.setText(str(terminal_config["value_1"]) + " pro Kaffee")
        self.ui.value_service.setText(str(terminal_config["service"]))
        self.ui.UpdateButton.setText("Aufladen")
        self.ui.value_1.clicked.connect(self.CardReader.setValue)
        self.ui.value_service.clicked.connect(self.CardReader.setValueService)
        self.ui.Reset_Credit_1.clicked.connect(self.CardReader.reset)
        self.ui.Update.valueChanged.connect(self.update_spin_roll)
        self.CardReader.UpdateUi.connect(self.update_ui)
        self.ui.UpdateButton.clicked.connect(self.CardReader.write_to_chip)
        self.ui.actionHistorie.triggered.connect(lambda: self.show_topup_history(0))
        self.ui.actionBenutzeruebersicht.triggered.connect(lambda: self.show_topup_history(1))
        self.ui.actionPreisProKaffee.triggered.connect(self.configure_coffee_price)
        self.ui.actionBeenden.triggered.connect(self.close)
        t = threading.Thread(target=self.terminal)
        t.start()

    def configure_coffee_price(self):
        current_price = float(self.CardReader.credit_setting)
        value, ok = QtWidgets.QInputDialog.getDouble(
            self,
            "Preis pro Kaffee",
            "Bitte Preis pro Kaffee eingeben:",
            current_price,
            0.01,
            100.0,
            2,
        )

        if not ok:
            return

        new_price = float(value)
        self.CardReader.credit_setting = new_price
        terminal_config["value_1"] = new_price
        self.ui.value_1.setText(str(new_price) + " pro Kaffee")

        if self.ui.value_1.isChecked():
            self.CardReader.setValue()

        self.CardReader.output("Preis pro Kaffee gesetzt auf " + str(new_price))

    def apply_modern_theme(self):
        self.setWindowTitle("NFC Writer")
        self.setStyleSheet(
            """
            QMainWindow {
                background-color: #f4f7fb;
            }
            QWidget {
                color: #1f2937;
                font-family: Segoe UI;
                font-size: 12pt;
            }
            QGroupBox {
                border: 1px solid #d8e0ea;
                border-radius: 10px;
                margin-top: 8px;
                padding-top: 10px;
                background-color: #ffffff;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 4px;
                color: #4b5563;
                font-weight: 600;
            }
            QLabel {
                color: #111827;
            }
            QLabel#SystemOutput, QLabel#UserID, QLabel#Credit_1 {
                border: 1px solid #d8e0ea;
                border-radius: 8px;
                padding: 8px;
                background-color: #f8fafc;
            }
            QPushButton {
                background-color: #0f766e;
                color: #ffffff;
                border: none;
                border-radius: 8px;
                padding: 7px 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #0b5f59;
            }
            QPushButton:pressed {
                background-color: #094c47;
            }
            QRadioButton {
                spacing: 8px;
            }
            QRadioButton::indicator {
                width: 16px;
                height: 16px;
            }
            QSpinBox {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 6px;
                background-color: #ffffff;
            }
            QMenuBar {
                background-color: #ffffff;
                border-bottom: 1px solid #d8e0ea;
            }
            QStatusBar {
                background-color: #ffffff;
                border-top: 1px solid #d8e0ea;
            }
            """
        )

    def update_spin_roll(self):
        self.CardReader.value = self.ui.Update.value()

    def closeEvent(self, event):
        event.accept()

    def update_ui(self):
        self.ensure_card_name_for_current_card()

        card_name = str(self.CardReader.ActiveCardIdName)
        if card_name == unknown_txt:
            card_name = "unbekannt"

        self.ui.UserID.setText(
            "Card ID: " + str(self.CardReader.ActiveCardId) + " (" + card_name + ")"
        )
        self.ui.Credit_1.setText(str(self.CardReader.ActiveCardCredit_1))
        self.ui.SystemOutput.setText(str(self.CardReader.system_output))

        if str(self.CardReader.system_output) == "Connection Active":
            self.ui.SystemOutput.setStyleSheet("background-color: green")
        elif str(self.CardReader.system_output) == "Hardware not found - connected?":
            self.ui.SystemOutput.setStyleSheet("background-color: red")
        else:
            self.ui.SystemOutput.setStyleSheet("background-color: none")

        if self.CardReader.show_reset:
            self.ui.Reset_Credit_1.setText("Initialize")
        else:
            self.ui.Reset_Credit_1.setText("Reset Page")

    def ensure_card_name_for_current_card(self):
        card_id = str(self.CardReader.ActiveCardId)

        if card_id == unknown_txt or card_id == "0":
            self.last_prompted_card_id = None
            return

        stored_name = self.CardReader.get_card_name(card_id)
        if stored_name is not None and stored_name.strip() != "":
            self.CardReader.ActiveCardIdName = stored_name
            self.last_prompted_card_id = None
            return

        if self.last_prompted_card_id == card_id:
            return

        self.last_prompted_card_id = card_id
        name, ok = QtWidgets.QInputDialog.getText(
            self,
            "Neue Karte erkannt",
            "Bitte einen Namen fuer Karte " + card_id + " eingeben:",
        )

        if ok and name.strip() != "":
            clean_name = name.strip()
            self.CardReader.set_card_name(card_id, clean_name)
            self.CardReader.ActiveCardIdName = clean_name
            self.CardReader.output("Card name saved: " + clean_name)

    def show_topup_history(self, start_tab=0):
        current_card = str(self.CardReader.ActiveCardId)
        use_current_card = current_card not in ("", unknown_txt, "0")
        rows = self.CardReader.get_topups(card_id=current_card if use_current_card else None, limit=500)
        user_rows = self.CardReader.get_user_credit_overview(limit=500)

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Historie und Benutzeruebersicht")
        dialog.resize(900, 500)
        layout = QtWidgets.QVBoxLayout(dialog)

        info_text = "Historie und letzter absoluter Creditstand"
        if use_current_card:
            info_text = "Zeige Aufladungen fuer Karte " + current_card + " plus Benutzeruebersicht"
        info = QtWidgets.QLabel(info_text)
        layout.addWidget(info)

        tabs = QtWidgets.QTabWidget(dialog)
        layout.addWidget(tabs)

        history_tab = QtWidgets.QWidget()
        history_layout = QtWidgets.QVBoxLayout(history_tab)
        history_table = QtWidgets.QTableWidget(history_tab)
        history_table.setColumnCount(6)
        history_table.setHorizontalHeaderLabels(["Card ID", "Name", "Betrag", "Guthaben danach", "Aufladeart", "Zeitpunkt"])
        history_table.setRowCount(len(rows))

        for row_idx, row in enumerate(rows):
            card_id, card_name, amount, credit_after, topup_type, created_at = row
            history_table.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(str(card_id)))
            history_table.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(str(card_name or "unbekannt")))
            history_table.setItem(row_idx, 2, QtWidgets.QTableWidgetItem(str(amount)))
            history_table.setItem(row_idx, 3, QtWidgets.QTableWidgetItem(str(credit_after)))
            history_table.setItem(row_idx, 4, QtWidgets.QTableWidgetItem(str(topup_type or "Normal")))
            history_table.setItem(row_idx, 5, QtWidgets.QTableWidgetItem(str(created_at)))

        history_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        history_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        history_table.setAlternatingRowColors(True)
        history_table.horizontalHeader().setStretchLastSection(True)
        history_layout.addWidget(history_table)
        tabs.addTab(history_tab, "Aufladungs-Historie")

        users_tab = QtWidgets.QWidget()
        users_layout = QtWidgets.QVBoxLayout(users_tab)
        users_table = QtWidgets.QTableWidget(users_tab)
        users_table.setColumnCount(4)
        users_table.setHorizontalHeaderLabels(["Card ID", "Name", "Letzter absoluter Credit", "Zuletzt aktualisiert"])
        users_table.setRowCount(len(user_rows))

        for row_idx, row in enumerate(user_rows):
            card_id, card_name, credit_after, created_at = row
            users_table.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(str(card_id)))
            users_table.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(str(card_name or "unbekannt")))
            users_table.setItem(row_idx, 2, QtWidgets.QTableWidgetItem("-" if credit_after is None else str(credit_after)))
            users_table.setItem(row_idx, 3, QtWidgets.QTableWidgetItem("-" if created_at is None else str(created_at)))

        users_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        users_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        users_table.setAlternatingRowColors(True)
        users_table.horizontalHeader().setStretchLastSection(True)
        users_layout.addWidget(users_table)
        tabs.addTab(users_tab, "Benutzeruebersicht")
        tabs.setCurrentIndex(1 if int(start_tab) == 1 else 0)

        button_row = QtWidgets.QHBoxLayout()
        export_button = QtWidgets.QPushButton("Aktuellen Tab als CSV exportieren")
        close_button = QtWidgets.QPushButton("Schliessen")
        button_row.addWidget(export_button)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def export_history():
            is_history_tab = tabs.currentIndex() == 0

            if is_history_tab:
                default_name = "topup_history.csv"
                if use_current_card:
                    default_name = "topup_history_" + current_card + ".csv"
            else:
                default_name = "user_credit_overview.csv"

            file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                dialog,
                "Historie exportieren",
                str(Path(__file__).resolve().parent / default_name),
                "CSV Dateien (*.csv)",
            )

            if not file_path:
                return

            with open(file_path, "w", newline="", encoding="utf-8") as csv_file:
                writer = csv.writer(csv_file, delimiter=";")
                if is_history_tab:
                    writer.writerow(["card_id", "card_name", "amount", "credit_after", "topup_type", "created_at"])
                    for topup_row in rows:
                        writer.writerow(topup_row)
                else:
                    writer.writerow(["card_id", "card_name", "latest_credit_after", "updated_at"])
                    for user_row in user_rows:
                        writer.writerow(user_row)

            QtWidgets.QMessageBox.information(dialog, "Export", "Historie exportiert nach:\n" + file_path)

        export_button.clicked.connect(export_history)
        close_button.clicked.connect(dialog.accept)
        dialog.exec_()

    def terminal(self):
        self.CardReader.run()

def main():
    app = QtWidgets.QApplication(sys.argv)
    application = ApplicationWindow()
    application.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
