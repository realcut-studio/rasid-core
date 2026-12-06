"""مدخلات المحرك — أنواع نقية بلا ORM وبلا منصة.

**لماذا أنواع خاصة بدل إعادة استعمال ما بُني في PHASE G:** عقد الطبقات يضع
`detection` **تحت** `connectors` و`persistence`:

```
api|jobs  >  services  >  connectors|persistence  >  detection  >  domain  >  core
```

فلا يجوز للمحرك أن يستورد `NormalizedOrder` (تعيش في `connectors`) ولا صفوف
SQLAlchemy (تعيش في `persistence`). و`domain/` ممنوع من استيراد `core` بعقد
مستقل، فلا يستطيع حمل `Money`. يبقى موضع واحد ممكن لهذه الأنواع: هنا.

وهذا القيد **مكسب لا عبء**: المحرك يُختبر ببناء `Dataset` في سطرين، بلا قاعدة
ولا شبكة ولا موصّل. والمحوِّل من صفوف القاعدة إلى هنا يعيش في
`services/detection/loader.py` — الطبقة الوحيدة التي ترى الاثنين.

**والنقاء ليس أسلوبًا:** `architecture.md` §٤ يشترط أن يكون إعادة إنتاج رقم
قديم ممكنًا بعد شهور. ذلك مستحيل إن قرأت قاعدةٌ الساعةَ أو الشبكةَ في المنتصف،
ولذلك الزمن يدخل من `Dataset.as_of` ولا يُقرأ في أي موضع تحت هذا الملف.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from rasid.core.money import Money
from rasid.domain.enums import (
    Capability,
    DiscountAttribution,
    DiscountSource,
    OrderState,
    PaymentState,
    TransactionStatus,
)


@dataclass(frozen=True, slots=True)
class OrderDiscountView:
    """خصم واحد على طلب، منسوبًا لمصدره.

    `attribution` هو ما يقرّر الفئة المالية للنتيجة المبنية عليه: `exact`
    وحدها تصلح لخسارة مؤكدة (`audit.md` A-2). ولذلك يعبر إلى هنا كما هو ولا
    يُرفع ولا يُخفض في أي طبقة وسطى.
    """

    source: str = DiscountSource.unknown
    attribution: str = DiscountAttribution.inferred
    code: str | None = None
    label: str = ""
    amount: Money = field(default_factory=Money.zero)
    shipping_amount: Money = field(default_factory=Money.zero)

    @property
    def is_exact(self) -> bool:
        return self.attribution == DiscountAttribution.exact


@dataclass(frozen=True, slots=True)
class OrderView:
    """طلب واحد كما يراه المحرك.

    `has_amounts` **ليس تفصيلًا تقنيًا**: الطلب القادم من قائمة الطلبات يُكتب
    بأصفار لأن المنصة لا ترسل `amounts` في القائمة (V-24). فالصفر هناك **غياب
    لا قيمة**، وأي قاعدة تجمع `grand_total` بلا فحصه تجمع أصفارًا وتعلن أن
    المتجر بلا مبيعات.
    """

    external_id: str
    placed_at: datetime
    order_state: str = OrderState.unknown
    payment_state: str = PaymentState.unknown
    raw_status: str = ""
    payment_method_code: str = ""
    customer_ref: str | None = None
    currency: str = "SAR"
    grand_total: Money = field(default_factory=Money.zero)
    discount_total: Money = field(default_factory=Money.zero)
    has_amounts: bool = False
    discounts: tuple[OrderDiscountView, ...] = ()

    @property
    def payment_failed(self) -> bool:
        """تعثّر **مرصود** لا مستنتج.

        مصدره `status.slug = payment_failed` وهو موثَّق (V-21). ولا تُشتقّ
        هذه القيمة من غياب دليل الدفع: «لا نعرف» ليست «فشل».
        """
        return self.payment_state == PaymentState.failed


@dataclass(frozen=True, slots=True)
class CouponRedemptionView:
    """استخدام واحد للكوبون — **واقعة مؤرَّخة بمبلغها**.

    الحكم بتجاوز الحدّ يُبنى على ترتيب هذه الوقائع بزمنها، لا على ترتيب الطلب
    داخل بياناتنا. الفرق هو `audit.md` A-1 بالضبط.
    """

    coupon_code: str
    order_external_id: str
    redeemed_at: datetime
    discount_amount: Money = field(default_factory=Money.zero)
    attribution: str = DiscountAttribution.inferred
    customer_ref: str | None = None

    @property
    def is_exact(self) -> bool:
        return self.attribution == DiscountAttribution.exact


@dataclass(frozen=True, slots=True)
class CouponView:
    """كوبون وعدّاداه — **ولا يُخلطان أبدًا**.

    `reported_usage_count` من المنصة ويغطّي عمر الكوبون كله.
    `observed_usage_count` من رصدنا ويقتصر على نافذة السحب.
    و`usage_history_complete` هي البوابة التي تمنع الحكم بتجاوز الحدّ حين
    يكون بدء العدّ خارج نافذتنا (`audit.md` A-1).
    """

    code: str
    discount_value: Money = field(default_factory=Money.zero)
    usage_limit: int | None = None
    usage_limit_per_customer: int | None = None
    reported_usage_count: int | None = None
    observed_usage_count: int = 0
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    status: str = ""
    """حالة الكوبون كما أرسلتها المنصة (`active` في المثال الموثَّق). الفراغ «لا نعرف»."""
    identity_since: datetime | None = None
    """بداية الكوبون الحالي تحت هذا الكود إن أُعيد استعماله لكوبون جديد (DA-23)."""

    @property
    def subject(self) -> str:
        """موضوع نتائجه: الكود، ومعه بداية الهوية إن أُعيد استعمال الكود.

        كوبونٌ جديد بالكود نفسه كان يرث صفّ نتيجة القديم — حالته وحكم التاجر
        عليه وتاريخ أول رصد (حملة التدقيق الرابعة). والكود وحده يبقى حين لا
        إعادة، فلا تتغيّر بصمات النتائج القائمة.
        """
        if self.identity_since is None:
            return self.code
        return f"{self.code}@{self.identity_since.isoformat()}"

    @property
    def is_switched_off(self) -> bool:
        """أوقفه التاجر في المنصة؟ — حالة معلنة غير `active`.

        الفراغ ليس إيقافًا: كوبونٌ لا نعرف حالته يُعامل كما كان قبل هذا الحقل.
        """
        status = self.status.strip().casefold()
        return bool(status) and status != "active"

    @property
    def usage_history_complete(self) -> bool:
        """هل نرى كل استخدامات هذا الكوبون؟

        `reported_usage_count is None` تعني أن المنصة لم تُعلن عددًا، فلا
        مرجع نقيس عليه اكتمالنا — والجواب `False` لا `True`. **غياب الدليل
        ليس دليل اكتمال.**
        """
        if self.reported_usage_count is None or self.reported_usage_count < 0:
            return False
        return self.observed_usage_count == self.reported_usage_count


@dataclass(frozen=True, slots=True)
class VariantView:
    """متغيّر منتج (مقاس، لون…) بكميته وسعره — `skus[]` في سلة (V-26)."""

    external_id: str
    name: str = ""
    price: Money = field(default_factory=Money.zero)
    unlimited_quantity: bool = False
    quantity: int | None = None


@dataclass(frozen=True, slots=True)
class ProductView:
    """منتج وكميته.

    `unlimited_quantity` يُبطل كل حكم مخزون: المنتج غير المحدود **لا ينفد
    أبدًا**، واعتباره نافدًا يخترع فرصة ضائعة من لا شيء (`audit.md` A-5).
    و`quantity is None` تعني «لا نعرف» لا «صفر».
    """

    external_id: str
    name: str = ""
    price: Money = field(default_factory=Money.zero)
    track_inventory: bool = True
    unlimited_quantity: bool = False
    quantity: int | None = None
    sold_quantity: int | None = None
    variants: tuple[VariantView, ...] = ()
    """كمية المنتج ذي المتغيّرات **مجموعٌ** تحسبه المنصة: مقاسٌ بسالب ثلاثة
    وآخر بموجب خمسة يظهران منتجًا بموجب اثنين. فالحكم للمتغيّر لا للمجموع."""
    status: str = ""
    """حالة المنتج كما في المنصة (`sale` و`out` و`hidden` و`deleted`، V-26)."""

    @property
    def is_deleted(self) -> bool:
        return self.status.strip().casefold() == "deleted"

    @property
    def stock_is_measurable(self) -> bool:
        return self.track_inventory and not self.unlimited_quantity and self.quantity is not None


@dataclass(frozen=True, slots=True)
class TransactionView:
    """محاولة دفع على مستوى البوابة — **الدليل الموجب الوحيد على الدفع**.

    قرار PHASE G: لا حالة طلب تُثبت أن المال وصل. غياب هذا النوع من `Dataset`
    يعني أن السؤال «هل دُفع؟» بلا جواب، لا أن الجواب «لا».
    """

    external_id: str
    occurred_at: datetime
    status: str = TransactionStatus.unknown
    amount: Money = field(default_factory=Money.zero)
    order_external_id: str | None = None
    provider: str = ""
    note: str | None = None

    @property
    def is_paid(self) -> bool:
        return self.status == TransactionStatus.paid


@dataclass(frozen=True, slots=True)
class RuleSettings:
    """عتبات قاعدة واحدة، مقروءة من `rule_configs` في القاعدة لا من الكود.

    السبب في `database.md`: ضبط لكل متجر بلا نشر، **وقابلية تفسير رقم قديم
    بالعتبات التي كانت سارية وقته**. عتبة مثبَّتة في الكود تجعل تفسير رقم
    الشهر الماضي مستحيلًا بعد أول تعديل.

    **والنوع يُفحص ولا يُحوَّل.** `params` عمود JSONB، فما يصل منه غير مضمون
    النوع: القارئ يتحقّق ويسقط للافتراض بدل أن يحوّل. وعتبةٌ **مالية** تُضاف
    هنا يومًا ترفض العائم ولا تحوّله — عائمٌ وصل يعني أن مسارًا كتبه بلا
    تحويل، وقبوله يُدخل الخطأ العشري في عتبة مالية من الباب الخلفي. (كان هنا
    قارئٌ عشري بلا مستدعٍ واحد، فحُذف: لا قاعدة تقرأ عتبةً مالية اليوم.)
    """

    enabled: bool = True
    params: Mapping[str, object] = field(default_factory=dict)

    def integer(self, key: str, default: int) -> int:
        value = self.params.get(key, default)
        return value if isinstance(value, int) and not isinstance(value, bool) else default


def _terms(coupon: CouponView) -> tuple[object, ...]:
    """شروط الكوبون التي تحكم بها القواعد — للتمييز بين صفّين بالكود نفسه."""
    return (
        coupon.starts_at,
        coupon.expires_at,
        coupon.usage_limit,
        coupon.usage_limit_per_customer,
        coupon.status,
    )


@dataclass(frozen=True, slots=True)
class Dataset:
    """كل ما يراه المحرك، ولا شيء غيره.

    **`as_of` هي الساعة الوحيدة.** لا `datetime.now()` تحت هذا الملف إطلاقًا،
    وهو ما يجعل إعادة تشغيل كشفٍ قديم بنفس `Dataset` تُنتج نفس الأرقام بايتًا
    ببايت — وهو شرط خروج معلن لهذه المرحلة.

    **و`capabilities` هي بوابة الكفاية الأولى.** القاعدة التي تحتاج قدرة غائبة
    لا تُنتج رقمًا ناقصًا: تُعلن `RuleSkip` يظهر للتاجر في صفحة «ما لا نراه».
    """

    as_of: datetime
    window_from: datetime | None = None
    window_to: datetime | None = None
    currency: str = "SAR"
    capabilities: frozenset[str] = frozenset()

    orders: tuple[OrderView, ...] = ()
    coupons: tuple[CouponView, ...] = ()
    redemptions: tuple[CouponRedemptionView, ...] = ()
    products: tuple[ProductView, ...] = ()
    transactions: tuple[TransactionView, ...] = ()
    transactions_complete_through: datetime | None = None
    """علامة مائية صريحة لآخر لحظة غطاها سحب مورد المعاملات."""

    refunded_orders: frozenset[str] = frozenset()
    """طلبات يثبت سجلّ المعاملات حتى `as_of` أن مبلغها رُدّ كاملًا — **بلا نافذة**.

    يملؤه المُحمِّل من السجلّ كله، كما يملأ `redemption_order_states`: موضع الحدّ
    لا يجوز أن يتبع بداية النافذة (القانون العاشر).
    """

    orders_complete_through: datetime | None = None
    """رأينا كل طلبات المتجر وخصوماتها حتى هذه اللحظة — **دليل اكتمال من رصدنا**.

    سلة لا ترسل عدّاد استخدام الكوبون (A-16، عيّنتان حيّتان). لكن كل جولة طلبات
    تقرأ القائمة كاملة من أول صفحة، فبداية آخر جولة مكتملة — حين لا يبقى قبلها
    طلبٌ بلا تفاصيل — لحظةٌ رأينا قبلها كل استخدام لكل كوبون. `None` = لا نعرف.
    """

    settings: Mapping[str, RuleSettings] = field(default_factory=dict)

    redemption_order_states: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    """`(order_state, payment_state)` لطلب كل استخدام — **بلا نافذة**.

    `orders` مقصوصة بالنافذة، وموضع الاستخدام في حدّ الكوبون يحتاج حالة طلبه
    ولو سبق النافذة: طلبٌ ملغى أو لم يُدفع لا يحتلّ موضعًا (`DA-17`). وبلا
    هذا الحقل تتغيّر النتيجة بطول نافذة الباقة لنفس الوقائع.
    """

    _redemptions_by_code: Mapping[str, tuple[CouponRedemptionView, ...]] = field(
        default_factory=dict, compare=False, repr=False
    )
    """سجلّ الاستخدامات مفهرسًا برمز الكوبون — **يُبنى مرّة في `__post_init__`**.

    ليس حقلًا يمرّره المستدعي: `__post_init__` يدهسه دائمًا. ووجوده حقلًا لا
    خاصيّةً مخبّأة لأن `Dataset` مجمَّد و`slots=True`، فلا `functools.cache`
    ولا إسناد كسول عليه.
    """

    _orders_by_external_id: Mapping[str, OrderView] = field(
        default_factory=dict, compare=False, repr=False
    )
    """الطلبات مفهرسة بمعرّفها الخارجي — **يُبنى مرّة في `__post_init__`**.

    نفس سبب `_redemptions_by_code` ونفس عقده: `order_is_fully_settled` كان
    يمسح سجلّ الطلبات كلّه بـ`next()` **في كل نداء**، وهو يُنادى مرّةً لكل
    استخدامٍ مخالف في `_provable`.

    **وأوّلُ صفٍّ يفوز لا آخره** — وهو ما كان يفعله `next()` حرفيًّا. ويفترق
    هنا عن `orders_by_external_id()` العلنية التي يفوز فيها الآخر، والفرق لا
    يظهر إلا على معرّف خارجي مكرّر: يمنعه `uq_orders_store_ext` في القاعدة،
    ولا يمنعه مستدعٍ يبني `Dataset` بيده. فحُفظ كلا السلوكين كما كان.
    """

    _transactions_by_order: Mapping[str, tuple[TransactionView, ...]] = field(
        default_factory=dict, compare=False, repr=False
    )
    """المعاملات مجمَّعة بمعرّف طلبها — **بترتيبها الأصلي داخل كل مجموعة**.

    الترتيب جزء من العقد: الحلقة في `order_is_fully_settled` تخرج بـ`False`
    عند أوّل معاملة ردّ، فمجموعةٌ مُعاد ترتيبها قد تُغيّر أيّ معاملة تُقرأ
    أولًا. والتجميع بالإلحاق يحفظه.
    """

    _redemptions_through_as_of: Mapping[str, tuple[CouponRedemptionView, ...]] = field(
        default_factory=dict, compare=False, repr=False
    )
    """سجلّ الاستخدامات حتى `as_of` لا حتى `window_to` — **لعدّ الاكتمال وحده**.

    عدّاد سلة يعدّ حتى اليوم. نافذةٌ تنتهي قبل اليوم (الفترة السابقة في التقرير)
    كانت تقارنه بما قبل نهايتها، فلا يتطابقان أبدًا: تُعلن الكوبون «ناقص السجل»
    ويختفي تجاوزٌ واقع في تلك الفترة (الفحص النهائي، 2026-10-03). المطالبة تبقى
    مقصورة على النافذة، وهذا السجلّ لا يُطالَب منه بشيء.
    """

    foreign_currency_rows: Mapping[str, int] = field(default_factory=dict)
    """صفوف بعملة غير عملة المتجر أُسقطت قبل القواعد — `{المورد: العدد}`.

    كان صفٌّ واحد بالدولار في متجر بالريال يرفع خطأ العملة **داخل** القاعدة، فتسقط
    كل نتائجها السليمة معه ولا يبقى إلا تخطٍّ عام (مراجعة Codex، 2026-09-30).
    الآن يُسقط الصفّ وحده ويُعلن عدده، وتحسب القاعدة الباقي.
    """

    ambiguous_coupon_codes: frozenset[str] = frozenset()
    """رموز (بعد طيّ الحالة) لأكثر من كوبون بشروط مختلفة — **يملؤه `__post_init__`**.

    قواعد التاريخ والحدّ والانكشاف تمتنع عنها وتُعلن، ولا تختار أحدها.
    """

    active_rules: frozenset[str] | None = None
    """رموز القواعد التي **ستعمل فعلًا** على هذه التشغيلة — يملؤها المحرك.

    تجمع كل البوابات في جواب واحد: مسجَّلة، ومفعَّلة في `rule_configs`،
    ومشمولة بالباقة، وقدراتها متاحة. وبدونها كانت القاعدة تستطيع أن ترى
    `rule_configs` وحدها فتتنازل عن مبلغ لقاعدة **تمنعها الباقة** — فيسقط
    المبلغ من التقرير كلّه (`DET-01`).

    `None` تعني «لم يمرّ هذا `Dataset` بالمحرك» — كما في اختبار وحدة ينادي
    قاعدةً مباشرةً. والجواب حينها **«نعم تعمل»**: هو السلوك السابق، وأي
    افتراض آخر يجعل نداءً مباشرًا يضاعف المبلغ بدل أن يحسمه.
    """

    def __post_init__(self) -> None:
        """يفرض نطاق التقرير عند حدّ المحرك مع حفظ سياق ترتيب الكوبون.

        المستودع يرشّح للأداء، لكن ذلك ليس حارس صحّة: المحرك قابل للاستدعاء
        من اختبار، أو إعادة تشغيل تاريخية، أو مستدعٍ جديد يمرّر صفوفًا أوسع.
        لذلك تُقصّ الطلبات والمعاملات هنا أيضًا. استخدامات الكوبون تُحفظ من
        بدايتها حتى نهاية التقرير: القديم لا يساهم بمبلغ، لكنه يثبت موضع
        الاستخدام الحالي من الحدّ. ويظل الكتالوج كاملًا لأن شروطه قد تكون
        أقدم من النافذة وتُطبَّق على واقعة داخلها.

        `as_of` سقفٌ دائم حتى لو مرّر المستدعي `window_to` في المستقبل.
        والحدّان شاملان، مطابقان لاستعلامات المستودع.
        """
        # الموصّل يطابق رموز الكوبون بلا حساسية لحالة الأحرف (`DET-23`).
        # لذلك لا يجوز للمحرك أن يعيد اعتبار WELCOME وwelcome كوبونين ثم
        # يطالب بقيمة خصم الطلب نفسه مرتين. دلالة المنصة عند وجود كودين
        # حقيقيين يختلفان بالحالة ما زالت سؤالًا مفتوحًا؛ الخيار المحافظ هو
        # أول تعريف وأول استخدام لكل طلب، لا جمع ادعاءين متعارضين.
        unique_coupons: dict[str, CouponView] = {}
        ambiguous: set[str] = set()
        for coupon in self.coupons:
            key = coupon.code.casefold()
            kept = unique_coupons.setdefault(key, coupon)
            # **كودان يختلفان بالحالة وبشروطهما** (`Welcome` محذوف و`WELCOME`
            # جديد): أيّهما صاحب الاستخدام؟ لا نعرف، واختيار الأول كان يحاكم
            # استخدامات الجديد على تاريخ انتهاء القديم. الشروط المتطابقة ليست
            # التباسًا — صفّان للكوبون نفسه.
            if kept is not coupon and _terms(kept) != _terms(coupon):
                ambiguous.add(key)
        object.__setattr__(self, "coupons", tuple(unique_coupons.values()))
        # **الالتباس يبقى عبر `replace()`** (ORACLE-01، محرك Codex المستقل).
        # المحرك يعيد البناء ليضع `active_rules`، والإعادة لا ترى إلا التعريف
        # المطويّ؛ فكان الالتباس يُمحى ويُحاكم الاستخدام على أول تعريف، ويتغيّر
        # الرقم الرئيسي بترتيب التعريفين.
        object.__setattr__(
            self, "ambiguous_coupon_codes", frozenset(ambiguous) | self.ambiguous_coupon_codes
        )

        foreign = dict(self.foreign_currency_rows)
        foreign_orders = {row.external_id for row in self.orders if row.currency != self.currency}
        if foreign_orders:
            foreign["orders"] = foreign.get("orders", 0) + len(foreign_orders)
        object.__setattr__(
            self,
            "orders",
            tuple(
                row
                for row in self.orders
                if self._contains(row.placed_at) and row.external_id not in foreign_orders
            ),
        )
        foreign_redemptions = [
            row
            for row in self.redemptions
            if row.discount_amount.currency != self.currency
            or row.order_external_id in foreign_orders
        ]
        if foreign_redemptions:
            foreign["redemptions"] = foreign.get("redemptions", 0) + len(foreign_redemptions)
            dropped = {id(row) for row in foreign_redemptions}
            object.__setattr__(
                self,
                "redemptions",
                tuple(row for row in self.redemptions if id(row) not in dropped),
            )
        foreign_transactions = [
            row for row in self.transactions if row.amount.currency != self.currency
        ]
        if foreign_transactions:
            foreign["transactions"] = foreign.get("transactions", 0) + len(foreign_transactions)
            object.__setattr__(
                self,
                "transactions",
                tuple(row for row in self.transactions if row.amount.currency == self.currency),
            )
        object.__setattr__(self, "foreign_currency_rows", foreign)
        # سجل الاستخدام يبقى من بدايته حتى نهاية التقرير: موضع الاستخدام
        # داخل الحدّ يعتمد على ما سبقه قبل `window_from`. قصّه من الطرفين
        # يعيد العدّ من الصفر ويُخفي أول خرق داخل النافذة. قواعد الكوبون
        # تستعمل `in_report_window` أدناه لتفصل دليل الموقع عن المبلغ المطالَب.
        # **مفتاح الطيّ هو الواقعة كاملةً، لا (الكود، الطلب).** الصفّان
        # اللذان ينشآن عن مطابقة الكود بلا حساسية للحالة متطابقان في كل
        # حقل — نفس اللحظة ونفس المبلغ ونفس الإسناد — فطيّهما استعادةُ
        # واقعة واحدة. أما مفتاحٌ بالكود والطلب وحدهما فيطوي **وقائع
        # مختلفة**: طلبٌ واحد قد يحمل استخدامين بلحظتين ومبلغين، وإسقاط
        # أحدهما يُنقص العدّ المرصود ويغيّر موضع الحدّ صامتًا. وهو ما وقع
        # فعلًا: صفّ الاستخدام بعملة غريبة في `QA-10` كان يُطوى فيختفي
        # اختلاط العملات الذي بُني الحارس ليعلنه.
        redemptions, lifetime = self._redemption_logs()
        object.__setattr__(self, "redemptions", redemptions)
        object.__setattr__(self, "_redemptions_through_as_of", lifetime)
        # **المعاملة دليلٌ عن الطلب، لا مطالبةٌ داخل النافذة.** ولذلك سقفها
        # `as_of` لا `window_to` — وهو نفس تعليل سجلّ الاستخدامات أعلاه.
        #
        # وقصّها عند `window_to` كان يُبطل `order_is_fully_settled` من أصله:
        # الحارس يحكم بالاكتمال من `transactions_complete_through` — علامة
        # مزامنة تمتدّ بعد النافذة — ثم ينظر في صفوف قُصَّت قبل أن يراها.
        # فردٌّ وقع بعد `window_to` يختفي، ويصير الطلب «مسوّى» وهو مردود.
        # مقيسٌ بنفس الوقائع ونافذتين: `window_to=10 يناير` تُنتج ٦٥ ريالًا
        # `actual_loss` بثقة `1.000` وبلا أي نقص، و`window_to=25 يناير`
        # تُنتج `payment_settlement_unverified` ولا تطالب بشيء. وهو خرقٌ
        # مباشر لقاعدة المصداقية: خسارة «مؤكدة» على مالٍ عاد لصاحبه.
        #
        # ولا يوسّع هذا أي مطالبة: مستهلكا المعاملات اثنان
        # (`_transactions_by_order` أدناه، و`payments.py`) وكلاهما يقرؤها
        # دليلًا على طلبٍ رُشِّح بالنافذة أصلًا.
        object.__setattr__(
            self,
            "transactions",
            tuple(row for row in self.transactions if self._settlement_evidence(row.occurred_at)),
        )
        # **الفهرسة هنا لا عند كل نداء** — `PERF-02`. `redemptions_of` كان يمسح
        # السجلّ كلّه ويفرزه في كل نداء، وهو يُنادى **مرّةً لكل كوبون** في أربع
        # قواعد. فمتجرٌ بألفٍ وخمسمئة كوبون وخمسة وثلاثين ألف استخدام كان يدفع
        # حاصلَ الضرب أربع مرّات — وهو نفس عيب `PERF-01` في `payments.py`، وقد
        # أُصلح هناك وحده. مقيس: ٧٫٦ ثانية للقواعد الأربع ⇐ ٠٫٢٤ بعد الفهرسة.
        #
        # ولا يتغيّر عقد `redemptions_of`: نفس مفتاح الفرز، ونفس الترتيب.
        grouped: dict[str, list[CouponRedemptionView]] = {}
        for row in self.redemptions:
            grouped.setdefault(row.coupon_code.casefold(), []).append(row)
        object.__setattr__(
            self,
            "_redemptions_by_code",
            {
                code: tuple(sorted(rows, key=lambda row: (row.redeemed_at, row.order_external_id)))
                for code, rows in grouped.items()
            },
        )
        # **ونفس العيب كان قائمًا في `order_is_fully_settled`** — مسحُ الطلبات
        # ومسحُ المعاملات، مرّةً لكل استخدامٍ مخالف. مقيس على ألفٍ وخمسمئة
        # كوبون وخمسين ألف طلب ومثلها معاملة: ١٤٫٤٠ ثانية للقاعدة الواحدة.
        by_external: dict[str, OrderView] = {}
        for order in self.orders:
            # `setdefault` لا الإسناد: `next()` كان يُرجع **أوّل** مطابق.
            by_external.setdefault(order.external_id, order)
        object.__setattr__(self, "_orders_by_external_id", by_external)

        by_order: dict[str, list[TransactionView]] = {}
        for transaction in self.transactions:
            if transaction.order_external_id is None:
                continue
            by_order.setdefault(transaction.order_external_id, []).append(transaction)
        object.__setattr__(
            self,
            "_transactions_by_order",
            {order_id: tuple(rows) for order_id, rows in by_order.items()},
        )

    def _redemption_logs(
        self,
    ) -> tuple[tuple[CouponRedemptionView, ...], dict[str, tuple[CouponRedemptionView, ...]]]:
        """السجلّ حتى نهاية التقرير (للمطالبة والمواقع)، والسجلّ حتى `as_of` (للاكتمال).

        `replace()` يعيد البناء من صفوفٍ قُصّت بالنافذة (المحرك يفعله ليضع
        `active_rules`)، فيُضمّ السجلّ الممتدّ المحفوظ وإلا ضاع في الإعادة.
        """
        unique: dict[tuple[object, ...], CouponRedemptionView] = {}
        through_as_of: dict[tuple[object, ...], CouponRedemptionView] = {}
        carried = [row for rows in self._redemptions_through_as_of.values() for row in rows]
        for row in (*carried, *self.redemptions):
            key = (
                row.coupon_code.casefold(),
                row.order_external_id,
                row.redeemed_at,
                row.discount_amount,
                row.attribution,
                row.customer_ref,
            )
            if row.redeemed_at <= self.as_of:
                through_as_of.setdefault(key, row)
            if self._through_report_end(row.redeemed_at):
                unique.setdefault(key, row)
        lifetime: dict[str, list[CouponRedemptionView]] = {}
        for row in through_as_of.values():
            lifetime.setdefault(row.coupon_code.casefold(), []).append(row)
        return tuple(unique.values()), {code: tuple(rows) for code, rows in lifetime.items()}

    def _contains(self, occurred_at: datetime) -> bool:
        if not self._through_report_end(occurred_at):
            return False
        return self.window_from is None or occurred_at >= self.window_from

    def _through_report_end(self, occurred_at: datetime) -> bool:
        if occurred_at > self.as_of:
            return False
        return self.window_to is None or occurred_at <= self.window_to

    def _settlement_evidence(self, occurred_at: datetime) -> bool:
        """هل يصلح هذا الصفّ دليلًا على تسوية طلبٍ داخل النافذة؟

        الحدّ الأدنى `window_from` كما هو، والأعلى `as_of` وحدها: الردّ
        واقعةٌ **لاحقة** على طلبٍ سابق، وقصّه عند `window_to` يُخفي الدليل
        ويُبقي المطالبة.
        """
        if occurred_at > self.as_of:
            return False
        return self.window_from is None or occurred_at >= self.window_from

    def in_report_window(self, occurred_at: datetime) -> bool:
        """هل يجوز أن يساهم الصفّ بمبلغ في التقرير الحالي؟"""
        return self._contains(occurred_at)

    def has_capability(self, capability: Capability) -> bool:
        return str(capability) in self.capabilities

    def will_run(self, rule_code: str) -> bool:
        """هل ستعمل هذه القاعدة على هذه التشغيلة؟

        السؤال الوحيد الذي يجوز لقاعدة أن تسأله عن أخرى. وهو **ليس** «ماذا
        أنتجت؟» — ذلك يكسر استقلال القواعد ويجعل ترتيب التنفيذ جزءًا من
        الرقم.

        **والإعدادات تُفحص دائمًا**، حتى بلا محرك: `rule_configs` جزء من
        `Dataset` نفسه، فنداءٌ مباشر يعرف التعطيل اليدوي ولا يعرف حدّ الباقة.
        """
        if not self.settings_for(rule_code).enabled:
            return False
        return self.active_rules is None or rule_code in self.active_rules

    def missing(self, required: frozenset[Capability]) -> frozenset[str]:
        return frozenset(str(item) for item in required if str(item) not in self.capabilities)

    def settings_for(self, rule_code: str) -> RuleSettings:
        return self.settings.get(rule_code, RuleSettings())

    def orders_by_external_id(self) -> Mapping[str, OrderView]:
        return {order.external_id: order for order in self.orders}

    def order_states_of(self, order_external_id: str) -> tuple[str, str] | None:
        """حالتا الطلب `(order_state, payment_state)`، داخل النافذة أو خارجها.

        `None` = لا نعرف الطلب أصلًا — وهو غير «نعرفه ولم يُدفع».
        """
        order = self._orders_by_external_id.get(order_external_id)
        if order is not None:
            return order.order_state, order.payment_state
        return self.redemption_order_states.get(order_external_id)

    def refunded_by_transactions(self, order_external_id: str) -> bool:
        """سجلّ المعاملات يثبت أن مبلغ الطلب رُدّ كاملًا — ولو لم تتغيّر حالته بعد.

        فحص Codex المستقل (2026-10-03): ردٌّ كامل مثبت مع حالة طلب متأخرة كان
        يُبقي الاستخدام شاغلًا موضع الحدّ، فيصير الاستخدام التالي المشروع «تجاوزًا
        مؤكَّدًا». ردٌّ بحالة `refunded`، أو ردودٌ جزئية تبلغ ما دُفع، كلاهما ردٌّ كامل.
        """
        if order_external_id in self.refunded_orders:
            return True
        rows = self._transactions_by_order.get(order_external_id, ())
        if any(row.status == TransactionStatus.refunded for row in rows):
            return True
        paid = sum((row.amount.amount for row in rows if row.is_paid), Decimal(0))
        returned = sum(
            (
                row.amount.amount
                for row in rows
                if row.status == TransactionStatus.partially_refunded
            ),
            Decimal(0),
        )
        return paid > 0 and returned >= paid

    def has_refund_transaction(self, order_external_id: str) -> bool:
        """سجلّ المعاملات يُظهر ردًّا كليًّا أو جزئيًّا على الطلب — ولو تأخّرت حالته.

        فحص Codex الثاني (2026-10-03): ردٌّ جزئي مثبت مع حالة دفع ما زالت
        ``paid`` كان يُدخل الطلب في التقدير، وDA-34 تستبعد المردود جزئيًّا.
        """
        return any(
            row.status in {TransactionStatus.refunded, TransactionStatus.partially_refunded}
            for row in self._transactions_by_order.get(order_external_id, ())
        )

    def order_is_fully_settled(self, order_external_id: str) -> bool:
        """يثبت أن الطلب دُفع كاملًا ولم يُرصد له ردّ لاحق.

        حالة الطلب ليست دليل قبض: الموصّل يتعمّد عدم اشتقاق ``paid`` منها.
        لذلك لا يكفي هنا إلا مجموع معاملات دفع موجبة يغطي إجمالي الطلب، مع
        غياب أي معاملة ردّ كلي أو جزئي. الغياب أو الفشل أو الإلغاء جوابها
        ``False``، كي لا يتحول كوبون على طلب لم يُحصّل إلى خسارة مؤكدة.
        """
        order = self._orders_by_external_id.get(order_external_id)
        if order is None or not order.has_amounts:
            return False
        # غياب ردٍّ في سجل ناقص ليس دليلًا على عدم وقوعه. والعلامة المائية
        # هي آخر لحظة أثبت السحب تغطيتها، فلا بد أن تبلغ **لحظة التقرير**:
        # بلوغها الطلب وحده يترك فجوةً بين العلامة و`as_of` قد يقع فيها ردّ
        # لم نقرأه، ثم يحوّل غيابه المجهول إلى خسارة مؤكدة.
        if (
            self.transactions_complete_through is None
            or self.transactions_complete_through < self.as_of
        ):
            return False
        if order.order_state in {OrderState.cancelled, OrderState.refunded}:
            return False
        if order.payment_state in {
            PaymentState.failed,
            PaymentState.refunded,
            PaymentState.partially_refunded,
            PaymentState.pending,
            PaymentState.cod_pending,
        }:
            return False

        paid = Money.zero(order.currency)
        saw_paid = False
        for transaction in self._transactions_by_order.get(order_external_id, ()):
            if transaction.occurred_at < order.placed_at:
                continue
            if transaction.status in {
                TransactionStatus.refunded,
                TransactionStatus.partially_refunded,
            }:
                return False
            if transaction.is_paid:
                paid = paid + transaction.amount
                saw_paid = True
        return saw_paid and paid.amount >= order.grand_total.amount

    def redemptions_through_as_of(self, code: str) -> Sequence[CouponRedemptionView]:
        """كل استخدامات الكوبون حتى `as_of` — للمقارنة بعدّاد سلة، لا للمطالبة."""
        return self._redemptions_through_as_of.get(code.casefold(), ())

    def redemptions_of(self, code: str) -> Sequence[CouponRedemptionView]:
        """استخدامات كوبون بعينه **مرتّبة بزمنها**.

        الترتيب جزء من العقد لا تفصيل تنفيذي: حكم «ما بعد الحدّ» يقوم عليه،
        وترتيبٌ غير مستقرّ يجعل نفس المدخلات تُنتج نتائج مختلفة — وهو ما
        يمنعه شرط الخروج «نفس المدخلات ⇒ نفس المخرجات».

        **وقراءةٌ من فهرس لا مسحٌ** (`PERF-02`): الفرز وقع مرّةً في
        `__post_init__`، فالنداء هنا بحثٌ في قاموس. والحارس
        `TestTheRedemptionLogIsWalkedOnce` يعدّ المرات التي يُمسح فيها السجلّ.
        """
        return self._redemptions_by_code.get(code.casefold(), ())
