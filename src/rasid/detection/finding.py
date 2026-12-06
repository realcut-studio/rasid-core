"""مخرجات المحرك — نتيجة، دليل، وتخطٍّ معلن.

ثلاثة أنواع فقط، وكلها نقية بلا ORM. الكتابة في القاعدة مسؤولية
`services/detection/writer.py`، وهذا الفصل هو ما يجعل قاعدة كشف قابلة
للاختبار بلا قاعدة بيانات أصلًا.

**وأهمّ ما في هذا الملف ليس `Finding` بل `RuleSkip`.** النتيجة الغائبة قرارٌ
يُعلن لا فراغٌ يُترك: التاجر الذي يرى «لم نستطع حساب هذا لأن كذا» يثق بالرقم
الذي نعرضه؛ والذي يرى صفرًا صامتًا يظنّ أن لا مشكلة لديه.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from rasid.core.money import Money
from rasid.domain.enums import EvidenceKind, FindingCategory, Severity

CONFIDENCE_SCALE = Decimal("0.001")
"""ثلاث خانات — يطابق `findings.confidence_score NUMERIC(4,3)`."""


@dataclass(frozen=True, slots=True)
class Evidence:
    """صفٌّ واحد من الأدلة خلف الرقم.

    **خسارة مؤكدة بلا أدلة صفّية = خطأ برمجي** (`database.md`). إن لم نستطع
    تسمية الطلبات، فالرقم ليس مؤكدًا مهما بدت المعادلة سليمة — ولذلك يفرض
    `Finding.__post_init__` أدناه وجودها على الفئة المؤكدة.
    """

    kind: str = EvidenceKind.order
    ref_external_id: str | None = None
    amount: Money | None = None
    occurred_at: datetime | None = None
    reason_key: str = ""
    data: Mapping[str, str] = field(default_factory=dict)

    @property
    def sort_key(self) -> tuple[str, str, str]:
        """مفتاح ترتيب مستقرّ.

        الترتيب جزء من شرط «نفس المدخلات ⇒ نفس المخرجات بايتًا ببايت»:
        أدلة بترتيب عشوائي تُنتج صفوفًا مختلفة في كل تشغيلة وتُفسد المقارنة.
        """
        return (
            self.kind,
            self.ref_external_id or "",
            "" if self.occurred_at is None else self.occurred_at.isoformat(),
        )


class EvidenceRequiredError(ValueError):
    """نتيجة بفئة مؤكدة بلا أدلة صفّية.

    خطأ برمجي لا حالة تُعالَج: الفئة `actual_loss` تعني «مال خرج ونستطيع
    إثباته صفًّا بصف». نتيجة بلا صفوف تخالف تعريفها نفسه، وقبولها يُدخل رقمًا
    غير قابل للدفاع في **الرقم الرئيسي** الذي يراه التاجر.
    """


class NegativeAmountError(ValueError):
    """مبلغ سالب في نتيجة.

    «خسارة سالبة» ليست ربحًا بل علامة أن صفًّا معطوبًا (استرداد، تصحيح منصة،
    خصم سالب) دخل الجمع. تمريرها يُنقص الرقم الرئيسي بصمت — وهو أسوأ من
    تضخيمه لأن أحدًا لن يشتكي منه.
    """


class ConfidenceRangeError(ValueError):
    """درجة ثقة خارج `(0, 1]`.

    العمود `NUMERIC(4,3)` يقبل حتى `9.999`، فالقاعدة لا تحمي من درجة فوق
    الواحد؛ والواجهة تشتق «مؤكد/يحتاج مراجعة» من المقارنة بالواحد، فدرجة
    خارج المدى تُنتج تصنيفًا بلا معنى. والصفر ممنوع كذلك: نتيجة بلا أي ثقة
    ليست نتيجة بل `RuleSkip` لم يُعلن.
    """


class FormulaRequiredError(ValueError):
    """نتيجة بلا معادلة.

    المعادلة هي حجّة الرقم أمام التاجر («كيف حُسب هذا؟»)، ونتيجة بلا معادلة
    رقمٌ يطلب التصديق بلا إثبات — عكس قاعدة المصداقية حرفيًّا.
    """


class EvidenceSumMismatchError(ValueError):
    """مجموع مبالغ الأدلة لا يساوي مبلغ النتيجة المؤكدة.

    `actual_loss` تعني «هذا المبلغ مُثبَت صفًّا بصفّ»، فمجموع عمود الأدلة
    (المبالغ غير الفارغة — أدلة الموقع بلا مبلغ عمدًا، انظر `DET-03`) يجب أن
    يساوي الرقم المعروض بالضبط. أي فرق بينهما يجعل التاجر يجمع بيده فيجد
    رقمًا آخر — وهو أسرع طريق لفقدان الثقة.
    """


class EstimateRangeError(ValueError):
    """تقدير بلا مدى، أو مدى مقلوب، أو رقم خارجه.

    الفئة `estimated_loss` تعني «مقداره مبني على افتراض معلن». وعرضها رقمًا
    واحدًا بلا مدى يجعلها تبدو مؤكدة — وهو بالضبط الخلط الذي تمنعه قاعدة
    المصداقية.
    """


@dataclass(frozen=True, slots=True)
class Finding:
    """نتيجة واحدة — رقمٌ ومعادلته وأدلته.

    **لا نصّ مرئيًا هنا.** `title_key` و`body_key` و`params` تذهب للواجهة
    فتترجمها؛ نصّ عربي داخل المحرك يتجمّد في القاعدة ويمنع الترجمة، ويفشل
    فحص مشروع صراحةً.
    """

    rule_code: str
    rule_version: int
    category: str
    amount: Money
    formula: str
    title_key: str
    body_key: str

    severity: str = Severity.medium
    confidence_score: Decimal = Decimal("1.000")
    amount_low: Money | None = None
    amount_high: Money | None = None
    amount_is_per_day: bool = False

    inputs: Mapping[str, str] = field(default_factory=dict)
    params: Mapping[str, str] = field(default_factory=dict)
    recommendation_key: str = ""

    subject: str = ""
    """هوية الموضوع الثابتة — كود كوبون، معرّف منتج، أو فراغ للنتيجة الجامعة.

    تدخل البصمة، فتبقى نتيجة «الكوبون WELCOME15 استُخدم بعد انتهائه» هي نفسها
    عبر التشغيلات، ويتراكم تاريخها بدل أن تُخلق من جديد كل مرة.
    """

    evidence: tuple[Evidence, ...] = ()
    affected_orders_count: int = 0
    affected_products_count: int = 0

    def __post_init__(self) -> None:
        if not self.formula.strip():
            raise FormulaRequiredError(f"{self.rule_code}: a finding must carry its formula")
        if not Decimal("0") < self.confidence_score <= Decimal("1"):
            raise ConfidenceRangeError(
                f"{self.rule_code}: confidence {self.confidence_score} is outside (0, 1]"
            )
        self._validate_non_negative()
        if self.category == FindingCategory.actual_loss:
            if not self.evidence:
                raise EvidenceRequiredError(
                    f"{self.rule_code}: actual_loss requires row-level evidence"
                )
            self._validate_evidence_sum()
        if self.category == FindingCategory.estimated_loss:
            self._validate_range()
        object.__setattr__(
            self, "confidence_score", self.confidence_score.quantize(CONFIDENCE_SCALE)
        )

    def _validate_non_negative(self) -> None:
        for label, value in (
            ("amount", self.amount),
            ("amount_low", self.amount_low),
            ("amount_high", self.amount_high),
        ):
            if value is not None and value.amount < 0:
                raise NegativeAmountError(f"{self.rule_code}: {label} is negative ({value})")
        for row in self.evidence:
            if row.amount is not None and row.amount.amount < 0:
                raise NegativeAmountError(
                    f"{self.rule_code}: evidence row {row.ref_external_id!r} "
                    f"carries a negative amount ({row.amount})"
                )

    def _validate_evidence_sum(self) -> None:
        # جمع `Money` نفسه يرفض عملتين مختلفتين، فدليلٌ بعملة غريبة يفشل هنا
        # أيضًا — بـ`CurrencyMismatchError` — لا يمرّ خلسة في المجموع.
        total = Money.zero(self.amount.currency)
        for row in self.evidence:
            if row.amount is not None:
                total = total + row.amount
        if total != self.amount:
            raise EvidenceSumMismatchError(
                f"{self.rule_code}: evidence sums to {total}, finding claims {self.amount}"
            )

    def _validate_range(self) -> None:
        low, high = self.amount_low, self.amount_high
        if low is None or high is None:
            raise EstimateRangeError(f"{self.rule_code}: estimated_loss requires a range")
        if high < low:
            raise EstimateRangeError(f"{self.rule_code}: estimate range is inverted")
        if self.amount < low or high < self.amount:
            raise EstimateRangeError(f"{self.rule_code}: estimate falls outside its own range")

    @property
    def fingerprint(self) -> str:
        """بصمة ثابتة لنفس المشكلة عبر التشغيلات.

        **`rule_version` ليست فيها عمدًا.** لو دخلت، لأنتج كل تصحيح معادلة
        نتيجةً جديدة ومحا تاريخ القديمة — فيفقد التاجر «متى ظهرت هذه المشكلة
        أول مرة» عند كل تحسين نُدخله. النسخة تُسجَّل عمودًا على الصفّ.

        والمبلغ ليس فيها كذلك: المشكلة نفسها قد يتغيّر مقدارها بين تشغيلتين،
        وتغيّر المقدار تحديث لا مشكلة جديدة.
        """
        raw = f"{self.rule_code}|{self.subject}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]

    @property
    def sort_key(self) -> tuple[str, str]:
        return (self.rule_code, self.subject)


@dataclass(frozen=True, slots=True)
class RuleSkip:
    """قاعدة لم تعمل، وسببها معلن.

    `reason_key` مفتاح ترجمة لا نصّ، و`details` قيم يملؤها المفتاح. تظهر في
    `detection_runs.skipped_rules` ثم في صفحة «ما لا نراه».

    **ليست خطأً ولا صفرًا.** الفرق بين «لا خسارة لديك» و«لا نستطيع قياس هذا»
    هو الفرق بين تقرير صادق وآخر يُخفي نقصًا يعرفه.
    """

    rule_code: str
    reason_key: str
    details: Mapping[str, str] = field(default_factory=dict)

    @property
    def sort_key(self) -> tuple[str, str, tuple[tuple[str, str], ...]]:
        # التفاصيل جزء من الترتيب: إعلانٌ لكل كوبون يجب ألا يتبع ترتيب الإدخال.
        return (self.rule_code, self.reason_key, tuple(sorted(self.details.items())))


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """ما أنتجته قاعدة واحدة: نتائج، وتخطّيات، أو كلاهما.

    النوعان معًا لأن قاعدة قد تُنتج رقمًا لجزء وتعجز عن جزء: كوبونات نحسب
    خرقها وأخرى سجلّها ناقص. إعادة النتائج وحدها تُخفي النصف الثاني بصمت.
    """

    findings: tuple[Finding, ...] = ()
    skips: tuple[RuleSkip, ...] = ()

    @classmethod
    def skipped(cls, rule_code: str, reason_key: str, **details: str) -> RuleOutcome:
        return cls(skips=(RuleSkip(rule_code=rule_code, reason_key=reason_key, details=details),))

    @classmethod
    def of(cls, findings: Sequence[Finding]) -> RuleOutcome:
        return cls(findings=tuple(findings))
