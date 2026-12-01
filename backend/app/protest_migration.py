"""部署切换接口：迁移回填、核对回执、切换与场次编排对账。

沿用旧接口路径提供兼容读取：
``GET /api/protest/{id}`` 按原案号或原模块 id 读取案件；
``GET /api/protest-migration/...`` 提供迁移与切换操作。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from app import protest_cases as cases
from app.services.protest import ProtestService
from app.store import store

router = APIRouter(prefix="/api/protest-migration", tags=["申诉案件迁移"])


class MigratePayload(BaseModel):
    batch: str = Field(default="P18", min_length=1, max_length=20)
    limit: int | None = Field(default=None, ge=1)
    stop_after: int | None = Field(default=None, ge=1)
    records: list[dict[str, Any]] | None = None


class SwitchPayload(BaseModel):
    receipt: dict[str, Any] | None = None


def _legacy_records() -> list[dict[str, Any]]:
    """旧结构来源：modules.protest 的整组 JSON。"""
    return store.cross_read("protest")


def _legacy_side_rows() -> tuple[list[dict], list[dict]]:
    return store.cross_read("match_slot"), store.cross_read("score_entry")


def _adopt_at_startup() -> None:
    """启动时把旧 JSON 里尚未进入案件表的记录导入，保留原案号且不复制。

    使用固定批次标签，重复启动即为继续迁移；逐案幂等，不会重复冻结。
    """
    with store.case_edit() as db:
        cases.ensure_schema(db)
        records = store.read(db, "protest")
        match_slots = store.read(db, "match_slot")
        score_entries = store.read(db, "score_entry")
        for record in sorted(records, key=lambda r: cases._int_or_none(r.get("id")) or 0):
            cases.import_legacy_case(
                db, record, batch="P18", match_slots=match_slots,
                score_entries=score_entries,
                entry_floor=max(
                    (cases._int_or_none(r.get("id")) or 0 for r in records),
                    default=0,
                ),
            )
        # 启动续跑后刷新进度：全部案件完成即视为该批次已完成
        cases.refresh_state(db, "P18", len(records))


@router.post("/backfill")
def backfill(payload: MigratePayload) -> dict[str, Any]:
    """回填/继续迁移一批案件；可传 records 覆盖来源（测试或导入文件）。"""
    records = payload.records if payload.records is not None else _legacy_records()
    match_slots, score_entries = _legacy_side_rows()
    with store.case_edit() as db:
        result = cases.migrate_batch(
            db, records, batch=payload.batch, limit=payload.limit,
            stop_after=payload.stop_after, match_slots=match_slots,
            score_entries=score_entries,
        )
    ProtestService()._sync_mirror()
    return result


@router.get("/state")
def state() -> dict[str, Any]:
    with store.case_read() as db:
        cases.ensure_schema(db)
        return cases.migration_overview(db)


@router.post("/receipt")
def receipt() -> dict[str, Any]:
    """迁移完成后签发核对回执；未完成时返回未就绪说明。"""
    with store.case_edit() as db:
        cases.ensure_schema(db)
        return cases.build_receipt(db)


@router.get("/receipt")
def latest_receipt() -> dict[str, Any]:
    with store.case_read() as db:
        cases.ensure_schema(db)
        body = cases.latest_receipt(db)
    if body is None:
        raise HTTPException(404, "尚未签发迁移核对回执")
    return body


@router.post("/switch")
def switch(payload: SwitchPayload) -> dict[str, Any]:
    """部署切换：校验回执后保存可重排案号与场次；失败保留已保存的关联。"""
    with store.case_edit() as db:
        cases.ensure_schema(db)
        body = payload.receipt or cases.latest_receipt(db)
        if body is None:
            raise HTTPException(404, "尚未签发迁移核对回执，不能切换")
        try:
            return cases.switch_service(db, body)
        except RuntimeError as error:
            # 切换故障：已保存的可重排关联随事务保留，重试会继续补齐
            return {
                "ok": False,
                "message": str(error),
                "switched": False,
                "retryable": True,
            }


@router.get("/reconcile")
def reconcile(slot_id: int | None = None) -> dict[str, Any]:
    """场次编排对账：可重排案号与场次、冻结占用和最近回执摘要。"""
    with store.case_read() as db:
        cases.ensure_schema(db)
        return cases.reconciliation(db, slot_id=slot_id)


@router.get("/legacy/{key}")
def legacy_read(key: str) -> dict[str, Any]:
    """兼容原争议详情：按原案号或原模块 id 读取案件。"""
    with store.case_read() as db:
        cases.ensure_schema(db)
        case_no = cases.resolve_case_no(db, key)
        view = cases.case_view(db, case_no) if case_no else None
    if view is None:
        raise HTTPException(404, f"申诉记录 {key} 不存在或已归档")
    return view


@router.post("/legacy/{key}/actions")
def legacy_action(key: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """兼容原仲裁接口：按原案号执行仲裁动作，重复请求只办一次。"""
    if not action:
        raise HTTPException(422, "缺少 action")
    action = str(payload.get("action") or "").strip()
    request_id = payload.get("request_id")
    values = payload.get("values") if isinstance(payload.get("values"), dict) else None
    # 迁移尚未轮到该案件时，ProtestService 会按原案号就地导入再施加仲裁
    entry, message = ProtestService().run_action(
        key, action, request_id=request_id, values=values
    )
    return {"ok": entry is not None, "message": message, "entry": entry}
