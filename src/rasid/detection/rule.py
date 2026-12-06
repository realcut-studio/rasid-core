"""عقد قاعدة الكشف.

`architecture.md` §٤ يفرض خمسًا غير قابلة للتفاوض، وثلاث منها مفروضة هنا
بالبناء لا بالمراجعة:

- **النقاء** — التوقيع لا يقبل جلسة ولا عميل شبكة، والزمن يدخل من
  `Dataset.as_of`. قاعدة تريد الساعة لا تجد بابًا إليها.
- **بوابة الكفاية** — `requires` جزء من العقد، والمحرك يفحصها **قبل** النداء.
- **الحتمية** — `evaluate` متزامنة وبلا حالة، فنداءان بنفس `Dataset` يعطيان
  نفس النتيجة.

والاثنتان الباقيتان (`Decimal` فقط، وبلا نصوص مرئية) يفرضهما فحصا مشروع على
كامل `detection/`.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from rasid.detection.dataset import Dataset
from rasid.detection.finding import RuleOutcome
from rasid.domain.enums import Capability

REASON_CAPABILITY_MISSING = "detection.skip.capability_missing"
"""القدرة غير متاحة على هذا المتجر — لا صلاحية، أو تنتظر فحصًا حيًّا."""

REASON_RULE_DISABLED = "detection.skip.rule_disabled"
"""عُطّلت من `rule_configs`. تظهر للتاجر كذلك: التعطيل قرار لا عطل."""

REASON_RULE_NOT_IN_PLAN = "detection.skip.rule_not_in_plan"
"""القاعدة موجودة لكنها خارج حدود الباقة السارية."""

REASON_NO_DATA = "detection.skip.no_data"
"""لا صفوف أصلًا في نطاق القاعدة. تُفصل عن «حسبنا فلم نجد شيئًا»."""

REASON_AMOUNTS_MISSING = "detection.skip.order_amounts_missing"
"""طلبات بلا مبالغ حقيقية (`details_fetched_at IS NULL`).

الصفر في `grand_total` هناك **غياب لا قيمة** (V-24)، وجمعه يُنتج رقمًا يبدو
صغيرًا ومطمئنًا وهو ليس رقمًا أصلًا.
"""

REASON_USAGE_HISTORY_INCOMPLETE = "detection.skip.usage_history_incomplete"
"""عدّاد المنصة أكبر مما رصدنا ⇒ بدء العدّ خارج نافذتنا (`audit.md` A-1)."""

REASON_PAYMENT_SETTLEMENT_UNVERIFIED = "detection.skip.payment_settlement_unverified"
"""لا دليل دفع كامل، أو وُجد ردّ/إلغاء، فلا يُسمّى الخصم خسارة مؤكدة."""

REASON_USAGE_ORDER_AMBIGUOUS = "detection.skip.usage_order_ambiguous"
"""حدّ الاستخدام يشقّ وقائع لها الطابع الزمني نفسه، فلا نختار المتجاوز اعتباطًا."""

REASON_ATTRIBUTION_INFERRED = "detection.skip.attribution_inferred"
"""استخدامٌ مبلغُه منسوب بالاستنتاج لا بكود صريح (`audit.md` A-2).

يُعلن ولا يُسقط بصمت: الاستخدام واقع فعلًا، والذي ينقص هو نسبة **مبلغه** إلى
هذا الكوبون بعينه. إسقاطه بلا إعلان يجعل خسارة حقيقية تختفي في صفر صامت.
"""

REASON_ORDER_LINES_UNAVAILABLE = "detection.skip.order_lines_unavailable"
"""لا مصدر موثَّق لبنود الطلب (A-15) ⇒ لا معدل مبيعات بنافذة."""

REASON_COUPON_ACCEPTED_AFTER_EXPIRY = "detection.skip.coupon_accepted_after_expiry"
"""**تنبيه بلا مبلغ** (مراجعة المالك، 2026-10-02): الكوبون قُبل بعد انتهائه، لكن
الطلب أُلغي أو استُردّ فلم يخرج مال. لا خسارة، والكوبون مع ذلك ما زال يعمل —
وهذا ما يحتاج التاجر أن يعرفه ليوقفه. كان يُعلن «تعذّر التحقق من الدفع»، وهو
مضلّل: الاسترداد ثابت لا مجهول."""

REASON_COUPON_ACCEPTED_BEFORE_START = "detection.skip.coupon_accepted_before_start"
"""نظير السابق لبداية الصلاحية: قُبل قبل أن يبدأ، والطلب أُلغي أو استُردّ."""

NOTICE_REASONS = frozenset(
    {REASON_COUPON_ACCEPTED_AFTER_EXPIRY, REASON_COUPON_ACCEPTED_BEFORE_START}
)
"""أسبابٌ هي تنبيهات للتاجر لا نقص تغطية: تُعرض منفصلةً عن «ما لا نراه»."""

REASON_COUPON_EXPIRY_MISSING = "detection.skip.coupon_expiry_missing"
"""كوبون بلا تاريخ انتهاء: قاعدة «استخدام بعد الانتهاء» لا تستطيع الحكم عليه."""

REASON_COUPON_USAGE_LIMIT_UNUSABLE = "detection.skip.coupon_usage_limit_unusable"
"""حدّ استخدام غير قابل للاستعمال — `usage_limit <= 0` (`DET-20`).

**ودلالته عند المنصة غير معلومة**، والسؤال مفتوح في `assumptions.md` (Q-10).
قد يعني «بلا حدّ»، وقد يعني «موقوف»، وقد يكون قيمة افتراضية لحقل لم يُملأ.

والقراءة الحرفية — «صفر استخدامات مسموحة» — تجعل **كل** استخدام للكوبون
خسارة مؤكَّدة حرجة، أي مبلغًا ضخمًا مخترَعًا من افتراضٍ لم يُعايَر. والامتناع
المعلن هو الجواب الوحيد الذي لا يكذب: نقول للتاجر إننا لم نحكم على هذا
الكوبون ولماذا.
"""

REASON_CUSTOMER_REFERENCE_MISSING = "detection.skip.customer_reference_missing"
REASON_COUPON_IDENTITY_AMBIGUOUS = "detection.skip.coupon_identity_ambiguous"
"""كودٌ يطابق أكثر من كوبون بشروط مختلفة (يختلف بحالة الأحرف وحدها): لا نعرف
أيّها صاحب الاستخدام، فلا حكم عليه (`Dataset.ambiguous_coupon_codes`)."""
REASON_PRODUCT_PRICE_MISSING = "detection.skip.product_price_missing"
"""منتجٌ سالب الكمية بلا سعر في المنصة: قيمته المعرّضة غير معروفة، لا صفر."""
REASON_COUPON_COST_SHIPPING_ONLY = "detection.skip.coupon_cost_shipping_only"
"""استخدامٌ كلّ خصمه على الشحن: حصّة المنتجات صفر (`CON-06`)، ولا نحسب الشحن خسارة.

كان يُنتج «خسارة مؤكَّدة حرجة» بمبلغ صفر ريال — نتيجةٌ بلا مال تحتها، والمال
الحقيقي (الشحن المجاني) غائب عنها. الإعلان أصدق من صفرٍ يبدو رقمًا.
"""
"""استخدام كوبون بلا بصمة عميل لا يمكن إدخاله في حدّ الاستخدام لكل عميل."""

REASON_CURRENCY_MIXED = "detection.skip.currency_mixed"
"""صفّ بعملة تخالف عملة المتجر وصل إلى جمع القاعدة (`QA-10`).

المبلغان لا يُجمعان ولا يُحوَّلان (لا سعر صرف موثوق في البيانات)، وإسقاط
الصفّ بصمت يُنقص الرقم. القاعدة تعلن العجز وتترك بقية القواعد تعمل.
"""


@runtime_checkable
class LeakRule(Protocol):
    """ما يجب أن تقدّمه أي قاعدة كشف."""

    @property
    def code(self) -> str:
        """معرّف ثابت للأبد — مفتاح i18n ومفتاح بصمة ومفتاح إعدادات.

        تغييره يقطع تاريخ كل نتيجة سابقة ويُنشئها من جديد، فيُعامَل كأنه
        اسم عمود في قاعدة بيانات: لا يتغيّر بعد أول إصدار.
        """
        ...

    @property
    def version(self) -> int:
        """يتغيّر عند تغيّر المعادلة.

        يُسجَّل على الصفّ ولا يدخل البصمة: النتيجة تبقى هي هي ويتغيّر كيف
        حسبناها، فيرى التاجر تصحيحًا لا مشكلة جديدة.
        """
        ...

    @property
    def requires(self) -> frozenset[Capability]:
        """القدرات التي بدونها لا تعمل القاعدة أصلًا.

        يفحصها المحرك **قبل** `evaluate`، فتُنتج `RuleSkip` بدل رقم ناقص.
        وهذا هو الفرق العملي بين «لا خسارة لديك» و«لا نرى هذا الجزء».
        """
        ...

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        """يحسب. **بلا شبكة، بلا قاعدة، بلا ساعة.**

        بوابات **اكتمال البيانات** (لا القدرات) تُفحص هنا وتُعاد `RuleSkip`
        من داخل النتيجة: القدرة صفة متجر تُعرف قبل الحساب، والاكتمال صفة
        بيانات لا تُعرف إلا بالنظر فيها.
        """
        ...


def confidence_of(*, exact: bool) -> str:
    """يُبقي درجة الثقة قرارًا واحدًا في موضع واحد.

    ليست رقمًا يخترعه كل ملف: النتيجة المبنية على نسبة دقيقة من المنصة تختلف
    عن المبنية على استنتاج، والفرق يجب أن يظهر رقمًا في اللوحة لا نبرةً في
    النصّ.
    """
    return "1.000" if exact else "0.600"
