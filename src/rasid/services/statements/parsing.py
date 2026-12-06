"""قراءة ملف كشف مرفوع إلى ترويسة وصفوف نصية (المهمة X5).

النوع يُعرف من **بايتات الملف لا من امتداده**: XLSX ملف zip يبدأ بـ`PK\\x03\\x04`،
وما عداه يُعامل نصًا ويُرفض إن لم يكن UTF-8 أو Windows-1256 صالحًا. والملف
كله في الذاكرة ولا يُكتب على قرص، ولا يُحفظ بعد التحليل.
"""

from __future__ import annotations

import csv
import io
import itertools
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from defusedxml import ElementTree  # type: ignore[import-untyped]
from openpyxl import load_workbook

from rasid.services.statements.mapping import header_score

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 200
MAX_SCANNED_ROWS = MAX_ROWS * 2
"""صفوف Excel الفارغة تُتخطى ولا تُعد، فملف بملايين الصفوف الفارغة كان يُقرأ دقيقة."""
MAX_UNZIPPED_BYTES = 80 * 1024 * 1024
MAX_SHARED_STRINGS_BYTES = 20 * 1024 * 1024
"""openpyxl يحمّل جدول النصوص المشتركة كاملًا في الذاكرة حتى في وضع القراءة فقط:
ملف 176KB مضغوط استهلك 437MB. السقف يُفحص من فهرس zip قبل فتح المصنّف."""
MAX_ZIP_ENTRIES = 500
MAX_CONTENT_TYPES_BYTES = 1024 * 1024
SHARED_STRINGS_TYPE = "sharedStrings+xml"
MAX_SHEETS = 20
HEADER_SCAN_ROWS = 30
"""صف العناوين يُبحث عنه في أول هذه الصفوف من كل ورقة."""
ZIP_MAGIC = b"PK\x03\x04"
DELIMITERS = (",", ";", "\t", "|")


class StatementFileError(ValueError):
    """ملف لا يمكن قراءته. `key` مفتاح ترجمة يُعرض للمطعم."""

    def __init__(self, key: str, **details: str) -> None:
        super().__init__(key)
        self.key = key
        self.details = details


@dataclass(frozen=True, slots=True)
class ParsedFile:
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    unread_sheets: tuple[str, ...] = ()
    """أوراق غير فارغة غير ورقة الطلبات، كتعويضات هنقرستيشن."""


def parse_statement(content: bytes) -> ParsedFile:
    if not content:
        raise StatementFileError("statements.error.empty")
    if len(content) > MAX_BYTES:
        raise StatementFileError("statements.error.too_large", max_mb="10")
    unread: tuple[str, ...] = ()
    if content.startswith(ZIP_MAGIC):
        headers, rows, unread = _read_xlsx(content)
    else:
        headers, rows = _read_csv(_decode(content))
    if not headers:
        raise StatementFileError("statements.error.no_header")
    if not rows:
        raise StatementFileError("statements.error.no_rows")
    if len(rows) > MAX_ROWS:
        raise StatementFileError("statements.error.too_many_rows", max_rows=str(MAX_ROWS))
    return ParsedFile(headers=headers, rows=tuple(rows), unread_sheets=unread)


def _decode(content: bytes) -> str:
    # «Unicode Text» من Excel العربي UTF-16 ببادئة BOM (تدقيق Codex، M08).
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = content.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise StatementFileError("statements.error.unsupported_type") from exc
        if "\x00" in text:
            raise StatementFileError("statements.error.unsupported_type")
        return _lines(text)
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            break
        return _lines(text)
    raise StatementFileError("statements.error.unsupported_type")


def _lines(text: str) -> str:
    """نهايات أسطر موحّدة: CSV المحفوظ من Excel للماك يفصل بـCR وحده."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _delimiter(head: str) -> str | None:
    """الفاصل الذي يعطي أكثر الصفوف عرضًا واحدًا، مع احترام الاقتباس.

    عدّ المحارف الخام كان يختار الفاصلة من ملاحظة مقتبسة فيها فواصل كثيرة،
    فيصير الملف عمودًا واحدًا لا يُربط (فحص Codex 2026-11-07).
    """
    best: tuple[int, int] = (0, 0)
    chosen = None
    for delimiter in DELIMITERS:
        try:
            widths = [len(r) for r in csv.reader(io.StringIO(head), delimiter=delimiter) if any(r)]
        except csv.Error:
            continue
        wide = [w for w in widths if w > 1]
        if not wide:
            continue
        common = max(set(wide), key=wide.count)
        score = (wide.count(common), common)
        if score > best:
            best, chosen = score, delimiter
    return chosen


def _read_csv(text: str) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    delimiter = _delimiter("\n".join(text.splitlines()[:HEADER_SCAN_ROWS]))
    if delimiter is None:
        raise StatementFileError("statements.error.no_header")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        scanned = list(itertools.islice(reader, HEADER_SCAN_ROWS))
        # كل صف يُبنى قاموسًا بعرض الترويسة: 130KB بعشرين ألف عمود أخذت مئات
        # الميقابايت. Excel محدود بـ`max_col`؛ وCSV يُرفض قبل أي بناء.
        if any(len(record) > MAX_COLUMNS for record in scanned):
            raise StatementFileError("statements.error.too_many_columns", max=str(MAX_COLUMNS))
        index, _ = _pick_header(scanned)
        headers = _clean_headers(scanned[index]) if index < len(scanned) else ()
        records = itertools.chain(scanned[index + 1 :], reader)
        return headers, _rows(headers, records)
    except csv.Error as exc:
        raise StatementFileError("statements.error.unsupported_type") from exc


def _check_zip(content: bytes) -> None:
    """أحجام ما بعد فك الضغط من الفهرس، قبل أن يقرأ openpyxl بايتًا منها."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            parts = _shared_strings_parts(archive)
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise StatementFileError("statements.error.unsupported_type") from exc
    total = sum(entry.file_size for entry in entries)
    shared = sum(
        entry.file_size
        for entry in entries
        if entry.filename in parts or entry.filename.endswith("sharedStrings.xml")
    )
    if (
        len(entries) > MAX_ZIP_ENTRIES
        or total > MAX_UNZIPPED_BYTES
        or shared > MAX_SHARED_STRINGS_BYTES
    ):
        raise StatementFileError("statements.error.too_large", max_mb="10")


def _shared_strings_parts(archive: zipfile.ZipFile) -> set[str]:
    """أسماء أجزاء النصوص المشتركة كما يعرفها openpyxl: من نوع المحتوى لا الاسم.

    فحص الاسم وحده يتجاوزه ملف يسمّي الجزء `xl/strs.xml`.
    """
    try:
        info = archive.getinfo("[Content_Types].xml")
    except KeyError:
        return set()
    if info.file_size > MAX_CONTENT_TYPES_BYTES:
        raise StatementFileError("statements.error.too_large", max_mb="10")
    try:
        root = ElementTree.fromstring(archive.read(info))
    except Exception as exc:  # defusedxml يرمي أنواعًا عدة لملف غير سليم أو خبيث.
        raise StatementFileError("statements.error.unsupported_type") from exc
    return {
        (node.get("PartName") or "").lstrip("/")
        for node in root
        if (node.get("ContentType") or "").endswith(SHARED_STRINGS_TYPE)
    }


_SUMMARY_SHEETS = ("invoice", "billing", "summary")
"""أوراق تلخّص ما في ورقة الطلبات، كفاتورة كيتا: ليس فيها خصم غائب عن التقرير."""


def _is_summary(title: str) -> bool:
    return any(hint in title.lower() for hint in _SUMMARY_SHEETS)


def _read_xlsx(content: bytes) -> tuple[tuple[str, ...], list[dict[str, str]], tuple[str, ...]]:
    _check_zip(content)
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise StatementFileError("statements.error.unsupported_type") from exc
    try:
        # كشف هنقرستيشن أوراق عدة، وطلباته في «Commissionable GMV» لا الأولى.
        best: tuple[int, int, int] = (-1, 0, 0)  # (النقاط، الورقة، صف العناوين)
        filled: list[int] = []
        for number, sheet in enumerate(workbook.worksheets[:MAX_SHEETS]):
            # بُعد الورقة المعلن يقصّ الصفوف بصمت إن كان قديمًا: ملف يعلن A1:E3 كان
            # يُقرأ منه صفان من عشرة. `MAX_SCANNED_ROWS` يبقى الحد الفعلي.
            sheet.reset_dimensions()
            top = [
                [_cell(v) for v in record]
                for record in sheet.iter_rows(
                    values_only=True, max_row=HEADER_SCAN_ROWS, max_col=MAX_COLUMNS
                )
            ]
            # ورقة أولى فارغة كانت تفوز حين لا عناوين معروفة في أي ورقة.
            if not any(cell for record in top for cell in record):
                continue
            filled.append(number)
            index, score = _pick_header(top)
            if score > best[0]:
                best = (score, number, index)
        _, number, index = best
        sheet = workbook.worksheets[number]
        values = sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS, min_row=index + 1)
        headers = _clean_headers([_cell(v) for v in next(values, ())])
        records = ([_cell(v) for v in record] for record in values)
        rows = _rows(headers, records)
        titles = [workbook.worksheets[n].title for n in filled if n != number]
        unread = tuple(title for title in titles if not _is_summary(title))
    except StatementFileError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, SyntaxError) as exc:
        # تلف داخل الملف يظهر أثناء القراءة لا الفتح: ملف غير مقروء لا خطأ خادم.
        raise StatementFileError("statements.error.unsupported_type") from exc
    finally:
        workbook.close()
    _refuse_uncalculated(content, number, index)
    return headers, rows, unread


def _refuse_uncalculated(content: bytes, sheet_number: int, header_index: int) -> None:
    """معادلة بلا قيمة محفوظة تُقرأ خلية فارغة، فتصير عمولة صفرًا وخسارة كاذبة.

    يكتبها مولّد ملفات على خادم لم يحسبها؛ وما حُفظ من Excel يحمل قيمه.
    """
    # كل الصفوف، لا أولها: معادلة في الصف 33 كانت تمر عمولةً فارغة وخسارة مؤكدة كاذبة
    # (فحص Codex 2026-11-07).
    start = header_index + 2
    formulas = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    cached = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        pair = [book.worksheets[sheet_number] for book in (formulas, cached)]
        for sheet in pair:
            sheet.reset_dimensions()
        rows = (
            sheet.iter_rows(
                values_only=True,
                min_row=start,
                max_row=start + MAX_SCANNED_ROWS,
                max_col=MAX_COLUMNS,
            )
            for sheet in pair
        )
        for written, saved in zip(*rows, strict=False):
            for formula, value in zip(written, saved, strict=False):
                if isinstance(formula, str) and formula.startswith("=") and value is None:
                    raise StatementFileError("statements.error.formulas_not_calculated")
    finally:
        formulas.close()
        cached.close()


def _pick_header(records: list[list[str]]) -> tuple[int, int]:
    """صف العناوين: أكثر الصفوف الأولى مطابقةً لأسماء الحقول، وفيه رقم الطلب.

    ملف جاهز يبدأ بصف ملخص للفترة ثم جدول الطلبات، وكيتا قد يسبق عناوينها
    عنوانٌ للتقرير. ما لا يطابق شيئًا يعود لأول صف غير فارغ، فيربطه المطعم يدويًا.
    """
    first = next((i for i, row in enumerate(records) if any(c.strip() for c in row)), 0)
    best_index, best_score = first, 0
    for index, row in enumerate(records):
        score = header_score(row)
        if score > best_score:
            best_index, best_score = index, score
    return best_index, best_score


def _rows(headers: tuple[str, ...], records: Iterable[list[str]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for scanned, record in enumerate(records, start=1):
        if scanned > MAX_SCANNED_ROWS:
            raise StatementFileError("statements.error.too_many_rows", max_rows=str(MAX_ROWS))
        if not any(cell.strip() for cell in record):
            continue
        rows.append(
            {headers[i]: (record[i] if i < len(record) else "") for i in range(len(headers))}
        )
        if len(rows) > MAX_ROWS:
            break
    return rows


def _cell(value: object) -> str:
    """خلية Excel إلى نص بلا فقد دقة: الأرقام تُكتب كما خُزّنت، لا عبر float معروض."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        # رقم طلب مخزَّن عددًا عشريًا: «123.0» لا تطابق «123» في كشف CSV.
        return str(int(value))
    if isinstance(value, float):
        # openpyxl يعيد float للأرقام؛ repr يعطي أقصر تمثيل يعود للقيمة نفسها.
        return format(Decimal(repr(value)), "f")
    return str(value).strip()


def _clean_headers(raw: list[str]) -> tuple[str, ...]:
    """ترويسة بلا فراغات طرفية، وبلا تكرار: العمود المكرر يأخذ لاحقة رقمية."""
    seen: dict[str, int] = {}
    cleaned: list[str] = []
    for index, header in enumerate(raw):
        name = (header or "").strip().lstrip("﻿") or f"column_{index + 1}"
        base = name
        while name in seen:
            # «Fee» و«Fee» و«Fee (2)»: اللاحقة قد تطابق عمودًا موجودًا فيضيع واحد.
            seen[base] += 1
            name = f"{base} ({seen[base]})"
        seen[name] = 1
        cleaned.append(name)
    while cleaned and cleaned[-1].startswith("column_"):
        cleaned.pop()
    return tuple(cleaned)
