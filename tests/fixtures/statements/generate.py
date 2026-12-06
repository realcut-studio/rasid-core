"""يولّد كشوف مستحقات وهمية لتطبيقات التوصيل، ومعها النتائج المتوقعة محسوبة يدويًا.

لا عيّنة كشف حقيقية متاحة (بوابات الشركاء خلف تسجيل دخول)، فالأشكال هنا
**افتراض معلن** مبني على المعروف علنًا: معيار Open Delivery الذي توثّقه كيتا،
وتقارير Delivery Hero (هنقرستيشن)، وكشوف DoorDash على مستوى المعاملة. الغرض
أن يختبر ربط الأعمدة المرن ثلاثة أشكال مختلفة جذريًا، لا أن يطابق شكلًا حقيقيًا.

كل كشف يحمل مخالفات مزروعة عمدًا، و`expected.json` يقول ما يجب أن تجده كل
قاعدة في الخطة §8.2. التشغيل: `python tests/fixtures/statements/generate.py`.
الناتج حتمي: نفس الملفات في كل تشغيل.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
CENT = Decimal("0.01")
RIYADH = timezone(timedelta(hours=3))
AS_OF = datetime(2026, 10, 25, 23, 59, tzinfo=RIYADH)


def q(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class Line:
    order_id: str
    ordered_at: datetime
    status: str  # completed | cancelled
    gross: Decimal
    discount_restaurant: Decimal = Decimal("0")
    discount_platform: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    delivery_fee: Decimal = Decimal("0")
    compensation: Decimal = Decimal("0")
    compensation_reason: str = ""
    ads_fee: Decimal = Decimal("0")
    other_fees: Decimal = Decimal("0")
    vat: Decimal = Decimal("0")
    net: Decimal | None = None
    paid_out_at: datetime | None = None
    customer_name: str = ""
    customer_phone: str = ""
    tags: list[str] = field(default_factory=list)

    def deductions(self) -> Decimal:
        return (
            self.discount_restaurant
            + self.commission
            + self.delivery_fee
            + self.compensation
            + self.ads_fee
            + self.other_fees
            + self.vat
        )


@dataclass(frozen=True)
class Contract:
    provider: str
    commission_rate: Decimal
    payout_cycle_days: int
    delivery_fee_owner: str  # platform | restaurant


CONTRACTS = {
    "hungerstation": Contract("hungerstation", Decimal("0.18"), 7, "platform"),
    "jahez": Contract("jahez", Decimal("0.16"), 14, "platform"),
    "keeta": Contract("keeta", Decimal("0.15"), 7, "platform"),
}

FAKE_NAMES = ["عميل أ", "عميل ب", "عميل ج", "عميل د"]


def build_lines(provider: str, prefix: str, start: datetime, count: int) -> list[Line]:
    """طلبات سليمة: العمولة بنسبة العقد، والضريبة 15% على العمولة، والصافي متّسق."""
    contract = CONTRACTS[provider]
    lines: list[Line] = []
    for i in range(count):
        gross = Decimal(45 + (i * 17) % 120)
        disc_r = q(gross * Decimal("0.10")) if i % 4 == 0 else Decimal("0")
        disc_p = q(gross * Decimal("0.05")) if i % 5 == 0 else Decimal("0")
        commission = q(gross * contract.commission_rate)
        vat = q(commission * Decimal("0.15"))
        ads = Decimal("2.00") if i % 6 == 0 else Decimal("0")
        line = Line(
            order_id=f"{prefix}{100000 + i}",
            ordered_at=start + timedelta(hours=7 * i),
            status="completed",
            gross=gross,
            discount_restaurant=disc_r,
            discount_platform=disc_p,
            commission=commission,
            vat=vat,
            ads_fee=ads,
            customer_name=FAKE_NAMES[i % len(FAKE_NAMES)],
            customer_phone=f"05000000{i:02d}",
        )
        line.net = q(line.gross - line.deductions())
        line.paid_out_at = line.ordered_at + timedelta(days=contract.payout_cycle_days - 2)
        lines.append(line)
    return lines


def plant(provider: str, lines: list[Line]) -> None:
    """مخالفات مزروعة. كل وسم يطابق رمز قاعدة في الخطة §8.2."""
    contract = CONTRACTS[provider]

    # 1) عمولة أعلى من العقد بنقطتين مئويتين، والصافي محسوب عليها (متّسق).
    a = lines[3]
    a.commission = q(a.gross * (contract.commission_rate + Decimal("0.04")))
    a.vat = q(a.commission * Decimal("0.15"))
    a.net = q(a.gross - a.deductions())
    a.tags.append("channel.commission_above_contract")

    # 2) طلب مكتمل تجاوز دورة الصرف بلا صافٍ مصروف.
    b = lines[7]
    b.ordered_at = AS_OF - timedelta(days=contract.payout_cycle_days + 6)
    b.paid_out_at = None
    b.net = None
    b.tags.append("channel.completed_not_paid")

    # 3) الصافي أقل من (المبيعات − الخصومات المذكورة) بـ 9.50 بلا بند يفسّره.
    c = lines[11]
    c.net = q(c.gross - c.deductions() - Decimal("9.50"))
    c.tags.append("channel.payout_mismatch")

    # 4) نفس الطلب مكرر بخصم عمولة ثانٍ (سطر تعديل يحمل نفس الرقم).
    d = lines[14]
    dup = Line(
        order_id=d.order_id,
        ordered_at=d.ordered_at,
        status="completed",
        gross=Decimal("0"),
        commission=d.commission,
        vat=d.vat,
        net=q(-(d.commission + d.vat)),
        paid_out_at=d.paid_out_at,
        tags=["channel.duplicate_deduction"],
    )
    lines.insert(15, dup)

    # 5) تعويض عميل بلا سبب في الكشف.
    e = lines[18]
    e.compensation = Decimal("25.00")
    e.compensation_reason = ""
    e.net = q(e.gross - e.deductions())
    e.tags.append("channel.unexplained_compensation")

    # تعويض له سبب: يجب ألا يُعدّ نتيجة.
    f = lines[19]
    f.compensation = Decimal("12.00")
    f.compensation_reason = "صنف ناقص"
    f.net = q(f.gross - f.deductions())

    # 6) طلب خاسر: خصم مطعم كبير جعل الصافي أقل من 50% من المبيعات.
    g = lines[22]
    g.discount_restaurant = q(g.gross * Decimal("0.45"))
    g.net = q(g.gross - g.deductions())
    g.tags.append("channel.loss_making_orders")

    # طلب ملغى: لا يدخل أي حساب ربحية ولا قاعدة.
    h = lines[25]
    h.status = "cancelled"
    h.commission = Decimal("0")
    h.vat = Decimal("0")
    h.discount_restaurant = Decimal("0")
    h.ads_fee = Decimal("0")
    h.net = Decimal("0")


def money(v: Decimal | None) -> str:
    return "" if v is None else f"{v:.2f}"


def to_arabic_digits(text: str) -> str:
    return text.translate(str.maketrans("0123456789.", "٠١٢٣٤٥٦٧٨٩٫"))


# ── ثلاثة أشكال مختلفة جذريًا ───────────────────────────────────────────


def write_hungerstation(lines: list[Line], path: Path) -> list[str]:
    """إنجليزي، تاريخ ISO، أعمدة على طريقة Delivery Hero."""
    header = [
        "Order ID",
        "Order Date",
        "Order Status",
        "Customer Name",
        "Customer Phone",
        "Gross Sales (SAR)",
        "Restaurant Funded Discount",
        "Platform Funded Discount",
        "Commission",
        "VAT on Commission",
        "Customer Compensation",
        "Compensation Reason",
        "Advertising Fee",
        "Other Adjustments",
        "Net Payout",
        "Payout Date",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for ln in lines:
            w.writerow(
                [
                    ln.order_id,
                    ln.ordered_at.strftime("%Y-%m-%d %H:%M"),
                    ln.status.upper(),
                    ln.customer_name,
                    ln.customer_phone,
                    money(ln.gross),
                    money(ln.discount_restaurant),
                    money(ln.discount_platform),
                    money(ln.commission),
                    money(ln.vat),
                    money(ln.compensation),
                    ln.compensation_reason,
                    money(ln.ads_fee),
                    money(ln.other_fees),
                    money(ln.net),
                    ln.paid_out_at.strftime("%Y-%m-%d") if ln.paid_out_at else "",
                ]
            )
    return header


def write_jahez(lines: list[Line], path: Path) -> list[str]:
    """عربي، أرقام عربية مشرقية، تاريخ يوم/شهر/سنة، فاصلة منقوطة. الضريبة مدمجة في العمولة."""
    header = [
        "رقم الطلب",
        "تاريخ الطلب",
        "الحالة",
        "اسم العميل",
        "جوال العميل",
        "قيمة الطلب",
        "خصم على المطعم",
        "خصم على جاهز",
        "العمولة شاملة الضريبة",
        "تعويض العميل",
        "سبب التعويض",
        "رسوم إعلانية",
        "صافي المستحق",
        "تاريخ التحويل",
    ]
    status_ar = {"completed": "مكتمل", "cancelled": "ملغي"}
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(header)
        for ln in lines:
            w.writerow(
                [
                    ln.order_id,
                    ln.ordered_at.strftime("%d/%m/%Y %H:%M"),
                    status_ar[ln.status],
                    ln.customer_name,
                    ln.customer_phone,
                    to_arabic_digits(money(ln.gross)),
                    to_arabic_digits(money(ln.discount_restaurant)),
                    to_arabic_digits(money(ln.discount_platform)),
                    to_arabic_digits(money(ln.commission + ln.vat)),
                    to_arabic_digits(money(ln.compensation)),
                    ln.compensation_reason,
                    to_arabic_digits(money(ln.ads_fee)),
                    to_arabic_digits(money(ln.net)),
                    ln.paid_out_at.strftime("%d/%m/%Y") if ln.paid_out_at else "",
                ]
            )
    return header


def write_keeta(lines: list[Line], path: Path) -> list[str]:
    """أسماء حقول على طريقة Open Delivery، طابع زمني UTC، بلا أعمدة هوية للعميل."""
    header = [
        "orderId",
        "createdAt",
        "orderStatus",
        "total.itemsPrice",
        "sponsorshipValues.MERCHANT",
        "sponsorshipValues.MARKETPLACE",
        "fees.commission",
        "fees.commissionTax",
        "refunds.amount",
        "refunds.reason",
        "fees.marketing",
        "fees.other",
        "settlement.netAmount",
        "settlement.settledAt",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for ln in lines:
            w.writerow(
                [
                    ln.order_id,
                    ln.ordered_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    {"completed": "CONCLUDED", "cancelled": "CANCELLED"}[ln.status],
                    money(ln.gross),
                    money(ln.discount_restaurant),
                    money(ln.discount_platform),
                    money(ln.commission),
                    money(ln.vat),
                    money(ln.compensation),
                    ln.compensation_reason,
                    money(ln.ads_fee),
                    money(ln.other_fees),
                    money(ln.net),
                    ln.paid_out_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                    if ln.paid_out_at
                    else "",
                ]
            )
    return header


# ── النتائج المتوقعة ──────────────────────────────────────────────────────


def expected_for(provider: str, lines: list[Line]) -> dict[str, object]:
    contract = CONTRACTS[provider]
    completed = [ln for ln in lines if ln.status == "completed" and ln.gross > 0]
    paid = [ln for ln in lines if ln.net is not None]

    def total(attr: str, rows: list[Line]) -> str:
        return money(sum((getattr(r, attr) for r in rows), Decimal("0")))

    findings: dict[str, object] = {}
    a = next(ln for ln in lines if "channel.commission_above_contract" in ln.tags)
    findings["channel.commission_above_contract"] = {
        "category": "actual_loss",
        "orders": [a.order_id],
        # الفرق في العمولة فقط، والضريبة عليها تُعرض في الأدلة لا في المبلغ.
        "amount": money(a.commission - q(a.gross * contract.commission_rate)),
    }
    b = next(ln for ln in lines if "channel.completed_not_paid" in ln.tags)
    findings["channel.completed_not_paid"] = {
        "category": "potential_revenue",
        "orders": [b.order_id],
        "amount": money(q(b.gross - b.deductions())),
    }
    c = next(ln for ln in lines if "channel.payout_mismatch" in ln.tags)
    findings["channel.payout_mismatch"] = {
        "category": "actual_loss",
        "orders": [c.order_id],
        "amount": "9.50",
    }
    d = next(ln for ln in lines if "channel.duplicate_deduction" in ln.tags)
    findings["channel.duplicate_deduction"] = {
        "category": "actual_loss",
        "orders": [d.order_id],
        "amount": money(d.commission + d.vat),
    }
    e = next(ln for ln in lines if "channel.unexplained_compensation" in ln.tags)
    findings["channel.unexplained_compensation"] = {
        "category": "estimated_loss",
        "orders": [e.order_id],
        "amount_low": "0.00",
        "amount_high": money(e.compensation),
    }
    g = next(ln for ln in lines if "channel.loss_making_orders" in ln.tags)
    findings["channel.loss_making_orders"] = {
        "category": "exposure",
        "threshold_net_ratio": "0.50",
        "orders": [g.order_id],
    }

    return {
        "provider": provider,
        "contract": {
            "commission_rate": str(contract.commission_rate),
            "payout_cycle_days": contract.payout_cycle_days,
            "delivery_fee_owner": contract.delivery_fee_owner,
        },
        "as_of": AS_OF.isoformat(),
        "rows_in_file": len(lines),
        "orders_completed": len({ln.order_id for ln in completed}),
        "orders_cancelled": sum(1 for ln in lines if ln.status == "cancelled"),
        "profitability": {
            "gross_sales": total("gross", completed),
            "net_received": total("net", paid),
            "commission": total("commission", completed),
            "vat_on_commission": total("vat", completed),
            "restaurant_funded_discounts": total("discount_restaurant", completed),
            "compensations": total("compensation", completed),
            "ads_fees": total("ads_fee", completed),
            "note": "net_received is the sum of every row's net (actual money), so it "
            "includes the duplicate row's negative net and excludes the unpaid order. "
            "Other totals cover completed orders with gross > 0.",
        },
        "pii_columns_must_be_dropped": provider != "keeta",
        # جاهز يدمج ضريبة العمولة في عمود العمولة: الربط يحتاج علمًا يقسمها على 1.15.
        "commission_includes_vat": provider == "jahez",
        "findings": findings,
    }


def main() -> None:
    starts = {
        "hungerstation": ("HS", datetime(2026, 9, 1, 12, tzinfo=RIYADH)),
        "jahez": ("JZ", datetime(2026, 9, 2, 13, tzinfo=RIYADH)),
        "keeta": ("KT", datetime(2026, 9, 3, 14, tzinfo=RIYADH)),
    }
    writers = {
        "hungerstation": (write_hungerstation, "hungerstation_2026-09.csv"),
        "jahez": (write_jahez, "jahez_2026-09.csv"),
        "keeta": (write_keeta, "keeta_2026-09.csv"),
    }
    expected = {}
    for provider, (prefix, start) in starts.items():
        lines = build_lines(provider, prefix, start, 30)
        plant(provider, lines)
        writer, filename = writers[provider]
        writer(lines, HERE / filename)
        expected[filename] = expected_for(provider, lines)
    (HERE / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
