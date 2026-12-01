"""场次编排领域服务：发布赛程时校验场地和裁判可用性，防止同一时段重复编排。"""
from __future__ import annotations

from typing import Any

from app import protest_cases as cases
from app.services.base import BaseModuleService
from app.store import store


def is_released(entry: dict[str, Any]) -> bool:
    """场次已由编排重新发布/恢复，且不再处于申诉冻结提示。"""
    return (
        entry.get("status") == "已确认"
        and not entry.get("abnormal")
        and "仲裁冻结" not in str(entry.get("备注说明") or "")
    )


class MatchSlotService(BaseModuleService):
    MODULE = "match_slot"
    ENTITY = "场次"
    OPERATION_TERM = "发布赛程"
    ACTION_HOLD = None
    LIST_FIELDS = ["所属赛项", "比赛时间", "对阵双方", "裁判安排", "场地名称", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["所属赛项", "比赛时间", "对阵双方"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布赛程": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        event_name = (values.get("所属赛项") or "").strip()
        if event_name:
            events = store.cross_read("sport_event")
            event = next((e for e in events if e.get("项目名称") == event_name), None)
            if event is None:
                return f"所属赛项「{event_name}」不在比赛项目列表中"
            if event.get("status") != "已确认":
                return f"所属赛项「{event_name}」尚未确认，无法编排场次"

        # 校验时间段格式
        time_str = (values.get("比赛时间") or "").strip()
        if time_str and not self._validate_time_format(time_str):
            return f"比赛时间「{time_str}」格式不正确（建议格式：YYYY-MM-DD 或 YYYY-MM-DD HH:MM）"

        # 校验场地与时间是否已有冲突
        venue_name = (values.get("场地名称") or "").strip()
        if venue_name and time_str:
            conflicts = store.find_slots_by_time(None, time_str)
            for c in conflicts:
                c_venue = (c.get("场地名称") or "").strip()
                if c_venue == venue_name and c.get("status") == "已确认":
                    return f"场地「{venue_name}」在时段「{time_str}」已被场次 {c['id']} 占用"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "发布赛程":
            # 0. 迁移仲裁施加的场次冻结：未解除前不允许再发布该场次
            with store.case_read() as db:
                cases.ensure_schema(db)
                freezes = cases.freezes_for_slot(
                    db, entry_id, (entry.get("所属赛项") or "").strip()
                )
                pending = [
                    link for link in cases.rearrangement_for_slot(db, entry_id)
                    if link["status"] == "待重排"
                ]
            if freezes and not pending and not is_released(entry):
                case_nos = "、".join(sorted({f["case_no"] for f in freezes}))
                return (
                    f"场次 {entry_id} 受申诉案件 {case_nos} 仲裁冻结，"
                    "需先完成重排或解除冻结"
                )
            # 1. Check sport_event confirmed
            event_name = (entry.get("所属赛项") or "").strip()
            if event_name:
                events = store.cross_read("sport_event")
                event = next((e for e in events if e.get("项目名称") == event_name), None)
                if event is None:
                    return f"所属赛项「{event_name}」不在比赛项目列表中"
                if event.get("status") != "已确认":
                    return f"所属赛项「{event_name}」尚未确认，无法发布赛程"

            # 2. Check venue availability via store method
            venue_name = (entry.get("场地名称") or "").strip()
            time_slot = (entry.get("比赛时间") or "").strip()
            if venue_name and time_slot:
                ok, msg = store.check_venue_availability(venue_name, time_slot, entry_id)
                if not ok:
                    return f"场地冲突：{msg}"

            # 3. Check referee availability
            referee_name = (entry.get("裁判安排") or "").strip()
            if referee_name and time_slot and event_name:
                ok, msg = store.check_referee_availability(
                    referee_name, time_slot, event_name, entry_id
                )
                if not ok:
                    return f"裁判冲突：{msg}"

            # 4. Check equipment readiness for the venue
            if venue_name:
                equipments = store.cross_read("equipment")
                related_equipment = [
                    e for e in equipments
                    if (event_name in str(e.get("负责人员", "") or "")
                        or event_name in str(e.get("器材名称", "") or "")
                        or venue_name in str(e.get("负责人员", "") or ""))
                ]
                if related_equipment:
                    ok, not_ready = store.check_equipment_ready(
                        [e["器材名称"] for e in related_equipment]
                    )
                    if not ok:
                        return f"器材未就绪：{'; '.join(not_ready)}"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        if action == "发布赛程":
            self._settle_rearrangement(entry_id, entry, old_status)
            # Trigger timeline snapshot update
            timeline_nodes = list(store.rows("timeline"))
            event_name = (entry.get("所属赛项") or "").strip()
            for node in timeline_nodes:
                if (node.get("关联场次") or "").strip() == event_name:
                    if node.get("status") == "草稿":
                        node["status"] = "待确认"
                        node["pending"] = True

    def _settle_rearrangement(
        self, entry_id: int, entry: dict[str, Any], old_status: str
    ) -> None:
        """场次再发布后，把可重排关联标记为已办，并记录一次尝试。"""
        with store.case_read() as db:
            cases.ensure_schema(db)
            links = cases.rearrangement_for_slot(db, entry_id)
            if not links:
                return
            for link in links:
                if link["status"] == "待重排":
                    cases.note_rearrangement_attempt(db, link["case_no"], entry_id)
                    cases.mark_rearrangement(db, link["case_no"], entry_id, "已重排")

    @staticmethod
    def _validate_time_format(time_str: str) -> bool:
        """简单校验时间段格式。"""
        import re
        patterns = [
            r'^\d{4}-\d{2}-\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$',
            r'^\d{4}/\d{2}/\d{2}$',
        ]
        return any(re.match(p, time_str) for p in patterns)