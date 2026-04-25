from PyQt5 import QtWidgets, QtGui, QtCore
from pathlib import Path
from ..config import APP_ROOT, terminal_config, save_terminal_config
from ..terminal import PRICE_TIER_1, unknown_txt
from ..ui_helpers import (
    _make_item,
    _make_proxy,
    _make_table_view,
    _make_filter_row,
    _set_model_headers,
    _style_primary_button,
    _style_secondary_button,
)
import csv
import datetime
import threading


class AnalyseDialogsMixin:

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

    def show_analyse_window(self, initial_tab=0, autostart_fetch=False):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("☕ Analyse & Logs")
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
        topup_rows = self.CardReader.get_topups(limit=500, include_id=True)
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
        _set_model_headers(
            model_users,
            ["Name", "Karten-ID", "Letztes Guthaben", "Tarif", "Letzte Aktivität"]
        )
        for row in user_rows:
            card_id, card_name, credit_after, created_at, pricing_tier = row
            model_users.appendRow([
                _make_item(card_name or "unbekannt"),
                _make_item(card_id),
                _make_item("-" if credit_after is None else credit_after),
                _make_item(pricing_tier or PRICE_TIER_1),
                _make_item("-" if created_at is None else created_at),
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
        _set_model_headers(
            model_hist,
            ["Name", "Karten-ID", "Betrag", "Stand danach", "Typ", "Notiz", "Zeitpunkt"]
        )
        for row in topup_rows:
            topup_id, row_card_id, card_name, amount, credit_after, topup_type, note, created_at = row
            hist_items = [
                _make_item(card_name or "unbekannt"),
                _make_item(row_card_id),
                _make_item(amount),
                _make_item("-" if credit_after is None else credit_after),
                _make_item(topup_type or "Normal"),
                _make_item(note or "-"),
                _make_item(created_at),
            ]
            hist_items[0].setData(int(topup_id), QtCore.Qt.UserRole)
            model_hist.appendRow(hist_items)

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

        if use_current_card:
            filter_edit_h.setText(current_card)

        tab_hist_layout.addWidget(view_hist)
        hist_actions = QtWidgets.QHBoxLayout()
        hist_hint = QtWidgets.QLabel(
            "Doppelklick oder Button: Zahlungsart einer Aufladung zwischen Kredit, Vorkasse und Service-Korrektur anpassen."
        )
        hist_hint.setStyleSheet("color: #6b7280; font-size: 10pt; background: transparent;")
        hist_hint.setWordWrap(True)
        hist_edit_mode_btn = QtWidgets.QPushButton("Zahlungsart korrigieren…")
        hist_actions.addWidget(hist_hint, 1)
        hist_actions.addWidget(hist_edit_mode_btn)
        tab_hist_layout.addLayout(hist_actions)

        def _selected_hist_source_index():
            selection_model = view_hist.selectionModel()
            if selection_model is None or not selection_model.hasSelection():
                return QtCore.QModelIndex()
            current_index = view_hist.currentIndex()
            if not current_index.isValid():
                selected_rows = selection_model.selectedRows()
                if not selected_rows:
                    return QtCore.QModelIndex()
                current_index = selected_rows[0]
            return proxy_hist.mapToSource(current_index)

        def _selected_hist_mode():
            source_index = _selected_hist_source_index()
            if not source_index.isValid():
                return ""
            return str(model_hist.item(source_index.row(), 4).text() or "")

        def _update_hist_actions():
            hist_edit_mode_btn.setEnabled(_selected_hist_mode() in ("Vorkasse", "Kredit", "Service"))

        def _correct_selected_topup_mode():
            source_index = _selected_hist_source_index()
            if not source_index.isValid():
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Keine Aufladung ausgewählt",
                    "Bitte zuerst eine Aufladung in der Historie auswählen.",
                )
                return

            row_idx = source_index.row()
            current_mode = str(model_hist.item(row_idx, 4).text() or "")
            if current_mode not in ("Vorkasse", "Kredit", "Service"):
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Nicht änderbar",
                    "Nur Vorkasse-, Kredit- und Service-Aufladungen können nachträglich umgestellt werden.",
                )
                return

            target_mode = "Kredit" if current_mode in ("Vorkasse", "Service") else "Vorkasse"
            name = str(model_hist.item(row_idx, 0).text() or "unbekannt")
            card_id_text = str(model_hist.item(row_idx, 1).text() or "")
            amount_text = str(model_hist.item(row_idx, 2).text() or "")
            created_at_text = str(model_hist.item(row_idx, 6).text() or "")
            topup_id = model_hist.item(row_idx, 0).data(QtCore.Qt.UserRole)

            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Zahlungsart korrigieren",
                "Zahlungsart dieser Aufladung umstellen?\n\n"
                + "Nutzer: "
                + name
                + "\nKarten-ID: "
                + card_id_text
                + "\nAktueller Wert: "
                + amount_text
                + "\nZeitpunkt: "
                + created_at_text
                + "\n\n"
                + current_mode
                + " -> "
                + target_mode,
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return

            try:
                result = self.CardReader.correct_topup_billing_mode(topup_id, target_mode)
            except ValueError as err:
                QtWidgets.QMessageBox.warning(dialog, "Korrektur fehlgeschlagen", str(err))
                return
            except Exception as err:
                QtWidgets.QMessageBox.warning(
                    dialog,
                    "Korrektur fehlgeschlagen",
                    "Die Aufladung konnte nicht angepasst werden:\n" + str(err),
                )
                return

            model_hist.item(row_idx, 2).setText(str(result["amount"]))
            model_hist.item(row_idx, 4).setText(str(result["new_mode"]))
            self.CardReader.output(
                "Aufladungsart korrigiert: "
                + str(result["old_mode"])
                + " -> "
                + str(result["new_mode"])
            )
            self._record_ui_history(
                "Aufladungsart korrigiert",
                str(result["card_name"])
                + " (ID: "
                + str(result["card_id"])
                + ") | "
                + str(result["old_mode"])
                + " -> "
                + str(result["new_mode"])
                + " | Betrag: "
                + self._format_eur(float(result["amount"])),
            )
            self._update_pending_balance_hint()
            _update_hist_actions()

        hist_edit_mode_btn.clicked.connect(_correct_selected_topup_mode)
        view_hist.doubleClicked.connect(lambda *_: _correct_selected_topup_mode())
        if view_hist.selectionModel() is not None:
            view_hist.selectionModel().selectionChanged.connect(lambda *_: _update_hist_actions())
        _update_hist_actions()
        tabs.addTab(tab_hist, "Aufladehistorie")

        # ── Tab 3: Mill-Auslesungen ──────────────────────────────────────────
        tab_mill = QtWidgets.QWidget()
        tab_mill_layout = QtWidgets.QVBoxLayout(tab_mill)

        class _MillSig(QtCore.QObject):
            fetched = QtCore.pyqtSignal(list, list, list, str, str, int)
            progress = QtCore.pyqtSignal(str)

        mill_sig = _MillSig()

        mode_row_layout = QtWidgets.QHBoxLayout()
        mode_row_layout.setContentsMargins(0, 0, 0, 0)
        mode_row_layout.setSpacing(6)
        mill_view_mode_combo = QtWidgets.QComboBox()
        mill_view_mode_combo.addItem("Auslesung")
        mill_view_mode_combo.addItem("Delta")
        mill_view_mode_combo.setMinimumWidth(120)
        fetch_btn = QtWidgets.QPushButton("↺  Abrufen")
        mode_lbl = QtWidgets.QLabel("Ansicht:")
        mode_lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
        mode_row_layout.addWidget(mode_lbl)
        mode_row_layout.addWidget(mill_view_mode_combo)
        batch_lbl = QtWidgets.QLabel("Auslesung:")
        batch_lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
        batch_combo = QtWidgets.QComboBox()
        batch_combo.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred
        )
        mode_row_layout.addWidget(batch_lbl)
        mode_row_layout.addWidget(batch_combo, 1)

        delta_preset_lbl = QtWidgets.QLabel("Delta-Preset:")
        delta_preset_lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
        delta_preset_combo = QtWidgets.QComboBox()
        delta_preset_combo.addItem("Seit letzter Auslesung", userData="last")
        delta_preset_combo.addItem("Tag", userData="day")
        delta_preset_combo.addItem("Woche", userData="week")
        delta_preset_combo.addItem("Monat", userData="month")
        delta_preset_combo.addItem("Jahr", userData="year")
        delta_selector_stack = QtWidgets.QStackedWidget()
        delta_selector_stack.setSizePolicy(
            QtWidgets.QSizePolicy.Maximum, QtWidgets.QSizePolicy.Fixed
        )
        current_date = QtCore.QDate.currentDate()
        current_iso_week = current_date.weekNumber()[0]
        current_year = current_date.year()
        german_locale = QtCore.QLocale(QtCore.QLocale.German, QtCore.QLocale.Germany)

        delta_last_info = QtWidgets.QLabel("Letzte 2 Auslesungen")
        delta_last_info.setStyleSheet("color: #6b7280; background: transparent;")
        delta_last_info.setWordWrap(False)
        delta_last_info.setSizePolicy(
            QtWidgets.QSizePolicy.Maximum, QtWidgets.QSizePolicy.Preferred
        )
        delta_last_page = QtWidgets.QWidget()
        delta_last_layout = QtWidgets.QHBoxLayout(delta_last_page)
        delta_last_layout.setContentsMargins(0, 0, 0, 0)
        delta_last_layout.setSpacing(4)
        delta_last_layout.addWidget(delta_last_info)
        delta_selector_stack.addWidget(delta_last_page)

        delta_day_edit = QtWidgets.QDateEdit(current_date)
        delta_day_edit.setCalendarPopup(True)
        delta_day_edit.setDisplayFormat("dd.MM.yyyy")
        delta_day_page = QtWidgets.QWidget()
        delta_day_layout = QtWidgets.QHBoxLayout(delta_day_page)
        delta_day_layout.setContentsMargins(0, 0, 0, 0)
        delta_day_layout.setSpacing(4)
        delta_day_layout.addWidget(QtWidgets.QLabel("Tag:"))
        delta_day_layout.addWidget(delta_day_edit)
        delta_selector_stack.addWidget(delta_day_page)

        delta_week_spin = QtWidgets.QSpinBox()
        delta_week_spin.setRange(1, 53)
        delta_week_spin.setValue(current_iso_week)
        delta_week_year_spin = QtWidgets.QSpinBox()
        delta_week_year_spin.setRange(2020, 2100)
        delta_week_year_spin.setValue(current_year)
        delta_week_page = QtWidgets.QWidget()
        delta_week_layout = QtWidgets.QHBoxLayout(delta_week_page)
        delta_week_layout.setContentsMargins(0, 0, 0, 0)
        delta_week_layout.setSpacing(4)
        delta_week_layout.addWidget(QtWidgets.QLabel("ISO-Woche:"))
        delta_week_layout.addWidget(delta_week_spin)
        delta_week_layout.addWidget(QtWidgets.QLabel("Jahr:"))
        delta_week_layout.addWidget(delta_week_year_spin)
        delta_selector_stack.addWidget(delta_week_page)

        delta_month_combo = QtWidgets.QComboBox()
        for month in range(1, 13):
            delta_month_combo.addItem(german_locale.monthName(month), userData=month)
        delta_month_combo.setCurrentIndex(current_date.month() - 1)
        delta_month_year_spin = QtWidgets.QSpinBox()
        delta_month_year_spin.setRange(2020, 2100)
        delta_month_year_spin.setValue(current_year)
        delta_month_page = QtWidgets.QWidget()
        delta_month_layout = QtWidgets.QHBoxLayout(delta_month_page)
        delta_month_layout.setContentsMargins(0, 0, 0, 0)
        delta_month_layout.setSpacing(4)
        delta_month_layout.addWidget(QtWidgets.QLabel("Monat:"))
        delta_month_layout.addWidget(delta_month_combo)
        delta_month_layout.addWidget(QtWidgets.QLabel("Jahr:"))
        delta_month_layout.addWidget(delta_month_year_spin)
        delta_selector_stack.addWidget(delta_month_page)

        delta_year_spin = QtWidgets.QSpinBox()
        delta_year_spin.setRange(2020, 2100)
        delta_year_spin.setValue(current_year)
        delta_year_page = QtWidgets.QWidget()
        delta_year_layout = QtWidgets.QHBoxLayout(delta_year_page)
        delta_year_layout.setContentsMargins(0, 0, 0, 0)
        delta_year_layout.setSpacing(4)
        delta_year_layout.addWidget(QtWidgets.QLabel("Jahr:"))
        delta_year_layout.addWidget(delta_year_spin)
        delta_selector_stack.addWidget(delta_year_page)

        compact_delta_height = max(
            delta_preset_combo.sizeHint().height(),
            delta_day_edit.sizeHint().height(),
            delta_week_spin.sizeHint().height(),
            delta_month_combo.sizeHint().height(),
            delta_year_spin.sizeHint().height(),
        )
        delta_selector_stack.setFixedHeight(compact_delta_height)
        for page in (
            delta_last_page,
            delta_day_page,
            delta_week_page,
            delta_month_page,
            delta_year_page,
        ):
            page.setFixedHeight(compact_delta_height)

        mode_row_layout.addWidget(delta_preset_lbl)
        mode_row_layout.addWidget(delta_preset_combo)
        mode_row_layout.addWidget(delta_selector_stack)
        mode_row_layout.addStretch()
        mode_row_layout.addWidget(fetch_btn)
        tab_mill_layout.addLayout(mode_row_layout)

        mill_delta_selection_lbl = QtWidgets.QLabel("")
        mill_delta_selection_lbl.setStyleSheet("color: #4b5563; font-size: 9pt; background: transparent;")
        mill_delta_selection_lbl.setWordWrap(True)
        tab_mill_layout.addWidget(mill_delta_selection_lbl)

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

        def _set_mill_headers(delta_mode=False):
            if delta_mode:
                _set_model_headers(model_mill, [
                    "Karten-ID", "Name", "Mill Guth.",
                    "Delta Abbuch.", "Delta Erstatt.", "Delta Netto",
                    "Bis Import", "Bis Batch",
                ])
            else:
                _set_model_headers(model_mill, [
                    "Karten-ID", "Name", "Mill Guth.",
                    "Abbuch.", "Erstatt.", "Netto",
                    "Import", "Batch",
                ])

        def _fill_mill_model(rows, delta_mode=False):
            _set_mill_headers(delta_mode)
            model_mill.setRowCount(0)
            for row in rows:
                if delta_mode:
                    model_mill.appendRow([
                        _make_item(row[0]),
                        _make_item(row[1] or "unbekannt"),
                        _make_item("-" if row[2] is None else row[2]),
                        _make_item(row[3]),
                        _make_item(row[4]),
                        _make_item(row[5]),
                        _make_item(row[6]),
                        _make_item(row[7]),
                    ])
                else:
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

        mill_reset_stats_lbl = QtWidgets.QLabel("")
        mill_reset_stats_lbl.setStyleSheet(
            "color: #6b7280; font-size: 9pt; background: transparent;"
        )
        mill_reset_stats_lbl.setWordWrap(True)
        tab_mill_layout.addWidget(mill_reset_stats_lbl)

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

        def _iso_weeks_in_year(year):
            return datetime.date(int(year), 12, 28).isocalendar()[1]

        def _week_bounds_from_year_and_week(year, week):
            jan4 = QtCore.QDate(int(year), 1, 4)
            week1_start = jan4.addDays(1 - jan4.dayOfWeek())
            start_date = week1_start.addDays((int(week) - 1) * 7)
            end_date = start_date.addDays(6)
            return start_date, end_date

        def _sync_week_spin_range():
            max_week = _iso_weeks_in_year(delta_week_year_spin.value())
            delta_week_spin.setMaximum(max_week)
            if delta_week_spin.value() > max_week:
                delta_week_spin.setValue(max_week)

        def _update_delta_selector_ui():
            preset = str(delta_preset_combo.currentData() or "last")
            page_map = {"last": 0, "day": 1, "week": 2, "month": 3, "year": 4}
            delta_selector_stack.setCurrentIndex(page_map.get(preset, 0))
            _sync_week_spin_range()

        def _update_delta_selection_label():
            preset = str(delta_preset_combo.currentData() or "last")
            if preset == "last":
                mill_delta_selection_lbl.setText(
                    "Zeitraum: letzte zwei gespeicherten Mill-Auslesungen werden direkt verglichen."
                )
                return
            if preset == "day":
                selected_date = delta_day_edit.date()
                mill_delta_selection_lbl.setText(
                    "Zeitraum: ganzer Tag " + selected_date.toString("dddd, dd.MM.yyyy")
                )
                return
            if preset == "week":
                start_date, end_date = _week_bounds_from_year_and_week(
                    delta_week_year_spin.value(),
                    delta_week_spin.value(),
                )
                mill_delta_selection_lbl.setText(
                    "Zeitraum: ISO-Woche "
                    + str(delta_week_spin.value())
                    + "/"
                    + str(delta_week_year_spin.value())
                    + " ("
                    + start_date.toString("dd.MM.yyyy")
                    + " bis "
                    + end_date.toString("dd.MM.yyyy")
                    + ")"
                )
                return
            if preset == "month":
                month = int(delta_month_combo.currentData() or current_date.month())
                year = delta_month_year_spin.value()
                start_date = QtCore.QDate(year, month, 1)
                end_date = start_date.addMonths(1).addDays(-1)
                mill_delta_selection_lbl.setText(
                    "Zeitraum: "
                    + german_locale.monthName(month)
                    + " "
                    + str(year)
                    + " ("
                    + start_date.toString("dd.MM.yyyy")
                    + " bis "
                    + end_date.toString("dd.MM.yyyy")
                    + ")"
                )
                return
            year = delta_year_spin.value()
            mill_delta_selection_lbl.setText(
                "Zeitraum: Jahr "
                + str(year)
                + " (01.01."
                + str(year)
                + " bis 31.12."
                + str(year)
                + ")"
            )

        def _maybe_apply_delta_view():
            if mill_view_mode_combo.currentText() == "Delta":
                _apply_mill_view()

        def _save_mill_view_mode():
            terminal_config["mill_view_mode"] = str(mill_view_mode_combo.currentText() or "Auslesung")
            save_terminal_config(terminal_config)

        def _period_bounds_from_preset():
            preset = str(delta_preset_combo.currentData() or "last")
            if preset == "last":
                return None, None, "Delta seit letzter Auslesung"
            if preset == "day":
                selected_date = delta_day_edit.date()
                start_date = selected_date
                end_date = selected_date
                label = "Delta für Tag " + selected_date.toString("dd.MM.yyyy")
            elif preset == "week":
                start_date, end_date = _week_bounds_from_year_and_week(
                    delta_week_year_spin.value(),
                    delta_week_spin.value(),
                )
                label = (
                    "Delta für ISO-Woche "
                    + str(delta_week_spin.value())
                    + "/"
                    + str(delta_week_year_spin.value())
                    + " ("
                    + start_date.toString("dd.MM.yyyy")
                    + " bis "
                    + end_date.toString("dd.MM.yyyy")
                    + ")"
                )
            elif preset == "month":
                year = delta_month_year_spin.value()
                month = int(delta_month_combo.currentData() or current_date.month())
                start_date = QtCore.QDate(year, month, 1)
                end_date = start_date.addMonths(1).addDays(-1)
                label = (
                    "Delta für Monat "
                    + german_locale.monthName(month)
                    + " "
                    + str(year)
                    + " ("
                    + start_date.toString("dd.MM.yyyy")
                    + " bis "
                    + end_date.toString("dd.MM.yyyy")
                    + ")"
                )
            else:
                year = delta_year_spin.value()
                start_date = QtCore.QDate(year, 1, 1)
                end_date = QtCore.QDate(year, 12, 31)
                label = "Delta für Jahr " + str(year)
            start_text = start_date.toString("yyyy-MM-dd") + "T00:00:00"
            end_text = end_date.toString("yyyy-MM-dd") + "T23:59:59"
            return start_text, end_text, label

        def _apply_mill_view():
            if mill_view_mode_combo.currentText() != "Delta":
                bid = batch_combo.currentData()
                if bid:
                    _fill_mill_model(self.CardReader.get_mill_consumption(batch_id=bid), delta_mode=False)
                mill_delta_selection_lbl.clear()
                return

            if delta_preset_combo.currentData() == "last":
                current_batches = self.CardReader.get_mill_batches()
                if len(current_batches) == 0:
                    _fill_mill_model([], delta_mode=True)
                    mill_delta_selection_lbl.setText(
                        "Zeitraum: letzte zwei gespeicherten Mill-Auslesungen werden direkt verglichen. Keine Mill-Auslesungen vorhanden."
                    )
                    return
                end_batch_id = str(current_batches[0][0])
                start_batch_id = str(current_batches[1][0]) if len(current_batches) > 1 else None
                delta_rows = self.CardReader.get_mill_delta_by_batches(start_batch_id, end_batch_id, limit=2000)
                _fill_mill_model(delta_rows, delta_mode=True)
                return

            start_text, end_text, label = _period_bounds_from_preset()
            delta_rows = self.CardReader.get_mill_delta_for_period(start_at=start_text, end_at=end_text, limit=2000)
            _fill_mill_model(delta_rows, delta_mode=True)

        def _update_mill_view_mode():
            delta_mode = mill_view_mode_combo.currentText() == "Delta"
            batch_lbl.setVisible(not delta_mode)
            batch_combo.setVisible(not delta_mode)
            delta_preset_lbl.setVisible(delta_mode)
            delta_preset_combo.setEnabled(delta_mode)
            delta_preset_combo.setVisible(delta_mode)
            delta_selector_stack.setVisible(delta_mode)
            mill_delta_selection_lbl.setVisible(delta_mode)
            _save_mill_view_mode()
            _apply_mill_view()

        def _set_mill_reset_stats_label():
            stats = self.CardReader.get_last_mill_reset_stats()
            if not stats:
                mill_reset_stats_lbl.setText("Reset-Zähler: noch nicht von MillControl abgerufen")
                return
            mill_reset_stats_lbl.setText(
                "Reset-Zähler: mit unterbrochenem Bezug "
                + str(stats.get("with_pull", 0))
                + " | ohne unterbrochenen Bezug "
                + str(stats.get("no_pull", 0))
            )

        _set_mill_reset_stats_label()

        def _set_mill_status(text, kind="info"):
            color = {"success": "#166534", "warn": "#9a3412", "error": "#b91c1c"}.get(kind, "#374151")
            mill_status_lbl.setStyleSheet(
                "color: " + color + "; font-size: 10pt; background: transparent;"
            )
            mill_status_lbl.setText(text)

        def _on_batch_changed(index):
            bid = batch_combo.itemData(index)
            if bid and mill_view_mode_combo.currentText() != "Delta":
                _fill_mill_model(self.CardReader.get_mill_consumption(batch_id=bid), delta_mode=False)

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
            mill_sig.fetched.emit(new_batches, new_mill, new_plaus, msg, kind, int(len(imported)))

        def _on_fetched(new_batches, new_mill, new_plaus, msg, kind, imported_count):
            _fill_batch_combo(new_batches)
            _fill_mill_model(new_mill, delta_mode=False)
            _fill_plaus_model(new_plaus)
            _update_mill_view_mode()
            _set_mill_reset_stats_label()
            _set_mill_status(msg, kind)
            if int(imported_count) > 0:
                self._record_ui_history(
                    "Mill-Auslesung importiert",
                    str(imported_count) + " Einträge | " + msg,
                )
            mill_progress.hide()
            fetch_btn.setEnabled(True)

        mill_sig.fetched.connect(_on_fetched)
        mill_sig.progress.connect(lambda msg: _set_mill_status(msg, "info"))
        batch_combo.currentIndexChanged.connect(_on_batch_changed)
        mill_view_mode_combo.currentTextChanged.connect(lambda *_: _update_mill_view_mode())
        delta_preset_combo.currentIndexChanged.connect(lambda *_: _update_delta_selector_ui())
        delta_preset_combo.currentIndexChanged.connect(lambda *_: _update_delta_selection_label())
        delta_preset_combo.currentIndexChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_day_edit.dateChanged.connect(lambda *_: _update_delta_selection_label())
        delta_day_edit.dateChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_week_spin.valueChanged.connect(lambda *_: _update_delta_selection_label())
        delta_week_spin.valueChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_week_year_spin.valueChanged.connect(lambda *_: _sync_week_spin_range())
        delta_week_year_spin.valueChanged.connect(lambda *_: _update_delta_selection_label())
        delta_week_year_spin.valueChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_month_combo.currentIndexChanged.connect(lambda *_: _update_delta_selection_label())
        delta_month_combo.currentIndexChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_month_year_spin.valueChanged.connect(lambda *_: _update_delta_selection_label())
        delta_month_year_spin.valueChanged.connect(lambda *_: _maybe_apply_delta_view())
        delta_year_spin.valueChanged.connect(lambda *_: _update_delta_selection_label())
        delta_year_spin.valueChanged.connect(lambda *_: _maybe_apply_delta_view())
        fetch_btn.clicked.connect(_do_fetch)
        _update_delta_selector_ui()
        _update_delta_selection_label()
        saved_mill_view_mode = str(terminal_config.get("mill_view_mode", "Auslesung") or "Auslesung")
        saved_index = mill_view_mode_combo.findText(saved_mill_view_mode)
        if saved_index < 0:
            saved_index = 0
        mill_view_mode_combo.setCurrentIndex(saved_index)
        _update_mill_view_mode()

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
        _set_model_headers(model_plaus, self._plausibility_headers())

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
                    _ci(status),
                    _ci(row[1] or "unbekannt"),
                    _ci(row[0]),
                    _ci(note_short, tooltip=note),
                    _ci(row[2]),
                    _ci(row[3]),
                    _ci(row[4]),
                    _ci("-" if row[5] is None else row[5]),
                    _ci(row[6]),
                    _ci("-" if row[7] is None else row[7]),
                    _ci("-" if row[8] is None else row[8]),
                    _ci(str(row[13])),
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
        _style_primary_button(export_btn)
        _style_secondary_button(close_btn)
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
                str(APP_ROOT / default_names[idx]),
                "CSV Dateien (*.csv)",
            )
            if not file_path:
                return

            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, delimiter=";")
                if idx == 0:
                    writer.writerow(["name", "karten_id", "letztes_guthaben", "tarif", "letzte_aktivitaet"])
                    for row in user_rows:
                        writer.writerow([row[1], row[0], row[2], row[4], row[3]])
                elif idx == 1:
                    writer.writerow(["karten_id", "name", "betrag", "stand_danach", "typ", "notiz", "zeitpunkt"])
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
        tabs.setCurrentIndex(initial_tab)
        if autostart_fetch:
            QtCore.QTimer.singleShot(200, _do_fetch)
        dialog.exec_()
