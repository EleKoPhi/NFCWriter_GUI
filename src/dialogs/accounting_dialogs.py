from PyQt5 import QtWidgets, QtGui, QtCore
from pathlib import Path
from ..config import APP_ROOT, terminal_config, save_terminal_config
from ..paypal_import import (
    build_import_note,
    build_transaction_match_keys,
    inspect_paypal_csv_file,
    parse_sync_timestamp,
    suggest_user_for_transaction,
)
from ..terminal import PRICE_TIER_1, PRICE_TIER_2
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
import os
import shutil


class AccountingDialogsMixin:

    def _edit_accounting_user(self, card_id):
        settings = self.CardReader.get_card_account_settings(card_id)

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Nutzer abrechnen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        name_edit = QtWidgets.QLineEdit(dialog)
        name_edit.setText(str(settings.get("card_name") or ""))

        tariff_combo = QtWidgets.QComboBox(dialog)
        tariff_combo.addItem(PRICE_TIER_1)
        tariff_combo.addItem(PRICE_TIER_2)
        tariff_combo.setCurrentText(str(settings.get("pricing_tier") or PRICE_TIER_1))

        start_balance_spin = QtWidgets.QDoubleSpinBox(dialog)
        start_balance_spin.setDecimals(2)
        start_balance_spin.setRange(-10000.0, 10000.0)
        start_balance_spin.setSingleStep(1.0)
        start_balance_spin.setValue(float(settings.get("account_start_balance") or 0.0))
        start_balance_spin.setSuffix(" EUR")

        form.addRow("Karten-ID:", QtWidgets.QLabel(str(card_id)))
        form.addRow("Name:", name_edit)
        form.addRow("Tarif:", tariff_combo)
        form.addRow("Startsaldo:", start_balance_spin)
        layout.addLayout(form)

        hint = QtWidgets.QLabel(
            "Positiver Startsaldo bedeutet vorhandenes Guthaben. Negativer Startsaldo bedeutet bestehende Schuld."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6b7280; font-size: 10pt;")
        layout.addWidget(hint)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return False

        clean_name = name_edit.text().strip() or "unbekannt"
        self.CardReader.save_card_account_settings(
            card_id,
            card_name=clean_name,
            pricing_tier=tariff_combo.currentText(),
            account_start_balance=float(start_balance_spin.value()),
        )
        self._record_ui_history(
            "Nutzerdaten geändert",
            clean_name
            + " (ID: "
            + str(card_id)
            + ") | "
            + tariff_combo.currentText()
            + " | Startsaldo "
            + self._format_eur(float(start_balance_spin.value())),
        )

        if str(self.CardReader.ActiveCardId) == str(card_id):
            self.CardReader.ActiveCardIdName = clean_name
            self.update_ui()
        return True

    def _book_account_payment(self, card_id, accounting_row=None):
        card_id = str(card_id)
        settings = self.CardReader.get_card_account_settings(card_id)
        card_name = str(settings.get("card_name") or "unbekannt")
        current_balance = float(accounting_row[7]) if accounting_row is not None else 0.0
        suggested_amount = round(abs(current_balance), 2) if current_balance < 0 else 0.0

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Zahlung ohne Kartenkontakt buchen")
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        form = QtWidgets.QFormLayout()

        amount_spin = QtWidgets.QDoubleSpinBox(dialog)
        amount_spin.setDecimals(2)
        amount_spin.setRange(0.01, 10000.0)
        amount_spin.setSingleStep(0.5)
        amount_spin.setValue(suggested_amount if suggested_amount > 0 else 1.0)
        amount_spin.setSuffix(" EUR")

        note_edit = QtWidgets.QLineEdit(dialog)
        note_edit.setText("Online-Zahlung")

        balance_value_lbl = QtWidgets.QLabel(dialog)
        balance_value_lbl.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        balance_value_lbl.setOpenExternalLinks(False)

        form.addRow("Name:", QtWidgets.QLabel(card_name))
        form.addRow("Karten-ID:", QtWidgets.QLabel(card_id))
        form.addRow("Aktueller Kontostand:", balance_value_lbl)
        form.addRow("Zahlung:", amount_spin)
        form.addRow("Notiz:", note_edit)
        layout.addLayout(form)

        preview_lbl = QtWidgets.QLabel("")
        preview_lbl.setWordWrap(True)
        preview_lbl.setStyleSheet("color: #374151; font-size: 10pt;")
        layout.addWidget(preview_lbl)

        hint = QtWidgets.QLabel(
            "Es wird nur ein Geldbetrag gebucht. Die Karte bleibt unverändert und muss nicht präsent sein."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #6b7280; font-size: 10pt;")
        layout.addWidget(hint)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def _update_balance_label():
            if current_balance < 0:
                balance_value_lbl.setText(
                    '<a href="takeover" style="color:#9a3412; text-decoration:none;">'
                    + self._format_eur(current_balance)
                    + "</a>"
                )
                balance_value_lbl.setToolTip("Klick übernimmt die offene Schuld als Zahlungsbetrag.")
            else:
                balance_value_lbl.setText(self._format_eur(current_balance))
                balance_value_lbl.setToolTip("")

        def _update_preview():
            preview_lbl.setText(
                "Kontostand danach: "
                + self._format_eur(current_balance + float(amount_spin.value()))
            )

        balance_value_lbl.linkActivated.connect(
            lambda _link: amount_spin.setValue(suggested_amount) if suggested_amount > 0 else None
        )
        _update_balance_label()
        amount_spin.valueChanged.connect(_update_preview)
        _update_preview()

        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return False

        payment_amount = round(float(amount_spin.value()), 2)
        payment_note = note_edit.text().strip() or "Online-Zahlung"
        confirm_text = (
            "Zahlung ohne Kartenkontakt buchen?\n\n"
            "Name: " + card_name + "\n"
            "Karten-ID: " + card_id + "\n"
            "Zahlung: " + self._format_eur(payment_amount) + "\n"
            "Kontostand danach: " + self._format_eur(current_balance + payment_amount) + "\n"
            "Notiz: " + payment_note
        )
        reply = QtWidgets.QMessageBox.question(
            self,
            "Zahlung bestätigen",
            confirm_text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return False

        ok = self.CardReader.book_account_payment(card_id, payment_amount, note=payment_note)
        if not ok:
            QtWidgets.QMessageBox.warning(
                self,
                "Buchung fehlgeschlagen",
                "Die Zahlung konnte nicht gespeichert werden.",
            )
            return False

        self.CardReader.output("Zahlung ohne Kartenkontakt gespeichert.")
        self._record_ui_history(
            "Zahlung ohne Karte gebucht",
            card_name + " (ID: " + card_id + ") | " + self._format_eur(payment_amount) + " | " + payment_note,
        )
        self.CardReader.UpdateUi.emit()
        return True

    def show_monthly_close_assistant_window(self, parent=None, initial_year=None, initial_month=None):
        dialog = QtWidgets.QDialog(parent or self)
        dialog.setWindowTitle("Monatsabschluss")
        dialog.resize(760, 680)
        layout = QtWidgets.QVBoxLayout(dialog)

        intro = QtWidgets.QLabel(
            "Der Monatsabschluss ist ein geführter Abschluss für einen Monat. "
            "Dabei werden zuerst alle Daten synchronisiert, danach optional neue PayPal-Zahlungen aus einer Datei importiert "
            "und am Ende Monatsrechnung plus Abschlussprotokoll im Sync-Ordner gespeichert."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(intro)

        step1_lbl = QtWidgets.QLabel("1. Monat wählen")
        step1_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        layout.addWidget(step1_lbl)

        form = QtWidgets.QFormLayout()
        start_date = QtCore.QDate.currentDate()
        if initial_year is not None and initial_month is not None:
            start_date = QtCore.QDate(int(initial_year), int(initial_month), 1)
        month_names = [
            "Januar", "Februar", "Maerz", "April", "Mai", "Juni",
            "Juli", "August", "September", "Oktober", "November", "Dezember",
        ]
        month_combo = QtWidgets.QComboBox(dialog)
        for idx, name in enumerate(month_names, start=1):
            month_combo.addItem(name, idx)
        month_combo.setCurrentIndex(max(0, int(start_date.month()) - 1))
        year_spin = QtWidgets.QSpinBox(dialog)
        year_spin.setRange(2020, 2100)
        year_spin.setValue(int(start_date.year()))
        month_row = QtWidgets.QHBoxLayout()
        month_row.addWidget(month_combo)
        month_row.addWidget(year_spin)
        form.addRow("Monat:", month_row)
        layout.addLayout(form)

        step2_lbl = QtWidgets.QLabel("2. Sync-Status prüfen")
        step2_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        layout.addWidget(step2_lbl)

        status_lbl = QtWidgets.QLabel("")
        status_lbl.setWordWrap(True)
        status_lbl.setStyleSheet(
            "color: #374151; font-size: 10pt; background-color: #f3f4f6; border: 1px solid #d1d5db; "
            "border-radius: 6px; padding: 8px;"
        )
        layout.addWidget(status_lbl)

        sync_checks_frame = QtWidgets.QFrame(dialog)
        sync_checks_frame.setStyleSheet(
            "QFrame { background-color: #ffffff; border: 1px solid #e5e7eb; border-radius: 6px; }"
            "QLabel { background: transparent; border: none; }"
        )
        sync_checks_layout = QtWidgets.QGridLayout(sync_checks_frame)
        sync_checks_layout.setContentsMargins(10, 8, 10, 8)
        sync_checks_layout.setHorizontalSpacing(10)
        sync_checks_layout.setVerticalSpacing(6)
        sync_check_labels = {}
        for row, key in enumerate(("sync_root", "conflicts", "month_open", "settings")):
            state_lbl = QtWidgets.QLabel("OFFEN")
            state_lbl.setStyleSheet("color: #b91c1c; font-size: 10pt; font-weight: 700;")
            text_lbl = QtWidgets.QLabel("-")
            text_lbl.setStyleSheet("color: #374151; font-size: 10pt;")
            sync_checks_layout.addWidget(state_lbl, row, 0)
            sync_checks_layout.addWidget(text_lbl, row, 1)
            sync_check_labels[key] = (state_lbl, text_lbl)
        layout.addWidget(sync_checks_frame)

        next_step_lbl = QtWidgets.QLabel("")
        next_step_lbl.setWordWrap(True)
        next_step_lbl.setStyleSheet(
            "color: #374151; font-size: 10pt; background-color: #ffffff; border: 1px solid #e5e7eb; "
            "border-radius: 6px; padding: 8px;"
        )
        layout.addWidget(next_step_lbl)

        step3_lbl = QtWidgets.QLabel("3. PayPal-Buchungen prüfen")
        step3_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        layout.addWidget(step3_lbl)

        paypal_hint_lbl = QtWidgets.QLabel(
            "Falls fuer diesen Monat noch PayPal-Zahlungen importiert werden muessen, oeffne jetzt die PayPal-Ansicht. "
            "Dort kannst du neue PayPal-Dateien einlesen und Zuordnungen pruefen."
        )
        paypal_hint_lbl.setWordWrap(True)
        paypal_hint_lbl.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(paypal_hint_lbl)

        review_btn = QtWidgets.QPushButton("PayPal-Buchungen prüfen…")
        _style_secondary_button(review_btn)
        last_paypal_import_lbl = QtWidgets.QLabel("")
        last_paypal_import_lbl.setWordWrap(True)
        last_paypal_import_lbl.setStyleSheet(
            "color: #374151; font-size: 10pt; background-color: #ffffff; border: 1px solid #e5e7eb; "
            "border-radius: 6px; padding: 8px;"
        )
        review_row = QtWidgets.QHBoxLayout()
        review_row.addWidget(last_paypal_import_lbl, 1)
        review_row.addWidget(review_btn)
        layout.addLayout(review_row)

        step4_lbl = QtWidgets.QLabel("4. Monatsabschluss durchführen")
        step4_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        layout.addWidget(step4_lbl)

        result_lbl = QtWidgets.QLabel("")
        result_lbl.setWordWrap(True)
        result_lbl.setStyleSheet(
            "color: #166534; font-size: 10pt; background-color: #f0fdf4; border: 1px solid #bbf7d0; "
            "border-radius: 6px; padding: 8px;"
        )
        result_lbl.hide()
        layout.addWidget(result_lbl)

        def _month_values():
            return int(year_spin.value()), int(month_combo.currentData() or 1)

        def _refresh_status():
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            year, month = _month_values()
            now_text = datetime.datetime.now().isoformat(timespec="seconds")
            if sync_root:
                try:
                    period = self.CardReader.get_monthly_period(sync_root, year, month, closing_time=now_text)
                    settings_diff = self.CardReader.get_monthly_settings_differences(sync_root)
                    existing = self.CardReader.read_monthly_closing(sync_root, year, month)
                    sync_status = self.CardReader.get_sync_status(sync_root)
                except Exception as err:
                    status_lbl.setText("Sync-Status konnte nicht gelesen werden: " + str(err))
                    for state_lbl, text_lbl in sync_check_labels.values():
                        state_lbl.setText("FEHLT")
                        state_lbl.setStyleSheet("color: #b91c1c; font-size: 10pt; font-weight: 700;")
                        text_lbl.setText("-")
                    next_step_lbl.setText("")
                    return
                text = (
                    "Sync-Ordner: " + sync_root
                    + "\nAbschluss: " + str(period.get("period_start")) + " bis " + str(period.get("period_end_effective"))
                    + ("\nBereits abgeschlossen: ja" if existing else "\nBereits abgeschlossen: nein")
                )
                if settings_diff:
                    text += "\nHinweis: Lokale abrechnungsrelevante Einstellungen weichen von den Sync-Settings ab."
                status_lbl.setText(text)
                checks = {
                    "sync_root": ("Sync-Ordner erreichbar", True),
                    "conflicts": ("Keine offenen Sync-Konflikte", int(sync_status.get("conflicts", 0) or 0) == 0),
                    "month_open": ("Monat noch nicht abgeschlossen", existing is None),
                    "settings": ("Abrechnungsrelevante Settings konsistent", not bool(settings_diff)),
                }
                for key, (label, ok) in checks.items():
                    state_lbl, text_lbl = sync_check_labels[key]
                    state_lbl.setText("OK" if ok else "FEHLT")
                    state_lbl.setStyleSheet(
                        "color: " + ("#166534" if ok else "#b91c1c") + "; font-size: 10pt; font-weight: 700;"
                    )
                    text_lbl.setText(label)

                hints = []
                if int(sync_status.get("conflicts", 0) or 0) > 0:
                    hints.append("Bitte zuerst die offenen Sync-Konflikte loesen.")
                if existing is not None:
                    hints.append("Dieser Monat ist bereits abgeschlossen und kann nicht erneut bearbeitet werden.")
                if settings_diff:
                    hints.append("Bitte die abrechnungsrelevanten Einstellungen mit dem Sync-Stand abgleichen.")
                if not hints:
                    hints.append("Alles bereit. Du kannst den Monatsabschluss jetzt durchfuehren.")

                next_step_lbl.setText("Naechster Schritt: " + " ".join(hints))
            else:
                status_lbl.setText("Kein Sync-Ordner konfiguriert. Bitte zuerst unter Sync einen OneDrive-/Sync-Ordner setzen.")
                for key, label in (
                    ("sync_root", "Sync-Ordner erreichbar"),
                    ("conflicts", "Keine offenen Sync-Konflikte"),
                    ("month_open", "Monat noch nicht abgeschlossen"),
                    ("settings", "Abrechnungsrelevante Settings konsistent"),
                ):
                    state_lbl, text_lbl = sync_check_labels[key]
                    state_lbl.setText("FEHLT")
                    state_lbl.setStyleSheet("color: #b91c1c; font-size: 10pt; font-weight: 700;")
                    text_lbl.setText(label)
                next_step_lbl.setText("Naechster Schritt: Bitte zuerst unter Synchronisation / Backup einen Sync-/OneDrive-Ordner setzen.")
            last_paypal_import_lbl.setText(
                "Letzter PayPal-Import: "
                + self._format_sync_label(str(terminal_config.get("paypal_last_sync_at", "") or ""))
            )

        def _to_naive(value):
            parsed = parse_sync_timestamp(str(value or ""))
            if parsed is None:
                return None
            if parsed.tzinfo is not None:
                return parsed.astimezone().replace(tzinfo=None)
            return parsed

        def _import_paypal_for_period(period, closed_at):
            file_path = paypal_file_edit.text().strip()
            result = {"file": file_path, "imported": 0, "skipped": 0, "unmatched": 0, "copied_to": ""}
            if file_path == "":
                return result
            report = inspect_paypal_csv_file(file_path, currency=str(terminal_config.get("paypal_currency", "EUR") or "EUR").upper())
            users = self.CardReader.get_paypal_user_directory(limit=5000)
            match_rules = self.CardReader.get_paypal_match_rules()
            imported_keys = self.CardReader.get_paypal_imported_keys()
            period_start = datetime.datetime.fromisoformat(str(period.get("period_start")))
            period_end = datetime.datetime.fromisoformat(str(period.get("period_end_effective") or closed_at))
            selected = []
            for tx in list(report.get("transactions") or []):
                tx_dt = _to_naive(tx.initiated_at)
                if tx_dt is None or tx_dt < period_start or tx_dt > period_end:
                    result["skipped"] += 1
                    continue
                if tx.transaction_key in imported_keys:
                    result["skipped"] += 1
                    continue
                suggestion = suggest_user_for_transaction(tx, users, match_rules)
                card_id = str(suggestion.get("card_id") or "")
                if card_id == "":
                    result["unmatched"] += 1
                    continue
                selected.append((tx, card_id))
            if result["unmatched"] > 0:
                raise ValueError(
                    str(result["unmatched"])
                    + " PayPal-Buchung(en) konnten nicht automatisch zugeordnet werden. Bitte PayPal-Buchungen öffnen, Zuordnungen ergänzen und erneut starten."
                )
            for tx, card_id in selected:
                data = {
                    "transaction_key": tx.transaction_key,
                    "transaction_id": tx.transaction_id,
                    "initiated_at": tx.initiated_at,
                    "updated_at": tx.updated_at,
                    "amount": tx.amount,
                    "currency": tx.currency,
                    "payer_name": tx.payer_name,
                    "payer_email": tx.payer_email,
                    "subject": tx.subject,
                    "note": tx.note,
                    "invoice_id": tx.invoice_id,
                }
                if self.CardReader.import_paypal_payment(
                    data,
                    card_id,
                    note=build_import_note(tx),
                    payer_keys=build_transaction_match_keys(tx),
                ):
                    result["imported"] += 1
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            if file_path and os.path.exists(file_path):
                month_key = str(period.get("month"))
                target_dir = Path(sync_root) / "paypal" / "importiert" / month_key[:4]
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / (month_key + "_" + Path(file_path).name)
                shutil.copy2(file_path, str(target))
                result["copied_to"] = str(target)
            return result

        def _run_close():
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            if sync_root == "":
                QtWidgets.QMessageBox.warning(dialog, "Sync fehlt", "Bitte zuerst einen Sync-Ordner konfigurieren.")
                return
            year, month = _month_values()
            if self.CardReader.read_monthly_closing(sync_root, year, month) is not None:
                QtWidgets.QMessageBox.information(
                    dialog,
                    "Monat bereits abgeschlossen",
                    "Für diesen Monat existiert bereits ein Abschluss. Der Monat kann nicht erneut bearbeitet oder abgeschlossen werden.",
                )
                return
            preview_closed_at = datetime.datetime.now().isoformat(timespec="seconds")
            preview_period, preview_rows = self.CardReader.get_monthly_accounting_overview_for_month(
                sync_root=sync_root,
                year=year,
                month=month,
                closing_time=preview_closed_at,
                limit=5000,
            )
            as_of_rows = list(self.CardReader.get_accounting_overview_as_of(end_at=str(preview_period.get("period_end_effective")), limit=5000))
            preview_by_card = {str(row[0]): row for row in preview_rows}
            total_income = round(sum(float(row[4]) for row in preview_rows), 2)
            total_expense = round(sum(float(row[3]) for row in preview_rows), 2)
            total_balance = round(sum(float(row[7]) for row in as_of_rows), 2)
            has_prev_cl = preview_period.get("previous_closing") is not None
            total_carry_over = round(total_balance - total_income + total_expense, 2) if has_prev_cl else 0.0
            active_users = len(preview_rows)
            total_users = len(as_of_rows)
            positive_users = [row for row in as_of_rows if float(row[7]) > 0.009]
            negative_users = [row for row in as_of_rows if float(row[7]) < -0.009]
            positive_with_payment = sum(1 for row in positive_users if float((preview_by_card.get(str(row[0])) or ("", "", "", 0, 0))[4] or 0.0) > 0.009)
            negative_with_payment = sum(1 for row in negative_users if float((preview_by_card.get(str(row[0])) or ("", "", "", 0, 0))[4] or 0.0) > 0.009)
            selected_name = month_names[int(month) - 1] + " " + str(year)
            confirm_dialog = QtWidgets.QDialog(dialog)
            confirm_dialog.setWindowTitle("Monatsabschluss bestätigen")
            confirm_dialog.resize(640, 520)
            confirm_layout = QtWidgets.QVBoxLayout(confirm_dialog)

            intro_lbl = QtWidgets.QLabel("Bitte den Monatsabschluss vor dem Durchführen noch einmal prüfen.")
            intro_lbl.setWordWrap(True)
            intro_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 600;")
            confirm_layout.addWidget(intro_lbl)

            facts_lbl = QtWidgets.QLabel(
                "Monat: " + selected_name
                + "\nZeitraum: " + str(preview_period.get("period_start")) + " bis " + str(preview_period.get("period_end_effective"))
                + "\nLetzter PayPal-Import: " + self._format_sync_label(str(terminal_config.get("paypal_last_sync_at", "") or ""))
            )
            facts_lbl.setWordWrap(True)
            facts_lbl.setStyleSheet(
                "color: #374151; font-size: 10pt; background-color: #f8fafc; border: 1px solid #d1d5db; "
                "border-radius: 8px; padding: 10px;"
            )
            confirm_layout.addWidget(facts_lbl)

            summary_title = QtWidgets.QLabel("Zusammenfassung")
            summary_title.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
            confirm_layout.addWidget(summary_title)

            summary_frame = QtWidgets.QFrame(confirm_dialog)
            summary_frame.setStyleSheet(
                "QFrame { background-color: #ffffff; border: 1px solid #e5e7eb; border-radius: 8px; }"
                "QLabel { background: transparent; border: none; }"
            )
            summary_grid = QtWidgets.QGridLayout(summary_frame)
            summary_grid.setContentsMargins(10, 10, 10, 10)
            summary_grid.setHorizontalSpacing(10)
            summary_grid.setVerticalSpacing(10)

            def _add_summary_box(row, col, title, value, accent="#111827"):
                box = QtWidgets.QFrame(summary_frame)
                box.setStyleSheet(
                    "QFrame { background-color: #f8fafc; border: 1px solid #e5e7eb; border-radius: 8px; }"
                    "QLabel { background: transparent; border: none; }"
                )
                box_layout = QtWidgets.QVBoxLayout(box)
                box_layout.setContentsMargins(10, 8, 10, 8)
                box_layout.setSpacing(2)
                title_lbl = QtWidgets.QLabel(title)
                title_lbl.setStyleSheet("color: #6b7280; font-size: 9pt; font-weight: 600;")
                value_lbl = QtWidgets.QLabel(value)
                value_lbl.setWordWrap(True)
                value_lbl.setStyleSheet("color: " + accent + "; font-size: 13pt; font-weight: 700;")
                box_layout.addWidget(title_lbl)
                box_layout.addWidget(value_lbl)
                summary_grid.addWidget(box, row, col)

            def _add_balance_box(row, col, title, count_text, detail_text, accent):
                box = QtWidgets.QFrame(summary_frame)
                box.setStyleSheet(
                    "QFrame { background-color: #f8fafc; border: 1px solid #e5e7eb; border-radius: 8px; }"
                    "QLabel { background: transparent; border: none; }"
                )
                box_layout = QtWidgets.QVBoxLayout(box)
                box_layout.setContentsMargins(10, 8, 10, 8)
                box_layout.setSpacing(2)
                title_lbl = QtWidgets.QLabel(title)
                title_lbl.setStyleSheet("color: #6b7280; font-size: 9pt; font-weight: 600;")
                count_lbl = QtWidgets.QLabel(count_text)
                count_lbl.setStyleSheet("color: " + accent + "; font-size: 13pt; font-weight: 700;")
                detail_lbl = QtWidgets.QLabel(detail_text)
                detail_lbl.setWordWrap(True)
                detail_lbl.setStyleSheet("color: #6b7280; font-size: 8.5pt;")
                box_layout.addWidget(title_lbl)
                box_layout.addWidget(count_lbl)
                box_layout.addWidget(detail_lbl)
                summary_grid.addWidget(box, row, col)

            _add_summary_box(0, 0, "Übertrag Vormonat", self._format_eur(total_carry_over), "#1d4ed8")
            _add_summary_box(0, 1, "Aufladungen", self._format_eur(total_income), "#166534")
            _add_summary_box(0, 2, "Abbuchungen", self._format_eur(total_expense), "#9a3412")
            _add_summary_box(1, 0, "Kontostand gesamt", self._format_eur(total_balance), "#111827")
            _add_balance_box(
                1, 1,
                "Positiver Kontostand",
                str(len(positive_users)),
                "Mit Einzahlung: " + str(positive_with_payment),
                "#166534",
            )
            _add_balance_box(
                1, 2,
                "Negativer Kontostand",
                str(len(negative_users)),
                "Mit Einzahlung: " + str(negative_with_payment),
                "#b91c1c",
            )
            confirm_layout.addWidget(summary_frame)

            warning_lbl = QtWidgets.QLabel(
                "Nach dem Monatsabschluss gilt dieser Monat als abgeschlossen und kann nicht mehr weiter bearbeitet werden.\n"
                "Spaetere Buchungen werden dem naechsten offenen Monat zugerechnet."
            )
            warning_lbl.setWordWrap(True)
            warning_lbl.setStyleSheet(
                "color: #9a3412; font-size: 10pt; background-color: #fff7ed; border: 1px solid #fdba74; "
                "border-radius: 8px; padding: 10px;"
            )
            confirm_layout.addWidget(warning_lbl)

            confirm_btn_row = QtWidgets.QHBoxLayout()
            cancel_btn = QtWidgets.QPushButton("Abbrechen")
            confirm_btn = QtWidgets.QPushButton("Durchführen")
            _style_secondary_button(cancel_btn)
            _style_primary_button(confirm_btn)
            confirm_btn_row.addStretch()
            confirm_btn_row.addWidget(cancel_btn)
            confirm_btn_row.addWidget(confirm_btn)
            confirm_layout.addLayout(confirm_btn_row)

            cancel_btn.clicked.connect(confirm_dialog.reject)
            confirm_btn.clicked.connect(confirm_dialog.accept)
            if confirm_dialog.exec_() != QtWidgets.QDialog.Accepted:
                return
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                closed_at = datetime.datetime.now().isoformat(timespec="seconds")
                self.CardReader.ensure_monthly_accounting_settings(sync_root)
                first_sync = self.CardReader.run_total_sync(sync_root)
                if int(first_sync.get("conflicts", 0) or 0) > 0:
                    raise ValueError("Es gibt offene Sync-Konflikte. Monatsabschluss wurde abgebrochen.")
                invoice_result = self.CardReader.export_monthly_invoice(sync_root, year, month, closing_time=closed_at, overwrite=False)
                closing = self.CardReader.write_monthly_closing(
                    sync_root,
                    year,
                    month,
                    closed_at=closed_at,
                    invoice_result=invoice_result,
                    sync_result={
                        "first": {"imported_rows": first_sync.get("imported_rows", 0), "exported": first_sync.get("exported", False)},
                        "final": {"imported_rows": first_sync.get("imported_rows", 0), "exported": first_sync.get("exported", False)},
                    },
                    paypal_result={"last_import_at": str(terminal_config.get("paypal_last_sync_at", "") or "")},
                )
            except Exception as err:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(dialog, "Monatsabschluss fehlgeschlagen", str(err))
                _refresh_status()
                return
            QtWidgets.QApplication.restoreOverrideCursor()
            result_lbl.setText(
                "Monatsabschluss abgeschlossen.\n"
                + "XLSX: " + str(invoice_result.get("xlsx_path")) + "\n"
                + "PDF: " + str(invoice_result.get("pdf_path")) + "\n"
                + "Protokoll: " + str(closing.get("path"))
            )
            result_lbl.show()
            self._record_ui_history("Monatsabschluss", str(closing.get("month")) + " | " + str(closing.get("period_end_effective")))
            self.CardReader.output("Monatsabschluss abgeschlossen.")
            self.CardReader.UpdateUi.emit()
            _refresh_status()

        btn_row = QtWidgets.QHBoxLayout()
        run_btn = QtWidgets.QPushButton("Monatsabschluss durchführen")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_primary_button(run_btn)
        _style_secondary_button(close_btn)
        btn_row.addWidget(run_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        month_combo.currentIndexChanged.connect(lambda *_: _refresh_status())
        year_spin.valueChanged.connect(lambda *_: _refresh_status())
        run_btn.clicked.connect(_run_close)
        review_btn.clicked.connect(self.show_paypal_import_window)
        close_btn.clicked.connect(dialog.accept)
        _refresh_status()
        dialog.exec_()

    def show_monthly_accounting_window(self, parent=None):
        dialog = QtWidgets.QDialog(parent or self)
        dialog.setWindowTitle("Monatsabrechnung")
        dialog.resize(1120, 860)
        layout = QtWidgets.QVBoxLayout(dialog)

        control_row = QtWidgets.QHBoxLayout()
        month_names = [
            "Januar", "Februar", "Maerz", "April", "Mai", "Juni",
            "Juli", "August", "September", "Oktober", "November", "Dezember",
        ]
        today_date = QtCore.QDate.currentDate()
        month_combo = QtWidgets.QComboBox(dialog)
        for idx, name in enumerate(month_names, start=1):
            month_combo.addItem(name, idx)
        month_combo.setCurrentIndex(max(0, today_date.month() - 1))
        year_spin = QtWidgets.QSpinBox(dialog)
        year_spin.setRange(2020, 2100)
        year_spin.setValue(today_date.year())
        refresh_btn = QtWidgets.QPushButton("Aktualisieren")
        control_row.addWidget(QtWidgets.QLabel("Monat:"))
        control_row.addWidget(month_combo)
        control_row.addWidget(year_spin)
        control_row.addWidget(refresh_btn)
        control_row.addStretch()
        layout.addLayout(control_row)

        intro_lbl = QtWidgets.QLabel(
            "Abrechnungszeitraum und Nutzerwerte des gewählten Monats."
        )
        intro_lbl.setWordWrap(True)
        intro_lbl.setStyleSheet("color: #9ca3af; font-size: 9pt; background: transparent;")
        layout.addWidget(intro_lbl)

        status_frame = QtWidgets.QFrame(dialog)
        status_frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
        status_frame.setStyleSheet(
            "QFrame { background-color: #f8fafc; border: 1px solid #d1d5db; border-radius: 10px; }"
            "QLabel { background: transparent; border: none; }"
        )
        status_layout = QtWidgets.QVBoxLayout(status_frame)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(8)

        period_lbl = QtWidgets.QLabel("")
        period_lbl.setWordWrap(True)
        period_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 600;")
        status_layout.addWidget(period_lbl)

        status_grid = QtWidgets.QGridLayout()
        status_grid.setHorizontalSpacing(10)
        status_grid.setVerticalSpacing(8)
        metric_labels = {}

        def _add_metric_card(row, column, key, title, accent="#111827"):
            frame = QtWidgets.QFrame(status_frame)
            frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
            frame.setStyleSheet(
                "QFrame { background-color: white; border: 1px solid #e5e7eb; border-radius: 8px; }"
                "QLabel { background: transparent; border: none; }"
            )
            card_layout = QtWidgets.QVBoxLayout(frame)
            card_layout.setContentsMargins(10, 8, 10, 8)
            card_layout.setSpacing(2)
            title_lbl = QtWidgets.QLabel(title)
            title_lbl.setStyleSheet("color: #6b7280; font-size: 9pt; font-weight: 600;")
            value_lbl = QtWidgets.QLabel("-")
            value_lbl.setStyleSheet("color: " + accent + "; font-size: 12pt; font-weight: 700;")
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)
            status_grid.addWidget(frame, row, column)
            metric_labels[key] = value_lbl

        _add_metric_card(0, 0, "users", "Nutzer", "#1d4ed8")
        _add_metric_card(0, 1, "debits", "Abbuchungen", "#9a3412")
        _add_metric_card(0, 2, "topups", "Aufladungen", "#166534")
        _add_metric_card(0, 3, "carry_over", "Übertrag Vormonat", "#111827")
        _add_metric_card(0, 4, "balance", "Kontostand gesamt", "#111827")
        status_layout.addLayout(status_grid)

        status_hint_lbl = QtWidgets.QLabel("")
        status_hint_lbl.setWordWrap(True)
        status_hint_lbl.setStyleSheet(
            "color: #374151; font-size: 10pt; background-color: #ffffff; "
            "border: 1px solid #e5e7eb; border-radius: 8px; padding: 8px;"
        )
        status_layout.addWidget(status_hint_lbl)
        layout.addWidget(status_frame)

        model = QtGui.QStandardItemModel()
        monthly_headers = [
            "Karten-ID", "Name", "Tarif", "Übertrag Vormonat", "Abbuchungen", "Aufladungen",
            "Verbr. Credits", "Verbr. EUR", "Verbl. Credits", "Verbl. EUR",
            "Kontostand", "Preis/Kaffee", "Letzte Aktivität",
        ]
        monthly_header_tooltips = [
            "Karten-ID",
            "Name",
            "Tarif",
            "Kontostand am Ende des Vormonats (Basis für diesen Monat)",
            "Abbuchungen im gewählten Monat",
            "Aufladungen und Einzahlungen im gewählten Monat",
            "Verbrauchte Credits im gewählten Monat",
            "Euro-Gegenwert der verbrauchten Credits im gewählten Monat",
            "Verbleibende Credits zum Monatsende",
            "Euro-Gegenwert der verbleibenden Credits zum Monatsende",
            "Kontostand zum Monatsende",
            "Preis pro Kaffee / Credit",
            "Letzte Aktivität im gewählten Monat oder bis Monatsende",
        ]
        _set_model_headers(model, monthly_headers, dict(zip(monthly_headers, monthly_header_tooltips)))
        proxy = _make_proxy(model)
        view = _make_table_view()
        view.setSortingEnabled(False)
        view.setModel(proxy)
        view.horizontalHeader().setStretchLastSection(False)
        view.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        view.horizontalHeader().setSectionResizeMode(10, QtWidgets.QHeaderView.ResizeToContents)
        view.horizontalHeader().setSectionResizeMode(11, QtWidgets.QHeaderView.Stretch)
        view.verticalHeader().setDefaultSectionSize(22)
        layout.addWidget(view)

        btn_row = QtWidgets.QHBoxLayout()
        close_start_btn = QtWidgets.QPushButton("Monatsabschluss starten…")
        export_current_btn = QtWidgets.QPushButton("Aktuellen Stand exportieren")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_primary_button(close_start_btn)
        _style_secondary_button(export_current_btn)
        _style_secondary_button(close_btn)
        btn_row.addWidget(close_start_btn)
        btn_row.addWidget(export_current_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        close_frame = QtWidgets.QFrame(dialog)
        close_frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
        close_frame.setStyleSheet(
            "QFrame { background-color: #f8fafc; border: 1px solid #d1d5db; border-radius: 10px; }"
            "QLabel { background: transparent; border: none; }"
        )
        close_frame.hide()
        close_layout = QtWidgets.QVBoxLayout(close_frame)
        close_layout.setContentsMargins(12, 10, 12, 10)
        close_layout.setSpacing(8)

        close_intro = QtWidgets.QLabel(
            "Der Monatsabschluss synchronisiert alle Daten, importiert automatisch zuordenbare PayPal-Zahlungen bis zum Abschlusszeitpunkt "
            "und legt Rechnung sowie Abschlussprotokoll im Sync-Ordner ab."
        )
        close_intro.setWordWrap(True)
        close_intro.setStyleSheet("color: #4b5563; font-size: 10pt;")
        close_layout.addWidget(close_intro)

        step1_lbl = QtWidgets.QLabel("1. Zeitraum und Sync-Status prüfen")
        step1_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        close_layout.addWidget(step1_lbl)

        close_status_lbl = QtWidgets.QLabel("")
        close_status_lbl.setWordWrap(True)
        close_status_lbl.setStyleSheet(
            "color: #374151; font-size: 10pt; background-color: white; border: 1px solid #e5e7eb; "
            "border-radius: 8px; padding: 8px;"
        )
        close_layout.addWidget(close_status_lbl)

        step2_lbl = QtWidgets.QLabel("2. Optional PayPal-Datei für diesen Abschluss auswählen")
        step2_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        close_layout.addWidget(step2_lbl)

        close_form = QtWidgets.QFormLayout()
        paypal_file_edit = QtWidgets.QLineEdit(dialog)
        paypal_file_edit.setPlaceholderText("Optional: PayPal-CSV/TAB für diesen Abschluss")
        browse_btn = QtWidgets.QPushButton("Auswählen…")
        paypal_row = QtWidgets.QHBoxLayout()
        paypal_row.addWidget(paypal_file_edit, 1)
        paypal_row.addWidget(browse_btn)
        close_form.addRow("PayPal-Datei:", paypal_row)
        close_layout.addLayout(close_form)

        close_result_lbl = QtWidgets.QLabel("")
        close_result_lbl.setWordWrap(True)
        close_result_lbl.setStyleSheet(
            "color: #166534; font-size: 10pt; background-color: #f0fdf4; border: 1px solid #bbf7d0; "
            "border-radius: 8px; padding: 8px;"
        )
        close_result_lbl.hide()
        close_layout.addWidget(close_result_lbl)

        step3_lbl = QtWidgets.QLabel("3. Monatsabschluss ausführen")
        step3_lbl.setStyleSheet("color: #111827; font-size: 10pt; font-weight: 700;")
        close_layout.addWidget(step3_lbl)

        close_action_row = QtWidgets.QHBoxLayout()
        run_close_btn = QtWidgets.QPushButton("Monatsabschluss durchführen")
        paypal_bookings_btn = QtWidgets.QPushButton("PayPal-Buchungen…")
        _style_primary_button(run_close_btn)
        _style_secondary_button(paypal_bookings_btn)
        close_action_row.addWidget(paypal_bookings_btn)
        close_action_row.addStretch()
        close_action_row.addWidget(run_close_btn)
        close_layout.addLayout(close_action_row)
        layout.addWidget(close_frame)

        rows_cache = []

        def _month_bounds():
            year, month = _month_values()
            start_date = QtCore.QDate(year, month, 1)
            end_date = start_date.addMonths(1).addDays(-1)
            return start_date, end_date

        def _balance_item(value):
            # Fix #7: positive balance shown in green for consistency with accounting window
            item = _make_item(self._format_eur(value))
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            if float(value) < -0.009:
                item.setForeground(QtGui.QBrush(QtGui.QColor("#b91c1c")))
            elif float(value) > 0.009:
                item.setForeground(QtGui.QBrush(QtGui.QColor("#166534")))
            else:
                item.setForeground(QtGui.QBrush(QtGui.QColor("#111827")))
            return item

        def _summary_item(text, color="#111827"):
            item = _make_item(text)
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QtGui.QBrush(QtGui.QColor(color)))
            item.setBackground(QtGui.QBrush(QtGui.QColor("#f3f4f6")))
            return item

        def _format_credits_eur(credits, price_per_credit):
            if str(credits) == "-":
                return "-"
            credit_count = int(credits)
            return self._format_eur(float(credit_count) * float(price_per_credit))

        def _month_values():
            return int(year_spin.value()), int(month_combo.currentData() or 1)

        def _to_naive(value):
            parsed = parse_sync_timestamp(str(value or ""))
            if parsed is None:
                return None
            if parsed.tzinfo is not None:
                return parsed.astimezone().replace(tzinfo=None)
            return parsed

        def _browse_paypal_file():
            file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                dialog,
                "PayPal-Datei auswählen",
                str(APP_ROOT),
                "PayPal Exporte (*.csv *.tab *.txt);;Alle Dateien (*.*)",
            )
            if file_path:
                paypal_file_edit.setText(file_path)

        def _refresh_close_status():
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            year, month = _month_values()
            now_text = datetime.datetime.now().isoformat(timespec="seconds")
            if sync_root:
                try:
                    period = self.CardReader.get_monthly_period(sync_root, year, month, closing_time=now_text)
                    settings_diff = self.CardReader.get_monthly_settings_differences(sync_root)
                    existing = self.CardReader.read_monthly_closing(sync_root, year, month)
                except Exception as err:
                    close_status_lbl.setText("Sync-Status konnte nicht gelesen werden: " + str(err))
                    return
                text = (
                    "Sync-Ordner: " + sync_root
                    + "\nAbschlusszeitraum: " + str(period.get("period_start")) + " bis " + str(period.get("period_end_effective"))
                    + ("\nBereits abgeschlossen: ja" if existing else "\nBereits abgeschlossen: nein")
                )
                if settings_diff:
                    text += "\nHinweis: Lokale abrechnungsrelevante Einstellungen weichen von den Sync-Settings ab."
                close_status_lbl.setText(text)
            else:
                close_status_lbl.setText("Kein Sync-Ordner konfiguriert. Bitte zuerst unter Sync einen OneDrive-/Sync-Ordner setzen.")

        def _import_paypal_for_period(period, closed_at):
            file_path = paypal_file_edit.text().strip()
            result = {"file": file_path, "imported": 0, "skipped": 0, "unmatched": 0, "copied_to": ""}
            if file_path == "":
                return result
            report = inspect_paypal_csv_file(file_path, currency=str(terminal_config.get("paypal_currency", "EUR") or "EUR").upper())
            users = self.CardReader.get_paypal_user_directory(limit=5000)
            match_rules = self.CardReader.get_paypal_match_rules()
            imported_keys = self.CardReader.get_paypal_imported_keys()
            period_start = datetime.datetime.fromisoformat(str(period.get("period_start")))
            period_end = datetime.datetime.fromisoformat(str(period.get("period_end_effective") or closed_at))
            selected = []
            for tx in list(report.get("transactions") or []):
                tx_dt = _to_naive(tx.initiated_at)
                if tx_dt is None or tx_dt < period_start or tx_dt > period_end:
                    result["skipped"] += 1
                    continue
                if tx.transaction_key in imported_keys:
                    result["skipped"] += 1
                    continue
                suggestion = suggest_user_for_transaction(tx, users, match_rules)
                card_id = str(suggestion.get("card_id") or "")
                if card_id == "":
                    result["unmatched"] += 1
                    continue
                selected.append((tx, card_id))
            if result["unmatched"] > 0:
                raise ValueError(
                    str(result["unmatched"])
                    + " PayPal-Buchung(en) konnten nicht automatisch zugeordnet werden. Bitte PayPal-Buchungen öffnen, Zuordnungen ergänzen und erneut starten."
                )
            for tx, card_id in selected:
                data = {
                    "transaction_key": tx.transaction_key,
                    "transaction_id": tx.transaction_id,
                    "initiated_at": tx.initiated_at,
                    "updated_at": tx.updated_at,
                    "amount": tx.amount,
                    "currency": tx.currency,
                    "payer_name": tx.payer_name,
                    "payer_email": tx.payer_email,
                    "subject": tx.subject,
                    "note": tx.note,
                    "invoice_id": tx.invoice_id,
                }
                if self.CardReader.import_paypal_payment(
                    data,
                    card_id,
                    note=build_import_note(tx),
                    payer_keys=build_transaction_match_keys(tx),
                ):
                    result["imported"] += 1
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            if file_path and os.path.exists(file_path):
                month_key = str(period.get("month"))
                target_dir = Path(sync_root) / "paypal" / "importiert" / month_key[:4]
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / (month_key + "_" + Path(file_path).name)
                shutil.copy2(file_path, str(target))
                result["copied_to"] = str(target)
            return result

        def _run_close():
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            if sync_root == "":
                QtWidgets.QMessageBox.warning(dialog, "Sync fehlt", "Bitte zuerst einen Sync-Ordner konfigurieren.")
                return
            year, month = _month_values()
            if self.CardReader.read_monthly_closing(sync_root, year, month) is not None:
                reply = QtWidgets.QMessageBox.question(
                    dialog,
                    "Monat bereits abgeschlossen",
                    "Für diesen Monat existiert bereits ein Abschluss. Trotzdem eine neue Rechnungsversion erzeugen?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                )
                if reply != QtWidgets.QMessageBox.Yes:
                    return
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            try:
                closed_at = datetime.datetime.now().isoformat(timespec="seconds")
                self.CardReader.ensure_monthly_accounting_settings(sync_root)
                first_sync = self.CardReader.run_total_sync(sync_root)
                if int(first_sync.get("conflicts", 0) or 0) > 0:
                    raise ValueError("Es gibt offene Sync-Konflikte. Monatsabschluss wurde abgebrochen.")
                period = self.CardReader.get_monthly_period(sync_root, year, month, closing_time=closed_at)
                paypal_result = _import_paypal_for_period(period, closed_at)
                final_sync = self.CardReader.run_total_sync(sync_root)
                if int(final_sync.get("conflicts", 0) or 0) > 0:
                    raise ValueError("Nach dem PayPal-Import gibt es offene Sync-Konflikte. Monatsabschluss wurde abgebrochen.")
                invoice_result = self.CardReader.export_monthly_invoice(sync_root, year, month, closing_time=closed_at, overwrite=False)
                closing = self.CardReader.write_monthly_closing(
                    sync_root,
                    year,
                    month,
                    closed_at=closed_at,
                    invoice_result=invoice_result,
                    sync_result={
                        "first": {"imported_rows": first_sync.get("imported_rows", 0), "exported": first_sync.get("exported", False)},
                        "final": {"imported_rows": final_sync.get("imported_rows", 0), "exported": final_sync.get("exported", False)},
                    },
                    paypal_result=paypal_result,
                )
            except Exception as err:
                QtWidgets.QApplication.restoreOverrideCursor()
                QtWidgets.QMessageBox.warning(dialog, "Monatsabschluss fehlgeschlagen", str(err))
                _refresh_close_status()
                return
            QtWidgets.QApplication.restoreOverrideCursor()
            close_result_lbl.setText(
                "Monatsabschluss abgeschlossen.\n"
                + "XLSX: " + str(invoice_result.get("xlsx_path")) + "\n"
                + "PDF: " + str(invoice_result.get("pdf_path")) + "\n"
                + "Protokoll: " + str(closing.get("path")) + "\n"
                + "PayPal importiert: " + str(paypal_result.get("imported", 0))
            )
            close_result_lbl.show()
            self._record_ui_history("Monatsabschluss", str(closing.get("month")) + " | " + str(closing.get("period_end_effective")))
            self.CardReader.output("Monatsabschluss abgeschlossen.")
            self.CardReader.UpdateUi.emit()
            _refresh_close_status()
            _refresh()

        def _refresh():
            nonlocal rows_cache
            start_date, end_date = _month_bounds()
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            period = None
            has_previous_closing = False
            if sync_root:
                period, rows_cache = self.CardReader.get_monthly_accounting_overview_for_month(
                    sync_root,
                    start_date.year(),
                    start_date.month(),
                    limit=5000,
                )
                start_text = str(period.get("period_start"))
                end_text = str(period.get("period_end_effective"))
                has_previous_closing = period.get("previous_closing") is not None
            else:
                start_text = start_date.toString("yyyy-MM-dd") + "T00:00:00"
                end_text = end_date.toString("yyyy-MM-dd") + "T23:59:59"
                rows_cache = list(self.CardReader.get_monthly_accounting_overview(start_text, end_text, limit=5000))
            model.setRowCount(0)

            total_debits = 0.0
            total_topups = 0.0
            total_credits = 0
            total_remaining_credits = 0
            total_credits_eur = 0.0
            total_remaining_credits_eur = 0.0
            total_balance = 0.0
            credit_sum = 0.0
            receivable_sum = 0.0

            for row in rows_cache:
                total_debits += float(row[3])
                total_topups += float(row[4])
                total_credits += int(row[5])
                total_credits_eur += float(row[5]) * float(row[8])
                if str(row[6]) != "-":
                    total_remaining_credits += int(row[6])
                    total_remaining_credits_eur += float(row[6]) * float(row[8])
                total_balance += float(row[7])
                credit_sum += max(0.0, float(row[7]))
                receivable_sum += abs(min(0.0, float(row[7])))

            total_carry_over = round(total_balance - total_topups + total_debits, 2) if has_previous_closing else 0.0
            model.appendRow([
                _summary_item("SUMME"),
                _summary_item(str(len(rows_cache)) + " Nutzer"),
                _summary_item("-"),
                _summary_item(
                    self._format_eur(total_carry_over),
                    "#b91c1c" if total_carry_over < -0.009 else "#111827",
                ),
                _summary_item(self._format_eur(total_debits)),
                _summary_item(self._format_eur(total_topups)),
                _summary_item(str(total_credits)),
                _summary_item(self._format_eur(total_credits_eur)),
                _summary_item(str(total_remaining_credits)),
                _summary_item(self._format_eur(total_remaining_credits_eur)),
                _summary_item(
                    self._format_eur(total_balance),
                    "#b91c1c" if total_balance < -0.009 else "#111827",
                ),
                _summary_item("-"),
                _summary_item("Guthaben " + self._format_eur(credit_sum) + " | Ausstände " + self._format_eur(receivable_sum)),
            ])

            for row in rows_cache:
                carry_over = round(float(row[7]) - float(row[4]) + float(row[3]), 2) if has_previous_closing else 0.0
                model.appendRow([
                    _make_item(row[0]),
                    _make_item(row[1]),
                    _make_item(row[2]),
                    _balance_item(carry_over),
                    _make_item(self._format_eur(row[3])),
                    _make_item(self._format_eur(row[4])),
                    _make_item(row[5]),
                    _make_item(_format_credits_eur(row[5], row[8])),
                    _make_item(row[6]),
                    _make_item(_format_credits_eur(row[6], row[8])),
                    _balance_item(row[7]),
                    _make_item(self._format_eur(row[8])),
                    _make_item(row[9] or "-"),
                ])

            today = QtCore.QDate.currentDate()
            month_title = month_names[start_date.month() - 1] + " " + str(start_date.year())
            if start_date <= today <= end_date:
                status = "Laufender Monat"
                color = "#9a3412"
            elif start_date > today:
                status = "Zukünftiger Monat"
                color = "#9a3412"
            else:
                status = "Vergangener Monat"
                color = "#166534"
            close_state = "Kein Abschluss gespeichert"
            if period is not None and period.get("is_closed"):
                close_state = "Abgeschlossen am " + str(period.get("period_end_effective"))

            period_lbl.setStyleSheet("color: " + color + "; font-size: 10pt; font-weight: 600; background: transparent;")
            period_lbl.setText(
                month_title
                + ": "
                + start_text
                + " bis "
                + end_text
                + " | "
                + status
                + " | "
                + close_state
            )

            metric_labels["users"].setText(str(len(rows_cache)))
            metric_labels["debits"].setText(self._format_eur(total_debits))
            metric_labels["topups"].setText(self._format_eur(total_topups))
            metric_labels["carry_over"].setText(self._format_eur(total_carry_over) if has_previous_closing else "-")
            metric_labels["carry_over"].setStyleSheet(
                "color: "
                + ("#b91c1c" if total_carry_over < -0.009 else "#166534" if total_carry_over > 0.009 else "#111827")
                + "; font-size: 15pt; font-weight: 700;"
            )
            metric_labels["balance"].setText(self._format_eur(total_balance))
            metric_labels["balance"].setStyleSheet(
                "color: "
                + ("#b91c1c" if total_balance < -0.009 else "#166534" if total_balance > 0.009 else "#111827")
                + "; font-size: 15pt; font-weight: 700;"
            )

            if sync_root:
                export_current_btn.setEnabled(True)
                close_start_btn.setEnabled(True)
                status_hint_lbl.setText(
                    "Der Export 'Aktuellen Stand exportieren' speichert die gerade angezeigte Tabelle an einen frei gewählten Ort. "
                    "Der Monatsabschluss oeffnet einen eigenen Assistenten mit Sync-Pruefung, optionalem PayPal-Import "
                    "und anschliessender Erstellung von Monatsrechnung plus Abschlussprotokoll."
                )
            else:
                export_current_btn.setEnabled(True)
                close_start_btn.setEnabled(False)
                status_hint_lbl.setText(
                    "Kein Sync-Ordner gesetzt. Du kannst den aktuell angezeigten Stand trotzdem lokal als Excel-Datei exportieren. "
                    "Für Monatsabschluss und offizielle Monatsrechnung muss zuerst ein Sync-/OneDrive-Ordner gesetzt werden."
                )
            _refresh_close_status()

        def _export_current_state():
            start_date, _end_date = _month_bounds()
            year, month = _month_values()
            sync_root = str(terminal_config.get("sync_root", "") or "").strip()
            export_period, _export_rows = self.CardReader.get_monthly_accounting_overview_for_month(
                year=year,
                month=month,
                sync_root=sync_root,
                closing_time=datetime.datetime.now().isoformat(timespec="seconds"),
                limit=5000,
            )
            has_previous_closing_exp = export_period.get("previous_closing") is not None
            file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                dialog,
                "Aktuellen Stand exportieren",
                str(APP_ROOT / ("monatsstand_" + start_date.toString("yyyy-MM-dd")[:7] + ".xlsx")),
                "Excel Dateien (*.xlsx)",
            )
            if not file_path:
                return
            if not str(file_path).lower().endswith(".xlsx"):
                file_path += ".xlsx"
            headers = [
                "karten_id", "name", "tarif", "uebertrag_vormonat_eur", "abbuchungen_eur", "aufladungen_eur",
                "verbrauch_credits", "verbrauch_credits_eur",
                "verbleibende_credits", "verbleibende_credits_eur",
                "kontostand_eur", "preis_pro_kaffee_eur", "letzte_aktivitaet",
            ]
            total_debits = sum(float(row[3]) for row in rows_cache)
            total_topups = sum(float(row[4]) for row in rows_cache)
            total_credits = sum(int(row[5]) for row in rows_cache)
            total_credits_eur = sum(float(row[5]) * float(row[8]) for row in rows_cache)
            total_remaining = sum(int(row[6]) for row in rows_cache if str(row[6]) != "-")
            total_remaining_eur = sum(float(row[6]) * float(row[8]) for row in rows_cache if str(row[6]) != "-")
            total_balance = sum(float(row[7]) for row in rows_cache)
            total_carry_over_export = round(total_balance - total_topups + total_debits, 2) if has_previous_closing_exp else 0.0
            export_rows = [[
                "SUMME",
                str(len(rows_cache)) + " Nutzer",
                "",
                total_carry_over_export,
                round(total_debits, 2),
                round(total_topups, 2),
                int(total_credits),
                round(total_credits_eur, 2),
                int(total_remaining),
                round(total_remaining_eur, 2),
                round(total_balance, 2),
                "",
                "",
            ]]
            for row in rows_cache:
                export_rows.append([
                    row[0],
                    row[1],
                    row[2],
                    round(float(row[7]) - float(row[4]) + float(row[3]), 2) if has_previous_closing_exp else 0.0,
                    row[3],
                    row[4],
                    row[5],
                    round(float(row[5]) * float(row[8]), 2),
                    row[6],
                    "" if str(row[6]) == "-" else round(float(row[6]) * float(row[8]), 2),
                    row[7],
                    row[8],
                    row[9],
                ])
            subtitle = (
                "Stand: "
                + str(export_period.get("period_start"))
                + " bis "
                + str(export_period.get("period_end_effective"))
            )
            self.CardReader._write_invoice_xlsx(
                str(file_path),
                "Aktueller Stand",
                subtitle,
                headers,
                export_rows,
            )
            QtWidgets.QMessageBox.information(dialog, "Export abgeschlossen", "Exportiert nach:\n" + file_path)

        refresh_btn.clicked.connect(_refresh)
        month_combo.currentIndexChanged.connect(lambda *_: _refresh())
        year_spin.valueChanged.connect(lambda *_: _refresh())
        export_current_btn.clicked.connect(_export_current_state)
        close_start_btn.clicked.connect(
            lambda: (
                self.show_monthly_close_assistant_window(
                    dialog,
                    initial_year=_month_values()[0],
                    initial_month=_month_values()[1],
                ),
                _refresh(),
            )
        )
        browse_btn.clicked.connect(_browse_paypal_file)
        run_close_btn.clicked.connect(_run_close)
        paypal_bookings_btn.clicked.connect(self.show_paypal_import_window)
        close_btn.clicked.connect(dialog.accept)
        _refresh()
        dialog.exec_()

    def show_accounting_statistics_window(self, parent=None):
        dialog = QtWidgets.QDialog(parent or self)
        dialog.setWindowTitle("Statistik")
        dialog.resize(1120, 620)
        layout = QtWidgets.QVBoxLayout(dialog)

        control_row = QtWidgets.QHBoxLayout()
        year_spin = QtWidgets.QSpinBox(dialog)
        year_spin.setRange(2020, 2100)
        year_spin.setValue(QtCore.QDate.currentDate().year())
        dallmayr_spin = QtWidgets.QDoubleSpinBox(dialog)
        dallmayr_spin.setLocale(QtCore.QLocale(QtCore.QLocale.German, QtCore.QLocale.Germany))
        dallmayr_spin.setRange(0.0, 20.0)
        dallmayr_spin.setDecimals(2)
        dallmayr_spin.setSingleStep(0.1)
        dallmayr_spin.setSuffix(" EUR")
        dallmayr_spin.setValue(float(terminal_config.get("dallmayr_espresso_price", 1.0) or 1.0))
        refresh_btn = QtWidgets.QPushButton("Aktualisieren")
        control_row.addWidget(QtWidgets.QLabel("Jahr:"))
        control_row.addWidget(year_spin)
        control_row.addWidget(QtWidgets.QLabel("Dallmayr Espresso:"))
        control_row.addWidget(dallmayr_spin)
        control_row.addWidget(refresh_btn)
        control_row.addStretch()
        layout.addLayout(control_row)

        dashboard = QtWidgets.QWidget(dialog)
        dashboard_grid = QtWidgets.QGridLayout(dashboard)
        dashboard_grid.setContentsMargins(0, 0, 0, 0)
        dashboard_grid.setHorizontalSpacing(10)
        dashboard_grid.setVerticalSpacing(10)
        metric_labels = {}

        def _add_metric_card(row, column, key, title, accent="#0f766e"):
            frame = QtWidgets.QFrame(dashboard)
            frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
            frame.setStyleSheet(
                "QFrame { background-color: #f8fafc; border: 1px solid #d1d5db; border-radius: 10px; }"
                "QLabel { background: transparent; border: none; }"
            )
            card_layout = QtWidgets.QVBoxLayout(frame)
            card_layout.setContentsMargins(10, 8, 10, 8)
            title_lbl = QtWidgets.QLabel(title)
            title_lbl.setStyleSheet("color: #6b7280; font-size: 9pt; font-weight: 600;")
            value_lbl = QtWidgets.QLabel("-")
            value_lbl.setStyleSheet("color: " + accent + "; font-size: 17pt; font-weight: 700;")
            card_layout.addWidget(title_lbl)
            card_layout.addWidget(value_lbl)
            dashboard_grid.addWidget(frame, row, column)
            metric_labels[key] = value_lbl

        _add_metric_card(0, 0, "year_crosses", "Kreuze aktuelles Jahr", "#0f766e")
        _add_metric_card(0, 1, "total_crosses", "Kreuze gesamt", "#0f766e")
        _add_metric_card(0, 2, "active_year_users", "Nutzer aktiv", "#1d4ed8")
        _add_metric_card(0, 3, "total_users", "Kaffeenutzer gesamt", "#1d4ed8")
        _add_metric_card(1, 0, "year_surplus", "Überschuss aktuelles Jahr", "#111827")
        _add_metric_card(1, 1, "total_surplus", "Überschuss gesamt", "#111827")
        _add_metric_card(1, 2, "credit_sum", "Guthaben", "#166534")
        _add_metric_card(1, 3, "receivable_sum", "Ausstände", "#b91c1c")
        _add_metric_card(2, 0, "saving_vs_dallmayr", "Einsparung ggü. Dallmayr", "#9a3412")

        dashboard_grid.setColumnStretch(0, 1)
        dashboard_grid.setColumnStretch(1, 1)
        dashboard_grid.setColumnStretch(2, 1)
        dashboard_grid.setColumnStretch(3, 1)
        layout.addWidget(dashboard)

        summary_lbl = QtWidgets.QLabel("")
        summary_lbl.setWordWrap(True)
        summary_lbl.setStyleSheet(
            "color: #4b5563; font-size: 10pt; background-color: #fef3c7; "
            "border: 1px solid #fde68a; border-radius: 8px; padding: 7px;"
        )
        layout.addWidget(summary_lbl)

        model = QtGui.QStandardItemModel()
        _set_model_headers(model, [
            "Karten-ID", "Name", "Kreuze Jahr", "Rang Jahr", "Aktive Nutzer",
            "Kreuze gesamt", "Rang Gesamt", "Nutzer gesamt",
            "Guthaben", "Ausstände", "Einsparung ggü. Dallmayr",
        ])
        proxy = _make_proxy(model)
        view = _make_table_view()
        view.setModel(proxy)
        view.horizontalHeader().setStretchLastSection(False)
        view.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        view.horizontalHeader().setSectionResizeMode(7, QtWidgets.QHeaderView.ResizeToContents)
        view.horizontalHeader().setSectionResizeMode(9, QtWidgets.QHeaderView.ResizeToContents)
        view.horizontalHeader().setSectionResizeMode(10, QtWidgets.QHeaderView.Stretch)
        layout.addWidget(view)

        btn_row = QtWidgets.QHBoxLayout()
        export_btn = QtWidgets.QPushButton("CSV exportieren")
        close_btn = QtWidgets.QPushButton("Schließen")
        _style_secondary_button(export_btn)
        _style_secondary_button(close_btn)
        btn_row.addWidget(export_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        rows_cache = []

        def _refresh():
            nonlocal rows_cache
            terminal_config["dallmayr_espresso_price"] = float(dallmayr_spin.value())
            save_terminal_config(terminal_config)
            stats = self.CardReader.get_coffee_statistics(
                year=year_spin.value(),
                dallmayr_price=float(dallmayr_spin.value()),
                limit=5000,
            )
            rows_cache = list(stats.get("rows", []))
            summary = dict(stats.get("summary", {}))
            model.setRowCount(0)
            for row in rows_cache:
                model.appendRow([
                    _make_item(row[0]),
                    _make_item(row[1]),
                    _make_item(row[2]),
                    _make_item(row[3]),
                    _make_item(row[4]),
                    _make_item(row[5]),
                    _make_item(row[6]),
                    _make_item(row[7]),
                    _make_item(self._format_eur(row[8])),
                    _make_item(self._format_eur(row[9])),
                    _make_item(self._format_eur(row[10])),
                ])
            metric_labels["year_crosses"].setText(str(summary.get("year_crosses", 0)))
            metric_labels["total_crosses"].setText(str(summary.get("total_crosses", 0)))
            metric_labels["active_year_users"].setText(str(summary.get("active_year_users", 0)))
            metric_labels["total_users"].setText(str(summary.get("total_users", 0)))
            metric_labels["year_surplus"].setText(self._format_eur(summary.get("year_surplus", 0.0)))
            metric_labels["total_surplus"].setText(self._format_eur(summary.get("total_surplus", 0.0)))
            metric_labels["credit_sum"].setText(self._format_eur(summary.get("credit_sum", 0.0)))
            metric_labels["receivable_sum"].setText(self._format_eur(summary.get("receivable_sum", 0.0)))
            metric_labels["saving_vs_dallmayr"].setText(self._format_eur(summary.get("saving_vs_dallmayr", 0.0)))
            summary_lbl.setText(
                "Vergleichspreis Dallmayr Espresso: "
                + self._format_eur(float(dallmayr_spin.value()))
                + ". Die Tabelle darunter zeigt Rang und Kennzahlen je Nutzer."
            )

        def _export():
            file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                dialog,
                "Statistik exportieren",
                str(APP_ROOT / ("statistik_" + str(year_spin.value()) + ".csv")),
                "CSV Dateien (*.csv)",
            )
            if not file_path:
                return
            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow([
                    "karten_id", "name", "kreuze_jahr", "rang_jahr", "aktive_nutzer",
                    "kreuze_gesamt", "rang_gesamt", "nutzer_gesamt",
                    "guthaben_eur", "ausstaende_eur", "einsparung_ggue_dallmayr_eur",
                ])
                for row in rows_cache:
                    writer.writerow(row)
            QtWidgets.QMessageBox.information(dialog, "Export abgeschlossen", "Exportiert nach:\n" + file_path)

        refresh_btn.clicked.connect(_refresh)
        year_spin.valueChanged.connect(lambda *_: _refresh())
        dallmayr_spin.valueChanged.connect(lambda *_: _refresh())
        export_btn.clicked.connect(_export)
        close_btn.clicked.connect(dialog.accept)
        _refresh()
        dialog.exec_()

    def show_accounting_window(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Abrechnung")
        dialog.resize(980, 640)
        dialog.setModal(True)

        layout = QtWidgets.QVBoxLayout(dialog)
        intro = QtWidgets.QLabel(
            "Kontostand = Startsaldo + Buchungen - verbrauchter Gegenwert. "
            "Kredit-Aufladungen werden als negative Buchung und damit als Schuld erfasst. "
            "Online-Zahlungen ohne Kartenkontakt können direkt hier gebucht werden. "
            "Der Verbrauch wird aus dem zuletzt importierten Mühlen-Snapshot berechnet."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #4b5563; font-size: 10pt; background: transparent;")
        layout.addWidget(intro)

        filter_row, filter_edit = _make_filter_row("Name, Karten-ID, Tarif suchen…")
        layout.addLayout(filter_row)

        model = QtGui.QStandardItemModel()
        _set_model_headers(model, [
            "Karten-ID",
            "Name",
            "Tarif",
            "Startsaldo",
            "Buchungen",
            "Verbrauch (Cr.)",
            "Verbrauch (EUR)",
            "Kontostand",
            "Preis/Kaffee",
            "Verf. Credits",
            "Letzte Aktivität",
        ])

        proxy = _make_proxy(model)
        view = _make_table_view()
        view.setModel(proxy)
        layout.addWidget(view)

        summary_lbl = QtWidgets.QLabel("")
        summary_lbl.setStyleSheet("color: #374151; font-size: 10pt; background: transparent;")
        layout.addWidget(summary_lbl)

        selection_lbl = QtWidgets.QLabel("Bitte einen Nutzer auswählen, um eine Zahlung ohne Karte zu buchen.")
        selection_lbl.setWordWrap(True)
        selection_lbl.setStyleSheet(
            "color: #1f2937; font-size: 10pt; background-color: #eff6ff; "
            "border: 1px solid #bfdbfe; border-radius: 8px; padding: 8px;"
        )
        selection_lbl.hide()
        layout.addWidget(selection_lbl)

        def _load_rows():
            return self.CardReader.get_accounting_overview(limit=2000)

        rows_cache = []

        def _fill_model(rows):
            nonlocal rows_cache
            rows_cache = list(rows)
            model.setRowCount(0)
            total_balance = 0.0
            total_prepaid = 0.0
            total_consumed_eur = 0.0

            for row in rows:
                total_balance += float(row[7])
                total_prepaid += float(row[4])
                total_consumed_eur += float(row[6])
                balance_item = _make_item(self._format_eur(row[7]))
                balance_value = float(row[7])
                if balance_value < -0.009:
                    balance_item.setForeground(QtGui.QBrush(QtGui.QColor("#b91c1c")))
                elif balance_value > 0.009:
                    balance_item.setForeground(QtGui.QBrush(QtGui.QColor("#166534")))
                model.appendRow([
                    _make_item(row[0]),
                    _make_item(row[1]),
                    _make_item(row[2]),
                    _make_item(self._format_eur(row[3])),
                    _make_item(self._format_eur(row[4])),
                    _make_item(row[5]),
                    _make_item(self._format_eur(row[6])),
                    balance_item,
                    _make_item(self._format_eur(row[8])),
                    _make_item(row[9]),
                    _make_item(row[10] or "-"),
                ])

            summary_lbl.setText(
                "Nutzer: "
                + str(len(rows))
                + " | Summe Buchungen: "
                + self._format_eur(total_prepaid)
                + " | Summe Verbrauch: "
                + self._format_eur(total_consumed_eur)
                + " | Summe Kontostand: "
                + self._format_eur(total_balance)
            )

        _fill_model(_load_rows())

        filter_edit.textChanged.connect(proxy.setFilterFixedString)

        paypal_btn = QtWidgets.QPushButton("PayPal-Buchungen…")
        paypal_btn.setToolTip("PayPal-Buchungen importieren und Zuordnungen verwalten")
        payment_btn = QtWidgets.QPushButton("Zahlung…")
        payment_btn.setToolTip("Zahlung ohne physische Karte für den ausgewählten Nutzer buchen")
        monthly_export_btn = QtWidgets.QPushButton("Monatsabrechnung…")
        monthly_export_btn.setToolTip("Monatsübersicht, Rechnungsexport und Monatsabschluss öffnen")
        stats_btn = QtWidgets.QPushButton("Statistik…")
        stats_btn.setToolTip("Statistik-Dashboard öffnen")
        edit_btn = QtWidgets.QPushButton("Nutzer…")
        edit_btn.setToolTip("Ausgewählten Nutzer bearbeiten")
        refresh_btn = QtWidgets.QPushButton("Aktualisieren")
        export_btn = QtWidgets.QPushButton("CSV…")
        export_btn.setToolTip("Abrechnungsübersicht als CSV exportieren")
        close_btn = QtWidgets.QPushButton("Schließen")

        # Fix #2: plain QHBoxLayout instead of QFrame wrapper (QFrame's stylesheet blocked child button styles)
        # Fix #3: addSpacing instead of _make_vertical_separator() (which rendered as a visible rectangle)
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(6)
        _style_primary_button(payment_btn)
        _style_secondary_button(close_btn)
        btn_row.addWidget(payment_btn)
        btn_row.addWidget(paypal_btn)
        btn_row.addSpacing(12)
        btn_row.addWidget(monthly_export_btn)
        btn_row.addWidget(stats_btn)
        btn_row.addWidget(export_btn)
        btn_row.addSpacing(12)
        btn_row.addWidget(edit_btn)
        btn_row.addWidget(refresh_btn)
        btn_row.addStretch()
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        def _selected_card_id():
            index = view.currentIndex()
            if not index.isValid():
                return None
            src_index = proxy.mapToSource(proxy.index(index.row(), 0))
            item = model.item(src_index.row(), 0)
            if item is None:
                return None
            return str(item.text())

        def _selected_accounting_row():
            card_id = _selected_card_id()
            if not card_id:
                return None
            for row in rows_cache:
                if str(row[0]) == card_id:
                    return row
            return None

        def _refresh():
            _fill_model(_load_rows())
            _update_selection_info()

        def _edit_selected():
            card_id = _selected_card_id()
            if not card_id:
                QtWidgets.QMessageBox.information(
                    dialog, "Keine Auswahl", "Bitte zuerst einen Nutzer auswählen."
                )
                return
            if self._edit_accounting_user(card_id):
                _refresh()

        def _update_selection_info():
            row = _selected_accounting_row()
            payment_btn.setEnabled(row is not None)
            if row is None:
                selection_lbl.setText("Bitte einen Nutzer auswählen, um eine Zahlung ohne Karte zu buchen.")
                selection_lbl.hide()
                return

            balance = float(row[7])
            selection_lbl.show()
            selection_lbl.setText(
                "Ausgewählt: "
                + str(row[1])
                + "  •  Kontostand: "
                + self._format_eur(balance)
                + "  •  Verfügbare Credits: "
                + str(row[9])
                + (
                    "  •  Empfohlene Zahlung: " + self._format_eur(abs(balance))
                    if balance < 0
                    else "  •  Es kann auch ein beliebiger Teilbetrag gebucht werden."
                )
            )

        def _book_payment_selected():
            row = _selected_accounting_row()
            if row is None:
                QtWidgets.QMessageBox.information(
                    dialog, "Keine Auswahl", "Bitte zuerst einen Nutzer auswählen."
                )
                return
            if self._book_account_payment(row[0], accounting_row=row):
                _refresh()

        def _export():
            file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
                dialog,
                "Abrechnung exportieren",
                str(APP_ROOT / "abrechnung.csv"),
                "CSV Dateien (*.csv)",
            )
            if not file_path:
                return

            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow([
                    "karten_id",
                    "name",
                    "tarif",
                    "startsaldo_eur",
                    "buchungen_eur",
                    "verbrauch_credits",
                    "verbrauch_eur",
                    "kontostand_eur",
                    "preis_pro_kaffee_eur",
                    "verfuegbare_credits",
                    "letzte_aktivitaet",
                ])
                for row in rows_cache:
                    writer.writerow(row)

            QtWidgets.QMessageBox.information(
                dialog, "Export abgeschlossen", "Exportiert nach:\n" + file_path
            )

        paypal_btn.clicked.connect(self.show_paypal_import_window)
        payment_btn.clicked.connect(_book_payment_selected)
        monthly_export_btn.clicked.connect(lambda: self.show_monthly_accounting_window(dialog))
        stats_btn.clicked.connect(lambda: self.show_accounting_statistics_window(dialog))
        edit_btn.clicked.connect(_edit_selected)
        refresh_btn.clicked.connect(_refresh)
        export_btn.clicked.connect(_export)
        close_btn.clicked.connect(dialog.accept)
        view.doubleClicked.connect(lambda *_: _edit_selected())
        if view.selectionModel() is not None:
            view.selectionModel().selectionChanged.connect(lambda *_: _update_selection_info())
        payment_btn.setEnabled(False)
        _update_selection_info()

        dialog.exec_()
