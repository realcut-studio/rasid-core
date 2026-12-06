"""قوانين لا تُكسر، على آلاف المتاجر العشوائية (2026-10-02).

حملات التدقيق تجد ما يخطر على بال الفاحص. هذه الاختبارات تولّد متاجر عشوائية
بكوبونات وحدود وتواريخ وطلبات ملغاة ومدفوعات جزئية متشابكة، وتتحقق أن قوانين
المصداقية لا تُكسر في أيٍّ منها:

1. **لا ريال في خسارتين مؤكدتين.** استخدامٌ واحد لكوبون واحد لا يظهر مالًا في
   نتيجتين من فئة `actual_loss`.
2. **مجموع الأدلة يساوي المبلغ** في كل نتيجة تحمل أدلة مالية.
3. **لا خسارة مؤكدة على طلب ملغى أو مستردّ أو غير مدفوع.**
4. **خسارة الكوبون المؤكدة لا تتجاوز ما خُصم به فعلًا.**
5. **ترتيب الإدخال لا يغيّر شيئًا**: خلط الطلبات والاستخدامات والمعاملات يعطي
   النتائج نفسها بايتًا ببايت.
6. **الخسارة المؤكدة بثقة كاملة، والتقديرية نطاقٌ يحوي مبلغها.**

البذور ثابتة، فأي فشل يُعاد إنتاجه حرفيًا برقم بذرته. وعددها افتراضيًا
`DEFAULT_SEEDS`، ويُرفع محليًّا بـ`RASID_INVARIANT_SEEDS=20000`.
"""

from __future__ import annotations

import os
import random
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rasid.core.money import Money
from rasid.detection import (
    CouponRedemptionView,
    CouponView,
    Dataset,
    DetectionEngine,
    OrderView,
    ProductView,
    TransactionView,
    VariantView,
)
from rasid.detection.dataset import OrderDiscountView
from rasid.detection.finding import Finding
from rasid.detection.rules import DEFAULT_RULES
from rasid.detection.rules.coupons import _after_expiry, _before_start, _counts_toward_limit
from rasid.domain.enums import (
    Capability,
    DiscountAttribution,
    DiscountSource,
    FindingCategory,
    OrderState,
    PaymentState,
    TransactionStatus,
)

AS_OF = datetime(2026, 8, 13, 9, 0, 0, tzinfo=UTC)
ALL_CAPABILITIES = frozenset(str(item) for item in Capability)
DEFAULT_SEEDS = 400
SEEDS = int(os.environ.get("RASID_INVARIANT_SEEDS", DEFAULT_SEEDS))

ORDER_STATES = (
    OrderState.open,
    OrderState.open,
    OrderState.fulfilled,
    OrderState.cancelled,
    OrderState.refunded,
    OrderState.unknown,
)
PAYMENT_STATES = (
    PaymentState.paid,
    PaymentState.paid,
    PaymentState.paid,
    PaymentState.failed,
    PaymentState.pending,
    PaymentState.refunded,
    PaymentState.cod_pending,
    PaymentState.unknown,
)
UNPAID = {PaymentState.failed, PaymentState.pending, PaymentState.refunded}
NOT_PAID = UNPAID | {PaymentState.partially_refunded}
COUPON_TERMS_RULES = {"coupon.expired_use", "coupon.early_use", "coupon.limit_breach"}
RELEASED = {OrderState.cancelled, OrderState.refunded}


def _money(value: int | Decimal) -> Money:
    return Money(Decimal(value), "SAR")


def _moment(rng: random.Random, *, days_back: int = 60) -> datetime:
    """لحظة عشوائية، وأحيانًا منتصف الليل بتوقيت الرياض بالضبط (حافّة الانتهاء)."""
    if rng.random() < 0.2:
        day = AS_OF.date() - timedelta(days=rng.randint(0, days_back))
        return datetime(day.year, day.month, day.day, 21, 0, tzinfo=UTC) - timedelta(days=1)
    return AS_OF - timedelta(minutes=rng.randint(1, days_back * 24 * 60))


def _maybe(rng: random.Random, probability: float, value: object) -> object:
    return value if rng.random() < probability else None


def _store(seed: int) -> Dataset:
    rng = random.Random(seed)  # noqa: S311 — بذرة اختبار لا تشفير
    # **متجرٌ بكوبون مزدحم** في نصف الحالات: كوبون واحد، عملاء قليلون يتكرّرون،
    # وحدود صغيرة، وأغلب الطلبات مدفوعة ومسوّاة. هنا تتشابك القواعد فعلًا،
    # والمتجر العشوائي العام نادرًا ما يصل إلى هذه التركيبة.
    busy = rng.random() < 0.5
    customers = [f"c{index}" for index in range(rng.randint(1, 2 if busy else 4))]
    codes = ["BUSY"] if busy else [f"CODE{index}" for index in range(rng.randint(1, 3))]

    coupons = []
    for code in codes:
        starts_at = _maybe(rng, 0.35, _moment(rng))
        expires_at = _maybe(rng, 0.5, _moment(rng))
        coupons.append(
            CouponView(
                code=code,
                discount_value=_money(rng.choice((10, 15, 25))),
                usage_limit=rng.choice((1, 2, 3) if busy else (None, None, 0, 1, 2, 3, 5)),
                usage_limit_per_customer=rng.choice(
                    (None, 1, 1, 2) if busy else (None, None, None, 0, 1, 2)
                ),
                starts_at=starts_at,  # type: ignore[arg-type]
                expires_at=expires_at,  # type: ignore[arg-type]
                status=rng.choice(("", "active", "active", "inactive")),
            )
        )

    orders: list[OrderView] = []
    redemptions: list[CouponRedemptionView] = []
    transactions: list[TransactionView] = []
    for index in range(rng.randint(4, 12) if busy else rng.randint(3, 28)):
        external_id = f"O{index}"
        placed_at = _moment(rng)
        total = Decimal(rng.randint(50, 900))
        customer = rng.choice([*customers, None]) if rng.random() < 0.9 else None
        payment_state = (
            PaymentState.paid if busy and rng.random() < 0.85 else rng.choice(PAYMENT_STATES)
        )
        order_state = OrderState.open if busy and rng.random() < 0.85 else rng.choice(ORDER_STATES)
        discounts: tuple[OrderDiscountView, ...] = ()
        used_code = rng.choice(codes) if busy or rng.random() < 0.7 else None
        amount = Decimal(rng.randint(5, 60))
        exact = busy or rng.random() < 0.85
        if used_code is not None:
            discounts = (
                OrderDiscountView(
                    source=DiscountSource.coupon,
                    attribution=(
                        DiscountAttribution.exact if exact else DiscountAttribution.inferred
                    ),
                    code=used_code if exact else None,
                    amount=_money(amount),
                ),
            )
            redemptions.append(
                CouponRedemptionView(
                    coupon_code=used_code,
                    order_external_id=external_id,
                    redeemed_at=placed_at,
                    discount_amount=_money(amount),
                    attribution=(
                        DiscountAttribution.exact if exact else DiscountAttribution.inferred
                    ),
                    customer_ref=customer,
                )
            )
        orders.append(
            OrderView(
                external_id=external_id,
                placed_at=placed_at,
                order_state=order_state,
                payment_state=payment_state,
                customer_ref=customer,
                grand_total=_money(total),
                discount_total=_money(amount if used_code else 0),
                has_amounts=busy or rng.random() < 0.92,
                discounts=discounts,
            )
        )
        # الدفع: كامل أو جزئي أو مستردّ، أو لا دليل إطلاقًا.
        evidence = rng.random()
        paid_at = placed_at + timedelta(minutes=rng.randint(0, 600))
        if evidence < (0.95 if busy else 0.65):
            transactions.append(
                TransactionView(
                    external_id=f"T{index}",
                    occurred_at=min(paid_at, AS_OF),
                    status=TransactionStatus.paid,
                    amount=_money(total if busy or rng.random() < 0.9 else total / 2),
                    order_external_id=external_id,
                )
            )
            if rng.random() < 0.1:
                transactions.append(
                    TransactionView(
                        external_id=f"R{index}",
                        occurred_at=min(paid_at + timedelta(hours=1), AS_OF),
                        status=TransactionStatus.refunded,
                        amount=_money(total),
                        order_external_id=external_id,
                    )
                )

    products = tuple(
        ProductView(
            external_id=f"P{index}",
            price=_money(rng.choice((0, 20, 80))),
            unlimited_quantity=rng.random() < 0.1,
            quantity=rng.choice((None, -3, -1, 0, 4)),
            status=rng.choice(("sale", "sale", "hidden", "deleted")),
            variants=tuple(
                VariantView(
                    external_id=f"P{index}-V{number}",
                    price=_money(rng.choice((0, 30))),
                    quantity=rng.choice((None, -2, 0, 5)),
                )
                for number in range(rng.choice((0, 0, 2)))
            ),
        )
        for index in range(rng.randint(0, 5))
    )
    base = Dataset(
        as_of=AS_OF,
        products=products,
        window_from=AS_OF - timedelta(days=rng.choice((30, 45, 90))),
        capabilities=ALL_CAPABILITIES,
        orders=tuple(orders),
        coupons=tuple(coupons),
        redemptions=tuple(redemptions),
        transactions=tuple(transactions),
        transactions_complete_through=AS_OF,
        # كما يفعل المُحمِّل: حالة طلب كل استخدام تُقرأ ولو خرج الطلب من النافذة.
        redemption_order_states={
            order.external_id: (order.order_state, order.payment_state) for order in orders
        },
        # وكما يفعل كذلك: الردّ الكامل من كل سجلّ المعاملات، بلا نافذة.
        refunded_orders=frozenset(
            row.order_external_id
            for row in transactions
            if row.status == TransactionStatus.refunded and row.order_external_id
        ),
    )
    # عدّاد المنصة: غالبًا يطابق ما يُحسب على الحدّ (فيُحكم)، وأحيانًا لا (فيُعلن نقصًا).
    counted: dict[str, int] = defaultdict(int)
    for row in redemptions:
        if _counts_toward_limit(base, row):
            counted[row.coupon_code] += 1
    # وأحيانًا لا يرسل عدّادًا أصلًا (A-16)، ونكون قرأنا كل الطلبات أو لا (DA-33).
    silent_counter = rng.random() < 0.3
    coupons = [
        replace(
            coupon,
            reported_usage_count=(
                None
                if silent_counter
                else counted[coupon.code]
                if busy or rng.random() < 0.75
                else counted[coupon.code] + 1
            ),
            observed_usage_count=sum(1 for row in redemptions if row.coupon_code == coupon.code),
        )
        for coupon in coupons
    ]
    complete_read = (
        rng.choice((None, AS_OF, AS_OF - timedelta(days=rng.randint(1, 20))))
        if silent_counter
        else None
    )
    return replace(base, coupons=tuple(coupons), orders_complete_through=complete_read)


def _usable(limit: int | None) -> int | None:
    return limit if limit is not None and limit > 0 else None


def _illegitimate_floor(dataset: Dataset, coupon: CouponView) -> int:
    """أقل عدد من استخدامات الكوبون يجب أن يكون غير مشروع بشروطه.

    = كل ما يُحسب على الحد ناقص أكبر مجموعة مشروعة ممكنة: داخل التاريخ، ولا تتجاوز
    حد كل عميل (العميل المجهول بلا قيد عليه)، ولا الحد العام.
    """
    sequence = [
        row for row in dataset.redemptions_of(coupon.code) if _counts_toward_limit(dataset, row)
    ]
    dated = [
        row for row in sequence if not _after_expiry(coupon, row) and not _before_start(coupon, row)
    ]
    per_customer = _usable(coupon.usage_limit_per_customer)
    if per_customer is None:
        legitimate = len(dated)
    else:
        by_customer: dict[str, int] = defaultdict(int)
        unknown = 0
        for row in dated:
            if row.customer_ref is None:
                unknown += 1
            else:
                by_customer[row.customer_ref] += 1
        legitimate = unknown + sum(min(per_customer, count) for count in by_customer.values())
    overall = _usable(coupon.usage_limit)
    if overall is not None:
        legitimate = min(legitimate, overall)
    return len(sequence) - legitimate


def _actual(findings: tuple[Finding, ...]) -> Decimal:
    return sum(
        (row.amount.amount for row in findings if row.category == FindingCategory.actual_loss),
        Decimal(0),
    )


def _coupon_estimate(findings: tuple[Finding, ...]) -> Decimal:
    return sum(
        (
            row.amount.amount
            for row in findings
            if row.category == FindingCategory.estimated_loss
            and row.rule_code in COUPON_TERMS_RULES
        ),
        Decimal(0),
    )


def _run(dataset: Dataset) -> tuple[Finding, ...]:
    return DetectionEngine(list(DEFAULT_RULES)).run(dataset).findings


def _signature(findings: tuple[Finding, ...]) -> list[tuple[object, ...]]:
    return sorted(
        (
            finding.fingerprint,
            finding.category,
            finding.amount.amount,
            finding.confidence_score,
            tuple(sorted((row.ref_external_id or "", str(row.amount)) for row in finding.evidence)),
        )
        for finding in findings
    )


def _shuffled(dataset: Dataset, seed: int) -> Dataset:
    rng = random.Random(seed * 7919 + 1)  # noqa: S311 — بذرة اختبار لا تشفير
    parts = {}
    for name in ("orders", "coupons", "redemptions", "transactions"):
        rows = list(getattr(dataset, name))
        rng.shuffle(rows)
        parts[name] = tuple(rows)
    return replace(dataset, **parts)  # type: ignore[arg-type]


@pytest.mark.parametrize("chunk", range(4))
def test_no_credibility_law_breaks_on_random_stores(chunk: int) -> None:  # noqa: PLR0912, PLR0915
    failures: list[str] = []
    for seed in range(chunk, SEEDS, 4):
        dataset = _store(seed)
        findings = _run(dataset)
        orders = {order.external_id: order for order in dataset.orders}
        products = {product.external_id: product for product in dataset.products}
        discounted: dict[str, Decimal] = defaultdict(Decimal)
        for redemption in dataset.redemptions:
            discounted[redemption.coupon_code] += redemption.discount_amount.amount

        claimed: dict[tuple[str, str], str] = {}
        claimed_by_coupon: dict[str, Decimal] = defaultdict(Decimal)
        claimed_uses: dict[str, int] = defaultdict(int)
        for finding in findings:
            priced = [row for row in finding.evidence if row.amount is not None]
            # ٢ — مجموع الأدلة يساوي المبلغ.
            if priced and not finding.amount_is_per_day:
                total = sum((row.amount.amount for row in priced if row.amount), Decimal(0))
                if total != finding.amount.amount:
                    failures.append(f"seed {seed}: {finding.rule_code} evidence {total} != amount")
            if finding.category == FindingCategory.actual_loss:
                # ٦ — المؤكدة بثقة كاملة.
                if finding.confidence_score != Decimal("1.000"):
                    failures.append(f"seed {seed}: {finding.rule_code} actual_loss below 1.000")
                coupon_code = str(finding.params.get("coupon", ""))
                for row in priced:
                    ref = row.ref_external_id or ""
                    key = (coupon_code.casefold(), ref)
                    # ١ — لا ريال في خسارتين مؤكدتين.
                    if key in claimed:
                        failures.append(
                            f"seed {seed}: {ref} claimed by {claimed[key]} and {finding.rule_code}"
                        )
                    claimed[key] = finding.rule_code
                    claimed_uses[coupon_code.casefold()] += 1
                    claimed_by_coupon[coupon_code.casefold()] += (
                        row.amount.amount if row.amount else 0
                    )
                    # ٣ — لا خسارة مؤكدة على طلب ملغى أو غير مدفوع.
                    order = orders.get(ref)
                    if order is not None and (
                        order.order_state in RELEASED or order.payment_state in UNPAID
                    ):
                        failures.append(
                            f"seed {seed}: {finding.rule_code} claims {ref} "
                            f"({order.order_state}/{order.payment_state})"
                        )
            # ١١ — المخالفة بلا دفعٍ مثبت (DA-34): تقديرٌ لا يتكرّر مع غيره ولا يقع على
            # طلبٍ ملغى أو مردود أو معروفٍ أنه لم يُدفع.
            if (
                finding.category == FindingCategory.estimated_loss
                and finding.rule_code in COUPON_TERMS_RULES
            ):
                coupon_code = str(finding.params.get("coupon", ""))
                for row in priced:
                    ref = row.ref_external_id or ""
                    key = (coupon_code.casefold(), ref)
                    if key in claimed:
                        failures.append(
                            f"seed {seed}: {ref} in {claimed[key]} "
                            f"and estimated {finding.rule_code}"
                        )
                    claimed[key] = f"{finding.rule_code} (estimated)"
                    claimed_by_coupon[coupon_code.casefold()] += (
                        row.amount.amount if row.amount else 0
                    )
                    order = orders.get(ref)
                    if order is not None and (
                        order.order_state in RELEASED or order.payment_state in NOT_PAID
                    ):
                        failures.append(
                            f"seed {seed}: estimated {finding.rule_code} on {ref} "
                            f"({order.order_state}/{order.payment_state})"
                        )
            # ٨ — الإيراد المتعثّر من طلبات تعثّر دفعها وحدها.
            if finding.rule_code == "payment.failed_orders":
                for row in priced:
                    order = orders.get(row.ref_external_id or "")
                    if order is None or not order.payment_failed:
                        failures.append(f"seed {seed}: failed_orders counts {row.ref_external_id}")
            # ٩ — لا مخزون سالب لمنتج محذوف أو غير محدود.
            if finding.rule_code == "stock.negative":
                for row in finding.evidence:
                    product = products.get((row.ref_external_id or "").split(":")[0])
                    if product is not None and (product.is_deleted or product.unlimited_quantity):
                        failures.append(f"seed {seed}: stock.negative counts {row.ref_external_id}")
            if finding.category == FindingCategory.estimated_loss:
                low, high = finding.amount_low, finding.amount_high
                if (
                    low is None
                    or high is None
                    or not (low.amount <= finding.amount.amount <= high.amount)
                ):
                    failures.append(f"seed {seed}: {finding.rule_code} estimate outside its range")
        # ٧ — عدد الاستخدامات المحتسبة خسارةً لا يتجاوز ما **يجب** أن يكون غير مشروع:
        # كل الاستخدامات ناقص أكبر مجموعة كان يمكن منحها بشروط الكوبون (التاريخ، والحد
        # العام، وحد كل عميل). هذا ما كان سيمسك احتساب تجاوزٍ واحد مرتين (DA-26).
        for coupon in dataset.coupons:
            bound = _illegitimate_floor(dataset, coupon)
            uses = claimed_uses[coupon.code.casefold()]
            if uses > bound:
                failures.append(
                    f"seed {seed}: coupon {coupon.code} claims {uses} uses, "
                    f"at most {bound} can be illegitimate"
                )
        # ٤ — خسارة الكوبون المؤكدة لا تتجاوز ما خُصم به فعلًا.
        for code, total in claimed_by_coupon.items():
            spent = sum(
                (amount for name, amount in discounted.items() if name.casefold() == code),
                Decimal(0),
            )
            if total > spent:
                failures.append(f"seed {seed}: coupon {code} claims {total} > discounted {spent}")
        # ١٠ — تقسيم النافذة إلى نصفين متجاورين لا يغيّر الخسارة المؤكدة: كل مطالبة
        # واقعةٌ مؤرَّخة في نافذتها، وموقعها من الحدّ لا يتبع حدود النافذة. هذا ما كان
        # سيمسك الفترة السابقة في التقرير وتزحزح الحدّ مع النافذة (الفحص النهائي).
        if dataset.window_from is not None:
            middle = dataset.window_from + (AS_OF - dataset.window_from) / 2
            halves = (
                replace(dataset, window_to=middle - timedelta(microseconds=1)),
                replace(dataset, window_from=middle),
            )
            whole = _actual(findings) + _coupon_estimate(findings)
            split = sum(
                (_actual(run) + _coupon_estimate(run) for run in map(_run, halves)), Decimal(0)
            )
            if split != whole:
                failures.append(f"seed {seed}: halves claim {split}, the whole window {whole}")
        # ٥ — ترتيب الإدخال لا يغيّر شيئًا.
        if _signature(findings) != _signature(_run(_shuffled(dataset, seed))):
            failures.append(f"seed {seed}: input order changes the findings")

    assert not failures, "\n".join(failures[:20])
