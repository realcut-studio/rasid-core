"""اقتراح ربط أعمدة الكشف بالحقول المعيارية، وكشف أعمدة الهوية الشخصية.

الاقتراح **اقتراح**: المطعم يراه ويصححه قبل التحليل. والمطابقة بأسماء شائعة
عربية وإنجليزية بعد تطبيع بسيط، لا بتخمين من محتوى الأعمدة.

أعمدة الهوية (اسم العميل، جواله، عنوانه، بريده) لا تُربط بأي حقل، وتُسقط من
السطر قبل حفظه حتى من `raw`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence

from rasid.detection.restaurants.dataset import DEDUCTION_FIELDS, LineField

ColumnRef = str | Sequence[str]
"""عمود واحد، أو أعمدة تُجمع قيمها (حقول المبالغ وحدها)."""

SUMMABLE_FIELDS = frozenset(
    {*DEDUCTION_FIELDS, LineField.discount_platform_funded, LineField.merchant_credits}
)
"""حقول تقبل أكثر من عمود: كل منها مجموع ما يُقتطع أو يُخصم من بنود متفرقة."""

MIN_CONTAINED = 4
"""اسم أقصر من هذا لا يُطابق بالاحتواء: «net» داخل «internet» ليس صافيًا."""
_SPACES = re.compile(r"[\s_\-./()\[\]:]+")


_INVISIBLE_MARKS = dict.fromkeys(
    (0x200E, 0x200F, 0x061C, 0xFEFF, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
)
"""علامات اتجاه يلصقها Excel العربي بالعناوين، فلا يطابق «رقم الطلب» اسمه."""


def normalize_header(header: str) -> str:
    return _SPACES.sub(" ", header.translate(_INVISIBLE_MARKS).strip().lower()).strip()


SYNONYMS: dict[LineField, tuple[str, ...]] = {
    LineField.external_order_id: (
        "order id",
        "order no",
        "order number",
        "order",
        "orderid",
        "order reference",
        "رقم الطلب",
        "الطلب",
        "معرف الطلب",
        "رقم الطلبية",
        "order #",
    ),
    LineField.ordered_at: (
        "order date",
        "order time",
        "created at",
        "createdat",
        "date",
        "order datetime",
        "تاريخ الطلب",
        "وقت الطلب",
        "التاريخ",
        "transaction date",
        "operation day",
        "creation time",
    ),
    LineField.status: (
        "status",
        "order status",
        "orderstatus",
        "state",
        "الحالة",
        "حالة الطلب",
    ),
    LineField.gross_amount: (
        "gross sales",
        "gross sales sar",
        "gross",
        "subtotal",
        "order value",
        "order total",
        "total itemsprice",
        "items price",
        "sales",
        "قيمة الطلب",
        "إجمالي الطلب",
        "اجمالي الطلب",
        "المبيعات",
        "قيمة المبيعات",
        "order amount",
        "orders amount",
        "original item price vat included",
        # كيتا قد تكتب العمود بلا وصف الضريبة («تدقيق»): لم يُطابق، فأخذ «Subtotal of
        # commission fee» مكانه بالاحتواء، فصارت العمولة هي المبيعات.
        "original item price",
        "commissionable gmv vat excluded",
    ),
    LineField.discount_restaurant_funded: (
        "restaurant funded discount",
        "merchant discount",
        "sponsorshipvalues merchant",
        "discount restaurant",
        "خصم على المطعم",
        "خصم المطعم",
        "خصم يتحمله المطعم",
        "offer amount",
        "restaurant food discount",
        "restaurant delivery discount",
        "product campaign expenses by merchant vat included",
        "product campaign expenses by merchant",
        "delivery promotion subsidy covered by merchant",
        "delivery offer",
        # جاهز يطرحه من الصافي مع العرض وخصم التوصيل.
        "delivery coupon",
        "delivery promotion subsidy merchant delivery, including vat covered by merchant",
    ),
    LineField.discount_platform_funded: (
        "platform funded discount",
        "sponsorshipvalues marketplace",
        "platform discount",
        "hs food discount",
        "rewards discount",
        "rewards discounts",
        "خصم على جاهز",
        "خصم على المنصة",
        "خصم التطبيق",
        "خصم يتحمله التطبيق",
    ),
    LineField.commission_amount: (
        "commission",
        "fees commission",
        "commission amount",
        "platform commission",
        "العمولة",
        "عمولة",
        "العمولة شاملة الضريبة",
        "قيمة العمولة",
        "jahez commision",
        "jahez commission",
        "subtotal of commission fee vat included",
        "subtotal of commission fee",
        "commission fee",
    ),
    LineField.vat_amount: (
        "vat on commission",
        "fees commissiontax",
        "commission vat",
        "vat",
        "tax",
        "ضريبة العمولة",
        "الضريبة",
        "ضريبة القيمة المضافة",
    ),
    LineField.delivery_fee: (
        "delivery fee",
        "delivery fees",
        "fees delivery",
        "رسوم التوصيل",
        "رسوم توصيل",
        "delivery subsidies keeta delivery covered by merchant",
    ),
    LineField.compensation_amount: (
        "customer compensation",
        "compensation",
        "refunds amount",
        "refund",
        "refunds",
        "تعويض العميل",
        "التعويض",
        "تعويضات",
        "المسترجع",
    ),
    LineField.compensation_reason: (
        "compensation reason",
        "refunds reason",
        "refund reason",
        "سبب التعويض",
        "سبب الاسترجاع",
    ),
    LineField.ads_fee: (
        "advertising fee",
        "ads fee",
        "fees marketing",
        "marketing fee",
        "رسوم إعلانية",
        "رسوم الإعلان",
        "رسوم اعلانية",
        "التسويق",
        "merchant ad spend including vat",
        "merchant ad spend",
        "flash deals fee excluding vat",
        "flash deals fee",
    ),
    LineField.other_fees: (
        "other adjustments",
        "fees other",
        "other fees",
        "adjustments",
        "رسوم أخرى",
        "تعديلات",
        "payment fees",
        "bank fee vat included",
        "bank fee",
        "payment fees vat",
        "pos machine fee vat included",
        "pos machine fee",
        "photography service fee vat included",
        "photography service fee",
        "vat withholding",
        "adjustment decreases not included in invoices",
        "adjustment decreases",
    ),
    LineField.merchant_credits: (
        # في كشف جاهز يُضاف إلى صافي المطعم لا يُطرح منه (أدلة «تدقيق» وصيغة صافيه).
        # حين كان خصمًا صار كل طلب فيه توصيل «صافيًا أقل من المفروض» بضعف المبلغ.
        "delivery charge",
        "total compensation to merchant vat included",
        "total compensation to merchant",
        "total top up to minimum vat included",
        "total top up to minimum",
        "top up to minimum",
        "adjustment increases not included in invoices",
        "delivery fee for merchant delivery order including vat",
        "delivery fee for merchant delivery order",
        "merchant compensation",
        "compensation to merchant",
        "تعويض للمطعم",
    ),
    LineField.net_payout: (
        "net payout",
        "settlement netamount",
        "net amount",
        "net",
        "payout",
        "net settlement",
        "صافي المستحق",
        "الصافي",
        "صافي المبلغ",
        "المبلغ المستحق",
        "restaurant amount",
        "payable to merchant",
        "payable to restaurant",
    ),
    LineField.paid_out_at: (
        "payout date",
        "settlement settledat",
        "settled at",
        "paid at",
        "transfer date",
        "تاريخ التحويل",
        "تاريخ الصرف",
        "تاريخ السداد",
    ),
}

_PII_HINTS = (
    "customer name",
    "customer phone",
    "customer mobile",
    "phone",
    "mobile",
    "email",
    "address",
    "اسم العميل",
    "جوال",
    "هاتف",
    "رقم العميل",
    "عنوان",
    "البريد",
    "ايميل",
    # نص حر قد يحمل اسم العميل أو جواله؛ «Order Notes» كان يُقترح رقمًا للطلب.
    "driver",
    "سائق",
    "مندوب",
    "recipient",
    "notes",
    "comment",
    "ملاحظات",
    "تعليق",
)


def is_identity_column(header: str) -> bool:
    name = normalize_header(header)
    return any(hint in name for hint in _PII_HINTS)


def header_fingerprint(headers: Iterable[str]) -> str:
    """بصمة ترويسة لا تتأثر بترتيب الأعمدة ولا بحالة الأحرف."""
    joined = "\n".join(sorted(normalize_header(h) for h in headers))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def suggest_mapping(headers: Iterable[str]) -> dict[str, ColumnRef]:
    """حقل معياري ← عمود، أو أعمدة تُجمع لحقول المبالغ. كل عمود لحقل واحد.

    المطابقة التامة أولًا لكل الحقول، ثم الاحتواء: «Commission» يجب ألا يُلتقط
    لحقل «العمولة» إن كان هناك عمود اسمه حرفيًا «VAT on Commission» للضريبة.
    وحقول المبالغ تأخذ **كل** عمود يطابق اسمه تمامًا: جاهز يكتب «Payment Fees»
    و«Payment Fees Vat» عمودين، وكيتا تفرّق رسومها على أعمدة كثيرة.
    """
    columns = [h for h in headers if not is_identity_column(h)]
    normalized = {h: normalize_header(h) for h in columns}
    chosen: dict[LineField, list[str]] = {}
    used: set[str] = set()
    for exact in (True, False):
        for field, names in SYNONYMS.items():
            if field in chosen:
                continue
            for column in columns:
                if column in used:
                    continue
                value = normalized[column]
                hit = (
                    value in names
                    if exact
                    else any(len(n) >= MIN_CONTAINED and n in value for n in names)
                )
                if hit and _contradicts(field, value):
                    hit = False
                if not hit:
                    continue
                # نسختا البند الواحد («Commission» و«Commission (VAT included)»)
                # عمود واحد لا عمودان يُجمعان: كان الرسم يُحسب مرتين (فحص 2026-10-30).
                if _base_name(value) in {
                    _base_name(normalized[other]) for other in chosen.get(field, [])
                }:
                    continue
                chosen.setdefault(field, []).append(column)
                used.add(column)
                if not (exact and field in SUMMABLE_FIELDS):
                    break
    # «Tax» قد تكون ضريبة الطعام: مع عمود ضريبة عمولة صريح لا تُجمع معه خصمًا.
    vat = chosen.get(LineField.vat_amount, [])
    specific = [column for column in vat if normalized[column] not in _BARE_VAT]
    if specific:
        chosen[LineField.vat_amount] = specific
    return {str(field): found[0] if len(found) == 1 else found for field, found in chosen.items()}


def _base_name(header: str) -> str:
    """اسم البند بلا وصف الضريبة: «commission vat included» و«commission» واحد."""
    for hint in (*_VAT_INCLUDED, *_VAT_EXCLUDED):
        header = header.replace(hint, "")
    return " ".join(header.split())


_BARE_VAT = frozenset({"vat", "tax", "الضريبة", "ضريبة القيمة المضافة"})
_RATE_HINTS = ("%", "percent", "rate", "نسبة")
_NOT_ORDER_DATE = ("settle", "payout", "paid", "transfer", "تحويل", "صرف", "سداد")
_NOT_ORDER_ID = (
    "type",
    "status",
    "date",
    "time",
    "value",
    "amount",
    "نوع",
    "حالة",
    "تاريخ",
    "قيمة",
    "مبلغ",
)
_NOT_MONEY = ("date", "time", "تاريخ", "وقت")
_NOT_A_FEE = ("refund", "reversal", "customer", "مسترد", "العميل")
_TO_MERCHANT = ("merchant", "restaurant", "للمطعم", "للتاجر")
_NOT_SALES = frozenset({"commission", "fee", "fees"})
"""كلمات تامة: «Commissionable GMV» في هنقرستيشن مبيعات، و«commission fee» ليست."""


def _contradicts(field: LineField, header: str) -> bool:
    """مطابقة اسمٍ تنقض معناها: «Commission %» نسبة لا مبلغ، و«Settlement Date»
    تاريخ صرف لا تاريخ طلب (تدقيق Codex، M21)، و«Order Type» ليس رقم طلب، و«Payout
    Date» ليس صافيًا، و«Net Sales» ليست إجمالي مبيعات (فحص 2026-10-30)."""
    money = field in SUMMABLE_FIELDS or field in {LineField.gross_amount, LineField.net_payout}
    hints: list[str] = []
    if field is LineField.external_order_id:
        hints.extend(_NOT_ORDER_ID)
    if field is LineField.ordered_at:
        hints.extend(_NOT_ORDER_DATE)
    if money:
        hints.extend(_RATE_HINTS + _NOT_MONEY)
    if field in {LineField.commission_amount, LineField.delivery_fee}:
        hints.extend(_NOT_A_FEE)
    if field is LineField.compensation_amount:
        # «Total Compensation to Merchant» مال يُضاف للمطعم لا تعويض يُقتطع منه
        # لعميل؛ ربطه خصمًا يقلب إشارته فيولّد فرق صافٍ كاذبًا (تحقق Codex، C01).
        hints.extend(_TO_MERCHANT)
    if field is LineField.gross_amount and ("net" in header.split() or "صافي" in header):
        return True
    if field is LineField.gross_amount and (
        _NOT_SALES & set(header.split()) or "عمولة" in header or "رسوم" in header
    ):
        return True
    return any(hint in header for hint in hints)


_VAT_INCLUDED = ("vat included", "including vat", "vat inclusive", "شامل الضريبة", "شاملة الضريبة")
_VAT_INCLUDED_COLUMNS = frozenset(
    {"jahez commision", "jahez commission", "subtotal of commission fee"}
)
"""أعمدة لا يقول اسمها إنها شاملة وهي شاملة: عمولة جاهز في كشفه شاملة ضريبتها،
والفاتورة تفصلها. قراءتها بلا ضريبة جعلت كل طلب زيادة عمولة مؤكدة بـ15%."""

_VAT_EXCLUDED = ("vat excluded", "excluding vat", "before vat", "قبل الضريبة", "بدون ضريبة")


def commission_vat_basis(mapping: Mapping[str, ColumnRef]) -> bool | None:
    """هل يقول اسم عمود العمولة إنها شاملة الضريبة؟ `None` إن لم يقل.

    كيتا تكتب «Subtotal of commission fee (VAT included)» وجاهز «العمولة شاملة
    الضريبة». والمقارنة بالعقد على أنها قبل الضريبة تجعل الـ15% زيادة مؤكدة في كل
    طلب، فيرسل المطعم مطالبة كاذبة (فحص 2026-10-30).
    """
    ref = mapping.get(str(LineField.commission_amount))
    if ref is None:
        return None
    names = [normalize_header(column) for column in columns_of(ref)]
    if any(name in _VAT_INCLUDED_COLUMNS for name in names):
        return True
    if any(hint in name for name in names for hint in _VAT_INCLUDED):
        return True
    if any(hint in name for name in names for hint in _VAT_EXCLUDED):
        return False
    return None


def columns_of(ref: ColumnRef) -> tuple[str, ...]:
    return (ref,) if isinstance(ref, str) else tuple(ref)


def header_score(headers: Iterable[str]) -> int:
    """كم حقلًا يتعرّف عليه هذا الصف عناوينَ. صفر إن لم يكن فيه رقم الطلب."""
    mapping = suggest_mapping(header for header in headers if header.strip())
    return len(mapping) if LineField.external_order_id in mapping else 0


def validate_mapping(mapping: Mapping[str, ColumnRef], headers: Iterable[str]) -> list[str]:
    """أخطاء الربط كمفاتيح ترجمة. قائمة فارغة = ربط صالح."""
    known = set(headers)
    errors: list[str] = []
    fields = {str(f) for f in LineField}
    used: list[str] = []
    for field, ref in mapping.items():
        columns = columns_of(ref)
        used.extend(columns)
        if field not in fields:
            errors.append(f"statements.mapping.unknown_field:{field}")
        elif not columns:
            errors.append(f"statements.mapping.unknown_column:{field}")
        elif len(columns) > 1 and LineField(field) not in SUMMABLE_FIELDS:
            errors.append(f"statements.mapping.single_column:{field}")
        elif any(column not in known for column in columns):
            errors.append(f"statements.mapping.unknown_column:{field}")
        elif any(is_identity_column(column) for column in columns):
            errors.append(f"statements.mapping.identity_column:{field}")
    # الصافي ليس إلزاميًا: ملف طلبات هنقرستيشن لا يحمله لكل طلب. بدونه تتخطى
    # قواعد الصرف بسبب معلن، والكلفة تُقدَّر من الخصومات المذكورة.
    for required in (
        LineField.external_order_id,
        LineField.ordered_at,
        LineField.gross_amount,
    ):
        if str(required) not in mapping:
            errors.append(f"statements.mapping.required:{required}")
    if len(set(used)) != len(used):
        errors.append("statements.mapping.column_reused")
    return errors
