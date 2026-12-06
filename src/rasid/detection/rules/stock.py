"""قواعد المخزون — وفيها تصحيح `audit.md` A-4 و A-5.

قاعدتان: واحدة تُشحن عاملة، وواحدة **تُشحن معلنةً أنها لا تستطيع العمل**.
الثانية ليست كودًا ميتًا: التاجر الذي يفتح صفحة «ما لا نراه» يجب أن يجد
«تقدير خسارة النفاد» مذكورًا بسببه، لا أن يظنّ أننا حسبناه ووجدناه صفرًا.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from rasid.core.money import Money
from rasid.detection.dataset import Dataset, ProductView
from rasid.detection.finding import Evidence, Finding, RuleOutcome, RuleSkip
from rasid.detection.rule import (
    REASON_NO_DATA,
    REASON_ORDER_LINES_UNAVAILABLE,
    REASON_PRODUCT_PRICE_MISSING,
    confidence_of,
)
from rasid.domain.enums import Capability, EvidenceKind, FindingCategory, Severity


class NegativeStockRule:
    """منتجات بكمية سالبة — **قيمة معرّضة لا خسارة**.

    `audit.md` A-4 صريح: النسخة السابقة صنّفتها خسارة مؤكدة، والصحيح أنها
    انكشاف تشغيلي. المال **لم يخرج**: هذه طلبات مؤكدة على كمية غير موجودة،
    قد تُلغى وقد تُوفّى بتوريد عاجل. تسميتها خسارة تُنتج رقمًا لا يقابله مال.

    و`stock_is_measurable` يحمي من `audit.md` A-5: المنتج غير المحدود لا
    ينفد ولا يسلب، والكمية الغائبة «لا نعرف» لا «صفر».
    """

    code = "stock.negative"
    version = 5
    """٢: الحكم للمتغيّر لا لمجموع المنتج، والبصمة تتبع مجموعة الأصناف.
    ٥: متغيّرٌ بلا سعر لا يستعير سعر المنتج الأب، بقرار المالك (2026-10-04).

    كانت البصمة واحدة لكل متجر (`subject=""`)، فتجاهلُ التاجر لمنتجٍ واحد كان
    يُخفي كل منتجٍ ينزل تحت الصفر بعده. والآن أيّ تغيّر في الأصناف السالبة
    نتيجةٌ جديدة، وما لم يتغيّر يحفظ حكم التاجر.
    """
    requires = frozenset({Capability.products_read})

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        if not dataset.products:
            return RuleOutcome.skipped(self.code, REASON_NO_DATA)

        negative = [item for product in dataset.products for item in _negative_items(product)]
        # صنفٌ بلا سعر قيمته مجهولة لا صفر: يُعلن ولا يدخل المبلغ (مراجعة Codex).
        unpriced = sorted({item.product_id for item in negative if not item.price.is_positive})
        priced = [item for item in negative if item.price.is_positive]
        skips = (
            (
                RuleSkip(
                    rule_code=self.code,
                    reason_key=REASON_PRODUCT_PRICE_MISSING,
                    details={"products": ",".join(unpriced)},
                ),
            )
            if unpriced
            else ()
        )
        if not priced:
            return RuleOutcome(skips=skips)
        return RuleOutcome(findings=(self._finding(priced, dataset.currency),), skips=skips)

    def _finding(self, items: list[_StockItem], currency: str) -> Finding:
        total = Money.zero(currency)
        evidence = []
        items = sorted(items, key=lambda item: item.key)
        for item in items:
            units = abs(item.quantity)
            value = item.price * units
            total = total + value
            data = {"quantity": str(item.quantity), "units": str(units)}
            if item.variant_id:
                data["variant"] = item.variant_id
            evidence.append(
                Evidence(
                    kind=EvidenceKind.product,
                    ref_external_id=item.product_id,
                    amount=value,
                    reason_key="evidence.stock.negative_quantity",
                    data=data,
                )
            )
        products = {item.product_id for item in items}
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.exposure,
            severity=Severity.high,
            confidence_score=Decimal(confidence_of(exact=True)),
            amount=total,
            subject=",".join(item.key for item in items),
            formula=(
                "sum(abs(quantity) * price where quantity < 0), per variant for products "
                "with variants (the variant's own price; a variant without one is "
                "reported, not priced), per product otherwise"
            ),
            inputs={
                "products": str(len(products)),
                "items": str(len(items)),
                "amount": str(total.amount),
            },
            title_key="finding.stock.negative.title",
            body_key="finding.stock.negative.body",
            recommendation_key="finding.stock.negative.recommendation",
            params={"count": str(len(products))},
            evidence=tuple(evidence),
            affected_products_count=len(products),
        )


@dataclass(frozen=True, slots=True)
class _StockItem:
    product_id: str
    variant_id: str
    quantity: int
    price: Money

    @property
    def key(self) -> str:
        return f"{self.product_id}:{self.variant_id}" if self.variant_id else self.product_id


def _negative_items(product: ProductView) -> list[_StockItem]:
    """الأصناف السالبة في منتج: متغيّراته إن وُجدت، وإلا المنتج نفسه.

    كمية المنتج ذي المتغيّرات مجموعٌ قد يُخفي متغيّرًا سالبًا، أو يكرّر ما في
    متغيّراته إن جُمع معها. فحين توجد متغيّرات تُقرأ وحدها.
    """
    # منتجٌ حذفه التاجر في المنصة لا يُنصح بإعادة جرده (حملة التدقيق الرابعة).
    if not product.track_inventory or product.unlimited_quantity or product.is_deleted:
        return []
    if product.variants:
        return [
            _StockItem(
                product_id=product.external_id,
                variant_id=variant.external_id,
                quantity=variant.quantity,
                # **سعر المتغيّر وحده** (C-STOCK، محرك Codex المستقل؛ قرار المالك
                # 2026-10-04): المقاس قد يختلف سعره عن الأب، واستعارة سعر الأب
                # كانت تخترع مبلغًا. بلا سعر يُعلن الصنف ولا يُسعَّر.
                price=variant.price,
            )
            for variant in product.variants
            if not variant.unlimited_quantity
            and variant.quantity is not None
            and variant.quantity < 0
        ]
    if product.quantity is not None and product.quantity < 0:
        return [
            _StockItem(
                product_id=product.external_id,
                variant_id="",
                quantity=product.quantity,
                price=product.price,
            )
        ]
    return []


class OutOfStockLossRule:
    """تقدير إيراد ضائع بسبب النفاد — **غير قابل للحساب اليوم، ويقول ذلك**.

    المعادلة تحتاج **معدل مبيعات بنافذة زمنية** لكل منتج، ومصدره الوحيد
    `order_lines`. والجدول فارغ بقرار معلن: لا مصدر موثَّق لبنود الطلب في
    `assumptions.md` (A-15)، وجدول فارغ أصدق من صفوف مبنية على شكل مخمَّن.

    **ولماذا لا نستعمل `sold_quantity` بديلًا:** هو عدّاد **تراكمي على عمر
    المنتج** لا مبيعات نافذة. قسمته على أيام النافذة يخلط مبيعات سنة بمعدل
    شهر، ويُنتج رقمًا يبدو معقولًا وهو خطأ بمرتبة كاملة. الامتناع المعلن أصدق
    من تقدير لا نستطيع الدفاع عنه.

    القاعدة مشحونة معطَّلة الحساب عمدًا: `requires` تمرّ، ثم تُعلن التخطّي —
    فتظهر للتاجر في «ما لا نراه» بدل أن تختفي من الوجود.
    """

    code = "stock.out_of_stock_loss"
    version = 1
    requires = frozenset({Capability.products_read})

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        _ = dataset
        return RuleOutcome.skipped(self.code, REASON_ORDER_LINES_UNAVAILABLE)
