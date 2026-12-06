"""نوع كل عمود في الكشف، لتعرض قائمة الربط لكل حقل ما يصلح له فقط.

الأعمدة تُعرف من اسمها ومن قيمها معًا. والنوع للعرض لا للتحقق: المطعم يستطيع
طلب كل الأعمدة إن أخطأ التصنيف.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from rasid.services.statements.mapping import is_identity_column, normalize_header
from rasid.services.statements.normalize import parse_datetime, parse_money

KIND_ROWS = 200
"""عيّنة القيم: يكفي أول الملف، وملف من 50 ألف سطر لا يُفحص كله عند المعاينة."""

_DESCRIPTIVE = (
    "branch",
    "store",
    "brand",
    "shop",
    "restaurant name",
    "فرع",
    "payment type",
    "payment method",
    "طريقة الدفع",
    "transaction type",
    # طريقة دفع العميل لا خصم من المطعم.
    "cc amount",
    "card amount",
    "cash amount",
    "wallet",
    "transmitter",
)
_DATE_NAMES = ("date", "time", " day", "createdat", "settledat", "تاريخ", "وقت")
_ID_WORDS = frozenset({"id", "no", "number", "#", "reference", "orderid", "order"})
_AMOUNT_WORDS = frozenset({"amount", "total", "value"})


def _names_an_id(name: str) -> bool:
    words = set(name.split())
    if words & _ID_WORDS and not words & _AMOUNT_WORDS:
        return True
    return "رقم" in name or "معرف" in name or name == "الطلب"


def _kind(name: str, values: Sequence[str]) -> str:
    if any(hint in name for hint in _DESCRIPTIVE):
        return "other"
    if not values:
        return "date" if any(hint in name for hint in _DATE_NAMES) else "other"
    if all(parse_datetime(value) is not None for value in values):
        return "date"
    if _names_an_id(name):
        return "id"
    return "money" if all(parse_money(value) is not None for value in values) else "text"


def column_kinds(headers: Iterable[str], rows: Sequence[Mapping[str, str]]) -> dict[str, str]:
    """عمود ← `id` أو `date` أو `money` أو `text` أو `other` (لا يصلح لأي حقل)."""
    kinds: dict[str, str] = {}
    for header in headers:
        if is_identity_column(header):
            continue
        values = [v for row in rows[:KIND_ROWS] if (v := str(row.get(header, "")).strip())]
        kinds[header] = _kind(normalize_header(header), values)
    return kinds
