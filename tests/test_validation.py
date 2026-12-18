import random
import string
import unittest
from datetime import datetime, timezone

from code.errors import ValidationError
from code.validation import (
    money_to_cents,
    optional_text,
    parse_datetime,
    positive_integer,
    required_text,
    validate_id_card,
    validate_phone,
)


class ValidationTests(unittest.TestCase):
    def test_positive_integer_rejects_boolean_fraction_and_zero(self):
        for value in (True, "1.5", "0"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    positive_integer(value, "名额")
        self.assertEqual(positive_integer("0", "名额", allow_zero=True), 0)

    def test_money_uses_half_up_cent_rounding(self):
        self.assertEqual(money_to_cents("10.005"), 1001)
        self.assertEqual(money_to_cents("0"), 0)
        for value in ("NaN", "Infinity", "-0.01", "invalid"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    money_to_cents(value)

    def test_id_card_normalizes_lowercase_check_character(self):
        self.assertEqual(
            validate_id_card("11010119900101001x"), "11010119900101001X"
        )
        with self.assertRaises(ValidationError):
            validate_id_card("1101011990010100")

    def test_datetime_accepts_z_and_assigns_utc_to_naive_values(self):
        expected = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
        self.assertEqual(parse_datetime("2026-01-02T03:04:00Z", "时间"), expected)
        self.assertEqual(
            parse_datetime("2026-01-02T03:04:00", "时间"), expected
        )
        with self.assertRaises(ValidationError):
            parse_datetime("not-a-date", "时间")

    def test_text_validation_trims_and_enforces_length(self):
        self.assertEqual(required_text("  活动  ", "名称"), "活动")
        self.assertEqual(optional_text("  ", "备注"), "")
        with self.assertRaises(ValidationError):
            required_text("超长", "名称", maximum=1)

    def test_required_text_rejects_non_text_and_blank_values(self):
        for value in (None, 42, " \t "):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    required_text(value, "名称")

    def test_optional_text_rejects_non_text_and_overlong_values(self):
        for value in (42, "备注过长"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    optional_text(value, "备注", maximum=3)

    def test_positive_integer_accepts_canonical_positive_values(self):
        self.assertEqual(positive_integer(3, "名额"), 3)
        self.assertEqual(positive_integer(" 4 ", "名额"), 4)
        with self.assertRaises(ValidationError):
            positive_integer("3.0", "名额")

    def test_datetime_offset_is_normalized_to_utc(self):
        parsed = parse_datetime("2026-01-02T05:04:00+02:00", "时间")
        self.assertEqual(parsed, datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc))

    def test_phone_accepts_common_separators_and_rejects_letters(self):
        self.assertEqual(validate_phone("+86 138-0000-0001"), "+86 138-0000-0001")
        with self.assertRaises(ValidationError):
            validate_phone("1380000abcd")

    def test_seeded_fuzz_inputs_do_not_escape_validation_contract(self):
        generator = random.Random(20261206)
        alphabet = string.printable + "中文\x00"
        for _ in range(500):
            value = "".join(
                generator.choice(alphabet)
                for _ in range(generator.randrange(0, 40))
            )
            with self.subTest(value=value):
                for validator in (
                    lambda: positive_integer(value, "输入"),
                    lambda: money_to_cents(value, "输入"),
                    lambda: parse_datetime(value, "输入"),
                ):
                    try:
                        validator()
                    except ValidationError:
                        pass


if __name__ == "__main__":
    unittest.main()
