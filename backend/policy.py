"""业务规则与定级口径。"""
from __future__ import annotations


class PolicyError(Exception):
    pass


GRADE_ORDER = ("特等", "一等", "合格", "等外")


def assert_colony_locked(colony: dict) -> None:
    if not colony.get("locked"):
        raise PolicyError("蜂群群势未锁定，禁止开摇蜜场次")


def assert_session_closed(session: dict) -> None:
    if not session.get("closed"):
        raise PolicyError("摇蜜场次未结场，禁止正式封桶")


def assert_fill_sealed(fill: dict) -> None:
    if not fill.get("sealed"):
        raise PolicyError("桶批未封存，禁止出具正式定级证")


def assert_formal_ticket(ticket: dict) -> None:
    if ticket.get("is_shadow") or ticket.get("status") != "正式":
        raise PolicyError("须绑定正式定级证方可出库扣余")


def grade_from_metrics(moisture_pct: float, brix: float) -> str:
    if moisture_pct <= 18.0 and brix >= 80.0:
        return "特等"
    if moisture_pct <= 19.5 and brix >= 78.0:
        return "一等"
    if moisture_pct <= 21.0 and brix >= 75.0:
        return "合格"
    return "等外"


def handbook_blocks() -> list[dict]:
    from backend.nectar_rules import HANDBOOK_EXTRA

    base = [
        {
            "title": "群势锁定",
            "body": "开摇前核对继箱框数与群势分，锁定后禁止改分。未锁场次入口保持拒写。",
        },
        {
            "title": "封桶与采样",
            "body": "结场后才能正式封桶。封桶主档与封桶边表须同一数据库事务双写，失败同败零脏增；缺边时齐套灯必须熄灭。折光仪空桩未接通时不得用缓存糖度顶替。",
        },
        {
            "title": "定级与出库",
            "body": "正式定级证绑定已封存桶批。出库扣余必须持合格正式证，禁止影子证顶替。",
        },
        {
            "title": "争用",
            "body": "封桶与定级写口使用互斥锁。落败会话只记痕迹，禁止继续写正式行。",
        },
    ]
    return base + list(HANDBOOK_EXTRA)


DOMAIN_BLURB = """
蜂场摇蜜封桶定级台用于记录蜂群锁定、摇蜜场次、蜜桶封存、折光采样、定级出证与冷库扣余。
主链路强调封存戳与正式证的账实一致，外置折光仪与湿度计保持空桩可联。
""".strip()
