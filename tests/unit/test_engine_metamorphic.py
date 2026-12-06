"""خصائص طفرية على المحرك — نغيّر المدخل بطريقة معلومة النتيجة ونقارن المخرجات.

`test_engine_invariants.py` يتحقق من قوانين المصداقية **داخل** تشغيلة واحدة. هذه
الاختبارات تقارن **تشغيلتين** لمدخلين بينهما علاقة معروفة، فتمسك ما لا يمسكه فحص
تشغيلة منفردة، وأهمها ما يصيب التاجر عند **انتهاء الباقة** وانكماش نافذة تاريخه:

1. **رتابة النافذة.** تقصير النافذة (باقة Pro ← الرجوع إلى `free`) لا يزيد الخسارة
   المؤكدة ولا يأتي بطلب لم تؤكّده النافذة الأطول. تاجرٌ تنتهي باقته يجب أن يرى
   *أقل* لا *مختلفًا*.
2. **تكرار الاستخدامات.** مزامنة متداخلة تعيد صفوف الكوبون نفسها لا تُضاعف الريال.
3. **إلغاء طلب لا يرفع الخسارة.** إلغاء أي طلب لا يزيد مجموع الخسارة المؤكدة.
4. **تمثيل المنطقة الزمنية.** نفس اللحظات بـ`+03:00` بدل UTC لا تغيّر شيئًا — حدود
   «بعد الانتهاء» تقع عند منتصف الليل حيث ينقلب الحكم بانزياح ثلاث ساعات.

**وتكرار المعاملات خارج هذا الملف عمدًا.** `Dataset` يُزيل تكرار الاستخدامات ولا
يُزيل تكرار المعاملات (`order_is_fully_settled` يجمع كل معاملة `paid`)، فمعاملةٌ
مكرَّرة حرفيًّا تنشئ خسارة مؤكدة من لا شيء. غير قابل للوقوع في الإنتاج: القيد الفريد
`uq_payment_transactions_store_ext` يمنع صفَّين بنفس `external_id`. وقياسه على ٤٠٠٠
متجر عشوائي أعطى ١١٢ حالة، كلها من هذا الباب. إن أُزيلت تلك الحماية من القاعدة
فهذه الفجوة تنكشف فورًا.

البذور ثابتة، وعددها افتراضيًا `DEFAULT_SEEDS`، ويُرفع بـ`RASID_METAMORPHIC_SEEDS`.
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from rasid.detection import DetectionEngine
from rasid.detection.dataset import Dataset
from rasid.detection.finding import Finding
from rasid.detection.rules import DEFAULT_RULES
from rasid.domain.enums import FindingCategory, OrderState
from tests.unit.test_engine_invariants import _store

DEFAULT_SEEDS = 200
SEEDS = int(os.environ.get("RASID_METAMORPHIC_SEEDS", DEFAULT_SEEDS))
CHUNKS = 4
RIYADH = timezone(timedelta(hours=3))
ENGINE = DetectionEngine(list(DEFAULT_RULES))

Confirmed = dict[tuple[str, str], tuple[Decimal, frozenset[str]]]


def _confirmed(dataset: Dataset) -> Confirmed:
    """`(rule, subject) ⇒ (amount, order refs)` للخسارة المؤكدة وحدها."""
    out: Confirmed = {}
    findings: tuple[Finding, ...] = ENGINE.run(dataset).findings
    for finding in findings:
        if finding.category != FindingCategory.actual_loss:
            continue
        refs = frozenset(
            row.ref_external_id or "" for row in finding.evidence if row.amount is not None
        )
        out[(finding.rule_code, finding.subject)] = (finding.amount.amount, refs)
    return out


def _total(confirmed: Confirmed) -> Decimal:
    return sum((amount for amount, _ in confirmed.values()), Decimal(0))


def _evidence_times(dataset: Dataset) -> list[datetime]:
    """أزمنة كل دليل **مالي** خلف خسارة مؤكدة (أدلة الموقع بلا مبلغ لا تُحسب)."""
    return [
        row.occurred_at
        for finding in ENGINE.run(dataset).findings
        if finding.category == FindingCategory.actual_loss
        for row in finding.evidence
        if row.amount is not None and row.occurred_at is not None
    ]


def _seeds(chunk: int) -> range:
    size = max(1, SEEDS // CHUNKS)
    return range(chunk * size, (chunk + 1) * size)


def _to_riyadh(value: datetime | None) -> datetime | None:
    return value.astimezone(RIYADH) if value is not None and value.tzinfo else value


def _riyadh(dataset: Dataset) -> Dataset:
    return replace(
        dataset,
        as_of=_to_riyadh(dataset.as_of) or dataset.as_of,
        window_from=_to_riyadh(dataset.window_from),
        window_to=_to_riyadh(dataset.window_to),
        orders=tuple(
            replace(o, placed_at=_to_riyadh(o.placed_at) or o.placed_at) for o in dataset.orders
        ),
        coupons=tuple(
            replace(c, starts_at=_to_riyadh(c.starts_at), expires_at=_to_riyadh(c.expires_at))
            for c in dataset.coupons
        ),
        redemptions=tuple(
            replace(r, redeemed_at=_to_riyadh(r.redeemed_at) or r.redeemed_at)
            for r in dataset.redemptions
        ),
        transactions=tuple(
            replace(t, occurred_at=_to_riyadh(t.occurred_at) or t.occurred_at)
            for t in dataset.transactions
        ),
    )


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_a_shorter_window_never_adds_confirmed_loss(chunk: int) -> None:
    for seed in _seeds(chunk):
        base = _store(seed)
        full = _confirmed(base)
        for days in (7, 30):
            start = base.as_of - timedelta(days=days)
            windowed = replace(base, window_from=start)
            # **الاتجاه الثاني ضروري:** «القصيرة ≤ الطويلة» تتحقق بالتساوي، فنافذةٌ
            # تُهمَل بدايتها كلّيًّا (قصيرة = طويلة) كانت تمرّ. الدليل المالي خارج
            # النافذة هو الذي يفضح ذلك مباشرةً.
            outside = [t for t in _evidence_times(windowed) if t < start]
            assert not outside, f"seed {seed}, {days}d: evidence before window start: {outside[:2]}"
            short = _confirmed(windowed)
            assert _total(short) <= _total(full), f"seed {seed}, {days}d: window added loss"
            for key, (_, refs) in short.items():
                assert refs <= full.get(key, (Decimal(0), frozenset()))[1], (
                    f"seed {seed}, {days}d: {key} confirms orders the full window does not"
                )


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_duplicated_redemptions_do_not_change_confirmed_loss(chunk: int) -> None:
    for seed in _seeds(chunk):
        base = _store(seed)
        doubled = replace(base, redemptions=base.redemptions + base.redemptions)
        assert _confirmed(doubled) == _confirmed(base), f"seed {seed}"


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_cancelling_an_order_never_increases_confirmed_loss(chunk: int) -> None:
    for seed in _seeds(chunk):
        base = _store(seed)
        before = _total(_confirmed(base))
        for order in base.orders[:6]:
            if order.order_state in (OrderState.cancelled, OrderState.refunded):
                continue
            flipped = replace(
                base,
                orders=tuple(
                    replace(o, order_state=OrderState.cancelled)
                    if o.external_id == order.external_id
                    else o
                    for o in base.orders
                ),
                redemption_order_states={
                    **base.redemption_order_states,
                    order.external_id: (OrderState.cancelled, order.payment_state),
                },
            )
            assert _total(_confirmed(flipped)) <= before, (
                f"seed {seed}: cancelling {order.external_id} increased confirmed loss"
            )


@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_timezone_representation_does_not_change_confirmed_loss(chunk: int) -> None:
    for seed in _seeds(chunk):
        base = _store(seed)
        assert _confirmed(_riyadh(base)) == _confirmed(base), f"seed {seed}"
