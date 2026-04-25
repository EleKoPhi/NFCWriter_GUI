import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.paypal_import import (
    PayPalTransaction,
    build_transaction_match_keys,
    inspect_paypal_csv_file,
    parse_paypal_csv_file,
    suggest_user_for_transaction,
)


class PayPalImportHelperTests(unittest.TestCase):
    @staticmethod
    def _transaction(name="Alice Example", email="alice@example.com", amount=3.5, subject="Kaffeekasse"):
        return PayPalTransaction(
            transaction_key="txn-key",
            transaction_id="PAYPAL12345678901",
            event_code="T0006",
            status="S",
            initiated_at="2026-04-19T10:00:00+0000",
            updated_at="2026-04-19T10:00:00+0000",
            amount=amount,
            currency="EUR",
            payer_name=name,
            payer_email=email,
            subject=subject,
            note="",
            invoice_id="",
            raw={},
        )

    def test_build_transaction_match_keys_uses_email_and_name(self):
        transaction = self._transaction()
        keys = build_transaction_match_keys(transaction)
        self.assertIn("email:alice example com", keys)
        self.assertIn("name:alice example", keys)

    def test_suggest_user_prefers_saved_match_rule(self):
        transaction = self._transaction()
        users = [
            {"card_id": "1", "card_name": "Alice Example", "current_balance": -3.5},
            {"card_id": "2", "card_name": "Bob", "current_balance": 0.0},
        ]
        suggestion = suggest_user_for_transaction(
            transaction,
            users,
            {"email:alice example com": "1"},
        )
        self.assertEqual(suggestion["card_id"], "1")
        self.assertEqual(suggestion["reason"], "Gemerkte Zuordnung")

    def test_suggest_user_uses_saved_alias_rule(self):
        transaction = self._transaction(name="Other Account", email="other@example.com", subject="Kaffee Alice privat")
        users = [
            {"card_id": "1", "card_name": "Alice Example", "current_balance": 0.0},
            {"card_id": "2", "card_name": "Bob", "current_balance": 0.0},
        ]
        suggestion = suggest_user_for_transaction(
            transaction,
            users,
            {"alias:alice privat": "1"},
        )
        self.assertEqual(suggestion["card_id"], "1")
        self.assertEqual(suggestion["reason"], "Gemerkter Hinweis")

    def test_suggest_user_uses_name_and_amount_when_plausible(self):
        transaction = self._transaction(amount=4.0)
        users = [
            {"card_id": "1", "card_name": "Alice Example", "current_balance": -4.0},
            {"card_id": "2", "card_name": "Alice", "current_balance": -1.0},
        ]
        suggestion = suggest_user_for_transaction(transaction, users, {})
        self.assertEqual(suggestion["card_id"], "1")
        self.assertGreaterEqual(suggestion["score"], 100)

    def test_parse_paypal_csv_file_filters_completed_positive_rows(self):
        csv_text = (
            "Date,Time,TimeZone,Name,Type,Status,Currency,Gross,From Email Address,Transaction ID,Subject\n"
            "04/19/2026,10:00:00,CET,Alice Example,Payment Received,Completed,EUR,3.50,alice@example.com,TXN1,Kaffee\n"
            "04/19/2026,11:00:00,CET,Bob Example,Payment Received,Pending,EUR,2.00,bob@example.com,TXN2,Kaffee\n"
            "04/19/2026,12:00:00,CET,Carol Example,Payment Sent,Completed,EUR,-1.00,carol@example.com,TXN3,Kaffee\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="") as fh:
            fh.write(csv_text)
            path = Path(fh.name)
        try:
            transactions = parse_paypal_csv_file(str(path), currency="EUR")
        finally:
            path.unlink(missing_ok=True)

        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].transaction_id, "TXN1")
        self.assertEqual(transactions[0].payer_email, "alice@example.com")
        self.assertEqual(transactions[0].amount, 3.5)

    def test_parse_paypal_csv_file_accepts_german_private_account_export(self):
        csv_text = (
            'Datum,"Uhrzeit","Zeitzone","Name","Typ","Status","Währung","Brutto","Gebühr","Netto","Absender E-Mail-Adresse","Empfänger E-Mail-Adresse","Transaktionscode","Lieferadresse","Adress-Status","Artikelbezeichnung","Artikelnummer","Versand- und Bearbeitungsgebühr","Versicherungsbetrag","Umsatzsteuer","Option 1 Name","Option 1 Wert","Option 2 Name","Option 2 Wert","Zugehöriger Transaktionscode","Rechnungsnummer","Zollnummer","Anzahl","Empfangsnummer","Guthaben","Adresszeile 1","Adresszusatz","Ort","Bundesland","PLZ","Land","Telefon","Betreff","Hinweis","Ländervorwahl","Auswirkung auf Guthaben"\n'
            '19.04.2026,"10:15:00","CEST","Alice Example","Allgemeine Zahlung","Abgeschlossen","EUR","3,50","0,00","3,50","alice@example.com","coffee@example.com","TXN-DE-1","","","","","","","","","","","","","INV-7","","1","","","","","","","","","","Kaffeekasse","Für Bohnen","",""\n'
        )
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="") as fh:
            fh.write(csv_text)
            path = Path(fh.name)
        try:
            transactions = parse_paypal_csv_file(str(path), currency="EUR")
        finally:
            path.unlink(missing_ok=True)

        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].transaction_id, "TXN-DE-1")
        self.assertEqual(transactions[0].payer_email, "alice@example.com")
        self.assertEqual(transactions[0].subject, "Kaffeekasse")
        self.assertEqual(transactions[0].note, "Für Bohnen")
        self.assertEqual(transactions[0].amount, 3.5)

    def test_inspect_paypal_csv_file_reports_skip_reasons(self):
        csv_text = (
            'Datum,"Uhrzeit","Zeitzone","Name","Typ","Status","Währung","Brutto","Absender E-Mail-Adresse","Transaktionscode","Betreff"\n'
            '19.04.2026,"10:15:00","CEST","Alice Example","Allgemeine Zahlung","Abgeschlossen","EUR","3,50","alice@example.com","TXN-DE-1","Kaffeekasse"\n'
            '19.04.2026,"11:15:00","CEST","Bob Example","Allgemeine Zahlung","Offen","EUR","2,50","bob@example.com","TXN-DE-2","Kaffeekasse"\n'
            '19.04.2026,"12:15:00","CEST","Carol Example","Allgemeine Zahlung","Abgeschlossen","USD","2,50","carol@example.com","TXN-DE-3","Kaffeekasse"\n'
            '19.04.2026,"13:15:00","CEST","Dave Example","Allgemeine Zahlung","Abgeschlossen","EUR","0,00","dave@example.com","TXN-DE-4","Kaffeekasse"\n'
        )
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="") as fh:
            fh.write(csv_text)
            path = Path(fh.name)
        try:
            report = inspect_paypal_csv_file(str(path), currency="EUR")
        finally:
            path.unlink(missing_ok=True)

        self.assertEqual(len(report["transactions"]), 1)
        self.assertEqual(report["stats"]["matching_rows"], 1)
        self.assertEqual(report["stats"]["failed_status"], 1)
        self.assertEqual(report["stats"]["wrong_currency"], 1)
        self.assertEqual(report["stats"]["non_positive"], 1)
        self.assertIn("Offen", report["stats"]["seen_statuses"])


if __name__ == "__main__":
    unittest.main()
