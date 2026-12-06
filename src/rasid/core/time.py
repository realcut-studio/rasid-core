"""الوقت — الوحدة الوحيدة في المشروع المسموح لها بقراءة الساعة.

سببان:
1. السوق سعودي (UTC+3). التواريخ الساذجة تنزاح ثلاث ساعات، فينقلب حكم
   «استُخدم الكوبون بعد انتهائه» عند حدود منتصف الليل. هذا خطأ صحّة لا تنسيق.
2. محرك الكشف يجب أن يكون دالة نقية: نفس المدخلات تعطي نفس المخرجات إلى الأبد.
   قراءة الساعة داخله تجعل إعادة إنتاج رقم قديم مستحيلة. لذلك الزمن المرجعي
   يُمرَّر إليه في `Dataset.as_of` ولا يُقرأ من النظام.

كل ما عدا هذه الوحدة يستدعي `now()` — و`ruff` مضبوط ليرفض `datetime.utcnow()`
و`datetime.now()` في بقية المشروع.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

RIYADH_TZ_NAME = "Asia/Riyadh"
"""اسم المنطقة نصًّا — لـ Postgres وحدها (`timezone(:name, ts)`).

مصدرٌ واحد للاسم لا اثنان: `ZoneInfo` أدناه مبنيّ منه، فلا ينحرف تجميعٌ
يومي في القاعدة عن عرضٍ في بايثون بعد تعديل أحدهما.
"""

RIYADH: tzinfo = ZoneInfo(RIYADH_TZ_NAME)
"""المنطقة الزمنية للعرض. التخزين دائمًا UTC."""


def now() -> datetime:
    """اللحظة الحالية، واعية بالمنطقة الزمنية، بتوقيت UTC."""
    return datetime.now(UTC)


def ensure_aware(value: datetime, assume: tzinfo = UTC) -> datetime:
    """يضمن أن التاريخ يحمل منطقة زمنية.

    البيانات الخارجية تصل أحيانًا بلا منطقة. نفترض `assume` صراحةً بدل أن
    نمرّر تاريخًا ساذجًا إلى حساب مالي.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=assume)
    return value.astimezone(UTC)


def to_riyadh(value: datetime) -> datetime:
    """للعرض والتقارير فقط — لا يُستخدم في أي حساب."""
    return ensure_aware(value).astimezone(RIYADH)


def riyadh_day_bounds(value: datetime) -> tuple[datetime, datetime]:
    """بداية ونهاية اليوم بتوقيت الرياض، معادتين بـ UTC.

    «طلبات اليوم» بالنسبة للتاجر تعني يومه هو، لا يوم UTC.
    """
    local = to_riyadh(value)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def is_stale(value: datetime, max_age: timedelta, *, reference: datetime | None = None) -> bool:
    """هل مضى على هذه اللحظة أكثر من `max_age`؟

    يُستخدم في نافذة قبول الويبهوك — الحدث الأقدم من النافذة يُرفض لمنع
    إعادة التشغيل (`docs/security.md` T-2).
    """
    ref = reference or now()
    return ensure_aware(value) < ref - max_age
