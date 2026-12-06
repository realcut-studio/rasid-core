"""قواعد كشف مستحقات تطبيقات التوصيل (الخطة §8.2).

المرجع في كل قاعدة **شيء أدخله المطعم أو ذكره الكشف نفسه**: نسبة العقد، ودورة
الصرف، والمبالغ المذكورة في السطر. لا نسبة مخترعة ولا متوسط سوق. وما لا يُعرف
يُعلن تخطيًا، لا صفرًا.

الفئات كما في المحرك: المؤكدة تحتاج أدلة صفية مجموعها يساوي المبلغ
(`Finding.__post_init__` يفرض ذلك)، والتقديرية تحتاج مدى، ولا تُجمع فئتان.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol, runtime_checkable

from rasid.core.money import Money
from rasid.detection.finding import Evidence, Finding, RuleOutcome, RuleSkip
from rasid.detection.restaurants.dataset import (
    VAT_RATE,
    ChannelDataset,
    ChannelLine,
    LineField,
    LineStatus,
)
from rasid.detection.rule import confidence_of
from rasid.domain.enums import EvidenceKind, FindingCategory, Severity

CENT = Decimal("0.01")
TOLERANCE = Decimal("0.02")
"""فرق التقريب المقبول. أعمدة شاملة الضريبة تُقسم على 1.15 فيتولّد فرق هللة."""

REASON_FIELDS_MISSING = "detection.skip.restaurants.fields_missing"
REASON_NO_CONTRACT = "detection.skip.restaurants.no_contract"
REASON_CONTRACT_AMBIGUOUS = "detection.skip.restaurants.contract_ambiguous"


@runtime_checkable
class ChannelRule(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def version(self) -> int: ...

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome: ...


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _money(value: Decimal, currency: str) -> Money:
    return Money(_cents(value), currency)


def _sum(items: Sequence[Money], currency: str) -> Money:
    total = Money.zero(currency)
    for item in items:
        total = total + item
    return total


def _missing(code: str, dataset: ChannelDataset, *names: LineField) -> RuleOutcome | None:
    missing = dataset.missing(*names)
    if not missing:
        return None
    return RuleOutcome.skipped(code, REASON_FIELDS_MISSING, fields=",".join(missing))


def _refunded(line: ChannelLine, siblings: Sequence[ChannelLine]) -> Decimal:
    """ما أعادته أسطر الطلب الأخرى غير البيعية للمطعم: صافٍ موجب أو إضافة."""
    total = Decimal(0)
    for other in siblings:
        if other is line or other.is_sale:
            continue
        # الصافي يشمل الإضافة إن ذُكر، فلا تُجمع معه: كانت 30 تصير 60 فتُسقط زيادة حقيقية.
        net = other.net_payout.amount if other.net_payout else Decimal(0)
        added = other.merchant_credits.amount if other.merchant_credits else Decimal(0)
        total += max(net, added, Decimal(0))
    return total


def _evidence(line: ChannelLine, amount: Money, **data: str) -> Evidence:
    return Evidence(
        kind=EvidenceKind.order,
        ref_external_id=line.external_order_id,
        amount=amount,
        occurred_at=line.ordered_at,
        data=data,
    )


def _subject(dataset: ChannelDataset, rows: Sequence[Evidence]) -> str:
    """البصمة تتبع القناة ومجموعة الطلبات: طلبات جديدة ⇒ نتيجة جديدة."""
    ids = ",".join(sorted({row.ref_external_id or "" for row in rows}))
    return f"{dataset.channel_ref}|{ids}"


def _sorted(rows: list[Evidence]) -> tuple[Evidence, ...]:
    return tuple(sorted(rows, key=lambda row: row.sort_key))


# ── 1. عمولة أعلى من العقد ─────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CommissionAboveContractRule:
    """العمولة المخصومة على طلب أعلى من نسبة العقد السارية في تاريخه.

    المتوقع = المبيعات × نسبة العقد. إن كان عمود العمولة شاملًا الضريبة نقارن
    الشامل بالشامل ثم نعيد الفرق إلى ما قبل الضريبة: المبلغ المعروض هو زيادة
    العمولة نفسها، وضريبتها تظهر في الأدلة لا في الرقم.
    """

    code: str = "channel.commission_above_contract"
    version: int = 6
    """٢: المتوقع في الأدلة على أساس المخصوم (شامل الضريبة حين يكون العمود شاملًا)."""

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        if (skip := _missing(self.code, dataset, LineField.commission_amount)) is not None:
            return skip
        if not dataset.contracts:
            return RuleOutcome.skipped(self.code, REASON_NO_CONTRACT)

        rows: list[Evidence] = []
        skips: list[RuleSkip] = []
        uncovered: list[str] = []
        by_order = dataset.lines_by_order()
        for line in dataset.lines:
            if not line.is_sale or line.commission_amount is None:
                continue
            contract = dataset.contract_on(line.ordered_at)
            if contract is None:
                uncovered.append(line.external_order_id)
                continue
            expected = _cents(line.gross_amount.amount * contract.commission_rate)
            charged = line.commission_amount.amount
            # المتوقع في الأدلة على أساس المخصوم نفسه: شامل الضريبة إن كان العمود
            # شاملًا، وإلا قارن المطعم 22.08 شاملة بـ15.36 صافية وظنّ الفرق كله.
            # والمطالبة على أساس واحد معلن: قبل الضريبة، وعموداها في الأدلة على
            # الأساس نفسه، فالمطالبة = المخصوم − المتوقع حرفيًا (تدقيق Codex، H04).
            if dataset.commission_includes_vat:
                comparable = expected + _cents(expected * VAT_RATE)
                charged_ex_vat = _cents(charged / (1 + VAT_RATE))
            else:
                comparable = expected
                charged_ex_vat = _cents(charged)
            # سطر آخر للطلب نفسه أعاد مالًا للمطعم (صافٍ موجب أو إضافة): قد يكون
            # ردّ العمولة (تدقيق Codex، C04). يُطرح من الزيادة: ردّ كامل يغلقها،
            # وردّ جزئي يُبقي ما لم يُردّ ولا يُسقط الطلب كله (تحقق Codex، R01).
            refunded = _refunded(line, by_order[line.external_order_id])
            refunded = _cents(
                refunded / (1 + VAT_RATE) if dataset.commission_includes_vat else refunded
            )
            charged_ex_vat = charged_ex_vat - refunded
            excess = charged_ex_vat - expected
            if excess <= TOLERANCE:
                continue
            rows.append(
                _evidence(
                    line,
                    _money(excess, dataset.currency),
                    gross=str(line.gross_amount.amount),
                    contract_rate=str(contract.commission_rate),
                    expected_commission=str(comparable),
                    charged_commission=str(_cents(charged)),
                    charged_includes_vat=str(dataset.commission_includes_vat).lower(),
                    claim_expected=str(expected),
                    claim_charged=str(charged_ex_vat),
                    **({"refunded": str(refunded)} if refunded else {}),
                )
            )
        if uncovered:
            skips.append(
                RuleSkip(
                    rule_code=self.code,
                    reason_key=REASON_CONTRACT_AMBIGUOUS,
                    details={"orders": str(len(uncovered))},
                )
            )
        if not rows:
            return RuleOutcome(skips=tuple(skips))
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        finding = Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.actual_loss,
            severity=Severity.high,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=amount,
            formula="sum(charged_commission - gross * contract_rate)",
            title_key=f"findings.{self.code}.title",
            body_key=f"findings.{self.code}.body",
            recommendation_key=f"findings.{self.code}.recommendation",
            subject=_subject(dataset, evidence),
            evidence=evidence,
            affected_orders_count=len(evidence),
        )
        return RuleOutcome(findings=(finding,), skips=tuple(skips))


# ── 2. طلب مكتمل لم يُصرف ──────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CompletedNotPaidRule:
    """طلب مكتمل تجاوز دورة الصرف في العقد ولا صافٍ له في الكشف.

    **إيراد محتمل لا خسارة:** المال لم يصل، ولم يخرج من المطعم. والمبلغ
    المتوقع = المبيعات − الخصومات المذكورة في سطره، فإن لم تُذكر خصومات فهو
    حدّ أعلى معلن في الأدلة.
    """

    code: str = "channel.completed_not_paid"
    version: int = 3

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        # بلا عمود صافٍ مربوط يبدو كل طلب «غير مصروف». الكشف لا يقول ذلك، فنتخطى.
        skip = _missing(self.code, dataset, LineField.status, LineField.net_payout)
        if skip is not None:
            return skip
        if not dataset.contracts:
            return RuleOutcome.skipped(self.code, REASON_NO_CONTRACT)
        by_order = dataset.lines_by_order()
        rows: list[Evidence] = []
        for order_id, lines in by_order.items():
            sales = [line for line in lines if line.is_sale]
            # صافي سطر البيع نفسه، كالربحية: سطر تعديل لا يجعل الطلب مصروفًا.
            if not sales or any(sale.net_payout is not None for sale in sales):
                continue
            if not sales[0].net_known:
                continue
            line = sales[0]
            contract = dataset.contract_on(line.ordered_at)
            if contract is None:
                continue
            age_days = (dataset.as_of - line.ordered_at).days
            if age_days <= contract.payout_cycle_days:
                continue
            expected = line.expected_net(include_vat=True)
            if not expected.is_positive:
                continue
            rows.append(
                _evidence(
                    line,
                    _money(expected.amount, dataset.currency),
                    age_days=str(age_days),
                    payout_cycle_days=str(contract.payout_cycle_days),
                    order=order_id,
                    # المبيعات ناقص الخصومات **المذكورة**: إن لم يُقرّ المطعم باكتمالها
                    # فالرقم حد أعلى لما يُنتظر (تدقيق Codex، M03).
                    upper_bound=str(not dataset.deductions_declared_complete).lower(),
                )
            )
        if not rows:
            return RuleOutcome()
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        return RuleOutcome.of(
            [
                Finding(
                    rule_code=self.code,
                    rule_version=self.version,
                    category=FindingCategory.potential_revenue,
                    severity=Severity.high,
                    confidence_score=Decimal(
                        confidence_of(exact=dataset.deductions_declared_complete)
                    ),
                    amount=amount,
                    formula="sum(gross - listed_deductions) for completed orders past payout cycle",
                    title_key=f"findings.{self.code}.title",
                    body_key=f"findings.{self.code}.body",
                    recommendation_key=f"findings.{self.code}.recommendation",
                    subject=_subject(dataset, evidence),
                    evidence=evidence,
                    affected_orders_count=len(evidence),
                )
            ]
        )


# ── 3. فرق في الصافي ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PayoutMismatchRule:
    """الصافي أقل من (المبيعات − الخصومات المذكورة) بلا بند يفسّر الفرق.

    إن أكّد المطعم أن الكشف يذكر كل الخصومات فالفرق **خسارة مؤكدة**. وإن لم
    يؤكد، فقد يكون للفرق بند لم يُربط عموده: نعرضه **تقديرًا** من صفر إلى الفرق.
    الفرق لصالح المطعم لا يُعدّ.
    """

    code: str = "channel.payout_mismatch"
    version: int = 5

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        skip = _missing(self.code, dataset, LineField.commission_amount, LineField.net_payout)
        if skip is not None:
            return skip
        # عمود الضريبة يُطرح دائمًا: مع عمولة شاملة قد يكون ضريبة رسم آخر لا
        # ضريبتها، وتركه يجعل الصف المتوازن فرقًا (تحقق Codex، C03). وإن كان
        # ضريبتها مكررة فطرحه يصغّر الفرق لا يكبّره: الرقم حد أدنى لا مبالغة.
        include_vat = True
        rows: list[Evidence] = []
        # على مستوى الطلب لا السطر: نقص عوّضه سطر تعديل للطلب نفسه ليس خسارة.
        for lines in dataset.lines_by_order().values():
            # الملغى: مبيعاته في الكشف لا تعني مالًا مستحقًا، فلا يُقارن بصافيه.
            done = [
                line
                for line in lines
                if line.net_payout is not None and line.status is LineStatus.completed
            ]
            if not done:
                continue
            computed = sum(
                (line.expected_net(include_vat=include_vat).amount for line in done), Decimal(0)
            )
            reported = sum(
                (line.net_payout.amount for line in done if line.net_payout), Decimal(0)
            ) + sum(
                (
                    max(line.net_payout.amount, Decimal(0))
                    for line in lines
                    if line.net_payout and line.status is not LineStatus.completed
                ),
                Decimal(0),
            )
            shortfall = _cents(computed - reported)
            if shortfall <= TOLERANCE:
                continue
            rows.append(
                _evidence(
                    done[0],
                    _money(shortfall, dataset.currency),
                    computed_net=str(_cents(computed)),
                    reported_net=str(_cents(reported)),
                    claim_expected=str(_cents(computed)),
                    claim_charged=str(_cents(reported)),
                )
            )
        if not rows:
            return RuleOutcome()
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        # المؤكد يحتاج ثلاثة أدلة لا واحدًا: إقرار المطعم بأن الكشف يذكر كل
        # الخصومات، **وحالة مربوطة** (بلا عمود حالة لا نعرف أن الطلب اكتمل؛
        # «مكتمل» افتراض الاستيراد لا قول الكشف)، **ومعنى ضريبة واضح**: عمولة
        # شاملة الضريبة مع عمود ضريبة منفصل لا يُعرف أهو ضريبتها مكررة أم ضريبة
        # رسم آخر (تدقيق Codex، C02 وC03).
        vat_ambiguous = dataset.commission_includes_vat and dataset.has(LineField.vat_amount)
        # السبب الأول الناقص يُقال للمطعم: أكّد اكتمال الخصومات وبقي الرقم تقديريًا
        # بلا تفسير، فظنّ إقراره لم يُحفظ (رحلة 2026-11-07، كشف جاهز بلا حالة).
        reasons = (
            ("not_declared", not dataset.deductions_declared_complete),
            ("no_status", not dataset.has(LineField.status)),
            ("vat_column", vat_ambiguous),
        )
        why = next((name for name, failed in reasons if failed), None)
        confirmed = why is None
        return RuleOutcome.of(
            [
                Finding(
                    rule_code=self.code,
                    rule_version=self.version,
                    category=(
                        FindingCategory.actual_loss if confirmed else FindingCategory.estimated_loss
                    ),
                    severity=Severity.high if confirmed else Severity.medium,
                    confidence_score=Decimal(confidence_of(exact=confirmed)),
                    amount=amount,
                    amount_low=None if confirmed else Money.zero(dataset.currency),
                    amount_high=None if confirmed else amount,
                    formula="sum((gross - listed_deductions) - reported_net)",
                    title_key=f"findings.{self.code}.title",
                    body_key=f"findings.{self.code}.body",
                    recommendation_key=f"findings.{self.code}.recommendation",
                    params={
                        "deductions_declared_complete": str(confirmed).lower(),
                        **({"estimate_reason": why} if why else {}),
                    },
                    subject=_subject(dataset, evidence),
                    evidence=evidence,
                    affected_orders_count=len(evidence),
                )
            ]
        )


def _repeats_commission(extra: ChannelLine, sale: ChannelLine) -> bool:
    """سطر بلا مبيعات أخذ مالًا، بعمولة البيع نفسها، وصافيه يطابق بنوده.

    استرداد طلب ملغى يأخذ 80 ويذكر عمولة 20 خصمٌ لسبب آخر، لا عمولة مكررة.
    """
    if extra.gross_amount.is_positive or extra.commission_amount != sale.commission_amount:
        return False
    if extra.net_payout is None or extra.net_payout.amount >= 0:
        return False
    gap = extra.net_payout.amount - extra.expected_net(include_vat=True).amount
    return abs(gap) <= TOLERANCE


# ── 4. خصم مكرر ────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DuplicateDeductionRule:
    """سطر إضافي لنفس الطلب يكرر عمولة سطر البيع **بالمبلغ نفسه تمامًا**.

    التطابق التام وحده دليل تكرار. تعديل بمبلغ مختلف قد يكون مشروعًا (صنف
    ناقص، تصحيح سعر) فلا نحكم عليه.

    **والسطر الإضافي يجب أن يكون أخذ مالًا فعلًا** (صافٍ سالب). سطر عكسٍ لطلب
    ملغى يكرر رقم العمولة نفسه لكنه يعيدها للمطعم بصافٍ موجب، وكان يُعدّ خسارة
    مؤكدة. وسطر بلا صافٍ لا يثبت شيئًا، والمؤكد لا يُبنى على ما لا يثبت.
    """

    code: str = "channel.duplicate_deduction"
    version: int = 4

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        skip = _missing(self.code, dataset, LineField.commission_amount)
        if skip is not None:
            return skip
        rows: list[Evidence] = []
        for lines in dataset.lines_by_order().values():
            sales = [line for line in lines if line.is_sale]
            if len(lines) < 2 or len(sales) != 1:  # noqa: PLR2004 — سطر بيع + تكرار
                continue
            sale = sales[0]
            if sale.commission_amount is None or not sale.commission_amount.is_positive:
                continue
            # رصيد ردّ واحد للطلب: ردٌّ واحد لا يُسقط سطرين مكررين.
            credit = _refunded(sale, lines)
            for extra in lines:
                if extra is sale or not _repeats_commission(extra, sale):
                    continue
                repeated = sale.commission_amount
                if extra.vat_amount is not None and not dataset.commission_includes_vat:
                    repeated = repeated + extra.vat_amount
                # الصافي السالب يجب أن يغطي المبلغ المطالب به: سطر أخذ ريالًا واحدًا
                # لا يثبت خصمًا مكررًا بعشرين (تدقيق Codex، M04).
                net = extra.net_payout
                if net is None or -net.amount + TOLERANCE < repeated.amount:
                    continue
                # مكرر رُدّ في سطر آخر للطلب ليس خسارة: يبقى ما لم يُردّ فقط (فحص 2026-10-30).
                used = min(credit, repeated.amount)
                credit -= used
                remaining = _cents(repeated.amount - used)
                if remaining <= TOLERANCE:
                    continue
                rows.append(
                    _evidence(
                        extra,
                        _money(remaining, dataset.currency),
                        claim_expected="0.00",
                        claim_charged=str(remaining),
                        original_commission=str(_cents(sale.commission_amount.amount)),
                    )
                )
        if not rows:
            return RuleOutcome()
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        return RuleOutcome.of(
            [
                Finding(
                    rule_code=self.code,
                    rule_version=self.version,
                    category=FindingCategory.actual_loss,
                    severity=Severity.high,
                    confidence_score=Decimal(confidence_of(exact=True)),
                    amount=amount,
                    formula="sum(repeated commission (+ its VAT) on extra rows of the same order)",
                    title_key=f"findings.{self.code}.title",
                    body_key=f"findings.{self.code}.body",
                    recommendation_key=f"findings.{self.code}.recommendation",
                    subject=_subject(dataset, evidence),
                    evidence=evidence,
                    affected_orders_count=len(evidence),
                )
            ]
        )


# ── 5. تعويض بلا سبب ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class UnexplainedCompensationRule:
    """تعويض عميل اقتُطع من المطعم ولا سبب له في الكشف.

    **تقديري من صفر إلى المبلغ:** التعويض قد يكون مستحقًا (طلب متأخر بخطأ
    المطعم) وقد لا يكون. إن لم يُربط عمود السبب أصلًا فكل تعويض بلا سبب معروف،
    ونقول ذلك في المعاملات بدل أن نصمت.
    """

    code: str = "channel.unexplained_compensation"
    version: int = 1

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        skip = _missing(self.code, dataset, LineField.compensation_amount)
        if skip is not None:
            return skip
        reason_mapped = dataset.has(LineField.compensation_reason)
        rows: list[Evidence] = []
        for line in dataset.lines:
            comp = line.compensation_amount
            if comp is None or not comp.is_positive:
                continue
            if reason_mapped and (line.compensation_reason or "").strip():
                continue
            rows.append(_evidence(line, _money(comp.amount, dataset.currency)))
        if not rows:
            return RuleOutcome()
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        return RuleOutcome.of(
            [
                Finding(
                    rule_code=self.code,
                    rule_version=self.version,
                    category=FindingCategory.estimated_loss,
                    severity=Severity.medium,
                    confidence_score=Decimal(confidence_of(exact=False)),
                    amount=amount,
                    amount_low=Money.zero(dataset.currency),
                    amount_high=amount,
                    formula="sum(compensation) where no reason is given; range [0, sum]",
                    title_key=f"findings.{self.code}.title",
                    body_key=f"findings.{self.code}.body",
                    recommendation_key=f"findings.{self.code}.recommendation",
                    params={"reason_column_mapped": str(reason_mapped).lower()},
                    subject=_subject(dataset, evidence),
                    evidence=evidence,
                    affected_orders_count=len(evidence),
                )
            ]
        )


# ── 6. طلبات خاسرة ─────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LossMakingOrdersRule:
    """طلبات صافيها أقل من النسبة التي حددها المطعم من مبيعاتها.

    **انكشاف لا خسارة:** المطعم قد يقبل طلبًا منخفض الصافي عمدًا (حملة). الرقم
    المعروض مجموع ما اقتُطع من هذه الطلبات، ليرى أين تذهب كلفة القناة.
    """

    code: str = "channel.loss_making_orders"
    version: int = 2

    def evaluate(self, dataset: ChannelDataset) -> RuleOutcome:
        if (skip := _missing(self.code, dataset, LineField.net_payout)) is not None:
            return skip
        threshold = dataset.loss_ratio_threshold
        rows: list[Evidence] = []
        for line in dataset.lines:
            if not line.is_sale or line.net_payout is None:
                continue
            ratio = line.net_payout.ratio_of(line.gross_amount)
            if ratio >= threshold:
                continue
            taken = line.gross_amount - line.net_payout
            rows.append(
                _evidence(
                    line,
                    _money(taken.amount, dataset.currency),
                    net_ratio=str(_cents(ratio)),
                    threshold=str(threshold),
                )
            )
        if not rows:
            return RuleOutcome()
        evidence = _sorted(rows)
        amount = _sum([row.amount for row in evidence if row.amount], dataset.currency)
        return RuleOutcome.of(
            [
                Finding(
                    rule_code=self.code,
                    rule_version=self.version,
                    category=FindingCategory.exposure,
                    severity=Severity.low,
                    confidence_score=Decimal(confidence_of(exact=True)),
                    amount=amount,
                    formula="sum(gross - net) for orders where net / gross < threshold",
                    title_key=f"findings.{self.code}.title",
                    body_key=f"findings.{self.code}.body",
                    recommendation_key=f"findings.{self.code}.recommendation",
                    params={"threshold": str(threshold)},
                    subject=_subject(dataset, evidence),
                    evidence=evidence,
                    affected_orders_count=len(evidence),
                )
            ]
        )


RESTAURANT_RULES: tuple[ChannelRule, ...] = (
    CommissionAboveContractRule(),
    CompletedNotPaidRule(),
    PayoutMismatchRule(),
    DuplicateDeductionRule(),
    UnexplainedCompensationRule(),
    LossMakingOrdersRule(),
)
"""ترتيب ثابت: نفس المدخلات ⇒ نفس المخرجات."""


def evaluate_channel(dataset: ChannelDataset) -> RuleOutcome:
    """يشغّل كل القواعد على قناة واحدة ويجمع نتائجها وتخطياتها."""
    findings: list[Finding] = []
    skips: list[RuleSkip] = []
    for rule in RESTAURANT_RULES:
        outcome = rule.evaluate(dataset)
        findings.extend(outcome.findings)
        skips.extend(outcome.skips)
    return RuleOutcome(
        findings=tuple(sorted(findings, key=lambda f: f.sort_key)),
        skips=tuple(sorted(skips, key=lambda s: s.sort_key)),
    )
