from dataclasses import dataclass


def normalize_uid_hex(uid_hex):
    text = str(uid_hex or "").strip().upper()
    if len(text) % 2 != 0:
        raise ValueError("UID hex length must be even")
    if text and any(ch not in "0123456789ABCDEF" for ch in text):
        raise ValueError("UID hex contains invalid characters")
    return text


def encode_hex_field(text):
    return str(text or "").encode("utf-8").hex().upper()


def decode_hex_field(text):
    raw = bytes.fromhex(str(text or ""))
    return raw.decode("utf-8")


def build_set_mill_config_command(ssid, password, auth_key):
    return "SetMillConfigV2|{0}|{1}|{2}".format(
        encode_hex_field(ssid),
        encode_hex_field(password),
        encode_hex_field(auth_key),
    )


def build_write_credit_command(expected_uid_hex, credit):
    return "WriteCreditV2|{0}|{1}".format(
        normalize_uid_hex(expected_uid_hex),
        int(credit),
    )


def build_reset_credit_command(expected_uid_hex):
    return "ResetCreditV2|{0}".format(normalize_uid_hex(expected_uid_hex))


def build_init_card_command(timeout_ms=15000):
    return "InitV2|{0}".format(max(1000, int(timeout_ms)))


@dataclass(frozen=True)
class CardSnapshot:
    card_id: str
    credit: int
    uid_hex: str


def parse_card_info_response(response_text):
    text = str(response_text or "").strip()
    if not text.startswith("CARD|"):
        return None

    parts = text.split("|")
    if len(parts) != 4:
        return None

    card_id = str(parts[1] or "0").strip()
    uid_hex = normalize_uid_hex(parts[3])

    try:
        credit = int(parts[2])
    except ValueError:
        return None

    if card_id in ("", "0") or uid_hex == "":
        return None

    return CardSnapshot(card_id=card_id, credit=credit, uid_hex=uid_hex)
