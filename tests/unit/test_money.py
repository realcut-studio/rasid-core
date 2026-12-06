"""النقود — أخطر نوع في المشروع.

سبب وجود هذه الاختبارات: `docs/audit.md` A-6. المحرك السابق كان يستخدم `float`
لكل مبلغ، وهذا غير مقبول في منتج قيمته الوحيدة رقم مالي يُعرض على تاجر.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from rasid.core.money import CurrencyMismatchError, Money, total


class TestFloatIsRejected:
    """الحارس الأهم: لا يدخل float إلى مسار مالي بأي طريقة."""

    def test_constructor_rejects_float(self) -> None:
        with pytest.raises(TypeError):
            Money(0.1)  # type: ignore[arg-type]

    def test_parse_rejects_float(self) -> None:
        with pytest.raises(TypeError):
            Money.parse(19.99)  # type: ignore[arg-type]

    def test_multiply_rejects_float(self) -> None:
        with pytest.raises(TypeError):
            Money.parse("10") * 1.5  # type: ignore[operator]


class TestPrecision:
    def test_the_classic_float_bug_does_not_happen(self) -> None:
        # 0.1 + 0.2 == 0.30000000000000004 بـ float
        result = Money.parse("0.1") + Money.parse("0.2")
        assert result.amount == Decimal("0.3000")

    def test_repeated_addition_does_not_drift(self) -> None:
        result = total([Money.parse("0.01")] * 1000)
        assert result.amount == Decimal("10.0000")

    def test_quantized_to_four_places(self) -> None:
        assert Money.parse("12.123456").amount == Decimal("12.1235")

    def test_display_rounds_half_up_not_bankers(self) -> None:
        # بايثون الافتراضي يقرّب 2.5 إلى 2 (تقريب مصرفي). النقود لا تفعل ذلك.
        assert Money.parse("0.125").for_display() == Decimal("0.13")


class TestCurrency:
    def test_adding_different_currencies_raises(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            Money.parse("10", "SAR") + Money.parse("10", "USD")

    def test_currency_is_normalised(self) -> None:
        assert Money.parse("1", "sar").currency == "SAR"

    def test_empty_total_keeps_requested_currency(self) -> None:
        assert total([], "USD") == Money.zero("USD")


class TestParsing:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("15.00", Decimal("15.0000")),  # المنصة تعيد الخصم نصًّا — assumptions V-34
            (15, Decimal("15.0000")),
            (Decimal("15.5"), Decimal("15.5000")),
            (" 15.50 ", Decimal("15.5000")),
            ("-3.25", Decimal("-3.2500")),
        ],
    )
    def test_accepted_forms(self, raw: str | int | Decimal, expected: Decimal) -> None:
        assert Money.parse(raw).amount == expected

    def test_garbage_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="not a valid money amount"):
            Money.parse("ر.س ١٢٣")

    @pytest.mark.parametrize(
        "raw",
        [
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
            "NaN",
            "Infinity",
            "-Infinity",
        ],
    )
    def test_non_finite_values_are_rejected(self, raw: str | Decimal) -> None:
        """لا يوجد مبلغ مالي غير محدود.

        ``Decimal`` يقبل هذه الرموز، لكن تركها تعبر ``Money`` ينقل
        قيمة لا يمكن ترتيبها أو تخزينها إلى كل حساب لاحق.
        """
        with pytest.raises(ValueError, match="finite"):
            Money.parse(raw)


class TestWireFormat:
    def test_amount_is_a_string_not_a_number(self) -> None:
        # رقم عائم في JSON يفقد الدقة في أي عميل JavaScript
        wire = Money.parse("8240.50").as_wire()
        assert wire == {"amount": "8240.5000", "currency": "SAR"}
        assert isinstance(wire["amount"], str)


class TestRatio:
    def test_zero_denominator_is_zero_not_an_error(self) -> None:
        assert Money.parse("10").ratio_of(Money.zero()) == Decimal(0)

    def test_ratio_is_exact(self) -> None:
        assert Money.parse("25").ratio_of(Money.parse("100")) == Decimal("0.25")
