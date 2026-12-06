"""تعدادات النطاق.

نقية تمامًا: لا SQLAlchemy، لا Pydantic، لا ذكر لأي منصة خارجية. تستوردها
طبقة التخزين لبناء قيود `CHECK`، ويستوردها المحرك للحكم، وتستوردها الواجهة
عبر مخططات API.

**القيم النصية عقد ثابت.** تظهر في قاعدة البيانات وفي استجابات API وفي مفاتيح
الترجمة. تغيير قيمة يعني هجرة بيانات وكسر عملاء — لا يُفعل لأسباب تجميلية.
"""

from __future__ import annotations

from enum import StrEnum


def values(enum: type[StrEnum]) -> tuple[str, ...]:
    """قيم التعداد لبناء قيد `CHECK` في طبقة التخزين."""
    return tuple(member.value for member in enum)


# ── الهوية ──────────────────────────────────────────────────────────
class TenantStatus(StrEnum):
    active = "active"
    suspended = "suspended"
    deleted = "deleted"


class MemberRole(StrEnum):
    owner = "owner"
    admin = "admin"
    analyst = "analyst"
    viewer = "viewer"


# رتبة كل دور. المقارنة بالرتبة لا بالاسم: `role == "owner"` مبعثرة في
# الكود تعني أن إضافة دور جديد تتطلب تتبّع كل موضع، وأن موضعًا منسيًا واحدًا
# يمنح صلاحية بلا قصد.
#
# الأرقام متباعدة عمدًا: إدخال دور بين اثنين لاحقًا لا يستلزم إعادة ترقيم
# الجميع، وإعادة الترقيم هي بالضبط ما يقلب حكم صلاحية بلا أن يلاحظه أحد.
ROLE_RANK: dict[str, int] = {
    MemberRole.viewer: 10,
    MemberRole.analyst: 20,
    MemberRole.admin: 30,
    MemberRole.owner: 40,
}


def role_at_least(role: str, minimum: str) -> bool:
    """هل يبلغ `role` رتبة `minimum` أو يعلوها؟

    دور مجهول يعود `False` دائمًا — الافتراض الآمن هو المنع. لو عاد `True`
    لصار صفّ عضوية بقيمة تالفة مفتاحًا لكل شيء.
    """
    return ROLE_RANK.get(role, 0) >= ROLE_RANK.get(minimum, 0) and role in ROLE_RANK


class UserStatus(StrEnum):
    active = "active"
    disabled = "disabled"


class ThemePreference(StrEnum):
    # ثيم الواجهة الذي اختاره المستخدم **صراحةً**. الغياب (`NULL`) حالةٌ ثالثة
    # لا «فاتح»: مَن لم يختر لا يُفرض اختيارٌ على أجهزته.
    light = "light"
    dark = "dark"


class EmailTokenPurpose(StrEnum):
    verify = "verify"
    reset = "reset"
    verify_code = "verify_code"
    login_code = "login_code"
    reset_code = "reset_code"
    # دعوة عضو. غرض مستقل لا إعادة استخدام لـ `verify`: توكن بغرض واحد
    # يصلح لغرض آخر يعني أن رابط تحقّق بريد يفتح عضوية في مستأجر.
    invite = "invite"
    # رابط بريد مستقل لبدء استعادة/إلحاق الجوال. لا يُعاد استخدام reset:
    # توكن تغيير كلمة المرور لا ينبغي أن يصلح لتغيير عامل الدخول الثاني.
    phone_recovery = "phone_recovery"


class PhoneChallengePurpose(StrEnum):
    register = "register"
    login = "login"
    enroll = "enroll"
    change_current = "change_current"
    change_new = "change_new"
    recover = "recover"


# ── المتاجر ─────────────────────────────────────────────────────────
class Platform(StrEnum):
    """المنصات المدعومة. واحدة الآن، والبنية تحتمل غيرها بلا تعديل المحرك."""

    ecommerce = "ecommerce"


class StoreStatus(StrEnum):
    pending_auth = "pending_auth"
    active = "active"
    paused = "paused"
    disconnected = "disconnected"
    uninstalled = "uninstalled"


class StoreClaimResolution(StrEnum):
    """سبب إلغاء مطالبة ربط حين لا تكفي طوابعها للقول."""

    held_elsewhere = "held_elsewhere"
    # المفوّض في المنصة غير طالب الربط: أُرسل إلى بريده رابط إكمال (`store_link_requests`).
    link_sent = "link_sent"


class StoreLinkState(StrEnum):
    """حالة طلب ربط معلّق. «منتهٍ» تُشتق من `expires_at` ولا تُخزَّن."""

    pending = "pending"
    accepted = "accepted"
    # صدر تفويضٌ أحدث للمتجر فأبطل توكن هذا الطلب، أو رُبط المتجر بطريق آخر.
    superseded = "superseded"
    # أُلغي التثبيت في المنصة قبل القبول.
    revoked = "revoked"
    # المتجر مربوط بمستأجر آخر: لا نقل تلقائي.
    held = "held"


class StoreKind(StrEnum):
    """نوع المتجر لدى المنصة. غير الحقيقي لا يمسّ منطق الإيراد ولا الفوترة."""

    live = "live"
    demo = "demo"
    development = "development"
    unknown = "unknown"


# ── الاستيعاب ───────────────────────────────────────────────────────
class EmailDeliveryStatus(StrEnum):
    """حالة رسالة في صندوق الصادر — `OPS-17`.

    **`dead` ليست `failed`.** الثانية تعني «سنعيد المحاولة»، والأولى تعني
    «استُنفدت المحاولات ولن نعيد». الخلط بينهما يجعل رسالةً معطوبة تدور في
    كل تمريرة إلى الأبد وتُخفي غيرها.
    """

    pending = "pending"
    sent = "sent"
    failed = "failed"
    dead = "dead"


class WebhookStatus(StrEnum):
    pending = "pending"
    processing = "processing"
    processed = "processed"
    failed = "failed"
    unparseable = "unparseable"  # لا يُعاد المحاولة — ينتظر إصلاح المحلّل
    dead = "dead"  # استُنفدت المحاولات
    ignored = "ignored"  # حدث لا يعنينا
    # حدث صحيح تمامًا، ولا مستأجر ينتمي إليه بعد. يقع فعليًا عند أول تفويض:
    # التاجر يركّب التطبيق من متجر التطبيقات فيصلنا التوكن قبل أن يوجد لدينا
    # حساب يملكه. الحمولة محفوظة، ويُعاد تشغيلها لحظة المطالبة بالمتجر.
    # فصلها عن `failed` مقصود: الفشل يُعاد المحاولة عليه، وهذا ينتظر فعلًا
    # بشريًا — وإعادة المحاولة عليه تدور بلا نهاية.
    unlinked = "unlinked"


class SyncKind(StrEnum):
    initial_backfill = "initial_backfill"
    incremental = "incremental"
    manual = "manual"


class SyncStatus(StrEnum):
    queued = "queued"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class SyncResource(StrEnum):
    orders = "orders"
    order_details = "order_details"
    products = "products"
    coupons = "coupons"
    special_offers = "special_offers"
    transactions = "transactions"
    inventory_audit = "inventory_audit"


# ── التجارة ─────────────────────────────────────────────────────────
class OrderState(StrEnum):
    open = "open"
    fulfilled = "fulfilled"
    cancelled = "cancelled"
    refunded = "refunded"
    unknown = "unknown"


class PaymentState(StrEnum):
    """حالة الدفع المُطبَّعة.

    `cod_pending` منفصلة عن `pending` عمدًا: طلب الدفع عند الاستلام يبدأ حياته
    غير مدفوع، وخلطه بالمنصة تعثّر دفعها إلكترونيًا هو تحديدًا الخطأ الذي ضخّم
    الرقم في النسخة السابقة (`docs/audit.md` A-3).
    """

    paid = "paid"
    pending = "pending"
    failed = "failed"
    refunded = "refunded"
    partially_refunded = "partially_refunded"
    cod_pending = "cod_pending"
    unknown = "unknown"


class DiscountSource(StrEnum):
    coupon = "coupon"
    special_offer = "special_offer"
    product_sale = "product_sale"
    shipping = "shipping"
    loyalty = "loyalty"
    unknown = "unknown"


class DiscountAttribution(StrEnum):
    """هل نسبنا الخصم لمصدره بدليل أم باستنتاج؟

    `exact` وحدها تصلح أساسًا لخسارة مؤكدة. الفصل بينهما هو ما يمنع تكرار
    خطأ نسب كامل خصم الطلب للكوبون (`docs/audit.md` A-2).
    """

    exact = "exact"
    inferred = "inferred"


class TransactionStatus(StrEnum):
    initiated = "initiated"
    pending = "pending"
    paid = "paid"
    cancelled = "cancelled"
    refunded = "refunded"
    partially_refunded = "partially_refunded"
    unknown = "unknown"


class CouponType(StrEnum):
    percentage = "percentage"
    fixed = "fixed"
    free_shipping = "free_shipping"
    unknown = "unknown"


class InventorySource(StrEnum):
    webhook = "webhook"
    sync = "sync"
    audit_log = "audit_log"


# ── الكشف ───────────────────────────────────────────────────────────
class FindingCategory(StrEnum):
    """التصنيف المالي الرباعي.

    **لا تُجمع فئتان في مبلغ واحد في أي مكان.** الرقم الرئيسي في اللوحة هو
    `actual_loss` وحده (`docs/architecture.md` §٤).
    """

    actual_loss = "actual_loss"
    estimated_loss = "estimated_loss"
    potential_revenue = "potential_revenue"
    exposure = "exposure"


class Severity(StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


SEVERITY_RANK: dict[str, int] = {
    Severity.low: 10,
    Severity.medium: 20,
    Severity.high: 30,
    Severity.critical: 40,
}
"""ترتيب الخطورة — للمقارنة، لا للعرض.

يوجد لسبب واحد: تلخيص مجموعة نتائج بخطورة واحدة (بطاقة قاعدة في اللوحة مثلًا)
يحتاج «أشدّها»، والترتيب الأبجدي يجعل `critical` دون `low`. ودرجةٌ مجهولة
تعود صفرًا فتقع تحت كل شيء — الافتراض الآمن هو ألّا تُصعّد بلا سند.
"""


def severity_at_least(severity: str, minimum: str) -> bool:
    return SEVERITY_RANK.get(severity, 0) >= SEVERITY_RANK.get(minimum, 0)


class FindingStatus(StrEnum):
    new = "new"
    reviewed = "reviewed"
    resolved = "resolved"
    dismissed = "dismissed"
    stale = "stale"
    """لم ترصدها آخر تشغيلة — **حالة نظام لا قرار تاجر** (`DET-18`).

    الأربع قبلها كلها أحكام بشرية على نتيجة قائمة. وهذه حكمُ المحرك على
    وجودها أصلًا: القاعدة عملت (أو أعلنت تخطّيها) ولم تُنتج هذه البصمة، فما
    كان يُثبتها لم يعد قائمًا — كوبونٌ حُذف من المنصة مثلًا.

    **ولا تُحذف النتيجة**: تاريخُ «كان هذا يقع» مطلوب. لكنها تخرج من
    المجاميع، وإلا بقي مبلغها في «مؤكَّدة» بينما `trend` يقول صفرًا و«ما لا
    نراه» تقول إن قاعدته لم تُحسب — ثلاثة أرقام متناقضة على صفحة واحدة.

    **ولا تُقبل من الواجهة البرمجية:** `ChangeFindingStatusRequest` يرفضها.
    """


class DetectionTrigger(StrEnum):
    scheduled = "scheduled"
    manual = "manual"
    post_sync = "post_sync"
    rule_update = "rule_update"


class DetectionStatus(StrEnum):
    running = "running"
    completed = "completed"
    failed = "failed"


class EvidenceKind(StrEnum):
    order = "order"
    order_line = "order_line"
    order_discount = "order_discount"
    product = "product"
    coupon_redemption = "coupon_redemption"
    transaction = "transaction"
    inventory_change = "inventory_change"
    gateway_stat = "gateway_stat"


class Capability(StrEnum):
    """ما نستطيع قراءته فعلًا من متجر بعينه.

    القاعدة التي تحتاج قدرة غائبة **تُعطَّل ويُشرح السبب للتاجر** بدل أن تنتج
    رقمًا ناقصًا صامتًا. هذا هو ما يجعل صفحة «ما لا نراه» صادقة.
    """

    orders_read = "orders.read"
    order_amounts_breakdown = "orders.amounts_breakdown"
    order_status_history = "orders.status_history"
    products_read = "products.read"
    product_variants = "products.variants"
    inventory_audit = "products.inventory_audit"
    coupons_read = "coupons.read"
    coupon_usage_limits = "coupons.usage_limits"
    coupon_exact_cost = "coupons.exact_cost"
    special_offers_read = "special_offers.read"
    transactions_read = "transactions.read"
    abandoned_carts_read = "carts.read"


# ── الفوترة ─────────────────────────────────────────────────────────
class PlanCode(StrEnum):
    free = "free"  # غير منشورة — مستوى الرجوع بعد التجربة أو تعثّر التحصيل
    pro = "pro"
    enterprise = "enterprise"


class SubscriptionStatus(StrEnum):
    trialing = "trialing"
    active = "active"
    past_due = "past_due"
    cancelled = "cancelled"
    expired = "expired"


class BillingProviderCode(StrEnum):
    platform_billing = "platform_billing"
    manual = "manual"


class BillingInterval(StrEnum):
    month = "month"
    year = "year"
    custom = "custom"


# ── التشغيل ─────────────────────────────────────────────────────────
class ActorType(StrEnum):
    user = "user"
    system = "system"
    admin = "admin"
    platform = "platform"


class ReportPeriod(StrEnum):
    weekly = "weekly"
    monthly = "monthly"


class ReportStatus(StrEnum):
    generating = "generating"
    ready = "ready"
    failed = "failed"
