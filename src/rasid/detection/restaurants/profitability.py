"""تقرير الربحية لقناة (الخطة §8.1): حقائق من الكشف، لا نتائج كشف.

كل بند `None` إن لم يُربط عموده: «غير متوفر في الكشف» يختلف عن «صفر». والكلفة
الكلية = المبيعات − ما وصل فعلًا، فهي صحيحة حتى لو غابت بعض البنود التفصيلية.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from rasid.core.money import Money
from rasid.detection.restaurants.dataset import (
    DEDUCTION_FIELDS,
    ChannelDataset,
    ChannelLine,
    LineField,
    LineStatus,
)


@dataclass(frozen=True, slots=True)
class ChannelProfitability:
    orders_completed: int
    orders_cancelled: int
    orders_unpaid: int
    gross_sales: Money
    net_received: Money
    total_cost: Money
    """المبيعات − صافي ما وصل، على الطلبات المصروفة فقط."""
    cost_ratio: Decimal | None
    commission: Money | None
    vat_on_commission: Money | None
    restaurant_funded_discounts: Money | None
    platform_funded_discounts: Money | None
    delivery_fees: Money | None
    compensations: Money | None
    ads_fees: Money | None
    other_fees: Money | None
    merchant_credits: Money | None = None
    """ما أضافه التطبيق للمطعم (تعويضات له وإكمال حد أدنى). يُنقص الكلفة."""
    orders_unknown_status: int = 0
    """طلبات بحالة لم نتعرّف عليها (Accepted، تم...): لا تُحسب مبيعات ولا تُفحص،
    فتُعلن بعددها بدل أن تختفي (تدقيق مستقل، M05)."""
    net_is_estimate: bool = False
    """لا عمود صافٍ مربوط: الصافي = المبيعات − الخصومات المذكورة، فهو حد أعلى
    لما وصل (بند لم يُربط عموده لا يُطرح)، والكلفة حد أدنى."""
    commission_includes_vat: bool = False
    """عمود الضريبة حينها ليس ضريبة العمولة: مكانه في «الباقي» لا مجموعة العمولة."""
    cost_base: Money | None = None
    """المبيعات التي حُسبت عليها الكلفة: بلا الطلبات التي لم تُصرف. الكلفة ونسبتها
    والمجموعات كلها على هذا الأساس، فلا يناقض رقمٌ رقمًا (فحص 2026-10-30)."""


def _counted(dataset: ChannelDataset) -> list[ChannelLine]:
    """أسطر تدخل الكلفة: أسطر الطلبات التي لها بيع، وسطر مكتمل بلا بيع (رسم
    إعلان شهري مثلًا)، ومال خرج على طلب ملغى.

    طلب ملغى أو بحالة لا نعرفها لا تدخل مبيعاته، فصافيه الموجب وعمولته لا يدخلان
    أيضًا: كان صافيه يُحسب مالًا وصل بلا مبيعات مقابله، فتخرج الكلفة بالسالب.
    """
    sold = {line.external_order_id for line in dataset.lines if line.is_sale}
    return [
        line
        for line in dataset.lines
        if line.external_order_id in sold
        or line.status is LineStatus.completed
        or (
            line.status is LineStatus.cancelled
            and line.net_payout is not None
            and line.net_payout.amount < 0
        )
    ]


def _estimated_from_deductions(dataset: ChannelDataset) -> ChannelProfitability:
    """كشف بلا صافٍ لكل طلب (ملف طلبات هنقرستيشن): الكلفة من بنوده المذكورة."""
    zero = Money.zero(dataset.currency)
    sales = [line for line in dataset.lines if line.is_sale]
    every = _counted(dataset)
    gross = sum((line.gross_amount for line in sales), zero)
    deductions = sum((line.known_deductions(include_vat=True) for line in every), zero)
    added = sum((line.merchant_credits for line in every if line.merchant_credits), zero)
    cost = deductions - added
    return ChannelProfitability(
        orders_completed=len({line.external_order_id for line in sales}),
        orders_cancelled=len(
            {line.external_order_id for line in dataset.lines if line.status == "cancelled"}
        ),
        orders_unpaid=0,
        gross_sales=gross,
        net_received=gross - cost,
        total_cost=cost,
        cost_ratio=cost.ratio_of(gross) if gross.is_positive else None,
        commission=_total(every, LineField.commission_amount, dataset),
        vat_on_commission=_total(every, LineField.vat_amount, dataset),
        restaurant_funded_discounts=_total(sales, LineField.discount_restaurant_funded, dataset),
        platform_funded_discounts=_total(sales, LineField.discount_platform_funded, dataset),
        delivery_fees=_total(every, LineField.delivery_fee, dataset),
        compensations=_total(every, LineField.compensation_amount, dataset),
        ads_fees=_total(every, LineField.ads_fee, dataset),
        other_fees=_total(every, LineField.other_fees, dataset),
        merchant_credits=_total(every, LineField.merchant_credits, dataset),
        net_is_estimate=True,
        orders_unknown_status=_unknown_status(dataset),
        commission_includes_vat=dataset.commission_includes_vat,
        cost_base=gross,
    )


def _unknown_status(dataset: ChannelDataset) -> int:
    return len({line.external_order_id for line in dataset.lines if line.status == "unknown"})


def _total(lines: list[ChannelLine], name: LineField, dataset: ChannelDataset) -> Money | None:
    if not dataset.has(name) and name not in dataset.listed_fields:
        return None
    total = Money.zero(dataset.currency)
    for line in lines:
        value = getattr(line, name)
        if value is not None:
            # سطر غير بيع أعاد مالًا للمطعم: بنوده عكسٌ لما خُصم لا خصم ثانٍ. كانت
            # العمولة المردودة تُجمع مرتين فتزيد على الكلفة نفسها.
            refund = not line.is_sale and line.net_payout is not None and line.net_payout.amount > 0
            total = total - value if refund and name in DEDUCTION_FIELDS else total + value
    return total


def channel_profitability(dataset: ChannelDataset) -> ChannelProfitability:
    if not dataset.has(LineField.net_payout):
        return _estimated_from_deductions(dataset)
    # رفوع بلا عمود صافٍ تُقدَّر أسطرها وحدها؛ صافي الرفوع الأخرى معلوم ولا
    # يُعاد تقديره (تدقيق مستقل، H03).
    sales = [line for line in dataset.lines if line.is_sale]
    known_sales = [line for line in sales if line.net_known]
    # المصروف: صافي سطر البيع نفسه. سطر تعديل على طلب لم يُصرف لا يجعله مصروفًا،
    # وإلا حُسبت مبيعاته كلها كلفة.
    paid_orders = {line.external_order_id for line in known_sales if line.net_payout is not None}
    known_orders = {line.external_order_id for line in known_sales}
    unpaid = known_orders - paid_orders
    paid_sales = [line for line in known_sales if line.external_order_id in paid_orders]
    # الكلفة والبنود على المجتمع نفسه: أسطر طلب لم يُصرف لا تدخل أيًّا منهما.
    counted = [line for line in _counted(dataset) if line.external_order_id not in unpaid]
    known = [line for line in counted if line.net_known]
    unknown = [line for line in counted if not line.net_known]

    zero = Money.zero(dataset.currency)
    gross = sum((line.gross_amount for line in sales), zero)
    paid_gross = sum((line.gross_amount for line in paid_sales), zero)
    # الصافي من كل الأسطر المعلومة (سطر التعديل السالب مال خرج فعلًا).
    net_known = sum((line.net_payout for line in known if line.net_payout is not None), zero)
    unknown_gross = sum((line.gross_amount for line in unknown if line.is_sale), zero)
    unknown_cost = sum(
        (
            line.known_deductions(include_vat=True) - (line.merchant_credits or zero)
            for line in unknown
        ),
        zero,
    )
    net = net_known + unknown_gross - unknown_cost
    cost = paid_gross - net_known + unknown_cost
    base = paid_gross + unknown_gross
    ratio = cost.ratio_of(base) if base.is_positive else None

    # البنود التفصيلية تشمل أسطر التعديل: العمولة المكررة كلفة دُفعت.
    every = counted
    discounted = [line for line in counted if line.is_sale]
    return ChannelProfitability(
        orders_completed=len({line.external_order_id for line in sales}),
        orders_cancelled=len(
            {line.external_order_id for line in dataset.lines if line.status == "cancelled"}
        ),
        orders_unpaid=len(unpaid),
        gross_sales=gross,
        net_received=net,
        total_cost=cost,
        cost_ratio=ratio,
        commission=_total(every, LineField.commission_amount, dataset),
        vat_on_commission=_total(every, LineField.vat_amount, dataset),
        restaurant_funded_discounts=_total(
            discounted, LineField.discount_restaurant_funded, dataset
        ),
        platform_funded_discounts=_total(discounted, LineField.discount_platform_funded, dataset),
        delivery_fees=_total(every, LineField.delivery_fee, dataset),
        compensations=_total(every, LineField.compensation_amount, dataset),
        ads_fees=_total(every, LineField.ads_fee, dataset),
        other_fees=_total(every, LineField.other_fees, dataset),
        merchant_credits=_total(every, LineField.merchant_credits, dataset),
        net_is_estimate=bool(unknown),
        orders_unknown_status=_unknown_status(dataset),
        commission_includes_vat=dataset.commission_includes_vat,
        cost_base=base,
    )


# ── أين ذهبت الكلفة، وكم يُرفع السعر ──────────────────────────────────


CENT = Decimal("0.01")


class CostGroup:
    """مفاتيح المجموعات بترتيب العرض. ما يشكو منه المطعم: العمولة ليست وحدها؛
    التسويق والعروض التي يموّلها قد تساويها (الخطة: ملخص الكلفة الشهري)."""

    commission = "commission"
    """العمولة وضريبتها."""
    marketing = "marketing"
    """الإعلانات والظهور المدفوع."""
    promotions = "promotions"
    """خصومات وعروض يموّلها المطعم."""
    other = "other"
    """التوصيل والتعويضات والرسوم الأخرى، ناقص ما أضافه التطبيق للمطعم."""


@dataclass(frozen=True, slots=True)
class CostShare:
    key: str
    amount: Money | None
    """`None`: لا عمود مربوط لأي بند في المجموعة، لا صفر."""
    ratio: Decimal | None
    """من المبيعات."""


def _sum_known(currency: str, *parts: Money | None) -> Money | None:
    known = [part for part in parts if part is not None]
    return sum(known, Money.zero(currency)) if known else None


def cost_breakdown(p: ChannelProfitability) -> tuple[CostShare, ...]:
    """الكلفة في أربع مجموعات، كل منها مبلغ ونسبة من المبيعات."""
    currency = p.gross_sales.currency
    base = p.cost_base or p.gross_sales
    added = None if p.merchant_credits is None else -p.merchant_credits
    groups = (
        (
            CostGroup.commission,
            _sum_known(
                currency, p.commission, None if p.commission_includes_vat else p.vat_on_commission
            ),
        ),
        (CostGroup.marketing, p.ads_fees),
        (CostGroup.promotions, p.restaurant_funded_discounts),
        (
            CostGroup.other,
            _sum_known(
                currency,
                p.delivery_fees,
                p.compensations,
                p.other_fees,
                added,
                p.vat_on_commission if p.commission_includes_vat else None,
            ),
        ),
    )
    return tuple(
        CostShare(
            key=key,
            amount=amount,
            ratio=(amount.ratio_of(base) if amount is not None and base.is_positive else None),
        )
        for key, amount in groups
    )


def unexplained_cost(p: ChannelProfitability) -> Money | None:
    """ما خرج من المبيعات ولا يفسّره بند في الكشف، حين يُعرف الصافي.

    الكلفة والبنود على المجتمع نفسه، فالفرق بينهما معنًى. وفرق سالب (البنود أكثر
    من الكلفة، كضريبة مذكورة مرتين) لا يُعرض فرقًا. والمقدّر لا فرق فيه.
    """
    if p.net_is_estimate:
        return None
    listed = _sum_known(
        p.gross_sales.currency, *(share.amount for share in cost_breakdown(p))
    ) or Money.zero(p.gross_sales.currency)
    gap = p.total_cost - listed
    return gap if gap.amount >= CENT else None


def advised_markup(p: ChannelProfitability) -> Decimal | None:
    """الزيادة التي ننصح بها. كشف بلا صافٍ كلفته ناقصة، ونصيحة منها تُخسر المطعم."""
    if p.net_is_estimate:
        return None
    markup = price_markup(p.cost_ratio)
    # لا كلفة، أو ما أضافه التطبيق فاق خصوماته: لا شيء يُرفع، و«+0.00%» نصيحة فارغة.
    return markup if markup else None


def price_markup(cost_ratio: Decimal | None) -> Decimal | None:
    """كم يُرفع سعر الطبق في التطبيق ليصل للمطعم منه ما يصله في المحل.

    إن أخذ التطبيق نسبة ر من السعر، فالسعر الذي يُبقي المبلغ نفسه هو السعر ÷
    (1 − ر)، والزيادة ر ÷ (1 − ر): كلفة 30% تحتاج زيادة 42.86% لا 30%. يفترض أن
    الكلفة تتبع السعر (العمولة والعروض نسب)؛ الرسوم الثابتة تجعلها أقل قليلًا.
    `None` حين لا نسبة، أو كلفة سالبة لا تقول شيئًا عن السعر، أو تأخذ الكلفة كل
    المبيعات فلا سعر يكفي.
    """
    if cost_ratio is None or cost_ratio >= 1 or cost_ratio < 0:
        return None
    return cost_ratio / (1 - cost_ratio)
