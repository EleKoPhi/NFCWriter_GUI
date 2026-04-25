import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.protocol_utils import (
    build_init_card_command,
    build_reset_credit_command,
    build_set_mill_config_command,
    build_write_credit_command,
    decode_hex_field,
    encode_hex_field,
    parse_card_info_response,
)


class ProtocolUtilsTests(unittest.TestCase):
    def test_hex_roundtrip_supports_underscores(self):
        original = "Mill_Control_Test_123"
        encoded = encode_hex_field(original)
        self.assertEqual(decode_hex_field(encoded), original)

    def test_build_set_mill_config_command_uses_safe_hex_encoding(self):
        command = build_set_mill_config_command("Mill_Control", "pw_with_underscore", "secret_key")
        self.assertTrue(command.startswith("SetMillConfigV2|"))
        self.assertNotIn("pw_with_underscore", command)

    def test_parse_card_info_response(self):
        snapshot = parse_card_info_response("CARD|123456|42|A1B2C3D4")
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.card_id, "123456")
        self.assertEqual(snapshot.credit, 42)
        self.assertEqual(snapshot.uid_hex, "A1B2C3D4")

    def test_parse_card_info_response_returns_none_for_missing_card(self):
        self.assertIsNone(parse_card_info_response("CARD|0|-1|"))

    def test_build_write_credit_command_contains_expected_uid(self):
        self.assertEqual(
            build_write_credit_command("a1b2c3d4", 7),
            "WriteCreditV2|A1B2C3D4|7",
        )

    def test_build_reset_credit_command_contains_expected_uid(self):
        self.assertEqual(
            build_reset_credit_command("a1b2c3d4"),
            "ResetCreditV2|A1B2C3D4",
        )

    def test_build_init_card_command_enforces_min_timeout(self):
        self.assertEqual(build_init_card_command(250), "InitV2|1000")


if __name__ == "__main__":
    unittest.main()
