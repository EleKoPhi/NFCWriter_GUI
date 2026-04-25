from PyQt5 import QtWidgets, QtGui, QtCore
from pathlib import Path
from ..config import APP_ROOT, terminal_config, save_terminal_config
from ..paypal_import import (
    build_import_note,
    build_transaction_match_keys,
    default_sync_start,
    format_sync_timestamp,
    inspect_paypal_csv_file,
    PayPalImportError,
    parse_sync_timestamp,
    suggest_user_for_transaction,
)
from ..ui_helpers import (
    _make_table_widget_item,
    _set_table_widget_headers,
    _style_primary_button,
    _style_secondary_button,
)


class PayPalDialogsMixin:

    def _build_paypal_match_rules_panel(self, parent, close_callback=None):
        panel = QtWidgets.QWidget(parent)
        layout = QtWidgets.QVBoxLayout(panel)

        intro = QtWidgets.QLabel(
            "Gemerkte PayPal-Namen, E-Mail-Adressen und Hinweise werden beim Import als Vorschlag verwendet."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(intro)

        table = QtWidgets.QTableWidget(panel)
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["Synonym / Schlüssel", "Karten-ID", "Name", "Geändert"])
        table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        layout.addWidget(table)

        def _refresh():
            rows = list(self.CardReader.list_paypal_match_rules())
            table.setRowCount(len(rows))
            for idx, row in enumerate(rows):
                table.setItem(idx, 0, _make_table_widget_item(row[0]))
                table.setItem(idx, 1, _make_table_widget_item(row[1]))
                table.setItem(idx, 2, _make_table_widget_item(row[2]))
                table.setItem(idx, 3, _make_table_widget_item(self._format_sync_label(str(row[3] or ""))))

        def _selected_key():
            selected = table.selectionModel().selectedRows() if table.selectionModel() is not None else []
            if not selected:
                return ""
            item = table.item(selected[0].row(), 0)
            return "" if item is None else str(item.text())

        def _add_alias():
            users = self.CardReader.get_paypal_user_directory(limit=5000)
            users.sort(key=lambda item: (str(item.get("card_name") or "").lower(), str(item.get("card_id") or "")))
            if not users:
                QtWidgets.QMessageBox.information(panel, "Keine Nutzer", "Es gibt noch keine Karten/Nutzer für eine Zuordnung.")
                return
            add_dialog = QtWidgets.QDialog(panel)
            add_dialog.setWindowTitle("PayPal-Synonym hinzufügen")
            add_layout = QtWidgets.QVBoxLayout(add_dialog)
            form = QtWidgets.QFormLayout()
            alias_edit = QtWidgets.QLineEdit(add_dialog)
            alias_edit.setPlaceholderText("Name, E-Mail oder Hinweis")
            user_combo = QtWidgets.QComboBox(add_dialog)
            for user in users:
                user_combo.addItem(
                    str(user.get("card_name") or "unbekannt") + " (ID: " + str(user.get("card_id")) + ")",
                    str(user.get("card_id")),
                )
            form.addRow("Synonym:", alias_edit)
            form.addRow("Nutzer:", user_combo)
            add_layout.addLayout(form)
            buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, parent=add_dialog)
            buttons.accepted.connect(add_dialog.accept)
            buttons.rejected.connect(add_dialog.reject)
            add_layout.addWidget(buttons)
            if add_dialog.exec_() != QtWidgets.QDialog.Accepted:
                return
            key = self.CardReader.save_paypal_alias(alias_edit.text(), str(user_combo.currentData() or ""))
            if key == "":
                QtWidgets.QMessageBox.warning(panel, "Synonym fehlt", "Bitte einen Namen, eine E-Mail oder einen Hinweis eingeben.")
                return
            self._record_ui_history("PayPal-Zuordnung gespeichert", key)
            self.CardReader.UpdateUi.emit()
            _refresh()

        def _delete_alias():
            key = _selected_key()
            if key == "":
                return
            reply = QtWidgets.QMessageBox.question(
                panel,
                "Zuordnung löschen",
                "Soll diese PayPal-Zuordnung gelöscht werden?\n\n" + key,
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return
            if self.CardReader.delete_paypal_match_rule(key):
                self._record_ui_history("PayPal-Zuordnung gelöscht", key)
                self.CardReader.UpdateUi.emit()
            _refresh()

        btn_row = QtWidgets.QHBoxLayout()
        add_btn = QtWidgets.QPushButton("Synonym hinzufügen")
        delete_btn = QtWidgets.QPushButton("Ausgewählte löschen")
        refresh_btn = QtWidgets.QPushButton("Aktualisieren")
        close_btn = None
        if close_callback is not None:
            close_btn = QtWidgets.QPushButton("Schließen")
            _style_secondary_button(close_btn)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(delete_btn)
        btn_row.addWidget(refresh_btn)
        btn_row.addStretch()
        if close_btn is not None:
            btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        add_btn.clicked.connect(_add_alias)
        delete_btn.clicked.connect(_delete_alias)
        refresh_btn.clicked.connect(_refresh)
        if close_btn is not None:
            close_btn.clicked.connect(close_callback)
        _refresh()
        panel.refresh_paypal_rules = _refresh
        return panel

    def show_paypal_match_rules_window(self, parent=None):
        dialog = QtWidgets.QDialog(parent or self)
        dialog.setWindowTitle("PayPal-Zuordnungen")
        dialog.resize(780, 520)
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(self._build_paypal_match_rules_panel(dialog, close_callback=dialog.accept))
        dialog.exec_()

    def show_paypal_import_window(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("PayPal-Buchungen")
        dialog.resize(1180, 720)
        dialog.setModal(True)

        outer_layout = QtWidgets.QVBoxLayout(dialog)
        tabs = QtWidgets.QTabWidget(dialog)
        outer_layout.addWidget(tabs)

        import_tab = QtWidgets.QWidget(dialog)
        layout = QtWidgets.QVBoxLayout(import_tab)
        tabs.addTab(import_tab, "Import")
        rules_tab = self._build_paypal_match_rules_panel(dialog, close_callback=dialog.accept)
        tabs.addTab(rules_tab, "Zuordnungen")

        form = QtWidgets.QFormLayout()

        currency_edit = QtWidgets.QLineEdit(dialog)
        currency_edit.setMaxLength(3)
        currency_edit.setText(str(terminal_config.get("paypal_currency", "EUR") or "EUR").upper())

        file_edit = QtWidgets.QLineEdit(dialog)
        file_edit.setPlaceholderText("PayPal Activity-Download auswählen…")
        browse_btn = QtWidgets.QPushButton("Datei auswählen…", dialog)

        last_sync_value_lbl = QtWidgets.QLabel("")
        review_range_lbl = QtWidgets.QLabel("")
        for lbl in (last_sync_value_lbl, review_range_lbl):
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #374151; font-size: 10pt;")

        form.addRow("Währung:", currency_edit)
        file_row = QtWidgets.QHBoxLayout()
        file_row.addWidget(file_edit, 1)
        file_row.addWidget(browse_btn)
        form.addRow("PayPal-Datei:", file_row)
        form.addRow("Letzter Abgleich:", last_sync_value_lbl)
        form.addRow("Geprüfter Zeitraum:", review_range_lbl)
        layout.addLayout(form)

        status_lbl = QtWidgets.QLabel("Noch keine PayPal-Datei eingelesen.")
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet("color: #374151; font-size: 10pt;")
        layout.addWidget(status_lbl)

        table = QtWidgets.QTableWidget(dialog)
        table.setColumnCount(8)
        _set_table_widget_headers(table, [
            "Übernehmen",
            "Zeitpunkt",
            "Betrag",
            "Zahler",
            "E-Mail",
            "Betreff",
            "Vorschlag",
            "Nutzer",
        ])
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(False)
        table.horizontalHeader().setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(7, QtWidgets.QHeaderView.ResizeToContents)
        layout.addWidget(table)

        summary_lbl = QtWidgets.QLabel("Nach dem Einlesen erscheinen hier neue PayPal-Buchungen seit dem letzten Abgleich.")
        summary_lbl.setWordWrap(True)
        summary_lbl.setStyleSheet("color: #374151; font-size: 10pt;")
        layout.addWidget(summary_lbl)

        btn_row = QtWidgets.QHBoxLayout()
        fetch_btn = QtWidgets.QPushButton("Datei einlesen")
        fetch_btn.setToolTip("PayPal-CSV-/TAB-Datei einlesen und passende Buchungen vorschlagen")
        confirm_btn = QtWidgets.QPushButton("Import übernehmen")
        confirm_btn.setToolTip("Ausgewählte PayPal-Buchungen als Einzahlungen übernehmen")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_primary_button(fetch_btn)
        _style_primary_button(confirm_btn)
        _style_secondary_button(close_btn)
        btn_row.addWidget(fetch_btn)
        btn_row.addWidget(confirm_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        confirm_btn.setEnabled(False)

        pending_transactions = []
        fetched_since = ""
        fetched_until = ""
        loaded_file_max = None
        last_import_diagnostics = {}

        def _save_paypal_config():
            terminal_config["paypal_currency"] = str(currency_edit.text().strip() or "EUR").upper()
            save_terminal_config(terminal_config)

        def _update_sync_labels():
            sync_dt = parse_sync_timestamp(str(terminal_config.get("paypal_last_sync_at", "") or ""))
            last_sync_value_lbl.setText(self._format_sync_label(str(terminal_config.get("paypal_last_sync_at", "") or "")))
            if loaded_file_max is None:
                start_label = self._format_sync_label(sync_dt) if sync_dt is not None else "Dateianfang"
                review_range_lbl.setText(start_label + " bis noch nicht eingelesen")
            else:
                start_label = self._format_sync_label(sync_dt) if sync_dt is not None else "Dateianfang"
                review_range_lbl.setText(start_label + " bis " + self._format_sync_label(loaded_file_max))

        def _user_choices():
            users = self.CardReader.get_paypal_user_directory(limit=5000)
            users.sort(key=lambda item: (str(item.get("card_name") or "").lower(), str(item.get("card_id") or "")))
            return users

        def _populate_table(transactions, imported_skipped):
            nonlocal pending_transactions
            pending_transactions = list(transactions)
            table.setRowCount(len(pending_transactions))
            users = _user_choices()
            match_rules = self.CardReader.get_paypal_match_rules()
            checked_count = 0

            for row_index, transaction in enumerate(pending_transactions):
                suggestion = suggest_user_for_transaction(transaction, users, match_rules)
                tx_data = {
                    "transaction_key": transaction.transaction_key,
                    "transaction_id": transaction.transaction_id,
                    "initiated_at": transaction.initiated_at,
                    "updated_at": transaction.updated_at,
                    "amount": transaction.amount,
                    "currency": transaction.currency,
                    "payer_name": transaction.payer_name,
                    "payer_email": transaction.payer_email,
                    "subject": transaction.subject,
                    "note": transaction.note,
                    "invoice_id": transaction.invoice_id,
                }

                check_item = QtWidgets.QTableWidgetItem()
                check_item.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsSelectable)
                has_suggestion = str(suggestion.get("card_id") or "") != ""
                check_item.setCheckState(QtCore.Qt.Checked if has_suggestion else QtCore.Qt.Unchecked)
                check_item.setData(QtCore.Qt.UserRole, tx_data)
                table.setItem(row_index, 0, check_item)

                if has_suggestion:
                    checked_count += 1

                table.setItem(row_index, 1, _make_table_widget_item(self._format_sync_label(transaction.initiated_at)))
                table.setItem(row_index, 2, _make_table_widget_item(self._format_eur(transaction.amount)))
                table.setItem(row_index, 3, _make_table_widget_item(transaction.payer_name or "-"))
                table.setItem(row_index, 4, _make_table_widget_item(transaction.payer_email or "-"))
                subject_text = transaction.subject or transaction.note or transaction.invoice_id or "-"
                table.setItem(row_index, 5, _make_table_widget_item(subject_text, tooltip=build_import_note(transaction)))
                table.setItem(row_index, 6, _make_table_widget_item(str(suggestion.get("reason") or "-")))

                combo = QtWidgets.QComboBox(table)
                combo.addItem("Bitte wählen…", "")
                for user in users:
                    combo.addItem(
                        str(user.get("card_name") or "unbekannt")
                        + " (ID: "
                        + str(user.get("card_id"))
                        + ")",
                        str(user.get("card_id")),
                    )
                suggested_card_id = str(suggestion.get("card_id") or "")
                if suggested_card_id:
                    idx = combo.findData(suggested_card_id)
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                table.setCellWidget(row_index, 7, combo)

            summary_lbl.setText(
                "Neue PayPal-Buchungen in der Datei: "
                + str(len(pending_transactions))
                + " | Bereits früher importiert übersprungen: "
                + str(imported_skipped)
                + " | Mit Vorschlag vorausgewählt: "
                + str(checked_count)
            )
            confirm_btn.setEnabled(True)

        def _set_busy(is_busy, text=None):
            fetch_btn.setEnabled((not is_busy) and file_edit.text().strip() != "")
            browse_btn.setEnabled(not is_busy)
            confirm_btn.setEnabled((not is_busy) and len(pending_transactions) > 0)
            if text is not None:
                status_lbl.setText(text)

        def _read_file():
            nonlocal fetched_since, fetched_until, loaded_file_max, last_import_diagnostics
            try:
                _save_paypal_config()
                sync_dt = parse_sync_timestamp(str(terminal_config.get("paypal_last_sync_at", "") or ""))
                report = inspect_paypal_csv_file(
                    file_edit.text().strip(),
                    currency=str(currency_edit.text().strip() or "EUR").upper(),
                )
                transactions = list(report.get("transactions") or [])
                parse_stats = dict(report.get("stats") or {})
                imported_keys = self.CardReader.get_paypal_imported_keys()
                fresh = []
                imported_skipped = 0
                skipped_before_sync = 0
                for tx in transactions:
                    tx_dt = parse_sync_timestamp(tx.initiated_at)
                    if sync_dt is not None and tx_dt is not None and tx_dt <= sync_dt:
                        skipped_before_sync += 1
                        continue
                    if tx.transaction_key in imported_keys:
                        imported_skipped += 1
                        continue
                    fresh.append(tx)

                loaded_file_max = None
                if len(transactions) > 0:
                    latest_tx = max(
                        transactions,
                        key=lambda item: parse_sync_timestamp(item.initiated_at) or default_sync_start(),
                    )
                    loaded_file_max = latest_tx.initiated_at
                fetched_since = format_sync_timestamp(sync_dt) if sync_dt is not None else ""
                fetched_until = str(loaded_file_max or "")
                last_import_diagnostics = {
                    "matching_rows": int(parse_stats.get("matching_rows") or 0),
                    "invalid_datetime": int(parse_stats.get("invalid_datetime") or 0),
                    "wrong_currency": int(parse_stats.get("wrong_currency") or 0),
                    "non_positive": int(parse_stats.get("non_positive") or 0),
                    "failed_status": int(parse_stats.get("failed_status") or 0),
                    "duplicate_rows": int(parse_stats.get("duplicate_rows") or 0),
                    "imported_skipped": int(imported_skipped),
                    "before_sync": int(skipped_before_sync),
                    "seen_statuses": list(parse_stats.get("seen_statuses") or []),
                }
                _update_sync_labels()
                _populate_table(fresh, imported_skipped)
                if len(fresh) == 0:
                    reason_parts = []
                    if imported_skipped > 0:
                        reason_parts.append("bereits importiert: " + str(imported_skipped))
                    if skipped_before_sync > 0:
                        reason_parts.append("vor letztem Abgleich: " + str(skipped_before_sync))
                    if int(parse_stats.get("failed_status") or 0) > 0:
                        reason_parts.append("Status nicht erfolgreich: " + str(parse_stats.get("failed_status")))
                    if int(parse_stats.get("non_positive") or 0) > 0:
                        reason_parts.append("Betrag <= 0: " + str(parse_stats.get("non_positive")))
                    if int(parse_stats.get("wrong_currency") or 0) > 0:
                        reason_parts.append("andere Währung: " + str(parse_stats.get("wrong_currency")))
                    if int(parse_stats.get("invalid_datetime") or 0) > 0:
                        reason_parts.append("Datum/Uhrzeit unlesbar: " + str(parse_stats.get("invalid_datetime")))
                    if int(parse_stats.get("duplicate_rows") or 0) > 0:
                        reason_parts.append("Dubletten in Datei: " + str(parse_stats.get("duplicate_rows")))

                    status_text = "Keine neuen passenden PayPal-Buchungen gefunden."
                    if reason_parts:
                        status_text += " " + " | ".join(reason_parts)
                    seen_statuses = list(parse_stats.get("seen_statuses") or [])
                    if seen_statuses:
                        status_text += " | Gesehene Statuswerte: " + ", ".join(seen_statuses[:5])
                    status_lbl.setText(status_text)
                else:
                    status_lbl.setText(str(len(fresh)) + " neue PayPal-Buchung(en) aus der Datei geladen. Zuordnung bitte prüfen.")
                if any(last_import_diagnostics.values()):
                    summary_lbl.setText(
                        summary_lbl.text()
                        + " | Vor letztem Abgleich ignoriert: "
                        + str(skipped_before_sync)
                        + " | Status verworfen: "
                        + str(parse_stats.get("failed_status") or 0)
                        + " | Betrag <= 0: "
                        + str(parse_stats.get("non_positive") or 0)
                        + " | Währung verworfen: "
                        + str(parse_stats.get("wrong_currency") or 0)
                    )
                _set_busy(False)
            except PayPalImportError as err:
                status_lbl.setText(str(err))
                _set_busy(False)
            except Exception as err:
                status_lbl.setText("PayPal-Datei konnte nicht gelesen werden: " + str(err))
                _set_busy(False)

        def _browse_file():
            file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                dialog,
                "PayPal-Datei auswählen",
                str(APP_ROOT),
                "PayPal Exporte (*.csv *.tab *.txt);;Alle Dateien (*.*)",
            )
            if file_path:
                file_edit.setText(file_path)

        def _start_fetch():
            if file_edit.text().strip() == "":
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Keine Datei ausgewählt",
                    "Bitte zuerst eine PayPal-CSV-/TAB-Datei auswählen.",
                )
                return
            _update_sync_labels()
            table.setRowCount(0)
            pending_transactions.clear()
            confirm_btn.setEnabled(False)
            _set_busy(True, "PayPal-Datei wird eingelesen…")
            _read_file()

        def _confirm_import():
            nonlocal loaded_file_max
            if fetched_until == "":
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Keine Datei geprüft",
                    "Bitte zuerst eine PayPal-Datei einlesen.",
                )
                return

            selected_rows = []
            for row_index in range(table.rowCount()):
                check_item = table.item(row_index, 0)
                if check_item is None or check_item.checkState() != QtCore.Qt.Checked:
                    continue
                combo = table.cellWidget(row_index, 7)
                card_id = str(combo.currentData() or "") if combo is not None else ""
                if card_id == "":
                    QtWidgets.QMessageBox.warning(
                        dialog,
                        "Zuordnung fehlt",
                        "Für mindestens eine ausgewählte PayPal-Buchung ist kein Nutzer ausgewählt.",
                    )
                    return
                selected_rows.append((check_item.data(QtCore.Qt.UserRole), card_id))

            reply = QtWidgets.QMessageBox.question(
                dialog,
                "Import bestätigen",
                str(len(selected_rows))
                + " Buchung(en) als Einzahlungen übernehmen und den Abgleich auf "
                + self._format_sync_label(fetched_until)
                + " setzen?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                return

            imported_count = 0
            for transaction_data, card_id in selected_rows:
                import_note = build_import_note(type("Tx", (), transaction_data)())
                ok = self.CardReader.import_paypal_payment(
                    transaction_data,
                    card_id,
                    note=import_note,
                    payer_keys=build_transaction_match_keys(type("Tx", (), transaction_data)()),
                )
                if ok:
                    imported_count += 1

            terminal_config["paypal_last_sync_at"] = fetched_until
            _save_paypal_config()
            self.CardReader.output("PayPal-Abgleich gespeichert.")
            self._record_ui_history(
                "PayPal-Import übernommen",
                str(imported_count)
                + " Buchung(en) | Abgleich bis "
                + self._format_sync_label(fetched_until),
            )
            if hasattr(rules_tab, "refresh_paypal_rules"):
                rules_tab.refresh_paypal_rules()
            self.CardReader.UpdateUi.emit()

            QtWidgets.QMessageBox.information(
                dialog,
                "PayPal-Import abgeschlossen",
                str(imported_count)
                + " Buchung(en) übernommen. Letzter Abgleich: "
                + self._format_sync_label(fetched_until),
            )
            loaded_file_max = None
            _update_sync_labels()
            table.setRowCount(0)
            pending_transactions.clear()
            confirm_btn.setEnabled(False)
            summary_lbl.setText("Abgleich abgeschlossen. Für weitere Buchungen bitte erneut eine Datei einlesen.")
            status_lbl.setText("PayPal-Abgleich abgeschlossen.")

        browse_btn.clicked.connect(_browse_file)
        file_edit.textChanged.connect(lambda text: fetch_btn.setEnabled(text.strip() != ""))
        fetch_btn.clicked.connect(_start_fetch)
        confirm_btn.clicked.connect(_confirm_import)
        close_btn.clicked.connect(dialog.accept)

        _update_sync_labels()
        fetch_btn.setEnabled(False)
        dialog.exec_()
