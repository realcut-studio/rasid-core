"""قواعد الكوبونات — وفيها يقع تصحيح `audit.md` A-1 و A-2.

أربع قواعد مستقلة لا واحدة، لأن **أدلتها تختلف جذريًا**:

| القاعدة | ما يثبتها | الفئة |
|---|---|---|
| `coupon.expired_use` | استخدام واحد بعد تاريخ الانتهاء | مؤكدة |
| `coupon.limit_breach` | ترتيب الاستخدامات **وسجلّ كامل** | مؤكدة |
| `coupon.inferred_cost` | خصم بلا كود ⇒ لا نعرف صاحبه | تقديرية بمدى |
| `coupon.no_usage_limit` | كوبون بلا سقف استُخدم | انكشاف |

دمجها في «قاعدة كوبونات» واحدة — كما في النسخة السابقة — يجعل نقص سجلٍّ واحد
يُعطّل الأربع، أو أسوأ: يُصدرها كلها بثقة أضعفها.

**وثلاثة حرّاس تسري على كل رقم هنا:**

1. `attribution == exact` وإلا فلا خسارة مؤكدة (A-2). الخصم بلا كود لا يُنسب
   لكوبون بعينه مهما بدا واضحًا.
2. `usage_history_complete` وإلا فلا حكم بتجاوز حدّ (A-1). عدّادنا محدود
   بنافذة السحب، وكوبون استُهلك قبلها يظهر بصفر خرق.
3. الطلب بمبالغ حقيقية (`has_amounts`) وإلا فالمبلغ صفر غياب لا صفر قيمة.

**وثلاثة تصحيحات دخلت في تدقيق 2026-08-16 (`DET-01..04`) — لا تُنقض:**

- **الترتيب يُقاس على التسلسل الكامل لا على المنسوب بدقة** (`DET-02`). استخدامٌ
  على طلبٍ لم تُجلب تفاصيله **استهلك مرّةً من الحدّ** ولو تعذّر تسعيره؛ فقصُّ
  المنسوب وحده يزحزح المواقع ويُخفي تجاوزًا واقعًا.
- **المال لا يُطالَب به مرتين** (`DET-01`). استخدامٌ بعد الانتهاء **وبعد الحدّ**
  واقعةٌ واحدة بمبلغ واحد، وقاعدتان تعلنانه كلٌّ على حدة تُنتجان ضعف الرقم في
  `actual_loss`. المطالبة لـ`coupon.expired_use` (دليلها قائم بذاته: واقعة
  مؤرَّخة واحدة)، و`coupon.limit_breach` تحسم ما طالبت به الأولى وتُعلن ذلك في
  `inputs`.
- **الدليل يعيد إثبات التسلسل** (`DET-03`). نتيجة تجاوز الحدّ تحمل الاستخدامات
  **التي استهلكت الحدّ** كذلك — بلا مبلغ، فهي إثبات موقع لا خسارة — وبدونها
  لا يستطيع قارئ التقرير أن يتحقّق من أن المعدود جاء بعد الحدّ فعلًا.

**ونقص المدخل يُعلن ولا يُسقط** (`DET-04`): استخدامٌ بلا طلب مسعَّر، أو مبلغٌ
منسوب بالاستنتاج، يخرج من الرقم ويدخل `RuleSkip` باسم كوبونه.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from rasid.core.money import Money
from rasid.detection.dataset import CouponRedemptionView, CouponView, Dataset, OrderView
from rasid.detection.finding import Evidence, Finding, RuleOutcome, RuleSkip
from rasid.detection.rule import (
    REASON_AMOUNTS_MISSING,
    REASON_ATTRIBUTION_INFERRED,
    REASON_COUPON_ACCEPTED_AFTER_EXPIRY,
    REASON_COUPON_ACCEPTED_BEFORE_START,
    REASON_COUPON_COST_SHIPPING_ONLY,
    REASON_COUPON_EXPIRY_MISSING,
    REASON_COUPON_IDENTITY_AMBIGUOUS,
    REASON_COUPON_USAGE_LIMIT_UNUSABLE,
    REASON_CUSTOMER_REFERENCE_MISSING,
    REASON_NO_DATA,
    REASON_PAYMENT_SETTLEMENT_UNVERIFIED,
    REASON_USAGE_HISTORY_INCOMPLETE,
    REASON_USAGE_ORDER_AMBIGUOUS,
    confidence_of,
)
from rasid.domain.enums import (
    Capability,
    DiscountSource,
    EvidenceKind,
    FindingCategory,
    OrderState,
    PaymentState,
    Severity,
)

EXACT_COST_CAPABILITIES = frozenset({Capability.coupons_read, Capability.coupon_exact_cost})

ORDER_AMOUNT_CAPABILITIES = frozenset({Capability.orders_read, Capability.order_amounts_breakdown})

SETTLED_ORDER_CAPABILITIES = frozenset({Capability.transactions_read})
"""**قدرة معلنة لا ضمنية** (`DET-04`).

كل قاعدة كوبون هنا تفتح الطلب وتسأل `has_amounts` قبل أن تعتدّ بمبلغ. متجرٌ
بلا هاتين القدرتين لا يُنتج رقمًا أصغر، بل لا يُنتج رقمًا: تُعلَن `RuleSkip`
ويراها التاجر في «ما لا نراه» بدل صفرٍ يظنّه براءة.
"""


def _priced(orders: Mapping[str, OrderView], row: CouponRedemptionView) -> bool:
    """هل خلف هذا الاستخدام طلبٌ بمبالغ حقيقية؟

    الطلب القادم من **قائمة** الطلبات يُكتب بأصفار (V-24)، فالصفر فيه غياب لا
    قيمة ولا يصلح دليلًا على مبلغ خصم.
    """
    order = orders.get(row.order_external_id)
    return order is not None and order.has_amounts


STORE_ZONE = timezone(timedelta(hours=3))
"""توقيت متاجر المنصة (الرياض، بلا توقيت صيفي) — نفس افتراض الموصّل للطوابع الساذجة."""

RELEASED_ORDER_STATES = frozenset({OrderState.cancelled, OrderState.refunded})
"""طلبٌ أُلغي أو رُدّ **لا يُعدّ من حدّ الكوبون**.

المنصة تفرض الحدّ عند الدفع، ودلالة عدّادها للطلب الملغى غير موثَّقة. فإن كانت
تُعيد الاستخدام إلى الحدّ عند الإلغاء، صار الطلب التالي داخل الحدّ لا فوقه.
عدُّ الملغى يُنتج «تجاوزًا» لم يقع في هذه القراءة؛ وإسقاطه أسوأ ما يفعله أن يُنقص
تجاوزًا حقيقيًّا في القراءة الأخرى. **الإنذار الكاذب أغلى من النقص** (قاعدة
المصداقية)، فالقراءة المحافظة هي المعتمدة. والطلب الذي لا نعرف حالته (خارج
النافذة) يبقى معدودًا كما كان (`DET-02`).

**وحالته تُقرأ ولو سبق الطلب النافذة** (`Dataset.redemption_order_states`): بدونها
كان طلبٌ ملغى قبل النافذة يحتلّ موضعًا، فتعرض باقةٌ قصيرة «خسارة مؤكَّدة» لا تعرضها
باقةٌ أطول لنفس الوقائع (حملة التدقيق الثالثة، 2026-09-29).
"""

UNPAID_PAYMENT_STATES = frozenset(
    {PaymentState.failed, PaymentState.pending, PaymentState.refunded}
)
"""طلبٌ فشل دفعه أو ما زال معلّقًا أو رُدّ مبلغه
**لا يحتلّ موضعًا في الحدّ** بنفس تعليل `RELEASED_ORDER_STATES`: المنصة تعدّ
الاستخدام على الطلب المدفوع (V-30). فالعميل الذي فشل دفعه ثم أعاد الطلب ودفع لم
يتجاوز الحدّ، وعدُّ المحاولة الفاشلة كان يجعل طلبه المدفوع «تجاوزًا مؤكَّدًا».

**و`cod_pending` ليست منها عمدًا:** الموصّل يشتقّها من **طريقة الدفع** لا من واقعة
(`normalizer._payment_state_of`)، فطلب الاستلام المسلَّم المقبوض يبقى `cod_pending`.
إسقاطه كان يُخفي كل استخدامٍ بالدفع عند الاستلام من الحدّ والانكشاف بلا أثر
(الجولة الثانية من حملة التدقيق الثالثة).
"""


def effective_expiry(coupon: CouponView) -> datetime | None:
    """آخر لحظة يصحّ فيها استخدام الكوبون.

    المنصة تُرسل تاريخ الانتهاء بمنتصف الليل (`2026-09-01 00:00:00`)، وهو **يوم**
    يختاره التاجر في لوحته. ودلالته غير موثَّقة: هل الكوبون صالح طوال ذلك اليوم؟
    القراءة الحرفية تجعل كل استخدام في يوم الانتهاء «بعد الانتهاء» — خسارة
    مؤكَّدة على استخدام سمحت به المنصة نفسها. فالتاريخ بمنتصف الليل (بتوقيت المتجر)
    يُقرأ **نهاية ذلك اليوم**، والوقت الصريح غير منتصف الليل يُقرأ كما هو.
    """
    expires = coupon.expires_at
    if expires is None:
        return None
    local = expires.astimezone(STORE_ZONE) if expires.tzinfo else expires
    if (local.hour, local.minute, local.second, local.microsecond) == (0, 0, 0, 0):
        return expires + timedelta(days=1)
    return expires


def _after_expiry(coupon: CouponView, row: CouponRedemptionView) -> bool:
    """بعد الانتهاء = بعد نهاية يوم الانتهاء، أو بعد الوقت الصريح نفسه.

    الوقت الصريح حدٌّ حصريّ من طرفه الأعلى: الاستخدام في لحظته صالح. وتاريخٌ
    بمنتصف الليل حدّه منتصف الليل التالي، ومن بلغه فقد تجاوز اليوم كلّه.
    """
    limit = effective_expiry(coupon)
    if limit is None:
        return False
    if limit == coupon.expires_at:
        return row.redeemed_at > limit
    return row.redeemed_at >= limit


def _counts_toward_limit(dataset: Dataset, row: CouponRedemptionView) -> bool:
    """هل يستهلك هذا الاستخدام مرّةً من الحدّ؟

    انظر `RELEASED_ORDER_STATES` و`UNPAID_PAYMENT_STATES`. والطلب الذي لا نعرفه
    أصلًا يبقى معدودًا (`DET-02`).
    """
    if dataset.refunded_by_transactions(row.order_external_id):
        return False
    states = dataset.order_states_of(row.order_external_id)
    if states is None:
        return True
    order_state, payment_state = states
    return order_state not in RELEASED_ORDER_STATES and payment_state not in UNPAID_PAYMENT_STATES


def _before_start(coupon: CouponView, row: CouponRedemptionView) -> bool:
    """الاستخدام في لحظة البداية نفسها **صالح** — الحدّ شامل من طرفه الأدنى."""
    return coupon.starts_at is not None and row.redeemed_at < coupon.starts_at


def _released(dataset: Dataset, row: CouponRedemptionView) -> bool:
    """طلب الاستخدام أُلغي أو استُردّ مبلغه: لم يخرج مال، والكوبون قُبل مع ذلك."""
    if dataset.refunded_by_transactions(row.order_external_id):
        return True
    states = dataset.order_states_of(row.order_external_id)
    if states is None:
        return False
    order_state, payment_state = states
    return order_state in RELEASED_ORDER_STATES or payment_state == PaymentState.refunded


def _judged_uses(dataset: Dataset, coupon: CouponView) -> int:
    """الاستخدامات التي تعدّها المنصة نفسها: المدفوعة غير الملغاة (V-30).

    المقارنة بعدّادنا المخزَّن (كل الصفوف بما فيها الملغاة) كانت تُعلن كوبونًا
    «ناقص السجل» ونحن نرى أكثر مما تقول المنصة — وهو ما يراه التاجر الآن رقمًا.
    """
    # حتى `as_of` لا حتى نهاية النافذة: عدّاد المنصة يعدّ حتى اليوم (الفحص النهائي).
    return sum(
        1
        for row in dataset.redemptions_through_as_of(coupon.code)
        if _counts_toward_limit(dataset, row)
    )


def _history_complete(dataset: Dataset, coupon: CouponView) -> bool:
    reported = coupon.reported_usage_count
    if reported is None:
        return _observed_complete(dataset)
    return reported >= 0 and reported == _judged_uses(dataset, coupon)


def _observed_complete(dataset: Dataset) -> bool:
    """المنصة لم تُعلن عدّادًا، ورأينا نحن كل طلبات المتجر بتفاصيلها (DA-33).

    عدّاد المنصة إن وصل يبقى الحكم: عدّادٌ يخالف رصدنا تعارضٌ نمتنع عنده، لا نتجاوزه.
    """
    return dataset.orders_complete_through is not None


def _claim_horizon(dataset: Dataset, coupon: CouponView) -> datetime | None:
    """آخر لحظة يجوز فيها الحكم بالموقع حين يقوم الاكتمال على رصدنا وحده.

    ما بعد آخر قراءة كاملة قد يسبقه استخدامٌ لم نره بعد، فيُترك للمزامنة التالية.
    """
    if coupon.reported_usage_count is None:
        return dataset.orders_complete_through
    return None


def _incomplete_entry(dataset: Dataset, coupon: CouponView) -> tuple[str, str, int]:
    reported = coupon.reported_usage_count
    return (
        coupon.code,
        "" if reported is None or reported < 0 else str(reported),
        _judged_uses(dataset, coupon),
    )


def _declared_incomplete(
    rule_code: str, entries: Sequence[tuple[str, str, int]]
) -> tuple[RuleSkip, ...]:
    """إعلانٌ لكل كوبون بعدّاد المنصة وعدّادنا — **الرقمان يصلان التاجر**."""
    return tuple(
        RuleSkip(
            rule_code=rule_code,
            reason_key=REASON_USAGE_HISTORY_INCOMPLETE,
            details={"coupon": code, "reported": reported, "observed": str(observed)},
        )
        for code, reported, observed in sorted(set(entries))
    )


def _declared_accepted(
    rule_code: str, reason_key: str, entries: Sequence[tuple[str, int]]
) -> tuple[RuleSkip, ...]:
    return tuple(
        RuleSkip(
            rule_code=rule_code,
            reason_key=reason_key,
            details={"coupon": code, "orders": str(count)},
        )
        for code, count in sorted(entries)
    )


def _valid_uses(dataset: Dataset, coupon: CouponView) -> dict[str, str]:
    """الاستخدامات داخل صلاحية الكوبون في النافذة — **لا تُحسب، وتُذكر**.

    مراجعة المالك (G01، 2026-10-02): تاجرٌ يتذكّر ثلاثة استخدامات ويرى خسارةً على
    واحد يظنّ أننا نسينا اثنين. فالنتيجة تقول كم استخدامًا كان والكوبون صالح وكم
    بلغ خصمها، لتشرح الواجهة لماذا لم تُحسب: خصمٌ وافق عليه التاجر حين أنشأ
    الكوبون. المدفوعة غير الملغاة وحدها، كما تعدّها المنصة.
    """
    rows = [
        row
        for row in dataset.redemptions_of(coupon.code)
        if dataset.in_report_window(row.redeemed_at)
        and _counts_toward_limit(dataset, row)
        and not _after_expiry(coupon, row)
        and not _before_start(coupon, row)
    ]
    return {
        "valid_uses": str(len(rows)),
        "valid_amount": str(_sum(rows, dataset.currency).amount),
        # كوبونٌ بحدّ استخدام: بعض هذه قد يكون تجاوزًا محسوبًا في نتيجة الحدّ، فلا
        # تقول الواجهة «وافقت عليها كلها» (الفحص النهائي، 2026-10-03).
        "coupon_limited": "true"
        if coupon.usage_limit is not None or coupon.usage_limit_per_customer is not None
        else "false",
    }


def _redemption_key(row: CouponRedemptionView) -> tuple[str, str, str, str]:
    """هوية ثابتة لواقعة تُستعمل لمنع المطالبة بالريال نفسه مرتين."""
    return (
        row.coupon_code,
        row.order_external_id,
        row.redeemed_at.isoformat(),
        str(row.discount_amount.amount),
    )


def _provable(
    dataset: Dataset,
    orders: Mapping[str, OrderView],
    rows: Iterable[CouponRedemptionView],
) -> tuple[list[CouponRedemptionView], bool, bool, list[CouponRedemptionView], bool, int]:
    """يفصل ما يصلح أساسًا لخسارة مؤكدة، ويقول **لماذا** سقط ما سقط.

    الرايتان الراجعتان ليستا تفصيلًا تقنيًا: كلٌّ منهما تصير `RuleSkip` باسمها.
    «مبلغ لم يُنسب بكود» غير «طلب لم تُجلب تفاصيله»، وخلطهما في رسالة واحدة
    يجعل التاجر يصلح الخطأ الآخر.
    """
    kept: list[CouponRedemptionView] = []
    saw_inferred = False
    saw_unpriced = False
    unsettled: list[CouponRedemptionView] = []
    saw_shipping_only = False
    released = 0
    for row in rows:
        if not row.is_exact:
            saw_inferred = True
        elif _released(dataset, row):
            # قُبل الكوبون والمال لم يخرج: تنبيه لا خسارة ولا «دفعٌ لم يثبت».
            released += 1
        elif not _priced(orders, row):
            saw_unpriced = True
        elif not row.discount_amount.is_positive:
            # خصمٌ كلّه شحن: حصّة المنتجات صفر (`REASON_COUPON_COST_SHIPPING_ONLY`).
            saw_shipping_only = True
        elif not dataset.order_is_fully_settled(row.order_external_id):
            unsettled.append(row)
        else:
            kept.append(row)
    return kept, saw_inferred, saw_unpriced, unsettled, saw_shipping_only, released


def _would_be_provable(
    dataset: Dataset, orders: Mapping[str, OrderView], row: CouponRedemptionView
) -> bool:
    """هل تقبل بوابة الدليل هذا الاستخدام؟ — لحسم `DET-01` على ما يُطالَب به فعلًا."""
    return bool(_provable(dataset, orders, (row,))[0])


def _provable_with_gaps(
    dataset: Dataset,
    orders: Mapping[str, OrderView],
    rows: Iterable[CouponRedemptionView],
    *,
    coupon_code: str,
    inferred: list[str],
    unpriced: list[str],
    unsettled: list[str],
    shipping_only: list[str],
    released: list[tuple[str, int]] | None = None,
    unverified: list[CouponRedemptionView] | None = None,
) -> list[CouponRedemptionView]:
    """يفحص الدليل ويجمع أسباب النقص من دون تكرار فروع القاعدة.

    `released` لقاعدتي التاريخ وحدهما: قبولٌ بعد الانتهاء أو قبل البداية على طلبٍ
    أُلغي أو استُردّ تنبيهٌ للتاجر. وقاعدةٌ لا تمرّره يبقى الطلب عندها «دفعًا لم
    يثبت» كما كان.

    و`unverified` يجمع ما ثبتت مخالفته ولم يثبت دفعه من المنصة، وطلبه ليس مما لم
    يُدفع أصلًا (DA-34): يصير نتيجةً تقديرية بمدى بدل سطرٍ في «ما لا نراه».
    """
    kept, saw_inferred, saw_unpriced, unsettled_rows, saw_shipping_only, released_rows = _provable(
        dataset, orders, rows
    )
    saw_unsettled = False
    for row in unsettled_rows:
        if unverified is not None and _may_have_paid(dataset, row):
            unverified.append(row)
        else:
            saw_unsettled = True
    if released_rows:
        if released is None:
            saw_unsettled = True
        else:
            released.append((coupon_code, released_rows))
    if saw_inferred:
        inferred.append(coupon_code)
    if saw_unpriced:
        unpriced.append(coupon_code)
    if saw_unsettled:
        unsettled.append(coupon_code)
    if saw_shipping_only:
        shipping_only.append(coupon_code)
    return kept


NOT_PAID_STATES = frozenset(
    {
        PaymentState.failed,
        PaymentState.pending,
        PaymentState.refunded,
        PaymentState.partially_refunded,
    }
)
"""حالات دفعٍ يُعرف فيها أن المال لم يُحصَّل كاملًا — لا تصير «خسارة تقديرية»."""


def _may_have_paid(dataset: Dataset, row: CouponRedemptionView) -> bool:
    """طلبٌ لا يثبت سجلّ المنصة دفعه، ولا يُعرف أنه لم يُدفع: تحويل بنكي، دفعٌ عند
    الاستلام، أو حالة لا نعرفها. مداه من صفر (لم يُدفع) إلى الخصم كله (دُفع)."""
    states = dataset.order_states_of(row.order_external_id)
    return (
        states is not None
        and states[1] not in NOT_PAID_STATES
        and not dataset.has_refund_transaction(row.order_external_id)
    )


LIMITATION_PAYMENT_UNVERIFIED = "finding.limitation.payment_unverified"
"""نصّ تحت المبلغ: المنصة لم تُظهر دفع هذه الطلبات، فالمبلغ مدى لا خسارة مؤكدة."""


def _unverified_finding(
    *,
    rule_code: str,
    rule_version: int,
    coupon: CouponView,
    subject: str,
    rows: Sequence[CouponRedemptionView],
    currency: str,
    title_key: str,
    reason_key: str,
    inputs: Mapping[str, str],
) -> Finding:
    """المخالفة مؤكدة بتاريخها أو موقعها، والدفع غير مثبت من المنصة (DA-34).

    **خسارة تقديرية بمدى `[0، الخصم]`** لا مؤكدة: إن لم يُدفع الطلب فلا مال
    خرج، وإن دُفع فالخصم كله خسارة. ولا تدخل الرقم الرئيسي. وحين يظهر الدفع في
    المنصة تختفي هذه النتيجة (بصمتها مختلفة) وتظهر المؤكدة مكانها.
    """
    amount = _sum(rows, currency)
    return Finding(
        rule_code=rule_code,
        rule_version=rule_version,
        category=FindingCategory.estimated_loss,
        severity=Severity.medium,
        confidence_score=Decimal(confidence_of(exact=False)),
        amount=amount,
        amount_low=Money.zero(currency),
        amount_high=amount,
        subject=f"{subject}|unverified",
        formula=(
            "sum(redemption.discount_amount) for uses that break the coupon's terms on "
            "orders whose payment the platform's transactions log does not show, excluding "
            "orders known unpaid, failed or refunded; range [0, amount]"
        ),
        inputs={
            **inputs,
            "redemptions": str(len(rows)),
            "amount": str(amount.amount),
            "amount_low": "0",
            "amount_high": str(amount.amount),
            "payment_verified": "false",
        },
        title_key=title_key,
        body_key="finding.coupon.payment_unverified.body",
        recommendation_key="finding.coupon.payment_unverified.recommendation",
        params={
            "coupon": coupon.code,
            "count": str(len(rows)),
            "limitation_key": LIMITATION_PAYMENT_UNVERIFIED,
        },
        evidence=tuple(_evidence_of(row, reason_key) for row in rows),
        affected_orders_count=len({row.order_external_id for row in rows}),
    )


def _limit_boundary_is_ambiguous(rows: Sequence[CouponRedemptionView], limit: int) -> bool:
    """هل يشقّ الحدّ مجموعة وقائع لا نملك ترتيبًا زمنيًا بينها؟"""
    return 0 < limit < len(rows) and rows[limit - 1].redeemed_at == rows[limit].redeemed_at


def _usable(limit: int | None) -> int | None:
    """الحدّ إن كان قابلًا للحكم عليه، وإلا `None` (`DET-20`)."""
    return limit if limit is not None and limit > 0 else None


def _has_unusable_limit(coupon: CouponView) -> bool:
    """حدٌّ معلَن لكنه غير قابل للاستعمال — `DET-20`.

    `None` يعني «بلا حدّ» وهو معنى واضح. والصفر معنًى **مجهول**: قد يكون
    «بلا حدّ»، أو «موقوف»، أو قيمة افتراضية لحقل لم يُملأ. والسالب لا معنى
    له تحت أي قراءة.
    """
    return any(
        limit is not None and limit <= 0
        for limit in (coupon.usage_limit, coupon.usage_limit_per_customer)
    )


def _declared(rule_code: str, reason_key: str, coupons: Sequence[str]) -> tuple[RuleSkip, ...]:
    if not coupons:
        return ()
    return (
        RuleSkip(
            rule_code=rule_code,
            reason_key=reason_key,
            details={"coupons": ",".join(sorted(set(coupons)))},
        ),
    )


def _evidence_of(
    row: CouponRedemptionView, reason_key: str, *, with_amount: bool = True
) -> Evidence:
    """`with_amount=False` لدليل **موقع** لا دليل مال.

    الاستخدام الذي استهلك الحدّ يثبت أن ما بعده جاء بعد الحدّ، وليس خسارة في
    ذاته. حمله لمبلغ يجعل عمود المبالغ في جدول الأدلة يزيد على مبلغ النتيجة،
    وهو أسرع طريق لأن يظنّ التاجر أننا نخفي شيئًا.
    """
    return Evidence(
        kind=EvidenceKind.coupon_redemption,
        ref_external_id=row.order_external_id,
        amount=row.discount_amount if with_amount else None,
        occurred_at=row.redeemed_at,
        reason_key=reason_key,
        data={"coupon": row.coupon_code},
    )


def _sum(rows: Sequence[CouponRedemptionView], currency: str) -> Money:
    total = Money.zero(currency)
    for row in rows:
        total = total + row.discount_amount
    return total


LIMITATION_COUPON_DATES_CURRENT = "finding.limitation.coupon_dates_current"
LIMITATION_COUPON_LIMIT_CURRENT = "finding.limitation.coupon_limit_current"
"""**المنصة تعطي شروط الكوبون الحالية لا سجل تعديلها** (حمولة `coupons` الموثّقة بلا
`updated_at`). فتاجرٌ خفّض حدّ الاستخدام أو قدّم تاريخ الانتهاء أو أخّر البدء **بعد**
وقوع الاستخدامات يرى نتيجةً على شرطٍ لم يكن قائمًا وقتها. لا دليل عندنا على التعديل
ولا على غيابه، فالنتيجة تبقى بأرقامها وتحمل هذا التنبيه تحت المبلغ (`limitation_key`).
"""


class ExpiredCouponUseRule:
    """خصم صُرف على استخدام **بعد تاريخ انتهاء الكوبون**.

    أنظف حالة خسارة مؤكدة في المنتج كله: الواقعة مؤرَّخة، والمبلغ منسوب
    بدقة من المنصة، والشرط المخالَف منشور في الكوبون نفسه. لا تقدير ولا
    استنتاج في أي خطوة.

    **ولا تحتاج `usage_history_complete`** بخلاف أختها: استخدام واحد بعد
    الانتهاء يثبت نفسه بنفسه، ولا يتوقّف على رؤية بقية السجل.

    **ولهذا الاكتفاء الذاتي هي صاحبة الأسبقية عند التداخل** (`DET-01`): حين
    يكون الاستخدام بعد الانتهاء وبعد الحدّ معًا، تطالب به هذه وتتنحّى الأخرى.
    """

    code = "coupon.expired_use"
    version = 11
    requires = EXACT_COST_CAPABILITIES | ORDER_AMOUNT_CAPABILITIES | SETTLED_ORDER_CAPABILITIES

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        if not dataset.coupons:
            return RuleOutcome.skipped(self.code, REASON_NO_DATA)

        orders = dataset.orders_by_external_id()
        findings = []
        missing_expiry: list[str] = []
        inferred: list[str] = []
        unpriced: list[str] = []
        unsettled: list[str] = []
        shipping_only: list[str] = []
        ambiguous_identity: list[str] = []
        released: list[tuple[str, int]] = []
        incomplete_entries: list[tuple[str, str, int]] = []
        for coupon in dataset.coupons:
            if coupon.code.casefold() in dataset.ambiguous_coupon_codes:
                ambiguous_identity.append(coupon.code)
                continue
            if coupon.expires_at is None:
                missing_expiry.append(coupon.code)
                continue
            # **الصفر الصامت فوق سجلّ ناقص ممنوع** (`DET-21`). كوبونٌ تقول
            # المنصة إنه استُخدم ٣٠٠ مرّة ونحن نرى واحدة: «صفر ريال بعد
            # الانتهاء» جوابٌ عن ٢٩٩ استخدامًا لم نرها، لا عن الكوبون.
            #
            # وكان التبرير أن هذه القاعدة **مكتفية ذاتيًّا**: استخدامٌ واحد
            # بعد الانتهاء يثبت نفسه. وذلك صحيح لما **نجده** — ولا يصحّ لما
            # لا نجده. فالاكتفاء يبقى في الإثبات، والإعلان يلزم في النفي،
            # وهو نفس ما تفعله أختها في `:397`.
            if not _history_complete(dataset, coupon):
                incomplete_entries.append(_incomplete_entry(dataset, coupon))
            breached = [
                row
                for row in dataset.redemptions_of(coupon.code)
                if dataset.in_report_window(row.redeemed_at) and _after_expiry(coupon, row)
            ]
            unverified: list[CouponRedemptionView] = []
            rows = _provable_with_gaps(
                dataset,
                orders,
                breached,
                coupon_code=coupon.code,
                inferred=inferred,
                unpriced=unpriced,
                unsettled=unsettled,
                shipping_only=shipping_only,
                released=released,
                unverified=unverified,
            )
            if rows:
                findings.append(self._finding(coupon, rows, dataset))
            if unverified:
                findings.append(
                    _unverified_finding(
                        rule_code=self.code,
                        rule_version=self.version,
                        coupon=coupon,
                        subject=coupon.subject,
                        rows=unverified,
                        currency=dataset.currency,
                        title_key="finding.coupon.expired_use.title",
                        reason_key="evidence.coupon.used_after_expiry",
                        inputs={
                            "expires_at": coupon.expires_at.isoformat() if coupon.expires_at else ""
                        },
                    )
                )
        return RuleOutcome(
            findings=tuple(findings),
            skips=(
                _declared(self.code, REASON_COUPON_EXPIRY_MISSING, missing_expiry)
                + _declared(self.code, REASON_COUPON_IDENTITY_AMBIGUOUS, ambiguous_identity)
                + _declared_incomplete(self.code, incomplete_entries)
                + _declared_accepted(self.code, REASON_COUPON_ACCEPTED_AFTER_EXPIRY, released)
                + _declared(self.code, REASON_ATTRIBUTION_INFERRED, inferred)
                + _declared(self.code, REASON_AMOUNTS_MISSING, unpriced)
                + _declared(self.code, REASON_PAYMENT_SETTLEMENT_UNVERIFIED, unsettled)
                + _declared(self.code, REASON_COUPON_COST_SHIPPING_ONLY, shipping_only)
            ),
        )

    def _finding(
        self, coupon: CouponView, rows: Sequence[CouponRedemptionView], dataset: Dataset
    ) -> Finding:
        amount = _sum(rows, dataset.currency)
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.actual_loss,
            severity=Severity.high,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=amount,
            subject=coupon.subject,
            formula=(
                "sum(redemption.discount_amount where redeemed_at is after the coupon's "
                "effective expiry: the end of the expiry day (store time) when expires_at is "
                "store midnight, else expires_at itself) on exact, priced, fully settled "
                "orders within report_window"
            ),
            inputs={
                "redemptions": str(len(rows)),
                "expires_at": coupon.expires_at.isoformat() if coupon.expires_at else "",
                "effective_expiry": expiry.isoformat()
                if (expiry := effective_expiry(coupon))
                else "",
                "amount": str(amount.amount),
                **_valid_uses(dataset, coupon),
            },
            title_key="finding.coupon.expired_use.title",
            body_key="finding.coupon.expired_use.body",
            recommendation_key="finding.coupon.expired_use.recommendation",
            params={
                "coupon": coupon.code,
                "count": str(len(rows)),
                "limitation_key": LIMITATION_COUPON_DATES_CURRENT,
            },
            evidence=tuple(_evidence_of(row, "evidence.coupon.used_after_expiry") for row in rows),
            affected_orders_count=len({row.order_external_id for row in rows}),
        )


class EarlyCouponUseRule:
    """خصم صُرف قبل أن تبدأ صلاحية الكوبون.

    الواقعة مؤكدة بالشروط نفسها لقاعدة الانتهاء: استخدام مؤرَّخ، وكلفة منسوبة
    بدقة، وطلب بمبالغ حقيقية. وإذا كانت بيانات الكوبون متناقضة بحيث يقع
    الاستخدام بعد الانتهاء وقبل البداية معًا، تبقى الأسبقية لقاعدة الانتهاء
    حفاظًا على بصمة المشكلة التاريخية ومنع مضاعفة `actual_loss`.
    """

    code = "coupon.early_use"
    version = 9
    requires = EXACT_COST_CAPABILITIES | ORDER_AMOUNT_CAPABILITIES | SETTLED_ORDER_CAPABILITIES

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        applicable = [coupon for coupon in dataset.coupons if coupon.starts_at is not None]
        if not applicable:
            return RuleOutcome.skipped(self.code, REASON_NO_DATA)

        orders = dataset.orders_by_external_id()
        expiry_runs = dataset.will_run(ExpiredCouponUseRule.code)
        findings: list[Finding] = []
        inferred: list[str] = []
        unpriced: list[str] = []
        unsettled: list[str] = []
        shipping_only: list[str] = []
        ambiguous_identity: list[str] = []
        released: list[tuple[str, int]] = []
        incomplete_entries: list[tuple[str, str, int]] = []
        for coupon in applicable:
            if coupon.code.casefold() in dataset.ambiguous_coupon_codes:
                ambiguous_identity.append(coupon.code)
                continue
            if not _history_complete(dataset, coupon):
                incomplete_entries.append(_incomplete_entry(dataset, coupon))
            breached = [
                row
                for row in dataset.redemptions_of(coupon.code)
                if dataset.in_report_window(row.redeemed_at)
                and _before_start(coupon, row)
                and not (expiry_runs and _after_expiry(coupon, row))
            ]
            unverified: list[CouponRedemptionView] = []
            rows = _provable_with_gaps(
                dataset,
                orders,
                breached,
                coupon_code=coupon.code,
                inferred=inferred,
                unpriced=unpriced,
                unsettled=unsettled,
                shipping_only=shipping_only,
                released=released,
                unverified=unverified,
            )
            if rows:
                findings.append(self._finding(coupon, rows, dataset))
            if unverified:
                findings.append(
                    _unverified_finding(
                        rule_code=self.code,
                        rule_version=self.version,
                        coupon=coupon,
                        subject=coupon.subject,
                        rows=unverified,
                        currency=dataset.currency,
                        title_key="finding.coupon.early_use.title",
                        reason_key="evidence.coupon.used_before_start",
                        inputs={
                            "starts_at": coupon.starts_at.isoformat() if coupon.starts_at else ""
                        },
                    )
                )
        return RuleOutcome(
            findings=tuple(findings),
            skips=(
                # الالتباس يُعلن هنا كما في أخواتها (MUT-01، طفرات مستقل): صفرٌ بلا
                # إعلان كان يُقرأ فحصًا مكتملًا.
                _declared(self.code, REASON_COUPON_IDENTITY_AMBIGUOUS, ambiguous_identity)
                + _declared_incomplete(self.code, incomplete_entries)
                + _declared_accepted(self.code, REASON_COUPON_ACCEPTED_BEFORE_START, released)
                + _declared(self.code, REASON_ATTRIBUTION_INFERRED, inferred)
                + _declared(self.code, REASON_AMOUNTS_MISSING, unpriced)
                + _declared(self.code, REASON_PAYMENT_SETTLEMENT_UNVERIFIED, unsettled)
                + _declared(self.code, REASON_COUPON_COST_SHIPPING_ONLY, shipping_only)
            ),
        )

    def _finding(
        self, coupon: CouponView, rows: Sequence[CouponRedemptionView], dataset: Dataset
    ) -> Finding:
        amount = _sum(rows, dataset.currency)
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.actual_loss,
            severity=Severity.high,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=amount,
            subject=coupon.subject,
            formula=(
                "sum(redemption.discount_amount where redeemed_at < coupon.starts_at) "
                "within report_window excluding redemptions counted by coupon.expired_use"
            ),
            inputs={
                "redemptions": str(len(rows)),
                "starts_at": coupon.starts_at.isoformat() if coupon.starts_at else "",
                "amount": str(amount.amount),
                **_valid_uses(dataset, coupon),
            },
            title_key="finding.coupon.early_use.title",
            body_key="finding.coupon.early_use.body",
            recommendation_key="finding.coupon.early_use.recommendation",
            params={
                "coupon": coupon.code,
                "count": str(len(rows)),
                "limitation_key": LIMITATION_COUPON_DATES_CURRENT,
            },
            evidence=tuple(_evidence_of(row, "evidence.coupon.used_before_start") for row in rows),
            affected_orders_count=len({row.order_external_id for row in rows}),
        )


class CouponLimitBreachRule:
    """استخدامات تجاوزت حدّ الكوبون المعلن.

    **هنا يقع تصحيح `audit.md` A-1 حرفيًا.** النسخة السابقة حكمت بالتجاوز
    على `index >= limit` حيث `index` ترتيب الطلب **داخل بياناتنا**: كوبون
    حدّه ١٠٠ استُخدم ٣٠٠ مرة قبل نافذة السحب كان يُبلَّغ عنه بصفر خرق.

    الحارس هنا `usage_history_complete`: إن كان عدّاد المنصة أكبر مما رصدنا،
    فبداية العدّ خارج نافذتنا و**لا يجوز الجزم** — تُنتج القاعدة تخطّيًا معلنًا
    لا رقمًا.

    **وثلاث خطوات مرتّبة عمدًا، وعكسها يُنتج رقمًا خاطئًا:**

    1. **الموقع أولًا، على التسلسل الكامل** (`DET-02`). كل صفّ استخدام استهلك
       مرّةً من الحدّ — حتى الذي تعذّر تسعيره. قصُّ المنسوب بدقة وحده يجعل
       استخدامًا على طلبٍ بلا تفاصيل يختفي من العدّ فيبدو التالي داخل الحدّ.
    2. **ثم حسم ما طالبت به `coupon.expired_use`** (`DET-01`)، وبشرط أن تكون
       تلك القاعدة عاملةً على هذا المتجر — فتعطيلها من `rule_configs` يعيد
       المبلغ إلى هنا بدل أن يسقط من التقرير كلّه.
    3. **ثم بوابة الدليل**: `exact` وطلبٌ مسعَّر. وما يسقط هنا يُعلن باسم
       كوبونه لا يُبتلع.
    """

    code = "coupon.limit_breach"
    version = 15
    """١١: الاستخدام غير المشروع بتاريخه لا يحتلّ موضعًا ولو خرج طلبه من النافذة.
    ١٢: بلا عدّاد من المنصة يُحكم برصدنا إن قرأنا كل الطلبات (DA-33).
    ١٣: الردّ المثبت بالسجلّ يحرّر الموضع، والمخالفة بلا دفعٍ مثبت تقديرٌ بمدى (DA-34).
    ١٤: ردٌّ جزئي في السجلّ يُخرج الطلب من التقدير ولو تأخّرت حالة دفعه.
    ١٥: الكود الملتبس يبقى ملتبسًا بعد إعادة بناء المحرك للبيانات (ORACLE-01)."""
    requires = (
        EXACT_COST_CAPABILITIES
        | ORDER_AMOUNT_CAPABILITIES
        | SETTLED_ORDER_CAPABILITIES
        | frozenset({Capability.coupon_usage_limits})
    )

    def evaluate(self, dataset: Dataset) -> RuleOutcome:  # noqa: PLR0912, PLR0915
        declared = [
            row
            for row in dataset.coupons
            if row.usage_limit is not None or row.usage_limit_per_customer is not None
        ]
        # **حدٌّ ≤ صفر لا يُحسب عليه، ويُعلن** (`DET-20`). القراءة الحرفية
        # («صفر استخدامات مسموحة») تجعل كل استخدام خسارة مؤكَّدة حرجة —
        # مبلغًا ضخمًا مبنيًّا على افتراضٍ لم يُعايَر على ردّ المنصة. ودلالة
        # الصفر سؤالٌ مفتوح في `assumptions.md` (Q-10)، فالامتناع المعلن هو
        # الجواب الوحيد الذي لا يكذب. والسالب مرفوض عند الحدّ أصلًا (قيد
        # `coupon_usage_limits_positive`)، وهذا الشرط يغطّيه احتياطًا.
        #
        # **وكلّ حدٍّ يُحكم عليه وحده** (حملة التدقيق الرابعة): حدٌّ لكل عميل بصفر
        # كان يُسقط حدًّا عامًّا صالحًا معه، فيختفي تجاوزٌ مؤكَّد خلف «حدّ غير قابل
        # للاستعمال» و«لا بيانات كافية».
        unusable = [row.code for row in declared if _has_unusable_limit(row)]
        limited = [
            row
            for row in declared
            if _usable(row.usage_limit) is not None
            or _usable(row.usage_limit_per_customer) is not None
        ]
        if not limited:
            return RuleOutcome(
                skips=(() if unusable else RuleOutcome.skipped(self.code, REASON_NO_DATA).skips)
                + _declared(self.code, REASON_COUPON_USAGE_LIMIT_UNUSABLE, unusable)
            )

        orders = dataset.orders_by_external_id()
        # القاعدة نقيّة ولا ترى مخرجات غيرها، لكنها تسأل المحرك **هل ستعمل
        # الأخرى؟** — وهو كل ما يلزم ليكون الحسم صحيحًا: مبلغٌ نتنازل عنه
        # لقاعدة لن تعمل يسقط من التقرير كلّه، وذلك نقصٌ صامت لا تنازل.
        #
        # وكان هذا يقرأ `rule_configs` وحدها، فيرى التعطيل اليدوي ولا يرى
        # منعَ الباقة — فباقةٌ تُتيح هذه وتمنع تلك كانت تعرض ٦٥ مكان ١٣٠.
        expired_use_runs = dataset.will_run(ExpiredCouponUseRule.code)
        early_use_runs = dataset.will_run(EarlyCouponUseRule.code)

        findings = []
        incomplete: list[tuple[str, str, int]] = []
        inferred: list[str] = []
        unpriced: list[str] = []
        unsettled: list[str] = []
        shipping_only: list[str] = []
        ambiguous: list[str] = []
        missing_customer: list[str] = []
        ambiguous_identity: list[str] = []
        for coupon in limited:
            if coupon.code.casefold() in dataset.ambiguous_coupon_codes:
                ambiguous_identity.append(coupon.code)
                continue
            # الطلب الملغى أو المردود لا يحتلّ موضعًا في الحدّ (`RELEASED_ORDER_STATES`).
            sequence = [
                row
                for row in dataset.redemptions_of(coupon.code)
                if _counts_toward_limit(dataset, row)
            ]
            # **الاكتمال يُقاس بما تعدّه المنصة نفسها.** عدّادها يحسب الطلبات المدفوعة
            # (V-30)، وعدّادنا المخزَّن يحسب كل الصفوف بما فيها الملغاة. مقارنتهما
            # كانت تُكمل السجلّ صدفةً فوق استخدامٍ لم نره (فيضيع تجاوزٌ حقيقي بصمت)،
            # أو تُعلنه ناقصًا ونحن نرى أكثر (حملة التدقيق الثالثة). فالمقارنة هنا
            # بالتسلسل الذي يُحكم عليه فعلًا.
            if not _history_complete(dataset, coupon):
                incomplete.append(_incomplete_entry(dataset, coupon))
                continue
            horizon = _claim_horizon(dataset, coupon)
            globally_claimed: set[tuple[str, str, str, str]] = set()

            # **الاستخدام غير المشروع لا يحتلّ موضعًا** (حملة التدقيق الرابعة). ما
            # تطالب به قاعدتا التاريخ، وما تجاوز حدّ عميله، كان يبقى في التسلسل
            # فيدفع استخدامًا مشروعًا لاحقًا خارج الحدّ: تجاوزٌ واحد يُحتسب مرتين
            # خسارةً مؤكَّدة، والمجموع يتغيّر بترتيب العملاء. لو رُفض ذلك الاستخدام
            # لوقع التالي داخل الحدّ — كما لا يحتلّ الطلب الملغى موضعًا (DA-17).
            #
            # **والحكم بالتاريخ وحده، لا بقابلية المطالبة** (الفحص النهائي، 2026-10-03).
            # كان الاستبعاد مشروطًا بأن تثبت قاعدة التاريخ مبلغه، والإثبات يحتاج طلبه
            # داخل النافذة. فحين تتجاوز النافذةُ استخدامًا مبكرًا، يعود يحتلّ موضع
            # عميله ويصير استخدامه التالي المشروع «تجاوزًا مؤكَّدًا» بلا واقعة جديدة:
            # خسارةٌ تظهر بمرور الأيام. وتقسيم النافذة كان يطالب بأكثر من مجموعها.
            def illegitimate_by_dates(
                row: CouponRedemptionView, coupon: CouponView = coupon
            ) -> str:
                after_expiry = expired_use_runs and _after_expiry(coupon, row)
                before_start = early_use_runs and not after_expiry and _before_start(coupon, row)
                return "expired" if after_expiry else "early" if before_start else ""

            def claimed_here(row: CouponRedemptionView) -> bool:
                """هل تطالب به قاعدة التاريخ في هذه التشغيلة؟ — لعدّادات الإحالة وحدها."""
                return dataset.in_report_window(row.redeemed_at) and _would_be_provable(
                    dataset, orders, row
                )

            date_claims = {_redemption_key(row): illegitimate_by_dates(row) for row in sequence}
            legitimate = [row for row in sequence if not date_claims[_redemption_key(row)]]
            expired_excluded = sum(
                1
                for row in sequence
                if date_claims[_redemption_key(row)] == "expired" and claimed_here(row)
            )
            early_excluded = sum(
                1
                for row in sequence
                if date_claims[_redemption_key(row)] == "early" and claimed_here(row)
            )

            customer_limit = _usable(coupon.usage_limit_per_customer)
            groups: dict[str, list[CouponRedemptionView]] = {}
            if customer_limit is not None:
                for row in legitimate:
                    if row.customer_ref is None:
                        missing_customer.append(coupon.code)
                        continue
                    groups.setdefault(row.customer_ref, []).append(row)
            customer_excess: set[tuple[str, str, str, str]] = set()
            ambiguous_customers: set[str] = set()
            for customer_ref, customer_sequence in groups.items():
                if customer_limit is None:  # pragma: no cover — المجموعات تُبنى معه فقط
                    break
                if _limit_boundary_is_ambiguous(customer_sequence, customer_limit):
                    ambiguous_customers.add(customer_ref)
                    continue
                customer_excess.update(
                    _redemption_key(row) for row in customer_sequence[customer_limit:]
                )

            if (limit := _usable(coupon.usage_limit)) is not None:
                positioned = [
                    row for row in legitimate if _redemption_key(row) not in customer_excess
                ]
                if _limit_boundary_is_ambiguous(positioned, limit):
                    ambiguous.append(coupon.code)
                    within, beyond = [], []
                else:
                    within, beyond = list(positioned[:limit]), list(positioned[limit:])
                claimable = [
                    row
                    for row in beyond
                    if dataset.in_report_window(row.redeemed_at)
                    and (horizon is None or row.redeemed_at <= horizon)
                ]
                payable, expired_claimed, early_claimed = self._unclaimed_by_validity(
                    coupon,
                    claimable,
                    expired_use_runs=expired_use_runs,
                    early_use_runs=early_use_runs,
                    provable=lambda row: _would_be_provable(dataset, orders, row),
                )
                global_unverified: list[CouponRedemptionView] = []
                rows = _provable_with_gaps(
                    dataset,
                    orders,
                    payable,
                    coupon_code=coupon.code,
                    inferred=inferred,
                    unpriced=unpriced,
                    unsettled=unsettled,
                    shipping_only=shipping_only,
                    unverified=global_unverified,
                )
                globally_claimed.update(_redemption_key(row) for row in rows)
                # ما يُعرض تقديرًا هنا لا يُعرض ثانيةً في حدّ العميل.
                globally_claimed.update(_redemption_key(row) for row in global_unverified)
                if global_unverified:
                    findings.append(
                        _unverified_finding(
                            rule_code=self.code,
                            rule_version=self.version,
                            coupon=coupon,
                            subject=coupon.subject,
                            rows=global_unverified,
                            currency=dataset.currency,
                            title_key="finding.coupon.limit_breach.title",
                            reason_key="evidence.coupon.beyond_limit",
                            inputs={"usage_limit": str(limit), "within_limit": str(len(within))},
                        )
                    )
                if rows:
                    findings.append(
                        self._global_finding(
                            coupon,
                            judged=len(sequence),
                            within=within,
                            rows=rows,
                            limit=limit,
                            expired_claimed=expired_claimed + expired_excluded,
                            early_claimed=early_claimed + early_excluded,
                            currency=dataset.currency,
                        )
                    )

            if customer_limit is None:
                continue
            if ambiguous_customers:
                ambiguous.append(coupon.code)

            for customer_ref in sorted(groups):
                if customer_ref in ambiguous_customers:
                    continue
                customer_sequence = groups[customer_ref]
                within = customer_sequence[:customer_limit]
                beyond = customer_sequence[customer_limit:]
                claimable = [
                    row
                    for row in beyond
                    if dataset.in_report_window(row.redeemed_at)
                    and (horizon is None or row.redeemed_at <= horizon)
                ]
                payable, expired_claimed, early_claimed = self._unclaimed_by_validity(
                    coupon,
                    claimable,
                    expired_use_runs=expired_use_runs,
                    early_use_runs=early_use_runs,
                    provable=lambda row: _would_be_provable(dataset, orders, row),
                )
                claimed_by_global = [
                    row for row in payable if _redemption_key(row) in globally_claimed
                ]
                payable = [row for row in payable if _redemption_key(row) not in globally_claimed]
                customer_unverified: list[CouponRedemptionView] = []
                rows = _provable_with_gaps(
                    dataset,
                    orders,
                    payable,
                    coupon_code=coupon.code,
                    inferred=inferred,
                    unpriced=unpriced,
                    unsettled=unsettled,
                    shipping_only=shipping_only,
                    unverified=customer_unverified,
                )
                if customer_unverified:
                    findings.append(
                        _unverified_finding(
                            rule_code=self.code,
                            rule_version=self.version,
                            coupon=coupon,
                            subject=f"{coupon.subject}|customer:{customer_ref}",
                            rows=customer_unverified,
                            currency=dataset.currency,
                            title_key="finding.coupon.limit_breach.title",
                            reason_key="evidence.coupon.beyond_limit",
                            inputs={
                                "usage_limit_per_customer": str(customer_limit),
                                "customer_ref": customer_ref,
                                "within_limit": str(len(within)),
                            },
                        )
                    )
                customer_dates = [
                    date_claims[_redemption_key(row)]
                    for row in sequence
                    if row.customer_ref == customer_ref and claimed_here(row)
                ]
                if rows:
                    findings.append(
                        self._customer_finding(
                            coupon,
                            customer_ref=customer_ref,
                            within=within,
                            rows=rows,
                            limit=customer_limit,
                            expired_claimed=expired_claimed + customer_dates.count("expired"),
                            early_claimed=early_claimed + customer_dates.count("early"),
                            globally_claimed=len(claimed_by_global),
                            currency=dataset.currency,
                        )
                    )

        return RuleOutcome(
            findings=tuple(findings),
            skips=(
                _declared_incomplete(self.code, incomplete)
                + _declared(self.code, REASON_COUPON_USAGE_LIMIT_UNUSABLE, unusable)
                + _declared(self.code, REASON_ATTRIBUTION_INFERRED, inferred)
                + _declared(self.code, REASON_AMOUNTS_MISSING, unpriced)
                + _declared(self.code, REASON_PAYMENT_SETTLEMENT_UNVERIFIED, unsettled)
                + _declared(self.code, REASON_COUPON_COST_SHIPPING_ONLY, shipping_only)
                + _declared(self.code, REASON_USAGE_ORDER_AMBIGUOUS, ambiguous)
                + _declared(self.code, REASON_CUSTOMER_REFERENCE_MISSING, missing_customer)
                + _declared(self.code, REASON_COUPON_IDENTITY_AMBIGUOUS, ambiguous_identity)
            ),
        )

    @staticmethod
    def _unclaimed_by_validity(
        coupon: CouponView,
        rows: Sequence[CouponRedemptionView],
        *,
        expired_use_runs: bool,
        early_use_runs: bool,
        provable: Callable[[CouponRedemptionView], bool],
    ) -> tuple[list[CouponRedemptionView], int, int]:
        """يحسم ما تطالب به قاعدتا التاريخ (`DET-01`) — **وما تطالبان به فعلًا فقط**.

        استخدامٌ بعد الانتهاء لا تقبله بوابة الدليل (طلبٌ لم تثبت تسويته مثلًا)
        لا تُنتج له `coupon.expired_use` نتيجة. فعدُّه «محتسبًا هناك» كان يحيل
        التاجر إلى نتيجةٍ غير موجودة؛ يبقى هنا فيُعلَن سببه باسم هذه القاعدة.
        """
        payable: list[CouponRedemptionView] = []
        expired_claimed = 0
        early_claimed = 0
        for row in rows:
            after_expiry = expired_use_runs and _after_expiry(coupon, row)
            if after_expiry and provable(row):
                expired_claimed += 1
            elif (
                early_use_runs and not after_expiry and _before_start(coupon, row) and provable(row)
            ):
                early_claimed += 1
            else:
                payable.append(row)
        return payable, expired_claimed, early_claimed

    def _global_finding(
        self,
        coupon: CouponView,
        *,
        judged: int,
        within: Sequence[CouponRedemptionView],
        rows: Sequence[CouponRedemptionView],
        limit: int,
        expired_claimed: int,
        early_claimed: int,
        currency: str,
    ) -> Finding:
        amount = _sum(rows, currency)
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.actual_loss,
            severity=Severity.critical,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=amount,
            subject=coupon.subject,
            formula=(
                "sum(redemption.discount_amount for redemptions at position > usage_limit "
                "in the coupon's full chronological sequence (orders cancelled, refunded, "
                "payment-failed or payment-pending, redemptions counted by "
                "coupon.expired_use or coupon.early_use, and redemptions beyond the "
                "customer's own usage_limit_per_customer take no position), "
                "within report_window)"
            ),
            inputs={
                "usage_limit": str(limit),
                # **الاستخدامات التي حُكم عليها لا العدّاد الخام** (حملة التدقيق
                # الرابعة): الخام يشمل الملغاة وغير المدفوعة، فكان يظهر بجانب عدّاد
                # المنصة مخالفًا له فوق خسارة مؤكَّدة، ولا يساوي داخل الحد + خارجه.
                "observed": str(judged),
                "reported": str(coupon.reported_usage_count or 0),
                "within_limit": str(len(within)),
                "beyond": str(len(rows)),
                # صفرٌ هنا يعني «لا تداخل»، وأي رقم آخر يقول للتاجر أين ذهب
                # الفرق بدل أن يبحث عنه بين رقمين لا يتطابقان.
                "counted_by_expired_use": str(expired_claimed),
                "counted_by_early_use": str(early_claimed),
                "amount": str(amount.amount),
            },
            title_key="finding.coupon.limit_breach.title",
            body_key="finding.coupon.limit_breach.body",
            recommendation_key="finding.coupon.limit_breach.recommendation",
            params={
                "coupon": coupon.code,
                "limit": str(limit),
                "count": str(len(rows)),
                "limitation_key": LIMITATION_COUPON_LIMIT_CURRENT,
            },
            evidence=(
                tuple(
                    _evidence_of(row, "evidence.coupon.within_limit", with_amount=False)
                    for row in within
                )
                + tuple(_evidence_of(row, "evidence.coupon.beyond_limit") for row in rows)
            ),
            affected_orders_count=len({row.order_external_id for row in rows}),
        )

    def _customer_finding(
        self,
        coupon: CouponView,
        *,
        customer_ref: str,
        within: Sequence[CouponRedemptionView],
        rows: Sequence[CouponRedemptionView],
        limit: int,
        expired_claimed: int,
        early_claimed: int,
        globally_claimed: int,
        currency: str,
    ) -> Finding:
        amount = _sum(rows, currency)
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.actual_loss,
            severity=Severity.critical,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=amount,
            subject=f"{coupon.subject}|customer:{customer_ref}",
            formula=(
                "sum(redemption.discount_amount for one customer at position > "
                "usage_limit_per_customer in the coupon's full chronological sequence "
                "(orders cancelled, refunded, payment-failed or payment-pending, and "
                "redemptions counted by coupon.expired_use or coupon.early_use take no "
                "position), within report_window excluding redemptions counted by the "
                "global coupon usage_limit)"
            ),
            inputs={
                "usage_limit_per_customer": str(limit),
                "customer_ref": customer_ref,
                "within_limit": str(len(within)),
                "beyond": str(len(rows)),
                "counted_by_expired_use": str(expired_claimed),
                "counted_by_early_use": str(early_claimed),
                "counted_by_global_limit": str(globally_claimed),
                "amount": str(amount.amount),
            },
            title_key="finding.coupon.limit_breach.title",
            body_key="finding.coupon.limit_breach.body",
            recommendation_key="finding.coupon.limit_breach.recommendation",
            params={
                "coupon": coupon.code,
                "limit": str(limit),
                "count": str(len(rows)),
                "limitation_key": LIMITATION_COUPON_LIMIT_CURRENT,
            },
            evidence=(
                tuple(
                    _evidence_of(row, "evidence.coupon.within_limit", with_amount=False)
                    for row in within
                )
                + tuple(_evidence_of(row, "evidence.coupon.beyond_limit") for row in rows)
            ),
            affected_orders_count=len({row.order_external_id for row in rows}),
        )


class InferredDiscountCostRule:
    """خصومات لا نعرف لأي كوبون تُنسب.

    `architecture.md` §٤ يسمّيها مثالًا للفئة التقديرية: «خصم كوبون غير مفصّل،
    نُقدّره بنسبة». **والنسبة غير موثَّقة في أي مصدر، فلا نخترع واحدة:** المدى
    `[0, المبلغ المرصود]` — قد لا يكون للكوبون منه شيء، وقد يكون كله.

    و`amount` هو الحدّ الأعلى لا منتصف المدى: التقدير الذي يُعرض للتاجر يجب
    أن يكون سقفًا يعرف أنه سقف، لا رقمًا وسطًا يظنّه قياسًا.

    ولا يدخل المدى إلا طلب ثبت قبضه حتى `Dataset.as_of`: الخصم على طلب فشل
    أو ما زال معلّقًا مالٌ لم يخرج، فلا يجوز تسميته خسارة تقديرية.
    """

    code = "coupon.inferred_cost"
    version = 5
    requires = frozenset(
        {
            Capability.orders_read,
            Capability.order_amounts_breakdown,
            Capability.transactions_read,
        }
    )

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        if not dataset.orders:
            return RuleOutcome.skipped(self.code, REASON_NO_DATA)
        priced = [order for order in dataset.orders if order.has_amounts]
        unpriced = [order for order in dataset.orders if not order.has_amounts]
        if not priced:
            return RuleOutcome.skipped(self.code, REASON_AMOUNTS_MISSING, orders=str(len(unpriced)))

        evidence: list[Evidence] = []
        total = Money.zero(dataset.currency)
        orders_touched: set[str] = set()
        unsettled: list[str] = []
        for order in priced:
            inferred_discounts = tuple(
                discount
                for discount in order.discounts
                if not discount.is_exact
                and discount.source in {DiscountSource.coupon, DiscountSource.unknown}
                # صفّ شحنٍ مجاني بلا كود حصّته صفر: ليس خصمًا غير منسوب ولا طلبًا متأثرًا.
                and discount.amount.is_positive
            )
            if not inferred_discounts:
                continue
            if not dataset.order_is_fully_settled(order.external_id):
                unsettled.append(order.external_id)
                continue
            for discount in inferred_discounts:
                total = total + discount.amount
                orders_touched.add(order.external_id)
                evidence.append(
                    Evidence(
                        kind=EvidenceKind.order_discount,
                        ref_external_id=order.external_id,
                        amount=discount.amount,
                        occurred_at=order.placed_at,
                        reason_key="evidence.discount.unattributed",
                        data={"source": discount.source, "label": discount.label},
                    )
                )

        skips: tuple[RuleSkip, ...] = ()
        if unpriced:
            skips += RuleOutcome.skipped(
                self.code, REASON_AMOUNTS_MISSING, orders=str(len(unpriced))
            ).skips
        if unsettled:
            skips += RuleOutcome.skipped(
                self.code,
                REASON_PAYMENT_SETTLEMENT_UNVERIFIED,
                orders=",".join(sorted(set(unsettled))),
            ).skips
        if total.is_zero:
            return RuleOutcome(skips=skips)
        return RuleOutcome(
            findings=(self._finding(total, tuple(evidence), orders_touched, dataset),),
            skips=skips,
        )

    def _finding(
        self,
        total: Money,
        evidence: tuple[Evidence, ...],
        orders_touched: set[str],
        dataset: Dataset,
    ) -> Finding:
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.estimated_loss,
            severity=Severity.medium,
            confidence_score=Decimal(confidence_of(exact=False)),
            amount=total,
            amount_low=Money.zero(dataset.currency),
            amount_high=total,
            # البصمة تتبع الطلبات المشمولة: مجموعةٌ جديدة نتيجةٌ جديدة، فلا يسري
            # استبعاد دفعةٍ قديمة على وقائع لم يرها التاجر (مراجعة مستقل).
            subject=",".join(sorted(orders_touched)),
            formula=(
                "sum(order_discount.amount where attribution != exact and "
                "source in {coupon, unknown} and order is fully settled) "
                "within report_window"
            ),
            inputs={
                "discounts": str(len(evidence)),
                "amount_high": str(total.amount),
                "amount_low": "0",
                "settled_orders": str(len(orders_touched)),
            },
            title_key="finding.coupon.inferred_cost.title",
            body_key="finding.coupon.inferred_cost.body",
            recommendation_key="finding.coupon.inferred_cost.recommendation",
            params={"count": str(len(evidence))},
            evidence=evidence,
            affected_orders_count=len(orders_touched),
        )


class OpenCouponRule:
    """كوبون بلا سقف استخدام، وقد استُخدم فعلًا.

    `architecture.md` §٤ يسمّيه مثالًا للانكشاف: «كوبون بلا سقف». **ليس خسارة**
    — المبلغ صُرف على مبيعات حقيقية — لكنه مبلغ بلا حدّ أعلى يوقفه.

    والعتبة `min_uses` من `rule_configs` وافتراضها **واحد**: كوبون بلا سقف
    استُخدم مرة واحدة انكشاف قائم بالفعل. أي رقم أكبر يكون عتبة ضجيج مخترَعة،
    ومكانها إعداد يضبطه التاجر لا ثابت في الكود.

    **وتداخلٌ مقصود مع القواعد المؤكدة:** كوبون منتهٍ وبلا سقف يُنتج نتيجتين
    على نفس المبلغ — `actual_loss` («هذا المال خرج بلا وجه حق») و`exposure`
    («هذا الكوبون بلا حدّ أعلى»). القولان صحيحان ومختلفان، ولهذا تحديدًا
    **لا تُجمع فئتان أبدًا**: جمعهما يُنتج ضعف المبلغ الحقيقي.

    > وهذا التداخل **عبر فئتين** غيرُ التداخل الذي أصلحه `DET-01`. ذاك كان
    > مبلغًا واحدًا يدخل `actual_loss` مرتين، وهو خطأ صريح لأن الفئة تُجمع
    > داخليًا. والفئتان لا تُجمعان أصلًا، فبقاء المبلغ في كلتيهما صحيح.
    """

    code = "coupon.no_usage_limit"
    version = 8
    requires = (
        frozenset({Capability.coupons_read, Capability.coupon_usage_limits})
        | ORDER_AMOUNT_CAPABILITIES
    )

    def evaluate(self, dataset: Dataset) -> RuleOutcome:  # noqa: PLR0912
        if not dataset.coupons:
            return RuleOutcome.skipped(self.code, REASON_NO_DATA)

        orders = dataset.orders_by_external_id()
        # الأرضية واحد لا صفر (`DET-14`): إعدادٌ صفري/سالب كان يجعل كوبونًا
        # لم يُستخدم قط «انكشافًا» بمبلغ صفر — نتيجة بلا واقعة تحتها. الانكشاف
        # معرَّف بأن الكوبون **استُخدم فعلًا**، فالعتبة لا تنزل عن استخدام واحد.
        minimum = max(1, dataset.settings_for(self.code).integer("min_uses", 1))
        findings = []
        incomplete: list[tuple[str, str, int]] = []
        unpriced: list[str] = []
        unusable: list[str] = []
        ambiguous_identity: list[str] = []
        for coupon in dataset.coupons:
            if coupon.code.casefold() in dataset.ambiguous_coupon_codes:
                ambiguous_identity.append(coupon.code)
                continue
            # حدٌّ ≤ صفر معناه مجهول (Q-10) وقد يكون «بلا حدّ»: يُعلن ولا يُسقط صامتًا.
            if coupon.usage_limit is not None and coupon.usage_limit <= 0:
                unusable.append(coupon.code)
                continue
            if coupon.usage_limit is not None:
                continue
            # كوبونٌ انتهت صلاحيته ولم يُستخدم بعدها لم يعد بابًا مفتوحًا: وصفه
            # «قد يزيد ما دام متاحًا» كذب. **إلا إن استُخدم بعد انتهائه** — فذلك
            # دليل أن التاريخ لا يوقفه، والانكشاف قائم (ويتداخل عمدًا مع
            # `coupon.expired_use` عبر فئتين، كما في ترويسة القاعدة).
            # وكذلك كوبونٌ أوقفه التاجر في المنصة: لم يعد متاحًا للاستخدام.
            if coupon.is_switched_off:
                continue
            expiry = effective_expiry(coupon)
            if (
                expiry is not None
                and expiry <= dataset.as_of
                and not any(
                    _after_expiry(coupon, row) for row in dataset.redemptions_of(coupon.code)
                )
            ):
                continue
            if not _history_complete(dataset, coupon):
                incomplete.append(_incomplete_entry(dataset, coupon))
            rows: list[CouponRedemptionView] = []
            dropped = False
            for row in dataset.redemptions_of(coupon.code):
                if not dataset.in_report_window(row.redeemed_at):
                    continue
                # «ما صُرف حتى الآن» لا يشمل طلبًا أُلغي أو لم يُدفع: لا مال خرج
                # عليه. ولا صفّ شحنٍ حصّته صفر.
                if not _counts_toward_limit(dataset, row) or (
                    _priced(orders, row) and not row.discount_amount.is_positive
                ):
                    continue
                # الانكشاف يقبل المنسوب بالاستنتاج — فهو ليس خسارة مؤكدة —
                # ولا يقبل مبلغًا بلا طلبٍ يسنده.
                if _priced(orders, row):
                    rows.append(row)
                else:
                    dropped = True
            if dropped:
                unpriced.append(coupon.code)
            if len(rows) < minimum:
                continue
            findings.append(self._finding(coupon, rows, minimum, dataset.currency))
        return RuleOutcome(
            findings=tuple(findings),
            skips=(
                _declared_incomplete(self.code, incomplete)
                + _declared(self.code, REASON_AMOUNTS_MISSING, unpriced)
                + _declared(self.code, REASON_COUPON_USAGE_LIMIT_UNUSABLE, unusable)
                + _declared(self.code, REASON_COUPON_IDENTITY_AMBIGUOUS, ambiguous_identity)
            ),
        )

    def _finding(
        self,
        coupon: CouponView,
        rows: Sequence[CouponRedemptionView],
        minimum: int,
        currency: str,
    ) -> Finding:
        amount = _sum(rows, currency)
        exact_rows = sum(1 for row in rows if row.is_exact)
        inferred_rows = len(rows) - exact_rows
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.exposure,
            severity=Severity.low,
            confidence_score=Decimal(confidence_of(exact=inferred_rows == 0)),
            amount=amount,
            subject=coupon.subject,
            formula=(
                "sum(redemption.discount_amount) where coupon.usage_limit is null, the "
                "coupon is not switched off and not past its effective expiry (unless used "
                "after it), excluding cancelled, refunded or unpaid orders and zero-amount "
                "uses, within report_window"
            ),
            inputs={
                "redemptions": str(len(rows)),
                "min_uses": str(minimum),
                "exact_redemptions": str(exact_rows),
                "inferred_redemptions": str(inferred_rows),
                "amount": str(amount.amount),
            },
            title_key="finding.coupon.no_usage_limit.title",
            body_key="finding.coupon.no_usage_limit.body",
            recommendation_key="finding.coupon.no_usage_limit.recommendation",
            params={"coupon": coupon.code, "count": str(len(rows))},
            evidence=tuple(_evidence_of(row, "evidence.coupon.open_usage") for row in rows),
            affected_orders_count=len({row.order_external_id for row in rows}),
        )
