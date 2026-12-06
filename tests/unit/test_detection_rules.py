"""قواعد الكشف — **شرط خروج PHASE H: اختبارات وحدة بحالات حدّية لكل قاعدة**.

بلا قاعدة بيانات وبلا شبكة وبلا ساعة: المحرك نقيّ، فيُبنى `Dataset` في سطرين
ويُقارَن الناتج. وهذا النقاء هو ما يجعل إعادة إنتاج رقم عمره شهور ممكنة.

**وأهم صنف في كل مجموعة هو `…Insufficiency`.** لكل رقم حسّاس اختبارٌ يثبت أنه
**لا يُصدر** حين ينقص مدخل أو دليل. غياب الدليل ليس صفر خسارة، والاختبار الذي
يفحص «هل حسبنا؟» ولا يفحص «هل امتنعنا حين وجب؟» يترك أخطر نصف بلا حراسة.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import cast

import pytest

from rasid.core.money import Money
from rasid.detection import (
    CouponRedemptionView,
    CouponView,
    Dataset,
    OrderDiscountView,
    OrderView,
    ProductView,
    RuleSettings,
    TransactionView,
    VariantView,
)
from rasid.detection.engine import DetectionEngine
from rasid.detection.finding import Finding as DetectionFinding
from rasid.detection.finding import RuleOutcome
from rasid.detection.rule import (
    REASON_AMOUNTS_MISSING,
    REASON_ATTRIBUTION_INFERRED,
    REASON_COUPON_ACCEPTED_AFTER_EXPIRY,
    REASON_COUPON_USAGE_LIMIT_UNUSABLE,
    REASON_CURRENCY_MIXED,
    REASON_CUSTOMER_REFERENCE_MISSING,
    REASON_NO_DATA,
    REASON_ORDER_LINES_UNAVAILABLE,
    REASON_PAYMENT_SETTLEMENT_UNVERIFIED,
    REASON_USAGE_HISTORY_INCOMPLETE,
    REASON_USAGE_ORDER_AMBIGUOUS,
    LeakRule,
)
from rasid.detection.rules import (
    CouponLimitBreachRule,
    EarlyCouponUseRule,
    ExpiredCouponUseRule,
    FailedPaymentRule,
    InferredDiscountCostRule,
    NegativeStockRule,
    OpenCouponRule,
    OutOfStockLossRule,
)
from rasid.detection.rules.payments import RECOVERY_WINDOW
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
EXPIRY = datetime(2026, 8, 1, 0, 0, 0, tzinfo=UTC)

ALL_CAPABILITIES = frozenset(str(item) for item in Capability)


def _order(
    external_id: str,
    *,
    has_amounts: bool = True,
    grand_total: str = "100",
    payment_state: str = PaymentState.unknown,
    order_state: str = OrderState.unknown,
    discounts: tuple[OrderDiscountView, ...] = (),
    placed_at: datetime | None = None,
    customer_ref: str | None = None,
) -> OrderView:
    return OrderView(
        external_id=external_id,
        placed_at=placed_at or AS_OF - timedelta(days=1),
        payment_state=payment_state,
        order_state=order_state,
        raw_status="payment_failed" if payment_state == PaymentState.failed else "",
        customer_ref=customer_ref,
        grand_total=Money(Decimal(grand_total), "SAR"),
        has_amounts=has_amounts,
        discounts=discounts,
    )


def _redemption(
    order_id: str,
    *,
    code: str = "WELCOME15",
    at: datetime,
    amount: str = "65",
    exact: bool = True,
    customer_ref: str | None = None,
) -> CouponRedemptionView:
    return CouponRedemptionView(
        coupon_code=code,
        order_external_id=order_id,
        redeemed_at=at,
        discount_amount=Money(Decimal(amount), "SAR"),
        attribution=DiscountAttribution.exact if exact else DiscountAttribution.inferred,
        customer_ref=customer_ref,
    )


def _paid_transaction(order: OrderView, *, at: datetime | None = None) -> TransactionView:
    return TransactionView(
        external_id=f"PAID-{order.external_id}",
        occurred_at=at or AS_OF,
        status=TransactionStatus.paid,
        amount=order.grand_total,
        order_external_id=order.external_id,
    )


def _dataset(**kwargs: object) -> Dataset:
    base: dict[str, object] = {"as_of": AS_OF, "capabilities": ALL_CAPABILITIES}
    base.update(kwargs)
    # بيانات قواعد الكوبون الافتراضية تمثّل طلبات محصّلة. الاختبارات التي
    # تقيس نقص/فشل التسوية تمرّر ``transactions`` صراحةً، حتى لا تنال
    # خسارة مؤكدة بلا دليل دفع موجب.
    if "redemptions" in kwargs and "transactions" not in kwargs:
        raw_orders = cast("tuple[object, ...]", kwargs.get("orders", ()))
        orders = {row.external_id: row for row in raw_orders if isinstance(row, OrderView)}
        seen: set[str] = set()
        paid: list[TransactionView] = []
        raw_redemptions = cast("tuple[object, ...]", kwargs.get("redemptions", ()))
        for redemption in raw_redemptions:
            if not isinstance(redemption, CouponRedemptionView):
                continue
            order = orders.get(redemption.order_external_id)
            if order is None or order.external_id in seen:
                continue
            seen.add(order.external_id)
            paid.append(
                TransactionView(
                    external_id=f"PAID-{order.external_id}",
                    occurred_at=max(order.placed_at, redemption.redeemed_at),
                    status=TransactionStatus.paid,
                    amount=order.grand_total,
                    order_external_id=order.external_id,
                )
            )
        base["transactions"] = tuple(paid)
    transactions = cast("tuple[object, ...]", base.get("transactions", ()))
    if "transactions_complete_through" not in kwargs and transactions:
        as_of = cast("datetime", base["as_of"])
        window_to = cast("datetime | None", base.get("window_to"))
        base["transactions_complete_through"] = min(as_of, window_to or as_of)
    return Dataset(**base)  # type: ignore[arg-type]


# ══ قاعدة: استخدام كوبون بعد انتهائه ═══════════════════════════════


class TestExpiredCouponUse:
    """`audit.md` A-2 — الخسارة المؤكدة تحتاج نسبة دقيقة وأدلة صفّية."""

    def _data(self, *, exact: bool = True, has_amounts: bool = True) -> Dataset:
        return _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1", has_amounts=has_amounts),),
            redemptions=(_redemption("A-1", at=EXPIRY + timedelta(days=2), exact=exact),),
        )

    def test_a_redemption_after_expiry_is_a_confirmed_loss(self) -> None:
        outcome = ExpiredCouponUseRule().evaluate(self._data())
        finding = outcome.findings[0]
        assert finding.category == FindingCategory.actual_loss
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.subject == "WELCOME15"
        # خسارة مؤكدة بلا أدلة صفّية = خطأ. هنا الأدلة تسمّي الطلب.
        assert [row.ref_external_id for row in finding.evidence] == ["A-1"]
        assert finding.formula
        assert finding.inputs["amount"] == "65.0000"

    def test_a_redemption_before_expiry_is_not_flagged(self) -> None:
        """الحالة السالبة: بلا هذه يمرّ الاختبار أعلاه حتى لو وُسم **كل**
        استخدام خرقًا."""
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", at=EXPIRY - timedelta(days=2)),),
        )
        assert ExpiredCouponUseRule().evaluate(data).findings == ()

    def test_a_redemption_at_the_exact_expiry_is_not_flagged(self) -> None:
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", at=EXPIRY),),
        )
        assert ExpiredCouponUseRule().evaluate(data).findings == ()


class TestExpiredCouponUseInsufficiency:
    """**لا رقم يُصدر إن نقص مدخله.** اختبار لكل بوابة على حدة."""

    def test_no_finding_when_attribution_is_inferred(self) -> None:
        """A-2 — الخصم بلا كود لا يُنسب لكوبون بعينه مهما بدا واضحًا."""
        outcome = ExpiredCouponUseRule().evaluate(TestExpiredCouponUse()._data(exact=False))
        assert outcome.findings == ()

    def test_no_finding_when_the_order_has_no_real_amounts(self) -> None:
        """V-24 — الصفر في طلب من القائمة **غياب لا قيمة**."""
        outcome = ExpiredCouponUseRule().evaluate(TestExpiredCouponUse()._data(has_amounts=False))
        assert outcome.findings == ()

    @pytest.mark.parametrize(
        ("payment_state", "order_state"),
        [
            (PaymentState.unknown, OrderState.unknown),
            (PaymentState.failed, OrderState.unknown),
            (PaymentState.refunded, OrderState.refunded),
            (PaymentState.partially_refunded, OrderState.unknown),
            (PaymentState.unknown, OrderState.cancelled),
        ],
    )
    def test_no_confirmed_loss_without_a_settled_order(
        self, payment_state: str, order_state: str
    ) -> None:
        order = _order("A-1", payment_state=payment_state, order_state=order_state)
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(order,),
            redemptions=(_redemption("A-1", at=EXPIRY + timedelta(days=2)),),
            transactions=(),
        )
        outcome = ExpiredCouponUseRule().evaluate(data)
        assert not [f for f in outcome.findings if f.category == FindingCategory.actual_loss]
        # الملغى أو المستردّ: المال لم يخرج، والكوبون قُبل بعد انتهائه — تنبيهٌ
        # للتاجر لا «دفعٌ لم يثبت» (مراجعة المالك، 2026-10-02).
        released = order_state in {OrderState.cancelled, OrderState.refunded} or (
            payment_state == PaymentState.refunded
        )
        if released:
            assert REASON_COUPON_ACCEPTED_AFTER_EXPIRY in _reasons(outcome)
        elif payment_state == PaymentState.unknown:
            # قد يكون دُفع (تحويل، استلام): تقديرٌ بمدى [0، الخصم] (DA-34).
            (finding,) = outcome.findings
            assert finding.category == FindingCategory.estimated_loss
            assert finding.amount_low is not None and finding.amount_low.is_zero
        else:
            assert outcome.findings == ()
            assert REASON_PAYMENT_SETTLEMENT_UNVERIFIED in _reasons(outcome)

    @pytest.mark.parametrize(
        "transactions",
        [
            (
                TransactionView(
                    external_id="PARTIAL",
                    occurred_at=AS_OF,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("99"), "SAR"),
                    order_external_id="A-1",
                ),
            ),
            (
                TransactionView(
                    external_id="PAID",
                    occurred_at=AS_OF - timedelta(hours=1),
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("100"), "SAR"),
                    order_external_id="A-1",
                ),
                TransactionView(
                    external_id="REFUND",
                    occurred_at=AS_OF,
                    status=TransactionStatus.partially_refunded,
                    amount=Money(Decimal("1"), "SAR"),
                    order_external_id="A-1",
                ),
            ),
        ],
    )
    def test_partial_payment_or_refund_is_not_a_confirmed_loss(
        self, transactions: tuple[TransactionView, ...]
    ) -> None:
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", at=EXPIRY + timedelta(days=2)),),
            transactions=transactions,
        )
        outcome = ExpiredCouponUseRule().evaluate(data)
        # لا خسارة مؤكدة. دفعٌ ناقص والطلب «مدفوع» ⇐ تقديرٌ بمدى (DA-34)؛
        # وردٌّ جزئي في السجلّ يُخرجه من التقدير ولو بقيت حالته «مدفوع».
        refunded = any(row.status == TransactionStatus.partially_refunded for row in transactions)
        assert [finding.category for finding in outcome.findings] == (
            [] if refunded else [FindingCategory.estimated_loss]
        )

    def test_no_finding_when_the_coupon_has_no_expiry(self) -> None:
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=None),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", at=AS_OF),),
        )
        outcome = ExpiredCouponUseRule().evaluate(data)
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == "detection.skip.coupon_expiry_missing"
        assert outcome.skips[0].details["coupons"] == "WELCOME15"

    def test_skips_loudly_when_there_are_no_coupons(self) -> None:
        outcome = ExpiredCouponUseRule().evaluate(_dataset())
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_NO_DATA


# ══ قاعدة: استخدام كوبون قبل بداية صلاحيته ═════════════════════════


class TestEarlyCouponUse:
    """`DET-08` — `starts_at` شرط مالي لا حقل وصفي خامل."""

    def test_a_redemption_before_the_start_is_a_confirmed_loss(self) -> None:
        start = AS_OF - timedelta(days=2)
        data = _dataset(
            coupons=(CouponView(code="EARLY", starts_at=start),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="EARLY", at=start - timedelta(seconds=1)),),
        )
        finding = EarlyCouponUseRule().evaluate(data).findings[0]
        assert finding.category == FindingCategory.actual_loss
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.inputs["starts_at"] == start.isoformat()
        assert [row.ref_external_id for row in finding.evidence] == ["A-1"]

    def test_a_redemption_at_the_start_is_valid(self) -> None:
        start = AS_OF - timedelta(days=2)
        data = _dataset(
            coupons=(CouponView(code="EARLY", starts_at=start),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="EARLY", at=start),),
        )
        assert EarlyCouponUseRule().evaluate(data).findings == ()

    def test_an_inferred_early_use_is_declared_not_claimed(self) -> None:
        start = AS_OF - timedelta(days=1)
        data = _dataset(
            coupons=(CouponView(code="EARLY", starts_at=start),),
            orders=(_order("A-1"),),
            redemptions=(
                _redemption("A-1", code="EARLY", at=start - timedelta(seconds=1), exact=False),
            ),
        )
        outcome = EarlyCouponUseRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_ATTRIBUTION_INFERRED in _reasons(outcome)

    def test_an_unpriced_early_use_is_declared_not_claimed(self) -> None:
        start = AS_OF - timedelta(days=1)
        data = _dataset(
            coupons=(CouponView(code="EARLY", starts_at=start),),
            orders=(_order("A-1", has_amounts=False),),
            redemptions=(_redemption("A-1", code="EARLY", at=start - timedelta(seconds=1)),),
        )
        outcome = EarlyCouponUseRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_AMOUNTS_MISSING in _reasons(outcome)

    def test_a_coupon_without_a_start_is_not_applicable(self) -> None:
        outcome = EarlyCouponUseRule().evaluate(_dataset(coupons=(CouponView(code="ALWAYS"),)))
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_NO_DATA

    def test_overlap_with_the_global_limit_claims_each_riyal_once(self) -> None:
        start = AS_OF - timedelta(days=2)
        data = _dataset(
            coupons=(
                CouponView(
                    code="EARLY",
                    starts_at=start,
                    usage_limit=1,
                    reported_usage_count=3,
                    observed_usage_count=3,
                ),
            ),
            orders=(_order("A-1"), _order("A-2"), _order("A-3")),
            redemptions=(
                _redemption("A-1", code="EARLY", at=start - timedelta(hours=2)),
                _redemption("A-2", code="EARLY", at=start - timedelta(hours=1)),
                _redemption("A-3", code="EARLY", at=start + timedelta(hours=1)),
            ),
        )
        report = DetectionEngine([EarlyCouponUseRule(), CouponLimitBreachRule()]).run(data)
        by_rule = {finding.rule_code: finding for finding in report.findings}
        assert by_rule[EarlyCouponUseRule.code].amount == Money(Decimal("130"), "SAR")
        # الاستخدامان المبكّران لا يحتلّان موضعًا (حملة التدقيق الرابعة): لو رُفضا
        # لكان الاستخدام بعد البداية هو الأول وداخل الحدّ، فلا تجاوز يُحتسب.
        assert CouponLimitBreachRule.code not in by_rule
        assert report.actual_loss == Money(Decimal("130"), "SAR")

    def test_expiry_keeps_precedence_when_dates_are_inconsistent(self) -> None:
        redemption_at = AS_OF - timedelta(days=2)
        data = _dataset(
            coupons=(
                CouponView(
                    code="BROKEN-DATES",
                    expires_at=AS_OF - timedelta(days=3),
                    starts_at=AS_OF - timedelta(days=1),
                ),
            ),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="BROKEN-DATES", at=redemption_at),),
        )
        report = DetectionEngine([ExpiredCouponUseRule(), EarlyCouponUseRule()]).run(data)
        assert [finding.rule_code for finding in report.findings] == [ExpiredCouponUseRule.code]
        assert report.actual_loss == Money(Decimal("65"), "SAR")

    def test_coupon_findings_say_they_rest_on_the_current_coupon_terms(self) -> None:
        """المنصة لا تعطي سجل تعديل الكوبون: حدٌّ خُفّض أو تاريخٌ قُدّم بعد الاستخدامات
        يُنتج نتيجة على شرطٍ لم يكن قائمًا. فكل نتيجة حدٍّ أو تواريخ تحمل التنبيه."""
        start = AS_OF - timedelta(days=1)
        data = _dataset(
            coupons=(
                CouponView(
                    code="EARLY",
                    starts_at=start,
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("A-2")),
            redemptions=(
                _redemption("A-1", code="EARLY", at=start - timedelta(hours=2)),
                _redemption("A-2", code="EARLY", at=start - timedelta(hours=1)),
            ),
        )
        early = DetectionEngine([EarlyCouponUseRule()]).run(data).findings[0]
        assert early.params["limitation_key"] == "finding.limitation.coupon_dates_current"
        breach = (
            DetectionEngine([EarlyCouponUseRule(), CouponLimitBreachRule()])
            .run(data, allowed_rules=frozenset({CouponLimitBreachRule.code}))
            .findings[0]
        )
        assert breach.params["limitation_key"] == "finding.limitation.coupon_limit_current"

    def test_a_plan_without_early_use_returns_the_amount_to_the_limit_rule(self) -> None:
        """**كان هذا الاختبار يبني على `usage_limit=0`** — والحدّ الصفري لم يعد
        يُحسب عليه (`DET-20`)، فالتجهيز صار حدًّا حقيقيًّا واستخدامين.

        وما يُقاس لم يتغيّر: باقةٌ تمنع «الاستخدام قبل البدء» يجب أن تُعيد
        المبلغ إلى قاعدة الحدّ بدل أن يسقط من التقرير كلّه.
        """
        start = AS_OF - timedelta(days=1)
        data = _dataset(
            coupons=(
                CouponView(
                    code="EARLY",
                    starts_at=start,
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("A-2")),
            redemptions=(
                _redemption("A-1", code="EARLY", at=start - timedelta(hours=2)),
                _redemption("A-2", code="EARLY", at=start - timedelta(hours=1)),
            ),
        )
        report = DetectionEngine([EarlyCouponUseRule(), CouponLimitBreachRule()]).run(
            data, allowed_rules=frozenset({CouponLimitBreachRule.code})
        )
        assert report.actual_loss == Money(Decimal("65"), "SAR")
        finding = report.findings[0]
        assert finding.rule_code == CouponLimitBreachRule.code
        assert finding.inputs["counted_by_early_use"] == "0"


# ══ قاعدة: تجاوز حدّ الكوبون ═══════════════════════════════════════


class TestCouponLimitBreach:
    """`audit.md` A-1 — الحكم على الواقعة لا على ترتيبها في بياناتنا."""

    def _data(self, *, reported: int | None, observed: int) -> Dataset:
        stamps = [EXPIRY - timedelta(days=index) for index in (3, 2, 1)]
        return _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=2,
                    reported_usage_count=reported,
                    observed_usage_count=observed,
                ),
            ),
            orders=tuple(_order(f"A-{index}") for index in range(1, 4)),
            redemptions=tuple(
                _redemption(f"A-{index + 1}", at=stamp) for index, stamp in enumerate(stamps)
            ),
        )

    def test_redemptions_beyond_the_limit_are_a_confirmed_loss(self) -> None:
        outcome = CouponLimitBreachRule().evaluate(self._data(reported=3, observed=3))
        finding = outcome.findings[0]
        assert finding.category == FindingCategory.actual_loss
        # الحدّ ٢ والاستخدامات ٣ ⇒ واحد فقط بعد الحدّ.
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.inputs["usage_limit"] == "2"
        # `DET-03` — الأدلة ثلاثة لا واحد: اثنان استهلكا الحدّ وواحد تجاوزه.
        assert len(finding.evidence) == 3
        assert finding.inputs["within_limit"] == "2"
        assert finding.inputs["beyond"] == "1"

    def test_redemptions_within_the_limit_are_not_flagged(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=5,
                    reported_usage_count=1,
                    observed_usage_count=1,
                ),
            ),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", at=EXPIRY),),
        )
        assert CouponLimitBreachRule().evaluate(data).findings == ()

    def test_a_pre_window_use_consumes_the_global_limit(self) -> None:
        """`DET-07/11` — النافذة لا تعيد عدّ الحدّ من الصفر."""
        window_from = AS_OF - timedelta(days=2)
        data = _dataset(
            window_from=window_from,
            coupons=(
                CouponView(
                    code="HISTORY",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(
                _order("OLD", placed_at=AS_OF - timedelta(days=3)),
                _order("CURRENT", placed_at=AS_OF - timedelta(days=1)),
            ),
            redemptions=(
                _redemption("OLD", code="HISTORY", at=AS_OF - timedelta(days=3)),
                _redemption("CURRENT", code="HISTORY", at=AS_OF - timedelta(days=1)),
            ),
        )
        finding = CouponLimitBreachRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert [row.ref_external_id for row in finding.evidence if row.amount] == ["CURRENT"]

    def test_an_old_breach_is_position_context_not_a_current_claim(self) -> None:
        window_from = AS_OF - timedelta(days=2)
        data = _dataset(
            window_from=window_from,
            coupons=(
                CouponView(
                    code="HISTORY",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            redemptions=(
                _redemption("OLD-1", code="HISTORY", at=AS_OF - timedelta(days=4)),
                _redemption("OLD-2", code="HISTORY", at=AS_OF - timedelta(days=3)),
            ),
        )
        assert CouponLimitBreachRule().evaluate(data).findings == ()


class TestCouponLimitBreachInsufficiency:
    def test_no_judgement_when_usage_history_is_incomplete(self) -> None:
        """**أهمّ اختبار في الملف.**

        عدّاد المنصة ٩ ورصدنا ٣ ⇒ بدء العدّ خارج نافذتنا. النسخة السابقة كانت
        تحكم هنا بترتيب الطلب داخل بياناتنا، فتُبلّغ عن خرق لم يقع أو تُخفي
        خرقًا وقع. القاعدة تمتنع وتعلن السبب.
        """
        outcome = CouponLimitBreachRule().evaluate(
            TestCouponLimitBreach()._data(reported=9, observed=3)
        )
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_USAGE_HISTORY_INCOMPLETE
        # الرقمان يصلان التاجر: «المنصة تقول ٩ ونحن نرى ٣» (مراجعة).
        assert dict(outcome.skips[0].details) == {
            "coupon": "WELCOME15",
            "reported": "9",
            "observed": "3",
        }

    def test_missing_platform_counter_is_treated_as_incomplete(self) -> None:
        """`reported_usage_count is None` ⇒ لا مرجع نقيس عليه اكتمالنا.

        **غياب الدليل ليس دليل اكتمال.**
        """
        outcome = CouponLimitBreachRule().evaluate(
            TestCouponLimitBreach()._data(reported=None, observed=3)
        )
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_USAGE_HISTORY_INCOMPLETE

    def test_observed_count_above_platform_counter_is_not_called_complete(self) -> None:
        outcome = CouponLimitBreachRule().evaluate(
            TestCouponLimitBreach()._data(reported=2, observed=3)
        )
        assert outcome.findings == ()
        assert REASON_USAGE_HISTORY_INCOMPLETE in _reasons(outcome)

    def test_equal_timestamps_at_the_limit_do_not_pick_an_order_id_as_the_loser(self) -> None:
        at = EXPIRY - timedelta(days=1)
        data = _dataset(
            coupons=(
                CouponView(
                    code="TIED",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A"), _order("Z")),
            redemptions=(
                _redemption("Z", code="TIED", at=at, amount="10"),
                _redemption("A", code="TIED", at=at, amount="90"),
            ),
        )
        outcome = CouponLimitBreachRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_USAGE_ORDER_AMBIGUOUS in _reasons(outcome)

    def test_inferred_redemptions_never_count_toward_a_breach(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("A-2")),
            redemptions=(
                _redemption("A-1", at=EXPIRY - timedelta(days=2)),
                _redemption("A-2", at=EXPIRY - timedelta(days=1), exact=False),
            ),
        )
        assert CouponLimitBreachRule().evaluate(data).findings == ()

    def test_skips_when_no_coupon_declares_a_limit(self) -> None:
        data = _dataset(coupons=(CouponView(code="OPEN"),))
        outcome = CouponLimitBreachRule().evaluate(data)
        assert outcome.skips[0].reason_key == REASON_NO_DATA


class TestCouponLimitPerCustomer:
    """`DET-07` — الحدّ لكل عميل يُحسب على البصمة المستعارة المستقرة."""

    def test_only_the_same_customers_excess_use_is_counted(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE-EACH",
                    usage_limit_per_customer=1,
                    reported_usage_count=3,
                    observed_usage_count=3,
                ),
            ),
            orders=(_order("A-1"), _order("A-2"), _order("B-1")),
            redemptions=(
                _redemption(
                    "A-1", code="ONE-EACH", at=EXPIRY - timedelta(days=3), customer_ref="a"
                ),
                _redemption(
                    "A-2", code="ONE-EACH", at=EXPIRY - timedelta(days=2), customer_ref="a"
                ),
                _redemption(
                    "B-1", code="ONE-EACH", at=EXPIRY - timedelta(days=1), customer_ref="b"
                ),
            ),
        )
        findings = CouponLimitBreachRule().evaluate(data).findings
        assert len(findings) == 1
        assert findings[0].amount == Money(Decimal("65"), "SAR")
        assert findings[0].inputs["usage_limit_per_customer"] == "1"
        assert [row.ref_external_id for row in findings[0].evidence if row.amount] == ["A-2"]

    def test_distinct_customers_within_their_limits_are_not_flagged(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE-EACH",
                    usage_limit_per_customer=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("B-1")),
            redemptions=(
                _redemption("A-1", code="ONE-EACH", at=EXPIRY, customer_ref="a"),
                _redemption("B-1", code="ONE-EACH", at=EXPIRY, customer_ref="b"),
            ),
        )
        assert CouponLimitBreachRule().evaluate(data).findings == ()

    def test_a_missing_customer_reference_is_declared(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE-EACH",
                    usage_limit_per_customer=1,
                    reported_usage_count=1,
                    observed_usage_count=1,
                ),
            ),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="ONE-EACH", at=EXPIRY),),
        )
        outcome = CouponLimitBreachRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_CUSTOMER_REFERENCE_MISSING in _reasons(outcome)

    def test_a_pre_window_use_consumes_the_customer_limit(self) -> None:
        window_from = AS_OF - timedelta(days=2)
        data = _dataset(
            window_from=window_from,
            coupons=(
                CouponView(
                    code="ONE-EACH",
                    usage_limit_per_customer=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(
                _order("OLD", placed_at=AS_OF - timedelta(days=3)),
                _order("CURRENT", placed_at=AS_OF - timedelta(days=1)),
            ),
            redemptions=(
                _redemption(
                    "OLD",
                    code="ONE-EACH",
                    at=AS_OF - timedelta(days=3),
                    customer_ref="same",
                ),
                _redemption(
                    "CURRENT",
                    code="ONE-EACH",
                    at=AS_OF - timedelta(days=1),
                    customer_ref="same",
                ),
            ),
        )
        finding = CouponLimitBreachRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.inputs["usage_limit_per_customer"] == "1"


# ══ تصحيحات تدقيق 2026-08-16 على رقم الكوبونات ═════════════════════


def _reasons(outcome: RuleOutcome) -> set[str]:
    return {skip.reason_key for skip in outcome.skips}


class TestTheSameRiyalIsNeverClaimedTwice:
    """`DET-01` — استخدامٌ بعد الانتهاء وبعد الحدّ **واقعة واحدة بمبلغ واحد**.

    القاعدتان كلتاهما `actual_loss`، والفئة تُجمع داخليًا. فإعلان المبلغ نفسه
    مرتين يضاعف **الرقم الرئيسي** الذي يراه التاجر — وهو أخطر خطأ ممكن هنا.
    """

    def _data(self, *, expired_use_enabled: bool = True) -> Dataset:
        return _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=1,
                    expires_at=EXPIRY,
                    reported_usage_count=3,
                    observed_usage_count=3,
                ),
            ),
            orders=(_order("A-1"), _order("A-2"), _order("A-3")),
            redemptions=(
                _redemption("A-1", at=EXPIRY - timedelta(days=3)),
                _redemption("A-2", at=EXPIRY - timedelta(days=1)),
                _redemption("A-3", at=EXPIRY + timedelta(days=1)),
            ),
            settings={
                ExpiredCouponUseRule.code: RuleSettings(enabled=expired_use_enabled),
            },
        )

    def test_the_overlap_is_claimed_by_the_expiry_rule_alone(self) -> None:
        data = self._data()
        expired = ExpiredCouponUseRule().evaluate(data).findings[0]
        breach = CouponLimitBreachRule().evaluate(data).findings[0]

        # ثلاثة استخدامات بـ٦٥ لكل واحد، وواحد منها مشروع (داخل الحدّ وقبل
        # الانتهاء). المجموع الصحيح ١٣٠ لا ١٩٥.
        assert expired.amount == Money(Decimal("65"), "SAR")
        assert breach.amount == Money(Decimal("65"), "SAR")
        assert breach.inputs["counted_by_expired_use"] == "1"

    def test_no_evidence_row_appears_in_both_confirmed_losses(self) -> None:
        """قائمة لا مجموعة: المجموعة تبتلع التكرار وهو بالضبط ما نبحث عنه."""
        data = self._data()
        claims: list[str] = []
        for rule in (ExpiredCouponUseRule(), CouponLimitBreachRule()):
            for finding in rule.evaluate(data).findings:
                claims += [
                    row.ref_external_id or "" for row in finding.evidence if row.amount is not None
                ]
        assert sorted(claims) == ["A-2", "A-3"]

    def test_a_plan_that_excludes_the_expiry_rule_returns_the_amount(self) -> None:
        """**الثغرة التي كشفتها مراجعة خارجية بعد أول إصلاح لـ`DET-01`.**

        الحسم كان يقرأ `rule_configs` وحدها، فيرى التعطيل اليدوي **ولا يرى
        منعَ الباقة**. فباقةٌ تُتيح `coupon.limit_breach` وتمنع
        `coupon.expired_use` كانت تعرض ٦٥ مكان ١٣٠: واحدةٌ ممنوعة لا تطالب،
        والأخرى تنازلت لها. الجواب الآن من المحرك (`Dataset.active_rules`)
        حيث تُعرف كل البوابات.
        """
        report = DetectionEngine([ExpiredCouponUseRule(), CouponLimitBreachRule()]).run(
            self._data(), allowed_rules=frozenset({CouponLimitBreachRule.code})
        )
        assert report.actual_loss == Money(Decimal("130"), "SAR")
        assert report.skipped_map[ExpiredCouponUseRule.code] == "detection.skip.rule_not_in_plan"

    def test_the_two_rules_together_still_count_each_riyal_once(self) -> None:
        """والحالة السالبة للإصلاح أعلاه: بلا منعٍ من الباقة لا يتضاعف شيء."""
        report = DetectionEngine([ExpiredCouponUseRule(), CouponLimitBreachRule()]).run(
            self._data()
        )
        assert report.actual_loss == Money(Decimal("130"), "SAR")

    def test_a_disabled_expiry_rule_returns_the_amount_instead_of_dropping_it(self) -> None:
        """التنازل مشروط بأن تعمل القاعدة الأخرى فعلًا.

        بلا هذا الشرط يسقط المبلغ من التقرير كلّه: قاعدةٌ معطّلة لا تطالب به،
        وقاعدةٌ تنازلت عنه لا تطالب به — وهو نقص صامت لا تنازل.
        """
        outcome = CouponLimitBreachRule().evaluate(self._data(expired_use_enabled=False))
        assert outcome.findings[0].amount == Money(Decimal("130"), "SAR")
        assert outcome.findings[0].inputs["counted_by_expired_use"] == "0"


class TestBreachPositionUsesTheWholeSequence:
    """`DET-02` — الموقع من التسلسل الكامل لا من المنسوب بدقة وحده."""

    def test_an_unpriced_redemption_still_consumes_the_limit(self) -> None:
        """الطلب بلا تفاصيل **استُخدم عليه الكوبون فعلًا**.

        إسقاطه قبل حساب الموقع يزحزح ما بعده إلى داخل الحدّ، فيُخفي تجاوزًا
        واقعًا. المبلغ وحده هو ما يتوقّف على تسعير الطلب، لا الموقع.
        """
        data = _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1", has_amounts=False), _order("A-2")),
            redemptions=(
                _redemption("A-1", at=EXPIRY - timedelta(days=2)),
                _redemption("A-2", at=EXPIRY - timedelta(days=1)),
            ),
        )
        finding = CouponLimitBreachRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.inputs["within_limit"] == "1"

    def test_an_inferred_redemption_still_consumes_the_limit(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("A-2")),
            redemptions=(
                _redemption("A-1", at=EXPIRY - timedelta(days=2), exact=False),
                _redemption("A-2", at=EXPIRY - timedelta(days=1)),
            ),
        )
        assert CouponLimitBreachRule().evaluate(data).findings[0].amount == Money(
            Decimal("65"), "SAR"
        )


class TestBreachEvidenceProvesTheSequence:
    """`DET-03` — الدليل يُعيد إثبات أن المعدود جاء **بعد** الحدّ."""

    def test_the_uses_that_consumed_the_limit_are_kept_as_position_evidence(self) -> None:
        outcome = CouponLimitBreachRule().evaluate(
            TestCouponLimitBreach()._data(reported=3, observed=3)
        )
        evidence = outcome.findings[0].evidence
        within = [row for row in evidence if row.reason_key == "evidence.coupon.within_limit"]
        beyond = [row for row in evidence if row.reason_key == "evidence.coupon.beyond_limit"]
        assert len(within) == 2
        assert len(beyond) == 1
        # دليل موقع لا دليل مال: مبالغ الأدلة تساوي مبلغ النتيجة بالضبط.
        assert all(row.amount is None for row in within)
        assert sum((row.amount.amount for row in beyond if row.amount), Decimal(0)) == Decimal("65")


class TestCouponRulesDeclareWhatTheyDependOn:
    """`DET-04` — الاعتمادية المعلنة، والنقص المُعلن بدل الصفر الصامت."""

    @pytest.mark.parametrize(
        "rule",
        [ExpiredCouponUseRule(), CouponLimitBreachRule(), OpenCouponRule()],
    )
    def test_every_coupon_rule_declares_its_order_dependency(self, rule: LeakRule) -> None:
        """كلها تفتح الطلب وتسأل `has_amounts` — فالقدرة شرط لا افتراض."""
        assert {Capability.orders_read, Capability.order_amounts_breakdown} <= rule.requires

    def test_estimated_coupon_cost_declares_settlement_dependency(self) -> None:
        assert Capability.transactions_read in InferredDiscountCostRule.requires

    def test_an_inferred_amount_after_expiry_is_declared_not_dropped(self) -> None:
        outcome = ExpiredCouponUseRule().evaluate(TestExpiredCouponUse()._data(exact=False))
        assert outcome.findings == ()
        assert REASON_ATTRIBUTION_INFERRED in _reasons(outcome)

    def test_an_unpriced_order_after_expiry_is_declared_not_dropped(self) -> None:
        outcome = ExpiredCouponUseRule().evaluate(TestExpiredCouponUse()._data(has_amounts=False))
        assert outcome.findings == ()
        assert REASON_AMOUNTS_MISSING in _reasons(outcome)

    def test_a_breach_that_cannot_be_priced_is_declared_not_dropped(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="WELCOME15",
                    usage_limit=1,
                    reported_usage_count=2,
                    observed_usage_count=2,
                ),
            ),
            orders=(_order("A-1"), _order("A-2", has_amounts=False)),
            redemptions=(
                _redemption("A-1", at=EXPIRY - timedelta(days=2)),
                _redemption("A-2", at=EXPIRY - timedelta(days=1)),
            ),
        )
        outcome = CouponLimitBreachRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_AMOUNTS_MISSING in _reasons(outcome)


# ══ قاعدة: خصومات غير منسوبة ═══════════════════════════════════════


class TestInferredDiscountCost:
    """التقدير يُعرض **مدى** لا رقمًا واحدًا."""

    def _data(self, *, attribution: str, has_amounts: bool = True) -> Dataset:
        discount = OrderDiscountView(
            source=DiscountSource.unknown,
            attribution=attribution,
            amount=Money(Decimal("30"), "SAR"),
            label="خصم",
        )
        order = _order(
            "A-1",
            has_amounts=has_amounts,
            discounts=(discount,),
            payment_state=PaymentState.paid,
        )
        return _dataset(orders=(order,), transactions=(_paid_transaction(order),))

    def test_an_unattributed_discount_is_an_estimate_with_a_range(self) -> None:
        outcome = InferredDiscountCostRule().evaluate(
            self._data(attribution=DiscountAttribution.inferred)
        )
        finding = outcome.findings[0]
        assert finding.category == FindingCategory.estimated_loss
        # المدى `[0, المبلغ]`: قد لا يكون للكوبون منه شيء، وقد يكون كله.
        # **لا نسبة مخترَعة** — لا مصدر يوثّقها.
        assert finding.amount_low == Money.zero("SAR")
        assert finding.amount_high == Money(Decimal("30"), "SAR")
        assert finding.amount == finding.amount_high
        assert finding.confidence_score < Decimal("1.000")

    def test_an_exact_discount_is_not_an_estimate(self) -> None:
        """الحالة السالبة: الخصم المنسوب بدقة ليس شغل هذه القاعدة."""
        outcome = InferredDiscountCostRule().evaluate(
            self._data(attribution=DiscountAttribution.exact)
        )
        assert outcome.findings == ()

    def test_partial_order_amounts_are_declared_beside_the_available_estimate(self) -> None:
        """`DET-05` — المجموع المتاح لا يُعرض وكأنه كامل."""
        discount = OrderDiscountView(
            source=DiscountSource.unknown,
            attribution=DiscountAttribution.inferred,
            amount=Money(Decimal("30"), "SAR"),
        )
        data = _dataset(
            orders=(
                _order("A-1", discounts=(discount,), payment_state=PaymentState.paid),
                _order("A-2", has_amounts=False, discounts=(discount,)),
            ),
            transactions=(
                _paid_transaction(
                    _order("A-1", discounts=(discount,), payment_state=PaymentState.paid)
                ),
            ),
        )
        outcome = InferredDiscountCostRule().evaluate(data)
        assert outcome.findings[0].amount == Money(Decimal("30"), "SAR")
        assert REASON_AMOUNTS_MISSING in _reasons(outcome)

    def test_complete_order_amounts_do_not_emit_a_partial_data_skip(self) -> None:
        outcome = InferredDiscountCostRule().evaluate(
            self._data(attribution=DiscountAttribution.inferred)
        )
        assert REASON_AMOUNTS_MISSING not in _reasons(outcome)

    @pytest.mark.parametrize(
        "payment_state",
        [
            PaymentState.failed,
            PaymentState.pending,
            PaymentState.cod_pending,
            PaymentState.unknown,
            PaymentState.refunded,
            PaymentState.partially_refunded,
        ],
    )
    def test_unsettled_orders_do_not_become_estimated_loss(self, payment_state: str) -> None:
        discount = OrderDiscountView(
            source=DiscountSource.unknown,
            attribution=DiscountAttribution.inferred,
            amount=Money(Decimal("50"), "SAR"),
        )
        order = _order("A-1", discounts=(discount,), payment_state=payment_state)

        outcome = InferredDiscountCostRule().evaluate(_dataset(orders=(order,)))

        assert outcome.findings == ()
        assert REASON_PAYMENT_SETTLEMENT_UNVERIFIED in _reasons(outcome)


class TestInferredDiscountCostInsufficiency:
    def test_no_estimate_from_orders_without_real_amounts(self) -> None:
        outcome = InferredDiscountCostRule().evaluate(
            TestInferredDiscountCost()._data(
                attribution=DiscountAttribution.inferred, has_amounts=False
            )
        )
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_AMOUNTS_MISSING

    def test_shipping_discounts_are_excluded(self) -> None:
        """خصم الشحن ليس تكلفة كوبون. خلطهما يضخّم «كلفة الكوبون»."""
        discount = OrderDiscountView(
            source=DiscountSource.shipping,
            attribution=DiscountAttribution.inferred,
            shipping_amount=Money(Decimal("25"), "SAR"),
        )
        data = _dataset(orders=(_order("A-1", discounts=(discount,)),))
        assert InferredDiscountCostRule().evaluate(data).findings == ()

    @pytest.mark.parametrize(
        "source",
        [DiscountSource.special_offer, DiscountSource.product_sale, DiscountSource.loyalty],
    )
    def test_known_non_coupon_sources_are_excluded(self, source: str) -> None:
        """`DET-10` — العرض/تخفيض المنتج/الولاء ليست كلفة كوبون تقديرية."""
        discount = OrderDiscountView(
            source=source,
            attribution=DiscountAttribution.inferred,
            amount=Money(Decimal("30"), "SAR"),
        )
        data = _dataset(orders=(_order("A-1", discounts=(discount,)),))
        assert InferredDiscountCostRule().evaluate(data).findings == ()

    @pytest.mark.parametrize("source", [DiscountSource.coupon, DiscountSource.unknown])
    def test_only_possible_coupon_sources_remain_in_the_estimate(self, source: str) -> None:
        discount = OrderDiscountView(
            source=source,
            attribution=DiscountAttribution.inferred,
            amount=Money(Decimal("30"), "SAR"),
        )
        order = _order("A-1", discounts=(discount,), payment_state=PaymentState.paid)
        finding = (
            InferredDiscountCostRule()
            .evaluate(_dataset(orders=(order,), transactions=(_paid_transaction(order),)))
            .findings[0]
        )
        assert finding.amount == Money(Decimal("30"), "SAR")
        assert "source in {coupon, unknown}" in finding.formula


# ══ قاعدة: كوبون بلا سقف ═══════════════════════════════════════════


class TestOpenCoupon:
    def test_a_used_coupon_without_a_limit_is_an_exposure(self) -> None:
        data = _dataset(
            coupons=(CouponView(code="OPEN"),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="OPEN", at=AS_OF),),
        )
        finding = OpenCouponRule().evaluate(data).findings[0]
        # **انكشاف لا خسارة:** المبلغ صُرف على مبيعات حقيقية، لكنه بلا سقف
        # يوقفه. تسميته خسارة تُنتج رقمًا لا يقابله مال ضائع.
        assert finding.category == FindingCategory.exposure
        assert finding.amount == Money(Decimal("65"), "SAR")
        assert finding.confidence_score == Decimal("1.000")

    def test_inferred_redemptions_lower_the_exposure_confidence(self) -> None:
        """`DET-09` — مبلغ مستنتج لا يحمل ثقة الدليل الدقيق."""
        data = _dataset(
            coupons=(CouponView(code="OPEN"),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="OPEN", at=AS_OF, exact=False),),
        )
        finding = OpenCouponRule().evaluate(data).findings[0]
        assert finding.confidence_score == Decimal("0.600")
        assert finding.inputs["inferred_redemptions"] == "1"

    def test_a_coupon_with_a_limit_is_not_an_exposure(self) -> None:
        data = _dataset(
            coupons=(CouponView(code="CAPPED", usage_limit=10),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="CAPPED", at=AS_OF),),
        )
        assert OpenCouponRule().evaluate(data).findings == ()

    def test_the_threshold_comes_from_configuration_not_code(self) -> None:
        """العتبة في القاعدة لا في الكود — فتُضبط لكل متجر بلا نشر، ويبقى
        تفسير رقم قديم ممكنًا بالعتبة التي كانت سارية وقته."""
        data = _dataset(
            coupons=(CouponView(code="OPEN"),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="OPEN", at=AS_OF),),
            settings={"coupon.no_usage_limit": RuleSettings(params={"min_uses": 5})},
        )
        assert OpenCouponRule().evaluate(data).findings == ()


# ══ قاعدة: المخزون السالب ══════════════════════════════════════════


class TestNegativeStock:
    """`audit.md` A-4 و A-5."""

    def test_negative_stock_is_exposure_not_loss(self) -> None:
        data = _dataset(
            products=(
                ProductView(
                    external_id="P-1",
                    price=Money(Decimal("50"), "SAR"),
                    quantity=-3,
                ),
            )
        )
        finding = NegativeStockRule().evaluate(data).findings[0]
        # A-4 — النسخة السابقة صنّفتها خسارة مؤكدة. المال **لم يخرج**.
        assert finding.category == FindingCategory.exposure
        assert finding.amount == Money(Decimal("150"), "SAR")

    def test_a_product_deleted_in_the_platform_is_not_flagged(self) -> None:
        """منتجٌ حذفه التاجر لا يُنصح بإعادة جرده (حملة التدقيق الرابعة)."""
        data = _dataset(
            products=(
                ProductView(
                    external_id="P-1",
                    price=Money(Decimal("120"), "SAR"),
                    quantity=-3,
                    status="deleted",
                ),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()

    def test_positive_stock_is_not_flagged(self) -> None:
        data = _dataset(
            products=(
                ProductView(external_id="P-1", price=Money(Decimal("50"), "SAR"), quantity=4),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()

    def test_zero_stock_is_not_negative_exposure(self) -> None:
        data = _dataset(
            products=(
                ProductView(external_id="P-1", price=Money(Decimal("50"), "SAR"), quantity=0),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()


class TestNegativeStockInsufficiency:
    def test_unlimited_products_are_never_flagged(self) -> None:
        """`audit.md` A-5 — المنتج غير المحدود لا ينفد ولا يسلب."""
        data = _dataset(
            products=(
                ProductView(
                    external_id="P-1",
                    price=Money(Decimal("50"), "SAR"),
                    quantity=-3,
                    unlimited_quantity=True,
                ),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()

    def test_unknown_quantity_is_not_treated_as_zero(self) -> None:
        """`None` تعني «لا نعرف» لا «نفد». الصفر المخترع حكم مالي."""
        data = _dataset(
            products=(
                ProductView(external_id="P-1", price=Money(Decimal("50"), "SAR"), quantity=None),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()

    def test_untracked_products_are_not_flagged(self) -> None:
        data = _dataset(
            products=(
                ProductView(
                    external_id="P-1",
                    price=Money(Decimal("50"), "SAR"),
                    quantity=-3,
                    track_inventory=False,
                ),
            )
        )
        assert NegativeStockRule().evaluate(data).findings == ()


class TestOutOfStockLoss:
    def test_the_estimate_declares_itself_uncomputable(self) -> None:
        """A-15 — لا مصدر موثَّق لبنود الطلب ⇒ لا معدل مبيعات بنافذة.

        القاعدة **تُشحن** لتظهر في «ما لا نراه» بسببها، لا لتختفي فيظنّ
        التاجر أننا حسبنا ووجدنا صفرًا.
        """
        outcome = OutOfStockLossRule().evaluate(
            _dataset(products=(ProductView(external_id="P-1", quantity=0),))
        )
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_ORDER_LINES_UNAVAILABLE


# ══ قاعدة: الدفع المتعثّر ══════════════════════════════════════════


class TestFailedPayment:
    """`audit.md` A-3 — أكبر مصدر تضخيم في الرقم الرئيسي."""

    def _data(
        self,
        *,
        has_amounts: bool = True,
        transactions: tuple[TransactionView, ...] = (),
        transactions_complete_through: datetime | None = None,
        capabilities: frozenset[str] | None = None,
        failed_placed_at: datetime | None = None,
    ) -> Dataset:
        return _dataset(
            orders=(
                _order(
                    "A-1",
                    payment_state=PaymentState.failed,
                    has_amounts=has_amounts,
                    customer_ref="customer-a",
                    placed_at=failed_placed_at,
                ),
                _order("A-2", payment_state=PaymentState.cod_pending, customer_ref="customer-b"),
            ),
            transactions=transactions,
            **(
                {"transactions_complete_through": transactions_complete_through}
                if transactions_complete_through is not None
                else {}
            ),
            capabilities=ALL_CAPABILITIES if capabilities is None else capabilities,
        )

    def test_failed_payments_are_potential_revenue_not_confirmed_loss(self) -> None:
        finding = FailedPaymentRule().evaluate(self._data()).findings[0]
        # A-3 — مالٌ **لم يدخل** ليس مالًا **خرج**. الفئة تُبقيه خارج الرقم
        # الرئيسي، وهو تحديدًا ما كانت النسخة السابقة تخطئ فيه.
        assert finding.category == FindingCategory.potential_revenue
        assert finding.amount == Money(Decimal("100"), "SAR")

    def test_cash_on_delivery_orders_are_never_counted(self) -> None:
        """طلب الدفع عند الاستلام يبدأ حياته غير مدفوع — وليس تعثّرًا."""
        finding = FailedPaymentRule().evaluate(self._data()).findings[0]
        assert [row.ref_external_id for row in finding.evidence] == ["A-1"]

    def test_a_paid_transaction_removes_the_order_from_the_count(self) -> None:
        """الاستثناء بدليل **موجب** وحده: معاملة بحالة `paid`."""
        paid = TransactionView(
            external_id="T-1",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("100"), "SAR"),
            order_external_id="A-1",
        )
        outcome = FailedPaymentRule().evaluate(self._data(transactions=(paid,)))
        assert outcome.findings == ()

    def test_a_partial_paid_transaction_does_not_hide_the_failed_order(self) -> None:
        """`DET-06` — ريال مدفوع لا يثبت تعافي طلب بمئة ريال."""
        paid = TransactionView(
            external_id="T-1",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="A-1",
        )
        finding = FailedPaymentRule().evaluate(self._data(transactions=(paid,))).findings[0]
        assert finding.amount == Money(Decimal("100"), "SAR")
        assert finding.inputs["recovered_excluded"] == "0"

    @pytest.mark.parametrize(
        ("paid_amount", "refunded_amount", "is_recovered"),
        [
            ("100", "100", False),  # رُدّ كل ما دُفع: الصافي صفر.
            ("100", "1", False),  # الصافي ٩٩ لا يغطّي الطلب.
            ("130", "30", True),  # الحدّ نفسه: صافي ١٠٠ يغطّيه.
            ("150", "20", True),  # الفائض بعد الردّ يبقى تعافيًا.
        ],
    )
    def test_refunds_are_subtracted_before_deciding_recovery(
        self, paid_amount: str, refunded_amount: str, is_recovered: bool
    ) -> None:
        """«وجود دفع» ليس دليل تعافٍ إن عاد المال بعده.

        القرار على صافي ``paid - refunded``، والحدّ شامل عند
        مبلغ الطلب بالضبط.
        """
        rows = (
            TransactionView(
                external_id="T-PAID",
                occurred_at=AS_OF - timedelta(minutes=1),
                status=TransactionStatus.paid,
                amount=Money(Decimal(paid_amount), "SAR"),
                order_external_id="A-1",
            ),
            TransactionView(
                external_id="T-REFUNDED",
                occurred_at=AS_OF,
                status=TransactionStatus.refunded,
                amount=Money(Decimal(refunded_amount), "SAR"),
                order_external_id="A-1",
            ),
        )

        outcome = FailedPaymentRule().evaluate(self._data(transactions=rows))

        if is_recovered:
            assert outcome.findings == ()
        else:
            assert outcome.findings[0].amount == Money(Decimal("100"), "SAR")
            assert outcome.findings[0].inputs["recovered_excluded"] == "0"

    def test_a_paid_transaction_before_the_order_does_not_recover_it(self) -> None:
        paid = TransactionView(
            external_id="T-1",
            occurred_at=AS_OF - timedelta(days=2),
            status=TransactionStatus.paid,
            amount=Money(Decimal("100"), "SAR"),
            order_external_id="A-1",
        )
        finding = FailedPaymentRule().evaluate(self._data(transactions=(paid,))).findings[0]
        assert finding.amount == Money(Decimal("100"), "SAR")

    @staticmethod
    def _retry(
        *,
        failed_total: str,
        retry_total: str,
        gap: timedelta,
    ) -> Dataset:
        """طلبٌ متعثّر، ثم طلبٌ مدفوعٌ لنفس العميل بعده بـ`gap`."""
        failed_at = AS_OF - timedelta(days=60)
        return _dataset(
            window_from=AS_OF - timedelta(days=365),
            orders=(
                _order(
                    "FAILED",
                    grand_total=failed_total,
                    payment_state=PaymentState.failed,
                    placed_at=failed_at,
                    customer_ref="customer-a",
                ),
                _order(
                    "PAID-LATER",
                    grand_total=retry_total,
                    placed_at=failed_at + gap,
                    customer_ref="customer-a",
                ),
            ),
            transactions=(
                TransactionView(
                    external_id="T-2",
                    occurred_at=failed_at + gap,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal(retry_total), "SAR"),
                    order_external_id="PAID-LATER",
                ),
            ),
        )

    def test_a_later_order_that_covers_the_amount_marks_recovery(self) -> None:
        """إعادةُ محاولةٍ حقيقية: نفس العميل، خلال المهلة، وتغطّي المبلغ."""
        data = self._retry(failed_total="100", retry_total="100", gap=timedelta(hours=6))
        assert FailedPaymentRule().evaluate(data).findings == ()

    def test_a_larger_retry_still_counts_as_recovery(self) -> None:
        """و`>=` لا `==`: شحنٌ أُضيف أو صنفٌ ثانٍ لا يُلغي كونه تعافيًا."""
        data = self._retry(failed_total="100", retry_total="130", gap=timedelta(hours=6))
        assert FailedPaymentRule().evaluate(data).findings == ()

    def test_a_smaller_later_order_does_not_erase_the_failed_one(self) -> None:
        """`DET-102` — **طلبٌ بعشرين ريالًا كان يمحو طلبًا بخمسة آلاف.**

        كان شرط التعافي «نفس العميل وطلبٌ لاحق» بلا مقارنة مبلغ، فأيّ شراء
        تالٍ — مهما صغر — يُسقط المتعثّر من الرقم كاملًا. والخطأ **صامت في
        الاتجاه الذي لا يشتكي منه أحد**: رقمٌ أصغر مما وقع، فلا التاجر يراه
        ولا شاشةٌ تُظهره.

        وكان في هذا الملف اختبارٌ **يوثّق العطل ويحرسه**: طلبٌ لاحق بخمسين
        ريالًا يُعافي متعثّرًا بمئة. أُعيد كتابته مع الإصلاح في الالتزام
        نفسه — نفس ما فعله `QA-16` حين صحّح قاعدةً كان اختبارها يثبّت خطأها.
        """
        data = self._retry(failed_total="5000", retry_total="20", gap=timedelta(hours=6))
        finding = FailedPaymentRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("5000"), "SAR")
        assert finding.inputs["recovered_excluded"] == "0"

    def test_a_later_order_beyond_the_recovery_window_is_a_new_purchase(self) -> None:
        """`DET-102`-ب — **ولا حدّ زمنيّ كان يُقيّد «لاحق».**

        والنافذة تصل إلى سنة في باقة برو، فعميلٌ يشتري شهريًّا كان يمحو كل
        طلب تعثّر له فيها. وشراءٌ بعد شهر قرارٌ جديد لا إعادةُ محاولة.
        """
        data = self._retry(failed_total="100", retry_total="100", gap=timedelta(days=30))
        finding = FailedPaymentRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("100"), "SAR")

    def test_the_window_edge_is_inclusive(self) -> None:
        """وحدُّ المهلة نفسه داخلها — وإلا كان الحارس يقيس عددًا لا معنى له."""
        inside = self._retry(
            failed_total="100", retry_total="100", gap=RECOVERY_WINDOW - timedelta(seconds=1)
        )
        assert FailedPaymentRule().evaluate(inside).findings == ()
        outside = self._retry(
            failed_total="100", retry_total="100", gap=RECOVERY_WINDOW + timedelta(seconds=1)
        )
        assert FailedPaymentRule().evaluate(outside).findings != ()

    def test_a_later_purchase_by_another_customer_does_not_mark_recovery(self) -> None:
        data = _dataset(
            orders=(
                _order("FAILED", payment_state=PaymentState.failed, customer_ref="customer-a"),
                _order(
                    "PAID-LATER",
                    grand_total="50",
                    placed_at=AS_OF - timedelta(hours=6),
                    customer_ref="customer-b",
                ),
            ),
            transactions=(
                TransactionView(
                    external_id="T-2",
                    occurred_at=AS_OF,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("50"), "SAR"),
                    order_external_id="PAID-LATER",
                ),
            ),
        )
        finding = FailedPaymentRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("100"), "SAR")

    def test_recovery_candidates_are_indexed_by_customer_not_scanned_whole(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """مرشّحو التعافي **مفهرسون ببصمة العميل** قبل المسح.

        `Dataset` يحمل نافذة الباقة كاملة **بلا سقف صفوف**، ومسحُ كل طلب
        مدفوع لكل متعثّر حاصلُ ضرب: متجرٌ كبير على نافذة سنة يجعل هذه الحلقة
        وحدها دقائق — وهو بالضبط المتجر الذي يدفع أكثر، والكشف يقع اليوم في
        مهمّة عامل تشارك مجمعًا محسوبة ميزانيته (`capacity.md` §٢).

        **والدلالة لا تتغيّر بالفهرسة:** أوّل شرط في `_retries` تطابقُ
        البصمة، والمتعثّر بلا بصمة يُتخطّى قبلها — فمرشّحٌ خارج الدلو لا
        يمكن أن يطابق.

        **ولذلك لا يمسك الارتدادَ اختبارٌ سلوكيّ:** الجواب واحد في الحالتين.
        فيُقاس بالعدّ — كم مرّة سُئل `_retries` — ومسحٌ كامل يقفز به من واحد
        إلى عدد الطلبات المدفوعة كلّها.
        """
        calls = 0
        original = FailedPaymentRule._retries

        def counting(candidate: OrderView, failed: OrderView) -> bool:
            nonlocal calls
            calls += 1
            return original(candidate, failed)

        monkeypatch.setattr(FailedPaymentRule, "_retries", staticmethod(counting))

        failed_at = AS_OF - timedelta(days=200)
        # مرشّحٌ واحد لنفس العميل — **خارج المهلة**، فلا تعافي والنتيجة تبقى.
        same_customer = _order(
            "PAID-SAME-CUSTOMER",
            placed_at=failed_at + timedelta(days=30),
            customer_ref="customer-a",
        )
        others = tuple(
            _order(
                f"PAID-OTHER-{index:02d}",
                placed_at=failed_at + timedelta(days=1),
                customer_ref=f"customer-{index:02d}",
            )
            for index in range(40)
        )
        paid = (same_customer, *others)
        data = _dataset(
            window_from=AS_OF - timedelta(days=365),
            orders=(
                _order(
                    "FAILED",
                    payment_state=PaymentState.failed,
                    placed_at=failed_at,
                    customer_ref="customer-a",
                ),
                *paid,
            ),
            transactions=tuple(
                TransactionView(
                    external_id=f"T-{order.external_id}",
                    occurred_at=order.placed_at,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("100"), "SAR"),
                    order_external_id=order.external_id,
                )
                for order in paid
            ),
        )

        finding = FailedPaymentRule().evaluate(data).findings[0]
        assert finding.amount == Money(Decimal("100"), "SAR")
        # واحدٌ لا واحدٌ وأربعون: الدلو يحمل مرشّح العميل وحده.
        assert calls == 1


class TestFailedPaymentInsufficiency:
    def test_no_amount_when_orders_carry_no_real_totals(self) -> None:
        """طلبات متعثّرة نراها بلا مبالغ ⇒ امتناع معلن لا «صفر ريال متعثّر»."""
        outcome = FailedPaymentRule().evaluate(TestFailedPayment()._data(has_amounts=False))
        assert outcome.findings == ()
        assert outcome.skips[0].reason_key == REASON_AMOUNTS_MISSING

    def test_partial_order_amounts_are_declared_beside_the_available_total(self) -> None:
        """`DET-05` — طلب مسعّر وآخر بلا تفاصيل ينتجان رقمًا جزئيًا معلنًا."""
        data = _dataset(
            orders=(
                _order("A-1", payment_state=PaymentState.failed),
                _order("A-2", payment_state=PaymentState.failed, has_amounts=False),
            )
        )
        outcome = FailedPaymentRule().evaluate(data)
        assert outcome.findings[0].amount == Money(Decimal("100"), "SAR")
        assert REASON_AMOUNTS_MISSING in _reasons(outcome)

    def test_complete_failed_order_amounts_do_not_emit_a_partial_data_skip(self) -> None:
        outcome = FailedPaymentRule().evaluate(TestFailedPayment()._data())
        assert REASON_AMOUNTS_MISSING not in _reasons(outcome)

    def test_the_gap_is_declared_when_recovery_cannot_be_measured(self) -> None:
        """**الشرط الذي وافقتَ عليه:** الرقم يُصدر ويُعلن نقصه.

        بلا مورد المعاملات لا يُستثنى المتعافون، فالرقم حدّ أعلى — ويسافر
        ذلك مع النتيجة إلى اللوحة بدل أن يبقى في تعليق في الكود.
        """
        without = ALL_CAPABILITIES - {str(Capability.transactions_read)}
        finding = (
            FailedPaymentRule()
            .evaluate(TestFailedPayment()._data(capabilities=without))
            .findings[0]
        )
        assert finding.inputs["recovery_measurable"] == "false"
        assert finding.params["limitation_key"] == "finding.limitation.recovery_unmeasured"
        assert finding.params["missing_capability"] == str(Capability.transactions_read)
        # والثقة تنخفض رقمًا، لا نبرةً في نصّ.
        assert finding.confidence_score < Decimal("1.000")

    def test_full_confidence_once_recovery_is_measurable(self) -> None:
        """الحالة الموجبة المقابلة: بلا هذه يمرّ الاختبار أعلاه حتى لو كانت
        الثقة منخفضة **دائمًا**.

        **وكان هذا الاختبار يثبّت عيب `DET-19`** (`QA-16`): كان يمرّ على
        `transactions=()` — أي بلا معاملة واحدة — ويؤكّد ثقةً كاملة. القدرة
        وحدها لم تكن كافية، ولا تزال ليست: **يلزم سجلّ معاملات يمتدّ إلى آخر
        طلب مقروء**، وإلا فحافّة النافذة تخفي كل تعافٍ وقع بعدها.
        """
        covering = TransactionView(
            external_id="T-COVER",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="A-2",
        )
        # نافذة الإعادة (سبعة أيام) منقضية عند لحظة الحكم: لا إعادة محتملة بعدها.
        finding = (
            FailedPaymentRule()
            .evaluate(
                TestFailedPayment()._data(
                    transactions=(covering,), failed_placed_at=AS_OF - timedelta(days=10)
                )
            )
            .findings[0]
        )
        assert finding.inputs["recovery_measurable"] == "true"
        assert finding.params["limitation_key"] == ""
        assert finding.confidence_score == Decimal("1.000")

    def test_a_payment_record_that_stops_before_the_last_order_is_not_measurable(self) -> None:
        """`DET-19` — **الحافّة**: دفعةٌ تصل بعد `window_to` غير موجودة أصلًا.

        طلبٌ فاشل قبل نهاية النافذة بساعة، وآخر معاملة مقروءة أقدم منه: بيننا
        وبين نهاية النافذة فجوةٌ لا نرى فيها شيئًا، وكل تعافٍ وقع فيها غير
        مقيس. فالرقم يبقى حدًّا أعلى **معلنًا**، لا «إيرادًا ضائعًا» بثقة
        `1.000`.

        **والقدرة قائمة هنا** — ولذلك `missing_capability` فارغة: توجيه
        التاجر إلى إذنٍ ممنوح أصلًا يضيّع وقته على سبب ليس السبب.
        """
        stale_payment = TransactionView(
            external_id="T-OLD",
            occurred_at=AS_OF - timedelta(days=3),
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="A-2",
        )
        finding = (
            FailedPaymentRule()
            .evaluate(
                TestFailedPayment()._data(
                    transactions=(stale_payment,),
                    transactions_complete_through=stale_payment.occurred_at,
                )
            )
            .findings[0]
        )
        assert finding.inputs["recovery_measurable"] == "false"
        # القدرة قائمة: النصّ لا يقول «صلاحية غير متاحة».
        assert finding.params["limitation_key"] == "finding.limitation.recovery_partial"
        assert finding.params["missing_capability"] == ""
        assert finding.confidence_score < Decimal("1.000")

    def test_no_failed_order_is_a_measured_zero_not_a_coverage_gap(self) -> None:
        """لا تخطّي معلن: «لا بيانات كافية» لمتجر بلا طلب متعثّر كذبٌ عن التغطية."""
        data = _dataset(orders=(_order("A-1"),))
        outcome = FailedPaymentRule().evaluate(data)
        assert outcome.findings == ()
        assert outcome.skips == ()


class TestNoRuleInfersPaymentFromOrderState:
    """قرار PHASE G يسري على المحرك كله: `paid` لا تُستنتج من حالة الطلب."""

    @pytest.mark.parametrize(
        "state",
        [PaymentState.unknown, PaymentState.pending, PaymentState.cod_pending],
    )
    def test_a_non_failed_order_is_never_evidence_of_payment(self, state: str) -> None:
        data = _dataset(
            orders=(
                _order("A-1", payment_state=PaymentState.failed),
                _order("A-2", payment_state=state),
            )
        )
        finding = FailedPaymentRule().evaluate(data).findings[0]
        # الطلب غير الفاشل **لا يستثني** الفاشل: «ليست فاشلة» ليست دليلًا
        # موجبًا على الدفع.
        assert finding.inputs["recovered_excluded"] == "0"


class TestSettlementEvidenceOutlivesTheReportWindow:
    """تضييق نافذة التقرير **لا يحوّل طلبًا مردودًا إلى خسارة مؤكدة**.

    `order_is_fully_settled` يحكم بالاكتمال من `transactions_complete_through`
    — علامة مزامنة تمتدّ بعد النافذة. فإن قُصَّت المعاملات عند `window_to`
    اختفى ردٌّ وقع بعده، وصار الطلب «مسوّى» وهو مردود، فتُطالِب قاعدة
    الكوبون بخصمه خسارةً **مؤكدة** بثقة كاملة وبلا سطر نقص.

    والدليل يخصّ الطلب لا النافذة، فالنتيجة يجب أن تكون واحدة مهما ضاقت.
    """

    def _data(self, window_to: datetime) -> Dataset:
        placed = EXPIRY + timedelta(days=4)
        order = _order(
            "A-1",
            grand_total="200",
            order_state=OrderState.fulfilled,
            payment_state=PaymentState.paid,
            placed_at=placed,
        )
        return _dataset(
            window_from=EXPIRY,
            window_to=window_to,
            orders=(order,),
            coupons=(
                CouponView(
                    code="WELCOME15",
                    expires_at=EXPIRY,
                    discount_value=Money(Decimal("65"), "SAR"),
                    reported_usage_count=1,
                    observed_usage_count=1,
                ),
            ),
            redemptions=(_redemption("A-1", at=placed),),
            transactions=(
                TransactionView(
                    external_id="T-PAID",
                    occurred_at=placed,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("200"), "SAR"),
                    order_external_id="A-1",
                ),
                TransactionView(
                    external_id="T-REFUND",
                    # قبل `AS_OF` وبعد `window_to` في الحالة الضيّقة: هذا
                    # بالضبط الفراغ الذي كان القصّ يبتلعه.
                    occurred_at=placed + timedelta(days=7),
                    status=TransactionStatus.refunded,
                    amount=Money(Decimal("200"), "SAR"),
                    order_external_id="A-1",
                ),
            ),
            transactions_complete_through=AS_OF,
        )

    @pytest.mark.parametrize("days_after_order", [2, 30])
    def test_a_refunded_order_is_never_claimed_whatever_the_window(
        self, days_after_order: int
    ) -> None:
        window_to = EXPIRY + timedelta(days=4 + days_after_order)

        outcome = ExpiredCouponUseRule().evaluate(self._data(window_to))

        assert outcome.findings == ()
        # الردّ مثبت بسجلّ المعاملات: «قُبل بعد انتهائه بلا خسارة»، لا «دفعٌ لم يثبت»
        # (فحص مستقل، 2026-10-03).
        assert REASON_COUPON_ACCEPTED_AFTER_EXPIRY in {skip.reason_key for skip in outcome.skips}

    def test_a_stale_transaction_watermark_cannot_prove_no_later_refund(self) -> None:
        placed = EXPIRY + timedelta(days=4)
        order = _order(
            "A-1",
            grand_total="200",
            order_state=OrderState.fulfilled,
            payment_state=PaymentState.paid,
            placed_at=placed,
        )
        paid = _paid_transaction(order, at=placed)
        data = _dataset(
            orders=(order,),
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            redemptions=(_redemption("A-1", at=placed),),
            transactions=(paid,),
            # السحب توقّف بعد الدفع لكنه لم يبلغ لحظة التقرير؛ غياب الردّ
            # بين العلامة و`as_of` مجهول، فلا يثبت خسارة مؤكدة.
            transactions_complete_through=placed + timedelta(hours=1),
        )

        outcome = ExpiredCouponUseRule().evaluate(data)

        # غياب الردّ بين العلامة و`as_of` مجهول: تقديرٌ بمدى، لا خسارة مؤكدة (DA-34).
        (finding,) = outcome.findings
        assert finding.category == FindingCategory.estimated_loss


class TestRedemptionFoldingKeepsDistinctEvents:
    """طيّ الصفوف المكرّرة بلا حساسية للحالة **لا يبتلع وقائع مختلفة**.

    مطابقة الكود بلا حساسية للحالة (`DET-23`) تُنشئ صفَّين متطابقَين في كل
    حقل لواقعة واحدة، وطيّهما صحيح. لكن مفتاح طيٍّ بالكود والطلب وحدهما
    يطوي أيضًا **استخدامين حقيقيَّين** على الطلب نفسه بلحظتين ومبلغين —
    فيُنقص العدّ المرصود ويزحزح موضع الحدّ صامتًا، وهو خطأ في اتجاه
    التضخيم أو التقليل بحسب الصفّ الذي ينجو.
    """

    def test_identical_rows_differing_only_in_letter_case_fold_into_one(self) -> None:
        moment = EXPIRY + timedelta(days=2)
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1"),),
            redemptions=(
                _redemption("A-1", code="WELCOME15", at=moment),
                _redemption("A-1", code="welcome15", at=moment),
            ),
        )

        assert len(data.redemptions_of("WELCOME15")) == 1

    def test_two_real_uses_on_one_order_both_survive(self) -> None:
        """لحظتان ومبلغان مختلفان ⇒ واقعتان، مهما تطابق الكود والطلب."""
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(_order("A-1"),),
            redemptions=(
                _redemption("A-1", at=EXPIRY + timedelta(days=2), amount="65"),
                _redemption("A-1", at=EXPIRY + timedelta(days=3), amount="10"),
            ),
        )

        assert len(data.redemptions_of("welcome15")) == 2


class TestMixedCurrencyIsContainedNotFatal:
    """`QA-10` — صفّ بعملة غريبة لا يُسقط تشغيلة الكشف كلها.

    استخدامٌ بمبلغ USD في متجر SAR كان يرفع `CurrencyMismatchError` من أول
    جمع فيتحوّل إلى ٥٠٠ على التشغيلة كلها: صفٌّ واحد معطوب يحجب كل الأرقام
    السليمة. المطلوب: القاعدة التي تصادفه تعلن تخطّيًا بسببه، والبقية تعمل.
    """

    def _mixed_dataset(self) -> Dataset:
        return _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=(
                _order("A-1"),
                _order("F-1", payment_state=PaymentState.failed),
            ),
            redemptions=(
                _redemption("A-1", at=EXPIRY + timedelta(days=2)),
                CouponRedemptionView(
                    coupon_code="WELCOME15",
                    order_external_id="A-1",
                    redeemed_at=EXPIRY + timedelta(days=3),
                    discount_amount=Money(Decimal("10"), "USD"),
                    attribution=DiscountAttribution.exact,
                ),
            ),
        )

    def test_only_the_foreign_row_is_dropped_and_declared(self) -> None:
        """مراجعة مستقل (2026-09-30): الصفّ بالدولار كان يُسقط نتيجة الريال السليمة
        معه. الآن يُسقط وحده ويُعلن عدده، ويبقى الاستخدام بالريال خسارةً مؤكدة."""
        report = DetectionEngine([ExpiredCouponUseRule()]).run(self._mixed_dataset())
        (finding,) = report.findings
        assert finding.amount == Money(Decimal("65"), "SAR")
        skip = next(s for s in report.skips if s.reason_key == REASON_CURRENCY_MIXED)
        assert skip.rule_code == ExpiredCouponUseRule.code
        assert skip.details == {"redemptions": "1"}

    def test_other_rules_keep_working(self) -> None:
        report = DetectionEngine([ExpiredCouponUseRule(), FailedPaymentRule()]).run(
            self._mixed_dataset()
        )
        assert {f.rule_code for f in report.findings} == {
            ExpiredCouponUseRule.code,
            FailedPaymentRule.code,
        }
        assert REASON_CURRENCY_MIXED in {s.reason_key for s in report.skips}


class TestOpenCouponMinUsesFloor:
    """`DET-14` — عتبة صفرية/سالبة لا تُنتج انكشافًا بلا استخدام واحد."""

    def _coupon_without_uses(self, min_uses: int) -> Dataset:
        return _dataset(
            coupons=(CouponView(code="OPEN", expires_at=None, usage_limit=None),),
            settings={
                OpenCouponRule.code: RuleSettings(params={"min_uses": min_uses}),
            },
        )

    @pytest.mark.parametrize("min_uses", [0, -3])
    def test_zero_or_negative_threshold_needs_a_real_use(self, min_uses: int) -> None:
        outcome = OpenCouponRule().evaluate(self._coupon_without_uses(min_uses))
        assert outcome.findings == ()

    def test_one_real_use_still_fires_with_a_zero_threshold(self) -> None:
        """الحالة الموجبة: الأرضية لا ترفع العتبة فوق الواحد الموثَّق."""
        data = _dataset(
            coupons=(CouponView(code="OPEN", expires_at=None, usage_limit=None),),
            orders=(_order("A-1"),),
            redemptions=(_redemption("A-1", code="OPEN", at=AS_OF - timedelta(days=1)),),
            settings={OpenCouponRule.code: RuleSettings(params={"min_uses": 0})},
        )
        outcome = OpenCouponRule().evaluate(data)
        assert [f.subject for f in outcome.findings] == ["OPEN"]


# ══ الأداء: سجلّ الاستخدامات يُمسح مرّة، لا مرّةً لكل كوبون ══════════


class _CountingLog(tuple[CouponRedemptionView, ...]):
    """سجلّ استخدامات **يعدّ كم مرّة مُسح**.

    `tuple` لا غلاف: `Dataset` يعلن `redemptions` صفًّا، وأي نوع آخر يجعل
    الحارس يقيس بنيةً لا تقع في الإنتاج.
    """

    walks: int

    def __new__(cls, rows: tuple[CouponRedemptionView, ...]) -> _CountingLog:
        log = super().__new__(cls, rows)
        log.walks = 0
        return log

    def __iter__(self) -> Iterator[CouponRedemptionView]:
        self.walks += 1
        return super().__iter__()


class TestTheRedemptionLogIsWalkedOnce:
    """`PERF-02` — `redemptions_of` كان **يمسح السجلّ كلّه ويفرزه في كل نداء**.

    وهو يُنادى مرّةً لكل كوبون في أربع قواعد، فالكلفة حاصلُ ضرب:
    `كوبونات × استخدامات`، أربع مرّات. وهو **نفس عيب `PERF-01`** الذي أُصلح
    في `payments.py` وحده — والمُحمِّل بلا سقف صفوف وبلا قصٍّ من بداية
    السجلّ، فالمجموعة تنمو مع **عمر المتجر** لا مع نافذة التقرير.

    مقيس على متجرٍ بخمسين ألف طلب وألفٍ وخمسمئة كوبون: القواعد الأربع
    ٧٫٦ ثانية ⇐ ٠٫٢٤ بعد الفهرسة.

    **ولا يمسك هذا اختبارٌ سلوكيّ:** الجواب واحد قبل وبعد — والدلالة محروسة
    بـ`test_the_order_within_a_code_is_unchanged` أدناه. فالحارس **عدّاد**:
    يُبدَّل السجلّ بعد البناء بواحدٍ يعدّ، ثم تُشغَّل القواعد الأربع ويُتأكَّد
    أنها **لم تمسحه ولا مرّة** — لأن الفهرس بُني في `__post_init__`.
    """

    def _data(self, *, coupons: int, per_coupon: int) -> Dataset:
        codes = [f"C{index:03d}" for index in range(coupons)]
        return _dataset(
            coupons=tuple(
                CouponView(
                    code=code,
                    usage_limit=1,
                    reported_usage_count=per_coupon,
                    observed_usage_count=per_coupon,
                    starts_at=AS_OF - timedelta(days=200),
                    expires_at=AS_OF - timedelta(days=100),
                )
                for code in codes
            ),
            orders=tuple(
                _order(f"O-{code}-{index}", placed_at=AS_OF - timedelta(days=50))
                for code in codes
                for index in range(per_coupon)
            ),
            redemptions=tuple(
                _redemption(
                    f"O-{code}-{index}",
                    code=code,
                    at=AS_OF - timedelta(days=50) + timedelta(seconds=index),
                )
                for code in codes
                for index in range(per_coupon)
            ),
        )

    def test_the_rules_never_rescan_the_log(self) -> None:
        data = self._data(coupons=12, per_coupon=4)
        log = _CountingLog(data.redemptions)
        object.__setattr__(data, "redemptions", log)

        for rule in (
            ExpiredCouponUseRule(),
            EarlyCouponUseRule(),
            CouponLimitBreachRule(),
            OpenCouponRule(),
        ):
            rule.evaluate(data)

        assert log.walks == 0, (
            f"سجلّ الاستخدامات مُسح {log.walks} مرّة أثناء التقييم — "
            "عادت الفهرسة مسحًا، والكلفة صارت حاصلَ ضرب مرّة أخرى"
        )

    def test_the_index_is_built_from_the_whole_log(self) -> None:
        """**بلا هذا يمرّ ما فوقه على فهرسٍ فارغ.** صفرُ مسحات فوق صفر نتائج
        ليس أداءً بل عمًى."""
        data = self._data(coupons=3, per_coupon=2)
        assert [row.order_external_id for row in data.redemptions_of("C001")] == [
            "O-C001-0",
            "O-C001-1",
        ]
        assert data.redemptions_of("LA-WUJUD-LAH") == ()

    def test_the_order_within_a_code_is_unchanged(self) -> None:
        """الترتيب **عقدٌ** لا تفصيل: حكم «ما بعد الحدّ» يقوم عليه.

        فالفهرسة تُقاس بالدلالة أيضًا، لا بالسرعة وحدها.
        """
        early = _redemption("A-2", code="X", at=AS_OF - timedelta(days=9))
        late = _redemption("A-1", code="X", at=AS_OF - timedelta(days=3))
        data = _dataset(redemptions=(late, early))
        assert [row.order_external_id for row in data.redemptions_of("X")] == ["A-2", "A-1"]


class _CountingOrders(tuple[OrderView, ...]):
    """سجلّ طلبات يعدّ مسحاته — نفس بنية `_CountingLog` ولنفس السبب."""

    walks: int

    def __new__(cls, rows: tuple[OrderView, ...]) -> _CountingOrders:
        log = super().__new__(cls, rows)
        log.walks = 0
        return log

    def __iter__(self) -> Iterator[OrderView]:
        self.walks += 1
        return super().__iter__()


class _CountingTransactions(tuple[TransactionView, ...]):
    walks: int

    def __new__(cls, rows: tuple[TransactionView, ...]) -> _CountingTransactions:
        log = super().__new__(cls, rows)
        log.walks = 0
        return log

    def __iter__(self) -> Iterator[TransactionView]:
        self.walks += 1
        return super().__iter__()


class TestSettlementIsAnsweredFromAnIndexNotAScan:
    """`PERF-03` — `order_is_fully_settled` كان يمسح الطلبات **والمعاملات** معًا.

    وهي تُنادى **مرّةً لكل استخدامٍ مخالف** من `_provable`، وذلك مشترك بين
    قواعد الكوبون. فالكلفة حاصل ضرب: `استخداماتٌ مخالفة × (طلبات + معاملات)`.

    **وهذا `PERF-01`/`PERF-02` للمرّة الثالثة**، ولم يمسكه حارساهما: عدّاد
    `PERF-01` على `FailedPaymentRule._retries` وحده، وعدّاد `PERF-02` على سجلّ
    الاستخدامات وحده. **فحارسُ موضعٍ بعينه لا يحرس نمطًا** — ولذلك يقيس هذا
    الحارس **الاطّراد** لا موضعًا: أن العمل لا ينمو مع عدد الفحوص.

    مقيس على ألفٍ وخمسمئة كوبون وخمسين ألف طلب ومثلها معاملة:
    **١٤٫٤٠ ثانية ⇐ ٠٫١٢** للقاعدة الواحدة.

    ودلالتها محروسة باختبار تفاضليّ على ٦٠٠٠ مجموعة عشوائية
    (٢٤٬٠٠٦ فحصًا، صفر اختلاف) شمل **معرّفات خارجية مكرّرة** — وهي وحدها ما
    يفرّق بين «أوّل مطابق» الذي كان و«آخر مطابق» الذي كان سيقع لولا
    `setdefault`.
    """

    _RULES = (
        ExpiredCouponUseRule,
        EarlyCouponUseRule,
        CouponLimitBreachRule,
        OpenCouponRule,
    )

    def _data(self, *, coupons: int) -> Dataset:
        codes = [f"C{index:04d}" for index in range(coupons)]
        return _dataset(
            coupons=tuple(
                CouponView(
                    code=code,
                    usage_limit=None,
                    reported_usage_count=1,
                    observed_usage_count=1,
                    starts_at=AS_OF - timedelta(days=300),
                    expires_at=AS_OF - timedelta(days=100),
                )
                for code in codes
            ),
            orders=tuple(
                _order(f"O-{code}", placed_at=AS_OF - timedelta(days=50)) for code in codes
            ),
            redemptions=tuple(
                _redemption(f"O-{code}", code=code, at=AS_OF - timedelta(days=50)) for code in codes
            ),
        )

    def _walks(self, coupons: int) -> tuple[int, int]:
        data = self._data(coupons=coupons)
        orders = _CountingOrders(data.orders)
        transactions = _CountingTransactions(data.transactions)
        object.__setattr__(data, "orders", orders)
        object.__setattr__(data, "transactions", transactions)
        for rule in self._RULES:
            rule().evaluate(data)
        return orders.walks, transactions.walks

    def test_the_transaction_log_is_never_walked_during_evaluation(self) -> None:
        _, transactions = self._walks(coupons=8)
        assert transactions == 0, (
            f"سجلّ المعاملات مُسح {transactions} مرّة أثناء التقييم — "
            "عاد فحص التسوية مسحًا كاملًا، والكلفة حاصلُ ضرب مرّة أخرى"
        )

    def test_the_work_does_not_grow_with_the_number_of_settlement_checks(self) -> None:
        """**الاطّراد هو الادّعاء، لا رقمٌ بعينه.**

        `orders_by_external_id()` تبني قاموسها مرّةً لكل قاعدة، وذلك مسحٌ خطّي
        مقصود ولم يكن العيب قط. والعيب أن يتضاعف العمل بتضاعف الفحوص — فيُقاس
        بمقارنة حجمين لا بتثبيت عدد.
        """
        small_orders, small_txns = self._walks(coupons=8)
        large_orders, large_txns = self._walks(coupons=64)

        assert (small_orders, small_txns) == (large_orders, large_txns), (
            f"ثمانية كوبونات ⇒ {small_orders} مسحة طلبات و{small_txns} معاملات، "
            f"وأربعة وستون ⇒ {large_orders} و{large_txns}: العمل ينمو مع عدد "
            "الفحوص، فالكلفة عادت حاصلَ ضرب"
        )

    def test_the_index_answers_what_the_scan_answered(self) -> None:
        """**بلا هذا يمرّ ما فوقه على فهرسٍ فارغ** — صفرُ مسحات فوق صفر عمل.

        و`MISSING` معرّفٌ لا طلب له: الجواب `False` لا `KeyError`.
        """
        data = self._data(coupons=3)
        assert data.order_is_fully_settled("O-C0001") is True
        assert data.order_is_fully_settled("MISSING") is False

    def test_an_incomplete_transaction_history_never_proves_settlement(self) -> None:
        """دفعةٌ ظاهرة بلا علامة اكتمال قد يتبعها ردّ لم يصلنا بعد."""
        data = self._data(coupons=1)
        object.__setattr__(data, "transactions_complete_through", None)

        assert data.order_is_fully_settled("O-C0001") is False

    def test_coverage_must_reach_the_order_it_is_proving(self) -> None:
        data = self._data(coupons=1)
        order = data.orders[0]
        object.__setattr__(
            data,
            "transactions_complete_through",
            order.placed_at - timedelta(seconds=1),
        )

        assert data.order_is_fully_settled("O-C0001") is False

    def test_the_first_matching_order_still_wins(self) -> None:
        """السلوك الذي كان لـ`next()` حرفيًّا — والفرق لا يظهر إلا على تكرار.

        الأول بلا مبالغ فالجواب `False`؛ ولو فاز الآخر لصار `True`.
        """
        blind = _order("DUP", has_amounts=False)
        priced = _order("DUP", grand_total="100")
        data = _dataset(
            orders=(blind, priced),
            transactions=(
                TransactionView(
                    external_id="T-DUP",
                    occurred_at=AS_OF,
                    status=TransactionStatus.paid,
                    amount=Money(Decimal("100"), "SAR"),
                    order_external_id="DUP",
                ),
            ),
        )
        assert data.order_is_fully_settled("DUP") is False


# ── حملة الإنذار الكاذب 2026-09-28 ─────────────────────────────────
# ثلاث حالات أنتجت «خسارة مؤكدة» أو «انكشافًا قائمًا» على استخدام سمحت به المنصة
# نفسها. كل حالة هنا مع مقابلها الموجب: حارسٌ يمنع كل شيء يمرّ من السالب وحده.

RIYADH = timezone(timedelta(hours=3))


class TestTheExpiryDayIsValid:
    """المنصة تُرسل تاريخ الانتهاء بمنتصف الليل؛ التاجر اختار **يومًا**."""

    EXPIRY_DAY = datetime(2026, 8, 10, 0, 0, tzinfo=RIYADH)

    def _run(self, used_at: datetime) -> tuple[str, ...]:
        data = _dataset(
            coupons=(
                CouponView(
                    code="DAY",
                    expires_at=self.EXPIRY_DAY,
                    reported_usage_count=1,
                    observed_usage_count=1,
                ),
            ),
            orders=(_order("D-1", placed_at=used_at),),
            redemptions=(_redemption("D-1", code="DAY", at=used_at),),
        )
        return tuple(f.rule_code for f in ExpiredCouponUseRule().evaluate(data).findings)

    def test_a_use_during_the_expiry_day_is_not_a_loss(self) -> None:
        assert self._run(self.EXPIRY_DAY + timedelta(hours=23, minutes=59)) == ()

    def test_a_use_the_next_day_is_a_loss(self) -> None:
        assert self._run(self.EXPIRY_DAY + timedelta(days=1)) == (ExpiredCouponUseRule.code,)

    def test_an_explicit_expiry_time_is_read_as_given(self) -> None:
        """وقتٌ صريح غير منتصف الليل حدٌّ كما هو، لا يُمدّ إلى نهاية اليوم."""
        explicit = datetime(2026, 8, 10, 15, 0, tzinfo=RIYADH)
        data = _dataset(
            coupons=(
                CouponView(
                    code="T", expires_at=explicit, reported_usage_count=1, observed_usage_count=1
                ),
            ),
            orders=(_order("T-1", placed_at=explicit + timedelta(hours=1)),),
            redemptions=(_redemption("T-1", code="T", at=explicit + timedelta(hours=1)),),
        )
        assert len(ExpiredCouponUseRule().evaluate(data).findings) == 1


class TestACancelledOrderDoesNotTakeASlotInTheLimit:
    """طلبٌ ملغى بين الاستخدامات لا يدفع التالي فوق الحدّ."""

    def _run(self, middle_state: str) -> tuple[str, ...]:
        start = AS_OF - timedelta(days=5)
        orders = (
            _order("L-1", placed_at=start),
            _order("L-2", placed_at=start + timedelta(hours=1), order_state=middle_state),
            _order("L-3", placed_at=start + timedelta(hours=2)),
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="LIM", usage_limit=2, reported_usage_count=3, observed_usage_count=3
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="LIM", at=order.placed_at) for order in orders
            ),
        )
        return tuple(
            str(row.ref_external_id)
            for finding in CouponLimitBreachRule().evaluate(data).findings
            for row in finding.evidence
            if row.reason_key == "evidence.coupon.beyond_limit"
        )

    def test_three_live_orders_over_a_limit_of_two_is_a_breach(self) -> None:
        assert self._run(OrderState.unknown) == ("L-3",)

    @pytest.mark.parametrize("state", [OrderState.cancelled, OrderState.refunded])
    def test_a_released_order_frees_its_slot(self, state: str) -> None:
        assert self._run(state) == ()


class TestAnExpiredOpenCouponIsNoLongerExposure:
    """«قد يزيد ما دام مفعّلًا» لا يصحّ على كوبون لم يعد يُستخدم."""

    def _run(self, expires_at: datetime | None) -> int:
        used = AS_OF - timedelta(days=40)
        data = _dataset(
            window_from=AS_OF - timedelta(days=90),
            coupons=(
                CouponView(
                    code="OPEN",
                    expires_at=expires_at,
                    reported_usage_count=1,
                    observed_usage_count=1,
                ),
            ),
            orders=(_order("O-1", placed_at=used),),
            redemptions=(_redemption("O-1", code="OPEN", at=used),),
        )
        return len(OpenCouponRule().evaluate(data).findings)

    def test_an_open_coupon_without_expiry_is_exposure(self) -> None:
        assert self._run(None) == 1

    def test_an_open_coupon_still_valid_is_exposure(self) -> None:
        assert self._run(AS_OF + timedelta(days=10)) == 1

    def test_an_expired_open_coupon_is_not_exposure(self) -> None:
        assert self._run(AS_OF - timedelta(days=30)) == 0

    def test_an_open_coupon_used_after_its_expiry_stays_exposure(self) -> None:
        """استُخدم بعد انتهائه ⇒ التاريخ لا يوقفه، والانكشاف قائم."""
        expiry = AS_OF - timedelta(days=30)
        used = expiry + timedelta(days=5)
        data = _dataset(
            window_from=AS_OF - timedelta(days=90),
            coupons=(
                CouponView(
                    code="OPEN", expires_at=expiry, reported_usage_count=1, observed_usage_count=1
                ),
            ),
            orders=(_order("O-2", placed_at=used),),
            redemptions=(_redemption("O-2", code="OPEN", at=used),),
        )
        assert len(OpenCouponRule().evaluate(data).findings) == 1


class TestASwitchedOffOpenCouponIsNotExposure:
    """كوبونٌ أوقفه التاجر في المنصة لم يعد «متاحًا»؛ والحالة المجهولة تبقى كما كانت."""

    def _run(self, status: str) -> int:
        used = AS_OF - timedelta(days=5)
        data = _dataset(
            coupons=(
                CouponView(
                    code="OFF", status=status, reported_usage_count=1, observed_usage_count=1
                ),
            ),
            orders=(_order("S-1", placed_at=used),),
            redemptions=(_redemption("S-1", code="OFF", at=used),),
        )
        return len(OpenCouponRule().evaluate(data).findings)

    @pytest.mark.parametrize("status", ["active", "ACTIVE", ""])
    def test_an_active_or_unknown_coupon_is_exposure(self, status: str) -> None:
        assert self._run(status) == 1

    def test_a_switched_off_coupon_is_not_exposure(self) -> None:
        assert self._run("inactive") == 0


# ══ حملة التدقيق الثالثة (2026-09-29): إنذارات كاذبة وأصفار بلا مال ═══════


class TestAuditRoundThreeCouponFixes:
    """كل صنف هنا خطأٌ أكّده ثلاثة مدقّقين مستقلّين وأعاد أحدهم إنتاجه."""

    def _limit_data(self, **kwargs: object) -> Dataset:
        base: dict[str, object] = {
            "coupons": (
                CouponView(
                    code="LIM2", usage_limit=2, reported_usage_count=3, observed_usage_count=3
                ),
            ),
        }
        base.update(kwargs)
        return _dataset(**base)

    def test_a_cancelled_order_before_the_window_takes_no_slot(self) -> None:
        """نفس الوقائع بنافذة ٣٦٥ يومًا و٩٠ يومًا تعطي النتيجة نفسها: لا تجاوز."""
        early = AS_OF - timedelta(days=100)
        orders = (
            _order("U-1", placed_at=early),
            _order("U-2", placed_at=early + timedelta(days=1), order_state=OrderState.cancelled),
            _order("U-3", placed_at=AS_OF - timedelta(days=3)),
        )
        redemptions = tuple(
            _redemption(order.external_id, code="LIM2", at=order.placed_at, amount="50")
            for order in orders
        )
        states = {order.external_id: (order.order_state, order.payment_state) for order in orders}
        results = []
        for days in (365, 90):
            data = self._limit_data(
                orders=orders,
                redemptions=redemptions,
                window_from=AS_OF - timedelta(days=days),
                redemption_order_states=states,
            )
            results.append(CouponLimitBreachRule().evaluate(data).findings)
        assert results == [(), ()]

    def test_a_failed_payment_takes_no_slot_so_the_paid_retry_is_within_the_limit(
        self,
    ) -> None:
        start = AS_OF - timedelta(days=2)
        orders = (
            _order("F-1", placed_at=start, payment_state=PaymentState.failed),
            _order("P-2", placed_at=start + timedelta(minutes=10)),
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE", usage_limit=1, reported_usage_count=2, observed_usage_count=2
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="ONE", at=order.placed_at) for order in orders
            ),
        )
        assert CouponLimitBreachRule().evaluate(data).findings == ()

    def test_a_shipping_only_coupon_is_declared_not_a_zero_riyal_loss(self) -> None:
        orders = tuple(
            _order(f"S-{index}", placed_at=AS_OF - timedelta(days=3, hours=index))
            for index in range(3)
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="FREESHIP",
                    usage_limit=1,
                    reported_usage_count=3,
                    observed_usage_count=3,
                    expires_at=EXPIRY,
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="FREESHIP", at=order.placed_at, amount="0")
                for order in orders
            ),
        )
        for rule in (CouponLimitBreachRule(), ExpiredCouponUseRule(), OpenCouponRule()):
            assert rule.evaluate(data).findings == (), rule.code
        # الاستخدامات كلها بعد الانتهاء: لا تحتلّ موضعًا في الحدّ (الفحص النهائي)،
        # فتُعلن عند قاعدة الانتهاء التي هي صاحبتها.
        reasons = {skip.reason_key for skip in ExpiredCouponUseRule().evaluate(data).skips}
        assert "detection.skip.coupon_cost_shipping_only" in reasons

    def test_open_coupon_exposure_ignores_cancelled_and_unpaid_orders(self) -> None:
        orders = (
            _order("C-1", order_state=OrderState.cancelled),
            _order("C-2", order_state=OrderState.refunded),
            _order("C-3", payment_state=PaymentState.failed),
            _order("OK-4"),
        )
        data = _dataset(
            coupons=(CouponView(code="OPEN", reported_usage_count=4, observed_usage_count=4),),
            orders=orders,
            redemptions=tuple(
                _redemption(
                    order.external_id, code="OPEN", at=AS_OF - timedelta(days=1), amount="40"
                )
                for order in orders
            ),
        )
        (finding,) = OpenCouponRule().evaluate(data).findings
        assert finding.amount == Money(Decimal("40"), "SAR")
        assert finding.inputs["redemptions"] == "1"

    def test_open_coupon_rule_declares_a_zero_limit_instead_of_dropping_it(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="ZERO", usage_limit=0, reported_usage_count=1, observed_usage_count=1
                ),
            ),
            orders=(_order("Z-1"),),
            redemptions=(_redemption("Z-1", code="ZERO", at=AS_OF - timedelta(days=1)),),
        )
        outcome = OpenCouponRule().evaluate(data)
        assert outcome.findings == ()
        assert {skip.reason_key for skip in outcome.skips} == {
            "detection.skip.coupon_usage_limit_unusable"
        }

    def test_limit_breach_does_not_point_to_an_expired_finding_that_was_not_produced(
        self,
    ) -> None:
        """استخدامٌ بعد الانتهاء على طلب لم تثبت تسويته لا تُنتج له قاعدة الانتهاء نتيجة."""
        expiry = datetime(2026, 8, 5, 0, 0, tzinfo=timezone(timedelta(hours=3)))
        orders = (
            _order("A-1", placed_at=datetime(2026, 8, 1, 9, tzinfo=UTC)),
            _order("A-2", placed_at=datetime(2026, 8, 3, 9, tzinfo=UTC)),
            _order("A-3", placed_at=datetime(2026, 8, 10, 9, tzinfo=UTC)),
        )
        redemptions = tuple(
            _redemption(order.external_id, code="LIM", at=order.placed_at, amount="10")
            for order in orders
        )
        paid = tuple(_paid_transaction(order) for order in orders[:2])
        data = _dataset(
            coupons=(
                CouponView(
                    code="LIM",
                    usage_limit=1,
                    reported_usage_count=3,
                    observed_usage_count=3,
                    expires_at=expiry,
                ),
            ),
            orders=orders,
            redemptions=redemptions,
            transactions=paid,
        )
        # بعد الانتهاء وبلا دفعٍ مثبت: تقديرٌ لا خسارة مؤكدة (DA-34)، فلا يُحال إليه.
        assert {f.category for f in ExpiredCouponUseRule().evaluate(data).findings} == {
            FindingCategory.estimated_loss
        }
        (finding,) = CouponLimitBreachRule().evaluate(data).findings
        assert finding.inputs["counted_by_expired_use"] == "0"
        assert finding.amount == Money(Decimal("10"), "SAR")

    def test_inferred_cost_ignores_zero_amount_free_shipping_rows(self) -> None:
        free_shipping = OrderDiscountView(
            source=DiscountSource.unknown,
            attribution=DiscountAttribution.inferred,
            code=None,
            label="شحن مجاني",
            amount=Money(Decimal("0"), "SAR"),
            shipping_amount=Money(Decimal("25"), "SAR"),
        )
        real = OrderDiscountView(
            source=DiscountSource.unknown,
            attribution=DiscountAttribution.inferred,
            code=None,
            label="خصم",
            amount=Money(Decimal("30"), "SAR"),
            shipping_amount=Money(Decimal("0"), "SAR"),
        )
        orders = (
            _order("D-1", discounts=(free_shipping,)),
            _order("D-2", discounts=(free_shipping,)),
            _order("D-3", discounts=(real,)),
        )
        data = _dataset(orders=orders, transactions=tuple(_paid_transaction(o) for o in orders))
        (finding,) = InferredDiscountCostRule().evaluate(data).findings
        assert finding.amount == Money(Decimal("30"), "SAR")
        assert finding.affected_orders_count == 1
        assert finding.inputs["discounts"] == "1"


class TestAuditRoundThreeFailedPaymentFixes:
    """الدفع المتعثّر: لا «إيراد لم يُحصَّل» بثقة كاملة على ما لا نراه، ولا مضاعفة."""

    def _covering(self) -> TransactionView:
        return TransactionView(
            external_id="T-COVER",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="OTHER",
        )

    def test_a_later_order_the_log_cannot_prove_makes_recovery_unmeasured(self) -> None:
        """عميلٌ تعثّر دفعه ثم أعاد الطلب ودفع عند الاستلام: السجل لا يرى دفعه."""
        failed_at = AS_OF - timedelta(days=2)
        data = _dataset(
            orders=(
                _order(
                    "F-1",
                    payment_state=PaymentState.failed,
                    placed_at=failed_at,
                    grand_total="500",
                    customer_ref="c1",
                ),
                _order(
                    "R-2",
                    payment_state=PaymentState.cod_pending,
                    placed_at=failed_at + timedelta(hours=1),
                    grand_total="500",
                    customer_ref="c1",
                ),
            ),
            transactions=(self._covering(),),
        )
        (finding,) = FailedPaymentRule().evaluate(data).findings
        assert finding.inputs["recovery_measurable"] == "false"
        assert finding.params["limitation_key"] == "finding.limitation.recovery_partial"
        assert finding.confidence_score < Decimal("1.000")

    def test_an_unpriced_later_order_also_makes_recovery_unmeasured(self) -> None:
        failed_at = AS_OF - timedelta(days=2)
        data = _dataset(
            orders=(
                _order(
                    "F-1", payment_state=PaymentState.failed, placed_at=failed_at, customer_ref="c1"
                ),
                _order(
                    "R-2",
                    placed_at=failed_at + timedelta(minutes=20),
                    customer_ref="c1",
                    has_amounts=False,
                ),
            ),
            transactions=(self._covering(),),
        )
        (finding,) = FailedPaymentRule().evaluate(data).findings
        assert finding.inputs["recovery_measurable"] == "false"

    def test_repeated_failed_attempts_on_one_cart_count_once(self) -> None:
        start = AS_OF - timedelta(days=2)
        orders = tuple(
            _order(
                f"F-{index}",
                payment_state=PaymentState.failed,
                placed_at=start + timedelta(minutes=2 * index),
                grand_total="500",
                customer_ref="c1",
            )
            for index in range(3)
        )
        data = _dataset(orders=orders, transactions=(self._covering(),))
        (finding,) = FailedPaymentRule().evaluate(data).findings
        assert finding.amount == Money(Decimal("500"), "SAR")
        assert finding.inputs["repeat_attempts_excluded"] == "2"
        assert finding.affected_orders_count == 1
        assert sum(row.amount.amount for row in finding.evidence if row.amount) == Decimal("500")

    def test_failures_weeks_apart_are_separate_attempts(self) -> None:
        orders = (
            _order(
                "F-1",
                payment_state=PaymentState.failed,
                placed_at=AS_OF - timedelta(days=20),
                grand_total="300",
                customer_ref="c1",
            ),
            _order(
                "F-2",
                payment_state=PaymentState.failed,
                placed_at=AS_OF - timedelta(days=2),
                grand_total="200",
                customer_ref="c1",
            ),
        )
        data = _dataset(orders=orders, transactions=(self._covering(),))
        (finding,) = FailedPaymentRule().evaluate(data).findings
        assert finding.amount == Money(Decimal("500"), "SAR")
        assert finding.inputs["repeat_attempts_excluded"] == "0"


class TestAuditRoundThreeNegativeStockFixes:
    """المخزون السالب: المتغيّر يُرى، وحكم التاجر لا يغطّي منتجًا لم يره."""

    def test_a_negative_variant_is_seen_behind_a_positive_product_total(self) -> None:
        product = ProductView(
            external_id="P-1",
            price=Money(Decimal("100"), "SAR"),
            quantity=2,
            variants=(
                VariantView(external_id="S", price=Money(Decimal("120"), "SAR"), quantity=-3),
                VariantView(external_id="M", price=Money(Decimal("120"), "SAR"), quantity=5),
            ),
        )
        (finding,) = NegativeStockRule().evaluate(_dataset(products=(product,))).findings
        assert finding.amount == Money(Decimal("360"), "SAR")
        assert finding.inputs["items"] == "1"

    def test_a_variant_without_its_own_price_is_reported_not_priced(self) -> None:
        product = ProductView(
            external_id="P-1",
            price=Money(Decimal("50"), "SAR"),
            quantity=-1,
            variants=(VariantView(external_id="S", quantity=-1),),
        )
        outcome = NegativeStockRule().evaluate(_dataset(products=(product,)))
        # قرار (2026-10-04): المقاس قد يختلف سعره، فلا يُستعار سعر الأب
        # (كان يعطي 50). يُعلن المنتج بلا مبلغ، ولا يُحسب مجموع المنتج بدله.
        assert outcome.findings == ()
        assert outcome.skips[0].details["products"] == "P-1"

    def test_a_different_set_of_products_is_a_different_finding(self) -> None:
        def run(*ids: str) -> str:
            products = tuple(
                ProductView(external_id=pid, price=Money(Decimal("10"), "SAR"), quantity=-1)
                for pid in ids
            )
            (finding,) = NegativeStockRule().evaluate(_dataset(products=products)).findings
            return finding.fingerprint

        assert run("P1") != run("P9")
        assert run("P1", "P9") == run("P9", "P1")


class TestCashOnDeliveryStillCountsTowardTheLimit:
    """`cod_pending` طريقة دفع لا واقعة: طلب الاستلام المقبوض يبقى يستهلك الحدّ."""

    def test_delivered_cod_uses_take_their_slots(self) -> None:
        start = AS_OF - timedelta(days=5)
        orders = (
            _order("K-1", placed_at=start, payment_state=PaymentState.cod_pending),
            _order(
                "K-2",
                placed_at=start + timedelta(hours=1),
                payment_state=PaymentState.cod_pending,
            ),
            _order("B-3", placed_at=start + timedelta(hours=2)),
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="LIM", usage_limit=2, reported_usage_count=3, observed_usage_count=3
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="LIM", at=order.placed_at) for order in orders
            ),
        )
        (finding,) = CouponLimitBreachRule().evaluate(data).findings
        assert [row.ref_external_id for row in finding.evidence][-1] == "B-3"


class TestCouponIdentity:
    """كودٌ يُعاد استعماله لكوبون جديد لا يُحاكِم حملةً محذوفة على شروطه."""

    def test_case_variants_with_different_terms_are_declared_not_judged(self) -> None:
        old = CouponView(
            code="Welcome",
            expires_at=datetime(2026, 6, 30, tzinfo=UTC),
            reported_usage_count=2,
            observed_usage_count=2,
        )
        new = CouponView(
            code="WELCOME",
            starts_at=datetime(2026, 8, 1, tzinfo=UTC),
            expires_at=datetime(2026, 8, 30, tzinfo=UTC),
            reported_usage_count=2,
            observed_usage_count=2,
        )
        orders = (_order("N-1", placed_at=AS_OF - timedelta(days=5)),)
        data = _dataset(
            coupons=(old, new),
            orders=orders,
            redemptions=(_redemption("N-1", code="WELCOME", at=orders[0].placed_at),),
        )
        # قاعدة البداية لا تنطبق هنا: الصفّ المحفوظ هو القديم بلا تاريخ بداية.
        for rule in (ExpiredCouponUseRule(), OpenCouponRule()):
            outcome = rule.evaluate(data)
            assert outcome.findings == (), rule.code
            assert "detection.skip.coupon_identity_ambiguous" in {
                skip.reason_key for skip in outcome.skips
            }

    def test_identical_case_variants_are_one_coupon(self) -> None:
        terms = {"expires_at": EXPIRY, "reported_usage_count": 1, "observed_usage_count": 1}
        orders = (_order("E-1", placed_at=EXPIRY + timedelta(days=2)),)
        data = _dataset(
            coupons=(CouponView(code="Save", **terms), CouponView(code="SAVE", **terms)),  # type: ignore[arg-type]
            orders=orders,
            redemptions=(_redemption("E-1", code="SAVE", at=orders[0].placed_at),),
        )
        assert len(ExpiredCouponUseRule().evaluate(data).findings) == 1


class TestIndependentReviewFindings:
    """ملاحظات مراجعة مستقلةة (2026-09-30)، كلٌّ مثبت باختبار."""

    def _covering(self) -> TransactionView:
        return TransactionView(
            external_id="T-COVER",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="OTHER",
        )

    def test_one_paid_order_recovers_one_attempt_only(self) -> None:
        """سلّتان مختلفتان (بفارق أكثر من أسبوع) وشراءٌ مدفوع واحد بعد الثانية."""
        first = AS_OF - timedelta(days=12)
        second = AS_OF - timedelta(days=3)
        paid = _order("P-3", placed_at=second + timedelta(hours=1), customer_ref="c1")
        data = _dataset(
            orders=(
                _order(
                    "F-1", payment_state=PaymentState.failed, placed_at=first, customer_ref="c1"
                ),
                _order(
                    "F-2", payment_state=PaymentState.failed, placed_at=second, customer_ref="c1"
                ),
                paid,
            ),
            transactions=(self._covering(), _paid_transaction(paid, at=paid.placed_at)),
        )
        (finding,) = FailedPaymentRule().evaluate(data).findings
        # الأولى خارج أسبوع الشراء فلا تتعافى به أصلًا، والثانية تعافت.
        assert [row.ref_external_id for row in finding.evidence] == ["F-1"]

    def test_a_paid_order_is_not_spent_twice_inside_one_week(self) -> None:
        """سلّتان متعثّرتان يقع شراءٌ مدفوع واحد داخل أسبوع كلٍّ منهما: يُعافي واحدة."""
        start = AS_OF - timedelta(days=14)
        paid = _order("P-3", placed_at=start + timedelta(days=7, hours=2), customer_ref="c1")
        failed = (
            _order("F-1", payment_state=PaymentState.failed, placed_at=start, customer_ref="c1"),
            _order(
                "F-1B",
                payment_state=PaymentState.failed,
                placed_at=start + timedelta(days=6),
                customer_ref="c1",
            ),
            _order(
                "F-2",
                payment_state=PaymentState.failed,
                placed_at=start + timedelta(days=7, hours=1),
                customer_ref="c1",
            ),
        )
        data = _dataset(
            orders=(*failed, paid),
            transactions=(self._covering(), _paid_transaction(paid, at=paid.placed_at)),
        )
        (finding,) = FailedPaymentRule().evaluate(data).findings
        # كانت الثلاثة كلها «متعافية» بالشراء نفسه.
        assert [row.ref_external_id for row in finding.evidence] == ["F-2"]

    def test_new_failed_orders_are_a_new_finding(self) -> None:
        def fingerprint(*ids: str) -> str:
            orders = tuple(
                _order(pid, payment_state=PaymentState.failed, customer_ref=pid) for pid in ids
            )
            data = _dataset(orders=orders, transactions=(self._covering(),))
            (finding,) = FailedPaymentRule().evaluate(data).findings
            return finding.fingerprint

        assert fingerprint("F-1") != fingerprint("F-1", "F-9")

    def test_a_window_ending_before_the_verdict_hides_retries(self) -> None:
        window_to = AS_OF - timedelta(days=2)
        data = _dataset(
            orders=(
                _order(
                    "F-1",
                    payment_state=PaymentState.failed,
                    placed_at=window_to - timedelta(hours=1),
                    customer_ref="c1",
                ),
            ),
            window_to=window_to,
            transactions=(self._covering(),),
            transactions_complete_through=AS_OF,
        )
        (finding,) = FailedPaymentRule().evaluate(data).findings
        assert finding.inputs["recovery_measurable"] == "false"

    def test_the_expired_formula_carries_the_effective_expiry(self) -> None:
        orders = (_order("E-1", placed_at=EXPIRY + timedelta(days=2)),)
        data = _dataset(
            coupons=(CouponView(code="WELCOME15", expires_at=EXPIRY),),
            orders=orders,
            redemptions=(_redemption("E-1", at=orders[0].placed_at),),
        )
        (finding,) = ExpiredCouponUseRule().evaluate(data).findings
        assert finding.inputs["effective_expiry"]
        assert "effective expiry" in finding.formula


class TestRemainingKnownDefects:
    """آخر ما بقي من حملة التدقيق الثالثة (2026-09-30)."""

    def test_a_negative_product_without_a_price_is_declared_not_zero(self) -> None:
        products = (
            ProductView(external_id="FREE", quantity=-2),
            ProductView(external_id="P-1", price=Money(Decimal("10"), "SAR"), quantity=-1),
        )
        outcome = NegativeStockRule().evaluate(_dataset(products=products))
        (finding,) = outcome.findings
        assert finding.amount == Money(Decimal("10"), "SAR")
        assert {skip.reason_key for skip in outcome.skips} == {
            "detection.skip.product_price_missing"
        }

    def test_limit_history_is_complete_by_the_paid_count(self) -> None:
        """المنصة تعدّ المدفوع (V-30): ملغى + مدفوعان، والعدّاد ٢ ⇒ السجلّ مكتمل والتجاوز يُرى."""
        start = AS_OF - timedelta(days=4)
        orders = (
            _order("P-1", placed_at=start),
            _order("C-2", placed_at=start + timedelta(hours=1), order_state=OrderState.cancelled),
            _order("P-3", placed_at=start + timedelta(hours=2)),
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE", usage_limit=1, reported_usage_count=2, observed_usage_count=3
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="ONE", at=order.placed_at) for order in orders
            ),
        )
        (finding,) = CouponLimitBreachRule().evaluate(data).findings
        assert [row.ref_external_id for row in finding.evidence][-1] == "P-3"

    def test_an_unseen_paid_use_makes_the_history_incomplete(self) -> None:
        """استخدامٌ مدفوع قبل السحب لا نراه + ملغى نراه: العدّادان يتساويان صدفةً قديمًا."""
        start = AS_OF - timedelta(days=4)
        orders = (
            _order("C-1", placed_at=start, order_state=OrderState.cancelled),
            _order("P-2", placed_at=start + timedelta(hours=1)),
        )
        data = _dataset(
            coupons=(
                CouponView(
                    code="ONE", usage_limit=1, reported_usage_count=2, observed_usage_count=2
                ),
            ),
            orders=orders,
            redemptions=tuple(
                _redemption(order.external_id, code="ONE", at=order.placed_at) for order in orders
            ),
        )
        outcome = CouponLimitBreachRule().evaluate(data)
        assert outcome.findings == ()
        assert REASON_USAGE_HISTORY_INCOMPLETE in {skip.reason_key for skip in outcome.skips}


class TestAnIllegitimateUseTakesNoLimitSlot:
    """تجاوزٌ واحد لا يُحتسب مرتين خسارةً مؤكَّدة (حملة التدقيق الرابعة).

    ما يتجاوز حدّ عميله، أو تطالب به قاعدتا التاريخ، كان يبقى في تسلسل الحدّ العام
    فيدفع استخدامًا مشروعًا لاحقًا خارج الحدّ. والمجموع كان يتغيّر بترتيب العملاء.
    """

    def _data(self, customers: tuple[str, str, str]) -> Dataset:
        amounts = ("10", "20", "30")
        return _dataset(
            coupons=(
                CouponView(
                    code="DUAL",
                    usage_limit=2,
                    usage_limit_per_customer=1,
                    reported_usage_count=3,
                    observed_usage_count=3,
                ),
            ),
            orders=tuple(_order(f"O{i}") for i in range(3)),
            redemptions=tuple(
                _redemption(
                    f"O{i}",
                    code="DUAL",
                    at=AS_OF - timedelta(days=5 - i),
                    amount=amounts[i],
                    customer_ref=customers[i],
                )
                for i in range(3)
            ),
        )

    def test_one_excess_use_is_claimed_once_whatever_the_customer_order(self) -> None:
        first = DetectionEngine([CouponLimitBreachRule()]).run(self._data(("c1", "c1", "c2")))
        second = DetectionEngine([CouponLimitBreachRule()]).run(self._data(("c2", "c1", "c1")))
        assert first.actual_loss == Money(Decimal("20"), "SAR")
        assert second.actual_loss == Money(Decimal("30"), "SAR")
        assert len(first.findings) == len(second.findings) == 1


class TestFailedPaymentRecoveryNotYetMeasurable:
    """ثلاث حالات لا يُجزم فيها بعدم التعافي، والمبلغ باقٍ (حملة التدقيق الرابعة)."""

    def _covering(self) -> TransactionView:
        return TransactionView(
            external_id="T-COVER",
            occurred_at=AS_OF,
            status=TransactionStatus.paid,
            amount=Money(Decimal("1"), "SAR"),
            order_external_id="A-2",
        )

    def _finding(
        self, *orders: OrderView, transactions: tuple[TransactionView, ...] = ()
    ) -> DetectionFinding:
        data = _dataset(
            orders=(*orders, _order("A-2", payment_state=PaymentState.cod_pending)),
            transactions=(self._covering(), *transactions),
            capabilities=ALL_CAPABILITIES,
        )
        return FailedPaymentRule().evaluate(data).findings[0]

    def test_a_failure_whose_retry_window_is_still_open(self) -> None:
        finding = self._finding(
            _order(
                "F",
                payment_state=PaymentState.failed,
                customer_ref="c1",
                placed_at=AS_OF - timedelta(minutes=10),
            )
        )
        assert finding.amount == Money(Decimal("100"), "SAR")
        # السبب الوحيد أن الأسبوع لم ينقضِ: نصٌّ يقول إن العميل قد يعود (G09).
        assert finding.params["limitation_key"] == "finding.limitation.recovery_window_open"
        assert finding.confidence_score < Decimal("1.000")

    def test_a_paid_transaction_for_an_order_we_do_not_have_yet(self) -> None:
        failed_at = AS_OF - timedelta(days=10)
        orphan = TransactionView(
            external_id="T-R",
            occurred_at=failed_at + timedelta(minutes=5),
            status=TransactionStatus.paid,
            amount=Money(Decimal("100"), "SAR"),
            order_external_id="R-UNKNOWN",
        )
        finding = self._finding(
            _order("F", payment_state=PaymentState.failed, customer_ref="c1", placed_at=failed_at),
            transactions=(orphan,),
        )
        assert finding.params["limitation_key"] == "finding.limitation.recovery_partial"
        assert finding.confidence_score < Decimal("1.000")

    def test_a_smaller_paid_order_from_the_same_customer(self) -> None:
        failed_at = AS_OF - timedelta(days=10)
        retry_at = failed_at + timedelta(minutes=1)
        paid = TransactionView(
            external_id="T-450",
            occurred_at=retry_at,
            status=TransactionStatus.paid,
            amount=Money(Decimal("450"), "SAR"),
            order_external_id="R",
        )
        finding = self._finding(
            _order(
                "F",
                payment_state=PaymentState.failed,
                customer_ref="c1",
                placed_at=failed_at,
                grand_total="500",
            ),
            _order("R", customer_ref="c1", placed_at=retry_at, grand_total="450"),
            transactions=(paid,),
        )
        assert finding.amount == Money(Decimal("500"), "SAR")
        assert finding.params["limitation_key"] == "finding.limitation.recovery_partial"


class TestEachCouponLimitIsJudgedAlone:
    """حدٌّ لكل عميل بصفر لا يُسقط حدًّا عامًّا صالحًا (حملة التدقيق الرابعة)."""

    def test_a_zero_per_customer_limit_keeps_the_global_breach(self) -> None:
        data = _dataset(
            coupons=(
                CouponView(
                    code="ZEROPC",
                    usage_limit=1,
                    usage_limit_per_customer=0,
                    reported_usage_count=3,
                    observed_usage_count=3,
                ),
            ),
            orders=tuple(_order(f"O{i}") for i in range(3)),
            redemptions=tuple(
                _redemption(
                    f"O{i}",
                    code="ZEROPC",
                    at=AS_OF - timedelta(days=5 - i),
                    amount="20",
                    customer_ref=f"c{i}",
                )
                for i in range(3)
            ),
        )
        outcome = CouponLimitBreachRule().evaluate(data)
        assert [finding.amount for finding in outcome.findings] == [Money(Decimal("40"), "SAR")]
        assert outcome.findings[0].inputs["observed"] == "3"
        reasons = _reasons(outcome)
        assert REASON_COUPON_USAGE_LIMIT_UNUSABLE in reasons
        assert REASON_NO_DATA not in reasons


class TestAReusedCodeStartsNewFindings:
    """كوبونٌ جديد بالكود نفسه لا يرث صفّ نتيجة القديم (DA-23، حملة التدقيق الرابعة)."""

    def test_identity_changes_the_subject_and_bare_code_stays_stable(self) -> None:
        old = CouponView(code="WELCOME")
        new = CouponView(code="WELCOME", identity_since=AS_OF - timedelta(days=3))
        assert old.subject == "WELCOME"
        assert new.subject != old.subject
        assert new.subject.startswith("WELCOME@")
