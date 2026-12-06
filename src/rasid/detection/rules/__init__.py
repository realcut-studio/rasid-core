"""سجل القواعد.

`DEFAULT_RULES` هو **الترتيب المرجعي** للقواعد. ثابت لا مشتقّ من اكتشاف
تلقائي: المسح الآلي للوحدات يجعل ترتيب التشغيل تابعًا لترتيب نظام الملفات،
فيختلف بين جهاز وآخر — ويكسر شرط «نفس المدخلات ⇒ نفس المخرجات».
"""

from rasid.detection.rule import LeakRule
from rasid.detection.rules.coupons import (
    CouponLimitBreachRule,
    EarlyCouponUseRule,
    ExpiredCouponUseRule,
    InferredDiscountCostRule,
    OpenCouponRule,
)
from rasid.detection.rules.payments import FailedPaymentRule
from rasid.detection.rules.stock import NegativeStockRule, OutOfStockLossRule

DEFAULT_RULES: tuple[LeakRule, ...] = (
    ExpiredCouponUseRule(),
    EarlyCouponUseRule(),
    CouponLimitBreachRule(),
    InferredDiscountCostRule(),
    OpenCouponRule(),
    NegativeStockRule(),
    OutOfStockLossRule(),
    FailedPaymentRule(),
)

__all__ = [
    "DEFAULT_RULES",
    "CouponLimitBreachRule",
    "EarlyCouponUseRule",
    "ExpiredCouponUseRule",
    "FailedPaymentRule",
    "InferredDiscountCostRule",
    "NegativeStockRule",
    "OpenCouponRule",
    "OutOfStockLossRule",
]
