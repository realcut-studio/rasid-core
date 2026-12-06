"""المحرك — السجل، بوابة الكفاية، والمجاميع الأربعة.

**لا عمود يجمع الفئات، ولا دالة.** `DetectionReport` أدناه يحمل أربعة مبالغ
منفصلة ولا يعرض مجموعًا لها. الجمع بينها هو الخطأ الذي صحّحه التصنيف الرباعي
كله: «مال خرج» و«مال قد يدخل» و«انكشاف قائم» ثلاثة أشياء لا تُجمع، وجمعها
يُنتج رقمًا كبيرًا لا معنى له — وهو أسرع طريق لهدم الثقة.

وترتيب كل شيء هنا **مستقرّ**: النتائج والأدلة والتخطّيات تُرتَّب بمفاتيح ثابتة
قبل الإعادة. بلا ذلك تختلف مخرجات تشغيلتين على نفس المدخلات، ويسقط شرط الخروج
«نفس المدخلات ⇒ نفس المخرجات بايتًا ببايت».
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace

from rasid.core.money import CurrencyMismatchError, Money
from rasid.detection.dataset import Dataset
from rasid.detection.finding import Finding, RuleOutcome, RuleSkip
from rasid.detection.rule import (
    REASON_CAPABILITY_MISSING,
    REASON_CURRENCY_MIXED,
    REASON_RULE_DISABLED,
    REASON_RULE_NOT_IN_PLAN,
    LeakRule,
)
from rasid.domain.enums import FindingCategory

ENGINE_VERSION = "1.1.0"
"""نسخة المحرك. تُسجَّل على كل تشغيلة، فيُعرف بأي منطق حُسب رقم قديم."""


@dataclass(frozen=True, slots=True)
class DetectionReport:
    """حصيلة تشغيلة كاملة.

    المجاميع أربعة **حقول مستقلة**، ولا خاصية تجمعها. من أراد رقمًا واحدًا
    فليأخذ `actual_loss` وحده — وهو الرقم الرئيسي في اللوحة.
    """

    findings: tuple[Finding, ...] = ()
    skips: tuple[RuleSkip, ...] = ()
    rules_versions: dict[str, int] = field(default_factory=dict)
    currency: str = "SAR"

    @property
    def actual_loss(self) -> Money:
        return self._total(FindingCategory.actual_loss)

    @property
    def estimated_loss(self) -> Money:
        return self._total(FindingCategory.estimated_loss)

    @property
    def potential_revenue(self) -> Money:
        return self._total(FindingCategory.potential_revenue)

    @property
    def exposure(self) -> Money:
        return self._total(FindingCategory.exposure)

    def _total(self, category: str) -> Money:
        total = Money.zero(self.currency)
        for finding in self.findings:
            # `amount_is_per_day` **لا يُجمع مع مبلغ مطلق**: «٤٠٠ ريال يوميًا»
            # و«٤٠٠ ريال» رقمان مختلفان، وجمعهما يخلط وحدتين.
            if finding.category == category and not finding.amount_is_per_day:
                total = total + finding.amount
        return total

    @property
    def findings_count(self) -> int:
        return len(self.findings)

    @property
    def skipped_map(self) -> dict[str, str]:
        """`rule_code ⇒ reason_key[,reason_key…]` — كما يُخزَّن في `detection_runs`.

        **كل الأسباب لا آخرها.** القاعدة الواحدة تعلن أسبابًا عدّة (كوبونٌ لم تثبت
        تسويته وآخر بلا مرجع عميل)، وكان القاموس يُبقي آخرها أبجديًّا فيضيع
        الباقي عن التاجر. تُحفظ مرتّبةً مفصولةً بفاصلة، وتُفرد عند العرض.
        """
        reasons: dict[str, list[str]] = {}
        for skip in self.skips:
            bucket = reasons.setdefault(skip.rule_code, [])
            if skip.reason_key not in bucket:
                bucket.append(skip.reason_key)
        return {code: ",".join(sorted(keys)) for code, keys in reasons.items()}

    @property
    def skip_notes(self) -> list[dict[str, object]]:
        """تفاصيل كل سبب كما تصل التاجر — `detection_runs.skip_details`.

        `skipped_map` يحفظ اسم السبب وحده، فكانت الأرقام تضيع: «المنصة تقول إن الكوبون
        استُخدم عشر مرات ونحن نرى أربعًا» صارت «سجل غير مكتمل» بلا كوبون ولا رقم
        (مراجعة المالك، 2026-10-02). سبب لكل (قاعدة، سبب)، ومعه أوّل
        `SKIP_NOTE_ITEMS` من تفاصيله وعددها الكامل، فلا يتضخّم الصفّ بمتجرٍ كبير.
        """
        groups: dict[tuple[str, str], list[dict[str, str]]] = {}
        for skip in self.skips:
            if skip.details:
                groups.setdefault((skip.rule_code, skip.reason_key), []).append(dict(skip.details))
        return [
            {
                "rule_code": rule_code,
                "reason_key": reason_key,
                "total": len(items),
                "items": items[:SKIP_NOTE_ITEMS],
            }
            for (rule_code, reason_key), items in sorted(groups.items())
        ]


SKIP_NOTE_ITEMS = 25
"""أقصى تفاصيل تُحفظ لكل سبب؛ والعدد الكامل يُحفظ معها."""

_ORDER_RULE_PREFIXES = ("coupon.", "payment.")
"""القواعد التي تقرأ الطلبات أو الاستخدامات أو المعاملات — أي ما تُسقط منه صفوف العملة."""


class DetectionEngine:
    """يشغّل القواعد المسجَّلة على `Dataset` واحد.

    **بلا حالة بين التشغيلات.** المحرك كائن رخيص يُبنى ويُرمى، فلا يحمل
    ذاكرة تشغيلة سابقة تسرّب رقمًا إلى التالية.
    """

    def __init__(self, rules: Sequence[LeakRule]) -> None:
        codes = [rule.code for rule in rules]
        duplicates = {code for code in codes if codes.count(code) > 1}
        if duplicates:
            # رمزان متطابقان يعنيان بصمتين متطابقتين لنتيجتين مختلفتين،
            # فتدهس إحداهما الأخرى في القاعدة بلا أثر.
            raise ValueError(f"duplicate rule codes: {sorted(duplicates)}")
        self.rules = tuple(rules)

    def run(
        self, dataset: Dataset, *, allowed_rules: frozenset[str] | None = None
    ) -> DetectionReport:
        findings: list[Finding] = []
        skips: list[RuleSkip] = []
        versions: dict[str, int] = {}

        # **البوابات تُحسم كلها قبل أن تعمل قاعدة واحدة** (`DET-01`).
        #
        # قاعدةٌ قد تتنازل عن مبلغ لأختها كي لا يُحسب مرتين، وذلك صحيح **إن
        # كانت الأخت ستعمل**. والقاعدة نقيّة لا ترى إلا `Dataset`، فكانت ترى
        # `rule_configs` وحدها ولا ترى قرار الباقة — فباقةٌ تمنع الأخت كانت
        # تُسقط المبلغ من التقرير كلّه بدل أن تعيده. الجواب الكامل يُحسب هنا
        # حيث تُعرف كل البوابات، ويُمرَّر في `Dataset.active_rules`.
        gated = {
            rule.code: self._gate(rule, dataset, allowed_rules=allowed_rules) for rule in self.rules
        }
        dataset = replace(
            dataset, active_rules=frozenset(code for code, skip in gated.items() if skip is None)
        )

        for rule in self.rules:
            versions[rule.code] = rule.version
            blocked = gated[rule.code]
            outcome = RuleOutcome(skips=(blocked,)) if blocked else self._evaluate(rule, dataset)
            findings.extend(outcome.findings)
            skips.extend(outcome.skips)
            # صفوف العملة الأخرى أُسقطت في `Dataset` وحدها؛ القاعدة التي تقرأ
            # الطلبات أو الاستخدامات أو المعاملات تُعلن أن حسابها بدونها.
            if (
                not blocked
                and dataset.foreign_currency_rows
                and rule.code.startswith(_ORDER_RULE_PREFIXES)
                and not any(skip.reason_key == REASON_CURRENCY_MIXED for skip in outcome.skips)
            ):
                skips.append(
                    RuleSkip(
                        rule_code=rule.code,
                        reason_key=REASON_CURRENCY_MIXED,
                        details={
                            resource: str(count)
                            for resource, count in sorted(dataset.foreign_currency_rows.items())
                        },
                    )
                )

        return DetectionReport(
            findings=_ordered_findings(findings),
            skips=tuple(sorted(skips, key=lambda skip: skip.sort_key)),
            rules_versions=versions,
            currency=dataset.currency,
        )

    def _evaluate(self, rule: LeakRule, dataset: Dataset) -> RuleOutcome:
        """يشغّل قاعدة واحدة، ويحتوي اختلاط العملات في تخطٍّ معلن (`QA-10`).

        صفّ بعملة غريبة (طلب USD في متجر SAR) كان يرفع `CurrencyMismatchError`
        من أول جمع فيُسقط **تشغيلة الكشف كلها** بخطأ ٥٠٠ — صفٌّ واحد معطوب
        يحجب كل الأرقام السليمة. القاعدة التي تصادفه تُعلن تخطّيًا بسببه،
        وتُكمل بقية القواعد عملها.

        **وهذا الالتقاط لهذا الخطأ وحده.** أخطاء الحواجز الأخرى
        (`NegativeAmountError`, `EvidenceSumMismatchError`…) أخطاء برمجية
        تُترك لترتفع: احتواؤها يحوّل عيبًا في المعادلة إلى تخطٍّ يبدو مشروعًا.
        """
        try:
            return rule.evaluate(dataset)
        except CurrencyMismatchError as exc:
            return RuleOutcome.skipped(rule.code, REASON_CURRENCY_MIXED, error=str(exc))

    def _gate(
        self,
        rule: LeakRule,
        dataset: Dataset,
        *,
        allowed_rules: frozenset[str] | None,
    ) -> RuleSkip | None:
        """يقرّر هل تعمل القاعدة، ويعيد سبب المنع أو `None`.

        الترتيب مقصود: التعطيل قرار بشري يسبق كل شيء، ثم حدّ الباقة، ثم نقص
        القدرة — وهي صفة متجر تُعرف بلا النظر في صفّ واحد. والحساب لا يقع
        هنا إطلاقًا: هذه الدالة تُستدعى **لكل القواعد قبل أن تعمل أيّها**،
        كي يُعرف من سيعمل قبل أن يتنازل أحدٌ لأحد.
        """
        if not dataset.settings_for(rule.code).enabled:
            return RuleSkip(rule_code=rule.code, reason_key=REASON_RULE_DISABLED)

        if allowed_rules is not None and rule.code not in allowed_rules:
            return RuleSkip(rule_code=rule.code, reason_key=REASON_RULE_NOT_IN_PLAN)

        missing = dataset.missing(rule.requires)
        if missing:
            return RuleSkip(
                rule_code=rule.code,
                reason_key=REASON_CAPABILITY_MISSING,
                details={"missing": ",".join(sorted(missing))},
            )
        return None


def _ordered_findings(findings: Iterable[Finding]) -> tuple[Finding, ...]:
    """ترتيب مستقرّ، وأدلة مرتّبة داخل كل نتيجة.

    الترتيب هنا **جزء من العقد لا تجميل**: شرط الخروج يطلب مخرجات متطابقة
    بايتًا ببايت على نفس المدخلات، وقاموسٌ أو مجموعة في المنتصف تكفي لكسره.
    """
    ordered = [
        replace(finding, evidence=tuple(sorted(finding.evidence, key=lambda row: row.sort_key)))
        for finding in findings
    ]
    return tuple(sorted(ordered, key=lambda item: item.sort_key))
