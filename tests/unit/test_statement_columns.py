from __future__ import annotations

from rasid.services.statements.columns import column_kinds


def test_real_hungerstation_columns_only_offer_what_fits() -> None:
    headers = [
        "Order ID",
        "Status",
        "Branch Name",
        "HS Branch ID",
        "Payment Type",
        "Commissionable GMV (VAT Excluded)",
        "Commission",
        "CC Amount",
        "Wallet Amount",
        "Transmitter Amount",
        "Operation Day",
    ]
    row = dict(
        zip(
            headers,
            [
                "118448608",
                "Successful",
                "AT",
                "40217",
                "Cash",
                "143.48",
                "35.87",
                "0",
                "0",
                "165",
                "2026-09-14",
            ],
            strict=True,
        )
    )
    assert column_kinds(headers, [row]) == {
        "Order ID": "id",
        "Status": "text",
        "Branch Name": "other",
        "HS Branch ID": "other",
        "Payment Type": "other",
        "Commissionable GMV (VAT Excluded)": "money",
        "Commission": "money",
        "CC Amount": "other",
        "Wallet Amount": "other",
        "Transmitter Amount": "other",
        "Operation Day": "date",
    }


def test_arabic_columns_and_arabic_digits() -> None:
    headers = ["رقم الطلب", "تاريخ الطلب", "الحالة", "صافي المستحق", "سبب التعويض", "جوال العميل"]
    row = dict(
        zip(
            headers,
            ["JZ100", "02/09/2026 13:00", "مكتمل", "٤٥٫٠٠", "صنف ناقص", "0500000000"],
            strict=True,
        )
    )
    assert column_kinds(headers, [row]) == {
        "رقم الطلب": "id",
        "تاريخ الطلب": "date",
        "الحالة": "text",
        "صافي المستحق": "money",
        "سبب التعويض": "text",
    }


def test_amounts_named_after_the_order_stay_money_and_fee_columns_are_kept() -> None:
    headers = ["Order Amount", "Payment Fees", "Payout Date", "Delivery Fee"]
    row = {"Order Amount": "80", "Payment Fees": "1.20", "Payout Date": "", "Delivery Fee": ""}
    assert column_kinds(headers, [row]) == {
        "Order Amount": "money",
        "Payment Fees": "money",
        "Payout Date": "date",
        "Delivery Fee": "other",
    }
