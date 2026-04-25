import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Dict, Iterable, List, Optional


class PayPalImportError(RuntimeError):
    pass


@dataclass
class PayPalTransaction:
    transaction_key: str
    transaction_id: str
    event_code: str
    status: str
    initiated_at: str
    updated_at: str
    amount: float
    currency: str
    payer_name: str
    payer_email: str
    subject: str
    note: str
    invoice_id: str
    raw: dict


def _parse_paypal_datetime(value: str) -> Optional[datetime]:
    text = str(value or "").strip()
    if text == "":
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    if text.endswith("Z"):
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def format_sync_timestamp(value: Optional[datetime]) -> str:
    if value is None:
        return ""
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_sync_timestamp(value: str) -> Optional[datetime]:
    return _parse_paypal_datetime(value)


def paypal_time_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def default_sync_start(now: Optional[datetime] = None) -> datetime:
    reference = now or paypal_time_now()
    return reference - timedelta(days=30)


def normalize_match_text(value: str) -> str:
    lowered = str(value or "").strip().lower()
    chars = []
    prev_space = False
    for ch in lowered:
        if ch.isalnum():
            chars.append(ch)
            prev_space = False
        else:
            if not prev_space:
                chars.append(" ")
            prev_space = True
    return " ".join("".join(chars).split())


def _tokenize(value: str) -> List[str]:
    normalized = normalize_match_text(value)
    if normalized == "":
        return []
    return [token for token in normalized.split(" ") if token]


def build_transaction_match_keys(transaction: PayPalTransaction) -> List[str]:
    keys = []
    email_key = normalize_match_text(transaction.payer_email)
    name_key = normalize_match_text(transaction.payer_name)
    if email_key:
        keys.append("email:" + email_key)
    if name_key:
        keys.append("name:" + name_key)
    return keys


def build_import_note(transaction: PayPalTransaction) -> str:
    parts = ["PayPal"]
    if transaction.payer_name:
        parts.append(transaction.payer_name)
    if transaction.payer_email:
        parts.append("<" + transaction.payer_email + ">")
    if transaction.subject:
        parts.append(transaction.subject)
    return " | ".join(parts)


def _to_decimal(value) -> Decimal:
    text = str(value or "").strip()
    if text == "":
        return Decimal("0")
    normalized = text.replace("\u00a0", "").replace(" ", "")
    if "," in normalized and "." in normalized:
        if normalized.rfind(",") > normalized.rfind("."):
            normalized = normalized.replace(".", "").replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    elif "," in normalized:
        normalized = normalized.replace(".", "").replace(",", ".")
    try:
        return Decimal(normalized)
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _header_key(value: str) -> str:
    chars = []
    for ch in str(value or "").strip().lower():
        if ch.isalnum():
            chars.append(ch)
        elif ch in (" ", "_", "-"):
            chars.append(" ")
    return " ".join("".join(chars).split())


def _is_success_status(value: str) -> bool:
    normalized = normalize_match_text(value)
    return normalized in {
        "completed",
        "cleared",
        "paid",
        "abgeschlossen",
        "gebucht",
        "bezahlt",
        "erfolgreich",
    }


def _detect_encoding(path: str) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            with open(path, "r", encoding=encoding, newline="") as fh:
                fh.read(1024)
            return encoding
        except UnicodeDecodeError:
            continue
    return "utf-8-sig"


def _detect_dialect(sample: str):
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        class _Fallback(csv.Dialect):
            delimiter = ","
            quotechar = '"'
            doublequote = True
            skipinitialspace = False
            lineterminator = "\n"
            quoting = csv.QUOTE_MINIMAL
        return _Fallback


def _get_value(row: dict, aliases: Iterable[str]) -> str:
    for alias in aliases:
        key = _header_key(alias)
        if key in row and str(row[key]).strip() != "":
            return str(row[key]).strip()
    return ""


def _parse_csv_datetime(date_text: str, time_text: str, tz_text: str) -> Optional[datetime]:
    date_text = str(date_text or "").strip()
    time_text = str(time_text or "").strip()
    tz_text = str(tz_text or "").strip()
    if date_text == "":
        return None

    combined = (date_text + " " + time_text).strip()
    formats = [
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M:%S %p",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
    ]
    parsed = None
    for fmt in formats:
        try:
            parsed = datetime.strptime(combined, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        for fmt in ("%m/%d/%Y", "%d.%m.%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(date_text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None

    timezone_map = {
        "PST": timezone(timedelta(hours=-8)),
        "PDT": timezone(timedelta(hours=-7)),
        "UTC": timezone.utc,
        "GMT": timezone.utc,
        "CET": timezone(timedelta(hours=1)),
        "CEST": timezone(timedelta(hours=2)),
    }
    tzinfo = timezone_map.get(tz_text.upper()) if tz_text else None
    if tzinfo is None:
        tzinfo = datetime.now().astimezone().tzinfo or timezone.utc
    return parsed.replace(tzinfo=tzinfo).astimezone(timezone.utc)


def _build_transaction_key(row: dict) -> str:
    return "|".join(
        [
            str(row.get("transaction_id") or ""),
            str(row.get("type") or ""),
            str(row.get("status") or ""),
            str(row.get("initiated_at") or ""),
            str(row.get("currency") or ""),
            str(row.get("gross") or ""),
        ]
    )


def _row_to_transaction(row: dict) -> Optional[PayPalTransaction]:
    initiated = _parse_csv_datetime(
        row.get("date", ""),
        row.get("time", ""),
        row.get("timezone", ""),
    )
    if initiated is None:
        return None

    amount = float(_to_decimal(row.get("gross", "")))
    transaction_id = str(row.get("transaction_id") or "").strip()
    payer_name = str(row.get("name") or "").strip()
    payer_email = str(row.get("from_email") or "").strip()
    subject = str(row.get("subject") or "").strip()
    status = str(row.get("status") or "").strip()
    tx_type = str(row.get("type") or "").strip()
    currency = str(row.get("currency") or "").strip().upper()

    return PayPalTransaction(
        transaction_key=_build_transaction_key(
            {
                "transaction_id": transaction_id,
                "type": tx_type,
                "status": status,
                "initiated_at": format_sync_timestamp(initiated),
                "currency": currency,
                "gross": row.get("gross", ""),
            }
        ),
        transaction_id=transaction_id,
        event_code=tx_type,
        status=status,
        initiated_at=format_sync_timestamp(initiated),
        updated_at=format_sync_timestamp(initiated),
        amount=amount,
        currency=currency,
        payer_name=payer_name,
        payer_email=payer_email,
        subject=subject,
        note=str(row.get("note") or "").strip(),
        invoice_id=str(row.get("invoice_id") or "").strip(),
        raw=dict(row),
    )


def inspect_paypal_csv_file(path: str, currency: str = "EUR") -> dict:
    if str(path or "").strip() == "":
        raise PayPalImportError("Keine PayPal-Datei ausgewählt.")

    encoding = _detect_encoding(path)
    with open(path, "r", encoding=encoding, newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        dialect = _detect_dialect(sample)
        reader = csv.DictReader(fh, dialect=dialect)
        if reader.fieldnames is None:
            raise PayPalImportError("Die Datei enthält keine Kopfzeile.")

        normalized_headers = {_header_key(name): name for name in reader.fieldnames}
        rows = []
        for raw_row in reader:
            normalized_row = {}
            for normalized, original in normalized_headers.items():
                normalized_row[normalized] = raw_row.get(original, "")

            row = {
                "date": _get_value(normalized_row, ["Date", "Datum"]),
                "time": _get_value(normalized_row, ["Time", "Uhrzeit"]),
                "timezone": _get_value(normalized_row, ["TimeZone", "Timezone", "Zeitzone"]),
                "name": _get_value(normalized_row, ["Name"]),
                "type": _get_value(normalized_row, ["Type", "Typ"]),
                "status": _get_value(normalized_row, ["Status"]),
                "currency": _get_value(normalized_row, ["Currency", "Währung"]),
                "gross": _get_value(normalized_row, ["Gross", "Brutto"]),
                "from_email": _get_value(
                    normalized_row,
                    [
                        "From Email Address",
                        "Von E Mail Adresse",
                        "Von Email Adresse",
                        "Absender E Mail Adresse",
                        "Absender Email Adresse",
                    ],
                ),
                "to_email": _get_value(
                    normalized_row,
                    [
                        "To Email Address",
                        "An E Mail Adresse",
                        "An Email Adresse",
                        "Empfänger E Mail Adresse",
                        "Empfänger Email Adresse",
                    ],
                ),
                "transaction_id": _get_value(normalized_row, ["Transaction ID", "Transaktionscode", "Transaktions ID"]),
                "subject": _get_value(normalized_row, ["Subject", "Betreff"]),
                "note": _get_value(normalized_row, ["Note", "Hinweis"]),
                "invoice_id": _get_value(normalized_row, ["Invoice ID", "Rechnungsnummer"]),
            }
            rows.append(row)

    transactions = []
    target_currency = str(currency or "").strip().upper()
    seen_statuses = set()
    seen_currencies = set()
    stats = {
        "total_rows": len(rows),
        "invalid_datetime": 0,
        "wrong_currency": 0,
        "non_positive": 0,
        "failed_status": 0,
        "matching_rows": 0,
        "duplicate_rows": 0,
        "seen_statuses": [],
        "seen_currencies": [],
    }
    for row in rows:
        status_value = str(row.get("status") or "").strip()
        currency_value = str(row.get("currency") or "").strip().upper()
        if status_value:
            seen_statuses.add(status_value)
        if currency_value:
            seen_currencies.add(currency_value)
        transaction = _row_to_transaction(row)
        if transaction is None:
            stats["invalid_datetime"] += 1
            continue
        if target_currency and transaction.currency and transaction.currency != target_currency:
            stats["wrong_currency"] += 1
            continue
        if transaction.amount <= 0:
            stats["non_positive"] += 1
            continue
        if not _is_success_status(transaction.status):
            stats["failed_status"] += 1
            continue
        transactions.append(transaction)

    unique = {transaction.transaction_key: transaction for transaction in transactions}
    stats["matching_rows"] = len(unique)
    stats["duplicate_rows"] = max(0, len(transactions) - len(unique))
    stats["seen_statuses"] = sorted(seen_statuses)
    stats["seen_currencies"] = sorted(seen_currencies)
    return {
        "transactions": sorted(unique.values(), key=lambda item: (item.initiated_at, item.transaction_id)),
        "stats": stats,
    }


def parse_paypal_csv_file(path: str, currency: str = "EUR") -> List[PayPalTransaction]:
    return inspect_paypal_csv_file(path, currency=currency)["transactions"]


def _match_score(transaction: PayPalTransaction, user: dict) -> (int, str):
    card_name = str(user.get("card_name") or "")
    card_id = str(user.get("card_id") or "")
    balance = float(user.get("current_balance") or 0.0)

    payer_name_norm = normalize_match_text(transaction.payer_name)
    email_local_norm = normalize_match_text(transaction.payer_email.split("@", 1)[0] if "@" in transaction.payer_email else transaction.payer_email)
    subject_norm = normalize_match_text(" ".join([transaction.subject, transaction.note, transaction.invoice_id]))
    card_name_norm = normalize_match_text(card_name)

    score = 0
    reasons = []

    if card_name_norm and payer_name_norm and card_name_norm == payer_name_norm:
        score += 140
        reasons.append("Name passt exakt")
    elif card_name_norm and card_name_norm in (email_local_norm, subject_norm):
        score += 100
        reasons.append("Name in PayPal-Daten gefunden")

    card_tokens = set(_tokenize(card_name))
    txn_tokens = set(_tokenize(" ".join([transaction.payer_name, transaction.payer_email, transaction.subject, transaction.note, transaction.invoice_id])))
    overlap = len(card_tokens & txn_tokens)
    if overlap > 0:
        score += overlap * 15
        reasons.append("Token-Überlappung " + str(overlap))

    if card_id and card_id in transaction.subject:
        score += 120
        reasons.append("Karten-ID im Betreff")

    if balance < 0 and abs(abs(balance) - float(transaction.amount)) < 0.01:
        score += 60
        reasons.append("Betrag entspricht offener Schuld")
    elif balance < 0 and abs(abs(balance) - float(transaction.amount)) <= 1.0:
        score += 20
        reasons.append("Betrag nahe an offener Schuld")

    return score, ", ".join(reasons)


def suggest_user_for_transaction(transaction: PayPalTransaction, users: Iterable[dict], match_rules: Dict[str, str]):
    known_users = list(users)
    by_card_id = {str(user.get("card_id")): user for user in known_users}

    for payer_key in build_transaction_match_keys(transaction):
        mapped_card_id = str(match_rules.get(payer_key) or "")
        if mapped_card_id in by_card_id:
            return {
                "card_id": mapped_card_id,
                "reason": "Gemerkte Zuordnung",
                "score": 1000,
            }

    transaction_text = normalize_match_text(
        " ".join([
            transaction.payer_name,
            transaction.payer_email,
            transaction.subject,
            transaction.note,
            transaction.invoice_id,
        ])
    )
    for payer_key, mapped_card_id in match_rules.items():
        key_text = str(payer_key or "")
        if not key_text.startswith("alias:"):
            continue
        alias_text = normalize_match_text(key_text.split(":", 1)[1])
        if alias_text and alias_text in transaction_text and str(mapped_card_id) in by_card_id:
            return {
                "card_id": str(mapped_card_id),
                "reason": "Gemerkter Hinweis",
                "score": 950,
            }

    scored = []
    for user in known_users:
        score, reason = _match_score(transaction, user)
        if score <= 0:
            continue
        scored.append((score, reason, str(user.get("card_id"))))

    if len(scored) == 0:
        return {"card_id": "", "reason": "Kein belastbarer Vorschlag", "score": 0}

    scored.sort(key=lambda item: (-item[0], item[2]))
    best_score, best_reason, best_card_id = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else -1
    if best_score < 30 or (second_score >= 0 and best_score - second_score < 10):
        return {"card_id": "", "reason": "Mehrdeutig, bitte prüfen", "score": best_score}

    return {"card_id": best_card_id, "reason": best_reason or "Automatischer Vorschlag", "score": best_score}
