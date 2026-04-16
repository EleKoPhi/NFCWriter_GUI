from PyQt5 import QtWidgets, QtGui, QtCore
from pathlib import Path
from config import terminal_config, save_terminal_config
from terminal import *
from GUI import *

import sys
import os
import threading
import csv


# ──────────────────────────────────────────────────────────────────────────────
# Sortable / filterable table helpers
# ──────────────────────────────────────────────────────────────────────────────

class _NumericSortProxy(QtCore.QSortFilterProxyModel):
    """Proxy model that sorts numerically when possible, otherwise alphabetically."""

    def lessThan(self, left, right):
        left_data = left.data(QtCore.Qt.DisplayRole)
        right_data = right.data(QtCore.Qt.DisplayRole)
        try:
            return float(left_data) < float(right_data)
        except (ValueError, TypeError):
            return str(left_data or "").lower() < str(right_data or "").lower()


def _make_item(text, tooltip=None):
    """Create a non-editable QStandardItem."""
    item = QtGui.QStandardItem(str(text))
    item.setEditable(False)
    if tooltip:
        item.setToolTip(str(tooltip))
    return item


def _make_filter_row(placeholder="Suchen…"):
    """Return (QHBoxLayout, QLineEdit) for a search bar above a table."""
    row = QtWidgets.QHBoxLayout()
    lbl = QtWidgets.QLabel("Suche:")
    lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
    edit = QtWidgets.QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setClearButtonEnabled(True)
    row.addWidget(lbl)
    row.addWidget(edit)
    return row, edit


def _make_table_view():
    """Return a configured QTableView."""
    view = QtWidgets.QTableView()
    view.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    view.setAlternatingRowColors(True)
    view.setSortingEnabled(True)
    view.horizontalHeader().setStretchLastSection(True)
    view.verticalHeader().setVisible(False)
    view.setShowGrid(True)
    return view


def _make_proxy(model):
    """Create a case-insensitive all-column numeric-aware sort proxy."""
    proxy = _NumericSortProxy()
    proxy.setSourceModel(model)
    proxy.setFilterCaseSensitivity(QtCore.Qt.CaseInsensitive)
    proxy.setFilterKeyColumn(-1)
    return proxy


# ──────────────────────────────────────────────────────────────────────────────
# Main application window
# ──────────────────────────────────────────────────────────────────────────────

class ApplicationWindow(QtWidgets.QMainWindow):
    closeApp = pyqtSignal()

    def __init__(self):
        self.name = 0
        self.last_prompted_card_id = None
        super(ApplicationWindow, self).__init__()

        self.ui = Ui_UpdateGUI()
        self.ui.setupUi(self)
        self.apply_modern_theme()

        # Card status label (added below UserID in the Karte group)
        self.lbl_card_status = QtWidgets.QLabel("Keine Karte erkannt")
        self.lbl_card_status.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_card_status.setObjectName("lbl_card_status")
        self.lbl_card_status.setStyleSheet(
            "background-color: #e5e7eb; color: #6b7280; border-radius: 6px; padding: 4px 8px;"
        )
        self.ui.UserInformation.addWidget(self.lbl_card_status, 1, 0)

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

        # QActions for menus
        self._action_analyse = QtWidgets.QAction("Analyse && Logs…", self)
        self._action_analyse.triggered.connect(self.show_analyse_window)
        self._action_reset_mill = QtWidgets.QAction("Mill-Logs zurücksetzen (Fräse)…", self)
        self._action_reset_mill.triggered.connect(self.reset_mill_logs_action)
        self._action_delete_old_readings = QtWidgets.QAction("Alte Auslesungen löschen…", self)
        self._action_delete_old_readings.triggered.connect(self.delete_old_mill_readings)
        self._action_reset_local_db = QtWidgets.QAction("Lokale Daten zurücksetzen…", self)
        self._action_reset_local_db.triggered.connect(self.reset_local_database_tables)
        self._setup_options_menu()

        # Auto-reconnect: every 5 s, runs connect attempt in background thread
        self._reconnect_active = False
        self._reconnect_timer = QtCore.QTimer(self)
        self._reconnect_timer.timeout.connect(self._try_reconnect)
        self._reconnect_timer.start(5000)

        self._terminal_thread = threading.Thread(target=self.terminal, daemon=True)
        self._terminal_thread.start()
        self._refresh_action_states()

    # ──────────────────────────────────────────────────────────────────────────
    # Menu
    # ──────────────────────────────────────────────────────────────────────────

    def _setup_options_menu(self):
        menubar = self.ui.menubar
        menubar.clear()

        # "Analyse & Logs" as a direct menu bar entry
        self._action_analyse.setText("\U0001F4CA  Analyse && Logs\u2026")
        menubar.addAction(self._action_analyse)

        # "Beenden" as a direct menu bar entry
        self.ui.actionBeenden.setText("\u2715  Beenden")
        menubar.addAction(self.ui.actionBeenden)

        # Gear button pinned to the top-right corner of the menu bar
        gear_btn = QtWidgets.QToolButton(menubar)
        gear_btn.setText("\u2699")
        gear_btn.setToolTip("Einstellungen")
        gear_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        gear_btn.setStyleSheet(
            "QToolButton {"
            "  font-size: 15pt; background: transparent; border: none;"
            "  padding: 0px 8px; color: #6b7280;"
            "}"
            "QToolButton:hover { background-color: #e5f0f0; border-radius: 4px; }"
            "QToolButton::menu-indicator { image: none; }"
        )

        settings_menu = QtWidgets.QMenu(gear_btn)
        settings_menu.addAction(self.ui.actionPreisProKaffee)
        settings_menu.addSeparator()
        settings_menu.addAction(self._action_reset_mill)
        settings_menu.addAction(self._action_delete_old_readings)
        settings_menu.addSeparator()
        settings_menu.addAction(self._action_reset_local_db)
        gear_btn.setMenu(settings_menu)
        menubar.setCornerWidget(gear_btn, QtCore.Qt.TopRightCorner)

        self.ui.actionPreisProKaffee.triggered.connect(self.configure_coffee_price)
        self.ui.actionBeenden.triggered.connect(self.close)

    # ──────────────────────────────────────────────────────────────────────────
    # Coffee theme
    # ──────────────────────────────────────────────────────────────────────────

    def apply_modern_theme(self):
        self.setWindowTitle("\u2615 NFC-Kartenleser")
        self.setStyleSheet("""
            QMainWindow {
                background-color: #f4f7fb;
            }
            QWidget {
                color: #1f2937;
                font-family: Segoe UI;
                font-size: 12pt;
                background-color: #f4f7fb;
            }
            QDialog {
                background-color: #f4f7fb;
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
                font-size: 11pt;
            }
            QLabel {
                color: #111827;
                background-color: transparent;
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
                padding: 5px 10px;
                font-weight: 600;
                font-size: 10pt;
            }
            QPushButton:hover {
                background-color: #0b5f59;
            }
            QPushButton:pressed {
                background-color: #094c47;
            }
            QPushButton:disabled {
                background-color: #9ca3af;
                color: #f3f4f6;
            }
            QRadioButton {
                spacing: 8px;
                background-color: transparent;
                color: #1f2937;
                font-size: 10pt;
            }
            QRadioButton::indicator {
                width: 15px;
                height: 15px;
            }
            QSpinBox, QDoubleSpinBox {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 4px 6px;
                background-color: #ffffff;
                font-size: 10pt;
            }
            QComboBox {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 4px 6px;
                background-color: #ffffff;
                font-size: 10pt;
            }
            QComboBox::drop-down {
                border: none;
                padding-right: 6px;
            }
            QLineEdit {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 4px 8px;
                background-color: #ffffff;
                font-size: 10pt;
            }
            QMenuBar {
                background-color: #ffffff;
                border-bottom: 1px solid #d8e0ea;
                font-size: 11pt;
            }
            QMenuBar::item {
                background-color: transparent;
                color: #1f2937;
                padding: 4px 10px;
            }
            QMenuBar::item:selected {
                background-color: #e5f0f0;
                border-radius: 4px;
            }
            QMenu {
                background-color: #ffffff;
                border: 1px solid #d8e0ea;
                color: #1f2937;
                font-size: 10pt;
            }
            QMenu::item {
                padding: 5px 22px;
            }
            QMenu::item:selected {
                background-color: #0f766e;
                color: #ffffff;
            }
            QMenu::separator {
                height: 1px;
                background: #d8e0ea;
                margin: 3px 6px;
            }
            QStatusBar {
                background-color: #ffffff;
                border-top: 1px solid #d8e0ea;
                font-size: 10pt;
            }
            QTabWidget::pane {
                border: 1px solid #d8e0ea;
                border-radius: 6px;
                background-color: #ffffff;
                top: -1px;
            }
            QTabBar::tab {
                background-color: #e5f0f0;
                color: #0f766e;
                border: 1px solid #d8e0ea;
                border-bottom: none;
                border-radius: 6px 6px 0 0;
                padding: 5px 14px;
                margin-right: 2px;
                font-weight: 600;
                font-size: 10pt;
            }
            QTabBar::tab:selected {
                background-color: #0f766e;
                color: #ffffff;
            }
            QTabBar::tab:hover:!selected {
                background-color: #ccebe8;
            }
            QTableView, QTableWidget {
                border: 1px solid #d8e0ea;
                gridline-color: #e5eaf0;
                background-color: #ffffff;
                alternate-background-color: #f8fafc;
                selection-background-color: #0f766e;
                selection-color: #ffffff;
                font-size: 10pt;
            }
            QHeaderView::section {
                background-color: #0f766e;
                color: #ffffff;
                padding: 5px 8px;
                border: none;
                border-right: 1px solid #0b5f59;
                font-weight: 700;
                font-size: 10pt;
            }
            QHeaderView::section:hover {
                background-color: #0b5f59;
            }
            QProgressBar {
                border: 1px solid #d8e0ea;
                border-radius: 4px;
                background-color: #f4f7fb;
            }
            QProgressBar::chunk {
                background-color: #0f766e;
                border-radius: 3px;
            }
            QScrollBar:vertical {
                background: #f4f7fb;
                width: 12px;
                margin: 0;
                border-radius: 6px;
            }
            QScrollBar::handle:vertical {
                background: #cbd5e1;
                border-radius: 6px;
                min-height: 24px;
            }
            QScrollBar::handle:vertical:hover {
                background: #0f766e;
            }
            QScrollBar:horizontal {
                background: #f4f7fb;
                height: 12px;
                border-radius: 6px;
            }
            QScrollBar::handle:horizontal {
                background: #cbd5e1;
                border-radius: 6px;
                min-width: 24px;
            }
            QCheckBox {
                spacing: 8px;
                background-color: transparent;
                color: #1f2937;
                font-size: 10pt;
            }
            QCheckBox::indicator {
                width: 15px;
                height: 15px;
                border: 1px solid #cbd5e1;
                border-radius: 3px;
                background-color: #ffffff;
            }
            QCheckBox::indicator:checked {
                background-color: #0f766e;
                border-color: #0f766e;
            }
            QScrollArea {
                border: 1px solid #d8e0ea;
                border-radius: 6px;
                background-color: #ffffff;
            }
            QDialogButtonBox QPushButton {
                min-width: 72px;
            }
        """)

    # ──────────────────────────────────────────────────────────────────────────
    # Auto-reconnect
    # ──────────────────────────────────────────────────────────────────────────

    def _try_reconnect(self):
        if not self.CardReader.hardware_connected and not self._reconnect_active:
            self._reconnect_active = True
            threading.Thread(target=self._reconnect_thread, daemon=True).start()

    def _reconnect_thread(self):
        try:
            connected = self.CardReader.connect_to_hardware()
            if connected and not self.CardReader.is_running:
                self.CardReader.is_running = True
                if not self._terminal_thread.is_alive():
                    self._terminal_thread = threading.Thread(target=self.terminal, daemon=True)
                    self._terminal_thread.start()
            self.CardReader.UpdateUi.emit()
        finally:
            self._reconnect_active = False

    # ──────────────────────────────────────────────────────────────────────────
    # UI updates
    # ──────────────────────────────────────────────────────────────────────────

    def update_spin_roll(self):
        self.CardReader.value = self.ui.Update.value()

    def _refresh_action_states(self):
        has_card = bool(
            self.CardReader.hardware_connected
            and self.CardReader.card_is_present
            and str(self.CardReader.ActiveCardId) not in ("", unknown_txt, "0")
            and str(getattr(self.CardReader, "ActiveCardUidHex", "") or "") != ""
        )
        is_idle = bool(self.CardReader.is_checking)

        self.ui.UpdateButton.setEnabled(has_card and is_idle)
        self.ui.Reset_Credit_1.setEnabled(has_card and is_idle)
        self.ui.Update.setEnabled(has_card and is_idle)

    def update_ui(self):
        self.ensure_card_name_for_current_card()

        card_name = str(self.CardReader.ActiveCardIdName)
        if card_name == unknown_txt:
            card_name = "unbekannt"

        self.ui.UserID.setText(
            "Karten-ID: " + str(self.CardReader.ActiveCardId) + "  (" + card_name + ")"
        )
        self.ui.Credit_1.setText(str(self.CardReader.ActiveCardCredit_1))
        self.ui.SystemOutput.setText(str(self.CardReader.system_output))

        conn_output = str(self.CardReader.system_output)
        if conn_output == "Connection Active":
            self.ui.SystemOutput.setStyleSheet("background-color: green")
        elif conn_output == "Hardware not found - connected?":
            self.ui.SystemOutput.setStyleSheet("background-color: red")
        else:
            self.ui.SystemOutput.setStyleSheet("background-color: none")

        # Card presence indicator
        if self.CardReader.card_is_present:
            self.lbl_card_status.setText("\u2615  Karte in Reichweite")
            self.lbl_card_status.setStyleSheet(
                "background-color: #dcfce7; color: #166534; "
                "border: 1px solid #86efac; border-radius: 6px; "
                "padding: 4px 8px; font-weight: 600; font-size: 10pt;"
            )
        else:
            self.lbl_card_status.setText("Keine Karte erkannt")
            self.lbl_card_status.setStyleSheet(
                "background-color: #e5e7eb; color: #6b7280; "
                "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
            )

        if self.CardReader.show_reset:
            self.ui.Reset_Credit_1.setText("Page initialisieren")
        else:
            self.ui.Reset_Credit_1.setText("Page zurücksetzen")

        self._refresh_action_states()

    # ──────────────────────────────────────────────────────────────────────────
    # Settings dialogs
    # ──────────────────────────────────────────────────────────────────────────

    def configure_coffee_price(self):
        current_price_1 = float(self.CardReader.credit_setting)
        current_price_2 = float(self.CardReader.credit_setting_2)

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("\u2615 Preise pro Kaffee")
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

    def reset_mill_logs_action(self):
        """Reset logs on MillControl — moved to Einstellungen menu."""
        reply = QtWidgets.QMessageBox.question(
            self,
            "Mill-Logs zurücksetzen",
            "Logs auf MillControl werden zurückgesetzt.\nFortfahren?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        class _Sig(QtCore.QObject):
            done = QtCore.pyqtSignal(str, str)

        sig = _Sig(self)

        def _worker():
            self.CardReader.reset_mill_logs()
            reset_reply = self.CardReader.humanize_mill_message(
                str(self.CardReader.system_output or "")
            )
            reason = str(getattr(self.CardReader, "last_mill_error", "") or "")
            msg, kind = self._format_mill_reset_status(reason, reset_reply)
            sig.done.emit(msg, kind)

        def _on_done(msg, _):
            QtWidgets.QMessageBox.information(self, "Mill-Logs zurückgesetzt", msg)

        sig.done.connect(_on_done)
        threading.Thread(target=_worker, daemon=True).start()

    def delete_old_mill_readings(self):
        """Dialog to delete old mill log batches, grouped by month."""
        batches = self.CardReader.get_mill_batches()
        if not batches:
            QtWidgets.QMessageBox.information(
                self, "Keine Auslesungen",
                "Es sind keine gespeicherten Auslesungen vorhanden."
            )
            return

        _month_names = {
            1: "Januar", 2: "Februar", 3: "März", 4: "April",
            5: "Mai", 6: "Juni", 7: "Juli", 8: "August",
            9: "September", 10: "Oktober", 11: "November", 12: "Dezember",
        }

        # Group batches by YYYY-MM
        from collections import OrderedDict
        months_ordered = OrderedDict()
        for batch_id, imported_at in batches:
            month_key = str(imported_at)[:7]  # "YYYY-MM"
            months_ordered.setdefault(month_key, []).append((batch_id, imported_at))

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Auslesungen löschen")
        dialog.setModal(True)
        dialog.resize(540, 460)

        layout = QtWidgets.QVBoxLayout(dialog)
        lbl = QtWidgets.QLabel("Monate zum Löschen auswählen:")
        lbl.setStyleSheet("font-weight: 600;")
        layout.addWidget(lbl)

        scroll = QtWidgets.QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        inner = QtWidgets.QWidget()
        inner_layout = QtWidgets.QVBoxLayout(inner)
        inner_layout.setSpacing(6)

        month_checkboxes = {}  # month_key → (QCheckBox, [(batch_id, imported_at)])
        for month_key in sorted(months_ordered.keys(), reverse=True):
            batch_list = months_ordered[month_key]
            try:
                year, mo = int(month_key[:4]), int(month_key[5:7])
                month_label = _month_names.get(mo, month_key[5:7]) + " " + str(year)
            except ValueError:
                month_label = month_key
            count = len(batch_list)
            cb_text = month_label + "  –  " + str(count) + " Auslesung(en)"
            cb = QtWidgets.QCheckBox(cb_text, inner)
            cb.setStyleSheet("font-weight: 600; font-size: 10pt;")
            inner_layout.addWidget(cb)
            month_checkboxes[month_key] = (cb, batch_list)

        inner_layout.addStretch()
        scroll.setWidget(inner)
        layout.addWidget(scroll)

        all_cbs = [cb for cb, _ in month_checkboxes.values()]
        sel_row = QtWidgets.QHBoxLayout()
        sel_all_btn = QtWidgets.QPushButton("Alle auswählen")
        sel_none_btn = QtWidgets.QPushButton("Keine auswählen")
        sel_all_btn.clicked.connect(lambda: [cb.setChecked(True) for cb in all_cbs])
        sel_none_btn.clicked.connect(lambda: [cb.setChecked(False) for cb in all_cbs])
        sel_row.addWidget(sel_all_btn)
        sel_row.addWidget(sel_none_btn)
        sel_row.addStretch()
        layout.addLayout(sel_row)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        selected_batches = []
        selected_months = []
        for month_key, (cb, batch_list) in month_checkboxes.items():
            if cb.isChecked():
                selected_months.append(month_key)
                selected_batches.extend(bid for bid, _ in batch_list)

        if not selected_batches:
            QtWidgets.QMessageBox.information(
                self, "Keine Auswahl", "Es wurde kein Monat ausgewählt."
            )
            return

        reply = QtWidgets.QMessageBox.question(
            self, "Löschen bestätigen",
            str(len(selected_months)) + " Monat(e) mit " + str(len(selected_batches)) +
            " Auslesung(en) wirklich löschen?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        count = self.CardReader.delete_mill_batches(selected_batches)
        QtWidgets.QMessageBox.information(
            self, "Gelöscht",
            str(count) + " Einträge aus " + str(len(selected_batches)) + " Auslesung(en) gelöscht."
        )

    def reset_local_database_tables(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Lokale Daten zurücksetzen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        lbl = QtWidgets.QLabel("Tabellen auswählen, die geleert werden sollen:")
        lbl.setStyleSheet("font-weight: 600;")
        layout.addWidget(lbl)

        table_options = [
            ("cards", "Kartenstammdaten"),
            ("topups", "Aufladungen"),
            ("mill_consumption", "Mill-Auslesungen (lokal)"),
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
        if not selected_tables:
            QtWidgets.QMessageBox.information(
                self, "Keine Auswahl", "Es wurde keine Tabelle ausgewählt."
            )
            return

        confirm_text = "Folgende Tabellen wirklich leeren?\n\n" + "\n".join(selected_tables)
        reply = QtWidgets.QMessageBox.question(
            self, "Zurücksetzen bestätigen", confirm_text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        try:
            deleted_counts = self.CardReader.reset_local_tables(selected_tables)
        except Exception as err:
            QtWidgets.QMessageBox.critical(
                self, "Fehler", "Fehler beim Zurücksetzen:\n" + str(err)
            )
            return

        lines = []
        for table_name, label in table_options:
            if table_name in deleted_counts:
                lines.append(label + ": " + str(deleted_counts.get(table_name, 0)) + " Einträge entfernt")

        self.CardReader.output("Lokale DB zurückgesetzt: " + ", ".join(selected_tables))
        QtWidgets.QMessageBox.information(
            self, "Zurücksetzen abgeschlossen",
            "\n".join(lines) if lines else "Keine Einträge entfernt.",
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Card name prompt
    # ──────────────────────────────────────────────────────────────────────────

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
            "Bitte einen Namen für Karte " + card_id + " eingeben:",
        )

        if ok and name.strip():
            clean_name = name.strip()
            self.CardReader.set_card_name(card_id, clean_name)
            self.CardReader.ActiveCardIdName = clean_name
            self.CardReader.output("Kartenname gespeichert: " + clean_name)

    # ──────────────────────────────────────────────────────────────────────────
    # Status / format helpers
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _plausibility_headers():
        return [
            "Status",
            "Name",
            "Karten-ID",
            "Hinweis",
            "Reset",
            "Auflad.",
            "Delta +",
            "Rekonstr. Guth.",
            "Mill Netto",
            "Mill Guth.",
            "Diff Import",
            "Mill-Import",
        ]

    @staticmethod
    def _plaus_status_colors(status):
        if status == "Plausibel":
            return QtGui.QColor("#dcfce7"), QtGui.QColor("#166534")
        if status == "Abweichung":
            return QtGui.QColor("#fee2e2"), QtGui.QColor("#b91c1c")
        if status == "Offen":
            return QtGui.QColor("#ffedd5"), QtGui.QColor("#9a3412")
        return None, QtGui.QColor("#2c1810")

    @staticmethod
    def _mill_plausibility_hint_text(reset_at_text):
        return (
            "Plausibilisierung seit letztem Mill-Reset ("
            + str(reset_at_text)
            + "): Rekonstruktion von Guthabenständen und Erkennung von Langzeit-Drift"
        )

    def _format_mill_fetch_status(self, imported_count, reason):
        reason_ui = self.CardReader.humanize_mill_message(reason)
        if "HTTP-1" in reason:
            reason_ui = reason + " (MillControl API nicht erreichbar – bitte MillControl/AP prüfen)"

        if int(imported_count) > 0:
            return (
                "Import erfolgreich. " + str(imported_count) + " Einträge importiert.",
                "success",
            )

        if reason:
            msg = "Kein Import. Grund: " + reason_ui
            lower_reason = reason.lower()
            if "keine neuen mill-logs" in lower_reason or "keine einträge" in lower_reason:
                return msg, "warn"
            kind = "error" if ("ERROR" in reason or "fehl" in lower_reason) else "warn"
            return msg, kind

        return "Kein Import. Keine neuen Einträge empfangen.", "warn"

    def _format_mill_reset_status(self, reason, reset_reply):
        reason_ui = self.CardReader.humanize_mill_message(reason)
        if "HTTP-1" in reason:
            reason_ui = reason + " (MillControl API nicht erreichbar)"

        if reason:
            msg = "Zurücksetzen abgeschlossen. Grund: " + reason_ui
            lower_reason = reason.lower()
            if "keine neuen mill-logs" in lower_reason or "keine einträge" in lower_reason:
                return msg, "warn"
            kind = "error" if ("ERROR" in reason or "fehl" in lower_reason) else "warn"
            return msg, kind

        return (
            "Zurücksetzen abgeschlossen (Antwort: " + (reset_reply if reset_reply else "-") + ").",
            "success",
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Unified Analyse window
    # ──────────────────────────────────────────────────────────────────────────

    def show_analyse_window(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("\u2615 Analyse & Logs")
        dialog.resize(1080, 700)
        dialog.setSizeGripEnabled(True)
        layout = QtWidgets.QVBoxLayout(dialog)

        legend_lbl = QtWidgets.QLabel(
            "Legende: Guthaben = Kartenstand, Stand danach = Kartenstand nach einer Aufladung, "
            "Delta + = seit letztem Reset geladene Guthabenpunkte."
        )
        legend_lbl.setStyleSheet(
            "color: #4b5563; font-size: 10pt; background: transparent;"
        )
        legend_lbl.setWordWrap(True)
        layout.addWidget(legend_lbl)

        tabs = QtWidgets.QTabWidget(dialog)
        layout.addWidget(tabs)

        # ── Load data ────────────────────────────────────────────────────────
        current_card = str(self.CardReader.ActiveCardId)
        use_current_card = current_card not in ("", unknown_txt, "0")
        latest_reset = self.CardReader.get_latest_mill_reset()

        user_rows = self.CardReader.get_user_credit_overview(limit=500)
        # Always load all rows; card filter is applied via the proxy/search bar
        topup_rows = self.CardReader.get_topups(limit=500)
        plausibility_rows = self.CardReader.get_mill_plausibility(limit=500)
        batches = self.CardReader.get_mill_batches()
        mill_rows = (
            self.CardReader.get_mill_consumption(batch_id=batches[0][0])
            if batches else []
        )

        # ── Tab 1: Benutzerübersicht ─────────────────────────────────────────
        tab_users = QtWidgets.QWidget()
        tab_users_layout = QtWidgets.QVBoxLayout(tab_users)

        users_filter_banner = QtWidgets.QWidget()
        users_filter_banner.setStyleSheet(
            "background-color: #dbeafe; border: 1px solid #93c5fd; border-radius: 6px;"
        )
        users_banner_row = QtWidgets.QHBoxLayout(users_filter_banner)
        users_banner_row.setContentsMargins(8, 4, 8, 4)
        users_filter_icon = QtWidgets.QLabel("\U0001F4CC")
        users_filter_icon.setStyleSheet("background: transparent; font-size: 11pt;")
        users_filter_lbl = QtWidgets.QLabel()
        users_filter_lbl.setStyleSheet("color: #1d4ed8; font-size: 10pt; background: transparent;")
        users_reset_btn = QtWidgets.QPushButton("Alle anzeigen")
        users_reset_btn.setStyleSheet(
            "background-color: #1d4ed8; color: #fff; font-size: 9pt; padding: 3px 8px; border-radius: 5px;"
        )
        users_banner_row.addWidget(users_filter_icon)
        users_banner_row.addWidget(users_filter_lbl, 1)
        users_banner_row.addWidget(users_reset_btn)
        users_filter_banner.setVisible(False)
        tab_users_layout.addWidget(users_filter_banner)

        filter_row_u, filter_edit_u = _make_filter_row("Name, Karten-ID, Guthaben suchen…")
        tab_users_layout.addLayout(filter_row_u)

        model_users = QtGui.QStandardItemModel()
        model_users.setHorizontalHeaderLabels(
            ["Name", "Karten-ID", "Letztes Guthaben", "Letzte Aktivität", "Typ"]
        )
        for row in user_rows:
            card_id, card_name, credit_after, created_at, topup_type = row
            model_users.appendRow([
                _make_item(card_name or "unbekannt"),
                _make_item(card_id),
                _make_item("-" if credit_after is None else credit_after),
                _make_item("-" if created_at is None else created_at),
                _make_item(topup_type or "-"),
            ])

        proxy_users = _make_proxy(model_users)
        view_users = _make_table_view()
        view_users.setModel(proxy_users)
        view_users.sortByColumn(0, QtCore.Qt.AscendingOrder)

        def _update_users_banner(text):
            if text.strip():
                users_filter_banner.setVisible(True)
                card_name_display = str(self.CardReader.ActiveCardIdName)
                if card_name_display == unknown_txt or card_name_display == "unbekannt":
                    users_filter_lbl.setText('Gefiltert nach: "' + text + '"')
                else:
                    users_filter_lbl.setText(
                        "Gefiltert nach Karte: " + card_name_display + "  (ID: " + text + ")"
                    )
            else:
                users_filter_banner.setVisible(False)

        filter_edit_u.textChanged.connect(proxy_users.setFilterFixedString)
        filter_edit_u.textChanged.connect(_update_users_banner)
        users_reset_btn.clicked.connect(lambda: filter_edit_u.clear())

        if use_current_card:
            filter_edit_u.setText(current_card)

        tab_users_layout.addWidget(view_users)
        tabs.addTab(tab_users, "Benutzerübersicht")

        # ── Tab 2: Aufladehistorie ───────────────────────────────────────────
        tab_hist = QtWidgets.QWidget()
        tab_hist_layout = QtWidgets.QVBoxLayout(tab_hist)

        # Card-filter banner (visible only when pre-filtered)
        hist_filter_banner = QtWidgets.QWidget()
        hist_filter_banner.setStyleSheet(
            "background-color: #dbeafe; border: 1px solid #93c5fd; border-radius: 6px;"
        )
        hist_banner_row = QtWidgets.QHBoxLayout(hist_filter_banner)
        hist_banner_row.setContentsMargins(8, 4, 8, 4)
        hist_filter_icon = QtWidgets.QLabel("\U0001F4CC")
        hist_filter_icon.setStyleSheet("background: transparent; font-size: 11pt;")
        hist_filter_lbl = QtWidgets.QLabel()
        hist_filter_lbl.setStyleSheet("color: #1d4ed8; font-size: 10pt; background: transparent;")
        hist_reset_btn = QtWidgets.QPushButton("Alle anzeigen")
        hist_reset_btn.setStyleSheet(
            "background-color: #1d4ed8; color: #fff; font-size: 9pt; padding: 3px 8px; border-radius: 5px;"
        )
        hist_banner_row.addWidget(hist_filter_icon)
        hist_banner_row.addWidget(hist_filter_lbl, 1)
        hist_banner_row.addWidget(hist_reset_btn)
        hist_filter_banner.setVisible(False)
        tab_hist_layout.addWidget(hist_filter_banner)

        filter_row_h, filter_edit_h = _make_filter_row("Name, Karten-ID, Zeitpunkt suchen…")
        tab_hist_layout.addLayout(filter_row_h)

        model_hist = QtGui.QStandardItemModel()
        model_hist.setHorizontalHeaderLabels(
            ["Name", "Karten-ID", "Betrag", "Stand danach", "Typ", "Zeitpunkt"]
        )
        for row in topup_rows:
            row_card_id, card_name, amount, credit_after, topup_type, created_at = row
            model_hist.appendRow([
                _make_item(card_name or "unbekannt"),
                _make_item(row_card_id),
                _make_item(amount),
                _make_item(credit_after),
                _make_item(topup_type or "Normal"),
                _make_item(created_at),
            ])

        proxy_hist = _make_proxy(model_hist)
        view_hist = _make_table_view()
        view_hist.setModel(proxy_hist)

        def _update_hist_banner(text):
            if text.strip():
                hist_filter_banner.setVisible(True)
                card_name_display = str(self.CardReader.ActiveCardIdName)
                if card_name_display == unknown_txt or card_name_display == "unbekannt":
                    hist_filter_lbl.setText('Gefiltert nach: "' + text + '"')
                else:
                    hist_filter_lbl.setText(
                        "Gefiltert nach Karte: " + card_name_display + "  (ID: " + text + ")"
                    )
            else:
                hist_filter_banner.setVisible(False)

        filter_edit_h.textChanged.connect(proxy_hist.setFilterFixedString)
        filter_edit_h.textChanged.connect(_update_hist_banner)
        hist_reset_btn.clicked.connect(lambda: filter_edit_h.clear())

        # Pre-apply card filter if a card is currently on the reader
        if use_current_card:
            filter_edit_h.setText(current_card)

        tab_hist_layout.addWidget(view_hist)
        tabs.addTab(tab_hist, "Aufladehistorie")

        # ── Tab 3: Mill-Auslesungen ──────────────────────────────────────────
        tab_mill = QtWidgets.QWidget()
        tab_mill_layout = QtWidgets.QVBoxLayout(tab_mill)

        class _MillSig(QtCore.QObject):
            fetched = QtCore.pyqtSignal(list, list, list, str, str)
            progress = QtCore.pyqtSignal(str)

        mill_sig = _MillSig()

        # Batch selector row
        batch_row_layout = QtWidgets.QHBoxLayout()
        batch_lbl = QtWidgets.QLabel("Auslesung:")
        batch_lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
        batch_combo = QtWidgets.QComboBox()
        batch_combo.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred
        )
        fetch_btn = QtWidgets.QPushButton("\u21ba  Abrufen")
        batch_row_layout.addWidget(batch_lbl)
        batch_row_layout.addWidget(batch_combo, 1)
        batch_row_layout.addWidget(fetch_btn)
        tab_mill_layout.addLayout(batch_row_layout)

        def _fill_batch_combo(batch_list, select_first=True):
            batch_combo.blockSignals(True)
            batch_combo.clear()
            for bid, imported_at in batch_list:
                batch_combo.addItem(
                    str(bid) + "   –   " + str(imported_at), userData=str(bid)
                )
            batch_combo.blockSignals(False)
            if select_first and batch_combo.count() > 0:
                batch_combo.setCurrentIndex(0)

        _fill_batch_combo(batches)

        # Card-filter banner for mill tab
        mill_filter_banner = QtWidgets.QWidget()
        mill_filter_banner.setStyleSheet(
            "background-color: #dbeafe; border: 1px solid #93c5fd; border-radius: 6px;"
        )
        mill_banner_row = QtWidgets.QHBoxLayout(mill_filter_banner)
        mill_banner_row.setContentsMargins(8, 4, 8, 4)
        mill_filter_icon = QtWidgets.QLabel("\U0001F4CC")
        mill_filter_icon.setStyleSheet("background: transparent; font-size: 11pt;")
        mill_filter_lbl = QtWidgets.QLabel()
        mill_filter_lbl.setStyleSheet("color: #1d4ed8; font-size: 10pt; background: transparent;")
        mill_filter_reset_btn = QtWidgets.QPushButton("Alle anzeigen")
        mill_filter_reset_btn.setStyleSheet(
            "background-color: #1d4ed8; color: #fff; font-size: 9pt; padding: 3px 8px; border-radius: 5px;"
        )
        mill_banner_row.addWidget(mill_filter_icon)
        mill_banner_row.addWidget(mill_filter_lbl, 1)
        mill_banner_row.addWidget(mill_filter_reset_btn)
        mill_filter_banner.setVisible(False)
        tab_mill_layout.addWidget(mill_filter_banner)

        filter_row_m, filter_edit_m = _make_filter_row("Karten-ID, Name suchen…")
        tab_mill_layout.addLayout(filter_row_m)

        model_mill = QtGui.QStandardItemModel()
        model_mill.setHorizontalHeaderLabels([
            "Karten-ID", "Name", "Mill Guth.",
            "Abbuch.", "Erstatt.", "Netto",
            "Import", "Batch",
        ])

        def _fill_mill_model(rows):
            model_mill.setRowCount(0)
            for row in rows:
                # row: batch_id(0), card_id(1), card_name(2), uid_hex(3),
                #      credits_debited(4), refunds_given(5), net_consumption(6),
                #      latest_credit(7), imported_at(8)
                model_mill.appendRow([
                    _make_item(row[1]),
                    _make_item(row[2] or "unbekannt"),
                    _make_item("-" if row[7] is None else row[7]),
                    _make_item(row[4]),
                    _make_item(row[5]),
                    _make_item(row[6]),
                    _make_item(row[8]),
                    _make_item(row[0]),
                ])

        _fill_mill_model(mill_rows)
        proxy_mill = _make_proxy(model_mill)
        view_mill = _make_table_view()
        view_mill.setModel(proxy_mill)

        def _update_mill_banner(text):
            if text.strip():
                mill_filter_banner.setVisible(True)
                card_name_display = str(self.CardReader.ActiveCardIdName)
                if card_name_display == unknown_txt or card_name_display == "unbekannt":
                    mill_filter_lbl.setText('Gefiltert nach: "' + text + '"')
                else:
                    mill_filter_lbl.setText(
                        "Gefiltert nach Karte: " + card_name_display + "  (ID: " + text + ")"
                    )
            else:
                mill_filter_banner.setVisible(False)

        filter_edit_m.textChanged.connect(proxy_mill.setFilterFixedString)
        filter_edit_m.textChanged.connect(_update_mill_banner)
        mill_filter_reset_btn.clicked.connect(lambda: filter_edit_m.clear())

        if use_current_card:
            filter_edit_m.setText(current_card)

        tab_mill_layout.addWidget(view_mill)

        mill_status_lbl = QtWidgets.QLabel("")
        mill_status_lbl.setStyleSheet("color: #374151; font-size: 10pt; background: transparent;")
        mill_progress = QtWidgets.QProgressBar()
        mill_progress.setRange(0, 0)
        mill_progress.setTextVisible(False)
        mill_progress.setMaximumHeight(8)
        mill_progress.hide()
        tab_mill_layout.addWidget(mill_status_lbl)
        tab_mill_layout.addWidget(mill_progress)
        tabs.addTab(tab_mill, "Mill-Auslesungen")

        def _set_mill_status(text, kind="info"):
            color = {"success": "#166534", "warn": "#9a3412", "error": "#b91c1c"}.get(kind, "#374151")
            mill_status_lbl.setStyleSheet(
                "color: " + color + "; font-size: 10pt; background: transparent;"
            )
            mill_status_lbl.setText(text)

        def _on_batch_changed(index):
            bid = batch_combo.itemData(index)
            if bid:
                _fill_mill_model(self.CardReader.get_mill_consumption(batch_id=bid))

        def _do_fetch():
            fetch_btn.setEnabled(False)
            mill_progress.show()
            _set_mill_status("Abruf wird gestartet…", "info")
            threading.Thread(target=_fetch_worker, daemon=True).start()

        def _fetch_worker():
            imported = self.CardReader.fetch_mill_logs(
                progress=lambda msg: mill_sig.progress.emit(msg)
            )
            new_batches = self.CardReader.get_mill_batches()
            new_mill = (
                self.CardReader.get_mill_consumption(batch_id=new_batches[0][0])
                if new_batches else []
            )
            new_plaus = self.CardReader.get_mill_plausibility(limit=500)
            reason = str(getattr(self.CardReader, "last_mill_error", "") or "")
            msg, kind = self._format_mill_fetch_status(len(imported), reason)
            mill_sig.fetched.emit(new_batches, new_mill, new_plaus, msg, kind)

        def _on_fetched(new_batches, new_mill, new_plaus, msg, kind):
            _fill_batch_combo(new_batches)
            _fill_mill_model(new_mill)
            _fill_plaus_model(new_plaus)
            _set_mill_status(msg, kind)
            mill_progress.hide()
            fetch_btn.setEnabled(True)

        mill_sig.fetched.connect(_on_fetched)
        mill_sig.progress.connect(lambda msg: _set_mill_status(msg, "info"))
        batch_combo.currentIndexChanged.connect(_on_batch_changed)
        fetch_btn.clicked.connect(_do_fetch)

        # ── Tab 4: Plausibilisierung ─────────────────────────────────────────
        tab_plaus = QtWidgets.QWidget()
        tab_plaus_layout = QtWidgets.QVBoxLayout(tab_plaus)

        plaus_info = QtWidgets.QLabel(
            self._mill_plausibility_hint_text(latest_reset[0] if latest_reset else "–")
        )
        plaus_info.setStyleSheet(
            "color: #6b3a2a; font-size: 10pt; font-style: italic; background: transparent;"
        )
        plaus_info.setWordWrap(True)
        tab_plaus_layout.addWidget(plaus_info)

        plaus_filter_banner = QtWidgets.QWidget()
        plaus_filter_banner.setStyleSheet(
            "background-color: #dbeafe; border: 1px solid #93c5fd; border-radius: 6px;"
        )
        plaus_banner_row = QtWidgets.QHBoxLayout(plaus_filter_banner)
        plaus_banner_row.setContentsMargins(8, 4, 8, 4)
        plaus_filter_icon = QtWidgets.QLabel("\U0001F4CC")
        plaus_filter_icon.setStyleSheet("background: transparent; font-size: 11pt;")
        plaus_filter_lbl = QtWidgets.QLabel()
        plaus_filter_lbl.setStyleSheet("color: #1d4ed8; font-size: 10pt; background: transparent;")
        plaus_reset_btn = QtWidgets.QPushButton("Alle anzeigen")
        plaus_reset_btn.setStyleSheet(
            "background-color: #1d4ed8; color: #fff; font-size: 9pt; padding: 3px 8px; border-radius: 5px;"
        )
        plaus_banner_row.addWidget(plaus_filter_icon)
        plaus_banner_row.addWidget(plaus_filter_lbl, 1)
        plaus_banner_row.addWidget(plaus_reset_btn)
        plaus_filter_banner.setVisible(False)
        tab_plaus_layout.addWidget(plaus_filter_banner)

        filter_row_p, filter_edit_p = _make_filter_row("Name, Status, Hinweis suchen…")
        tab_plaus_layout.addLayout(filter_row_p)

        model_plaus = QtGui.QStandardItemModel()
        model_plaus.setHorizontalHeaderLabels(self._plausibility_headers())

        def _plausibility_display_row(row):
            return [
                str(row[9]),
                str(row[1] or "unbekannt"),
                str(row[0]),
                str(row[10]),
                str(row[2]),
                str(row[3]),
                str(row[4]),
                "-" if row[5] is None else str(row[5]),
                str(row[6]),
                "-" if row[7] is None else str(row[7]),
                "-" if row[8] is None else str(row[8]),
                str(row[13]),
            ]

        def _fill_plaus_model(rows):
            model_plaus.setRowCount(0)
            for row in rows:
                # row: 0=card_id, 1=name, 2=reset_at, 3=topup_count,
                #      4=credit_delta, 5=reconstructed, 6=mill_net, 7=mill_latest,
                #      8=diff, 9=status, 10=note, 11=first_topup, 12=last_topup,
                #      13=mill_imported_at, 14=mill_batch_id, 15=reset_response
                status = str(row[9])
                note = str(row[10])
                note_short = note[:70] + ("…" if len(note) > 70 else "")

                bg, fg = self._plaus_status_colors(status)

                def _ci(text, tooltip=None, row_bg=bg, row_fg=fg):
                    item = _make_item(text, tooltip=tooltip)
                    if row_bg is not None:
                        item.setBackground(row_bg)
                        item.setForeground(row_fg)
                    return item

                model_plaus.appendRow([
                    _ci(status),                                              # 0  Status
                    _ci(row[1] or "unbekannt"),                               # 1  Name
                    _ci(row[0]),                                              # 2  Karten-ID
                    _ci(note_short, tooltip=note),                            # 3  Hinweis (Tooltip!)
                    _ci(row[2]),                                              # 4  Reset
                    _ci(row[3]),                                              # 5  Auflad.
                    _ci(row[4]),                                              # 6  Delta +
                    _ci("-" if row[5] is None else row[5]),                   # 7  Rekonstr. Guth.
                    _ci(row[6]),                                              # 8  Mill Netto
                    _ci("-" if row[7] is None else row[7]),                   # 9  Mill Guth.
                    _ci("-" if row[8] is None else row[8]),                   # 10 Diff Import
                    _ci(str(row[13])),                                        # 11 Mill-Import
                ])

        _fill_plaus_model(plausibility_rows)

        proxy_plaus = _make_proxy(model_plaus)
        view_plaus = _make_table_view()
        view_plaus.setModel(proxy_plaus)

        def _update_plaus_banner(text):
            if text.strip():
                plaus_filter_banner.setVisible(True)
                card_name_display = str(self.CardReader.ActiveCardIdName)
                if card_name_display == unknown_txt or card_name_display == "unbekannt":
                    plaus_filter_lbl.setText('Gefiltert nach: "' + text + '"')
                else:
                    plaus_filter_lbl.setText(
                        "Gefiltert nach Karte: " + card_name_display + "  (ID: " + text + ")"
                    )
            else:
                plaus_filter_banner.setVisible(False)

        filter_edit_p.textChanged.connect(proxy_plaus.setFilterFixedString)
        filter_edit_p.textChanged.connect(_update_plaus_banner)
        plaus_reset_btn.clicked.connect(lambda: filter_edit_p.clear())

        if use_current_card:
            filter_edit_p.setText(current_card)

        tab_plaus_layout.addWidget(view_plaus)
        tabs.addTab(tab_plaus, "Plausibilisierung")

        # ── Bottom button row ────────────────────────────────────────────────
        btn_row = QtWidgets.QHBoxLayout()
        export_btn = QtWidgets.QPushButton("Aktuellen Tab als CSV exportieren")
        close_btn = QtWidgets.QPushButton("Schließen")
        btn_row.addWidget(export_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        def _export():
            idx = tabs.currentIndex()
            default_names = [
                "benutzeruebersicht.csv",
                "aufladehistorie.csv",
                "mill_auslesungen.csv",
                "plausibilisierung.csv",
            ]
            file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                dialog, "Exportieren",
                str(Path(__file__).resolve().parent / default_names[idx]),
                "CSV Dateien (*.csv)",
            )
            if not file_path:
                return

            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, delimiter=";")
                if idx == 0:
                    writer.writerow(["name", "karten_id", "letztes_guthaben", "letzte_aktivitaet", "typ"])
                    for row in user_rows:
                        writer.writerow(row)
                elif idx == 1:
                    writer.writerow(["karten_id", "name", "betrag", "stand_danach", "typ", "zeitpunkt"])
                    for row in topup_rows:
                        writer.writerow(row)
                elif idx == 2:
                    writer.writerow([
                        "karten_id", "name", "mill_guthaben",
                        "abbuchungen", "erstattungen", "netto", "import", "batch",
                    ])
                    for r in range(model_mill.rowCount()):
                        writer.writerow([
                            model_mill.item(r, c).text()
                            for c in range(model_mill.columnCount())
                        ])
                else:
                    writer.writerow(self._plausibility_headers())
                    for row in plausibility_rows:
                        writer.writerow(_plausibility_display_row(row))

            QtWidgets.QMessageBox.information(
                dialog, "Export abgeschlossen", "Exportiert nach:\n" + file_path
            )

        export_btn.clicked.connect(_export)
        close_btn.clicked.connect(dialog.accept)
        dialog.exec_()

    # ──────────────────────────────────────────────────────────────────────────
    # Close event
    # ──────────────────────────────────────────────────────────────────────────

    def closeEvent(self, event):
        self._reconnect_timer.stop()
        try:
            terminal_config["value_1"] = float(self.CardReader.credit_setting)
            terminal_config["value_2"] = float(self.CardReader.credit_setting_2)
            terminal_config["last_serial_port"] = str(self.CardReader.last_serial_port or "")
            save_terminal_config(terminal_config)
        except Exception:
            pass

        try:
            self.CardReader.shutdown()
            if hasattr(self, "_terminal_thread") and self._terminal_thread.is_alive():
                self._terminal_thread.join(timeout=1.5)
        except Exception:
            pass

        event.accept()

    # ──────────────────────────────────────────────────────────────────────────
    # Terminal thread
    # ──────────────────────────────────────────────────────────────────────────

    def terminal(self):
        self.CardReader.run()


def main():
    app = QtWidgets.QApplication(sys.argv)
    application = ApplicationWindow()
    application.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()
