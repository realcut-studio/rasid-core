"""الكشوف الوهمية ونتائجها المتوقعة متّسقة: ما يقوله `expected.json` هو ما في الملفات.

هذه الملفات مرجع لقواعد المطاعم وللاستيراد المرن، فخطأ فيها ينتقل إلى كل
اختبار يُبنى عليها. والفحص هنا يقرأ الملفات بنفسه، لا يعيد استدعاء المولّد.
"""

from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "statements"
EXPECTED = json.loads((FIXTURES / "expected.json").read_text(encoding="utf-8"))
ARABIC = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")

# (الفاصل، المعرّف، الحالة، المبيعات، الصافي) لكل شكل.
COLUMNS = {
    "hungerstation_2026-09.csv": (
        ",",
        "Order ID",
        "Order Status",
        "Gross Sales (SAR)",
        "Net Payout",
    ),
    "jahez_2026-09.csv": (";", "رقم الطلب", "الحالة", "قيمة الطلب", "صافي المستحق"),
    "keeta_2026-09.csv": (
        ",",
        "orderId",
        "orderStatus",
        "total.itemsPrice",
        "settlement.netAmount",
    ),
}
COMPLETED = {"COMPLETED", "مكتمل", "CONCLUDED"}


def _rows(name: str) -> list[dict[str, str]]:
    delimiter = COLUMNS[name][0]
    with (FIXTURES / name).open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh, delimiter=delimiter))


def _money(raw: str) -> Decimal | None:
    raw = raw.translate(ARABIC).strip()
    return Decimal(raw) if raw else None


@pytest.mark.parametrize("name", sorted(COLUMNS))
def test_expected_totals_match_the_file(name: str) -> None:
    _, order_col, status_col, gross_col, net_col = COLUMNS[name]
    rows = _rows(name)
    expected = EXPECTED[name]
    assert len(rows) == expected["rows_in_file"]

    completed = [r for r in rows if r[status_col] in COMPLETED and (_money(r[gross_col]) or 0) > 0]
    assert len({r[order_col] for r in completed}) == expected["orders_completed"]
    gross = sum((_money(r[gross_col]) or Decimal(0) for r in completed), Decimal(0))
    assert f"{gross:.2f}" == expected["profitability"]["gross_sales"]
    net = sum((n for r in rows if (n := _money(r[net_col])) is not None), Decimal(0))
    assert f"{net:.2f}" == expected["profitability"]["net_received"]


@pytest.mark.parametrize("name", sorted(COLUMNS))
def test_every_planted_finding_points_at_a_real_order(name: str) -> None:
    order_col = COLUMNS[name][1]
    ids = {r[order_col] for r in _rows(name)}
    for code, finding in EXPECTED[name]["findings"].items():
        assert finding["orders"], code
        assert set(finding["orders"]) <= ids, code


def test_duplicate_deduction_is_a_repeated_order_id() -> None:
    for name in COLUMNS:
        order_col = COLUMNS[name][1]
        seen = [r[order_col] for r in _rows(name)]
        dup = EXPECTED[name]["findings"]["channel.duplicate_deduction"]["orders"][0]
        assert seen.count(dup) == 2, name


def test_identity_columns_exist_where_they_must_be_dropped() -> None:
    hs = _rows("hungerstation_2026-09.csv")[0]
    jz = _rows("jahez_2026-09.csv")[0]
    kt = _rows("keeta_2026-09.csv")[0]
    assert "Customer Phone" in hs and "جوال العميل" in jz
    assert not any("phone" in k.lower() or "name" in k.lower() for k in kt)
