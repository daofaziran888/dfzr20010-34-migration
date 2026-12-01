"""申诉案件迁移与仲裁接续的业务测试。"""
from __future__ import annotations

import importlib
import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


def _reload_app(db_path: str):
    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]
    import app.store as mod_store
    mod_store.store = mod_store.Store()
    for name in [
        "athlete", "award", "certificate", "contingency", "equipment",
        "legacy", "match_slot", "media_broadcast", "protest", "ranking",
        "referee", "score_entry", "sport_event", "summary", "team_roster",
        "timeline", "venue_plan", "volunteer",
    ]:
        importlib.reload(importlib.import_module(f"app.services.{name}"))
    importlib.reload(importlib.import_module("app.services"))
    import app.protest_cases as cases
    return mod_store.store, cases


@pytest.fixture
def case_store(tmp_path):
    db_path = str(tmp_path / "cases.sqlite3")
    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        store, cases = _reload_app(db_path)
        yield store, cases


class TestCaseMigration:

    def _backfill(self, store, cases, stop_after=None, limit=None):
        with store.case_edit() as db:
            return cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18",
                stop_after=stop_after, limit=limit,
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )

    def test_case_rows_keep_legacy_identity(self, case_store):
        store, cases = case_store
        result = self._backfill(store, cases)
        assert result["status"] == cases.READY
        with store.case_read() as db:
            rows = cases.list_case_views(db)
        assert [row["case_no"] for row in rows] == ["PROT-0001", "PROT-0002", "PROT-0003"]
        assert [row["id"] for row in rows] == [1, 2, 3]
        by_no = {row["case_no"]: row for row in rows}
        assert by_no["PROT-0002"]["申诉方"] == "上海队"
        assert by_no["PROT-0002"]["争议场次"] == "男子100米"

    def test_resume_does_not_copy_or_duplicate(self, case_store):
        store, cases = case_store
        assert self._backfill(store, cases, stop_after=1)["status"] == cases.INTERRUPTED
        assert self._backfill(store, cases, stop_after=1)["status"] == cases.INTERRUPTED
        assert self._backfill(store, cases)["status"] == cases.READY
        with store.case_read() as db:
            assert db.execute("SELECT COUNT(*) FROM protest_case").fetchone()[0] == 3
            assert db.execute(
                "SELECT COUNT(*) FROM protest_case_alias WHERE alias LIKE 'legacy:%'"
            ).fetchone()[0] == 3
            overview = cases.migration_overview(db)
        assert overview["by_status"] == {cases.READY: 3}
        assert overview["inserted_by_arbitration"] == 0

    def test_intake_during_migration_does_not_take_legacy_case_no(self, case_store):
        store, cases = case_store
        self._backfill(store, cases, stop_after=2)
        from app.services.protest import ProtestService
        service = ProtestService()
        first, _ = service.create_entry({
            "申诉方": "北京队", "争议场次": "女子跳远",
            "申诉理由": "风速仪故障", "赛区": "华东",
        })
        second, _ = service.create_entry({
            "申诉方": "上海队", "争议场次": "男子100米",
            "申诉理由": "发令枪故障", "赛区": "华南",
        })
        assert first["case_no"] not in {"PROT-0001", "PROT-0002", "PROT-0003"}
        assert second["case_no"] not in {"PROT-0001", "PROT-0002", "PROT-0003"}
        assert first["id"] > 3 and second["id"] > 3
        assert self._backfill(store, cases)["status"] == cases.READY
        with store.case_read() as db:
            by_no = {row["case_no"]: row for row in cases.list_case_views(db)}
        assert by_no["PROT-0003"]["legacy_id"] == 3
        assert by_no["PROT-0003"]["申诉方"] == "广州队"
        assert first["case_no"] in by_no and by_no[first["case_no"]]["zone"] == "华东"

    def test_legacy_read_uses_original_case_no_and_id(self, case_store):
        store, cases = case_store
        self._backfill(store, cases)
        from app.services.protest import ProtestService
        service = ProtestService()
        assert service.get_entry(2)["case_no"] == "PROT-0002"
        assert service.find_case("PROT-0002")["申诉方"] == "上海队"
        assert store.cross_read("protest")[1]["登记编号"] == "PROT-0002"


class TestArbitrationContinuation:

    def _confirmed_slot(self, store):
        from app.services.match_slot import MatchSlotService
        service = MatchSlotService()
        slot, _ = service.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01",
            "对阵双方": "仲裁接续组", "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert service.run_action(slot["id"], "发布赛程")[0] is not None
        return slot["id"]

    def test_arbitration_before_migration_is_kept_once(self, case_store):
        store, cases = case_store
        slot_id = self._confirmed_slot(store)
        from app.services.protest import ProtestService
        service = ProtestService()
        entry, message = service.run_action(
            2, "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        assert entry is not None, message
        assert entry["冻结场次"] == [slot_id]
        assert store.find("match_slot", slot_id)["status"] == "已撤回"
        with store.case_read() as db:
            assert cases.arbitration_count(db, "PROT-0002") == 1
            assert len(cases.list_freezes(db, "PROT-0002")) == 1

        # 中断迁移后重启：启动导入不得回灌覆盖仲裁，也不重复冻结
        with store.case_edit() as db:
            result = cases.import_legacy_case(
                db, next(row for row in store.cross_read("protest")
                          if row["id"] == 2), batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )
        assert result["case_no"] == "PROT-0002"
        with store.case_read() as db:
            assert cases.arbitration_count(db, "PROT-0002") == 1
            assert len(cases.list_freezes(db, "PROT-0002")) == 1
        assert store.find("match_slot", slot_id)["status"] == "已撤回"

    def test_repeated_arbitration_applies_once(self, case_store):
        store, cases = case_store
        slot_id = self._confirmed_slot(store)
        from app.services.protest import ProtestService
        service = ProtestService()
        values = {"仲裁结果": "申诉成立，改判重赛"}
        first, _ = service.run_action("PROT-0002", "仲裁申诉", values=values)
        second, message = service.run_action("PROT-0002", "仲裁申诉", values=values)
        assert "已办理" in message
        assert second["仲裁已施加"] == 1
        assert second["冻结场次"] == [slot_id]
        with store.case_read() as db:
            assert len(cases.list_freezes(db, "PROT-0002")) == 1

    def test_arbitration_during_interrupted_migration_then_resume(self, case_store):
        store, cases = case_store
        slot_id = self._confirmed_slot(store)
        with store.case_edit() as db:
            assert cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18", stop_after=2,
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )["status"] == cases.INTERRUPTED
        from app.services.protest import ProtestService
        service = ProtestService()
        entry, _ = service.run_action(
            2, "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        assert entry["冻结场次"] == [slot_id]
        # 再次中断后继续
        with store.case_edit() as db:
            assert cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18", stop_after=1,
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )["status"] == cases.INTERRUPTED
        with store.case_edit() as db:
            result = cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )
        assert result["status"] == cases.READY
        with store.case_read() as db:
            view = cases.case_view(db, "PROT-0002")
        assert view["仲裁已施加"] == 1
        assert [item["slot_id"] for item in view["frozen_slots"]] == [slot_id]


class TestSwitchAndReconcile:

    def _ready(self, store, cases):
        with store.case_edit() as db:
            cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )

    def test_receipt_requires_completed_migration(self, case_store):
        store, cases = case_store
        with store.case_read() as db:
            before = cases.build_receipt(db)
        assert before["ok"] is False
        self._ready(store, cases)
        with store.case_edit() as db:
            receipt = cases.build_receipt(db)
        assert receipt["ok"] is True
        assert receipt["case_count"] == 3
        assert receipt["digest"] == cases.verify_receipt(
            sqlite3.connect(store.path), receipt
        )["actual"]

    def test_switch_saves_rearrangeable_links_and_survives_failure(self, case_store):
        store, cases = case_store
        slot_id = TestArbitrationContinuation()._confirmed_slot(store)
        from app.services.protest import ProtestService
        ProtestService().run_action(
            "PROT-0002", "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        self._ready(store, cases)
        with store.case_edit() as db:
            receipt = cases.build_receipt(db)
        assert receipt["freeze_count"] == 1
        with store.case_edit() as db:
            with pytest.raises(RuntimeError):
                cases.switch_service(db, receipt, fail_after=1)
        with store.case_edit() as db:
            result = cases.switch_service(db, receipt)
        assert result["ok"] is True
        assert result["switched"] is True
        with store.case_read() as db:
            links = cases.rearrangement_for_slot(db, slot_id)
        assert links and links[0]["case_no"] == "PROT-0002"
        assert links[0]["status"] == "待重排"
        with store.case_read() as db:
            assert cases.reconciliation(db, slot_id=slot_id)["receipt_id"] == receipt["receipt_id"]

    def test_tampered_receipt_is_rejected(self, case_store):
        store, cases = case_store
        self._ready(store, cases)
        with store.case_edit() as db:
            receipt = cases.build_receipt(db)
        tampered = dict(receipt)
        tampered["cases"] = []
        with store.case_edit() as db:
            result = cases.switch_service(db, tampered)
        assert result["ok"] is False
        assert "摘要" in result["message"]

    def test_frozen_slot_blocks_republish_until_settled(self, case_store):
        store, cases = case_store
        slot_id = TestArbitrationContinuation()._confirmed_slot(store)
        from app.services.protest import ProtestService
        from app.services.match_slot import MatchSlotService
        ProtestService().run_action(
            "PROT-0002", "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        self._ready(store, cases)
        with store.case_edit() as db:
            receipt = cases.build_receipt(db)
            cases.switch_service(db, receipt)
        service = MatchSlotService()
        entry, message = service.run_action(slot_id, "发布赛程")
        assert entry is not None, message
        with store.case_read() as db:
            link = cases.rearrangement_for_slot(db, slot_id)[0]
            attempts = db.execute(
                "SELECT attempts FROM protest_rearrangement_attempt "
                "WHERE case_no=? AND slot_id=?", (link["case_no"], slot_id),
            ).fetchone()
        assert link["status"] == "已重排"
        assert attempts[0] == 1

class TestTwoZonesSameBatch:

    def test_zone_reusing_label_after_migration_keeps_both_cases(self, case_store):
        store, cases = case_store
        with store.case_edit() as db:
            cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )
        from app.services.protest import ProtestService
        service = ProtestService()
        # 另一个赛区复用 PROT-0002 这个编号继续受理
        entry, missing = service.create_entry({
            "申诉方": "北京队", "争议场次": "女子跳远",
            "申诉理由": "另一赛区受理", "登记编号": "PROT-0002",
            "赛区": "华南",
        })
        assert entry is not None, missing
        assert entry["case_no"] != "PROT-0002"
        assert entry["登记编号"] == "PROT-0002"
        assert entry["zone"] == "华南"
        # 原案号仍读回原案件
        legacy = service.find_case("PROT-0002")
        assert legacy["legacy_id"] == 2
        assert legacy["申诉方"] == "上海队"
        assert legacy["zone"] == ""
        with store.case_read() as db:
            assert db.execute("SELECT COUNT(*) FROM protest_case").fetchone()[0] == 4


class TestPostBackfillPreSwitch:

    def test_arbitration_after_backfill_then_restart_and_switch(self, case_store, tmp_path):
        store, cases = case_store
        slot_id = TestArbitrationContinuation()._confirmed_slot(store)
        # 回填 P18 完成，但还没切换
        with store.case_edit() as db:
            assert cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18",
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )["status"] == cases.READY
        from app.services.protest import ProtestService
        entry, message = ProtestService().run_action(
            "PROT-0002", "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        assert entry is not None, message
        assert entry["冻结场次"] == [slot_id]

        # 中断迁移（再次回填只做已办案件检查）并重启
        with store.case_edit() as db:
            again = cases.migrate_batch(
                db, store.cross_read("protest"), batch="P18", stop_after=1,
                match_slots=store.cross_read("match_slot"),
                score_entries=store.cross_read("score_entry"),
            )
        assert again["status"] == cases.READY
        for record in store.cross_read("protest"):
            with store.case_edit() as db:
                cases.import_legacy_case(
                    db, record, batch="P18",
                    match_slots=store.cross_read("match_slot"),
                    score_entries=store.cross_read("score_entry"),
                )
        with store.case_read() as db:
            view = cases.case_view(db, "PROT-0002")
            freeze_count = len(cases.list_freezes(db, "PROT-0002"))
        assert view["仲裁结果"] == "申诉成立，改判重赛"
        assert view["仲裁已施加"] == 1
        assert freeze_count == 1
        assert store.find("match_slot", slot_id)["status"] == "已撤回"

        # 回执与切换，切换后再仲裁只办一次
        with store.case_edit() as db:
            receipt = cases.build_receipt(db)
            switched = cases.switch_service(db, receipt)
        assert switched["ok"] is True
        assert receipt["freeze_count"] == 1
        with store.case_read() as db:
            links = cases.rearrangement_for_slot(db, slot_id)
        assert [link["case_no"] for link in links] == ["PROT-0002"]
        entry2, message2 = ProtestService().run_action(
            "PROT-0002", "仲裁申诉", values={"仲裁结果": "申诉成立，改判重赛"}
        )
        assert "已办理" in message2
        with store.case_read() as db:
            assert cases.arbitration_count(db, "PROT-0002") == 1
            assert len(cases.list_freezes(db, "PROT-0002")) == 1
