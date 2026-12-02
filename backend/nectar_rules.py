"""蜜样口径与场区辅助表（蜂业专用，非窑炉/捻绳/矿样逻辑）。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FloralBand:
    code: str
    name: str
    moisture_cap: float
    brix_floor: float
    note: str


FLORAL_BANDS: tuple[FloralBand, ...] = (
    FloralBand("JT", "荆条", 18.5, 79.0, "华北春夏主流蜜源"),
    FloralBand("YH", "洋槐", 18.0, 80.0, "易结晶，需低温缓贮"),
    FloralBand("LY", "龙眼", 19.0, 78.5, "华南晚春"),
    FloralBand("ZS", "枣花", 19.5, 77.5, "糖度高但易偏色"),
    FloralBand("BH", "百花", 20.0, 76.0, "混源，定级从严"),
)


YARD_ZONES = (
    {"code": "东坡荆条区", "altitude_m": 420, "risk": "午后日晒升温"},
    {"code": "西沟洋槐区", "altitude_m": 510, "risk": "晨雾湿度偏高"},
    {"code": "南滩葵花区", "altitude_m": 380, "risk": "风沙带入杂质"},
    {"code": "北岭野桂区", "altitude_m": 640, "risk": "昼夜温差大"},
)


GRADE_MATRIX = (
    # moisture_max, brix_min, label
    (18.0, 80.0, "特等"),
    (19.5, 78.0, "一等"),
    (21.0, 75.0, "合格"),
)


def classify(moisture_pct: float, brix: float) -> str:
    for moisture_max, brix_min, label in GRADE_MATRIX:
        if moisture_pct <= moisture_max and brix >= brix_min:
            return label
    return "等外"


def floral_hint(code: str) -> FloralBand | None:
    for band in FLORAL_BANDS:
        if band.code == code:
            return band
    return None


def zone_risk(zone_name: str) -> str:
    for z in YARD_ZONES:
        if z["code"] == zone_name:
            return z["risk"]
    return "未登记场区"


def suggest_cold_slot(drum_code: str, floral_code: str) -> str:
    """按蜜源与桶号建议冷位前缀，仅作场台提示。"""
    prefix = {
        "JT": "C-JT",
        "YH": "C-YH",
        "LY": "C-LY",
        "ZS": "C-ZS",
        "BH": "C-BH",
    }.get(floral_code, "C-XX")
    tail = "".join(ch for ch in drum_code if ch.isdigit())[-2:] or "00"
    return f"{prefix}-{tail}"


def residual_after_cuts(capacity_kg: float, fills: list[float], cuts: list[float]) -> float:
    filled = sum(fills)
    cut = sum(cuts)
    return max(0.0, min(capacity_kg, filled) - cut)


def explain_grade(moisture_pct: float, brix: float) -> dict:
    label = classify(moisture_pct, brix)
    reasons = []
    if moisture_pct > 21.0:
        reasons.append("水分超合格上限")
    elif moisture_pct > 19.5:
        reasons.append("水分仅达合格带")
    elif moisture_pct > 18.0:
        reasons.append("水分未进特等带")
    else:
        reasons.append("水分进入特等带")
    if brix < 75.0:
        reasons.append("糖度低于合格门槛")
    elif brix < 78.0:
        reasons.append("糖度处于合格带")
    elif brix < 80.0:
        reasons.append("糖度未进特等带")
    else:
        reasons.append("糖度进入特等带")
    return {"grade": label, "reasons": reasons}


HANDBOOK_EXTRA = [
    {
        "title": "蜜源对照",
        "body": "荆条与洋槐水分上限更严；百花混源一律按合格带从严复核。",
    },
    {
        "title": "冷位建议",
        "body": "洋槐蜜优先落低温缓贮位；枣花与百花避免与特等桶同层叠放。",
    },
    {
        "title": "扣余核对",
        "body": "出库扣余不得超过桶内余量，且必须持正式非等外证。",
    },
]
