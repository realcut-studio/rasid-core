"""صيغ تصدير البوابات الحقيقية (`docs/plans/restaurant-statement-formats.md`).

الأعمدة والترتيب كما في التصدير الفعلي؛ الأرقام مصطنعة. كل ملف هنا يكسر
افتراضًا كان في الاستيراد: صف العناوين أول صف، والورقة الأولى، وصيغة تاريخ ISO،
والصافي لكل طلب.
"""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from openpyxl import Workbook

from rasid.detection.restaurants import (
    ChannelContract,
    ChannelDataset,
    LineField,
    channel_profitability,
)
from rasid.detection.restaurants.rules import (
    CommissionAboveContractRule,
    CompletedNotPaidRule,
    PayoutMismatchRule,
)
from rasid.services.statements import (
    normalize_rows,
    parse_statement,
    suggest_mapping,
    validate_mapping,
)
from rasid.services.statements.mapping import ColumnRef, commission_vat_basis
from rasid.services.statements.parsing import StatementFileError

AS_OF = datetime(2026, 10, 1, tzinfo=UTC)

JAHEZ_REPORT = (
    "Restaurant,Date,Orders Amount,Jahez Commision,Restaurant Amount,Payment Fees,"
    "Payment Fees Vat,Offer Amount,Delivery Offer,Delivery Coupon\n"
    "Test - تجربة,01/08/2026 12:00:00 AM - 31/08/2026 11:59:59 PM,150.00,27.00000,"
    "105.85,2.750,0.400,0.0,14.00,0.0\n"
    "\n"
    "#,Branch Name,Order #,Date,Order Amount,Jahez Commision,Delivery Charge,"
    "Restaurant Amount,Payment Fees,Payment Fees Vat,Offer Amount,Delivery Offer,"
    "Offer Type,Delivery Coupon\n"
    "1,Branch A,10001,31/08/2026 11:59:17 PM,100.00,18.00,0,70.28,1.500,0.220,0.0,10.0,-,0.0\n"
    "2,Branch B,10002,31/08/2026 11:49:12 PM,50.00,9.00,0,35.57,1.250,0.180,0.0,4.0,-,0.0\n"
    # عمولة 18% شاملة ضريبتها (20.70)، وتوصيل يُضاف للمطعم، وكوبون توصيل يُطرح.
    "3,Branch A,10003,30/08/2026 08:10:00 PM,100.00,20.70,10.00,82.58,1.500,0.220,0.0,0.0,-,5.0\n"
).encode()

KEETA_HEADERS = [
    "Brand Name",
    "Store name",
    "Store ID",
    "Transaction date",
    "Order Number",
    "Status",
    "Transaction type",
    "Original item price (VAT included)",
    "Subtotal of commission fee (VAT included)",
    "Bank fee (VAT included)",
    "Product campaign expenses by merchant (VAT included)",
    "Merchant ad spend (including VAT)",
    "Payable to merchant",
]


def _workbook(sheets: list[tuple[str, list[list[object]]]]) -> bytes:
    book = Workbook()
    default = book.active
    assert default is not None
    book.remove(default)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _keeta() -> bytes:
    return _workbook(
        [
            ("Billing data summary", [["Bill period", "Aug 2026"], ["Total", 115.85]]),
            (
                "Order Summary",
                [
                    ["Keeta order summary report"],
                    [],
                    KEETA_HEADERS,
                    [
                        "Brand",
                        "Branch A",
                        1001,
                        "1 Aug 2026",
                        "K10001",
                        "Completed",
                        "Delivery Order",
                        115,
                        -17.25,
                        -2.875,
                        -5.75,
                        0,
                        89.125,
                    ],
                    [
                        "Brand",
                        "Branch A",
                        1001,
                        "2 Aug 2026",
                        "K10002",
                        "Completed",
                        "Delivery Order",
                        57.5,
                        -8.625,
                        -1.4375,
                        0,
                        -2.3,
                        45.1375,
                    ],
                ],
            ),
        ]
    )


def _hungerstation() -> bytes:
    return _workbook(
        [
            ("Free Delivery", [["Order ID", "Free Delivery Amount"], [1, 5]]),
            (
                "Commissionable GMV",
                [
                    [
                        "Order ID",
                        "Status",
                        "Branch Name",
                        "HS Branch ID",
                        "Payment Type",
                        "Commissionable GMV (VAT Excluded)",
                        "Commission",
                        "CC Amount",
                        "Operation Day",
                    ],
                    [
                        1,
                        "Successful",
                        "Branch A",
                        100,
                        "Online payment",
                        100,
                        15,
                        120,
                        "2026-08-01",
                    ],
                    [2, "Successful", "Branch A", 100, "Cash", 60, 9, 0, "2026-08-02"],
                ],
            ),
        ]
    )


def _import(content: bytes) -> tuple[dict[str, ColumnRef], ChannelDataset]:
    parsed = parse_statement(content)
    mapping = suggest_mapping(parsed.headers)
    assert validate_mapping(mapping, parsed.headers) == [], mapping
    result = normalize_rows(parsed.rows, mapping)
    assert result.rejected_total == 0, result.rejected
    dataset = ChannelDataset(
        channel_ref="ch",
        lines=tuple(row.line for row in result.rows),
        mapped_fields=frozenset(LineField(f) for f in mapping),
        as_of=AS_OF,
    )
    return mapping, dataset


def test_jahez_financial_report_skips_the_summary_row() -> None:
    mapping, dataset = _import(JAHEZ_REPORT)
    assert mapping["external_order_id"] == "Order #"
    assert mapping["gross_amount"] == "Order Amount"
    assert mapping["commission_amount"] == "Jahez Commision"
    assert mapping["net_payout"] == "Restaurant Amount"
    # جاهز يفرّق الرسوم وضريبتها، والعرض وخصم التوصيل، على أعمدة؛ تُجمع.
    assert mapping["other_fees"] == ["Payment Fees", "Payment Fees Vat"]
    assert mapping["discount_restaurant_funded"] == [
        "Offer Amount",
        "Delivery Offer",
        "Delivery Coupon",
    ]
    # يُضاف إلى صافي المطعم: صيغة الصافي في كشف جاهز.
    assert mapping["merchant_credits"] == "Delivery Charge"
    assert [line.external_order_id for line in dataset.lines] == ["10001", "10002", "10003"]
    # الصافي = المبيعات − كل الخصومات المذكورة، فلا فرق وهمي.
    assert PayoutMismatchRule().evaluate(dataset).findings == ()
    first = dataset.lines[0]
    assert first.ordered_at == datetime(2026, 8, 31, 20, 59, 17, tzinfo=UTC)


def test_keeta_order_summary_is_found_below_a_title_on_the_second_sheet() -> None:
    mapping, dataset = _import(_keeta())
    assert mapping["external_order_id"] == "Order Number"
    assert mapping["net_payout"] == "Payable to merchant"
    assert mapping["commission_amount"] == "Subtotal of commission fee (VAT included)"
    commissions = [line.commission_amount for line in dataset.lines]
    # كيتا تكتب الخصومات بالسالب؛ تُقرأ مقتطعًا موجبًا.
    assert [c.amount if c else None for c in commissions] == [Decimal("17.25"), Decimal("8.625")]


def test_hungerstation_orders_file_without_net_estimates_the_cost() -> None:
    mapping, dataset = _import(_hungerstation())
    assert mapping["gross_amount"] == "Commissionable GMV (VAT Excluded)"
    assert mapping["commission_amount"] == "Commission"
    assert "net_payout" not in mapping
    report = channel_profitability(dataset)
    assert report.net_is_estimate is True
    assert f"{report.gross_sales.amount:.2f}" == "160.00"
    assert f"{report.total_cost.amount:.2f}" == "24.00"
    assert report.orders_unpaid == 0
    # بلا صافٍ لا يُحكم بأن طلبًا لم يُصرف.
    outcome = CompletedNotPaidRule().evaluate(dataset)
    assert outcome.findings == ()
    assert outcome.skipped


def test_a_single_value_field_refuses_several_columns() -> None:
    errors = validate_mapping(
        {
            "external_order_id": ["Order #", "#"],
            "ordered_at": "Date",
            "gross_amount": "Order Amount",
            "other_fees": ["Payment Fees", "Payment Fees"],
        },
        ["#", "Order #", "Date", "Order Amount", "Payment Fees"],
    )
    assert "statements.mapping.single_column:external_order_id" in errors
    assert "statements.mapping.column_reused" in errors


KEETA_FULL_HEADERS = [
    "Brand Name",
    "Store name",
    "Store ID",
    "shop code",
    "Transaction date",
    "Order Number",
    "Status",
    "Transaction type",
    "Original item price (VAT included)",
    "Total Top-up to Minimum (VAT included)",
    "Total Compensation to Merchant (VAT included)",
    "Delivery fee for merchant delivery order (including VAT)",
    "Adjustment increases (not included in invoices)",
    "Subtotal of commission fee (VAT included)",
    "Bank fee (VAT included)",
    "Delivery subsidies (Keeta delivery) covered by merchant",
    "Photography Service Fee(VAT included)",
    "Adjustment (including invoice)",
    "Product campaign expenses by merchant (VAT included)",
    "Delivery promotion subsidy (merchant delivery, including VAT) covered by merchant",
    "Total Platform Deductions from Merchant (Merchant's Liability, VAT included)",
    "VAT withholding",
    "POS Machine Fee(VAT included)",
    "Merchant ad spend (including VAT)",
    "Adjustment decreases (not included in invoices)",
    "Payable to merchant",
]


def test_keeta_compensation_to_the_merchant_is_added_not_deducted() -> None:
    """تدقيق Codex (C01): 100 + تعويض للمطعم 5 − خصومات 41 = صافٍ 64، بلا فرق."""
    row: list[object] = [
        "Brand", "Branch A", 1001, "", "1 Aug 2026", "K1", "Completed", "Delivery Order",
        100, 0, 5, 0, 0, -20, -2, -1, -3, 0, -4, -5, -41, -1, -2, -3, 0, 64,
    ]  # fmt: skip
    content = _workbook(
        [
            ("Invoice Details", [["Invoice", "Aug 2026"]]),
            ("Order Summary", [["Order summary"], [], KEETA_FULL_HEADERS, row]),
        ]
    )
    mapping, dataset = _import(content)
    assert "compensation_amount" not in mapping
    assert "Total Compensation to Merchant (VAT included)" in mapping["merchant_credits"]
    # عمود المجموع تلخيص لا يُجمع مرة ثانية.
    flat = [c for ref in mapping.values() for c in ([ref] if isinstance(ref, str) else ref)]
    assert KEETA_FULL_HEADERS[20] not in flat
    complete = replace(dataset, commission_includes_vat=True, deductions_declared_complete=True)
    assert PayoutMismatchRule().evaluate(complete).findings == ()
    report = channel_profitability(complete)
    assert f"{report.total_cost.amount:.2f}" == "36.00"
    assert report.merchant_credits is not None


def test_other_sheets_with_data_are_reported_as_unread() -> None:
    parsed = parse_statement(_hungerstation())
    assert parsed.unread_sheets == ("Free Delivery",)


def test_real_hungerstation_discount_and_flash_deal_columns_are_suggested() -> None:
    mapping = suggest_mapping(
        [
            "Order ID",
            "Restaurant Food discount",
            "Restaurant delivery Discount",
            "HS Food Discount",
            "Flash Deals Fee Excluding Vat",
        ]
    )
    assert mapping["discount_restaurant_funded"] == [
        "Restaurant Food discount",
        "Restaurant delivery Discount",
    ]
    assert mapping["discount_platform_funded"] == "HS Food Discount"
    assert mapping["ads_fee"] == "Flash Deals Fee Excluding Vat"


def test_a_blank_first_sheet_never_wins() -> None:
    parsed = parse_statement(
        _workbook([("Sheet1", []), ("Data", [["Reference", "Amount"], ["A1", 5]])])
    )
    assert parsed.headers == ("Reference", "Amount")


def test_summary_sheets_are_not_called_unread() -> None:
    parsed = parse_statement(
        _workbook(
            [
                ("Invoice Details", [["Invoice", "Aug 2026"]]),
                ("Order Summary", [["Order ID", "Order Amount"], ["A1", 5]]),
            ]
        )
    )
    assert parsed.unread_sheets == ()


def test_a_late_uncalculated_formula_is_refused() -> None:
    rows: list[list[object]] = [["Order ID", "Date", "Gross", "Commission", "Net"]]
    rows += [[f"A{n}", "2026-08-01", 100, 20, 80] for n in range(40)]
    rows[33][3] = "=20"
    with pytest.raises(StatementFileError) as caught:
        parse_statement(_workbook([("Orders", rows)]))
    assert caught.value.key == "statements.error.formulas_not_calculated"


def test_commas_inside_a_quoted_note_do_not_pick_the_delimiter() -> None:
    content = (
        b"Order ID;Order Date;Gross Amount;Net Payout;Notes\n"
        b'1;2026-08-15;100;80;"a,b,c,d,e,f,g,h,i,j"\n'
        b'2;2026-08-16;50;40;"k,l"\n'
    )
    parsed = parse_statement(content)
    assert parsed.headers == ("Order ID", "Order Date", "Gross Amount", "Net Payout", "Notes")
    assert parsed.rows[0]["Notes"] == "a,b,c,d,e,f,g,h,i,j"


def test_jahez_commission_is_read_with_its_vat() -> None:
    """أدلة «تدقيق» و«بلّورة»: عمود عمولة جاهز شامل الضريبة رغم أن اسمه لا يقول."""
    mapping, dataset = _import(JAHEZ_REPORT)
    assert commission_vat_basis(mapping) is True
    contract = ChannelContract(
        commission_rate=Decimal("0.18"), payout_cycle_days=7, valid_from=date(2026, 1, 1)
    )
    read = replace(dataset, contracts=(contract,), commission_includes_vat=True)
    assert CommissionAboveContractRule().evaluate(read).findings == ()


def test_keeta_columns_without_the_vat_suffix_still_map_right() -> None:
    """أسماء أعمدة كيتا كما يكتبها دليل «تدقيق»، بلا «(VAT included)»."""
    mapping = suggest_mapping(
        [
            "Order Number",
            "Transaction date",
            "Status",
            "Original item price",
            "Subtotal of commission fee",
            "Bank fee",
            "Delivery subsidies (Keeta delivery) covered by merchant",
            "Merchant ad spend",
            "Product campaign expenses by merchant",
            "POS Machine Fee",
            "Invoice amount",
            "Payable to merchant",
        ]
    )
    assert mapping["gross_amount"] == "Original item price"
    assert mapping["commission_amount"] == "Subtotal of commission fee"
    assert mapping["other_fees"] == ["Bank fee", "POS Machine Fee"]
    assert mapping["net_payout"] == "Payable to merchant"
    # مجموع الفاتورة تلخيص لبنود مربوطة: جمعه معها يضاعف الكلفة.
    flat = [c for ref in mapping.values() for c in ([ref] if isinstance(ref, str) else ref)]
    assert "Invoice amount" not in flat
    assert commission_vat_basis(mapping) is True


def test_a_fee_column_is_never_taken_as_the_sales() -> None:
    mapping = suggest_mapping(["Order ID", "Date", "Subtotal of commission fee", "Order Total"])
    assert mapping["gross_amount"] == "Order Total"


def test_a_jahez_gap_says_why_it_is_only_an_estimate() -> None:
    """رحلة 2026-11-07: إقرار المطعم محفوظ، والتقدير سببه غياب عمود الحالة."""
    content = JAHEZ_REPORT.replace(b",70.28,", b",61.28,")
    _, dataset = _import(content)
    read = replace(dataset, commission_includes_vat=True, deductions_declared_complete=True)
    (finding,) = PayoutMismatchRule().evaluate(read).findings
    assert finding.category == "estimated_loss"
    assert finding.params["estimate_reason"] == "no_status"
