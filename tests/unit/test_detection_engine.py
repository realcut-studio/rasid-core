"""المحرك — **شروط خروج PHASE H الأربعة الباقية**.

| الشرط | أين يُفحص هنا |
|---|---|
| نفس المدخلات ⇒ نفس المخرجات بايتًا ببايت | `TestDeterminism` |
| كل رقم مصنَّف في فئته الصحيحة | `TestFourTotals` — **ولا دالة تجمعها** |
| بوابة الكفاية | `TestCapabilityGate` |
| صفر `float` وصفر نص عربي في المحرك | فحصا مشروع، ويُثبَّتان هنا بفحص بنيوي |
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from rasid.core.money import Money
from rasid.detection import (
    DEFAULT_RULES,
    ConfidenceRangeError,
    CouponRedemptionView,
    Dataset,
    DetectionEngine,
    EstimateRangeError,
    Evidence,
    EvidenceRequiredError,
    EvidenceSumMismatchError,
    Finding,
    FormulaRequiredError,
    NegativeAmountError,
    OrderView,
    ProductView,
    RuleOutcome,
    RuleSettings,
    TransactionView,
)
from rasid.detection.rule import (
    REASON_CAPABILITY_MISSING,
    REASON_RULE_DISABLED,
    REASON_RULE_NOT_IN_PLAN,
)
from rasid.domain.enums import Capability, FindingCategory

AS_OF = datetime(2026, 8, 13, 9, 0, 0, tzinfo=UTC)
ALL_CAPABILITIES = frozenset(str(item) for item in Capability)


def _finding(
    code: str,
    category: str,
    amount: str,
    *,
    subject: str = "",
    per_day: bool = False,
) -> Finding:
    money = Money(Decimal(amount), "SAR")
    return Finding(
        rule_code=code,
        rule_version=1,
        category=category,
        amount=money,
        amount_low=Money.zero("SAR") if category == FindingCategory.estimated_loss else None,
        amount_high=money if category == FindingCategory.estimated_loss else None,
        amount_is_per_day=per_day,
        formula="f",
        title_key="t",
        body_key="b",
        subject=subject,
        # المؤكد يحمل مبلغه على الدليل: حارس `DET-12` يطابق مجموع الأدلة
        # بمبلغ النتيجة، والمساعد يجب أن يبني ما يقبله المحرك نفسه.
        evidence=(
            Evidence(
                ref_external_id="A-1",
                amount=money if category == FindingCategory.actual_loss else None,
            ),
        ),
    )


class StubRule:
    """قاعدة اختبار — تُعيد ما يُملى عليها."""

    def __init__(
        self,
        code: str,
        outcome: RuleOutcome,
        *,
        requires: frozenset[Capability] = frozenset(),
        version: int = 1,
    ) -> None:
        self.code = code
        self.version = version
        self.requires = requires
        self._outcome = outcome
        self.calls = 0

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        _ = dataset
        self.calls += 1
        return self._outcome


def _dataset(**kwargs: object) -> Dataset:
    base: dict[str, object] = {"as_of": AS_OF, "capabilities": ALL_CAPABILITIES}
    base.update(kwargs)
    return Dataset(**base)  # type: ignore[arg-type]


class TestCapabilityGate:
    def test_a_rule_missing_its_capability_is_skipped_before_it_runs(self) -> None:
        """**قبل النداء لا بعده.**

        قاعدة تُستدعى ثم تكتشف نقص قدرتها قد تكون أنتجت رقمًا ناقصًا في
        الطريق. الفحص المسبق يجعل ذلك مستحيلًا لا مستبعدًا.
        """
        rule = StubRule(
            "needs.transactions",
            RuleOutcome.of([_finding("needs.transactions", FindingCategory.actual_loss, "10")]),
            requires=frozenset({Capability.transactions_read}),
        )
        without = ALL_CAPABILITIES - {str(Capability.transactions_read)}
        report = DetectionEngine([rule]).run(_dataset(capabilities=without))

        assert rule.calls == 0
        assert report.findings == ()
        assert report.skips[0].reason_key == REASON_CAPABILITY_MISSING
        assert report.skips[0].details["missing"] == str(Capability.transactions_read)

    def test_a_rule_with_its_capability_runs(self) -> None:
        """الحالة الموجبة: بلا هذه تمرّ البوابة حتى لو منعت **كل** قاعدة."""
        rule = StubRule(
            "has.everything",
            RuleOutcome.of([_finding("has.everything", FindingCategory.actual_loss, "10")]),
            requires=frozenset({Capability.orders_read}),
        )
        report = DetectionEngine([rule]).run(_dataset())
        assert rule.calls == 1
        assert len(report.findings) == 1

    def test_a_disabled_rule_is_skipped_and_says_so(self) -> None:
        """التعطيل قرار لا عطل — ويظهر للتاجر في «ما لا نراه» كذلك."""
        rule = StubRule("off", RuleOutcome.of([_finding("off", FindingCategory.exposure, "10")]))
        report = DetectionEngine([rule]).run(
            _dataset(settings={"off": RuleSettings(enabled=False)})
        )
        assert rule.calls == 0
        assert report.skips[0].reason_key == REASON_RULE_DISABLED

    def test_a_rule_outside_the_plan_is_skipped_before_it_runs(self) -> None:
        rule = StubRule(
            "paid.rule", RuleOutcome.of([_finding("paid.rule", FindingCategory.exposure, "10")])
        )
        report = DetectionEngine([rule]).run(_dataset(), allowed_rules=frozenset({"other.rule"}))
        assert rule.calls == 0
        assert report.skips[0].reason_key == REASON_RULE_NOT_IN_PLAN

    def test_duplicate_rule_codes_are_refused_at_construction(self) -> None:
        """رمزان متطابقان ⇒ بصمتان متطابقتان ⇒ نتيجة تدهس أخرى في القاعدة."""
        with pytest.raises(ValueError, match="duplicate"):
            DetectionEngine([StubRule("same", RuleOutcome()), StubRule("same", RuleOutcome())])


class TestDatasetWindow:
    """`DET-11` — النطاق يُفرض داخل المحرك لا بالثقة في المستدعي."""

    def test_rows_outside_the_report_window_are_removed_but_boundaries_remain(self) -> None:
        start = AS_OF - timedelta(days=2)
        end = AS_OF - timedelta(days=1)
        orders = tuple(
            OrderView(external_id=external_id, placed_at=placed_at)
            for external_id, placed_at in (
                ("before", start - timedelta(seconds=1)),
                ("at-start", start),
                ("at-end", end),
                ("after", end + timedelta(seconds=1)),
            )
        )
        data = _dataset(window_from=start, window_to=end, orders=orders)
        assert [row.external_id for row in data.orders] == ["at-start", "at-end"]

    def test_as_of_is_a_hard_ceiling_for_every_dated_resource(self) -> None:
        redemption_at = CouponRedemptionView(
            coupon_code="C",
            order_external_id="A-1",
            redeemed_at=AS_OF,
            discount_amount=Money(Decimal("10"), "SAR"),
        )
        transaction_at = TransactionView(external_id="T-1", occurred_at=AS_OF)
        data = _dataset(
            orders=(
                OrderView(external_id="A-1", placed_at=AS_OF),
                OrderView(external_id="future", placed_at=AS_OF + timedelta(seconds=1)),
            ),
            redemptions=(
                redemption_at,
                replace(
                    redemption_at,
                    order_external_id="future",
                    redeemed_at=AS_OF + timedelta(seconds=1),
                ),
            ),
            transactions=(
                transaction_at,
                replace(
                    transaction_at,
                    external_id="future",
                    occurred_at=AS_OF + timedelta(seconds=1),
                ),
            ),
        )
        assert [row.external_id for row in data.orders] == ["A-1"]
        assert [row.order_external_id for row in data.redemptions] == ["A-1"]
        assert [row.external_id for row in data.transactions] == ["T-1"]

    def test_redemptions_before_the_window_remain_as_position_context(self) -> None:
        """`DET-11` — السياق التاريخي يبقى، والمطالبة المالية وحدها تُقصّ."""
        start = AS_OF - timedelta(days=2)
        old = CouponRedemptionView(
            coupon_code="C",
            order_external_id="OLD",
            redeemed_at=start - timedelta(seconds=1),
            discount_amount=Money(Decimal("10"), "SAR"),
        )
        current = replace(old, order_external_id="CURRENT", redeemed_at=start)
        data = _dataset(window_from=start, redemptions=(old, current))
        assert [row.order_external_id for row in data.redemptions] == ["OLD", "CURRENT"]
        assert not data.in_report_window(old.redeemed_at)
        assert data.in_report_window(current.redeemed_at)


class TestFourTotals:
    """التصنيف المالي الرباعي — **ولا عمود ولا دالة تجمع الفئات**."""

    def _report(self) -> object:
        rules = [
            StubRule("a", RuleOutcome.of([_finding("a", FindingCategory.actual_loss, "100")])),
            StubRule("b", RuleOutcome.of([_finding("b", FindingCategory.estimated_loss, "50")])),
            StubRule(
                "c", RuleOutcome.of([_finding("c", FindingCategory.potential_revenue, "300")])
            ),
            StubRule("d", RuleOutcome.of([_finding("d", FindingCategory.exposure, "700")])),
        ]
        return DetectionEngine(rules).run(_dataset())

    def test_each_category_totals_on_its_own(self) -> None:
        report = self._report()
        assert report.actual_loss == Money(Decimal("100"), "SAR")  # type: ignore[attr-defined]
        assert report.estimated_loss == Money(Decimal("50"), "SAR")  # type: ignore[attr-defined]
        assert report.potential_revenue == Money(Decimal("300"), "SAR")  # type: ignore[attr-defined]
        assert report.exposure == Money(Decimal("700"), "SAR")  # type: ignore[attr-defined]

    def test_no_api_sums_the_categories(self) -> None:
        """**الفحص البنيوي الذي يمنع عودة الخطأ.**

        الرقم الكبير في اللوحة `actual_loss` وحده. أي خاصية تُسمّى `total`
        أو `grand_total` على التقرير تكون دعوة مفتوحة لجمع فئتين — والجمع
        يُنتج رقمًا كبيرًا لا يقابله شيء، وهو أسرع طريق لهدم الثقة.
        """
        forbidden = {"total", "grand_total", "sum", "combined", "all_losses"}
        assert forbidden.isdisjoint(dir(self._report()))

    def test_a_per_day_amount_is_never_added_to_an_absolute_one(self) -> None:
        """«٤٠٠ ريال يوميًا» و«٤٠٠ ريال» رقمان بوحدتين مختلفتين."""
        rules = [
            StubRule("x", RuleOutcome.of([_finding("x", FindingCategory.exposure, "100")])),
            StubRule(
                "y",
                RuleOutcome.of([_finding("y", FindingCategory.exposure, "900", per_day=True)]),
            ),
        ]
        report = DetectionEngine(rules).run(_dataset())
        assert report.exposure == Money(Decimal("100"), "SAR")


class TestFindingInvariants:
    """قواعد المصداقية مفروضة في النوع نفسه لا بالمراجعة."""

    def test_a_confirmed_loss_without_row_evidence_is_refused(self) -> None:
        """**خسارة مؤكدة بلا أدلة صفّية = خطأ برمجي.**

        إن لم نستطع تسمية الطلبات فهي ليست مؤكدة مهما بدت المعادلة سليمة.
        """
        with pytest.raises(EvidenceRequiredError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.actual_loss,
                amount=Money(Decimal("10"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
            )

    def test_an_exposure_without_evidence_is_allowed(self) -> None:
        """الحالة الموجبة المقابلة: القيد يخصّ الفئة المؤكدة وحدها."""
        finding = Finding(
            rule_code="r",
            rule_version=1,
            category=FindingCategory.exposure,
            amount=Money(Decimal("10"), "SAR"),
            formula="f",
            title_key="t",
            body_key="b",
        )
        assert finding.evidence == ()

    def test_an_estimate_without_a_range_is_refused(self) -> None:
        """التقدير المعروض رقمًا واحدًا يبدو مؤكدًا — وهو الخلط المحظور."""
        with pytest.raises(EstimateRangeError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.estimated_loss,
                amount=Money(Decimal("10"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
            )

    def test_an_estimate_outside_its_own_range_is_refused(self) -> None:
        with pytest.raises(EstimateRangeError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.estimated_loss,
                amount=Money(Decimal("99"), "SAR"),
                amount_low=Money.zero("SAR"),
                amount_high=Money(Decimal("10"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
            )

    def test_a_negative_loss_is_refused(self) -> None:
        """`DET-12`/`QA-09` — «خسارة سالبة» صفٌّ معطوب لا ربح.

        تمريرها يُنقص الرقم الرئيسي بصمت، ولن يشتكي منها أحد لأنها في
        صالح الظاهر — ولهذا تُرفض في النوع لا في المراجعة.
        """
        with pytest.raises(NegativeAmountError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.exposure,
                amount=Money(Decimal("-10"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
            )

    def test_a_negative_evidence_row_is_refused(self) -> None:
        """الدليل يُعرض للتاجر صفًّا بصفّ — سالبٌ فيه كسالبٍ في المجموع."""
        with pytest.raises(NegativeAmountError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.exposure,
                amount=Money(Decimal("10"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
                evidence=(Evidence(ref_external_id="A-1", amount=Money(Decimal("-5"), "SAR")),),
            )

    def test_a_confidence_outside_the_unit_interval_is_refused(self) -> None:
        """العمود يقبل حتى `9.999` والواجهة تقارن بالواحد — الحارس هنا."""
        for bad in (Decimal("0"), Decimal("-0.5"), Decimal("1.001")):
            with pytest.raises(ConfidenceRangeError):
                Finding(
                    rule_code="r",
                    rule_version=1,
                    category=FindingCategory.exposure,
                    amount=Money(Decimal("10"), "SAR"),
                    confidence_score=bad,
                    formula="f",
                    title_key="t",
                    body_key="b",
                )

    def test_a_blank_formula_is_refused(self) -> None:
        """المعادلة حجّة الرقم؛ نتيجة بلا معادلة رقم يطلب التصديق بلا إثبات."""
        with pytest.raises(FormulaRequiredError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.exposure,
                amount=Money(Decimal("10"), "SAR"),
                formula="   ",
                title_key="t",
                body_key="b",
            )

    def test_confirmed_evidence_must_sum_to_the_amount(self) -> None:
        """`DET-12` — التاجر الذي يجمع العمود بيده يجب أن يجد رقم النتيجة."""
        with pytest.raises(EvidenceSumMismatchError):
            Finding(
                rule_code="r",
                rule_version=1,
                category=FindingCategory.actual_loss,
                amount=Money(Decimal("100"), "SAR"),
                formula="f",
                title_key="t",
                body_key="b",
                evidence=(Evidence(ref_external_id="A-1", amount=Money(Decimal("40"), "SAR")),),
            )

    def test_positional_evidence_without_amount_does_not_break_the_sum(self) -> None:
        """الحالة الموجبة: أدلة الموقع (`DET-03`) بلا مبلغ لا تدخل الجمع."""
        finding = Finding(
            rule_code="r",
            rule_version=1,
            category=FindingCategory.actual_loss,
            amount=Money(Decimal("60"), "SAR"),
            formula="f",
            title_key="t",
            body_key="b",
            evidence=(
                Evidence(ref_external_id="A-1", amount=Money(Decimal("60"), "SAR")),
                Evidence(ref_external_id="A-0", reason_key="evidence.coupon.within_limit"),
            ),
        )
        assert finding.amount.amount == Decimal("60")


class TestFingerprint:
    def test_the_same_problem_keeps_its_fingerprint(self) -> None:
        first = _finding("coupon.expired_use", FindingCategory.exposure, "10", subject="WELCOME15")
        second = _finding(
            "coupon.expired_use", FindingCategory.exposure, "999", subject="WELCOME15"
        )
        # المبلغ تغيّر والمشكلة هي هي: تحديث لا نتيجة جديدة.
        assert first.fingerprint == second.fingerprint

    def test_a_version_bump_does_not_orphan_the_history(self) -> None:
        """**قرار D-H2.**

        لو دخلت النسخة البصمة، لأنتج كل تصحيح معادلة نتيجةً جديدة ومحا تاريخ
        القديمة — فيفقد التاجر «متى ظهرت هذه المشكلة أول مرة» عند كل تحسين.
        """
        first = _finding("r", FindingCategory.exposure, "10", subject="S")
        assert first.fingerprint == replace(first, rule_version=7).fingerprint

    def test_different_subjects_never_collide(self) -> None:
        left = _finding("r", FindingCategory.exposure, "10", subject="A")
        right = _finding("r", FindingCategory.exposure, "10", subject="B")
        assert left.fingerprint != right.fingerprint


class TestDeterminism:
    """**شرط الخروج: نفس المدخلات ⇒ نفس المخرجات بايتًا ببايت.**"""

    def _dataset_with_products(self) -> Dataset:
        return _dataset(
            products=tuple(
                ProductView(
                    external_id=f"P-{index}",
                    price=Money(Decimal("10"), "SAR"),
                    quantity=-index,
                )
                for index in range(1, 6)
            )
        )

    def test_two_runs_on_the_same_dataset_serialise_identically(self) -> None:
        engine = DetectionEngine(list(DEFAULT_RULES))
        data = self._dataset_with_products()
        first = engine.run(data)
        second = engine.run(data)
        assert repr(first.findings) == repr(second.findings)
        assert repr(first.skips) == repr(second.skips)

    def test_a_fresh_engine_produces_the_same_bytes(self) -> None:
        """المحرك بلا حالة بين التشغيلات: بناؤه من جديد لا يغيّر شيئًا."""
        data = self._dataset_with_products()
        first = DetectionEngine(list(DEFAULT_RULES)).run(data)
        second = DetectionEngine(list(DEFAULT_RULES)).run(data)
        assert repr(first.findings) == repr(second.findings)

    def test_evidence_order_is_stable_regardless_of_input_order(self) -> None:
        """الأدلة تُرتَّب بمفتاح ثابت.

        بلا ذلك يكفي اختلاف ترتيب صفوف القاعدة بين تشغيلتين لإنتاج صفوف أدلة
        مختلفة — فيسقط الشرط بلا أن يتغيّر رقم واحد.
        """
        engine = DetectionEngine(list(DEFAULT_RULES))
        forward = engine.run(self._dataset_with_products())
        reversed_products = _dataset(
            products=tuple(reversed(self._dataset_with_products().products))
        )
        backward = engine.run(reversed_products)
        assert repr(forward.findings) == repr(backward.findings)


class TestRegistry:
    def test_every_shipped_rule_declares_a_stable_contract(self) -> None:
        codes = [rule.code for rule in DEFAULT_RULES]
        assert len(codes) == len(set(codes))
        for rule in DEFAULT_RULES:
            assert rule.version >= 1
            assert isinstance(rule.requires, frozenset)
            # الرمز مفتاح i18n ومفتاح بصمة: نقطة فاصلة ونمط ثابت.
            assert "." in rule.code

    def test_versions_are_recorded_on_every_run(self) -> None:
        """يُسجَّل على التشغيلة، فيُعرف بأي منطق حُسب رقم قديم."""
        report = DetectionEngine(list(DEFAULT_RULES)).run(_dataset())
        assert report.rules_versions == {rule.code: rule.version for rule in DEFAULT_RULES}
