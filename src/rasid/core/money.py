"""النقود.

القاعدة الوحيدة: **لا `float` في أي مسار مالي، أبدًا.** قيمة المنتج كلها رقم
يُعرض على تاجر، و`0.1 + 0.2 != 0.3` تكفي لهدم الثقة به. التخزين `NUMERIC(14,4)`
وفي بايثون `Decimal`، والنقل في JSON **نص** لا رقمًا عائمًا — لأن أي عميل
JavaScript يحوّل الرقم العائم فيفقد الدقة عند حدود العرض.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Self

SCALE = Decimal("0.0001")
"""دقة التخزين: أربع خانات. تكفي لنِسَب الخصم بلا تراكم خطأ تقريب."""

DISPLAY_SCALE = Decimal("0.01")
"""دقة العرض: هللتان."""

DEFAULT_CURRENCY = "SAR"


class CurrencyMismatchError(ValueError):
    """جمع مبلغين بعملتين مختلفتين خطأ برمجي، لا حالة يُتعامل معها."""

    def __init__(self, left: str, right: str) -> None:
        super().__init__(f"currency mismatch: {left} != {right}")


class NonFiniteMoneyError(ValueError):
    """NaN and infinities are not monetary values."""


@dataclass(frozen=True, slots=True, order=False)
class Money:
    """مبلغ بعملة. غير قابل للتغيير، ولا يُجمع إلا مع عملته."""

    amount: Decimal
    currency: str = DEFAULT_CURRENCY

    def __post_init__(self) -> None:
        if not isinstance(self.amount, Decimal):  # حارس وقت تشغيل مقصود
            raise TypeError("Money.amount must be Decimal, never float")
        if not self.amount.is_finite():
            raise NonFiniteMoneyError("money amount must be finite")
        object.__setattr__(self, "amount", self.amount.quantize(SCALE, ROUND_HALF_UP))
        object.__setattr__(self, "currency", self.currency.upper())

    # ── بناء ────────────────────────────────────────────────────────
    @classmethod
    def zero(cls, currency: str = DEFAULT_CURRENCY) -> Self:
        return cls(Decimal(0), currency)

    @classmethod
    def parse(cls, value: str | int | Decimal, currency: str = DEFAULT_CURRENCY) -> Self:
        """يقبل نصًا أو عددًا صحيحًا أو Decimal. **لا يقبل float عمدًا.**

        المنصة تعيد بعض المبالغ نصًّا (`"15.00"`) وبعضها رقمًا — انظر
        `docs/assumptions.md` V-34. كلاهما يمر من هنا.
        """
        if isinstance(value, float):
            raise TypeError("float is not accepted as a money value")
        try:
            return cls(Decimal(str(value).strip()), currency)
        except InvalidOperation as exc:
            raise ValueError(f"not a valid money amount: {value!r}") from exc

    # ── حساب ────────────────────────────────────────────────────────
    def _same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(self.currency, other.currency)

    def __add__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money(self.amount - other.amount, self.currency)

    def __mul__(self, factor: int | Decimal) -> Money:
        if isinstance(factor, float):
            raise TypeError("cannot multiply Money by float")
        return Money(self.amount * Decimal(factor), self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount, self.currency)

    def __lt__(self, other: Money) -> bool:
        self._same_currency(other)
        return self.amount < other.amount

    def __le__(self, other: Money) -> bool:
        self._same_currency(other)
        return self.amount <= other.amount

    def ratio_of(self, whole: Money) -> Decimal:
        """نسبة هذا المبلغ من مبلغ آخر. صفر إن كان المقسوم عليه صفرًا."""
        self._same_currency(whole)
        if whole.amount == 0:
            return Decimal(0)
        return self.amount / whole.amount

    # ── فحوص ────────────────────────────────────────────────────────
    @property
    def is_zero(self) -> bool:
        return self.amount == 0

    @property
    def is_positive(self) -> bool:
        return self.amount > 0

    # ── تمثيل ───────────────────────────────────────────────────────
    def as_wire(self) -> dict[str, str]:
        """التمثيل المرسل في JSON — نص لا رقم (`docs/api.md`)."""
        return {"amount": str(self.amount), "currency": self.currency}

    def for_display(self) -> Decimal:
        """مقرَّب لخانتين. للعرض فقط — لا يُعاد إدخاله في حساب."""
        return self.amount.quantize(DISPLAY_SCALE, ROUND_HALF_UP)

    def __str__(self) -> str:
        return f"{self.for_display()} {self.currency}"


def total(items: list[Money], currency: str = DEFAULT_CURRENCY) -> Money:
    """يجمع قائمة مبالغ. القائمة الفارغة تعطي صفرًا بالعملة المعطاة."""
    result = Money.zero(currency)
    for item in items:
        result = result + item
    return result
