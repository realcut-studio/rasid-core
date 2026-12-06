"""قاعدة الدفع المتعثّر — وفيها تصحيح `audit.md` A-3.

النسخة السابقة صنّفت «طلبات فشل أو تعلّق دفعها» **خسارة مؤكدة** وأدخلتها
الرقم الرئيسي. وكان ذلك أكبر مصدر تضخيم فيه لسببين:

1. طلب الدفع عند الاستلام يبدأ حياته غير مدفوع، فكان يُعدّ تعثّرًا. حُسم في
   PHASE G: `cod_pending` حالة مستقلة، وهذه القاعدة لا تلمسها.
2. مالٌ **لم يدخل** ليس مالًا **خرج**. `architecture.md` §٤ يسمّي «طلب تعثّر
   دفعه» مثالًا لـ `POTENTIAL_REVENUE` صراحةً، لا لخسارة مؤكدة.

**والنقص المعلن:** استثناء العملاء الذين عادوا واشتروا يحتاج دليلًا موجبًا
على الدفع — أي معاملة بحالة `paid` (V-33). ومورد المعاملات غير مسحوب اليوم
(القدرة `awaiting_live_probe` بانتظار Q-1). فالرقم **حدّ أعلى غير مخصوم منه
المتعافون**، وهذا يُكتب في `inputs` و`params` ليصل التاجر لا ليبقى في تعليق.

استنتاج «تعافى» من غياب حالة `failed` مرفوض صراحةً: «ليست فاشلة» ليست دليلًا
موجبًا على الدفع، وهي القاعدة التي حُسمت في PHASE G ولا يُستثنى منها هنا.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

from rasid.core.money import Money
from rasid.detection.dataset import Dataset, OrderView
from rasid.detection.finding import Evidence, Finding, RuleOutcome
from rasid.detection.rule import REASON_AMOUNTS_MISSING, confidence_of
from rasid.domain.enums import (
    Capability,
    EvidenceKind,
    FindingCategory,
    OrderState,
    Severity,
    TransactionStatus,
)

RECOVERY_CAPABILITY = str(Capability.transactions_read)

LIMITATION_CAPABILITY_MISSING = "finding.limitation.recovery_unmeasured"
LIMITATION_RECOVERY_PARTIAL = "finding.limitation.recovery_partial"
"""القدرة قائمة لكن التعافي غير مقيس كاملًا: سجلّ لا يمتدّ إلى آخر الطلبات
(`DET-19`)، أو عميلٌ بلا بصمة، أو **طلبٌ لاحق لنفس العميل لا يُظهر السجل دفعه**
— دفعٌ عند الاستلام أو بوابةٌ لا يُظهرها سجل المنصة (Q-1). نصٌّ واحد لكلّها لأن
الجملة التي يحتاجها التاجر واحدة: قد يشمل المبلغ طلبات اكتمل دفعها لاحقًا.
ونصّ «صلاحية غير متاحة» يبقى للقدرة الغائبة وحدها.
"""

LIMITATION_RECOVERY_WINDOW_OPEN = "finding.limitation.recovery_window_open"
"""تعثّر دفع بعض الطلبات المعدودة قبل أقل من `RECOVERY_WINDOW` من لحظة الكشف.

مراجعة المالك (G09، 2026-10-02): «تعثّرٌ قبل يومين لا يقطع أن العميل لن يعود».
النصّ العام (سجلّ لا يُظهر كل طرق الدفع) لم يكن سبب الحالة، فلهذه نصّها: كثيرٌ
من العملاء يعيدون المحاولة خلال الأسبوع، والمبلغ مرشّحٌ للانخفاض.
"""

_CLOSED_ORDER_STATES = frozenset({OrderState.cancelled, OrderState.refunded})

RECOVERY_WINDOW = timedelta(days=7)
"""أقصى ما يفصل الطلب المتعثّر عن إعادة محاولته — `DET-102`.

**والحدّ لازم لأن غيابه يجعل كل شراء لاحق تعافيًا.** كان الشرط «نفس العميل
وطلبٌ لاحق» بلا مدى، والنافذة تصل إلى سنة في باقة برو: فعميلٌ يشتري شهريًا
يمحو كل طلب تعثّر له في السنة، وطلبٌ في ديسمبر «يُعافي» طلبًا سقط في يناير.

وسبعة أيام لأن ما نقيسه **إعادة محاولة دفعٍ لنفس النيّة**: بطاقةٌ رُفضت
فبُدِّلت، أو محفظةٌ شُحنت. وما بعد الأسبوع قرار شراء جديد — لا يُخصم من
خسارةٍ وقعت، ولو كان من نفس العميل ولنفس المبلغ.
"""


def _payments_cover_the_window(dataset: Dataset) -> bool:
    """هل يمتدّ سجلّ المعاملات إلى آخر ما رأيناه من طلبات؟ — `DET-19`.

    **القدرة ليست الكفاية.** `has_capability(transactions_read)` تقول «نستطيع
    قراءة المعاملات»، ولا تقول «قرأنا ما يكفي للحكم». والفرق يقع عند **حافّة
    النافذة**: `Dataset.__post_init__` يقصّ كل شيء عند `window_to`، فدفعةٌ
    وصلت بعده بنصف ساعة **غير موجودة في البيانات أصلًا** — والطلب الذي
    تعافى بها يُعرض «إيرادًا ضائعًا» بثقة `1.000` وبلا سطر نقص واحد.

    والقياس: آخر طلب مقروء مقابل آخر معاملة مقروءة. إن كان الطلب أحدث فبينهما
    فجوةٌ **لا نرى فيها شيئًا**، وكل تعافٍ وقع فيها غير مقيس. وسجلّ معاملات
    فارغ حالةٌ من هذه: لا تغطية إطلاقًا.

    ولا يُستثنى من هذا «قد لا يكون هناك تعافٍ»: الامتناع عن الحكم هو الحكم
    الصحيح حين تغيب البيانات، وهو ما تعنيه قاعدة المصداقية بالضبط.
    """
    failed = [order for order in dataset.orders if order.payment_failed]
    if not failed:
        return True
    complete_through = dataset.transactions_complete_through
    if complete_through is None:
        return False
    # **نافذةٌ تنتهي قبل لحظة الحكم تُخفي إعادة المحاولة.** `Dataset` يقصّ الطلبات
    # عند `window_to`، فطلبٌ مدفوع بعده لنفس العميل غير مرئي أصلًا، ومتعثّرٌ قبله
    # بأقل من أسبوع لا يُحكم بعدم تعافيه (مراجعة مستقل، 2026-09-30).
    window_to = dataset.window_to
    if (
        window_to is not None
        and window_to < dataset.as_of
        and any(order.placed_at + RECOVERY_WINDOW > window_to for order in failed)
    ):
        return False
    report_end = min(dataset.as_of, dataset.window_to or dataset.as_of)
    required_through = max(min(order.placed_at + RECOVERY_WINDOW, report_end) for order in failed)
    return complete_through >= required_through


def _unmeasured_groups(
    dataset: Dataset,
    pending: Sequence[OrderView],
    *,
    paid_by_customer: dict[str, list[OrderView]],
    used: set[str],
) -> tuple[set[str], set[str]]:
    """متعثّرات لا يُجزم بعدم تعافيها، والمبلغ لا يتغيّر بها (حملة التدقيق الرابعة).

    كلها تُنزل الثقة وتُعلن أن التعافي غير مقيس كاملًا:

    1. **نافذة الإعادة لم تنقضِ عند لحظة الحكم.** `Dataset` لا يرى ما بعد
    `as_of`، فإعادةٌ بعد دقائق منه غير مرئية؛ والحكم بعدم التعافي سابقٌ
    لأوانه. (الحالة `window_to < as_of` تُعلن من قبل.)
    2. **دفعٌ مكتمل لطلبٍ لا نعرفه** داخل النافذة: سجلّ الطلبات لم يصل إليه
    بعد، وقد يكون هو الإعادة. لا بصمة عميل على المعاملة، فلا يُخصم به.
    3. **طلبٌ مدفوع لنفس العميل أصغر من المتعثّر** داخل النافذة: إعادةٌ بعد
    خصم أو شحن أرخص محتملة، ولا يُخصم الفرق بلا رابط مثبت (`DET-102`).

    يعيد (كل غير المقيس، وما سببه الوحيد أن نافذة الإعادة لم تنقضِ): للثاني نصٌّ
    خاص يقول إن العميل قد يعود ويدفع (G09).
    """
    unmeasured: set[str] = set()
    window_only: set[str] = set()
    report_end = min(dataset.as_of, dataset.window_to or dataset.as_of)
    known_ids = {order.external_id for order in dataset.orders}
    orphan_paid = [
        row
        for row in dataset.transactions
        if row.status == TransactionStatus.paid
        and row.order_external_id is not None
        and row.order_external_id not in known_ids
    ]
    for group in _attempt_groups(pending):
        members = {order.external_id for order in group}
        open_window = any(order.placed_at + RECOVERY_WINDOW > report_end for order in group)
        orphan = any(
            failed.placed_at < row.occurred_at <= failed.placed_at + RECOVERY_WINDOW
            and row.amount >= failed.grand_total
            for failed in group
            for row in orphan_paid
        )
        anchor = _largest(group)
        smaller_paid = anchor.customer_ref is not None and any(
            candidate.external_id not in used
            and candidate.external_id not in members
            and any(
                failed.placed_at < candidate.placed_at <= failed.placed_at + RECOVERY_WINDOW
                for failed in group
            )
            for candidate in paid_by_customer.get(anchor.customer_ref, ())
        )
        if open_window or orphan or smaller_paid:
            unmeasured.update(members)
        if open_window and not (orphan or smaller_paid):
            window_only.update(members)
    return unmeasured, window_only


class FailedPaymentRule:
    """طلبات تعثّر دفعها ولم يصل مالها.

    الفئة `POTENTIAL_REVENUE` لا `ACTUAL_LOSS`: التاجر لم يخسر مالًا كان في
    يده، بل لم يستلم مالًا كان في طريقه. الفرق ليس لغويًا — الأول يدخل الرقم
    الرئيسي والثاني بطاقة منفصلة بصياغة مختلفة.
    """

    code = "payment.failed_orders"
    version = 6
    """٣ لا ٢: `DET-102` غيّر **شرط التعافي** فتغيّر المبلغ المعروض.

    والنسخة عقدٌ لا ترقيم: تركُها ٢ يعني أن نتيجةً محسوبة بالشرط القديم
    وأخرى بالجديد تحملان الرقم نفسه اسمًا — فلا يُعاد حساب ما خُزِّن، ويقرأ
    التاجر رقمًا لا تنتجه القاعدة اليوم.
    """
    requires = frozenset({Capability.orders_read, Capability.order_amounts_breakdown})

    def evaluate(self, dataset: Dataset) -> RuleOutcome:
        failed = [order for order in dataset.orders if order.payment_failed]
        if not failed:
            # **صفرٌ مقيس لا نقص تغطية** (حملة التدقيق الرابعة): متجرٌ بلا طلب
            # متعثّر كان يُعرض تحت «قواعد لم تُطبّق: لا بيانات كافية».
            return RuleOutcome()

        priced = [order for order in failed if order.has_amounts]
        unpriced = [order for order in failed if not order.has_amounts]
        if not priced:
            # طلبات متعثّرة نراها بلا مبالغ: القائمة لا تحمل `amounts` (V-24).
            # جمع أصفارها يُنتج «صفر ريال متعثّر» وهو أسوأ من الامتناع.
            return RuleOutcome.skipped(self.code, REASON_AMOUNTS_MISSING, orders=str(len(failed)))

        recovered, unproven, window_only = self._recovered_orders(dataset, priced)
        lost = [order for order in priced if order.external_id not in recovered]
        skips = (
            RuleOutcome.skipped(
                self.code,
                REASON_AMOUNTS_MISSING,
                orders=str(len(unpriced)),
            ).skips
            if unpriced
            else ()
        )
        if not lost:
            return RuleOutcome(skips=skips)
        return RuleOutcome(
            findings=(
                self._finding(lost, priced, recovered, unproven, window_only, dataset=dataset),
            ),
            skips=skips,
        )

    def _recovered_orders(
        self, dataset: Dataset, orders: Sequence[OrderView]
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
        """طلبات وصلها مالها رغم تعثّر محاولة سابقة.

        **الدليل الموجب وحده:** مجموع معاملات `paid` يغطي مبلغ الطلب نفسه، أو
        طلبٌ لاحق لنفس بصمة العميل ثبت دفعه كاملًا. معاملة جزئية، أو معاملة
        سبقت الطلب، لا تثبت تعافيه. بلا مورد المعاملات تعود المجموعة فارغة —
        أي لا يُستثنى أحد — والرقم يبقى حدًّا أعلى **معلنًا**.

        **والمجموعة الثانية: متعثّرٌ له إعادةُ محاولةٍ لا نستطيع الحكم عليها.**
        طلبٌ لاحق لنفس العميل داخل النافذة، غير متعثّر ولا ملغى، ولا يُثبت
        السجلّ دفعه — دفعٌ عند الاستلام، أو بوابة لا يُظهرها سجل المنصة (Q-1)، أو
        طلبٌ لم تُجلب تفاصيله بعد. غيابه من السجل ليس دليل عدم الدفع، فلا يُعرض
        المتعثّر «إيرادًا لم يُحصَّل» بثقة كاملة.
        """
        if not dataset.has_capability(Capability.transactions_read):
            return frozenset(), frozenset(), frozenset()

        orders_by_id = {order.external_id: order for order in dataset.orders if order.has_amounts}
        paid_by_order = {external_id: Money.zero(dataset.currency) for external_id in orders_by_id}
        paid_evidence: set[str] = set()
        for row in dataset.transactions:
            external_id = row.order_external_id
            order = orders_by_id.get(external_id or "")
            if order is None or row.occurred_at < order.placed_at:
                continue
            if row.status == TransactionStatus.paid:
                paid_by_order[order.external_id] = paid_by_order[order.external_id] + row.amount
                paid_evidence.add(order.external_id)
            elif row.status in {
                TransactionStatus.refunded,
                TransactionStatus.partially_refunded,
            }:
                paid_by_order[order.external_id] = paid_by_order[order.external_id] - row.amount
        fully_paid = frozenset(
            external_id
            for external_id, paid in paid_by_order.items()
            if external_id in paid_evidence and paid >= orders_by_id[external_id].grand_total
        )
        recovered = set(fully_paid & {order.external_id for order in orders})

        # **فهرسةٌ بالعميل قبل المسح، والدلالة لا تتغيّر بها.** أوّل شرط في
        # `_retries` تطابقُ بصمة العميل، والمتعثّر بلا بصمة يُتخطّى قبله —
        # فمرشّحٌ خارج دلو `failed.customer_ref` لا يمكن أن يطابق أصلًا.
        #
        # ومسحُ كل الطلبات لكل متعثّر كان **حاصلَ ضرب**: `Dataset` يحمل نافذة
        # الباقة كاملة بلا سقف صفوف، فمتجرٌ كبير على نافذة سنة يجعل هذه الحلقة
        # وحدها دقائق — وهو بالضبط المتجر الذي يدفع أكثر. والكشف يقع اليوم
        # داخل مهمّة عامل (`BIZ-03`) تشارك المجمع الذي تحسب له
        # `docs/runbooks/capacity.md` §٢ ميزانيةَ الطابور، فمهمّةٌ تمتدّ دقائق
        # تحجز خانةً فيه.
        paid_by_customer: dict[str, list[OrderView]] = {}
        for candidate in orders_by_id.values():
            if candidate.external_id in fully_paid and candidate.customer_ref is not None:
                paid_by_customer.setdefault(candidate.customer_ref, []).append(candidate)

        # **طلبٌ مدفوع واحد يُعافي محاولةً واحدة** (مراجعة مستقل): كان يمحو كل
        # متعثّر لنفس العميل في أسبوعه، فشراءٌ بمئة يُسقط سلّتين بمئتين. المحاولات
        # المتكرّرة للسلة نفسها مجموعةٌ واحدة (`_attempt_groups`)، والمدفوع يُحجز لها.
        used: set[str] = set()
        pending = [order for order in orders if order.external_id not in recovered]
        for group in _attempt_groups(pending):
            anchor = _largest(group)
            if anchor.customer_ref is None:
                continue
            members = {order.external_id for order in group}
            match = next(
                (
                    candidate
                    for candidate in sorted(
                        paid_by_customer.get(anchor.customer_ref, ()),
                        key=lambda item: (item.placed_at, item.external_id),
                    )
                    if candidate.external_id not in used
                    and candidate.external_id not in members
                    and candidate.grand_total >= anchor.grand_total
                    and any(self._retries(candidate, failed) for failed in group)
                ),
                None,
            )
            if match is not None:
                used.add(match.external_id)
                recovered.update(members)

        unproven_by_customer: dict[str, list[OrderView]] = {}
        for candidate in dataset.orders:
            if (
                candidate.customer_ref is not None
                and candidate.external_id not in fully_paid
                and not candidate.payment_failed
                and candidate.order_state not in _CLOSED_ORDER_STATES
            ):
                unproven_by_customer.setdefault(candidate.customer_ref, []).append(candidate)
        unproven = {
            failed.external_id
            for failed in orders
            if failed.customer_ref is not None
            and failed.external_id not in recovered
            and any(
                self._may_retry(candidate, failed)
                for candidate in unproven_by_customer.get(failed.customer_ref, ())
            )
        }

        unmeasured, window_only = _unmeasured_groups(
            dataset,
            [order for order in orders if order.external_id not in recovered],
            paid_by_customer=paid_by_customer,
            used=used,
        )
        # إعادةُ محاولةٍ لا يُثبتها السجل سببٌ آخر غير النافذة، فلا يُنسب لها وحدها.
        window_only -= unproven
        unproven.update(unmeasured)
        return frozenset(recovered), frozenset(unproven), frozenset(window_only)

    @staticmethod
    def _may_retry(candidate: OrderView, failed: OrderView) -> bool:
        """شروط `_retries` بلا دليل الدفع — وطلبٌ بلا مبالغ قد يغطّي المبلغ."""
        return (
            candidate.external_id != failed.external_id
            and failed.placed_at < candidate.placed_at <= failed.placed_at + RECOVERY_WINDOW
            and (not candidate.has_amounts or candidate.grand_total >= failed.grand_total)
        )

    @staticmethod
    def _retries(candidate: OrderView, failed: OrderView) -> bool:
        """هل هذا الطلب **إعادةُ محاولةٍ** للمتعثّر لا شراءً جديدًا؟ — `DET-102`.

        ثلاثة شروط، وكان الأخيران غائبَين:

        1. **نفس العميل، وطلبٌ آخر.** (كان قائمًا.)
        2. **يغطّي مبلغه.** بلا هذا كان طلبٌ لاحق بعشرين ريالًا يمحو طلبًا
           متعثّرًا بخمسة آلاف — فيسقط من الرقم كاملًا. والاستبعاد هنا
           يُنقص ما يُعرض على التاجر، فخطؤه صامت: رقمٌ أصغر لا يشتكي منه أحد
           ولا يظهر في شاشة.
        3. **داخل `RECOVERY_WINDOW`.** بلا هذا يمحو كل شراء لاحق في النافذة
           كلها ما تعثّر قبله بأشهر.

        والمقارنة `>=` لا `==`: التاجر قد يعيد الطلب بمبلغ أعلى (شحن، أو
        صنف أضيف)، وذلك تعافٍ. والأقلّ ليس تعافيًا **جزئيًّا** بل ليس تعافيًا
        — لأن الفرق يبقى مالًا لم يصل، وهو بالضبط ما تقيسه هذه القاعدة.
        """
        return (
            candidate.external_id != failed.external_id
            and candidate.customer_ref == failed.customer_ref
            and failed.placed_at < candidate.placed_at <= failed.placed_at + RECOVERY_WINDOW
            and candidate.grand_total >= failed.grand_total
        )

    def _finding(
        self,
        lost: Sequence[OrderView],
        priced: Sequence[OrderView],
        recovered: frozenset[str],
        unproven: frozenset[str],
        window_only: frozenset[str],
        *,
        dataset: Dataset,
    ) -> Finding:
        counted, repeats = _one_per_attempt(lost)
        total = Money.zero(dataset.currency)
        evidence = []
        for order in sorted(counted, key=lambda item: item.external_id):
            total = total + order.grand_total
            evidence.append(
                Evidence(
                    kind=EvidenceKind.order,
                    ref_external_id=order.external_id,
                    amount=order.grand_total,
                    occurred_at=order.placed_at,
                    reason_key="evidence.payment.failed",
                    data={
                        "raw_status": order.raw_status,
                        "payment_method": order.payment_method_code,
                    },
                )
            )

        # **هذا هو إعلان النقص.** يسافر مع الرقم إلى اللوحة، فيقرأ التاجر أن
        # المتعافين غير مخصومين وأن السبب قدرة غائبة — لا أن يكتشف ذلك بنفسه.
        has_transactions = dataset.has_capability(Capability.transactions_read)
        counted_ids = {order.external_id for order in counted}
        record_sound = (
            has_transactions
            and all(order.customer_ref is not None for order in priced)
            and _payments_cover_the_window(dataset)
        )
        recovery_measurable = record_sound and not (unproven & counted_ids)
        # **السجل سليم، والسبب الوحيد أن الأسبوع لم ينقضِ** — النصّ الخاص (G09).
        window_open = (
            record_sound
            and bool(window_only & counted_ids)
            and (unproven & counted_ids) <= window_only
        )
        limitation = ""
        if not recovery_measurable:
            if not has_transactions:
                limitation = LIMITATION_CAPABILITY_MISSING
            elif window_open:
                limitation = LIMITATION_RECOVERY_WINDOW_OPEN
            else:
                limitation = LIMITATION_RECOVERY_PARTIAL
        return Finding(
            rule_code=self.code,
            rule_version=self.version,
            category=FindingCategory.potential_revenue,
            severity=Severity.high,
            confidence_score=Decimal(confidence_of(exact=recovery_measurable)),
            amount=total,
            # **البصمة تتبع الطلبات المعدودة** (مراجعة مستقل): كانت واحدة لكل متجر،
            # فاستبعادُ التاجر لطلبات هذا الشهر يُخفي متعثّرات الشهر القادم معها.
            subject=",".join(sorted(order.external_id for order in counted)),
            formula=(
                "sum(max(order.grand_total) per customer attempt group where "
                "payment_state = failed and "
                "sum(paid_transaction.amount where occurred_at >= order.placed_at) "
                "< order.grand_total and no fully_paid_order for the same customer "
                f"within {RECOVERY_WINDOW.days}d covering its grand_total; "
                f"failed orders of one customer within {RECOVERY_WINDOW.days}d of the "
                "group's first attempt are one attempt group) within report_window"
            ),
            inputs={
                "failed_orders": str(len(priced)),
                "recovered_excluded": str(len(recovered)),
                "repeat_attempts_excluded": str(repeats),
                "recovery_unproven": str(len(unproven & {order.external_id for order in counted})),
                "counted": str(len(counted)),
                "amount": str(total.amount),
                "recovery_measurable": "true" if recovery_measurable else "false",
            },
            title_key="finding.payment.failed_orders.title",
            body_key="finding.payment.failed_orders.body",
            recommendation_key="finding.payment.failed_orders.recommendation",
            params={
                "count": str(len(counted)),
                # مفتاح ترجمة يعرضه الواجهة تحذيرًا تحت الرقم مباشرةً.
                "limitation_key": limitation,
                # **القدرة تُسمّى حين تكون هي السبب فعلًا** (`DET-19`). صار
                # النقص يقع أيضًا والقدرة قائمة — عند حافّة النافذة — ووسمُه
                # حينها بـ«قدرة غائبة» يرسل التاجر يبحث عن إذن ممنوح أصلًا.
                "missing_capability": "" if has_transactions else RECOVERY_CAPABILITY,
            },
            evidence=tuple(evidence),
            affected_orders_count=len(counted),
        )


def _largest(group: Sequence[OrderView]) -> OrderView:
    return max(group, key=lambda item: (item.grand_total.amount, item.external_id))


def _attempt_groups(orders: Sequence[OrderView]) -> list[list[OrderView]]:
    """المتعثّرات لنفس البصمة داخل `RECOVERY_WINDOW` من أول محاولة: سلةٌ واحدة.

    والطلب بلا بصمة مجموعةٌ وحده.
    """
    groups: list[list[OrderView]] = []
    by_customer: dict[str, list[OrderView]] = {}
    for order in orders:
        if order.customer_ref is None:
            groups.append([order])
        else:
            by_customer.setdefault(order.customer_ref, []).append(order)
    for customer_ref in sorted(by_customer):
        current: list[OrderView] = []
        for order in sorted(
            by_customer[customer_ref], key=lambda item: (item.placed_at, item.external_id)
        ):
            if current and order.placed_at > current[0].placed_at + RECOVERY_WINDOW:
                groups.append(current)
                current = []
            current.append(order)
        if current:
            groups.append(current)
    return groups


def _one_per_attempt(lost: Sequence[OrderView]) -> tuple[list[OrderView], int]:
    """محاولاتٌ متكرّرة لنفس العميل على نفس السلة تُعدّ **طلبًا ضائعًا واحدًا**.

    عميلٌ رُفضت بطاقته ثلاث مرّات في دقائق على سلة بخمسمئة ريال أنشأ ثلاثة
    طلبات متعثّرة، والإيراد الذي لم يصل خمسمئة لا ألف وخمسمئة. فالمتعثّرات لنفس
    البصمة داخل `RECOVERY_WINDOW` من أول محاولة في مجموعتها تُحسب بأكبرها مبلغًا.
    والطلب بلا بصمة لا يُجمع مع غيره — ولا يُقاس تعافيه أصلًا، فنتيجته معلنة
    النقص. يعيد (المعدود، عدد المحاولات المستبعدة).
    """
    groups = _attempt_groups(lost)
    counted = [_largest(group) for group in groups]
    return counted, sum(len(group) - 1 for group in groups)
