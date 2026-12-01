"""申诉处理领域服务：案件独立存储，仲裁冻结场次并登记可重排关联。

读取时以案件表为准；旧的 ``modules.protest`` JSON 仅作为迁移兼容镜像与
迁移来源，继续由 ``/api/protest`` 系列接口读写。仲裁施加以幂等键去重，
实际冻结的场次记入 ``protest_slot_freeze``，迁移与重启都不会重复触发。
"""
from __future__ import annotations

from typing import Any

from app import protest_cases as cases
from app.services.base import BaseModuleService
from app.store import store


class ProtestService(BaseModuleService):
    MODULE = "protest"
    ENTITY = "申诉记录"
    OPERATION_TERM = "仲裁申诉"
    ACTION_HOLD = None
    LIST_FIELDS = ["申诉方", "争议场次", "申诉理由", "仲裁结果", "登记编号", "负责人", "生效版本", "备注说明", "赛区"]
    REQUIRED_FIELDS = ["申诉方", "争议场次", "申诉理由"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"仲裁申诉": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 兼容旧接口：读取仍接受原模块 id，写入仍保留原 JSON 镜像
    # ------------------------------------------------------------------
    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = self.case_rows()
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return self.find_case(entry_id)

    def case_rows(self) -> list[dict[str, Any]]:
        with store.case_read() as db:
            cases.ensure_schema(db)
            return cases.list_case_views(db)

    def find_case(self, entry_id: int | str) -> dict[str, Any] | None:
        with store.case_read() as db:
            cases.ensure_schema(db)
            case_no = cases.resolve_case_no(db, entry_id)
            return cases.case_view(db, case_no) if case_no else None

    def _mirror(self, rows: list[dict[str, Any]]) -> None:
        """把案件视图写回旧 JSON 模块。

        旧模块继续保留尚未迁移的旧案件，使迁移可继续；已在案件表建立原案号
        身份的案件以案件表为准，不再重复留在 JSON 里。合并后按 id 排序，
        旧接口按原模块 id 读取的顺序保持不变。
        """
        with store.edit(self.MODULE):
            legacy_rows = store.rows(self.MODULE)
            with store.case_read() as db:
                cases.ensure_schema(db)
                settled = [
                    cases.resolve_case_no(db, f"legacy:{row.get('id')}")
                    for row in legacy_rows
                ]
            merged = [
                {key: value for key, value in row.items() if key != "entry_id"}
                for row in rows
            ] + [
                {key: value for key, value in row.items() if key != "entry_id"}
                for row, settled_no in zip(legacy_rows, settled)
                if settled_no is None
            ]
            store.rows(self.MODULE)[:] = sorted(
                merged, key=lambda row: int(row.get("id") or 0)
            )

    def _sync_mirror(self) -> None:
        self._mirror(self.case_rows())

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
        # 镜像同步读取整张案件表：必须在该模块事务提交后再执行
        self._sync_mirror()
        return entry, missing

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        cross_error = self._cross_create_validate(values)
        if cross_error:
            return None, [cross_error]

        record: dict[str, Any] = {field: values.get(field) for field in self.LIST_FIELDS}
        record["status"] = self.STATUS_ORDER[0]
        record["pending"] = True
        record["abnormal"] = False
        legacy = store.cross_read("protest")
        floor = max((int(row.get("id") or 0) for row in legacy), default=0)
        reserved = [
            cases.desired_case_no(row, cases._int_or_none(row.get("id")))
            for row in legacy
        ]
        with store.case_edit() as db:
            cases.ensure_schema(db)
            label, _ = cases.create_case(
                db, record, source="intake", entry_floor=floor,
                reserved_labels=reserved,
            )
            entry = cases.case_view(db, label)
        if entry is None:
            return None, ["无法建立申诉案件"]
        return entry, []

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        match_name = (values.get("争议场次") or "").strip()
        if match_name:
            match_slots = store.cross_read("match_slot")
            match = next((m for m in match_slots if str(m.get("id", "")) == match_name
                         or m.get("所属赛项") == match_name), None)
            if match is None:
                return f"争议场次「{match_name}」不存在"

        # 校验申诉方代表队存在
        protester = (values.get("申诉方") or "").strip()
        if protester:
            rosters = store.cross_read("team_roster")
            roster = next((r for r in rosters if r.get("代表队名称") == protester), None)
            if roster is None:
                return f"申诉方「{protester}」不是已注册的代表队"
            if roster.get("status") != "已确认":
                return f"申诉方「{protester}」代表队名册尚未审核"

        return None

    # ------------------------------------------------------------------
    # 动作：仲裁只施加一次，并记录实际冻结的场次
    # ------------------------------------------------------------------
    def run_action(
        self,
        entry_id: int,
        action: str,
        *,
        request_id: str | None = None,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            entry, message = self._run_action(
                entry_id, action, request_id=request_id, values=values
            )
        # 镜像同步读取整张案件表：必须在该模块事务提交后再执行
        self._sync_mirror()
        return entry, message

    def _run_action(
        self,
        entry_id: int,
        action: str,
        *,
        request_id: str | None = None,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        with store.case_read() as db:
            cases.ensure_schema(db)
            case_no = cases.resolve_case_no(db, entry_id)
            entry = cases.case_view(db, case_no) if case_no else None
        if entry is None:
            # 迁移尚未轮到该案件：先按原案号就地迁移，保证仲裁接续到原争议
            entry = self._adopt_pending_case(entry_id, values)
            case_no = entry.get("case_no") if entry else None
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if values:
            # 仲裁请求到达时才补充的字段（例如仲裁结果）先并入案件
            entry.update(cases.canonical_payload(values))
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        cross_error = self._cross_action_validate(entry_id, action, entry)
        if cross_error:
            return None, cross_error
        old_status = entry.get("status")

        with store.case_edit() as db:
            view = cases.case_view(db, case_no)
            if view is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            status = target
            pending = target not in ("已确认", self.STATUS_ORDER[-1])
            abnormal = action in self.NEGATIVE_ACTIONS
            message = f"{self.ENTITY}已{action}"

            if values:
                cases.update_case(db, case_no, values)
                view = cases.case_view(db, case_no) or view
            if action == "仲裁申诉":
                applied, message = self._apply_arbitration(
                    db, case_no, view, request_id=request_id
                )
            if action != "仲裁申诉":
                self._persist(db, case_no, view, status=status,
                              pending=pending, abnormal=abnormal)
            else:
                cases.update_case(
                    db, case_no, None,
                    status=status, pending=pending, abnormal=abnormal,
                )
            entry = cases.case_view(db, case_no)

        self._cross_action_post(entry_id, action, entry, old_status)
        entry = self.find_case(case_no) or entry
        return entry, message

    def _adopt_pending_case(
        self, entry_id: int, values: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """迁移期间仲裁先到时，按原模块 id 把该案件导入案件表。"""
        with store.case_read() as db:
            cases.ensure_schema(db)
            if cases.resolve_case_no(db, f"legacy:{entry_id}") is not None:
                return None
        numeric = cases._int_or_none(entry_id)
        legacy = store.cross_read(self.MODULE)
        record = next(
            (
                row for row in legacy
                if cases._int_or_none(row.get("id")) == numeric
            ),
            None,
        ) if numeric is not None else next(
            (
                row for row in legacy
                if cases.desired_case_no(row, cases._int_or_none(row.get("id")))
                == str(entry_id).strip()
            ),
            None,
        )
        if record is None:
            return None
        if values:
            record = {**record, **cases.canonical_payload(values)}
        with store.case_edit() as db:
            cases.ensure_schema(db)
            result = cases.import_legacy_case(
                db, record, batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
                entry_floor=max(
                    (cases._int_or_none(row.get("id")) or 0 for row in legacy),
                    default=0,
                ),
            )
            label = result.get("case_no") or cases.resolve_case_no(db, entry_id)
            return cases.case_view(db, label) if label else None

    def _apply_arbitration(
        self,
        db,
        case_no: str,
        entry: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> tuple[bool, str]:
        """登记仲裁施加；重复请求不重复冻结，返回原结果。"""
        match_name = (entry.get("争议场次") or "").strip()
        arbitration = (entry.get("仲裁结果") or "").strip()
        claim = cases.claim_arbitration(
            db, case_no, "仲裁申诉", arbitration, request_id=request_id
        )
        if not claim["applied"]:
            return False, "该仲裁已办理，未重复施加场次冻结"
        marker = str(entry.get("id")) if entry.get("id") is not None else case_no
        if "申诉成立" in arbitration or "改判" in arbitration:
            return True, self._apply_freeze(db, case_no, match_name, marker, arbitration)
        if "申诉驳回" in arbitration or "维持" in arbitration:
            self._unfreeze_scores(match_name, marker, case_no)
            cases.release_freezes(db, case_no)
            return True, "仲裁申诉已确认，场次解冻"
        return True, "仲裁申诉已确认"

    def _apply_freeze(
        self,
        db,
        case_no: str,
        match_name: str,
        marker: str,
        arbitration: str,
    ) -> str:
        """施加冻结并登记实际冻结的场次；无场次可冻结时明确说明。"""
        slots_before = store.cross_read("match_slot")
        frozen = self._freeze_scores(match_name, marker, case_no)
        slots_after = store.cross_read("match_slot") or slots_before
        if frozen:
            cases.record_freeze(
                db, case_no, match_name, frozen, all_slots=slots_after,
                result=arbitration, source="arbitration",
            )
            return "仲裁申诉已确认并施加场次冻结"
        if cases.slot_for_match(None, match_name, slots_after) is not None:
            # 场次已处于撤回/待重排，未新施加冻结，但冻结归属仍登记在案件上
            cases.record_freeze(
                db, case_no, match_name, None, all_slots=slots_after,
                result=arbitration, source="arbitration",
            )
        return "仲裁申诉已确认，争议场次当前无可冻结的已确认场次"

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "仲裁申诉":
            match_name = (entry.get("争议场次") or "").strip()
            if match_name:
                match_slots = store.cross_read("match_slot")
                # 查找任意状态的场次（已确认或已撤回的都允许仲裁）
                any_match = next((m for m in match_slots
                                if m.get("所属赛项") == match_name), None)
                if any_match is None:
                    return f"争议场次「{match_name}」不存在"

            # 仲裁结果必填
            arbitration = (entry.get("仲裁结果") or "").strip()
            if not arbitration:
                return "仲裁申诉需填写仲裁结果"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        self._register_rearrangement(entry, action)

    def _register_rearrangement(self, entry: dict[str, Any], action: str) -> None:
        """仲裁实际冻结的场次登记为可重排关联，供场次编排对账。"""
        if action != "仲裁申诉" or entry is None:
            return
        with store.case_read() as db:
            cases.ensure_schema(db)
            freezes = cases.list_freezes(db, entry["case_no"])
            for freeze in freezes:
                slot_id = freeze["slot_id"]
                if slot_id is None:
                    slot_id = cases.slot_for_match(
                        db, freeze["match_name"], store.cross_read("match_slot")
                    )
                if slot_id is None:
                    continue
                cases.record_rearrangement(
                    db, entry["case_no"], int(slot_id),
                    freeze["match_name"], status="待重排", source="arbitration",
                )

    def _persist(self, db, case_no: str, values: dict[str, Any], *, status: str,
                 pending: bool, abnormal: bool) -> None:
        cases.update_case(
            db, case_no, values, status=status, pending=pending, abnormal=abnormal,
        )

    def _freeze_scores(
        self, match_name: str, marker: str, case_no: str
    ) -> list[int]:
        """冻结争议场次相关的场次与成绩，返回实际施加冻结的场次 id。"""
        frozen_slots: list[int] = []
        if not match_name:
            return frozen_slots
        with store.edit("match_slot"):
            match_slots = store.rows("match_slot")
            for m in match_slots:
                if m.get("所属赛项") == match_name and m.get("status") == "已确认":
                    m["status"] = "已撤回"
                    m["pending"] = False
                    m["abnormal"] = True
                    m["备注说明"] = f"申诉 {marker} 成立，场次待重排"
                    frozen_slots.append(int(m["id"]))

        with store.edit("score_entry"):
            score_entries = store.rows("score_entry")
            for se in score_entries:
                se_match = (se.get("对应场次") or "").strip()
                if se_match == match_name:
                    se["frozen_by_protest"] = marker
                    se["status"] = "已撤回"
                    se["abnormal"] = True
                    se["pending"] = False

        # 更新排名为异常
        with store.edit("ranking"):
            rankings = store.rows("ranking")
            for r in rankings:
                if (r.get("计算依据") or "").strip() == match_name:
                    r["abnormal"] = True
                    r["备注说明"] = f"申诉 {marker} 成立，排名待重算"
        return frozen_slots

    def _unfreeze_scores(
        self, match_name: str, marker: str, case_no: str
    ) -> None:
        """解冻：申诉驳回后恢复成绩和场次状态。"""
        if not match_name:
            return
        with store.edit("score_entry"):
            score_entries = store.rows("score_entry")
            for se in score_entries:
                se_match = (se.get("对应场次") or "").strip()
                if se_match == match_name and se.get("frozen_by_protest") == marker:
                    se.pop("frozen_by_protest", None)
                    se["status"] = "待确认"
                    se["abnormal"] = False
                    se["pending"] = True

        with store.edit("match_slot"):
            match_slots = store.rows("match_slot")
            for m in match_slots:
                if m.get("所属赛项") == match_name and m.get("status") == "已撤回":
                    m["status"] = "已确认"
                    m["abnormal"] = False
                    m["pending"] = False
                    m["备注说明"] = f"申诉 {marker} 驳回，场次已恢复"

        # 恢复排名为正常
        with store.edit("ranking"):
            rankings = store.rows("ranking")
            for r in rankings:
                if (r.get("计算依据") or "").strip() == match_name:
                    r["abnormal"] = False
                    r["备注说明"] = "申诉驳回，排名已恢复"