"""كشف مستحقات تطبيقات التوصيل للمطاعم. نقي: بلا قاعدة بيانات ولا شبكة ولا ساعة."""

from rasid.detection.restaurants.dataset import (
    ChannelContract,
    ChannelDataset,
    ChannelLine,
    LineField,
    LineStatus,
)
from rasid.detection.restaurants.profitability import ChannelProfitability, channel_profitability
from rasid.detection.restaurants.rules import RESTAURANT_RULES, evaluate_channel

__all__ = [
    "RESTAURANT_RULES",
    "ChannelContract",
    "ChannelDataset",
    "ChannelLine",
    "ChannelProfitability",
    "LineField",
    "LineStatus",
    "channel_profitability",
    "evaluate_channel",
]
