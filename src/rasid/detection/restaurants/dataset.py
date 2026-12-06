"""مدخلات قواعد المطاعم: كشف مستحقات قناة واحدة بعد تطبيعه.

هذا عقد بين طبقة الاستيراد (Codex، المهمة X6) والقواعد. الاستيراد يحوّل صفوف
الكشف إلى `ChannelLine` ويملأ `ChannelDataset`، والقواعد تقرأ هنا فقط: بلا
قاعدة بيانات، بلا شبكة، بلا ساعة. `as_of` يأتي من الخارج.

**الحقل الغائب `None` لا صفر.** عمود لم يربطه المطعم يعني «لا نعرف»، والقاعدة
التي تحتاجه تتخطى وتعلن السبب. صفرٌ مكانه كان سيقول «لا عمولة» وهو كذب.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from rasid.core.money import DEFAULT_CURRENCY, Money
from rasid.core.time import RIYADH

VAT_RATE = Decimal("0.15")


class LineField(StrEnum):
    """الحقول المعيارية. أسماؤها هي أسماء أعمدة `statement_lines` (الخطة §7)."""

    external_order_id = "external_order_id"
    ordered_at = "ordered_at"
    status = "status"
    gross_amount = "gross_amount"
    discount_restaurant_funded = "discount_restaurant_funded"
    discount_platform_funded = "discount_platform_funded"
    commission_amount = "commission_amount"
    delivery_fee = "delivery_fee"
    compensation_amount = "compensation_amount"
    compensation_reason = "compensation_reason"
    ads_fee = "ads_fee"
    other_fees = "other_fees"
    vat_amount = "vat_amount"
    merchant_credits = "merchant_credits"
    net_payout = "net_payout"
    paid_out_at = "paid_out_at"


REQUIRED_FIELDS = frozenset(
    {
        LineField.external_order_id,
        LineField.ordered_at,
        LineField.gross_amount,
        LineField.net_payout,
    }
)
"""بدونها لا يُقبل الكشف أصلًا (الخطة §7)."""

DEDUCTION_FIELDS = (
    LineField.discount_restaurant_funded,
    LineField.commission_amount,
    LineField.delivery_fee,
    LineField.compensation_amount,
    LineField.ads_fee,
    LineField.other_fees,
    LineField.vat_amount,
)
"""ما يُقتطع من المبيعات قبل الصافي. خصم المنصة **ليس منها**: مالها لا مال المطعم."""


class LineStatus(StrEnum):
    completed = "completed"
    cancelled = "cancelled"
    unknown = "unknown"


@dataclass(frozen=True, slots=True)
class ChannelLine:
    """سطر واحد من الكشف. قد يتكرر رقم الطلب (سطر تعديل)."""

    external_order_id: str
    ordered_at: datetime
    status: LineStatus
    gross_amount: Money
    net_payout: Money | None
    discount_restaurant_funded: Money | None = None
    discount_platform_funded: Money | None = None
    commission_amount: Money | None = None
    delivery_fee: Money | None = None
    compensation_amount: Money | None = None
    compensation_reason: str | None = None
    ads_fee: Money | None = None
    other_fees: Money | None = None
    vat_amount: Money | None = None
    merchant_credits: Money | None = None
    """ما يضيفه التطبيق لحساب المطعم في السطر: تعويض له، أو إكمال للحد الأدنى،
    أو زيادة تعديل. كيتا تكتب «Total Compensation to Merchant» موجبًا."""
    paid_out_at: datetime | None = None
    net_known: bool = True
    """رفع هذا السطر ربط عمود الصافي. `False`: صافيه غير معروف لا صفر ولا «لم
    يُصرف»، فيُقدَّر من خصوماته ولا يمحو صافي أسطر رفوع أخرى معلومة."""

    @property
    def is_sale(self) -> bool:
        """طلب مكتمل له مبيعات. سطر التعديل (مبيعاته صفر) ليس بيعًا."""
        return self.status is LineStatus.completed and self.gross_amount.is_positive

    def known_deductions(self, *, include_vat: bool) -> Money:
        """مجموع الخصومات المذكورة في السطر. الغائب لا يُجمع."""
        total = Money.zero(self.gross_amount.currency)
        for name in DEDUCTION_FIELDS:
            if name is LineField.vat_amount and not include_vat:
                continue
            value = getattr(self, name)
            if value is not None:
                total = total + value
        return total

    def expected_net(self, *, include_vat: bool) -> Money:
        """المبيعات − الخصومات المذكورة + ما أضافه التطبيق للمطعم."""
        added = self.merchant_credits or Money.zero(self.gross_amount.currency)
        return self.gross_amount - self.known_deductions(include_vat=include_vat) + added


@dataclass(frozen=True, slots=True)
class ChannelContract:
    """شروط العقد كما أدخلها المطعم، بفترة صلاحية."""

    commission_rate: Decimal
    payout_cycle_days: int
    valid_from: date
    valid_to: date | None = None

    def covers(self, moment: datetime) -> bool:
        # يوم الطلب بتوقيت الرياض: طلب 01:30 فجرًا هو 22:30 من اليوم السابق بـUTC،
        # وكان يُنسب لعقد الأمس أو لا يغطيه عقد فيُتخطى.
        day = (moment.astimezone(RIYADH) if moment.tzinfo else moment).date()
        return self.valid_from <= day and (self.valid_to is None or day <= self.valid_to)


@dataclass(frozen=True, slots=True)
class ChannelDataset:
    """كشف قناة واحدة جاهز للقواعد.

    `mapped_fields` ما ربطه المطعم فعلًا من أعمدة، لا ما صادف وجوده في سطر:
    القاعدة تحكم بالربط، فعمود مربوط فارغ في سطر ما يختلف عن عمود غير موجود.
    """

    channel_ref: str
    lines: Sequence[ChannelLine]
    mapped_fields: frozenset[LineField]
    as_of: datetime
    contracts: Sequence[ChannelContract] = ()
    listed_fields: frozenset[LineField] = frozenset()
    """ما رُبط في رفع واحد على الأقل. `mapped_fields` تقاطع الرفوع للقواعد؛ وهذا لعرض
    البنود: بند ذكره رفعٌ دون آخر مال معروف، لا «بلا بند في الكشف»."""
    commission_includes_vat: bool = False
    """جاهز (مثلًا) يدمج ضريبة العمولة في عمودها."""
    deductions_declared_complete: bool = False
    """المطعم أكّد في شاشة الربط أن الكشف يذكر كل ما يُقتطع. بدونه فرق الصافي تقدير."""
    loss_ratio_threshold: Decimal = Decimal("0.50")
    """صافٍ أقل من هذه النسبة من المبيعات يُعدّ طلبًا خاسرًا. يضبطه المطعم."""
    currency: str = DEFAULT_CURRENCY
    options: Mapping[str, str] = field(default_factory=dict)

    def has(self, *names: LineField) -> bool:
        return all(name in self.mapped_fields for name in names)

    def missing(self, *names: LineField) -> list[str]:
        return sorted(str(name) for name in names if name not in self.mapped_fields)

    def contract_on(self, moment: datetime) -> ChannelContract | None:
        """العقد الساري في لحظة الطلب. عقدان متداخلان ⇒ لا حكم (يعلن المستدعي)."""
        matches = [c for c in self.contracts if c.covers(moment)]
        return matches[0] if len(matches) == 1 else None

    def lines_by_order(self) -> dict[str, list[ChannelLine]]:
        grouped: dict[str, list[ChannelLine]] = {}
        for line in self.lines:
            grouped.setdefault(line.external_order_id, []).append(line)
        return grouped
