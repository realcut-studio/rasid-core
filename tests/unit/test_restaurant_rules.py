"""قواعد المطاعم على الكشوف الوهمية الثلاثة، ثم حالات الحدود لكل قاعدة.

المحمِّل هنا نسخة اختبار مبسطة من ربط الأعمدة (المهمة X5 تبني الحقيقي): يكفي
ليحوّل الأشكال الثلاثة إلى `ChannelDataset` ويثبت أن القواعد تجد ما زُرع في
`expected.json` بالمبلغ نفسه، ولا تجد غيره.
"""

from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from rasid.core.money import Money
from rasid.detection.restaurants import (
    ChannelContract,
    ChannelDataset,
    ChannelLine,
    LineField,
    LineStatus,
    channel_profitability,
    evaluate_channel,
)
from rasid.detection.restaurants.profitability import (
    cost_breakdown,
    price_markup,
    unexplained_cost,
)
from rasid.detection.restaurants.rules import (
    REASON_FIELDS_MISSING,
    REASON_NO_CONTRACT,
    CommissionAboveContractRule,
    DuplicateDeductionRule,
    PayoutMismatchRule,
    UnexplainedCompensationRule,
)
from rasid.domain.enums import FindingCategory

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "statements"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
RIYADH = timezone(timedelta(hours=3))
ARABIC = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
F = LineField

SHAPES: dict[str, dict[str, object]] = {
    "hungerstation_2026-09.csv": {
        "delimiter": ",",
        "date": lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=RIYADH),
        "paid": lambda s: datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=RIYADH),
        "status": {"COMPLETED": LineStatus.completed, "CANCELLED": LineStatus.cancelled},
        "map": {
            F.external_order_id: "Order ID",
            F.ordered_at: "Order Date",
            F.status: "Order Status",
            F.gross_amount: "Gross Sales (SAR)",
            F.discount_restaurant_funded: "Restaurant Funded Discount",
            F.discount_platform_funded: "Platform Funded Discount",
            F.commission_amount: "Commission",
            F.vat_amount: "VAT on Commission",
            F.compensation_amount: "Customer Compensation",
            F.compensation_reason: "Compensation Reason",
            F.ads_fee: "Advertising Fee",
            F.other_fees: "Other Adjustments",
            F.net_payout: "Net Payout",
            F.paid_out_at: "Payout Date",
        },
        "includes_vat": False,
    },
    "jahez_2026-09.csv": {
        "delimiter": ";",
        "date": lambda s: datetime.strptime(s, "%d/%m/%Y %H:%M").replace(tzinfo=RIYADH),
        "paid": lambda s: datetime.strptime(s, "%d/%m/%Y").replace(tzinfo=RIYADH),
        "status": {"مكتمل": LineStatus.completed, "ملغي": LineStatus.cancelled},
        "map": {
            F.external_order_id: "رقم الطلب",
            F.ordered_at: "تاريخ الطلب",
            F.status: "الحالة",
            F.gross_amount: "قيمة الطلب",
            F.discount_restaurant_funded: "خصم على المطعم",
            F.discount_platform_funded: "خصم على جاهز",
            F.commission_amount: "العمولة شاملة الضريبة",
            F.compensation_amount: "تعويض العميل",
            F.compensation_reason: "سبب التعويض",
            F.ads_fee: "رسوم إعلانية",
            F.net_payout: "صافي المستحق",
            F.paid_out_at: "تاريخ التحويل",
        },
        "includes_vat": True,
    },
    "keeta_2026-09.csv": {
        "delimiter": ",",
        "date": lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
        "paid": lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
        "status": {"CONCLUDED": LineStatus.completed, "CANCELLED": LineStatus.cancelled},
        "map": {
            F.external_order_id: "orderId",
            F.ordered_at: "createdAt",
            F.status: "orderStatus",
            F.gross_amount: "total.itemsPrice",
            F.discount_restaurant_funded: "sponsorshipValues.MERCHANT",
            F.discount_platform_funded: "sponsorshipValues.MARKETPLACE",
            F.commission_amount: "fees.commission",
            F.vat_amount: "fees.commissionTax",
            F.compensation_amount: "refunds.amount",
            F.compensation_reason: "refunds.reason",
            F.ads_fee: "fees.marketing",
            F.other_fees: "fees.other",
            F.net_payout: "settlement.netAmount",
            F.paid_out_at: "settlement.settledAt",
        },
        "includes_vat": False,
    },
}

MONEY_FIELDS = {
    F.gross_amount,
    F.discount_restaurant_funded,
    F.discount_platform_funded,
    F.commission_amount,
    F.delivery_fee,
    F.compensation_amount,
    F.ads_fee,
    F.other_fees,
    F.vat_amount,
    F.net_payout,
}


def _money(raw: str) -> Money | None:
    raw = raw.translate(ARABIC).strip()
    return Money.parse(raw) if raw else None


def load(name: str, **overrides: object) -> ChannelDataset:
    shape = SHAPES[name]
    expected = EXPECTED[name]
    mapping: dict[LineField, str] = shape["map"]  # type: ignore[assignment]
    lines: list[ChannelLine] = []
    with (FIXTURES / name).open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh, delimiter=shape["delimiter"]):  # type: ignore[arg-type]
            values: dict[str, object] = {}
            for field, column in mapping.items():
                raw = row[column]
                if field in MONEY_FIELDS:
                    values[field] = _money(raw)
                elif field is F.ordered_at:
                    values[field] = shape["date"](raw)  # type: ignore[operator]
                elif field is F.paid_out_at:
                    values[field] = shape["paid"](raw) if raw else None  # type: ignore[operator]
                elif field is F.status:
                    values[field] = shape["status"].get(raw, LineStatus.unknown)  # type: ignore[union-attr]
                else:
                    values[field] = raw
            lines.append(ChannelLine(**values))  # type: ignore[arg-type]
    contract = expected["contract"]
    dataset = ChannelDataset(
        channel_ref=name,
        lines=lines,
        mapped_fields=frozenset(mapping),
        as_of=datetime.fromisoformat(expected["as_of"]),
        contracts=(
            ChannelContract(
                commission_rate=Decimal(contract["commission_rate"]),
                payout_cycle_days=contract["payout_cycle_days"],
                valid_from=date(2026, 1, 1),
            ),
        ),
        commission_includes_vat=bool(shape["includes_vat"]),
        deductions_declared_complete=True,
    )
    return replace(dataset, **overrides) if overrides else dataset


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_rules_find_exactly_what_was_planted(name: str) -> None:
    outcome = evaluate_channel(load(name))
    expected = EXPECTED[name]["findings"]
    found = {f.rule_code: f for f in outcome.findings}
    assert set(found) == set(expected)
    for code, want in expected.items():
        finding = found[code]
        assert finding.category == want["category"], code
        assert sorted({e.ref_external_id for e in finding.evidence}) == want["orders"], code
        if "amount" in want:
            assert f"{finding.amount.amount:.2f}" == want["amount"], code
        if "amount_high" in want:
            assert f"{finding.amount_high.amount:.2f}" == want["amount_high"], code  # type: ignore[union-attr]
            assert f"{finding.amount_low.amount:.2f}" == want["amount_low"], code  # type: ignore[union-attr]
    assert outcome.skips == ()


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_profitability_matches_the_hand_totals(name: str) -> None:
    report = channel_profitability(load(name))
    want = EXPECTED[name]["profitability"]
    assert f"{report.gross_sales.amount:.2f}" == want["gross_sales"]
    assert f"{report.net_received.amount:.2f}" == want["net_received"]
    assert report.orders_completed == EXPECTED[name]["orders_completed"]
    assert report.orders_unpaid == 1
    assert report.cost_ratio is not None and Decimal("0.2") < report.cost_ratio < Decimal("0.5")


def test_unmapped_column_is_not_available_not_zero() -> None:
    dataset = load("jahez_2026-09.csv")
    report = channel_profitability(dataset)
    assert report.vat_on_commission is None  # جاهز يدمجها في العمولة
    assert report.delivery_fees is None


def test_missing_commission_column_skips_with_reason() -> None:
    dataset = load("hungerstation_2026-09.csv")
    dataset = replace(dataset, mapped_fields=dataset.mapped_fields - {F.commission_amount})
    outcome = CommissionAboveContractRule().evaluate(dataset)
    assert outcome.findings == ()
    assert outcome.skips[0].reason_key == REASON_FIELDS_MISSING
    assert outcome.skips[0].details == {"fields": "commission_amount"}


def test_no_contract_means_no_commission_verdict() -> None:
    outcome = CommissionAboveContractRule().evaluate(
        load("hungerstation_2026-09.csv", contracts=())
    )
    assert outcome.findings == ()
    assert outcome.skips[0].reason_key == REASON_NO_CONTRACT


def test_contract_outside_the_period_is_announced_not_assumed() -> None:
    late = ChannelContract(
        commission_rate=Decimal("0.18"), payout_cycle_days=7, valid_from=date(2026, 10, 1)
    )
    outcome = CommissionAboveContractRule().evaluate(
        load("hungerstation_2026-09.csv", contracts=(late,))
    )
    assert outcome.findings == ()
    # 28 طلبًا في سبتمبر بلا عقد ساري؛ الطلب غير المصروف من أكتوبر يغطيه العقد.
    assert outcome.skips and outcome.skips[0].details["orders"] == "28"


def test_payout_gap_is_an_estimate_until_deductions_are_declared_complete() -> None:
    outcome = PayoutMismatchRule().evaluate(
        load("hungerstation_2026-09.csv", deductions_declared_complete=False)
    )
    (finding,) = outcome.findings
    assert finding.category == FindingCategory.estimated_loss
    assert finding.amount_low == Money.zero()
    assert f"{finding.amount_high.amount:.2f}" == "9.50"  # type: ignore[union-attr]


def test_without_a_reason_column_every_compensation_is_unexplained() -> None:
    dataset = load("hungerstation_2026-09.csv")
    dataset = replace(dataset, mapped_fields=dataset.mapped_fields - {F.compensation_reason})
    (finding,) = UnexplainedCompensationRule().evaluate(dataset).findings
    assert f"{finding.amount_high.amount:.2f}" == "37.00"  # type: ignore[union-attr]
    assert finding.params["reason_column_mapped"] == "false"


def test_rounding_noise_in_vat_inclusive_commission_is_not_a_finding() -> None:
    outcome = CommissionAboveContractRule().evaluate(load("jahez_2026-09.csv"))
    (finding,) = outcome.findings
    assert finding.affected_orders_count == 1


def test_same_input_same_output() -> None:
    first = evaluate_channel(load("keeta_2026-09.csv"))
    second = evaluate_channel(load("keeta_2026-09.csv"))
    assert first == second
    assert [f.fingerprint for f in first.findings] == [f.fingerprint for f in second.findings]


def test_vat_inclusive_evidence_compares_like_with_like() -> None:
    """جاهز يكتب العمولة شاملة الضريبة، فالمتوقع في الأدلة شامل أيضًا."""
    (finding,) = CommissionAboveContractRule().evaluate(load("jahez_2026-09.csv")).findings
    (row,) = finding.evidence
    expected = Decimal(row.data["expected_commission"])
    charged = Decimal(row.data["charged_commission"])
    assert row.amount is not None
    gap_with_vat = row.amount.amount * Decimal("1.15")
    assert abs((charged - expected) - gap_with_vat) <= Decimal("0.02")


def test_contract_day_is_the_riyadh_day_not_the_utc_day() -> None:
    """طلب 01:30 فجرًا بتوقيت الرياض في أول يوم عقد يغطيه العقد، لا عقد الأمس."""
    contract = ChannelContract(
        commission_rate=Decimal("0.18"), payout_cycle_days=14, valid_from=date(2026, 10, 1)
    )
    after_midnight = datetime(2026, 9, 30, 22, 30, tzinfo=UTC)  # 01:30 الرياض، 1 أكتوبر
    before_midnight = datetime(2026, 9, 30, 20, 30, tzinfo=UTC)  # 23:30 الرياض، 30 سبتمبر
    assert contract.covers(after_midnight)
    assert not contract.covers(before_midnight)


def _pair(extra_net: str | None) -> ChannelDataset:
    moment = datetime(2026, 9, 3, 12, 0, tzinfo=UTC)
    sale = ChannelLine(
        external_order_id="R1",
        ordered_at=moment,
        status=LineStatus.completed,
        gross_amount=Money(Decimal("100.00")),
        net_payout=Money(Decimal("82.00")),
        commission_amount=Money(Decimal("18.00")),
    )
    extra = ChannelLine(
        external_order_id="R1",
        ordered_at=moment,
        status=LineStatus.cancelled,
        gross_amount=Money(Decimal("0.00")),
        net_payout=None if extra_net is None else Money(Decimal(extra_net)),
        commission_amount=Money(Decimal("18.00")),
    )
    return ChannelDataset(
        channel_ref="ch",
        lines=(sale, extra),
        mapped_fields=frozenset({F.commission_amount, F.net_payout}),
        as_of=moment,
    )


def test_a_reversal_that_returns_the_commission_is_not_a_duplicate_deduction() -> None:
    rule = DuplicateDeductionRule()
    assert rule.evaluate(_pair("18.00")).findings == ()
    assert rule.evaluate(_pair(None)).findings == ()
    (finding,) = rule.evaluate(_pair("-18.00")).findings
    assert finding.category is FindingCategory.actual_loss


def _line(order: str, gross: str, net: str | None, **amounts: str) -> ChannelLine:
    status = LineStatus.cancelled if amounts.pop("cancelled", "") else LineStatus.completed
    return ChannelLine(
        external_order_id=order,
        ordered_at=datetime(2026, 9, 3, 12, 0, tzinfo=UTC),
        status=status,
        gross_amount=Money(Decimal(gross)),
        net_payout=None if net is None else Money(Decimal(net)),
        **{name: Money(Decimal(value)) for name, value in amounts.items()},  # type: ignore[arg-type]
    )


def _set(
    lines: tuple[ChannelLine, ...], fields: set[LineField], **options: object
) -> ChannelDataset:
    return ChannelDataset(
        channel_ref="ch",
        lines=lines,
        mapped_fields=frozenset(fields),
        as_of=datetime(2026, 10, 1, tzinfo=UTC),
        **options,  # type: ignore[arg-type]
    )


def test_without_a_status_column_a_payout_gap_is_never_confirmed() -> None:
    """تدقيق مستقل (C02): 100 مبيعات و0 صافٍ بلا حالة قد يكون طلبًا ملغى."""
    data = _set(
        (_line("A", "100", "0", commission_amount="0"),),
        {F.external_order_id, F.ordered_at, F.gross_amount, F.net_payout, F.commission_amount},
        deductions_declared_complete=True,
    )
    (finding,) = PayoutMismatchRule().evaluate(data).findings
    assert finding.category is FindingCategory.estimated_loss


def test_a_vat_column_beside_a_vat_inclusive_commission_is_not_confirmed() -> None:
    """تدقيق مستقل (C03): 100 − 23 شاملة − 2 رسم − 0.30 ضريبته = 74.70 صحيح."""
    data = _set(
        (_line("A", "100", "74.70", commission_amount="23", other_fees="2", vat_amount="0.30"),),
        {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
         F.commission_amount, F.other_fees, F.vat_amount},
        deductions_declared_complete=True,
        commission_includes_vat=True,
    )  # fmt: skip
    # ولا تقدير أيضًا: الصف متوازن، و0.30 الفرق كان ضريبة الرسم (تحقق مستقل).
    assert PayoutMismatchRule().evaluate(data).findings == ()


def test_a_refunded_commission_is_not_a_confirmed_overcharge() -> None:
    """تدقيق مستقل (C04): عقد 20%، عمولة 30 ثم سطر ردٍّ يعيد 30 للمطعم."""
    contract = ChannelContract(
        commission_rate=Decimal("0.20"), payout_cycle_days=14, valid_from=date(2026, 1, 1)
    )
    data = _set(
        (
            _line("A", "100", "70", commission_amount="30"),
            _line("A", "0", "30", commission_amount="30", cancelled="1"),
        ),
        {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
         F.commission_amount},
        contracts=(contract,),
    )  # fmt: skip
    assert CommissionAboveContractRule().evaluate(data).findings == ()
    # والطلب نفسه بلا ردّ يبقى تجاوزًا مؤكدًا (الحالة الموجبة).
    alone = replace(data, lines=data.lines[:1])
    (finding,) = CommissionAboveContractRule().evaluate(alone).findings
    assert finding.category is FindingCategory.actual_loss


def test_a_partial_refund_leaves_the_rest_of_the_overcharge() -> None:
    """تحقق مستقل (R01): ردّ 1 من زيادة 10 يُبقي 9، لا يُسقط الطلب كله."""
    contract = ChannelContract(
        commission_rate=Decimal("0.20"), payout_cycle_days=14, valid_from=date(2026, 1, 1)
    )
    fields = {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
              F.commission_amount, F.merchant_credits}  # fmt: skip
    sale = _line("A", "100", "70", commission_amount="30")
    for other in (
        _line("A", "0", "1", commission_amount="1", cancelled="1"),
        _line("A", "0", "0", merchant_credits="1", cancelled="1"),
    ):
        data = _set((sale, other), fields, contracts=(contract,))
        (finding,) = CommissionAboveContractRule().evaluate(data).findings
        assert f"{finding.amount.amount:.2f}" == "9.00"
        (row,) = finding.evidence
        claim = Decimal(row.data["claim_charged"]) - Decimal(row.data["claim_expected"])
        assert claim == finding.amount.amount


def test_an_upload_without_net_does_not_re_estimate_a_known_net() -> None:
    """تدقيق مستقل (H03): صافٍ معلوم 50 + تقدير 80 = 130، لا 160."""
    known = _line("A", "100", "50", commission_amount="20")
    unknown = replace(_line("B", "100", None, commission_amount="20"), net_known=False)
    data = _set(
        (known, unknown),
        {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
         F.commission_amount},
    )  # fmt: skip
    report = channel_profitability(data)
    assert f"{report.net_received.amount:.2f}" == "130.00"
    assert f"{report.total_cost.amount:.2f}" == "70.00"
    assert report.net_is_estimate is True
    # الطلب بلا صافٍ معلوم ليس «لم يُصرف»: لا نعرف.
    assert report.orders_unpaid == 0


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_confirmed_claim_is_exactly_the_difference_of_its_columns(name: str) -> None:
    """تدقيق مستقل (H04): ملف الاعتراض يعرض عمودين ومطالبة؛ يجب أن تساوي فرقهما."""
    outcome = evaluate_channel(load(name))
    checked = 0
    for finding in outcome.findings:
        if finding.category is not FindingCategory.actual_loss:
            continue
        for row in finding.evidence:
            assert row.amount is not None
            expected = Decimal(row.data["claim_expected"])
            actual = Decimal(row.data["claim_charged"])
            assert abs(actual - expected) == row.amount.amount, (finding.rule_code, row.data)
            checked += 1
    assert checked > 0, "لا مطالبة مؤكدة فُحصت"


def test_a_small_negative_net_does_not_prove_a_full_duplicate() -> None:
    """تدقيق مستقل (M04): سطر أخذ ريالًا لا يثبت خصمًا مكررًا بعشرين."""
    data = _set(
        (
            _line("A", "100", "80", commission_amount="20"),
            _line("A", "0", "-1", commission_amount="20"),
        ),
        {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
         F.commission_amount},
    )  # fmt: skip
    assert DuplicateDeductionRule().evaluate(data).findings == ()
    taken = replace(data.lines[1], net_payout=Money(Decimal("-20")))
    full = replace(data, lines=(data.lines[0], taken))
    (finding,) = DuplicateDeductionRule().evaluate(full).findings
    assert finding.category is FindingCategory.actual_loss


def test_the_cost_splits_into_commission_marketing_promotions_and_other() -> None:
    """100 مبيعات و55 صافٍ: 45 كلفة، يفسّر الكشف 41 منها والباقي 4 بلا بند."""
    line = _line(
        "A", "100", "55", commission_amount="20", vat_amount="3", ads_fee="5",
        discount_restaurant_funded="10", delivery_fee="2", other_fees="1",
    )  # fmt: skip
    fields = {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
              F.commission_amount, F.vat_amount, F.ads_fee, F.discount_restaurant_funded,
              F.delivery_fee, F.other_fees}  # fmt: skip
    report = channel_profitability(_set((line,), fields))
    shares = {share.key: share for share in cost_breakdown(report)}
    assert list(shares) == ["commission", "marketing", "promotions", "other"]
    assert {k: f"{s.amount.amount:.2f}" for k, s in shares.items() if s.amount} == {
        "commission": "23.00",
        "marketing": "5.00",
        "promotions": "10.00",
        "other": "3.00",
    }
    assert shares["commission"].ratio == Decimal("0.23")
    gap = unexplained_cost(report)
    assert gap is not None
    assert f"{gap.amount:.2f}" == "4.00"


def test_an_unmapped_group_is_unknown_not_zero() -> None:
    line = _line("A", "100", "80", commission_amount="20")
    fields = {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
              F.commission_amount}  # fmt: skip
    report = channel_profitability(_set((line,), fields))
    shares = {share.key: share for share in cost_breakdown(report)}
    assert shares["marketing"].amount is None
    assert shares["marketing"].ratio is None
    # الكلفة 20 كلها عمولة: لا فرق بلا بند.
    assert unexplained_cost(report) is None


def test_the_price_markup_keeps_the_in_store_amount() -> None:
    """كلفة 30%: سعر 100 يحتاج 142.86، أي زيادة 42.86% لا 30%."""
    markup = price_markup(Decimal("0.30"))
    assert markup is not None
    assert f"{markup:.4f}" == "0.4286"
    price = Decimal(100) * (1 + markup)
    assert f"{price * (1 - Decimal('0.30')):.2f}" == "100.00"
    assert price_markup(Decimal(0)) == 0
    assert price_markup(Decimal(1)) is None
    assert price_markup(None) is None


def _base_fields() -> set[LineField]:
    return {F.external_order_id, F.ordered_at, F.status, F.gross_amount, F.net_payout,
            F.commission_amount}  # fmt: skip


def test_lines_without_a_sale_do_not_make_the_cost_negative() -> None:
    """فحص 2026-10-30: صافي طلب بحالة مجهولة كان يُحسب مالًا وصل بلا مبيعاته."""
    sale = _line("A", "100", "70", commission_amount="30")
    unknown = replace(_line("B", "100", "70", commission_amount="30"), status=LineStatus.unknown)
    cancelled = _line("C", "0", "40", cancelled="1")
    report = channel_profitability(_set((sale, unknown, cancelled), _base_fields()))
    assert f"{report.total_cost.amount:.2f}" == "30.00"
    assert f"{report.net_received.amount:.2f}" == "70.00"
    assert report.commission is not None
    assert f"{report.commission.amount:.2f}" == "30.00"
    assert report.orders_unknown_status == 1


def test_an_unpaid_order_stays_out_of_the_cost_its_ratio_and_its_groups() -> None:
    """فحص 2026-10-30: النسبة على المصروف والمجموعات على الكل كانتا تتناقضان."""
    paid = _line("A", "100", "70", commission_amount="30")
    unpaid = _line("B", "100", None, commission_amount="30")
    report = channel_profitability(_set((paid, unpaid), _base_fields()))
    assert report.orders_unpaid == 1
    assert report.cost_base is not None
    assert f"{report.cost_base.amount:.2f}" == "100.00"
    assert f"{report.gross_sales.amount:.2f}" == "200.00"
    commission = next(s for s in cost_breakdown(report) if s.key == "commission")
    assert commission.amount is not None
    assert f"{commission.amount.amount:.2f}" == f"{report.total_cost.amount:.2f}"
    assert commission.ratio == report.cost_ratio
    assert unexplained_cost(report) is None


def test_an_adjustment_line_does_not_mark_an_unpaid_order_as_paid() -> None:
    """سطر تعديل على طلب لم يُصرف كان يجعل مبيعاته كلها كلفة."""
    unpaid = _line("A", "100", None, commission_amount="30")
    adjustment = _line("A", "0", "-5", commission_amount="5")
    report = channel_profitability(_set((unpaid, adjustment), _base_fields()))
    assert report.orders_unpaid == 1
    assert f"{report.total_cost.amount:.2f}" == "0.00"


def test_a_refunded_commission_is_not_counted_twice() -> None:
    """فحص 2026-10-30: عمولة 30 وردّها كانتا 60 في المجموعة والكلفة صفر."""
    sale = _line("A", "100", "70", commission_amount="30")
    refund = _line("A", "0", "30", commission_amount="30", cancelled="1")
    report = channel_profitability(_set((sale, refund), _base_fields()))
    assert f"{report.total_cost.amount:.2f}" == "0.00"
    assert report.commission is not None
    assert f"{report.commission.amount:.2f}" == "0.00"
    assert price_markup(Decimal("-0.1")) is None


def test_a_duplicate_refunded_on_another_line_is_not_a_loss() -> None:
    """فحص 2026-10-30: مكرر 20 رُدّ كاملًا، أو رُدّ منه 5 فيبقى 15."""
    fields = _base_fields()
    sale = _line("A", "100", "80", commission_amount="20")
    extra = _line("A", "0", "-20", commission_amount="20")
    assert (
        DuplicateDeductionRule()
        .evaluate(_set((sale, extra, _line("A", "0", "20", cancelled="1")), fields))
        .findings
        == ()
    )
    (finding,) = (
        DuplicateDeductionRule()
        .evaluate(_set((sale, extra, _line("A", "0", "5", cancelled="1")), fields))
        .findings
    )
    assert f"{finding.amount.amount:.2f}" == "15.00"
    assert finding.evidence[0].data["claim_charged"] == "15.00"


def test_a_payout_gap_settled_on_another_line_is_not_a_loss() -> None:
    """فحص 2026-10-30: الصافي 70 من 80، وسطر تعديل للطلب نفسه أضاف 10."""
    data = _set(
        (
            _line("A", "100", "70", commission_amount="20"),
            _line("A", "0", "10"),
        ),
        _base_fields(),
        deductions_declared_complete=True,
    )
    assert PayoutMismatchRule().evaluate(data).findings == ()
    alone = replace(data, lines=data.lines[:1])
    (finding,) = PayoutMismatchRule().evaluate(alone).findings
    assert finding.category is FindingCategory.actual_loss


def test_a_refund_stated_as_net_and_credit_is_not_counted_twice() -> None:
    """فحص 2026-10-30: ردّ 5 مذكور صافيًا وإضافة معًا كان يُحسب 10."""
    contract = ChannelContract(
        commission_rate=Decimal("0.20"), payout_cycle_days=14, valid_from=date(2026, 1, 1)
    )
    fields = {*_base_fields(), F.merchant_credits}
    data = _set(
        (
            _line("A", "100", "70", commission_amount="30"),
            _line("A", "0", "5", merchant_credits="5", cancelled="1"),
        ),
        fields,
        contracts=(contract,),
    )
    (finding,) = CommissionAboveContractRule().evaluate(data).findings
    assert f"{finding.amount.amount:.2f}" == "5.00"


def test_one_refund_does_not_cancel_two_duplicates() -> None:
    """مراجعة 2026-10-31: مكرران بـ30 وردّ واحد 30 يبقي 30 لا صفرًا."""
    sale = _line("A", "100", "70", commission_amount="30")
    first = _line("A", "0", "-30", commission_amount="30")
    second = _line("A", "0", "-30", commission_amount="30")
    refund = _line("A", "0", "30", cancelled="1")
    (finding,) = (
        DuplicateDeductionRule()
        .evaluate(_set((sale, first, second, refund), _base_fields()))
        .findings
    )
    assert f"{finding.amount.amount:.2f}" == "30.00"


def test_a_monthly_fee_line_without_a_sale_stays_in_the_cost() -> None:
    """مراجعة 2026-10-31: رسم إعلان شهري بلا صافٍ كان يسقط فتصغر الكلفة 500."""
    fields = {F.external_order_id, F.ordered_at, F.status, F.gross_amount,
              F.commission_amount, F.ads_fee}  # fmt: skip
    sale = _line("A", "1000", None, commission_amount="200")
    fee = _line("ADS", "0", None, ads_fee="500")
    report = channel_profitability(_set((sale, fee), fields))
    assert f"{report.total_cost.amount:.2f}" == "700.00"
    assert report.ads_fees is not None
    assert f"{report.ads_fees.amount:.2f}" == "500.00"


def test_a_vat_column_beside_an_inclusive_commission_goes_to_other() -> None:
    """تحقق 2026-10-31: كانت مجموعة العمولة 26% والعمولة الحقيقية 23%."""
    line = _line("A", "100", "74.70", commission_amount="23", other_fees="2", vat_amount="0.30")
    fields = {*_base_fields(), F.other_fees, F.vat_amount}
    report = channel_profitability(_set((line,), fields, commission_includes_vat=True))
    shares = {share.key: share for share in cost_breakdown(report)}
    assert f"{shares['commission'].amount.amount:.2f}" == "23.00"
    assert f"{shares['other'].amount.amount:.2f}" == "2.30"
    assert unexplained_cost(report) is None


def test_a_fee_mapped_in_one_upload_is_listed_not_unexplained() -> None:
    """تحقق 2026-10-31: بند مذكور في رفع دون آخر كان يظهر «بلا بند في الكشف»."""
    data = replace(
        _set((_line("A", "100", "70", commission_amount="20", ads_fee="10"),), _base_fields()),
        listed_fields=frozenset({F.ads_fee}),
    )
    report = channel_profitability(data)
    assert f"{report.ads_fees.amount:.2f}" == "10.00"
    assert unexplained_cost(report) is None


def test_a_cancelled_clawback_is_not_a_duplicate() -> None:
    """تحقق 2026-10-31: استرداد طلب ملغى كان يُعدّ عمولة مكررة مؤكدة."""
    data = _set(
        (
            _line("A", "100", "80", commission_amount="20"),
            _line("A", "0", "-80", commission_amount="20", cancelled="1"),
        ),
        _base_fields(),
    )
    assert DuplicateDeductionRule().evaluate(data).findings == ()
