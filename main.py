from PyQt5 import QtWidgets, QtGui
from pathlib import Path
from config import terminal_config, save_terminal_config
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
        self.CardReader.credit_setting_2 = float(terminal_config.get("value_2", 0.3))
        self.CardReader.active_credit_setting = float(self.CardReader.credit_setting)
        self.CardReader.last_serial_port = str(terminal_config.get("last_serial_port", "") or "")

        self.ui.value_1.setText(str(self.CardReader.credit_setting) + " pro Kaffee (Tarif 1)")
        self.ui.value_2.setText(str(self.CardReader.credit_setting_2) + " pro Kaffee (Tarif 2)")
        self.ui.value_service.setText(str(terminal_config["service"]))
        self.ui.UpdateButton.setText("Aufladen")
        self.ui.value_1.clicked.connect(self.CardReader.setValue)
        self.ui.value_2.clicked.connect(self.CardReader.setValue2)
        self.ui.value_service.clicked.connect(self.CardReader.setValueService)
        self.ui.Reset_Credit_1.clicked.connect(self.CardReader.reset)
        self.ui.Update.valueChanged.connect(self.update_spin_roll)
        self.CardReader.UpdateUi.connect(self.update_ui)
        self.ui.UpdateButton.clicked.connect(self.CardReader.write_to_chip)
        self.ui.actionHistorie.triggered.connect(lambda: self.show_topup_history(0))
        self.ui.actionBenutzeruebersicht.triggered.connect(lambda: self.show_topup_history(1))
        self.ui.actionPreisProKaffee.triggered.connect(self.configure_coffee_price)
        self.ui.actionBeenden.triggered.connect(self.close)

        self._action_mill_logs = QtWidgets.QAction("Mill-Logs anzeigen", self)
        self._action_mill_logs.triggered.connect(self.show_mill_logs)
        self._action_plausibility = QtWidgets.QAction("Plausibilisierung anzeigen", self)
        self._action_plausibility.triggered.connect(lambda: self.show_topup_history(2))
        self._action_reset_local_db = QtWidgets.QAction("Lokale Datenbanktabellen zurücksetzen", self)
        self._action_reset_local_db.triggered.connect(self.reset_local_database_tables)
        self._setup_options_menu()
        self._terminal_thread = threading.Thread(target=self.terminal, daemon=True)
        self._terminal_thread.start()

    def _setup_options_menu(self):
        menubar = self.ui.menubar
        menubar.clear()

        analysis_menu = QtWidgets.QMenu("Analyse", self)
        analysis_menu.addAction(self.ui.actionHistorie)
        analysis_menu.addAction(self.ui.actionBenutzeruebersicht)
        analysis_menu.addAction(self._action_plausibility)
        analysis_menu.addSeparator()
        analysis_menu.addAction(self._action_mill_logs)

        settings_menu = QtWidgets.QMenu("Einstellungen", self)
        settings_menu.addAction(self.ui.actionPreisProKaffee)
        settings_menu.addSeparator()
        settings_menu.addAction(self._action_reset_local_db)

        menubar.addMenu(analysis_menu)
        menubar.addMenu(settings_menu)
        menubar.addAction(self.ui.actionBeenden)

    def configure_coffee_price(self):
        current_price_1 = float(self.CardReader.credit_setting)
        current_price_2 = float(self.CardReader.credit_setting_2)

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Preise pro Kaffee")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        tarif1_spin = QtWidgets.QDoubleSpinBox(dialog)
        tarif1_spin.setDecimals(2)
        tarif1_spin.setRange(0.01, 100.0)
        tarif1_spin.setSingleStep(0.05)
        tarif1_spin.setValue(current_price_1)

        tarif2_spin = QtWidgets.QDoubleSpinBox(dialog)
        tarif2_spin.setDecimals(2)
        tarif2_spin.setRange(0.01, 100.0)
        tarif2_spin.setSingleStep(0.05)
        tarif2_spin.setValue(current_price_2)

        form.addRow("Tarif 1 (pro Kaffee):", tarif1_spin)
        form.addRow("Tarif 2 (pro Kaffee):", tarif2_spin)
        layout.addLayout(form)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        new_price_1 = float(tarif1_spin.value())
        new_price_2 = float(tarif2_spin.value())
        self.CardReader.credit_setting = new_price_1
        self.CardReader.credit_setting_2 = new_price_2
        terminal_config["value_1"] = new_price_1
        terminal_config["value_2"] = new_price_2
        self.ui.value_1.setText(str(new_price_1) + " pro Kaffee (Tarif 1)")
        self.ui.value_2.setText(str(new_price_2) + " pro Kaffee (Tarif 2)")

        if self.ui.value_1.isChecked():
            self.CardReader.setValue()
        elif self.ui.value_2.isChecked():
            self.CardReader.setValue2()

        self.CardReader.output(
            "Preise gesetzt: Tarif 1 = " + str(new_price_1) + ", Tarif 2 = " + str(new_price_2)
        )

    def reset_local_database_tables(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Lokale Datenbanktabellen zurücksetzen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(
            QtWidgets.QLabel(
                "Wähle die lokalen Tabellen aus, die geleert werden sollen:",
                dialog,
            )
        )

        table_options = [
            ("cards", "Kartenstammdaten"),
            ("topups", "Aufladungen"),
            ("mill_consumption", "Mill-Logs (lokal)"),
            ("mill_resets", "Mill-Reset-Marker"),
        ]

        checkboxes = {}
        for table_name, label in table_options:
            cb = QtWidgets.QCheckBox(label, dialog)
            cb.setChecked(False)
            layout.addWidget(cb)
            checkboxes[table_name] = cb

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        selected_tables = [name for name, cb in checkboxes.items() if cb.isChecked()]
        if len(selected_tables) == 0:
            QtWidgets.QMessageBox.information(
                self,
                "Keine Auswahl",
                "Es wurde keine Tabelle ausgewählt.",
            )
            return

        confirm_text = "Folgende Tabellen wirklich leeren?\n\n" + "\n".join(selected_tables)
        reply = QtWidgets.QMessageBox.question(
            self,
            "Zurücksetzen bestätigen",
            confirm_text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        try:
            deleted_counts = self.CardReader.reset_local_tables(selected_tables)
        except Exception as err:
            QtWidgets.QMessageBox.critical(
                self,
                "Fehler",
                "Tabellen konnten nicht zurückgesetzt werden:\n" + str(err),
            )
            return

        lines = []
        for table_name, label in table_options:
            if table_name in deleted_counts:
                lines.append(label + ": " + str(deleted_counts.get(table_name, 0)) + " Einträge entfernt")

        self.CardReader.output("Lokale DB zurückgesetzt: " + ", ".join(selected_tables))
        QtWidgets.QMessageBox.information(
            self,
            "Zurücksetzen abgeschlossen",
            "\n".join(lines) if len(lines) > 0 else "Keine Einträge entfernt.",
        )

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
        try:
            terminal_config["value_1"] = float(self.CardReader.credit_setting)
            terminal_config["value_2"] = float(self.CardReader.credit_setting_2)
            terminal_config["last_serial_port"] = str(self.CardReader.last_serial_port or "")
            save_terminal_config(terminal_config)
        except Exception:
            # Closing should not be blocked by config persistence errors.
            pass

        try:
            self.CardReader.shutdown()
            if hasattr(self, "_terminal_thread") and self._terminal_thread.is_alive():
                self._terminal_thread.join(timeout=1.5)
        except Exception:
            pass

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

    @staticmethod
    def _plausibility_headers():
        return [
            "Card ID",
            "Name",
            "Reset",
            "Aufladungen",
            "Credit +",
            "Rekonstruierter Credit",
            "Mill Netto",
            "Mill letzter Credit",
            "Diff @ Import",
            "Status",
            "Hinweis",
            "Mill Import",
        ]

    @staticmethod
    def _apply_plausibility_row_style(table, row_idx, status):
        bg_color = None
        fg_color = QtGui.QColor("#111827")
        if status == "Plausibel":
            bg_color = QtGui.QColor("#dcfce7")
            fg_color = QtGui.QColor("#166534")
        elif status == "Abweichung":
            bg_color = QtGui.QColor("#fee2e2")
            fg_color = QtGui.QColor("#b91c1c")
        elif status == "Offen":
            bg_color = QtGui.QColor("#ffedd5")
            fg_color = QtGui.QColor("#9a3412")

        if bg_color is None:
            return

        for col_idx in range(table.columnCount()):
            item = table.item(row_idx, col_idx)
            if item is not None:
                item.setBackground(bg_color)
                item.setForeground(fg_color)

    def _populate_plausibility_table(self, table, data):
        table.setRowCount(len(data))
        for row_idx, row in enumerate(data):
            table.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(str(row[0])))
            table.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(str(row[1] or "unbekannt")))
            table.setItem(row_idx, 2, QtWidgets.QTableWidgetItem(str(row[2])))
            table.setItem(row_idx, 3, QtWidgets.QTableWidgetItem(str(row[3])))
            table.setItem(row_idx, 4, QtWidgets.QTableWidgetItem(str(row[4])))
            table.setItem(row_idx, 5, QtWidgets.QTableWidgetItem("-" if row[5] is None else str(row[5])))
            table.setItem(row_idx, 6, QtWidgets.QTableWidgetItem(str(row[6])))
            table.setItem(row_idx, 7, QtWidgets.QTableWidgetItem("-" if row[7] is None else str(row[7])))
            table.setItem(row_idx, 8, QtWidgets.QTableWidgetItem("-" if row[8] is None else str(row[8])))
            table.setItem(row_idx, 9, QtWidgets.QTableWidgetItem(str(row[9])))
            table.setItem(row_idx, 10, QtWidgets.QTableWidgetItem(str(row[10])))
            table.setItem(row_idx, 11, QtWidgets.QTableWidgetItem(str(row[13])))

            self._apply_plausibility_row_style(table, row_idx, str(row[9]))

    @staticmethod
    def _mill_plausibility_hint_text(reset_at_text):
        return (
            "Plausibilisierung seit letztem Mill-Reset ("
            + str(reset_at_text)
            + "): Rekonstruktion verlorener Credits + Erkennung von Langzeit-Drift"
        )

    @staticmethod
    def _populate_mill_logs_table(table, data):
        table.setRowCount(len(data))
        for row_idx, row in enumerate(data):
            # row: batch_id, card_id, card_name, uid_hex, credits_debited, refunds_given, net_consumption, latest_credit, imported_at
            table.setItem(row_idx, 0, QtWidgets.QTableWidgetItem(str(row[1])))
            table.setItem(row_idx, 1, QtWidgets.QTableWidgetItem(str(row[2] or "unbekannt")))
            table.setItem(row_idx, 2, QtWidgets.QTableWidgetItem("-" if row[7] is None else str(row[7])))
            table.setItem(row_idx, 3, QtWidgets.QTableWidgetItem(str(row[4])))
            table.setItem(row_idx, 4, QtWidgets.QTableWidgetItem(str(row[5])))
            table.setItem(row_idx, 5, QtWidgets.QTableWidgetItem(str(row[6])))
            table.setItem(row_idx, 6, QtWidgets.QTableWidgetItem(str(row[8])))
            table.setItem(row_idx, 7, QtWidgets.QTableWidgetItem(str(row[0])))

    def _format_mill_fetch_status(self, imported_count, reason):
        reason_ui = self.CardReader.humanize_mill_message(reason)
        if "HTTP-1" in reason:
            reason_ui = reason + " (MillControl API nicht erreichbar - bitte MillControl/AP prüfen)"

        if int(imported_count) > 0:
            return (
                "Status: Import erfolgreich. " + str(imported_count) + " Einträge importiert.",
                "success",
            )

        if reason:
            msg = "Status: Kein Import. Grund: " + reason_ui
            lower_reason = reason.lower()
            if "keine neuen mill-logs" in lower_reason or "keine einträge" in lower_reason:
                return msg, "warn"
            kind = "error" if ("ERROR" in reason or "Fehler" in reason or "fehl" in lower_reason) else "warn"
            return msg, kind

        return "Status: Kein Import. Keine neuen Einträge empfangen.", "warn"

    def _format_mill_reset_status(self, reason, reset_reply):
        reason_ui = self.CardReader.humanize_mill_message(reason)
        if "HTTP-1" in reason:
            reason_ui = reason + " (MillControl API nicht erreichbar - bitte MillControl/AP prüfen)"

        if reason:
            msg = "Status: Zurücksetzen abgeschlossen. Abrufgrund: " + reason_ui
            lower_reason = reason.lower()
            if "keine neuen mill-logs" in lower_reason or "keine einträge" in lower_reason:
                return msg, "warn"
            kind = "error" if ("ERROR" in reason or "Fehler" in reason or "fehl" in lower_reason) else "warn"
            return msg, kind

        return (
            "Status: Zurücksetzen abgeschlossen (Antwort: " + (reset_reply if reset_reply else "-") + ").",
            "success",
        )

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
        plausibility_rows = self.CardReader.get_mill_plausibility(card_id=current_card if use_current_card else None, limit=500)
        latest_reset = self.CardReader.get_latest_mill_reset()

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Historie und Benutzeruebersicht")
        dialog.resize(900, 500)
        layout = QtWidgets.QVBoxLayout(dialog)

        info_text = "Historie und letzter absoluter Creditstand"
        if use_current_card:
            info_text = "Zeige Aufladungen fuer Karte " + current_card + " plus Benutzeruebersicht"
        if latest_reset is not None:
            info_text += " | Letzter Mill-Reset: " + str(latest_reset[0])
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

        plausibility_tab = QtWidgets.QWidget()
        plausibility_layout = QtWidgets.QVBoxLayout(plausibility_tab)
        plausibility_info = QtWidgets.QLabel(
            "Plausibilisierung seit letztem Mill-Reset: asynchrone Einzelabweichungen sind normal; Fokus auf Rekonstruktion und Langzeit-Drift"
        )
        plausibility_layout.addWidget(plausibility_info)
        plausibility_table = QtWidgets.QTableWidget(plausibility_tab)
        plausibility_table.setColumnCount(12)
        plausibility_table.setHorizontalHeaderLabels(self._plausibility_headers())
        plausibility_table.setRowCount(len(plausibility_rows))
        self._populate_plausibility_table(plausibility_table, plausibility_rows)

        plausibility_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        plausibility_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        plausibility_table.setAlternatingRowColors(True)
        plausibility_table.horizontalHeader().setStretchLastSection(True)
        plausibility_layout.addWidget(plausibility_table)
        tabs.addTab(plausibility_tab, "Mill-Plausibilisierung")
        idx = int(start_tab)
        if idx < 0 or idx > 2:
            idx = 0
        tabs.setCurrentIndex(idx)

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
            elif tabs.currentIndex() == 1:
                default_name = "user_credit_overview.csv"
            else:
                default_name = "mill_plausibility.csv"
                if use_current_card:
                    default_name = "mill_plausibility_" + current_card + ".csv"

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
                if tabs.currentIndex() == 0:
                    writer.writerow(["card_id", "card_name", "amount", "credit_after", "topup_type", "created_at"])
                    for topup_row in rows:
                        writer.writerow(topup_row)
                elif tabs.currentIndex() == 1:
                    writer.writerow(["card_id", "card_name", "latest_credit_after", "updated_at"])
                    for user_row in user_rows:
                        writer.writerow(user_row)
                else:
                    writer.writerow([
                        "card_id",
                        "card_name",
                        "reset_at",
                        "topup_count_since_reset",
                        "topup_credit_delta_sum",
                        "reconstructed_credit",
                        "mill_net_consumption",
                        "mill_latest_credit",
                        "diff_at_import",
                        "status",
                        "note",
                        "first_topup_at",
                        "last_topup_at",
                        "mill_imported_at",
                        "mill_batch_id",
                        "reset_response",
                    ])
                    for plausibility_row in plausibility_rows:
                        writer.writerow(plausibility_row)

            QtWidgets.QMessageBox.information(dialog, "Export", "Historie exportiert nach:\n" + file_path)

        export_button.clicked.connect(export_history)
        close_button.clicked.connect(dialog.accept)
        dialog.exec_()

    def show_mill_logs(self):
        rows = self.CardReader.get_mill_consumption(limit=1000)
        plausibility_rows = self.CardReader.get_mill_plausibility(limit=1000)
        latest_reset = self.CardReader.get_latest_mill_reset()

        class _MillLogSignals(QtCore.QObject):
            fetched = QtCore.pyqtSignal(list, list, str, str, str)
            reset_done = QtCore.pyqtSignal(list, list, str, str, str)

        signals = _MillLogSignals()

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Mill-Logs")
        dialog.resize(860, 520)
        layout = QtWidgets.QVBoxLayout(dialog)

        tabs = QtWidgets.QTabWidget(dialog)
        layout.addWidget(tabs)

        logs_tab = QtWidgets.QWidget(dialog)
        logs_layout = QtWidgets.QVBoxLayout(logs_tab)
        table = QtWidgets.QTableWidget(logs_tab)
        table.setColumnCount(8)
        table.setHorizontalHeaderLabels(
            ["Karte ID", "Name", "Letzter Credit", "Abbuchungen", "Rückerstattungen", "Nettoverbrauch", "Import", "Batch"]
        )
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)
        logs_layout.addWidget(table)
        tabs.addTab(logs_tab, "Mill-Logs")

        plausibility_tab = QtWidgets.QWidget(dialog)
        plausibility_layout = QtWidgets.QVBoxLayout(plausibility_tab)
        plausibility_hint = QtWidgets.QLabel(plausibility_tab)
        plausibility_layout.addWidget(plausibility_hint)

        plausibility_table = QtWidgets.QTableWidget(plausibility_tab)
        plausibility_table.setColumnCount(12)
        plausibility_table.setHorizontalHeaderLabels(self._plausibility_headers())
        plausibility_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        plausibility_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        plausibility_table.setAlternatingRowColors(True)
        plausibility_table.horizontalHeader().setStretchLastSection(True)
        plausibility_layout.addWidget(plausibility_table)
        tabs.addTab(plausibility_tab, "Plausibilisierung")

        status_label = QtWidgets.QLabel(dialog)
        status_label.setStyleSheet("color: #374151;")
        layout.addWidget(status_label)

        progress_bar = QtWidgets.QProgressBar(dialog)
        progress_bar.setRange(0, 0)
        progress_bar.setTextVisible(False)
        progress_bar.setMaximumHeight(10)
        progress_bar.hide()
        layout.addWidget(progress_bar)

        def set_status(text, kind="info"):
            color = "#374151"
            if kind == "success":
                color = "#166534"
            elif kind == "warn":
                color = "#9a3412"
            elif kind == "error":
                color = "#b91c1c"
            status_label.setStyleSheet("color: " + color + ";")
            status_label.setText(text)

        def set_busy(is_running):
            progress_bar.setVisible(is_running)
            fetch_button.setEnabled(not is_running)
            reset_button.setEnabled(not is_running)

        def reset_text(reset_row):
            if reset_row is None:
                return "-"
            return str(reset_row[0])

        def apply_tables(log_rows, plaus_rows, reset_at_text):
            self._populate_mill_logs_table(table, log_rows)
            plausibility_hint.setText(self._mill_plausibility_hint_text(reset_at_text))
            self._populate_plausibility_table(plausibility_table, plaus_rows)

        apply_tables(rows, plausibility_rows, reset_text(latest_reset))
        set_status("Status: Bereit. " + str(len(rows)) + " Einträge in der lokalen Tabelle.", "info")

        # Buttons
        button_row = QtWidgets.QHBoxLayout()

        fetch_button = QtWidgets.QPushButton("Abrufen")
        reset_button = QtWidgets.QPushButton("Zurücksetzen")
        close_button = QtWidgets.QPushButton("Schliessen")
        button_row.addWidget(fetch_button)
        button_row.addWidget(reset_button)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def do_fetch():
            set_busy(True)
            set_status("Status: Abruf läuft...", "info")
            threading.Thread(target=_fetch_worker, daemon=True).start()

        def _fetch_worker():
            imported = self.CardReader.fetch_mill_logs()
            new_rows = self.CardReader.get_mill_consumption(limit=1000)
            new_plausibility_rows = self.CardReader.get_mill_plausibility(limit=1000)
            new_reset = self.CardReader.get_latest_mill_reset()
            reason = str(getattr(self.CardReader, "last_mill_error", "") or "")
            msg, kind = self._format_mill_fetch_status(len(imported), reason)
            signals.fetched.emit(new_rows, new_plausibility_rows, reset_text(new_reset), msg, kind)

        def do_reset():
            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Zurücksetzen bestätigen",
                "Logs auf MillControl werden zurückgesetzt. Fortfahren?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return
            set_busy(True)
            set_status("Status: Zurücksetzen läuft...", "info")
            threading.Thread(target=_reset_worker, daemon=True).start()

        def _reset_worker():
            self.CardReader.reset_mill_logs()
            new_rows = self.CardReader.get_mill_consumption(limit=1000)
            new_plausibility_rows = self.CardReader.get_mill_plausibility(limit=1000)
            new_reset = self.CardReader.get_latest_mill_reset()
            reset_reply = self.CardReader.humanize_mill_message(str(self.CardReader.system_output or ""))
            reason = str(getattr(self.CardReader, "last_mill_error", "") or "")
            msg, kind = self._format_mill_reset_status(reason, reset_reply)
            signals.reset_done.emit(new_rows, new_plausibility_rows, reset_text(new_reset), msg, kind)

        def on_fetched(data, plaus_data, reset_at_text, message, kind):
            apply_tables(data, plaus_data, reset_at_text)
            set_status(message, kind)
            set_busy(False)

        def on_reset_done(data, plaus_data, reset_at_text, message, kind):
            apply_tables(data, plaus_data, reset_at_text)
            set_status(message, kind)
            set_busy(False)

        signals.fetched.connect(on_fetched)
        signals.reset_done.connect(on_reset_done)

        fetch_button.clicked.connect(do_fetch)
        reset_button.clicked.connect(do_reset)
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
