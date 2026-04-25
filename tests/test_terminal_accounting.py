import sys
import tempfile
import threading
import unittest
import sqlite3
import json
import os
import zipfile
from pathlib import Path
from contextlib import closing

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import config

TERMINAL_IMPORT_ERROR = None
try:
    from PyQt5.QtCore import QObject
    from src import terminal as terminal_module
    from src.terminal import PRICE_TIER_1, Terminal
except ModuleNotFoundError as exc:
    TERMINAL_IMPORT_ERROR = exc
    QObject = object
    terminal_module = None
    PRICE_TIER_1 = "Tarif 1"
    Terminal = object


class TestTerminal(Terminal):
    def __init__(self, db_path):
        QObject.__init__(self)
        self.db_path = str(db_path)
        self.last_mill_error = ""
        self.last_mill_reset_stats = None
        self.last_serial_port = ""
        self._serial_lock = threading.RLock()
        self.credit_setting = 0.5
        self.credit_setting_2 = 0.3
        self.shutdown_requested = False
        self.terminal_id = config.ensure_terminal_id()
        self._restore_last_mill_reset_stats_from_config()
        self.init_database()


@unittest.skipIf(TERMINAL_IMPORT_ERROR is not None, "PyQt5/terminal dependencies are not available in this environment")
class TerminalAccountingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_config_path = config.CONFIG_PATH
        self.original_terminal_config = dict(config.terminal_config)
        config.CONFIG_PATH = str(Path(self.temp_dir.name) / "terminal_config.json")
        config.terminal_config.clear()
        config.terminal_config.update(config.DEFAULT_TERMINAL_CONFIG)
        config.save_terminal_config(config.terminal_config)
        db_path = Path(self.temp_dir.name) / "cards.sqlite3"
        self.terminal = TestTerminal(db_path)

    def tearDown(self):
        config.CONFIG_PATH = self.original_config_path
        config.terminal_config.clear()
        config.terminal_config.update(self.original_terminal_config)
        self.temp_dir.cleanup()

    def _insert_mill_snapshot(self, batch_id, imported_at, card_id, credits_debited, refunds_given, latest_credit, card_name="Alice"):
        self.terminal.save_card_account_settings(
            str(card_id),
            card_name=card_name,
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        with closing(sqlite3.connect(self.terminal.db_path)) as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO mill_consumption(
                    batch_id, card_id, uid_hex, credits_debited, refunds_given,
                    net_consumption, latest_credit, imported_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(batch_id),
                    str(card_id),
                    "AABBCCDD",
                    int(credits_debited),
                    int(refunds_given),
                    int(credits_debited) - int(refunds_given),
                    int(latest_credit),
                    str(imported_at),
                ),
            )
            con.commit()

    def _insert_topup(self, card_id, amount, credit_after, topup_type, credit_delta, account_delta, created_at, card_name="Alice", pricing_tier=PRICE_TIER_1):
        self.terminal.save_card_account_settings(
            str(card_id),
            card_name=card_name,
            pricing_tier=pricing_tier,
            account_start_balance=0.0,
        )
        with closing(sqlite3.connect(self.terminal.db_path)) as con:
            cur = con.cursor()
            cur.execute(
                """
                INSERT INTO topups(card_id, amount, credit_delta, credit_after, topup_type, account_delta, note, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(card_id),
                    float(amount),
                    None if credit_delta is None else int(credit_delta),
                    None if credit_after is None else int(credit_after),
                    str(topup_type),
                    None if account_delta is None else float(account_delta),
                    "",
                    str(created_at),
                ),
            )
            con.commit()

    def test_log_topup_returns_note_in_history(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )

        self.terminal.log_topup(
            "123",
            1.0,
            12,
            "Korrektur +",
            credit_delta=2,
            account_delta=1.0,
            note="Fehlbezug Maschine 2",
        )

        rows = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][4], "Korrektur +")
        self.assertEqual(rows[0][5], "Fehlbezug Maschine 2")

    def test_accounting_overview_uses_manual_account_deltas(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.save_card_account_settings(
            "456",
            card_name="Bob",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )

        self.terminal.log_topup(
            "123",
            -1.0,
            3,
            "Transfer -",
            credit_delta=-2,
            account_delta=-1.0,
            note="An Bob",
        )
        self.terminal.log_topup(
            "456",
            1.0,
            7,
            "Transfer +",
            credit_delta=2,
            account_delta=1.0,
            note="Von Alice",
        )

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview["123"][4], -1.0)
        self.assertEqual(overview["123"][7], -1.0)
        self.assertEqual(overview["456"][4], 1.0)
        self.assertEqual(overview["456"][7], 1.0)

    def test_accounting_overview_uses_latest_mill_snapshot_only(self):
        uid_hex = "01020304"
        card_id = self.terminal.uid_hex_to_card_id(uid_hex)
        self.terminal.save_card_account_settings(
            card_id,
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )

        self.terminal._store_mill_consumption([uid_hex + ";2;0;8"], "2026-04-18T10:00:00")
        self.terminal._store_mill_consumption([uid_hex + ";5;1;5"], "2026-04-19T10:00:00")

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview[card_id][5], 4)
        self.assertEqual(overview[card_id][6], 2.0)
        self.assertEqual(overview[card_id][7], -2.0)
        self.assertEqual(overview[card_id][9], 5)

    def test_accounting_overview_treats_credit_topup_as_debt(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )

        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Kredit",
            credit_delta=6,
            account_delta=-3.0,
            note="Aufladung auf Kredit",
        )

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview["123"][4], -3.0)
        self.assertEqual(overview["123"][7], -3.0)
        self.assertEqual(overview["123"][9], 6)

    def test_accounting_overview_does_not_double_charge_credit_topup_consumption(self):
        uid_hex = "01020304"
        card_id = self.terminal.uid_hex_to_card_id(uid_hex)
        self.terminal.save_card_account_settings(
            card_id,
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            card_id,
            3.5,
            10,
            "Kredit",
            credit_delta=10,
            account_delta=-3.5,
            note="Aufladung auf Kredit",
        )
        self.terminal._store_mill_consumption([uid_hex + ";4;0;6"], "2026-04-19T10:00:00")

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview[card_id][5], 4)
        self.assertEqual(overview[card_id][6], 0.0)
        self.assertEqual(overview[card_id][7], -3.5)
        self.assertEqual(overview[card_id][9], 6)

    def test_user_credit_overview_returns_pricing_tier_not_booking_type(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier="Tarif 2",
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Kredit",
            credit_delta=6,
            account_delta=-3.0,
            note="Aufladung auf Kredit",
        )

        rows = self.terminal.get_user_credit_overview(limit=10)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "123")
        self.assertEqual(rows[0][4], "Tarif 2")

    def test_book_account_payment_keeps_last_known_credit(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Kredit",
            credit_delta=6,
            account_delta=-3.0,
            note="Aufladung auf Kredit",
        )

        ok = self.terminal.book_account_payment("123", 1.5, note="Online beglichen")

        self.assertTrue(ok)
        rows = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(rows[0][2], 1.5)
        self.assertEqual(rows[0][3], 6)
        self.assertEqual(rows[0][4], "Zahlung")
        self.assertEqual(rows[0][5], "Online beglichen")

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview["123"][4], -1.5)
        self.assertEqual(overview["123"][7], -1.5)
        self.assertEqual(overview["123"][9], 6)

    def test_import_paypal_payment_records_import_and_match_rule(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice Example",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )

        transaction = {
            "transaction_key": "txn-1|T0006|2026-04-19T10:00:00+0000|EUR|3.50",
            "transaction_id": "PAYPAL12345678901",
            "initiated_at": "2026-04-19T10:00:00+0000",
            "updated_at": "2026-04-19T10:00:00+0000",
            "amount": 3.5,
            "currency": "EUR",
            "payer_name": "Alice Example",
            "payer_email": "alice@example.com",
            "subject": "Kaffeekasse",
            "note": "",
            "invoice_id": "",
        }

        ok = self.terminal.import_paypal_payment(
            transaction,
            "123",
            note="PayPal | Alice Example",
            payer_keys=["email:alice example com", "name:alice example"],
        )

        self.assertTrue(ok)
        self.assertIn(transaction["transaction_key"], self.terminal.get_paypal_imported_keys())
        self.assertEqual(self.terminal.get_paypal_match_rules()["name:alice example"], "123")

        rows = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(rows[0][2], 3.5)
        self.assertEqual(rows[0][4], "PayPal")
        self.assertEqual(rows[0][5], "PayPal | Alice Example")

    def test_pending_topup_balance_ignores_already_loaded_card_value(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            credit_delta=6,
            account_delta=3.0,
            note="Aufladung",
        )
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardCredit_1 = 6

        info = self.terminal.get_card_pending_topup_balance("123")

        self.assertIsNotNone(info)
        self.assertEqual(info["current_balance"], 3.0)
        self.assertEqual(info["loaded_credit_value"], 3.0)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.0)
        self.assertEqual(info["loadable_credits"], 0)

    def test_pending_topup_balance_exposes_payment_without_card(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            credit_delta=6,
            account_delta=3.0,
            note="Aufladung",
        )
        self.terminal.book_account_payment("123", 1.0, note="Online-Zahlung")
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardCredit_1 = 6

        info = self.terminal.get_card_pending_topup_balance("123")

        self.assertIsNotNone(info)
        self.assertEqual(info["current_balance"], 4.0)
        self.assertEqual(info["loaded_credit_value"], 3.0)
        self.assertEqual(info["unloaded_prepaid_eur"], 1.0)
        self.assertEqual(info["loadable_credits"], 2)

    def test_pending_topup_balance_accumulates_small_remainders(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.book_account_payment("123", 0.3, note="Rest 1")
        self.terminal.book_account_payment("123", 0.3, note="Rest 2")
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardCredit_1 = 0

        info = self.terminal.get_card_pending_topup_balance("123")

        self.assertIsNotNone(info)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.6)
        self.assertEqual(info["loadable_credits"], 1)
        self.assertAlmostEqual(info["remainder_eur"], 0.1, places=2)

    def test_pending_topup_balance_keeps_negative_balance_visible(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            1.0,
            2,
            "Kredit",
            credit_delta=2,
            account_delta=-1.0,
            note="Auf Kredit",
        )
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardCredit_1 = 2

        info = self.terminal.get_card_pending_topup_balance("123")

        self.assertEqual(info["current_balance"], -1.0)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.0)
        self.assertEqual(info["loadable_credits"], 0)

    def test_pending_topup_balance_keeps_credit_debt_stable_after_consumption(self):
        uid_hex = "01020304"
        card_id = self.terminal.uid_hex_to_card_id(uid_hex)
        self.terminal.save_card_account_settings(
            card_id,
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            card_id,
            3.5,
            10,
            "Kredit",
            credit_delta=10,
            account_delta=-3.5,
            note="Aufladung auf Kredit",
        )
        self.terminal._store_mill_consumption([uid_hex + ";4;0;6"], "2026-04-19T10:00:00")
        self.terminal.ActiveCardId = card_id
        self.terminal.ActiveCardCredit_1 = 6

        info = self.terminal.get_card_pending_topup_balance(card_id)

        self.assertEqual(info["current_balance"], -3.5)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.0)
        self.assertEqual(info["loadable_credits"], 0)

    def test_pending_topup_balance_reports_balanced_when_everything_is_loaded(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            2.0,
            4,
            "Vorkasse",
            credit_delta=4,
            account_delta=2.0,
            note="Aufladung",
        )
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardCredit_1 = 4

        info = self.terminal.get_card_pending_topup_balance("123")

        self.assertEqual(info["current_balance"], 2.0)
        self.assertEqual(info["loaded_credit_value"], 2.0)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.0)
        self.assertEqual(info["loadable_credits"], 0)

    def test_correct_topup_billing_mode_updates_accounting(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            credit_delta=6,
            account_delta=3.0,
            note="Aufladung",
        )

        rows_before = self.terminal.get_topups(card_id="123", limit=10, include_id=True)
        topup_id = rows_before[0][0]

        result = self.terminal.correct_topup_billing_mode(topup_id, "Kredit")

        self.assertEqual(result["old_mode"], "Vorkasse")
        self.assertEqual(result["new_mode"], "Kredit")
        rows_after = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(rows_after[0][4], "Kredit")

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview["123"][4], -3.0)
        self.assertEqual(overview["123"][7], -3.0)

    def test_correct_topup_billing_mode_rejects_non_topup_payment_rows(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.book_account_payment("123", 2.0, note="Online-Zahlung")

        payment_row = self.terminal.get_topups(card_id="123", limit=10, include_id=True)[0]

        with self.assertRaises(ValueError):
            self.terminal.correct_topup_billing_mode(payment_row[0], "Kredit")

    def test_correct_topup_billing_mode_converts_service_to_credit_by_tariff(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier="Tarif 2",
            account_start_balance=0.0,
        )
        self.terminal.log_topup(
            "123",
            10.0,
            10,
            "Service",
            credit_delta=6,
            account_delta=0.0,
            note="Service",
        )

        service_row = self.terminal.get_topups(card_id="123", limit=10, include_id=True)[0]
        result = self.terminal.correct_topup_billing_mode(service_row[0], "Kredit")

        self.assertEqual(result["old_mode"], "Service")
        self.assertEqual(result["new_mode"], "Kredit")
        self.assertAlmostEqual(result["amount"], 1.8, places=2)
        rows_after = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(rows_after[0][4], "Kredit")
        self.assertAlmostEqual(rows_after[0][2], 1.8, places=2)

    def test_get_mill_delta_by_batches_returns_snapshot_difference(self):
        self._insert_mill_snapshot("2026-04-01T08:00:00", "2026-04-01T08:00:00", "123", 2, 0, 8)
        self._insert_mill_snapshot("2026-04-02T08:00:00", "2026-04-02T08:00:00", "123", 5, 1, 6)

        rows = self.terminal.get_mill_delta_by_batches(
            start_batch_id="2026-04-01T08:00:00",
            end_batch_id="2026-04-02T08:00:00",
            limit=10,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "123")
        self.assertEqual(rows[0][2], 6)
        self.assertEqual(rows[0][3], 3)
        self.assertEqual(rows[0][4], 1)
        self.assertEqual(rows[0][5], 2)

    def test_accounting_overview_for_period_uses_period_topups_and_mill_delta(self):
        self._insert_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            6,
            3.0,
            "2026-04-15T10:00:00",
        )
        self._insert_topup(
            "123",
            2.0,
            10,
            "Vorkasse",
            4,
            2.0,
            "2026-05-01T10:00:00",
        )
        self._insert_mill_snapshot("2026-04-01T08:00:00", "2026-04-01T08:00:00", "123", 2, 0, 8)
        self._insert_mill_snapshot("2026-04-30T20:00:00", "2026-04-30T20:00:00", "123", 6, 0, 4)

        rows = self.terminal.get_accounting_overview_for_period(
            start_at="2026-04-01T00:00:00",
            end_at="2026-04-30T23:59:59",
            limit=10,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "123")
        self.assertEqual(rows[0][3], 3.0)
        self.assertEqual(rows[0][4], 4)
        self.assertEqual(rows[0][5], 2.0)
        self.assertEqual(rows[0][6], 1.0)

    def test_monthly_accounting_overview_shows_debits_topups_credits_and_balance(self):
        self._insert_topup(
            "123",
            5.0,
            10,
            "Vorkasse",
            10,
            5.0,
            "2026-04-10T10:00:00",
        )
        self._insert_mill_snapshot("2026-04-01T08:00:00", "2026-04-01T08:00:00", "123", 0, 0, 10)
        self._insert_mill_snapshot("2026-04-20T08:00:00", "2026-04-20T08:00:00", "123", 4, 0, 6)

        rows = self.terminal.get_monthly_accounting_overview(
            start_at="2026-04-01T00:00:00",
            end_at="2026-04-30T23:59:59",
            limit=10,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "123")
        self.assertEqual(rows[0][3], 2.0)
        self.assertEqual(rows[0][4], 5.0)
        self.assertEqual(rows[0][5], 4)
        self.assertEqual(rows[0][6], 6)
        self.assertEqual(rows[0][7], 3.0)

    def test_monthly_accounting_does_not_double_charge_credit_topups(self):
        self._insert_topup(
            "123",
            5.0,
            10,
            "Kredit",
            10,
            -5.0,
            "2026-04-10T10:00:00",
        )
        self._insert_mill_snapshot("2026-04-01T08:00:00", "2026-04-01T08:00:00", "123", 0, 0, 10)
        self._insert_mill_snapshot("2026-04-20T08:00:00", "2026-04-20T08:00:00", "123", 4, 0, 6)

        rows = self.terminal.get_monthly_accounting_overview(
            start_at="2026-04-01T00:00:00",
            end_at="2026-04-30T23:59:59",
            limit=10,
        )

        self.assertEqual(rows[0][3], 5.0)
        self.assertEqual(rows[0][4], 0.0)
        self.assertEqual(rows[0][5], 4)
        self.assertEqual(rows[0][6], 6)
        self.assertEqual(rows[0][7], -5.0)

    def test_monthly_accounting_lists_inactive_users_with_balance(self):
        self._insert_topup(
            "123",
            5.0,
            10,
            "Vorkasse",
            10,
            5.0,
            "2026-03-10T10:00:00",
        )
        self._insert_topup(
            "456",
            2.0,
            4,
            "Kredit",
            4,
            -2.0,
            "2026-03-10T10:00:00",
            card_name="Bob",
        )

        rows = self.terminal.get_monthly_accounting_overview(
            start_at="2026-04-01T00:00:00",
            end_at="2026-04-30T23:59:59",
            limit=10,
        )
        by_card = {row[0]: row for row in rows}

        self.assertEqual(set(by_card.keys()), {"123", "456"})
        self.assertEqual(by_card["123"][3], 0.0)
        self.assertEqual(by_card["123"][4], 0.0)
        self.assertEqual(by_card["123"][5], 0)
        self.assertEqual(by_card["123"][7], 5.0)
        self.assertEqual(by_card["456"][7], -2.0)

    def test_coffee_statistics_returns_rankings_and_summary(self):
        self._insert_topup(
            "123",
            5.0,
            10,
            "Vorkasse",
            10,
            5.0,
            "2026-04-10T10:00:00",
        )
        self._insert_mill_snapshot("2026-04-01T08:00:00", "2026-04-01T08:00:00", "123", 0, 0, 10)
        self._insert_mill_snapshot("2026-04-20T08:00:00", "2026-04-20T08:00:00", "123", 4, 0, 6)

        stats = self.terminal.get_coffee_statistics(year=2026, dallmayr_price=1.0, limit=10)

        self.assertEqual(stats["summary"]["year_crosses"], 4)
        self.assertEqual(stats["summary"]["total_crosses"], 4)
        self.assertEqual(stats["summary"]["active_year_users"], 1)
        self.assertEqual(stats["summary"]["total_users"], 1)
        self.assertEqual(stats["summary"]["credit_sum"], 3.0)
        self.assertEqual(stats["summary"]["receivable_sum"], 0.0)
        self.assertEqual(stats["summary"]["saving_vs_dallmayr"], 2.0)
        self.assertEqual(stats["rows"][0][2], 4)
        self.assertEqual(stats["rows"][0][3], 1)
        self.assertEqual(stats["rows"][0][5], 4)
        self.assertEqual(stats["rows"][0][6], 1)
        self.assertEqual(stats["rows"][0][10], 2.0)

    def test_ui_history_restore_recovers_db_and_config_state(self):
        self.terminal.save_card_account_settings(
            "123",
            card_name="Alice",
            pricing_tier=PRICE_TIER_1,
            account_start_balance=0.0,
        )
        self.terminal.record_ui_history("Nutzer gespeichert", "Alice")

        config.terminal_config["paypal_last_sync_at"] = "2026-04-19T10:00:00Z"
        config.save_terminal_config(config.terminal_config)
        sync_history_id = self.terminal.record_ui_history("PayPal-Abgleich gespeichert", "Testlauf")

        self.terminal.log_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            credit_delta=6,
            account_delta=3.0,
            note="Aufladung",
        )
        self.terminal.record_ui_history("Karte aufgeladen", "Alice")

        restored = self.terminal.restore_ui_history(sync_history_id)

        self.assertIsNotNone(restored)
        self.assertEqual(config.terminal_config["paypal_last_sync_at"], "2026-04-19T10:00:00Z")
        self.assertEqual(len(self.terminal.get_topups(card_id="123", limit=10)), 0)
        settings = self.terminal.get_card_account_settings("123")
        self.assertEqual(settings["card_name"], "Alice")

        history_rows = self.terminal.get_ui_history(limit=5)
        self.assertEqual(history_rows[0][2], "Historie wiederhergestellt")

    def test_ui_history_restore_removes_later_monthly_closing_sync_artifacts(self):
        sync_root = Path(self.temp_dir.name) / "sync"
        config.terminal_config["sync_root"] = str(sync_root)
        config.save_terminal_config(config.terminal_config)

        history_id = self.terminal.record_ui_history("Vor Monatsabschluss", "April noch offen")

        invoice_dir = sync_root / "rechnungen" / "2026"
        paypal_dir = sync_root / "paypal" / "importiert" / "2026"
        invoice_dir.mkdir(parents=True, exist_ok=True)
        paypal_dir.mkdir(parents=True, exist_ok=True)

        xlsx_path = invoice_dir / "2026-04_Monatsrechnung.xlsx"
        pdf_path = invoice_dir / "2026-04_Monatsrechnung.pdf"
        paypal_copy_path = paypal_dir / "2026-04_paypal.csv"
        for path in (xlsx_path, pdf_path, paypal_copy_path):
            path.write_text("test", encoding="utf-8")

        closing_path = Path(self.terminal._closing_path(str(sync_root), 2026, 4))
        closing_path.parent.mkdir(parents=True, exist_ok=True)
        self.terminal._atomic_write_json(
            str(closing_path),
            {
                "schema": 1,
                "month": "2026-04",
                "closed_at": "2026-04-25T12:00:00",
                "period_start": "2026-04-01T00:00:00",
                "period_end_effective": "2026-04-25T12:00:00",
                "terminal_id": self.terminal.terminal_id,
                "invoice_files": {
                    "xlsx": str(xlsx_path),
                    "pdf": str(pdf_path),
                },
                "paypal": {
                    "copied_to": str(paypal_copy_path),
                },
            },
        )

        restored = self.terminal.restore_ui_history(history_id)

        self.assertIsNotNone(restored)
        self.assertFalse(closing_path.exists())
        self.assertFalse(xlsx_path.exists())
        self.assertFalse(pdf_path.exists())
        self.assertFalse(paypal_copy_path.exists())
        self.assertIn(str(closing_path), restored["sync_cleanup"]["closings_removed"])

    def test_ui_history_restore_keeps_foreign_terminal_closing_artifacts(self):
        sync_root = Path(self.temp_dir.name) / "sync"
        config.terminal_config["sync_root"] = str(sync_root)
        config.save_terminal_config(config.terminal_config)

        history_id = self.terminal.record_ui_history("Vor Fremdabschluss", "Nur lokale Ruecknahme")

        invoice_dir = sync_root / "rechnungen" / "2026"
        invoice_dir.mkdir(parents=True, exist_ok=True)
        xlsx_path = invoice_dir / "2026-04_Monatsrechnung.xlsx"
        xlsx_path.write_text("test", encoding="utf-8")

        closing_path = Path(self.terminal._closing_path(str(sync_root), 2026, 4))
        closing_path.parent.mkdir(parents=True, exist_ok=True)
        self.terminal._atomic_write_json(
            str(closing_path),
            {
                "schema": 1,
                "month": "2026-04",
                "closed_at": "2026-04-25T12:00:00",
                "period_start": "2026-04-01T00:00:00",
                "period_end_effective": "2026-04-25T12:00:00",
                "terminal_id": "other-terminal",
                "invoice_files": {
                    "xlsx": str(xlsx_path),
                    "pdf": "",
                },
                "paypal": {},
            },
        )

        restored = self.terminal.restore_ui_history(history_id)

        self.assertIsNotNone(restored)
        self.assertTrue(closing_path.exists())
        self.assertTrue(xlsx_path.exists())
        self.assertEqual(restored["sync_cleanup"]["closings_removed"], [])

    def test_write_invoice_xlsx_includes_header_filter_and_formats(self):
        xlsx_path = Path(self.temp_dir.name) / "formatted.xlsx"
        self.terminal._write_invoice_xlsx(
            str(xlsx_path),
            "Aktueller Stand",
            "Stand: 2026-04-01T00:00:00 bis 2026-04-25T12:00:00",
            ["name", "kontostand_eur", "letzte_aktivitaet"],
            [["Alice", 12.5, "2026-04-25T18:30:00"]],
        )

        with zipfile.ZipFile(xlsx_path, "r") as zf:
            styles_xml = zf.read("xl/styles.xml").decode("utf-8")
            sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")

        self.assertIn("autoFilter", sheet_xml)
        self.assertIn('fgColor rgb="FF8B4513"', styles_xml)
        self.assertIn('numFmtId="164"', styles_xml)
        self.assertIn('numFmtId="165"', styles_xml)

    def test_prune_ui_history_keeps_latest_entries(self):
        for idx in range(5):
            self.terminal.record_ui_history("Eintrag " + str(idx), "Test")

        deleted = self.terminal.prune_ui_history(keep_last=3)

        self.assertGreaterEqual(deleted, 3)
        remaining = self.terminal.get_ui_history(limit=10)
        self.assertEqual(len(remaining), 3)
        self.assertEqual(remaining[0][2], "Eintrag 4")
        self.assertEqual(remaining[-1][2], "Eintrag 2")

    def test_last_mill_reset_stats_are_restored_from_config(self):
        config.terminal_config["mill_last_reset_stats"] = {"with_pull": 4, "no_pull": 7}
        config.save_terminal_config(config.terminal_config)

        other_terminal = TestTerminal(Path(self.temp_dir.name) / "other.sqlite3")

        self.assertEqual(
            other_terminal.get_last_mill_reset_stats(),
            {"with_pull": 4, "no_pull": 7},
        )

    def test_persist_last_mill_reset_stats_updates_config(self):
        self.terminal.last_mill_reset_stats = {"with_pull": 2, "no_pull": 9}

        self.terminal._persist_last_mill_reset_stats()

        self.assertEqual(
            config.terminal_config["mill_last_reset_stats"],
            {"with_pull": 2, "no_pull": 9},
        )

    def test_fetch_mill_logs_reads_reset_stats_after_log_end(self):
        class FakeSerial:
            def __init__(self, lines):
                self.lines = [line.encode("utf-8") for line in lines]
                self.timeout = 0.25
                self.writes = []

            def flushInput(self):
                pass

            def flushOutput(self):
                pass

            def write(self, payload):
                self.writes.append(payload)

            def readline(self):
                if self.lines:
                    return self.lines.pop(0)
                return b""

        fake = FakeSerial([
            "pong\n",
            "MILL_LOG_START\n",
            "AABBCCDD;1;0;9\n",
            "MILL_LOG_END\n",
            "MILL_LOG_INFO:ResetStats with_pull=3;no_pull=8\n",
        ])
        self.terminal.SerialConnection = fake
        self.terminal.hardware_connected = True
        self.terminal.ensure_hardware_connection = lambda: True

        lines = self.terminal.fetch_mill_logs()

        self.assertEqual(lines, ["AABBCCDD;1;0;9"])
        self.assertEqual(
            self.terminal.get_last_mill_reset_stats(),
            {"with_pull": 3, "no_pull": 8},
        )
        self.assertEqual(
            config.terminal_config["mill_last_reset_stats"],
            {"with_pull": 3, "no_pull": 8},
        )

    def test_total_sync_imports_foreign_topup_without_bouncing_it_back(self):
        sync_root = Path(self.temp_dir.name) / "sync"
        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first = TestTerminal(Path(self.temp_dir.name) / "first.sqlite3")
        first.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        first.log_topup(
            "123",
            3.0,
            6,
            "Vorkasse",
            credit_delta=6,
            account_delta=3.0,
            note="Aufladung",
        )

        first_result = first.run_total_sync(str(sync_root))
        self.assertTrue(first_result["exported"])

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second = TestTerminal(Path(self.temp_dir.name) / "second.sqlite3")
        second_result = second.run_total_sync(str(sync_root))

        rows = second.get_topups(card_id="123", limit=10)
        self.assertEqual(second_result["imported_rows"], 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "123")
        self.assertEqual(rows[0][2], 3.0)

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second_again = second.run_total_sync(str(sync_root))
        self.assertFalse(second_again["exported"])

    def test_total_sync_creates_snapshot_and_checkpoint(self):
        sync_root = Path(self.temp_dir.name) / "sync_snapshot"
        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        terminal = TestTerminal(Path(self.temp_dir.name) / "snapshot.sqlite3")
        terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)

        result = terminal.run_total_sync(str(sync_root))

        snapshots = list((sync_root / "snapshots").glob("*.json"))
        checkpoints = list((sync_root / "checkpoints").glob("*.json"))
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(len(checkpoints), 1)
        self.assertTrue(result["snapshot_path"])
        self.assertTrue(result["checkpoint_path"])
        with open(snapshots[0], "r", encoding="utf-8") as fp:
            snapshot = json.load(fp)
        self.assertEqual(snapshot["sync_schema"], 1)
        self.assertIn("app_version", snapshot)

    def test_sync_status_reports_latest_snapshot_and_checkpoint(self):
        sync_root = Path(self.temp_dir.name) / "sync_status"
        config.terminal_config["terminal_id"] = "terminal-status"
        config.save_terminal_config(config.terminal_config)
        terminal = TestTerminal(Path(self.temp_dir.name) / "status.sqlite3")
        terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        terminal.run_total_sync(str(sync_root))

        status = terminal.get_sync_status(str(sync_root))

        self.assertTrue(status["latest_snapshot"])
        self.assertTrue(status["latest_checkpoint"])
        self.assertTrue(status["latest_snapshot_id"].startswith("snapshot-"))
        self.assertTrue(status["latest_checkpoint_id"].startswith("checkpoint-"))
        self.assertEqual(status["local_counts"]["cards"], 1)
        self.assertFalse(status["local_data_empty"])

    def test_new_terminal_bootstraps_from_snapshot_and_newer_events(self):
        sync_root = Path(self.temp_dir.name) / "sync_bootstrap"
        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first = TestTerminal(Path(self.temp_dir.name) / "bootstrap_first.sqlite3")
        first.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        first.log_topup(
            "123",
            2.0,
            4,
            "Vorkasse",
            credit_delta=4,
            account_delta=2.0,
            note="Vor Snapshot",
        )
        first.run_total_sync(str(sync_root))
        first.log_topup(
            "123",
            1.0,
            6,
            "Vorkasse",
            credit_delta=2,
            account_delta=1.0,
            note="Nach Snapshot",
        )
        first.run_background_sync(str(sync_root))

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second = TestTerminal(Path(self.temp_dir.name) / "bootstrap_second.sqlite3")
        result = second.bootstrap_from_latest_snapshot(str(sync_root))

        rows = second.get_topups(card_id="123", limit=10)
        notes = {str(row[5]) for row in rows}
        self.assertEqual(len(rows), 2)
        self.assertIn("Vor Snapshot", notes)
        self.assertIn("Nach Snapshot", notes)
        self.assertGreaterEqual(result["imported_rows"], 1)
        self.assertFalse(second.is_local_data_empty())

    def test_snapshot_bootstrap_rejects_non_empty_database(self):
        sync_root = Path(self.temp_dir.name) / "sync_bootstrap_nonempty"
        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first = TestTerminal(Path(self.temp_dir.name) / "nonempty_first.sqlite3")
        first.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        first.run_total_sync(str(sync_root))

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second = TestTerminal(Path(self.temp_dir.name) / "nonempty_second.sqlite3")
        second.save_card_account_settings("999", card_name="Local", pricing_tier=PRICE_TIER_1)

        with self.assertRaises(ValueError):
            second.bootstrap_from_latest_snapshot(str(sync_root))

    def test_monthly_accounting_settings_are_written_to_sync_folder(self):
        sync_root = Path(self.temp_dir.name) / "sync_monthly_settings"
        settings = self.terminal.ensure_monthly_accounting_settings(str(sync_root))

        settings_path = sync_root / "settings" / "monthly_accounting.json"
        self.assertTrue(settings_path.exists())
        with open(settings_path, "r", encoding="utf-8") as fp:
            stored = json.load(fp)
        self.assertEqual(stored["schema"], 1)
        self.assertEqual(stored["invoice_export_format"], ["xlsx", "pdf"])
        self.assertEqual(settings["invoice_folder"], "rechnungen")

    def test_monthly_closing_moves_later_bookings_to_next_period(self):
        sync_root = Path(self.temp_dir.name) / "sync_closing_period"
        self._insert_topup(
            "123",
            2.0,
            4,
            "PayPal",
            0,
            2.0,
            "2026-04-24T10:00:00",
        )
        self._insert_topup(
            "123",
            3.0,
            4,
            "PayPal",
            0,
            3.0,
            "2026-04-28T10:00:00",
        )

        self.terminal.write_monthly_closing(
            str(sync_root),
            2026,
            4,
            closed_at="2026-04-25T12:00:00",
            invoice_result={},
            sync_result={},
            paypal_result={},
        )

        april_period, april_rows = self.terminal.get_monthly_accounting_overview_for_month(str(sync_root), 2026, 4)
        may_period, may_rows = self.terminal.get_monthly_accounting_overview_for_month(str(sync_root), 2026, 5)

        self.assertEqual(april_period["period_end_effective"], "2026-04-25T12:00:00")
        self.assertEqual(may_period["period_start"], "2026-04-25T12:00:01")
        self.assertEqual(april_rows[0][4], 2.0)
        self.assertEqual(may_rows[0][4], 3.0)

    def test_monthly_invoice_exports_xlsx_and_pdf_to_sync_folder(self):
        sync_root = Path(self.temp_dir.name) / "sync_invoice_export"
        self._insert_topup(
            "123",
            2.0,
            4,
            "PayPal",
            0,
            2.0,
            "2026-04-24T10:00:00",
        )

        result = self.terminal.export_monthly_invoice(
            str(sync_root),
            2026,
            4,
            closing_time="2026-04-25T12:00:00",
        )

        self.assertTrue(Path(result["xlsx_path"]).exists())
        self.assertTrue(Path(result["pdf_path"]).exists())
        self.assertIn(str(sync_root / "rechnungen" / "2026"), result["xlsx_path"])
        self.assertGreater(Path(result["pdf_path"]).stat().st_size, 100)

    def test_paypal_alias_rule_can_be_added_and_deleted(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)

        key = self.terminal.save_paypal_alias("Anderer PayPal Account", "123")
        rules = self.terminal.get_paypal_match_rules()

        self.assertEqual(key, "alias:anderer paypal account")
        self.assertEqual(rules[key], "123")
        self.assertTrue(self.terminal.delete_paypal_match_rule(key))
        self.assertNotIn(key, self.terminal.get_paypal_match_rules())

    def test_paypal_match_rule_deletion_is_synced(self):
        sync_root = Path(self.temp_dir.name) / "sync_paypal_rule_delete"
        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first = TestTerminal(Path(self.temp_dir.name) / "rule_delete_first.sqlite3")
        first.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        key = first.save_paypal_alias("Alice privat", "123")
        first.run_background_sync(str(sync_root))

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second = TestTerminal(Path(self.temp_dir.name) / "rule_delete_second.sqlite3")
        second.run_background_sync(str(sync_root))
        self.assertEqual(second.get_paypal_match_rules()[key], "123")

        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first.delete_paypal_match_rule(key)
        first.run_background_sync(str(sync_root))

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second.run_background_sync(str(sync_root))
        self.assertNotIn(key, second.get_paypal_match_rules())

    def test_create_local_backup_prunes_daily_backups(self):
        config.terminal_config["backup_daily_keep"] = 2
        config.save_terminal_config(config.terminal_config)
        backup_root = Path(self.temp_dir.name) / "backups"

        for _idx in range(3):
            self.terminal.create_local_backup(reason="daily", backup_root=str(backup_root))

        files = list((backup_root / "daily").glob("*.sqlite3"))
        self.assertLessEqual(len(files), 2)

    def test_background_sync_imports_without_creating_backup_or_snapshot(self):
        sync_root = Path(self.temp_dir.name) / "sync"
        sync_root.mkdir()

        config.terminal_config["terminal_id"] = "terminal-a"
        config.save_terminal_config(config.terminal_config)
        first = TestTerminal(Path(self.temp_dir.name) / "bg_first.sqlite3")
        first.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        first.log_topup(
            "123",
            2.0,
            4,
            "Vorkasse",
            credit_delta=4,
            account_delta=2.0,
            note="AutoSync-Test",
        )

        first_result = first.run_background_sync(str(sync_root))
        self.assertFalse(first_result["skipped"])
        self.assertTrue(first_result["exported"])
        self.assertFalse((Path(first.db_path).parent / "backups" / "pre_sync").exists())
        self.assertEqual(list((sync_root / "snapshots").glob("*.json")), [])

        config.terminal_config["terminal_id"] = "terminal-b"
        config.save_terminal_config(config.terminal_config)
        second = TestTerminal(Path(self.temp_dir.name) / "bg_second.sqlite3")
        second_result = second.run_background_sync(str(sync_root))

        rows = second.get_topups(card_id="123", limit=10)
        self.assertEqual(second_result["imported_rows"], 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], 2.0)

    def test_local_sync_pending_detects_unexported_changes(self):
        sync_root = Path(self.temp_dir.name) / "sync_pending"
        config.terminal_config["sync_root"] = str(sync_root)
        config.terminal_config["terminal_id"] = "terminal-pending"
        config.save_terminal_config(config.terminal_config)
        terminal = TestTerminal(Path(self.temp_dir.name) / "pending.sqlite3")
        terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)

        self.assertTrue(terminal.has_local_sync_pending())

        terminal.run_total_sync(str(sync_root))
        self.assertFalse(terminal.has_local_sync_pending())

        terminal.log_topup(
            "123",
            1.0,
            2,
            "Vorkasse",
            credit_delta=2,
            account_delta=1.0,
            note="Nach Sync",
        )
        self.assertTrue(terminal.has_local_sync_pending())

    def test_tariff_topup_retries_transient_no_card_and_logs_once(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        self.terminal.credit_setting = 0.5
        commands = []
        writes = []

        def fake_handle_command(command):
            commands.append(command)
            if command == "GetCardInformationV2":
                return "CARD|123|5|AABBCCDD"
            if command.startswith("WriteCreditV2|"):
                writes.append(command)
                if len(writes) == 1:
                    return "ERR|NO_CARD"
                return "WRITE_OK|AABBCCDD|7|0"
            return ""

        original_sleep = terminal_module.time.sleep
        self.terminal.handle_command = fake_handle_command
        terminal_module.time.sleep = lambda _seconds: None
        try:
            ok = self.terminal.write_topup_with_snapshot(
                "123",
                "AABBCCDD",
                5,
                1.0,
                billing_mode="Kredit",
            )
        finally:
            terminal_module.time.sleep = original_sleep

        self.assertTrue(ok)
        self.assertEqual(len(writes), 2)
        self.assertTrue(commands[0].startswith("WriteCreditV2|"))
        self.assertTrue(commands[1].startswith("WriteCreditV2|"))
        topups = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(len(topups), 1)
        self.assertEqual(topups[0][2], 1.0)
        self.assertEqual(topups[0][3], 7)
        self.assertEqual(topups[0][4], "Kredit")

    def test_tariff_topup_logs_when_write_reply_is_lost_but_card_has_target_credit(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        self.terminal.credit_setting = 0.5
        snapshots = ["CARD|123|5|AABBCCDD", "CARD|123|7|AABBCCDD"]
        writes = []

        def fake_handle_command(command):
            if command == "GetCardInformationV2":
                return snapshots.pop(0) if snapshots else "CARD|123|7|AABBCCDD"
            if command.startswith("WriteCreditV2|"):
                writes.append(command)
                return ""
            return ""

        original_sleep = terminal_module.time.sleep
        self.terminal.handle_command = fake_handle_command
        terminal_module.time.sleep = lambda _seconds: None
        try:
            ok = self.terminal.write_topup_with_snapshot(
                "123",
                "AABBCCDD",
                5,
                1.0,
                billing_mode="Vorkasse",
            )
        finally:
            terminal_module.time.sleep = original_sleep

        self.assertTrue(ok)
        self.assertEqual(len(writes), 1)
        topups = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(len(topups), 1)
        self.assertEqual(topups[0][3], 7)
        self.assertEqual(topups[0][4], "Vorkasse")

    def test_credit_topup_is_offset_by_existing_payment_balance(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        self.terminal.credit_setting = 0.5
        self.terminal.book_account_payment("123", 1.0, note="Online-Zahlung")

        def fake_handle_command(command):
            if command == "GetCardInformationV2":
                return "CARD|123|0|AABBCCDD"
            if command.startswith("WriteCreditV2|"):
                return "WRITE_OK|AABBCCDD|3|0"
            return ""

        original_sleep = terminal_module.time.sleep
        self.terminal.handle_command = fake_handle_command
        terminal_module.time.sleep = lambda _seconds: None
        try:
            ok = self.terminal.write_topup_with_snapshot(
                "123",
                "AABBCCDD",
                0,
                1.5,
                billing_mode="Kredit",
            )
        finally:
            terminal_module.time.sleep = original_sleep

        self.assertTrue(ok)
        topups = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(topups[0][4], "Kredit")
        self.assertEqual(topups[0][3], 3)

        with closing(sqlite3.connect(self.terminal.db_path)) as con:
            cur = con.cursor()
            cur.execute("SELECT account_delta FROM topups WHERE topup_type = 'Kredit'")
            self.assertEqual(cur.fetchone()[0], -1.5)

        overview = {row[0]: row for row in self.terminal.get_accounting_overview(limit=10)}
        self.assertEqual(overview["123"][4], -0.5)
        self.assertEqual(overview["123"][7], -0.5)

        info = self.terminal.get_card_pending_topup_balance("123")
        self.assertEqual(info["current_balance"], -0.5)
        self.assertEqual(info["loaded_credit_value"], 1.5)
        self.assertEqual(info["unloaded_prepaid_eur"], 0.0)

    def test_service_topup_logs_when_write_reply_is_lost_but_card_has_target_credit(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        self.terminal.service = True
        self.terminal.value = 9
        self.terminal.card_is_present = True
        self.terminal.ActiveCardId = "123"
        self.terminal.ActiveCardUidHex = "AABBCCDD"
        self.terminal.ActiveCardCredit_1 = 5
        snapshots = ["CARD|123|9|AABBCCDD"]
        writes = []

        def fake_handle_command(command):
            if command == "GetCardInformationV2":
                return snapshots.pop(0) if snapshots else "CARD|123|9|AABBCCDD"
            if command.startswith("WriteCreditV2|"):
                writes.append(command)
                return ""
            return ""

        original_sleep = terminal_module.time.sleep
        self.terminal.handle_command = fake_handle_command
        terminal_module.time.sleep = lambda _seconds: None
        try:
            ok = self.terminal.write_to_chip()
        finally:
            terminal_module.time.sleep = original_sleep

        self.assertTrue(ok)
        self.assertEqual(len(writes), 1)
        topups = self.terminal.get_topups(card_id="123", limit=10)
        self.assertEqual(len(topups), 1)
        self.assertEqual(topups[0][3], 9)
        self.assertEqual(topups[0][4], "Service")

    def test_topup_reports_remainder_when_amount_is_not_divisible_by_tariff(self):
        self.terminal.save_card_account_settings("123", card_name="Alice", pricing_tier=PRICE_TIER_1)
        self.terminal.credit_setting = 0.5
        outputs = []

        def fake_output(text):
            outputs.append(str(text))

        def fake_handle_command(command):
            if command.startswith("WriteCreditV2|"):
                return "WRITE_OK|AABBCCDD|2|0"
            return ""

        original_sleep = terminal_module.time.sleep
        self.terminal.output = fake_output
        self.terminal.handle_command = fake_handle_command
        terminal_module.time.sleep = lambda _seconds: None
        try:
            ok = self.terminal.write_topup_with_snapshot(
                "123",
                "AABBCCDD",
                0,
                1.2,
                billing_mode="Vorkasse",
            )
        finally:
            terminal_module.time.sleep = original_sleep

        self.assertTrue(ok)
        self.assertIn("Nicht ladbarer Restbetrag: 0.2 EUR", outputs)

    def test_service_mode_is_already_active_when_ui_update_is_emitted(self):
        observed_states = []
        self.terminal.UpdateUi.connect(lambda: observed_states.append(bool(self.terminal.service)))

        self.terminal.setValueService()

        self.assertTrue(observed_states)
        self.assertTrue(observed_states[-1])

    def test_tariff_mode_is_already_active_when_ui_update_is_emitted(self):
        self.terminal.service = True
        observed_states = []
        observed_prices = []

        def _capture():
            observed_states.append(bool(self.terminal.service))
            observed_prices.append(float(self.terminal.active_credit_setting))

        self.terminal.UpdateUi.connect(_capture)

        self.terminal.setValue2()

        self.assertTrue(observed_states)
        self.assertFalse(observed_states[-1])
        self.assertEqual(observed_prices[-1], float(self.terminal.credit_setting_2))


if __name__ == "__main__":
    unittest.main()
