from PyQt5 import QtWidgets, QtGui, QtCore
from pathlib import Path
from .config import APP_ROOT, terminal_config, save_terminal_config
from .paypal_import import (
    build_import_note,
    build_transaction_match_keys,
    default_sync_start,
    format_sync_timestamp,
    inspect_paypal_csv_file,
    parse_paypal_csv_file,
    PayPalImportError,
    parse_sync_timestamp,
    paypal_time_now,
    suggest_user_for_transaction,
)
from .terminal import *
from .version import APP_VERSION
from gui.GUI import *

import sys
import os
import threading
import csv
import datetime
import shutil


from .ui_helpers import *
from .ui_helpers import (
    _BackgroundSyncSignals, _NumericSortProxy,
    _make_item, _make_table_widget_item,
    _set_model_headers, _set_table_widget_headers,
    _make_filter_row, _make_table_view, _make_proxy,
    _style_primary_button, _style_secondary_button,
    _make_vertical_separator, _make_espresso_mark_widget,
)
from .dialogs.paypal_dialogs import PayPalDialogsMixin
from .dialogs.accounting_dialogs import AccountingDialogsMixin
from .dialogs.analyse_dialogs import AnalyseDialogsMixin


# ──────────────────────────────────────────────────────────────────────────────
# Main application window
# ──────────────────────────────────────────────────────────────────────────────

class ApplicationWindow(AccountingDialogsMixin, PayPalDialogsMixin, AnalyseDialogsMixin, QtWidgets.QMainWindow):
    closeApp = pyqtSignal()

    def __init__(self):
        self.name = 0
        self.last_prompted_card_id = None
        super(ApplicationWindow, self).__init__()

        self.ui = Ui_UpdateGUI()
        self.ui.setupUi(self)
        self.espresso_mark = _make_espresso_mark_widget(self.ui.gridGroupBox)
        self.ui.gridLayout_4.addWidget(self.espresso_mark, 0, 1, 1, 1, QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        self.ui.gridLayout_4.setColumnStretch(0, 1)
        self.ui.gridLayout_4.setColumnStretch(1, 0)
        self.ui.gridLayout_4.setColumnMinimumWidth(1, 125)
        self.ui.gridLayout_4.setHorizontalSpacing(12)

        # Replace SystemOutput with a mill-fetch button (shown when connected) or status label
        self.btn_mill_fetch = QtWidgets.QPushButton("☕  Mühle abrufen")
        self.btn_mill_fetch.setToolTip("Mill-Auslesungen abrufen und Analyse öffnen")
        self.btn_mill_fetch.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
        )
        self.btn_mill_fetch.setStyleSheet(
            "QPushButton {"
            "  background-color: #f5ede8; color: #6b3a2a; font-weight: 600;"
            "  border: 1px solid #d6b8ac; border-radius: 6px; padding: 10px 24px; font-size: 10pt;"
            "  margin-top: 22px;"
            "}"
            "QPushButton:hover { background-color: #ead9d0; border-color: #b8917f; }"
            "QPushButton:pressed { background-color: #d6b8ac; }"
            "QPushButton:disabled {"
            "  background-color: #f3f4f6; color: #9ca3af;"
            "  border: 1px solid #e5e7eb;"
            "  margin-top: 22px;"
            "}"
        )
        self.btn_mill_fetch.clicked.connect(
            lambda: self.show_analyse_window(initial_tab=2, autostart_fetch=True)
        )
        self.ui.gridLayout_4.addWidget(self.btn_mill_fetch, 0, 0)
        self.ui.SystemOutput.hide()
        self._replace_amount_input_with_double_spinbox()
        self.apply_modern_theme()

        # Card status label (added below UserID in the Karte group)
        self.lbl_card_status = QtWidgets.QLabel("Keine Karte erkannt")
        self.lbl_card_status.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_card_status.setObjectName("lbl_card_status")
        self.lbl_card_status.setStyleSheet(
            "background-color: #e5e7eb; color: #6b7280; border-radius: 6px; padding: 4px 8px;"
        )
        self.ui.UserInformation.addWidget(self.lbl_card_status, 1, 0)
        self.ui.groupBox.setMinimumHeight(190)
        self.ui.UserInformation.setVerticalSpacing(10)
        self.ui.UserID.setWordWrap(False)
        self.ui.UserID.setAlignment(QtCore.Qt.AlignCenter)
        self.ui.UserID.setMinimumHeight(60)
        self.lbl_card_status.setMinimumHeight(34)

        self.lbl_pending_balance = QtWidgets.QLabel("")
        self.lbl_pending_balance.setWordWrap(True)
        self.lbl_pending_balance.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        self.lbl_pending_balance.setOpenExternalLinks(False)
        self.lbl_pending_balance.setStyleSheet(
            "background-color: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; "
            "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
        )
        self.lbl_pending_balance.setMinimumHeight(58)
        self.lbl_pending_balance.hide()
        self.ui.UserInformation.addWidget(self.lbl_pending_balance, 2, 0)
        self.lbl_pending_balance.linkActivated.connect(self._apply_pending_balance_to_input)

        self.CardReader = Terminal()
        self.CardReader.credit_setting = float(terminal_config["value_1"])
        self.CardReader.credit_setting_2 = float(terminal_config.get("value_2", 0.3))
        self.CardReader.active_credit_setting = float(self.CardReader.credit_setting)
        self.CardReader.last_serial_port = str(terminal_config.get("last_serial_port", "") or "")
        self._pending_unloaded_amount = 0.0
        self._pending_unloaded_card_id = ""
        self._pending_balance_applied = False
        self._last_sync_status_text = "Sync: nicht eingerichtet"
        self._setup_status_bar()
        self._configure_amount_input_mode()

        self._update_tariff_button_texts()
        self.ui.value_service.setText(str(terminal_config["service"]))
        self.ui.UpdateButton.setText("Aufladen")
        self.ui.value_1.clicked.connect(self._select_tariff_1)
        self.ui.value_2.clicked.connect(self._select_tariff_2)
        self.ui.value_service.clicked.connect(self._select_service_mode)
        self.ui.Reset_Credit_1.clicked.connect(self.CardReader.reset)
        self.ui.Update.valueChanged.connect(self.update_spin_roll)
        self.CardReader.UpdateUi.connect(self.update_ui)
        self.ui.UpdateButton.clicked.connect(self.perform_topup)

        # QActions for menus
        self._action_analyse = QtWidgets.QAction("Analyse && Logs…", self)
        self._action_analyse.triggered.connect(self.show_analyse_window)
        self._action_accounting = QtWidgets.QAction("Abrechnung…", self)
        self._action_accounting.triggered.connect(self.show_accounting_window)
        self._action_credit_ops = QtWidgets.QAction("Credit-Korrektur / Transfer…", self)
        self._action_credit_ops.triggered.connect(self.show_credit_operations_window)
        self._action_paypal_import = QtWidgets.QAction("PayPal-Zahlungen importieren…", self)
        self._action_paypal_import.triggered.connect(self.show_paypal_import_window)
        self._action_reset_mill = QtWidgets.QAction("Mill-Logs zurücksetzen (Mühle)…", self)
        self._action_reset_mill.triggered.connect(self.reset_mill_logs_action)
        self._action_delete_old_readings = QtWidgets.QAction("Alte Auslesungen löschen…", self)
        self._action_delete_old_readings.triggered.connect(self.delete_old_mill_readings)
        self._action_reset_local_db = QtWidgets.QAction("Lokale Daten zurücksetzen…", self)
        self._action_reset_local_db.triggered.connect(self.reset_local_database_tables)
        self._action_reset_paypal_sync = QtWidgets.QAction("PayPal-Abgleich zurücksetzen…", self)
        self._action_reset_paypal_sync.triggered.connect(self.reset_paypal_sync_action)
        self._action_change_history = QtWidgets.QAction("Änderungshistorie / Undo…", self)
        self._action_change_history.triggered.connect(self.show_change_history_window)
        self._action_sync = QtWidgets.QAction("Synchronisation / Backup…", self)
        self._action_sync.triggered.connect(self.show_sync_window)
        self._setup_options_menu()
        self.resize(self.width(), max(self.height(), 700))
        self.setMinimumHeight(700)
        QtCore.QTimer.singleShot(0, self._sync_window_width_to_menu_bar)

        # Auto-reconnect: every 5 s, runs connect attempt in background thread
        self._reconnect_active = False
        self._reconnect_timer = QtCore.QTimer(self)
        self._reconnect_timer.timeout.connect(self._try_reconnect)
        self._reconnect_timer.start(5000)

        self._background_sync_active = False
        self._background_sync_signals = _BackgroundSyncSignals(self)
        self._background_sync_signals.finished.connect(self._on_background_sync_finished)
        self._background_sync_timer = QtCore.QTimer(self)
        self._background_sync_timer.timeout.connect(lambda: self._start_background_sync("zyklisch"))
        self._configure_background_sync_timer()
        QtCore.QTimer.singleShot(1500, lambda: self._start_background_sync("Start"))

        self._terminal_thread = threading.Thread(target=self.terminal, daemon=True)
        self._terminal_thread.start()
        self._refresh_action_states()

    def showEvent(self, event):
        super(ApplicationWindow, self).showEvent(event)
        QtCore.QTimer.singleShot(0, self._sync_window_width_to_menu_bar)

    def _replace_amount_input_with_double_spinbox(self):
        old_spin = self.ui.Update
        parent = old_spin.parentWidget()
        layout = self.ui.UpdateGrid
        index = layout.indexOf(old_spin)
        row, column, row_span, column_span = layout.getItemPosition(index)

        new_spin = QtWidgets.QDoubleSpinBox(parent)
        new_spin.setObjectName(old_spin.objectName())
        new_spin.setDecimals(2)
        new_spin.setRange(0.0, 10000.0)
        new_spin.setSingleStep(0.5)
        new_spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.PlusMinus)
        new_spin.setAccelerated(True)
        new_spin.setLocale(QtCore.QLocale(QtCore.QLocale.German, QtCore.QLocale.Germany))

        old_value = float(old_spin.value())
        old_enabled = old_spin.isEnabled()
        old_spin.hide()
        layout.removeWidget(old_spin)
        old_spin.deleteLater()

        layout.addWidget(new_spin, row, column, row_span, column_span)
        new_spin.setValue(old_value)
        new_spin.setEnabled(old_enabled)
        self.ui.Update = new_spin

    def _configure_amount_input_mode(self):
        spin = self.ui.Update
        current_value = float(spin.value())
        was_blocked = spin.blockSignals(True)
        try:
            spin.setLocale(QtCore.QLocale(QtCore.QLocale.German, QtCore.QLocale.Germany))
            if self.CardReader.service:
                spin.setDecimals(0)
                spin.setRange(0.0, 255.0)
                spin.setSingleStep(1.0)
                spin.setSuffix(" Credits")
                spin.setValue(round(current_value))
            else:
                spin.setDecimals(2)
                spin.setRange(0.0, 10000.0)
                spin.setSingleStep(0.5)
                spin.setSuffix(" EUR")
                spin.setValue(current_value)
        finally:
            spin.blockSignals(was_blocked)
        self.update_spin_roll()
        self._update_pending_balance_hint()

    def _select_tariff_1(self):
        self.CardReader.setValue()
        self._configure_amount_input_mode()

    def _select_tariff_2(self):
        self.CardReader.setValue2()
        self._configure_amount_input_mode()

    def _select_service_mode(self):
        self.CardReader.setValueService()
        self._configure_amount_input_mode()

    def _update_tariff_button_texts(self):
        self.ui.value_1.setText("Tarif 1: " + self._format_eur(self.CardReader.credit_setting) + "/Kaffee")
        self.ui.value_2.setText("Tarif 2: " + self._format_eur(self.CardReader.credit_setting_2) + "/Kaffee")

    def _make_status_pill(self):
        label = QtWidgets.QLabel("")
        label.setMinimumWidth(150)
        label.setAlignment(QtCore.Qt.AlignCenter)
        label.setStyleSheet(
            "QLabel { background-color: #f3f4f6; color: #374151; "
            "border: 1px solid #d1d5db; border-radius: 5px; padding: 2px 8px; }"
        )
        return label

    def _setup_status_bar(self):
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.setStyleSheet("QStatusBar { background-color: #fffaf3; color: #374151; }")
        self.lbl_status_terminal = self._make_status_pill()
        self.lbl_status_terminal.setFixedWidth(210)
        self.lbl_status_card = self._make_status_pill()
        self.lbl_status_sync = self._make_status_pill()
        self.lbl_status_sync.setMinimumWidth(220)
        bar.addPermanentWidget(self.lbl_status_terminal)
        bar.addPermanentWidget(self.lbl_status_card)
        bar.addPermanentWidget(self.lbl_status_sync)
        self._update_status_bar()

    @staticmethod
    def _status_pill_style(kind="neutral"):
        palette = {
            "ok": ("#dcfce7", "#166534", "#86efac"),
            "warn": ("#fef3c7", "#92400e", "#fde68a"),
            "error": ("#fee2e2", "#b91c1c", "#fecaca"),
            "neutral": ("#f3f4f6", "#374151", "#d1d5db"),
        }
        bg, fg, border = palette.get(kind, palette["neutral"])
        return (
            "QLabel { background-color: "
            + bg
            + "; color: "
            + fg
            + "; border: 1px solid "
            + border
            + "; border-radius: 5px; padding: 2px 8px; }"
        )

    def _update_status_bar(self):
        if not hasattr(self, "lbl_status_terminal"):
            return

        if self.CardReader.hardware_connected:
            self.lbl_status_terminal.setText("Terminal: verbunden")
            self.lbl_status_terminal.setStyleSheet(self._status_pill_style("ok"))
        else:
            sys_out = str(self.CardReader.system_output or "")
            if sys_out.startswith("Connect to:"):
                port = sys_out[len("Connect to:"):].strip()
                self.lbl_status_terminal.setText("Terminal: Suche " + port)
            else:
                self.lbl_status_terminal.setText("Terminal: nicht verbunden")
            self.lbl_status_terminal.setStyleSheet(self._status_pill_style("error"))

        if self.CardReader.card_is_present and str(self.CardReader.ActiveCardId) not in ("", unknown_txt, "0"):
            self.lbl_status_card.setText("Karte: " + str(self.CardReader.ActiveCardId))
            self.lbl_status_card.setStyleSheet(self._status_pill_style("ok"))
        else:
            self.lbl_status_card.setText("Karte: keine")
            self.lbl_status_card.setStyleSheet(self._status_pill_style("neutral"))

        sync_root = str(terminal_config.get("sync_root", "") or "").strip()
        if sync_root == "":
            self.lbl_status_sync.setText("Sync: nicht eingerichtet")
            self.lbl_status_sync.setStyleSheet(self._status_pill_style("neutral"))
        else:
            self.lbl_status_sync.setText(self._last_sync_status_text)
            kind = "ok" if "OK" in self._last_sync_status_text or "abgeschlossen" in self._last_sync_status_text else "warn"
            self.lbl_status_sync.setStyleSheet(self._status_pill_style(kind))

    # ──────────────────────────────────────────────────────────────────────────
    # Menu
    # ──────────────────────────────────────────────────────────────────────────

    def _setup_options_menu(self):
        menubar = self.ui.menubar
        menubar.clear()

        # "Analyse & Logs" as a direct menu bar entry
        self._action_analyse.setText("\U0001F4CA Analyse")
        menubar.addAction(self._action_analyse)

        self._action_accounting.setText("\U0001F4B6 Abrechnung")
        menubar.addAction(self._action_accounting)

        self._action_credit_ops.setText("\U0001F4B3 Credits")
        menubar.addAction(self._action_credit_ops)

        self._action_sync.setText("\U0001F501 Sync")
        menubar.addAction(self._action_sync)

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
        settings_menu.addSection("Konfiguration")
        settings_menu.addAction(self.ui.actionPreisProKaffee)

        settings_menu.addSection("Synchronisation & Sicherung")
        settings_menu.addAction(self._action_sync)
        settings_menu.addAction(self._action_change_history)

        settings_menu.addSection("Mühlen-Wartung")
        settings_menu.addAction(self._action_delete_old_readings)
        settings_menu.addAction(self._action_reset_mill)

        settings_menu.addSection("Zurücksetzen")
        settings_menu.addAction(self._action_reset_paypal_sync)
        settings_menu.addAction(self._action_reset_local_db)
        gear_btn.setMenu(settings_menu)
        menubar.setCornerWidget(gear_btn, QtCore.Qt.TopRightCorner)

        self.ui.actionPreisProKaffee.triggered.connect(self.configure_coffee_price)

    def _sync_window_width_to_menu_bar(self):
        menubar = self.ui.menubar
        metrics = menubar.fontMetrics()
        action_width = 0
        for action in menubar.actions():
            text = str(action.text() or "").replace("&", "")
            action_width += metrics.horizontalAdvance(text) + 36

        corner_widget = menubar.cornerWidget(QtCore.Qt.TopRightCorner)
        corner_width = corner_widget.sizeHint().width() if corner_widget is not None else 0
        frame_width = max(self.minimumSizeHint().width(), self.centralWidget().minimumSizeHint().width())
        target_width = max(frame_width, action_width + corner_width + 40)
        self.setMinimumWidth(target_width)
        if self.width() < target_width:
            self.resize(target_width, self.height())

    def _configure_background_sync_timer(self):
        enabled = bool(terminal_config.get("sync_auto_enabled", True))
        sync_root = str(terminal_config.get("sync_root", "") or "").strip()
        if not enabled or sync_root == "":
            self._background_sync_timer.stop()
            return
        minutes = max(1, int(terminal_config.get("sync_interval_minutes", 10) or 10))
        self._background_sync_timer.start(minutes * 60 * 1000)

    def _start_background_sync(self, reason="zyklisch"):
        if self._background_sync_active:
            return
        if self.CardReader.shutdown_requested:
            return
        if not bool(terminal_config.get("sync_auto_enabled", True)):
            return
        sync_root = str(terminal_config.get("sync_root", "") or "").strip()
        if sync_root == "":
            return

        self._background_sync_active = True

        def _worker():
            try:
                result = self.CardReader.run_background_sync(sync_root)
            except Exception as err:
                result = {
                    "skipped": True,
                    "reason": str(err),
                    "imported_rows": 0,
                    "conflicts": 1,
                    "exported": False,
                    "archived_events": 0,
                }
            self._background_sync_signals.finished.emit(result, str(reason))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_background_sync_finished(self, result, reason):
        self._background_sync_active = False
        if self.CardReader.shutdown_requested:
            return
        if not isinstance(result, dict):
            return
        if result.get("skipped"):
            if str(reason) == "Start":
                self._last_sync_status_text = "Sync: " + str(result.get("reason") or "nicht verfügbar")
                self._update_status_bar()
                self.CardReader.output("AutoSync übersprungen: " + str(result.get("reason") or "nicht verfügbar"))
            return

        imported_rows = int(result.get("imported_rows", 0) or 0)
        exported = bool(result.get("exported", False))
        conflicts = int(result.get("conflicts", 0) or 0)
        archived = int(result.get("archived_events", 0) or 0)
        if imported_rows > 0 or exported or conflicts > 0 or archived > 0 or str(reason) == "Start":
            msg = (
                "AutoSync "
                + str(reason)
                + ": "
                + str(imported_rows)
                + " Zeilen importiert, Export "
                + ("erstellt" if exported else "nicht nötig")
            )
            if conflicts > 0:
                msg += ", " + str(conflicts) + " Konflikte"
            if archived > 0:
                msg += ", " + str(archived) + " Events archiviert"
            self._last_sync_status_text = "Sync: OK"
            self._update_status_bar()
            self.CardReader.output(msg)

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
        if self.CardReader.shutdown_requested:
            return
        if not self.CardReader.hardware_connected and not self._reconnect_active:
            self._reconnect_active = True
            threading.Thread(target=self._reconnect_thread, daemon=True).start()

    def _reconnect_thread(self):
        try:
            if self.CardReader.shutdown_requested:
                return
            connected = self.CardReader.connect_to_hardware()
            if connected and not self.CardReader.is_running and not self.CardReader.shutdown_requested:
                self.CardReader.is_running = True
                if not self._terminal_thread.is_alive():
                    self._terminal_thread = threading.Thread(target=self.terminal, daemon=True)
                    self._terminal_thread.start()
            if not self.CardReader.shutdown_requested:
                self.CardReader.UpdateUi.emit()
        finally:
            self._reconnect_active = False

    # ──────────────────────────────────────────────────────────────────────────
    # UI updates
    # ──────────────────────────────────────────────────────────────────────────

    def update_spin_roll(self):
        self.CardReader.value = self.ui.Update.value()
        if self.CardReader.service:
            self.lbl_pending_balance.hide()

    def _record_ui_history(self, action_label, details=None):
        try:
            self.CardReader.record_ui_history(action_label, details)
        except Exception as err:
            self.CardReader.output("Hinweis: Änderungshistorie konnte nicht gespeichert werden (" + str(err) + ").")

    def _apply_terminal_config_to_runtime(self):
        self.CardReader.credit_setting = float(terminal_config.get("value_1", 0.5))
        self.CardReader.credit_setting_2 = float(terminal_config.get("value_2", 0.3))
        self.CardReader.last_serial_port = str(terminal_config.get("last_serial_port", "") or "")
        self._update_tariff_button_texts()
        self.ui.value_service.setText(str(terminal_config.get("service", "Service")))
        if self.ui.value_1.isChecked():
            self.CardReader.setValue()
        elif self.ui.value_2.isChecked():
            self.CardReader.setValue2()
        elif self.ui.value_service.isChecked():
            self.CardReader.setValueService()
        self._configure_amount_input_mode()

    def _pending_balance_text(self, pending_info):
        current_balance = float(pending_info.get("current_balance") or 0.0)
        pending_eur = float(pending_info.get("unloaded_prepaid_eur") or 0.0)
        loadable_credits = int(pending_info.get("loadable_credits") or 0)
        remainder_eur = float(pending_info.get("remainder_eur") or 0.0)

        if current_balance < -0.009:
            return "Kontostand im Minus: " + self._format_eur(current_balance)

        if pending_eur < 0.01:
            return "Kontostand ausgeglichen. Kein zusätzliches Aufladeguthaben offen."

        parts = ["Noch nicht gelad. Guthaben: " + self._format_eur(pending_eur)]
        if loadable_credits > 0:
            parts.append("reicht für " + str(loadable_credits) + " zusätzliche Credits")
        else:
            parts.append("sammelt sich für die nächste Credit-Aufladung")
        if remainder_eur > 0 and loadable_credits > 0:
            parts.append("Rest danach: " + self._format_eur(remainder_eur))
        return " | ".join(parts)

    def _update_pending_balance_hint(self):
        if not hasattr(self, "CardReader") or not hasattr(self, "lbl_pending_balance"):
            return

        if self.CardReader.service or not self.CardReader.card_is_present:
            self.lbl_pending_balance.hide()
            return

        card_id = str(self.CardReader.ActiveCardId)
        if card_id in ("", unknown_txt, "0"):
            self.lbl_pending_balance.hide()
            return

        pending_info = self.CardReader.get_card_pending_topup_balance(card_id)
        if not pending_info:
            self.lbl_pending_balance.hide()
            return

        current_balance = round(float(pending_info.get("current_balance") or 0.0), 2)
        pending_amount = round(float(pending_info.get("unloaded_prepaid_eur") or 0.0), 2)
        if card_id != self._pending_unloaded_card_id or abs(pending_amount - self._pending_unloaded_amount) >= 0.01:
            self._pending_unloaded_card_id = card_id
            self._pending_unloaded_amount = pending_amount
            self._pending_balance_applied = False

        base_text = self._pending_balance_text(pending_info)
        if current_balance < -0.009:
            self.lbl_pending_balance.setText(base_text)
            self.lbl_pending_balance.setToolTip("Der Nutzer hat aktuell einen negativen Kontostand.")
            self.lbl_pending_balance.setStyleSheet(
                "background-color: #fef2f2; color: #b91c1c; border: 1px solid #fecaca; "
                "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
            )
        elif pending_amount < 0.01:
            self.lbl_pending_balance.setText(base_text)
            self.lbl_pending_balance.setToolTip("Es ist kein zusätzliches, noch nicht geladenes Guthaben offen.")
            self.lbl_pending_balance.setStyleSheet(
                "background-color: #ecfdf5; color: #166534; border: 1px solid #86efac; "
                "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
            )
        elif self._pending_balance_applied:
            self.lbl_pending_balance.setText(base_text + " | bereits in den Aufladebetrag übernommen")
            self.lbl_pending_balance.setToolTip("")
            self.lbl_pending_balance.setStyleSheet(
                "background-color: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; "
                "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
            )
        else:
            self.lbl_pending_balance.setText(
                '<a href="apply_pending" style="color:#1d4ed8; text-decoration:none;">'
                + base_text
                + " | Klick übernimmt den Betrag in die Aufladung</a>"
            )
            self.lbl_pending_balance.setToolTip("Übernimmt das noch nicht geladene Guthaben in die Aufladeeingabe.")
            self.lbl_pending_balance.setStyleSheet(
                "background-color: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; "
                "border-radius: 6px; padding: 4px 8px; font-size: 10pt;"
            )
        self.lbl_pending_balance.show()

    def _apply_pending_balance_to_input(self, _link=None):
        if self.CardReader.service or self._pending_balance_applied or self._pending_unloaded_amount < 0.01:
            return
        self.ui.Update.setValue(round(float(self.ui.Update.value()) + self._pending_unloaded_amount, 2))
        self._pending_balance_applied = True
        self._update_pending_balance_hint()

    @staticmethod
    def _format_eur(value):
        return f"{float(value):.2f}".replace(".", ",") + " EUR"

    @staticmethod
    def _format_size(num_bytes):
        value = float(num_bytes or 0)
        units = ["B", "KB", "MB", "GB"]
        unit = units[0]
        for current in units:
            unit = current
            if value < 1024.0 or current == units[-1]:
                break
            value /= 1024.0
        return f"{value:.1f} {unit}"

    @staticmethod
    def _format_sync_label(value):
        dt = parse_sync_timestamp(value) if isinstance(value, str) else value
        if dt is None:
            return "noch keiner"
        return dt.astimezone().strftime("%d.%m.%Y %H:%M")

    def _current_card_account_settings(self):
        card_id = str(self.CardReader.ActiveCardId)
        if card_id in ("", unknown_txt, "0"):
            return None
        return self.CardReader.get_card_account_settings(card_id)

    def _current_card_snapshot(self):
        card_id = str(self.CardReader.ActiveCardId)
        uid_hex = str(getattr(self.CardReader, "ActiveCardUidHex", "") or "")
        if (
            not self.CardReader.hardware_connected
            or not self.CardReader.card_is_present
            or card_id in ("", unknown_txt, "0")
            or uid_hex == ""
        ):
            return None

        settings = self.CardReader.get_card_account_settings(card_id)
        card_name = str(settings.get("card_name") or self.CardReader.ActiveCardIdName or "unbekannt")
        pricing_tier = str(settings.get("pricing_tier") or PRICE_TIER_1)
        return {
            "card_id": card_id,
            "card_name": card_name,
            "uid_hex": uid_hex,
            "credit": int(self.CardReader.ActiveCardCredit_1),
            "pricing_tier": pricing_tier,
            "price_per_credit": float(self.CardReader.get_price_for_card(card_id)),
        }

    @staticmethod
    def _card_label(snapshot):
        return (
            str(snapshot["card_name"])
            + " (ID: "
            + str(snapshot["card_id"])
            + ", "
            + str(snapshot["pricing_tier"])
            + ", Guthaben: "
            + str(snapshot["credit"])
            + ")"
        )

    def _price_delta_for_credits(self, snapshot, credit_delta):
        return round(float(snapshot["price_per_credit"]) * float(credit_delta), 2)

    def _wait_for_matching_card(self, title, instructions, predicate, timeout_ms=30000):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setModal(True)
        dialog.resize(480, 180)

        layout = QtWidgets.QVBoxLayout(dialog)
        info_lbl = QtWidgets.QLabel(instructions)
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet("font-size: 10pt;")
        layout.addWidget(info_lbl)

        status_lbl = QtWidgets.QLabel("Warte auf Karte…")
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet(
            "background-color: #f8fafc; border: 1px solid #d8e0ea; border-radius: 8px; padding: 10px;"
        )
        layout.addWidget(status_lbl)

        remaining_lbl = QtWidgets.QLabel("")
        remaining_lbl.setStyleSheet("color: #6b7280; font-size: 9pt;")
        layout.addWidget(remaining_lbl)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Cancel, parent=dialog)
        layout.addWidget(buttons)

        result = {"snapshot": None, "cancelled": False, "timed_out": False}
        loop = QtCore.QEventLoop(dialog)
        elapsed = QtCore.QElapsedTimer()
        elapsed.start()
        poll_timer = QtCore.QTimer(dialog)

        def _stop(cancelled=False, timed_out=False):
            result["cancelled"] = bool(cancelled)
            result["timed_out"] = bool(timed_out)
            if poll_timer.isActive():
                poll_timer.stop()
            dialog.hide()
            loop.quit()

        def _poll():
            snapshot = self._current_card_snapshot()
            remaining_ms = max(0, int(timeout_ms) - int(elapsed.elapsed()))
            remaining_lbl.setText("Zeit verbleibend: " + str((remaining_ms + 999) // 1000) + " s")

            if snapshot is None:
                status_lbl.setText("Keine passende Karte erkannt.")
            else:
                status_lbl.setText("Erkannt: " + self._card_label(snapshot))
                if predicate(snapshot):
                    result["snapshot"] = snapshot
                    _stop()
                    return

            if remaining_ms <= 0:
                _stop(timed_out=True)

        buttons.rejected.connect(lambda: _stop(cancelled=True))
        dialog.rejected.connect(lambda: _stop(cancelled=True))
        poll_timer.timeout.connect(_poll)
        poll_timer.start(150)
        dialog.show()
        _poll()
        if result["snapshot"] is None and not result["cancelled"] and not result["timed_out"]:
            loop.exec_()
        elif result["snapshot"] is None and (result["cancelled"] or result["timed_out"]):
            dialog.hide()

        if result["snapshot"] is not None:
            return result["snapshot"]
        if result["timed_out"]:
            QtWidgets.QMessageBox.warning(
                self,
                title,
                "Zeitüberschreitung. Bitte Vorgang erneut starten und die gewünschte Karte auflegen.",
            )
        return None

    def _write_credit_to_specific_card(self, expected_snapshot, new_credit, title, prompt, success_text):
        matched = self._wait_for_matching_card(
            title,
            prompt,
            lambda current: str(current["uid_hex"]) == str(expected_snapshot["uid_hex"]),
        )
        if matched is None:
            return False

        self.CardReader.output(success_text)
        ok = self.CardReader.write_credit_value_safely(expected_snapshot["uid_hex"], new_credit)
        if not ok:
            self.CardReader.output(
                self.CardReader.humanize_terminal_message(self.CardReader.serial_reply) or "Schreiben fehlgeschlagen."
            )
            return False

        if str(self.CardReader.ActiveCardUidHex) == str(expected_snapshot["uid_hex"]):
            self.CardReader.ActiveCardId = str(expected_snapshot["card_id"])
            self.CardReader.ActiveCardIdName = str(expected_snapshot["card_name"])
            self.CardReader.ActiveCardCredit_1 = int(new_credit)
            self.CardReader.UpdateUi.emit()
        return True

    def show_credit_operations_window(self):
        snapshot = self._current_card_snapshot()
        can_operate = snapshot is not None and int(snapshot["credit"]) >= 0

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Credit-Korrektur / Transfer")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(
            "Korrekturen und Überträge bearbeiten nur Karten-Credits. Das Euro-Konto bleibt unverändert."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt;")
        layout.addWidget(intro)

        info_lbl = QtWidgets.QLabel(
            "Aktive Karte: " + (self._card_label(snapshot) if snapshot is not None else "Keine Karte erkannt")
        )
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(
            "background-color: #f8fafc; border: 1px solid #d8e0ea; border-radius: 8px; padding: 10px;"
        )
        layout.addWidget(info_lbl)

        corr_btn = QtWidgets.QPushButton("Credits korrigieren")
        transfer_btn = QtWidgets.QPushButton("Credits übertragen")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_primary_button(corr_btn)
        _style_primary_button(transfer_btn)
        _style_secondary_button(close_btn)
        corr_btn.setEnabled(can_operate)
        transfer_btn.setEnabled(can_operate)

        corr_btn.clicked.connect(lambda: (dialog.accept(), self.start_credit_correction()))
        transfer_btn.clicked.connect(lambda: (dialog.accept(), self.start_credit_transfer()))
        close_btn.clicked.connect(dialog.reject)

        layout.addWidget(corr_btn)
        layout.addWidget(transfer_btn)
        layout.addWidget(close_btn)

        dialog.exec_()

    def start_credit_correction(self):
        snapshot = self._current_card_snapshot()
        if snapshot is None:
            QtWidgets.QMessageBox.information(
                self,
                "Keine Karte erkannt",
                "Bitte zuerst die zu korrigierende Karte auflegen.",
            )
            return
        if int(snapshot["credit"]) < 0:
            QtWidgets.QMessageBox.information(
                self,
                "Karte nicht initialisiert",
                "Die aktive Karte ist noch nicht initialisiert und kann daher nicht korrigiert werden.",
            )
            return

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Credits korrigieren")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        delta_spin = QtWidgets.QSpinBox(dialog)
        delta_spin.setRange(-255, 255)
        delta_spin.setValue(1)

        reason_edit = QtWidgets.QLineEdit(dialog)
        reason_edit.setPlaceholderText("z. B. Fehlbezug an Mühle 2")

        preview_lbl = QtWidgets.QLabel("")
        preview_lbl.setWordWrap(True)
        preview_lbl.setStyleSheet("color: #374151; font-size: 10pt;")

        form.addRow("Karte:", QtWidgets.QLabel(self._card_label(snapshot)))
        form.addRow("Credit-Differenz:", delta_spin)
        form.addRow("Grund:", reason_edit)
        layout.addLayout(form)
        layout.addWidget(preview_lbl)

        hint = QtWidgets.QLabel(
            "Positive Werte erstatten Credits zurück. Negative Werte ziehen Credits manuell ab. Der Euro-Kontostand bleibt dabei unverändert."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6b7280; font-size: 10pt;")
        layout.addWidget(hint)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        def _update_preview():
            delta = int(delta_spin.value())
            preview_lbl.setText(
                "Stand danach: "
                + str(int(snapshot["credit"]) + delta)
                + " Credits"
            )

        delta_spin.valueChanged.connect(_update_preview)
        _update_preview()

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        delta = int(delta_spin.value())
        if delta == 0:
            QtWidgets.QMessageBox.information(self, "Keine Änderung", "Bitte eine Credit-Differenz ungleich 0 eingeben.")
            return

        new_credit = int(snapshot["credit"]) + delta
        if new_credit < 0 or new_credit > 255:
            QtWidgets.QMessageBox.warning(
                self,
                "Ungültiger Zielstand",
                "Der resultierende Kartenstand muss zwischen 0 und 255 Credits liegen.",
            )
            return

        reason = reason_edit.text().strip() or "Manuelle Credit-Korrektur"
        confirm_text = (
            "Korrektur wirklich ausführen?\n\n"
            "Karte: " + self._card_label(snapshot) + "\n"
            "Änderung: " + str(delta) + " Credits\n"
            "Stand danach: " + str(new_credit) + "\n"
            "Grund: " + reason
        )
        reply = QtWidgets.QMessageBox.question(
            self,
            "Korrektur bestätigen",
            confirm_text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        if not self._write_credit_to_specific_card(
            snapshot,
            new_credit,
            "Korrektur ausführen",
            "Bitte dieselbe Karte erneut auflegen, damit die Korrektur geschrieben werden kann.",
            "Schreibe Korrektur auf Karte…",
        ):
            return

        topup_type = "Korrektur +" if delta > 0 else "Korrektur -"
        self.CardReader.log_topup(
            snapshot["card_id"],
            0.0,
            new_credit,
            topup_type,
            credit_delta=delta,
            account_delta=0.0,
            note=reason,
        )
        self.CardReader.output("Korrektur erfolgreich gespeichert.")
        self._record_ui_history(
            "Credits korrigiert",
            snapshot["card_name"] + " (ID: " + snapshot["card_id"] + ") | Delta: " + str(delta) + " | Grund: " + reason,
        )
        self.CardReader.UpdateUi.emit()

    def start_credit_transfer(self):
        source = self._current_card_snapshot()
        if source is None:
            QtWidgets.QMessageBox.information(
                self,
                "Keine Karte erkannt",
                "Bitte zuerst die Quellkarte auflegen.",
            )
            return
        if int(source["credit"]) < 0:
            QtWidgets.QMessageBox.information(
                self,
                "Karte nicht initialisiert",
                "Die Quellkarte ist noch nicht initialisiert.",
            )
            return
        if int(source["credit"]) <= 0:
            QtWidgets.QMessageBox.information(
                self,
                "Nicht genug Guthaben",
                "Die aktive Karte hat kein übertragbares Guthaben.",
            )
            return

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Credits übertragen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        transfer_spin = QtWidgets.QSpinBox(dialog)
        transfer_spin.setRange(1, int(source["credit"]))
        transfer_spin.setValue(1)

        reason_edit = QtWidgets.QLineEdit(dialog)
        reason_edit.setPlaceholderText("optional, z. B. Umbuchung Team")

        preview_lbl = QtWidgets.QLabel("")
        preview_lbl.setWordWrap(True)
        preview_lbl.setStyleSheet("color: #374151; font-size: 10pt;")

        form.addRow("Quelle:", QtWidgets.QLabel(self._card_label(source)))
        form.addRow("Credits:", transfer_spin)
        form.addRow("Notiz:", reason_edit)
        layout.addLayout(form)
        layout.addWidget(preview_lbl)

        hint = QtWidgets.QLabel(
            "Nach dem Bestätigen wird zuerst die Zielkarte eingelesen und danach werden beide Karten nacheinander beschrieben. Das Euro-Konto bleibt unverändert."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6b7280; font-size: 10pt;")
        layout.addWidget(hint)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        def _update_preview():
            credits = int(transfer_spin.value())
            preview_lbl.setText(
                "Quelle danach: "
                + str(int(source["credit"]) - credits)
                + " Credits"
            )

        transfer_spin.valueChanged.connect(_update_preview)
        _update_preview()

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return

        credits = int(transfer_spin.value())
        if credits <= 0:
            return

        target = self._wait_for_matching_card(
            "Zielkarte auflegen",
            "Bitte jetzt die Zielkarte auflegen. Die Zielkarte muss eine andere Karte als die Quelle sein.",
            lambda current: str(current["uid_hex"]) != str(source["uid_hex"]),
        )
        if target is None:
            return

        new_source_credit = int(source["credit"]) - credits
        new_target_credit = int(target["credit"]) + credits
        if new_source_credit < 0 or new_target_credit > 255:
            QtWidgets.QMessageBox.warning(
                self,
                "Übertrag nicht möglich",
                "Die Übertragung würde einen ungültigen Kartenstand erzeugen.",
            )
            return

        reason = reason_edit.text().strip()
        confirm_text = (
            "Übertrag wirklich ausführen?\n\n"
            "Quelle: " + self._card_label(source) + "\n"
            "Ziel: " + self._card_label(target) + "\n"
            "Credits: " + str(credits) + "\n"
            "Notiz: " + (reason or "-")
        )
        reply = QtWidgets.QMessageBox.question(
            self,
            "Übertrag bestätigen",
            confirm_text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        if not self._write_credit_to_specific_card(
            source,
            new_source_credit,
            "Quellkarte schreiben",
            "Bitte die Quellkarte erneut auflegen. Sie wird zuerst belastet.",
            "Belaste Quellkarte…",
        ):
            return

        if not self._write_credit_to_specific_card(
            target,
            new_target_credit,
            "Zielkarte schreiben",
            "Bitte jetzt die Zielkarte erneut auflegen. Danach ist der Übertrag abgeschlossen.",
            "Schreibe Guthaben auf Zielkarte…",
        ):
            rollback_ok = self._write_credit_to_specific_card(
                source,
                int(source["credit"]),
                "Rollback Quellkarte",
                "Die Zielkarte konnte nicht geschrieben werden. Bitte die Quellkarte erneut auflegen, damit der vorherige Stand wiederhergestellt werden kann.",
                "Stelle Quellkarte wieder her…",
            )
            if rollback_ok:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Übertrag abgebrochen",
                    "Die Zielkarte konnte nicht beschrieben werden. Die Quellkarte wurde auf den ursprünglichen Stand zurückgesetzt.",
                )
            else:
                QtWidgets.QMessageBox.critical(
                    self,
                    "Rollback fehlgeschlagen",
                    "Die Zielkarte konnte nicht beschrieben werden und die Quellkarte konnte nicht automatisch zurückgesetzt werden. Bitte manuell prüfen.",
                )
            return

        source_note = "An " + str(target["card_name"]) + " (ID: " + str(target["card_id"]) + ")"
        target_note = "Von " + str(source["card_name"]) + " (ID: " + str(source["card_id"]) + ")"
        if reason:
            source_note += " | " + reason
            target_note += " | " + reason

        self.CardReader.log_topup(
            source["card_id"],
            0.0,
            new_source_credit,
            "Transfer -",
            credit_delta=-credits,
            account_delta=0.0,
            note=source_note,
        )
        self.CardReader.log_topup(
            target["card_id"],
            0.0,
            new_target_credit,
            "Transfer +",
            credit_delta=credits,
            account_delta=0.0,
            note=target_note,
        )
        self.CardReader.output("Übertrag erfolgreich gespeichert.")
        self._record_ui_history(
            "Credits übertragen",
            source["card_name"]
            + " -> "
            + target["card_name"]
            + " | "
            + str(credits)
            + " Credits",
        )
        self.CardReader.UpdateUi.emit()

    def perform_topup(self):
        if self.CardReader.service:
            self.CardReader.write_to_chip("Service")
            return

        card_id = str(self.CardReader.ActiveCardId)
        if card_id in ("", unknown_txt, "0"):
            self.CardReader.output("Keine Karte erkannt. Bitte Karte erneut auflegen.")
            return
        card_uid_hex = str(getattr(self.CardReader, "ActiveCardUidHex", "") or "")
        current_credit = int(self.CardReader.ActiveCardCredit_1)
        if card_uid_hex == "":
            self.CardReader.output("Keine Karten-UID verfügbar. Bitte Karte ruhig erneut auflegen.")
            return

        amount_eur = float(self.ui.Update.value())
        price_per_credit = float(self.CardReader.get_price_for_card(card_id))
        if price_per_credit <= 0:
            QtWidgets.QMessageBox.warning(
                self,
                "Ungültiger Tarif",
                "Für den aktuellen Nutzer ist kein gültiger Tarif hinterlegt.",
            )
            return

        credit_delta = int(amount_eur / price_per_credit)
        if credit_delta <= 0:
            QtWidgets.QMessageBox.warning(
                self,
                "Betrag zu klein",
                "Der eingetragene Betrag reicht für keinen Credit beim zugeordneten Tarif.",
            )
            return

        remainder_eur = round(amount_eur - credit_delta * price_per_credit, 2)
        account_settings = self.CardReader.get_card_account_settings(card_id)
        card_name = str(account_settings.get("card_name") or "unbekannt")
        pricing_tier = str(account_settings.get("pricing_tier") or PRICE_TIER_1)
        new_credit = int(self.CardReader.ActiveCardCredit_1) + int(credit_delta)

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Aufladung bestätigen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        info = QtWidgets.QFormLayout()
        info.addRow("Nutzer:", QtWidgets.QLabel(card_name))
        info.addRow("Karten-ID:", QtWidgets.QLabel(card_id))
        info.addRow("Tarif:", QtWidgets.QLabel(pricing_tier))
        info.addRow("Preis pro Kaffee:", QtWidgets.QLabel(self._format_eur(price_per_credit)))
        info.addRow("Aufladebetrag:", QtWidgets.QLabel(self._format_eur(amount_eur)))
        info.addRow("Credits:", QtWidgets.QLabel(str(credit_delta)))
        info.addRow("Stand danach:", QtWidgets.QLabel(str(new_credit)))
        if remainder_eur > 0:
            lbl_remainder = QtWidgets.QLabel(self._format_eur(remainder_eur) + "  →  als Vorkasse-Guthaben vorgetragen")
            lbl_remainder.setStyleSheet("color: #92400e; font-style: italic;")
            info.addRow("Restbetrag:", lbl_remainder)
        layout.addLayout(info)

        mode_combo = QtWidgets.QComboBox(dialog)
        mode_combo.addItem("Kredit")
        mode_combo.addItem("Vorkasse")
        idx = mode_combo.findText("Kredit")
        if idx >= 0:
            mode_combo.setCurrentIndex(idx)

        mode_hint = QtWidgets.QLabel(
            "Vorkasse erhöht das Euro-Konto. Kredit wird sofort als Schuld in der Abrechnung verbucht. "
            "Vorhandenes Guthaben wird in der Abrechnung automatisch gegengerechnet."
        )
        mode_hint.setWordWrap(True)
        mode_hint.setStyleSheet("color: #6b7280; font-size: 10pt;")

        layout.addWidget(QtWidgets.QLabel("Abrechnungsart:"))
        layout.addWidget(mode_combo)
        layout.addWidget(mode_hint)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        try:
            if dialog.exec_() != QtWidgets.QDialog.Accepted:
                return
            billing_mode = str(mode_combo.currentText())
            latest_card_id = str(self.CardReader.ActiveCardId)
            latest_uid_hex = str(getattr(self.CardReader, "ActiveCardUidHex", "") or "")
            latest_credit = int(self.CardReader.ActiveCardCredit_1)
            if latest_card_id != card_id or latest_uid_hex != card_uid_hex:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Karte gewechselt",
                    "Die aufgelegte Karte hat sich während der Bestätigung geändert. "
                    "Bitte dieselbe Karte erneut auflegen und die Aufladung nochmals starten.",
                )
                return
            ok = self.CardReader.write_topup_with_snapshot(
                card_id,
                latest_uid_hex,
                latest_credit,
                amount_eur,
                billing_mode=billing_mode,
            )
            if ok:
                self.ui.Update.setValue(0.0)
                self._pending_balance_applied = False
            else:
                message = self.CardReader.humanize_terminal_message(
                    getattr(self.CardReader, "serial_reply", "")
                )
                if message == "":
                    message = "Die Karte konnte nicht aufgeladen werden. Bitte Karte ruhig auflegen und erneut versuchen."
                QtWidgets.QMessageBox.warning(self, "Aufladung fehlgeschlagen", message)
        finally:
            self._refresh_action_states()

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

        # Mill-fetch button: visible only when terminal is connected
        if hasattr(self, "btn_mill_fetch"):
            self.btn_mill_fetch.setEnabled(self.CardReader.hardware_connected)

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
            self.lbl_pending_balance.hide()

        self._configure_amount_input_mode()

        if self.CardReader.show_reset:
            self.ui.Reset_Credit_1.setText("Page initialisieren")
        else:
            self.ui.Reset_Credit_1.setText("Page zurücksetzen")

        if self.CardReader.card_is_present and not self.CardReader.service:
            settings = self._current_card_account_settings()
            if settings is not None:
                pricing_tier = str(settings.get("pricing_tier") or PRICE_TIER_1)
                self.ui.value_1.setChecked(pricing_tier == PRICE_TIER_1)
                self.ui.value_2.setChecked(pricing_tier == PRICE_TIER_2)
                self.lbl_card_status.setText(
                    self.lbl_card_status.text() + "  •  " + pricing_tier
                )

        self._update_pending_balance_hint()
        self._refresh_action_states()
        self._update_status_bar()

    # ──────────────────────────────────────────────────────────────────────────
    # Settings dialogs
    # ──────────────────────────────────────────────────────────────────────────

    def reset_paypal_sync_action(self):
        current_value = str(terminal_config.get("paypal_last_sync_at", "") or "")
        reply = QtWidgets.QMessageBox.question(
            self,
            "PayPal-Abgleich zurücksetzen",
            "Der gespeicherte Zeitpunkt des letzten PayPal-Abgleichs wird gelöscht.\n"
            "Damit können alte PayPal-Buchungen erneut vorgeschlagen werden.\n\n"
            "Aktuell: " + self._format_sync_label(current_value) + "\n\n"
            "Fortfahren?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        terminal_config["paypal_last_sync_at"] = ""
        save_terminal_config(terminal_config)
        self._record_ui_history("PayPal-Abgleich zurückgesetzt", "Vorher: " + self._format_sync_label(current_value))
        self.CardReader.output("PayPal-Abgleich zurückgesetzt.")
        self.CardReader.UpdateUi.emit()
        QtWidgets.QMessageBox.information(
            self,
            "PayPal-Abgleich zurückgesetzt",
            "Der zuletzt gespeicherte Abgleich wurde gelöscht.",
        )

    def show_sync_window(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Synchronisation / Backup")
        dialog.resize(860, 620)
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(
            "Mehrere Terminals synchronisieren über einen gemeinsamen Ordner. "
            "Die lokale SQLite-Datenbank bleibt lokal; im Sync-Ordner werden nur einmalig geschriebene JSON-Bundles und Snapshots abgelegt."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(intro)

        form = QtWidgets.QFormLayout()
        terminal_id_edit = QtWidgets.QLineEdit(str(terminal_config.get("terminal_id", "") or self.CardReader.terminal_id))
        terminal_id_edit.setPlaceholderText("z. B. terminal-theke-01")
        sync_root_edit = QtWidgets.QLineEdit(str(terminal_config.get("sync_root", "") or ""))
        browse_btn = QtWidgets.QPushButton("Auswählen…")
        sync_root_row = QtWidgets.QHBoxLayout()
        sync_root_row.addWidget(sync_root_edit, 1)
        sync_root_row.addWidget(browse_btn)

        active_days_spin = QtWidgets.QSpinBox()
        active_days_spin.setRange(1, 365)
        active_days_spin.setValue(int(terminal_config.get("sync_active_event_days", 30) or 30))
        auto_sync_cb = QtWidgets.QCheckBox("AutoSync beim Start und zyklisch im Hintergrund ausführen")
        auto_sync_cb.setChecked(bool(terminal_config.get("sync_auto_enabled", True)))
        interval_spin = QtWidgets.QSpinBox()
        interval_spin.setRange(1, 1440)
        interval_spin.setSuffix(" min")
        interval_spin.setValue(int(terminal_config.get("sync_interval_minutes", 10) or 10))
        daily_keep_spin = QtWidgets.QSpinBox()
        daily_keep_spin.setRange(1, 365)
        daily_keep_spin.setValue(int(terminal_config.get("backup_daily_keep", 7) or 7))
        restore_keep_spin = QtWidgets.QSpinBox()
        restore_keep_spin.setRange(1, 100)
        restore_keep_spin.setValue(int(terminal_config.get("backup_restore_keep", 5) or 5))

        form.addRow("Terminal-ID:", terminal_id_edit)
        form.addRow("Sync-Ordner:", sync_root_row)
        form.addRow("Automatisch:", auto_sync_cb)
        form.addRow("AutoSync-Intervall:", interval_spin)
        form.addRow("Aktive Events behalten (Tage):", active_days_spin)
        form.addRow("Tagesbackups behalten:", daily_keep_spin)
        form.addRow("Sync-/Restore-Backups behalten:", restore_keep_spin)
        layout.addLayout(form)

        status_lbl = QtWidgets.QLabel("")
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet(
            "color: #1f2937; font-size: 10pt; background-color: #eff6ff; "
            "border: 1px solid #bfdbfe; border-radius: 8px; padding: 8px;"
        )
        layout.addWidget(status_lbl)

        result_lbl = QtWidgets.QLabel("")
        result_lbl.setWordWrap(True)
        result_lbl.setStyleSheet("color: #374151; font-size: 10pt; background: transparent;")
        layout.addWidget(result_lbl)

        btn_row = QtWidgets.QHBoxLayout()
        total_sync_btn = QtWidgets.QPushButton("Jetzt synchronisieren")
        bootstrap_btn = QtWidgets.QPushButton("Neues Terminal aus Sync initialisieren")
        backup_btn = QtWidgets.QPushButton("Backup erstellen")
        refresh_btn = QtWidgets.QPushButton("Status aktualisieren")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_secondary_button(close_btn)
        btn_row.addWidget(total_sync_btn)
        btn_row.addWidget(bootstrap_btn)
        btn_row.addWidget(backup_btn)
        btn_row.addWidget(refresh_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        def _save_settings():
            terminal_id = terminal_id_edit.text().strip()
            if terminal_id == "":
                terminal_id = str(self.CardReader.terminal_id)
                terminal_id_edit.setText(terminal_id)
            terminal_config["terminal_id"] = terminal_id
            terminal_config["sync_root"] = sync_root_edit.text().strip()
            terminal_config["sync_auto_enabled"] = bool(auto_sync_cb.isChecked())
            terminal_config["sync_interval_minutes"] = int(interval_spin.value())
            terminal_config["sync_active_event_days"] = int(active_days_spin.value())
            terminal_config["backup_daily_keep"] = int(daily_keep_spin.value())
            terminal_config["backup_restore_keep"] = int(restore_keep_spin.value())
            save_terminal_config(terminal_config)
            self.CardReader.terminal_id = terminal_id
            self._configure_background_sync_timer()

        def _refresh_status():
            _save_settings()
            status = self.CardReader.get_sync_status(sync_root_edit.text().strip())
            available = "erreichbar" if status.get("sync_available") else "nicht erreichbar oder nicht gesetzt"
            counts = status.get("local_counts") if isinstance(status.get("local_counts"), dict) else {}
            count_text = (
                "Karten "
                + str(counts.get("cards", 0))
                + ", Buchungen "
                + str(counts.get("topups", 0))
                + ", Mill-Importe "
                + str(counts.get("mill_consumption", 0))
            )
            status_lbl.setText(
                "Version: "
                + str(APP_VERSION)
                + "\nLokale Datenbank: "
                + str(status.get("db_path") or "-")
                + "\nTerminal-ID: "
                + str(status.get("terminal_id"))
                + "\nSync-Ordner: "
                + available
                + " | "
                + str(status.get("sync_root") or "-")
                + "\nLetzter Import: "
                + (self._format_sync_label(str(status.get("last_import") or "")) if status.get("last_import") else "noch keiner")
                + " | Letzter Export: "
                + (self._format_sync_label(str(status.get("last_export") or "")) if status.get("last_export") else "noch keiner")
                + "\nLetzter GesamtSync: "
                + (self._format_sync_label(str(status.get("last_total_sync") or "")) if status.get("last_total_sync") else "noch keiner")
                + " | Letzter AutoSync: "
                + (self._format_sync_label(str(status.get("last_auto_sync") or "")) if status.get("last_auto_sync") else "noch keiner")
                + "\nLetzter Snapshot: "
                + (self._format_sync_label(str(status.get("latest_snapshot") or "")) if status.get("latest_snapshot") else "noch keiner")
                + " | Letzter Checkpoint: "
                + (self._format_sync_label(str(status.get("latest_checkpoint") or "")) if status.get("latest_checkpoint") else "noch keiner")
                + "\nLokale Daten: "
                + count_text
                + (" (leer)" if status.get("local_data_empty") else "")
                + "\nAktive Events: "
                + str(status.get("active_events", 0))
                + " | Bekannte Terminals: "
                + str(status.get("known_terminals", 0))
                + " | Offene Konflikte: "
                + str(status.get("conflicts", 0))
            )
            bootstrap_btn.setEnabled(bool(status.get("sync_available")) and bool(status.get("latest_snapshot")) and bool(status.get("local_data_empty")))

        def _browse():
            selected = QtWidgets.QFileDialog.getExistingDirectory(
                dialog,
                "Sync-Ordner auswählen",
                sync_root_edit.text().strip() or str(APP_ROOT),
            )
            if selected:
                sync_root_edit.setText(selected)
                _save_settings()
                reply = QtWidgets.QMessageBox.question(
                    dialog,
                    "GesamtSync starten?",
                    "Der Sync-Ordner wurde gespeichert.\n\n"
                    "Soll jetzt ein GesamtSync mit diesem Ordner ausgeführt werden?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.Yes,
                )
                if reply == QtWidgets.QMessageBox.Yes:
                    _run_total_sync()
                else:
                    _refresh_status()

        def _run_total_sync():
            _save_settings()
            if sync_root_edit.text().strip() == "":
                QtWidgets.QMessageBox.warning(dialog, "Sync-Ordner fehlt", "Bitte zuerst einen Sync-Ordner auswählen.")
                return
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                result = self.CardReader.run_total_sync(sync_root_edit.text().strip())
            except Exception as err:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(dialog, "GesamtSync fehlgeschlagen", str(err))
                return
            QtWidgets.QApplication.restoreOverrideCursor()
            result_lbl.setText(
                "GesamtSync abgeschlossen: "
                + str(result.get("imported_rows", 0))
                + " Zeilen importiert, Export "
                + ("erstellt" if result.get("exported") else "nicht nötig")
                + ", "
                + str(result.get("conflicts", 0))
                + " Konflikte, "
                + str(result.get("archived_events", 0))
                + " alte Events archiviert.\nSnapshot: "
                + ("erstellt" if result.get("snapshot_path") else "nicht erstellt")
                + " | Checkpoint: "
                + ("erstellt" if result.get("checkpoint_path") else "nicht erstellt")
                + "\nBackup: "
                + str(result.get("backup_path") or "-")
            )
            self.CardReader.output("GesamtSync abgeschlossen.")
            self._last_sync_status_text = "Sync: abgeschlossen"
            self._update_status_bar()
            self.CardReader.UpdateUi.emit()
            _refresh_status()

        def _bootstrap_from_sync():
            _save_settings()
            if sync_root_edit.text().strip() == "":
                QtWidgets.QMessageBox.warning(dialog, "Sync-Ordner fehlt", "Bitte zuerst einen Sync-Ordner auswählen.")
                return
            status = self.CardReader.get_sync_status(sync_root_edit.text().strip())
            if not status.get("local_data_empty"):
                QtWidgets.QMessageBox.warning(
                    dialog,
                    "Lokale Daten vorhanden",
                    "Diese lokale Datenbank ist nicht leer. Eine Initialisierung aus dem Sync wird deshalb nicht automatisch ausgeführt.",
                )
                return
            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Datenbasis aus Sync übernehmen?",
                "Die lokale Datenbank ist leer.\n\n"
                "Soll die Datenbasis aus dem neuesten Snapshot übernommen werden?\n"
                "Danach werden neuere Sync-Events angewendet.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.Yes,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                result = self.CardReader.bootstrap_from_latest_snapshot(sync_root_edit.text().strip())
            except Exception as err:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(dialog, "Initialisierung fehlgeschlagen", str(err))
                return
            QtWidgets.QApplication.restoreOverrideCursor()
            result_lbl.setText(
                "Neues Terminal initialisiert: Snapshot "
                + str(result.get("snapshot_id") or "-")
                + " vom "
                + (self._format_sync_label(str(result.get("snapshot_created_at") or "")) if result.get("snapshot_created_at") else "-")
                + ", "
                + str(result.get("imported_rows", 0))
                + " neuere Zeilen importiert, "
                + str(result.get("conflicts", 0))
                + " Konflikte.\nBackup: "
                + str(result.get("backup_path") or "-")
            )
            self.CardReader.output("Sync-Snapshot übernommen.")
            self.CardReader.UpdateUi.emit()
            _refresh_status()

        def _create_backup():
            _save_settings()
            try:
                path = self.CardReader.create_local_backup(reason="manual")
            except Exception as err:
                QtWidgets.QMessageBox.warning(dialog, "Backup fehlgeschlagen", str(err))
                return
            result_lbl.setText("Lokales Backup erstellt: " + str(path))
            _refresh_status()

        browse_btn.clicked.connect(_browse)
        refresh_btn.clicked.connect(_refresh_status)
        total_sync_btn.clicked.connect(_run_total_sync)
        bootstrap_btn.clicked.connect(_bootstrap_from_sync)
        backup_btn.clicked.connect(_create_backup)
        close_btn.clicked.connect(lambda: (_save_settings(), dialog.accept()))
        _refresh_status()
        dialog.exec_()

    def show_change_history_window(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Änderungshistorie / Undo")
        dialog.resize(980, 620)
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(
            "Hier können lokale Einstellungen und lokale Buchungsdaten auf einen älteren Stand zurückgesetzt werden. "
            "Physisch bereits beschriebene Karten oder bereits an der Mühle ausgeführte Änderungen werden dadurch nicht automatisch zurückgeschrieben."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(intro)

        stats_lbl = QtWidgets.QLabel("")
        stats_lbl.setWordWrap(True)
        stats_lbl.setStyleSheet("color: #374151; font-size: 10pt;")
        layout.addWidget(stats_lbl)

        filter_row, filter_edit = _make_filter_row("Zeitpunkt, Änderung oder Details suchen…")
        layout.addLayout(filter_row)

        model = QtGui.QStandardItemModel()
        _set_model_headers(model, ["ID", "Zeitpunkt", "Änderung", "Details"])
        proxy = _make_proxy(model)
        view = _make_table_view()
        view.setModel(proxy)
        view.setColumnHidden(0, True)
        view.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        layout.addWidget(view)

        status_lbl = QtWidgets.QLabel("Bitte einen Stand auswählen.")
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet(
            "color: #1f2937; font-size: 10pt; background-color: #eff6ff; "
            "border: 1px solid #bfdbfe; border-radius: 8px; padding: 8px;"
        )
        layout.addWidget(status_lbl)

        btn_row = QtWidgets.QHBoxLayout()
        restore_btn = QtWidgets.QPushButton("Ausgewählten Stand wiederherstellen")
        cleanup_btn = QtWidgets.QPushButton("Historie bereinigen…")
        refresh_btn = QtWidgets.QPushButton("Aktualisieren")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_secondary_button(close_btn)
        btn_row.addWidget(restore_btn)
        btn_row.addWidget(cleanup_btn)
        btn_row.addWidget(refresh_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        def _update_stats():
            stats = self.CardReader.get_ui_history_stats()
            stats_lbl.setText(
                "Stände: "
                + str(stats.get("count", 0))
                + " | Snapshot-Daten: "
                + self._format_size(stats.get("snapshot_bytes", 0))
                + " | Datenbankdatei: "
                + self._format_size(stats.get("db_bytes", 0))
            )

        def _fill_history():
            model.setRowCount(0)
            rows = self.CardReader.get_ui_history(limit=500)
            for row in rows:
                model.appendRow([
                    _make_item(row[0]),
                    _make_item(self._format_sync_label(str(row[1] or ""))),
                    _make_item(row[2] or "-"),
                    _make_item(row[3] or "-"),
                ])
            restore_btn.setEnabled(model.rowCount() > 0)
            if model.rowCount() == 0:
                status_lbl.setText("Noch keine wiederherstellbaren Einträge vorhanden.")
            _update_stats()

        def _selected_history_entry():
            index = view.currentIndex()
            if not index.isValid():
                return None
            source_index = proxy.mapToSource(proxy.index(index.row(), 0))
            history_id_item = model.item(source_index.row(), 0)
            created_item = model.item(source_index.row(), 1)
            action_item = model.item(source_index.row(), 2)
            details_item = model.item(source_index.row(), 3)
            if history_id_item is None:
                return None
            return {
                "id": int(history_id_item.text()),
                "created_at": str(created_item.text() if created_item is not None else ""),
                "action_label": str(action_item.text() if action_item is not None else ""),
                "details_text": str(details_item.text() if details_item is not None else ""),
            }

        def _update_selection_info():
            selected = _selected_history_entry()
            if selected is None:
                status_lbl.setText("Bitte einen Stand auswählen.")
                restore_btn.setEnabled(model.rowCount() > 0)
                return
            restore_btn.setEnabled(True)
            detail_text = selected["details_text"] if selected["details_text"] not in ("", "-") else "Keine Zusatzdetails"
            status_lbl.setText(
                "Ausgewählt: "
                + selected["created_at"]
                + " | "
                + selected["action_label"]
                + " | "
                + detail_text
            )

        def _restore_selected():
            selected = _selected_history_entry()
            if selected is None:
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Keine Auswahl",
                    "Bitte zuerst einen Stand aus der Historie auswählen.",
                )
                return

            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Stand wiederherstellen",
                "Diesen lokalen Stand wirklich wiederherstellen?\n\n"
                "Zeitpunkt: " + selected["created_at"] + "\n"
                "Änderung: " + selected["action_label"] + "\n"
                "Details: " + selected["details_text"] + "\n\n"
                "Hinweis: Bereits physisch beschriebene Karten oder externe Mühlenzustände werden dabei nicht automatisch geändert.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return

            restored = self.CardReader.restore_ui_history(selected["id"])
            if restored is None:
                QtWidgets.QMessageBox.warning(
                    dialog,
                    "Wiederherstellung fehlgeschlagen",
                    "Der ausgewählte Stand konnte nicht wiederhergestellt werden.",
                )
                return

            self._apply_terminal_config_to_runtime()
            self.CardReader.UpdateUi.emit()
            _fill_history()
            _update_selection_info()
            sync_cleanup = restored.get("sync_cleanup") if isinstance(restored, dict) else {}
            cleanup_lines = []
            if isinstance(sync_cleanup, dict):
                closings_removed = list(sync_cleanup.get("closings_removed") or [])
                files_removed = list(sync_cleanup.get("files_removed") or [])
                if closings_removed:
                    cleanup_lines.append(str(len(closings_removed)) + " Abschluss-Datei(en) im Sync-Ordner entfernt")
                if files_removed:
                    cleanup_lines.append(str(len(files_removed)) + " zugehoerige Export-/PayPal-Datei(en) entfernt")
            QtWidgets.QMessageBox.information(
                dialog,
                "Wiederhergestellt",
                "Lokaler Stand vom "
                + self._format_sync_label(restored["created_at"])
                + " wurde wiederhergestellt."
                + ("" if not cleanup_lines else "\n\nSync-Bereinigung:\n" + "\n".join(cleanup_lines)),
            )

        def _cleanup_history():
            keep_last, ok = QtWidgets.QInputDialog.getInt(
                dialog,
                "Historie bereinigen",
                "Wie viele der neuesten Stände sollen behalten werden?",
                100,
                1,
                100000,
                1,
            )
            if not ok:
                return

            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Bereinigung bestätigen",
                "Die älteren Historieneinträge werden entfernt, nur die letzten "
                + str(keep_last)
                + " Stände bleiben erhalten.\n\nFortfahren?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return

            deleted = self.CardReader.prune_ui_history(keep_last=keep_last)
            _fill_history()
            _update_selection_info()
            QtWidgets.QMessageBox.information(
                dialog,
                "Historie bereinigt",
                str(deleted) + " ältere Historieneinträge wurden entfernt.",
            )

        filter_edit.textChanged.connect(proxy.setFilterFixedString)
        cleanup_btn.clicked.connect(_cleanup_history)
        refresh_btn.clicked.connect(_fill_history)
        restore_btn.clicked.connect(_restore_selected)
        close_btn.clicked.connect(dialog.accept)
        if view.selectionModel() is not None:
            view.selectionModel().selectionChanged.connect(lambda *_: _update_selection_info())

        _fill_history()
        _update_selection_info()
        dialog.exec_()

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
        save_terminal_config(terminal_config)
        self._update_tariff_button_texts()

        if self.ui.value_1.isChecked():
            self.CardReader.setValue()
        elif self.ui.value_2.isChecked():
            self.CardReader.setValue2()

        self.CardReader.output(
            "Preise gesetzt: Tarif 1 = " + self._format_eur(new_price_1) + ", Tarif 2 = " + self._format_eur(new_price_2)
        )
        self._record_ui_history(
            "Kaffeepreise geändert",
            "Tarif 1: " + self._format_eur(new_price_1) + " | Tarif 2: " + self._format_eur(new_price_2),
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
            self._record_ui_history("Mill-Logs zurückgesetzt", msg)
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
        self._record_ui_history(
            "Mill-Auslesungen gelöscht",
            str(len(selected_batches)) + " Auslesung(en) aus " + str(len(selected_months)) + " Monat(en)",
        )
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
            ("paypal_imports", "PayPal-Importe"),
            ("paypal_match_rules", "PayPal-Zuordnungen"),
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
        self._record_ui_history(
            "Lokale Daten zurückgesetzt",
            ", ".join(selected_tables),
        )
        QtWidgets.QMessageBox.information(
            self, "Zurücksetzen abgeschlossen",
            "\n".join(lines) if lines else "Keine Einträge entfernt.",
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
            "Bitte einen Namen für Karte " + card_id + " eingeben:",
        )

        if ok and name.strip():
            clean_name = name.strip()
            self.CardReader.set_card_name(card_id, clean_name)
            self.CardReader.ActiveCardIdName = clean_name
            self.CardReader.output("Kartenname gespeichert: " + clean_name)
            self._record_ui_history(
                "Kartenname gesetzt",
                clean_name + " (ID: " + card_id + ")",
            )

    # ──────────────────────────────────────────────────────────────────────────
    # Status / format helpers
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _sync_month(value):
        try:
            parsed = datetime.datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        return parsed.year, parsed.month

    def _is_monthly_total_sync_due(self):
        last_total = str(terminal_config.get("sync_last_total_at", "") or "").strip()
        if last_total == "":
            return True
        return self._sync_month(last_total) != (datetime.datetime.now().year, datetime.datetime.now().month)

    def _offer_monthly_total_sync_before_close(self):
        sync_root = str(terminal_config.get("sync_root", "") or "").strip()
        if sync_root == "":
            return True
        if not self._is_monthly_total_sync_due():
            return True
        try:
            pending = self.CardReader.has_local_sync_pending()
        except Exception:
            pending = False
        if not pending:
            return True

        reply = QtWidgets.QMessageBox.question(
            self,
            "Monatlicher GesamtSync",
            "Es wurden lokale Änderungen erkannt, die noch nicht vollständig synchronisiert sind.\n\n"
            "Der letzte GesamtSync liegt nicht im aktuellen Monat. Soll jetzt der monatliche GesamtSync ausgeführt werden?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No | QtWidgets.QMessageBox.Cancel,
            QtWidgets.QMessageBox.Yes,
        )
        if reply == QtWidgets.QMessageBox.Cancel:
            return False
        if reply == QtWidgets.QMessageBox.No:
            return True

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            result = self.CardReader.run_total_sync(sync_root)
        except Exception as err:
            QtWidgets.QApplication.restoreOverrideCursor()
            retry = QtWidgets.QMessageBox.question(
                self,
                "Monatlicher GesamtSync fehlgeschlagen",
                "Der monatliche GesamtSync konnte nicht ausgeführt werden:\n"
                + str(err)
                + "\n\nTrotzdem beenden?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            return retry == QtWidgets.QMessageBox.Yes
        QtWidgets.QApplication.restoreOverrideCursor()
        self.CardReader.output(
            "Monatlicher GesamtSync vor Beenden abgeschlossen: "
            + str(result.get("imported_rows", 0))
            + " Zeilen importiert."
        )
        return True

    def closeEvent(self, event):
        if not self._offer_monthly_total_sync_before_close():
            event.ignore()
            return

        self._reconnect_timer.stop()
        if hasattr(self, "_background_sync_timer"):
            self._background_sync_timer.stop()
        self.CardReader.shutdown_requested = True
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
                self._terminal_thread.join(timeout=0.5)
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
