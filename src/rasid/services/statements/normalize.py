"""تحويل صفوف الكشف النصية إلى أسطر معيارية (المهمة X6).

كل قيمة تُقرأ بقواعد صريحة: الأرقام العربية المشرقية، وفواصل الآلاف، والعملة
المكتوبة داخل الخلية، والأقواس للسالب. ما لا يُقرأ لا يُخمَّن: الحقل الاختياري
يصير `None`، والإلزامي يرفض السطر ويُحصى سبب رفضه.

الوقت بلا منطقة يُقرأ بتوقيت الرياض؛ هكذا تكتب التطبيقات السعودية كشوفها.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from rasid.core.money import Money
from rasid.detection.restaurants.dataset import ChannelLine, LineField, LineStatus
from rasid.services.statements.mapping import ColumnRef, columns_of, is_identity_column

RIYADH = timezone(timedelta(hours=3))
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
_MARKS = dict.fromkeys((0x200E, 0x200F, 0x061C, 0x2066, 0x2067, 0x2068, 0x2069))
"""علامات الاتجاه غير المرئية التي يلصقها Excel بالأرقام في الملفات العربية."""
_CURRENCY = re.compile(r"(sar|sr|ر\.?\s?س\.?|ريال|﷼)", re.IGNORECASE)
_ANY_SPACE = re.compile("[" + "".join(map(chr, (0x20, 0xA0, 0x2009, 0x202F))) + "]")
"""المسافة العادية والصلبة: Excel يفصل بها الآلاف أو الرقم عن عملته. لا السطر الجديد:
«100\n200» رقمان لا 100200."""
_DATE_FORMATS = tuple(
    f"{day}{time}"
    # جاهز: «31/08/2026 11:59:17 PM». كيتا: «1 Aug 2026».
    for day in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y")
    for time in ("", " %H:%M", " %H:%M:%S", " %I:%M %p", " %I:%M:%S %p")
)
MIN_YEAR = 2000
"""«1448/02/18» تاريخ هجري كان يُقبل سنةً ميلادية 1448 فيخرج من كل عقد وشهر."""
_COMPLETED = {
    "completed",
    "complete",
    "delivered",
    "concluded",
    "done",
    "paid",
    "success",
    "successful",
    "مكتمل",
    "مكتملة",
    "تم التوصيل",
    "تم التسليم",
    "منجز",
}
_CANCELLED = {
    "cancelled",
    "canceled",
    "rejected",
    "failed",
    "refunded",
    "void",
    "ملغي",
    "ملغى",
    "ملغاة",
    "مرفوض",
    "مسترجع",
}
MONEY_FIELDS = (
    LineField.gross_amount,
    LineField.discount_restaurant_funded,
    LineField.discount_platform_funded,
    LineField.commission_amount,
    LineField.delivery_fee,
    LineField.compensation_amount,
    LineField.ads_fee,
    LineField.other_fees,
    LineField.vat_amount,
    LineField.merchant_credits,
    LineField.net_payout,
)
SIGNED_FIELDS = frozenset({LineField.net_payout})
"""سطر التعديل صافيه سالب فعلًا. أما رسم سالب فخطأ في القراءة."""


_PLAIN = re.compile(r"-?\d+(\.\d+)?")
_COMMA_THOUSANDS = re.compile(r"-?\d{1,3}(,\d{3})+(\.\d+)?")
_DOT_THOUSANDS = re.compile(r"-?\d{1,3}(\.\d{3})+,\d{1,2}")
_DECIMAL_COMMA = re.compile(r"-?\d+,\d{1,2}")
MAX_AMOUNT = Decimal(10) ** 13
"""أكبر من أي كشف مطعم، وأصغر من سعة `Numeric(18, 4)` فلا يصل القاعدة رقم يُسقطها."""


_BLANK_CELLS = frozenset({"", "-", "–", "—", "n/a", "na", "null", "none"})
"""خلايا تعني «لا شيء» في كشوف تُصدَّر من الجداول."""

REASON_GIVEN = "given"
"""ما يُحفظ مكان نص سبب التعويض: الوجود وحده، لا كلام قد يعرّف العميل."""
FREE_TEXT_FIELDS = frozenset({LineField.compensation_reason})
"""حقول نص حر لا تُنسخ إلى `raw`."""


def parse_money(raw: str) -> Decimal | None:
    text = raw.translate(_DIGITS).strip()
    if not text:
        return None
    text = _ANY_SPACE.sub("", _CURRENCY.sub("", text)).translate(_MARKS)
    negative = text.startswith("(") and text.endswith(")")
    # «(5» و«5)» و«(-5)» ليست صيغة محاسبية: تُرفض لا تُقرأ موجبًا.
    if negative:
        text = text[1:-1]
    if "(" in text or ")" in text or (negative and text.startswith(("-", "−"))):
        return None
    text = text.replace("−", "-")
    # صيغ معلنة لا تخمين: ما لا يطابق واحدة منها يُرفض سطره «غير مقروء» بدل أن
    # يُقرأ بألف ضعف. «1.234,56» كانت تُقرأ 1.23، و«12,5» تُقرأ 125.
    if _PLAIN.fullmatch(text) or _COMMA_THOUSANDS.fullmatch(text):
        text = text.replace(",", "")
    elif _DOT_THOUSANDS.fullmatch(text) or _DECIMAL_COMMA.fullmatch(text):
        text = text.replace(".", "").replace(",", ".")
    else:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if abs(value) >= MAX_AMOUNT:
        return None
    return -value if negative else value


def parse_datetime(raw: str, *, month_first: bool = False) -> datetime | None:
    text = raw.translate(_DIGITS).strip()
    if month_first:
        text = _SLASH_DATE.sub(lambda m: f"{m[3]}{m[2]}{m[1]}{m[4]}", text, count=1)
    if not text:
        return None
    iso = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        moment = None
        for fmt in _DATE_FORMATS:
            try:
                moment = datetime.strptime(text, fmt)  # noqa: DTZ007 — المنطقة تُضاف تحت
                break
            except ValueError:
                continue
    if moment is None or moment.year < MIN_YEAR:
        return None
    try:
        return moment.replace(tzinfo=RIYADH) if moment.tzinfo is None else moment.astimezone(UTC)
    except OverflowError:  # سنة 9999 بفارق توقيت: سطر مرفوض لا خطأ خادم.
        return None


_SLASH_DATE = re.compile(r"^(\d{1,2})([/-])(\d{1,2})([/-]\d{4})")
MONTHS = 12


def _date_evidence(values: Iterable[str]) -> tuple[bool | None, bool]:
    """(دليل الترتيب في العمود، وهل فيه تاريخ يحتمل القراءتين).

    الدليل `True` شهر أولًا: «08/31/2026» لا تُقرأ إلا شهرًا أولًا، و«31/08/2026»
    إلا يومًا أولًا (`False`). و`None` لا دليل في العمود.
    """
    ambiguous = False
    day_first = month_first = False
    for value in values:
        match = _SLASH_DATE.match(value.translate(_DIGITS).strip())
        if not match:
            continue
        first, second = int(match[1]), int(match[3])
        day_first = day_first or first > MONTHS
        month_first = month_first or second > MONTHS
        ambiguous = ambiguous or first != second
    # ملف يخلط الترتيبين (31/08 و08/30) لا دليل فيه: يُسأل المطعم، ولا يُقرأ بأول صف.
    if day_first != month_first:
        return month_first, ambiguous
    return None, ambiguous or day_first


def date_orders(
    ordered: Sequence[str], paid: Sequence[str], chosen: bool | None = None
) -> tuple[bool, bool, bool]:
    """(تاريخ الطلب شهر أولًا، تاريخ الصرف شهر أولًا، ملتبس).

    الترتيب للعمود كله لا لكل خلية: كان يُقرأ كل تاريخ وحده، فتُقبل «03/04/2026»
    3 أبريل في ملف كله شهر أولًا (تدقيق مستقل، M07). ولكل عمود دليله: كشف قد
    يكتب تاريخ الصرف بغير صيغة تاريخ الطلب (تحقق مستقل، R02). عمود بلا دليل
    يأخذ دليل العمود الآخر. وملف بلا دليل فيه «08/01/2026» ملتبس: يُسأل المطعم
    ولا يُفترض عنه. واختياره لا يغلب دليل الملف: «31/08/2026» لا تُقرأ شهرًا أولًا.
    """
    order_first, order_ambiguous = _date_evidence(ordered)
    paid_first, paid_ambiguous = _date_evidence(paid)
    fallback = order_first if order_first is not None else paid_first
    if fallback is None:
        fallback = chosen
    return (
        bool(fallback if order_first is None else order_first),
        bool(fallback if paid_first is None else paid_first),
        fallback is None and (order_ambiguous or paid_ambiguous),
    )


def parse_status(raw: str) -> LineStatus:
    value = raw.strip().lower()
    if value in _COMPLETED:
        return LineStatus.completed
    if value in _CANCELLED:
        return LineStatus.cancelled
    return LineStatus.unknown


@dataclass(frozen=True, slots=True)
class NormalizedRow:
    row_number: int
    line: ChannelLine
    raw: dict[str, str]


@dataclass(slots=True)
class NormalizeResult:
    rows: list[NormalizedRow] = field(default_factory=list)
    rejected: Counter[str] = field(default_factory=Counter)
    mixed_sign_columns: tuple[str, ...] = ()
    dates_ambiguous: bool = False
    """تاريخ يحتمل القراءتين بلا دليل في عموده ولا اختيار من المطعم."""
    """أعمدة خصم فيها قيم موجبة وسالبة معًا: لا نعرف أيّ الإشارتين هي الخصم."""

    @property
    def rejected_total(self) -> int:
        return sum(self.rejected.values())


def _mixed_columns(
    rows: Sequence[Mapping[str, str]], column: Mapping[LineField, tuple[str, ...]]
) -> tuple[str, ...]:
    mixed: list[str] = []
    for name in MONEY_FIELDS:
        # المبيعات والإضافات أيضًا: «مبيعات -100» كانت تُرفض سطرًا سطرًا فتكبر المبيعات.
        if name in SIGNED_FIELDS:
            continue
        for source in column.get(name, ()):
            values = [v for v in (parse_money(row.get(source) or "") for row in rows) if v]
            if any(v < 0 for v in values) and any(v > 0 for v in values):
                mixed.append(source)
    return tuple(mixed)


def _negative_columns(
    rows: Sequence[Mapping[str, str]], column: Mapping[LineField, tuple[str, ...]]
) -> frozenset[str]:
    """أعمدة خصم تكتب كل قيمها بالسالب: إشارة الخصم لا قيمة سالبة.

    بعض الكشوف تكتب العمولة «-6.75» لأنها تُطرح. عمود كل قيمه غير الصفرية
    سالبة يُقرأ بقيمته المطلقة. وعمود مختلط الإشارة يبقى كما هو، فيُرفض سطره
    السالب: لا نعرف أيّ الإشارتين هي الخصم. والحكم لكل عمود لا لكل حقل، لأن
    الحقل قد يجمع أعمدة بإشارات مختلفة.
    """
    flipped: set[str] = set()
    for name in MONEY_FIELDS:
        if name in SIGNED_FIELDS or name in {LineField.gross_amount, LineField.merchant_credits}:
            continue
        for source in column.get(name, ()):
            values = [parse_money(row.get(source) or "") for row in rows]
            nonzero = [v for v in values if v]
            if nonzero and all(v < 0 for v in nonzero):
                flipped.add(source)
    return frozenset(flipped)


def normalize_rows(
    rows: Sequence[Mapping[str, str]],
    mapping: Mapping[str, ColumnRef],
    *,
    currency: str = "SAR",
    month_first: bool | None = None,
) -> NormalizeResult:
    """`mapping`: حقل معياري ← عمود، أو أعمدة تُجمع لحقول المبالغ. الحالة
    الغائبة من الربط تعني «مكتمل».

    كشف بلا عمود حالة هو في العادة كشف صرفٍ لطلبات مكتملة فقط، ولذلك الافتراض
    هنا «مكتمل» لا «غير معروف». والقواعد التي تحتاج الحالة تتخطى رغم ذلك لأن
    الحقل غير مربوط (`ChannelDataset.mapped_fields`).
    """
    result = NormalizeResult()
    column = {LineField(k): columns_of(v) for k, v in mapping.items()}

    def cell(row: Mapping[str, str], name: LineField) -> str:
        sources = column.get(name, ())
        return (row.get(sources[0]) or "") if sources else ""

    flipped = _negative_columns(rows, column)
    ordered_month_first, paid_month_first, result.dates_ambiguous = date_orders(
        [cell(row, LineField.ordered_at) for row in rows],
        [cell(row, LineField.paid_out_at) for row in rows],
        month_first,
    )
    result.mixed_sign_columns = _mixed_columns(rows, column)

    def amount(row: Mapping[str, str], name: LineField) -> Decimal | str | None:
        """مجموع أعمدة الحقل، أو مفتاح سبب الرفض. `None` إن خلت كلها."""
        total: Decimal | None = None
        for source in column.get(name, ()):
            raw = row.get(source) or ""
            value = parse_money(raw)
            if value is None:
                # «-» صفر محاسبي لا مبلغ غير مقروء: كان يرفض الطلب كله لبند واحد.
                if "".join(raw.split()).translate(_MARKS).lower() not in _BLANK_CELLS:
                    return "statements.reject.amount_unreadable"
                continue
            if source in flipped:
                value = -value
            if value < 0 and name not in SIGNED_FIELDS:
                return "statements.reject.amount_negative"
            total = value if total is None else total + value
        # الحد لكل عمود لا يكفي: مجموع أعمدة يتجاوز سعة القاعدة (تدقيق مستقل، M09).
        if total is not None and abs(total) >= MAX_AMOUNT:
            return "statements.reject.amount_unreadable"
        return total

    for index, row in enumerate(rows, start=2):  # السطر 1 هو الترويسة
        order_id = cell(row, LineField.external_order_id).strip()
        if not order_id:
            result.rejected["statements.reject.order_id_missing"] += 1
            continue
        ordered_at = parse_datetime(
            cell(row, LineField.ordered_at), month_first=ordered_month_first
        )
        if ordered_at is None:
            result.rejected["statements.reject.date_unreadable"] += 1
            continue
        amounts: dict[LineField, Money | None] = {}
        bad: str | None = None
        for name in MONEY_FIELDS:
            value = amount(row, name)
            if isinstance(value, str):
                bad = value
                break
            amounts[name] = None if value is None else Money(value, currency)
        if bad is not None:
            result.rejected[bad] += 1
            continue
        gross = amounts.get(LineField.gross_amount)
        if gross is None:
            result.rejected["statements.reject.gross_missing"] += 1
            continue
        paid_raw = cell(row, LineField.paid_out_at)
        # نص السبب حرٌّ وقد يحمل اسم العميل أو جواله، والقاعدة تحتاج وجوده لا
        # نصّه. يُحفظ وسم ثابت لا النص (تدقيق مستقل، H02).
        reason = REASON_GIVEN if cell(row, LineField.compensation_reason).strip() else None
        status = (
            parse_status(cell(row, LineField.status))
            if LineField.status in column
            else LineStatus.completed
        )
        line = ChannelLine(
            external_order_id=order_id[:64],
            ordered_at=ordered_at,
            status=status,
            gross_amount=gross,
            net_payout=amounts.get(LineField.net_payout),
            discount_restaurant_funded=amounts.get(LineField.discount_restaurant_funded),
            discount_platform_funded=amounts.get(LineField.discount_platform_funded),
            commission_amount=amounts.get(LineField.commission_amount),
            delivery_fee=amounts.get(LineField.delivery_fee),
            compensation_amount=amounts.get(LineField.compensation_amount),
            compensation_reason=reason,
            ads_fee=amounts.get(LineField.ads_fee),
            other_fees=amounts.get(LineField.other_fees),
            vat_amount=amounts.get(LineField.vat_amount),
            merchant_credits=amounts.get(LineField.merchant_credits),
            paid_out_at=(
                parse_datetime(paid_raw, month_first=paid_month_first) if paid_raw.strip() else None
            ),
        )
        # قائمة سماح لا منع: الأعمدة المربوطة وحدها. كشف أعمدة الهوية بالاسم
        # يفوته «ملاحظات» و«Customer» و«اسم السائق»، والوعد أن لا يُحفظ غير الأرقام.
        clean_raw = {
            source: row.get(source) or ""
            for field, sources in column.items()
            if field not in FREE_TEXT_FIELDS
            for source in sources
            if not is_identity_column(source)
        }
        result.rows.append(NormalizedRow(row_number=index, line=line, raw=clean_raw))
    return result
