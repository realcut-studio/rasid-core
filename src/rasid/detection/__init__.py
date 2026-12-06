"""محرك الكشف — نقيّ تمامًا: لا شبكة، لا قاعدة، لا ساعة.

يستورد `domain` و`core` فقط، ويفرض ذلك عقد `import-linter` («محرك الكشف بلا
I/O») وترتيب الطبقات معًا. النتيجة أن كل قاعدة تُختبر ببناء `Dataset` في
سطرين، وأن إعادة إنتاج رقم عمره شهور ممكنة بتمرير نفس المدخلات.
"""

from rasid.detection.dataset import (
    CouponRedemptionView,
    CouponView,
    Dataset,
    OrderDiscountView,
    OrderView,
    ProductView,
    RuleSettings,
    TransactionView,
    VariantView,
)
from rasid.detection.engine import ENGINE_VERSION, DetectionEngine, DetectionReport
from rasid.detection.finding import (
    ConfidenceRangeError,
    EstimateRangeError,
    Evidence,
    EvidenceRequiredError,
    EvidenceSumMismatchError,
    Finding,
    FormulaRequiredError,
    NegativeAmountError,
    RuleOutcome,
    RuleSkip,
)
from rasid.detection.rule import LeakRule
from rasid.detection.rules import DEFAULT_RULES

__all__ = [
    "DEFAULT_RULES",
    "ENGINE_VERSION",
    "ConfidenceRangeError",
    "CouponRedemptionView",
    "CouponView",
    "Dataset",
    "DetectionEngine",
    "DetectionReport",
    "EstimateRangeError",
    "Evidence",
    "EvidenceRequiredError",
    "EvidenceSumMismatchError",
    "Finding",
    "FormulaRequiredError",
    "LeakRule",
    "NegativeAmountError",
    "OrderDiscountView",
    "OrderView",
    "ProductView",
    "RuleOutcome",
    "RuleSettings",
    "RuleSkip",
    "TransactionView",
    "VariantView",
]
