"""شجرة الأخطاء.

لكل خطأ **رمز ثابت** لا يتغيّر أبدًا — الواجهة تترجمه، والدعم يبحث به.
الرسائل هنا للمطوّرين والسجلات فقط؛ **لا نص عربي يُعرض للمستخدم من هنا**،
لأن الترجمة مسؤولية الواجهة (`docs/api.md`).
"""

from __future__ import annotations

from typing import Any


class RasidError(Exception):
    """جذر كل أخطاء المشروع."""

    code = "internal_error"
    status = 500
    """رمز HTTP المقابل. لا يظهر منه للمستخدم أثر مكدّس."""

    def __init__(self, detail: str = "", **context: Any) -> None:
        super().__init__(detail or self.code)
        self.detail = detail
        self.context = context

    def to_payload(self, request_id: str) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message_key": f"errors.{self.code}",
                "request_id": request_id,
                # السياق التشخيصي قد يحمل مفاتيح داخلية أو معرّفات رقمية.
                # يذهب كاملًا إلى السجلّ، أما العميل فلا يرى إلا ما أعلنته
                # فئة الخطأ صراحةً عبر `public_context`.
                "details": self.public_context(),
            }
        }

    def public_context(self) -> dict[str, Any]:
        return {}


# ── المدخلات والصلاحيات ─────────────────────────────────────────────
class ValidationFailedError(RasidError):
    code = "validation_failed"
    status = 422


class NotAuthenticatedError(RasidError):
    code = "not_authenticated"
    status = 401


class CsrfFailedError(RasidError):
    code = "csrf_failed"
    status = 403


class PayloadTooLargeError(RasidError):
    """جسم طلب يتجاوز سقفه، يُرفض قبل قراءته وتحليله."""

    code = "payload_too_large"
    status = 413


class InsufficientRoleError(RasidError):
    """رتبة العضو دون المطلوب.

    ٤٠٣ لا ٤٠٤ عمدًا، بخلاف عبور المستأجرين: العضو يعلم أصلًا أن المورد
    موجود في مستأجره، فإخفاؤه يُربكه بلا أن يمنع تسريبًا. ويحمل الخطأ
    الرتبة المطلوبة فتعرض الواجهة سببًا دقيقًا.
    """

    code = "insufficient_role"
    status = 403

    def __init__(self, *, required: str, actual: str) -> None:
        super().__init__("insufficient role", required_role=required, actual_role=actual)

    def public_context(self) -> dict[str, Any]:
        return {"required_role": self.context["required_role"]}


class AccountOwnershipRequiredError(RasidError):
    code = "account_ownership_required"
    status = 409


class NotFoundError(RasidError):
    """يُستخدم أيضًا لمورد مملوك لمستأجر آخر.

    لا نعيد ٤٠٣ في تلك الحالة: تأكيد وجود المورد بحد ذاته تسريب معلومة
    (`docs/security.md` T-4).
    """

    code = "not_found"
    status = 404


class RateLimitedError(RasidError):
    code = "rate_limited"
    status = 429

    def public_context(self) -> dict[str, Any]:
        return {
            "limit": self.context.get("limit"),
            "reset_seconds": self.context.get("reset_seconds"),
        }


# ── الاستحقاقات ─────────────────────────────────────────────────────
class EntitlementDeniedError(RasidError):
    """الرفض يحمل سببه ومتطلبه، فتعرض الواجهة دعوة ترقية دقيقة."""

    code = "entitlement_denied"
    status = 403

    def __init__(self, reason_key: str, required_plan: str = "") -> None:
        super().__init__(reason_key, reason_key=reason_key, required_plan=required_plan)

    def public_context(self) -> dict[str, Any]:
        return {
            "reason_key": self.context["reason_key"],
            "required_plan": self.context["required_plan"],
        }


# ── التكامل ─────────────────────────────────────────────────────────
class StoreSeatOccupiedError(EntitlementDeniedError):
    """A single-store plan is full; uninstalling the old store releases its seat."""

    code = "store_seat_occupied"


class ConnectorError(RasidError):
    code = "connector_error"
    status = 502


class UpstreamRateLimitedError(ConnectorError):
    code = "upstream_rate_limited"


class UpstreamNotFoundError(ConnectorError):
    """المنصة تقول إن المورد غير موجود (404/410) — لن يتغيّر بالإعادة."""

    code = "upstream_not_found"


class CredentialsRejectedError(ConnectorError):
    """التوكن مرفوض — يحتاج تجديدًا أو إعادة تركيب."""

    code = "credentials_rejected"


class BillingUnavailableError(RasidError):
    """صفحة التطبيق في متجر المنصة غير مضبوطة بعد (`SALLA_APP_STORE_URL`).

    كان المسار يعيد رابطًا فارغًا، فتسقط الواجهة بـ`Invalid URL` عند التحويل
    وترى المالكة صفحة «تعطّلت». الرابط لا يوجد قبل نشر التطبيق في المنصة.
    """

    code = "billing_unavailable"
    status = 503


class StoreClaimConflictError(RasidError):
    """توجد مطالبة حيّة لنفس merchant داخل المستأجر."""

    code = "store_claim_conflict"
    status = 409


class StoreClaimEmailUnverifiedError(RasidError):
    """لا نربط توكن متجر بحساب لم يثبت ملكية بريده بعد."""

    code = "store_claim_email_unverified"
    status = 403


class StoreLinkInvalidError(RasidError):
    """رابط ربط لا نعرفه. لا نفرّق بين مزوَّر ومحذوف: كلاهما لا يربط شيئًا."""

    code = "store_link_invalid"
    status = 404


class StoreLinkExpiredError(RasidError):
    """انتهت مدة رابط الربط (24 ساعة). يُطلب رابطٌ جديد إلى البريد نفسه."""

    code = "store_link_expired"
    status = 410


class StoreLinkClosedError(RasidError):
    """الطلب أُغلق: قُبل، أو أبطله تفويض أحدث، أو أُلغي التثبيت في المنصة."""

    code = "store_link_closed"
    status = 409


class StoreLinkHeldError(RasidError):
    """المتجر مربوط بحساب آخر في راصد — لا نقل تلقائي، والحسم عبر الدعم."""

    code = "store_link_held"
    status = 409


class StoreLinkApplyError(RasidError):
    """قُبل الطلب لكن تطبيق التفويض لم يكتمل — تُتراجع المعاملة ويبقى الطلب حيًّا."""

    code = "store_link_apply_failed"
    status = 502


class StoreLinkResendLimitedError(RasidError):
    """إعادة الإرسال محدودة: عشر دقائق بين رسالتين، وخمس رسائل للطلب."""

    code = "store_link_resend_limited"
    status = 429


class WebhookRejectedError(RasidError):
    """توقيع غير صالح، أو نافذة زمنية منتهية، أو استراتيجية غير مضبوطة."""

    code = "webhook_rejected"
    status = 401


class PayloadUnparseableError(RasidError):
    """الحمولة لا تطابق المخطط.

    **لا يُعاد المحاولة عليها** — تُوسم وتنتظر إصلاح المحلّل ثم إعادة تشغيل
    يدوية. الحمولة الخام محفوظة، فلا شيء يضيع.
    """

    code = "payload_unparseable"
    status = 422


# ── الكشف ───────────────────────────────────────────────────────────
class RuleSkippedError(RasidError):
    """قاعدة لم تعمل لنقص قدرة.

    ليست فشلًا: النقص المعلن أصدق من رقم ناقص صامت، ويظهر للتاجر في
    صفحة «ما لا نراه».
    """

    code = "rule_skipped"
    status = 200
