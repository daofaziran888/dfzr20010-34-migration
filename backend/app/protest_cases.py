"""申诉案件按案件独立存储、仲裁施加记录与迁移进度。

旧结构把整组申诉记录放在 ``modules.protest`` 的一个 JSON 字段里。本模块把每个
申诉案件保存为独立行（``protest_case``），并保存迁移核对所需的辅助表：

* ``protest_case_alias``：原案号、原模块 id、案件号之间的别名。迁移前后同一
  案件始终按原案号解析，不会重新编号。
* ``protest_slot_freeze``：某次仲裁实际施加的场次冻结，主键为
  ``(case_no, subject_key)``。重试、迁移重启都不会重复触发同一次冻结。
* ``protest_arbitration``：仲裁施加的幂等键，一次仲裁只办理一次。
* ``protest_rearrangement``：场次编排按迁移核对回执保存的可重排案号与场次。
* ``protest_migration_batch`` / ``protest_migration_state`` /``protest_migration_receipt``：
  可按批次继续的迁移进度和部署切换回执。

本模块只操作 SQLite 连接，不依赖 Store，方便在 Store 的同一写事务中与旧
JSON 兼容快照原子提交。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable

PROTEST_MODULE = "protest"

# 读取时即时计算、不写回 payload 的字段
_COMPUTED_KEYS = {
    "id", "case_no", "案号", "legacy_id", "source", "zone", "赛区",
    "frozen_slots", "冻结场次", "rearrangement", "可重排场次",
    "arbitration_applied", "仲裁已施加", "arbitration_seq",
    "migrated_at", "updated_at", "entry_id",
}

READY = "已完成"
RUNNING = "进行中"
INTERRUPTED = "已中断"
NOT_STARTED = "未开始"
SWITCHED = "已切换"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _flag(value: Any) -> int:
    return 1 if value else 0


def _int_or_none(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def canonical_payload(record: dict[str, Any]) -> dict[str, Any]:
    """保留原始业务字段，去掉读取层计算字段与内部标记。"""
    return {
        key: value
        for key, value in record.items()
        if key not in _COMPUTED_KEYS and not key.startswith("_")
    }


def payload_hash(record: dict[str, Any]) -> str:
    body = json.dumps(canonical_payload(record), sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _hash_payload(payload: dict[str, Any]) -> str:
    """与 payload_hash 一致，但输入是已经规范化的业务字段。"""
    body = json.dumps(canonical_payload(payload), sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _ensure_exec(db: sqlite3.Connection, sql: str) -> None:
    db.execute(sql)


def ensure_schema(db: sqlite3.Connection) -> None:
    """建表；可在任意事务中重复调用（全部是 IF NOT EXISTS）。"""
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_case (
            case_no TEXT PRIMARY KEY,
            entry_id INTEGER NOT NULL UNIQUE,
            legacy_id INTEGER UNIQUE,
            source TEXT NOT NULL DEFAULT 'legacy',
            zone TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '草稿',
            pending INTEGER NOT NULL DEFAULT 1,
            abnormal INTEGER NOT NULL DEFAULT 0,
            payload TEXT NOT NULL DEFAULT '{}',
            source_hash TEXT,
            source_revision INTEGER NOT NULL DEFAULT 0,
            migrated_at TEXT,
            updated_at TEXT
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_case_alias (
            alias TEXT PRIMARY KEY,
            case_no TEXT NOT NULL
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_slot_freeze (
            case_no TEXT NOT NULL,
            subject_key TEXT NOT NULL,
            slot_id INTEGER,
            match_name TEXT NOT NULL DEFAULT '',
            result TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'arbitration',
            applied_at TEXT NOT NULL,
            PRIMARY KEY (case_no, subject_key)
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_arbitration (
            dedupe_key TEXT PRIMARY KEY,
            case_no TEXT NOT NULL,
            action TEXT NOT NULL,
            result TEXT NOT NULL DEFAULT '',
            request_id TEXT,
            applied_at TEXT NOT NULL
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_rearrangement (
            case_no TEXT NOT NULL,
            slot_id INTEGER NOT NULL,
            match_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '待重排',
            source TEXT NOT NULL DEFAULT 'migration_receipt',
            recorded_at TEXT NOT NULL,
            PRIMARY KEY (case_no, slot_id)
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_rearrangement_attempt (
            case_no TEXT NOT NULL,
            slot_id INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_attempt_at TEXT,
            PRIMARY KEY (case_no, slot_id)
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_migration_batch (
            batch TEXT NOT NULL,
            case_no TEXT NOT NULL,
            legacy_id INTEGER,
            source_hash TEXT,
            status TEXT NOT NULL DEFAULT '待处理',
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            inserted_by_arbitration INTEGER NOT NULL DEFAULT 0,
            inserted_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (batch, case_no)
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_migration_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            batch TEXT NOT NULL DEFAULT 'P18',
            cursor INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '未开始',
            switched INTEGER NOT NULL DEFAULT 0,
            receipt_id TEXT,
            started_at TEXT,
            updated_at TEXT
        )
    """)
    _ensure_exec(db, """
        CREATE TABLE IF NOT EXISTS protest_migration_receipt (
            receipt_id TEXT PRIMARY KEY,
            batch TEXT NOT NULL,
            digest TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)


# ---------------------------------------------------------------------------
# 案件解析与写入
# ---------------------------------------------------------------------------

def next_entry_id(db: sqlite3.Connection) -> int:
    row = db.execute("SELECT MAX(entry_id) FROM protest_case").fetchone()
    return int(row[0] or 0) + 1


def _allocate_entry_id(db: sqlite3.Connection, floor: int = 0) -> int:
    """取 floor+1 起第一个未被占用的本地 id（保留原模块 id 段给旧结构）。"""
    used = {
        int(row[0]) for row in db.execute("SELECT entry_id FROM protest_case")
    }
    candidate = max(1, floor + 1)
    while candidate in used:
        candidate += 1
    return candidate


def default_case_no(legacy_id: int | None) -> str:
    if legacy_id is None:
        return ""
    return f"PROT-{int(legacy_id):04d}"


def desired_case_no(record: dict[str, Any], legacy_id: int | None) -> str:
    label = str(record.get("登记编号") or record.get("案号") or "").strip()
    if label:
        return label
    return default_case_no(legacy_id)


def _alias_case_no(db: sqlite3.Connection, alias: str) -> str | None:
    row = db.execute(
        "SELECT case_no FROM protest_case_alias WHERE alias=?", (alias,)
    ).fetchone()
    return row[0] if row else None


def resolve_case_no(
    db: sqlite3.Connection, key: int | str | None
) -> str | None:
    """按案件号、原案号、原模块 id 或别名解析案件号。"""
    if key is None:
        return None
    text = str(key).strip()
    if not text:
        return None
    row = db.execute(
        "SELECT case_no FROM protest_case WHERE case_no=?", (text,)
    ).fetchone()
    if row:
        return row[0]
    for alias in (text, f"legacy:{text}"):
        found = _alias_case_no(db, alias)
        if found:
            return found
    numeric = _int_or_none(text)
    if numeric is None:
        return None
    found = _alias_case_no(db, f"case:{numeric}")
    if found:
        return found
    row = db.execute(
        "SELECT case_no FROM protest_case WHERE entry_id=?", (numeric,)
    ).fetchone()
    if row:
        return row[0]
    row = db.execute(
        "SELECT case_no FROM protest_case WHERE legacy_id=?", (numeric,)
    ).fetchone()
    return row[0] if row else None


def _insert_aliases(
    db: sqlite3.Connection, case_no: str, entry_id: int, legacy_id: int | None
) -> None:
    """登记别名：案件号、``legacy:<id>``（原模块 id）和 ``case:<entry>``。

    纯数字别名与原模块 id 共用，保持旧客户端按整数 id 读取时不换案子。
    """
    aliases = {case_no, f"case:{entry_id}"}
    if legacy_id is not None:
        # 纯数字与 ``legacy:`` 别名只指向原模块 id；迁移直接受理的新案件
        # 使用高于原 id 段的本地 id，因此两者不会互相覆盖。
        aliases.add(f"legacy:{legacy_id}")
        aliases.add(str(legacy_id))
    for alias in aliases:
        db.execute(
            "INSERT INTO protest_case_alias(alias, case_no) VALUES (?,?) "
            "ON CONFLICT(alias) DO UPDATE SET case_no=excluded.case_no",
            (alias, case_no),
        )


def _case_row(db: sqlite3.Connection, case_no: str):
    return db.execute(
        "SELECT case_no, entry_id, legacy_id, source, zone, status, pending, "
        "abnormal, payload, source_hash, source_revision, migrated_at, updated_at "
        "FROM protest_case WHERE case_no=?",
        (case_no,),
    ).fetchone()


def list_freezes(db: sqlite3.Connection, case_no: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT case_no, subject_key, slot_id, match_name, result, source, applied_at "
        "FROM protest_slot_freeze WHERE case_no=? ORDER BY applied_at, subject_key",
        (case_no,),
    ).fetchall()
    return [
        {
            "case_no": row[0],
            "subject_key": row[1],
            "slot_id": row[2],
            "match_name": row[3],
            "result": row[4],
            "source": row[5],
            "applied_at": row[6],
        }
        for row in rows
    ]


def list_rearrangement(db: sqlite3.Connection, case_no: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT case_no, slot_id, match_name, status, source, recorded_at "
        "FROM protest_rearrangement WHERE case_no=? ORDER BY slot_id",
        (case_no,),
    ).fetchall()
    return [
        {
            "case_no": row[0],
            "slot_id": row[1],
            "match_name": row[2],
            "status": row[3],
            "source": row[4],
            "recorded_at": row[5],
        }
        for row in rows
    ]


def arbitration_count(db: sqlite3.Connection, case_no: str) -> int:
    row = db.execute(
        "SELECT COUNT(*) FROM protest_arbitration WHERE case_no=?", (case_no,)
    ).fetchone()
    return int(row[0] or 0)


def case_view(db: sqlite3.Connection, case_no: str) -> dict[str, Any] | None:
    """案件读取视图：保留原始业务字段，并附带冻结/重排/仲裁施加信息。"""
    row = _case_row(db, case_no)
    if row is None:
        return None
    payload = json.loads(row[8] or "{}")
    freezes = list_freezes(db, row[0])
    rearrangements = list_rearrangement(db, row[0])
    applied = arbitration_count(db, row[0])
    view: dict[str, Any] = dict(payload)
    view.update(
        {
            "id": row[1],
            "案号": row[0],
            "case_no": row[0],
            "legacy_id": row[2],
            "source": row[3],
            "zone": row[4],
            "status": row[5],
            "pending": bool(row[6]),
            "abnormal": bool(row[7]),
            "frozen_slots": freezes,
            "冻结场次": [
                f["slot_id"] if f["slot_id"] is not None else f["match_name"]
                for f in freezes
            ],
            "rearrangement": rearrangements,
            "可重排场次": rearrangements,
            "arbitration_applied": applied,
            "仲裁已施加": applied,
            "migrated_at": row[11],
            "updated_at": row[12],
        }
    )
    return view


def list_case_views(db: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT case_no FROM protest_case ORDER BY entry_id"
    ).fetchall()
    views = [case_view(db, row[0]) for row in rows]
    return [view for view in views if view is not None]


def create_case(
    db: sqlite3.Connection,
    record: dict[str, Any],
    *,
    case_no: str | None = None,
    source: str = "intake",
    legacy_id: int | None = None,
    entry_id: int | None = None,
    zone: str = "",
    entry_floor: int | None = None,
    reserved_labels: Iterable[str] = (),
) -> tuple[str, bool]:
    """写入一个独立案件；若别名已解析到既有案件，则返回原案件号（不复制案号）。

    ``reserved_labels`` 用于迁移期间继续受理：尚未迁移的旧案号仍归旧案件，
    新受理案件不能占用这些编号。

    Returns ``(case_no, created)``.
    """
    ensure_schema(db)
    reserved = {str(item).strip() for item in reserved_labels if str(item).strip()}
    label = case_no or desired_case_no(record, legacy_id)
    if legacy_id is not None:
        # 原模块 id 已是某案件的来源身份：直接返回该案件，绝不复制案号
        by_legacy = resolve_case_no(db, f"legacy:{legacy_id}")
        if by_legacy is not None:
            return by_legacy, False
    if label:
        existing = resolve_case_no(db, label)
        if existing is not None:
            # 该号属于另一案件（例如另一赛区复用编号）：不能把材料转给原案件，
            # 也不覆盖原案号别名；新案件另取存储案号，提交的编号留在业务字段里。
            return _insert_case(
                db, record, _unclaimed_case_no(db, label, reserved), source=source,
                legacy_id=legacy_id, entry_id=entry_id, zone=zone,
                entry_floor=entry_floor,
            )
        return _insert_case(
            db, record, label, source=source, legacy_id=legacy_id,
            entry_id=entry_id, zone=zone, entry_floor=entry_floor,
        )
    if legacy_id is not None:
        existing = resolve_case_no(db, f"legacy:{legacy_id}")
        if existing is not None:
            return existing, False

    # 生成本地案号，跳过已占用和仍归属旧案件的编号
    candidate = next_entry_id(db)
    while True:
        label = f"PROT-{candidate:04d}"
        if resolve_case_no(db, label) is None and label not in reserved:
            break
        candidate += 1
    return _insert_case(
        db, record, label, source=source, legacy_id=legacy_id,
        entry_id=entry_id, zone=zone, entry_floor=entry_floor,
    )


def _unclaimed_case_no(
    db: sqlite3.Connection, label: str, reserved: set[str] | None = None
) -> str:
    """为同号的其他原记录生成本地存储案号，同时保留原号别名。"""
    reserved = reserved or set()
    candidate = next_entry_id(db)
    while True:
        alternative = f"PROT-{candidate:04d}"
        if resolve_case_no(db, alternative) is None and alternative not in reserved:
            return alternative
        candidate += 1


def _insert_case(
    db: sqlite3.Connection,
    record: dict[str, Any],
    label: str,
    *,
    source: str,
    legacy_id: int | None,
    entry_id: int | None,
    zone: str,
    entry_floor: int | None = None,
) -> tuple[str, bool]:
    if entry_id is not None:
        entry = entry_id
    else:
        entry = _allocate_entry_id(db, entry_floor or 0)
    status = str(record.get("status") or "草稿")
    pending = record.get("pending")
    if pending is None:
        pending = status not in ("已确认", "已撤回")
    abnormal = record.get("abnormal")
    if abnormal is None:
        abnormal = False
    payload = canonical_payload(record)
    stamp = utc_now()
    db.execute(
        "INSERT INTO protest_case(case_no, entry_id, legacy_id, source, zone, status, "
        "pending, abnormal, payload, source_hash, source_revision, migrated_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            label, entry, legacy_id, source, zone or str(record.get("赛区") or ""),
            status, _flag(pending), _flag(abnormal),
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            payload_hash(record), 0, stamp, stamp,
        ),
    )
    _insert_aliases(db, label, entry, legacy_id)
    return label, True


def update_case(
    db: sqlite3.Connection,
    case_no: str,
    values: dict[str, Any] | None = None,
    *,
    status: str | None = None,
    pending: bool | None = None,
    abnormal: bool | None = None,
) -> dict[str, Any] | None:
    """更新案件业务字段或状态；案件号与别名保持不变。"""
    row = _case_row(db, case_no)
    if row is None:
        return None
    payload = json.loads(row[8] or "{}")
    if values:
        payload.update(canonical_payload(values))
    new_status = status if status is not None else row[5]
    new_pending = row[6] if pending is None else _flag(pending)
    new_abnormal = row[7] if abnormal is None else _flag(abnormal)
    db.execute(
        "UPDATE protest_case SET status=?, pending=?, abnormal=?, payload=?, "
        "source_hash=?, source_revision=source_revision+1, updated_at=? WHERE case_no=?",
        (
            new_status, new_pending, new_abnormal,
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            _hash_payload(payload), utc_now(), case_no,
        ),
    )
    return case_view(db, case_no)


# ---------------------------------------------------------------------------
# 仲裁接续、冻结与重排
# ---------------------------------------------------------------------------

def arbitration_dedupe_key(
    case_no: str, action: str, result: str, request_id: str | None = None
) -> str:
    """同一案件、同一动作、同一仲裁结果只施加一次；请求号只做辅助登记。"""
    body = "|".join([case_no, action, " ".join((result or "").split())])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def claim_arbitration(
    db: sqlite3.Connection,
    case_no: str,
    action: str,
    result: str,
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    """登记一次仲裁施加；重复请求返回原记录且 ``applied`` 为 False。"""
    ensure_schema(db)
    key = arbitration_dedupe_key(case_no, action, result, request_id)
    row = db.execute(
        "SELECT dedupe_key, applied_at FROM protest_arbitration WHERE dedupe_key=?",
        (key,),
    ).fetchone()
    if row is not None:
        return {
            "applied": False,
            "dedupe_key": row[0],
            "applied_at": row[1],
            "seq": arbitration_count(db, case_no),
        }
    db.execute(
        "INSERT INTO protest_arbitration(dedupe_key, case_no, action, result, "
        "request_id, applied_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(dedupe_key) DO NOTHING",
        (key, case_no, action, result, request_id, utc_now()),
    )
    return {
        "applied": True,
        "dedupe_key": key,
        "applied_at": utc_now(),
        "seq": arbitration_count(db, case_no),
    }


def record_freeze(
    db: sqlite3.Connection,
    case_no: str,
    match_name: str,
    slot_ids: Iterable[int | None] | None = None,
    *,
    all_slots: Iterable[dict[str, Any]] | None = None,
    result: str = "",
    source: str = "arbitration",
) -> list[dict[str, Any]]:
    """记录实际施加的场次冻结；同一案件同一场次只保留一条。

    只拿到争议场次名时，用 ``all_slots`` 解析出具体场次 id，保证冻结记录
    和回执里的可重排关联都能落到场次编排的实际场次上。
    """
    ensure_schema(db)
    stamp = utc_now()
    added: list[dict[str, Any]] = []
    if slot_ids is None:
        slots = all_slots or []
        resolved = slot_for_match(db, match_name, slots)
        subjects = [resolved] if resolved is not None else [None]
    else:
        subjects = list(slot_ids) or [None]
    for slot_id in subjects:
        key = f"slot:{slot_id}" if slot_id is not None else f"match:{match_name}"
        cursor = db.execute(
            "INSERT INTO protest_slot_freeze(case_no, subject_key, slot_id, match_name, "
            "result, source, applied_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(case_no, subject_key) DO NOTHING",
            (case_no, key, slot_id, match_name, result, source, stamp),
        )
        if cursor.rowcount:
            added.append({"subject_key": key, "slot_id": slot_id,
                          "match_name": match_name})
    return added


def release_freezes(db: sqlite3.Connection, case_no: str) -> int:
    """解冻时移除该案件登记的实际冻结记录。"""
    cursor = db.execute(
        "DELETE FROM protest_slot_freeze WHERE case_no=?", (case_no,)
    )
    return cursor.rowcount


def freezes_for_slot(
    db: sqlite3.Connection, slot_id: int | None, match_name: str = ""
) -> list[dict[str, Any]]:
    """场次编排读取：查询占用该场次的冻结案件。"""
    ensure_schema(db)
    subjects = []
    if slot_id is not None:
        subjects.append(f"slot:{slot_id}")
    if match_name:
        subjects.append(f"match:{match_name}")
    if not subjects:
        return []
    placeholders = ",".join("?" for _ in subjects)
    rows = db.execute(
        "SELECT case_no, subject_key, slot_id, match_name, result, source, applied_at "
        f"FROM protest_slot_freeze WHERE subject_key IN ({placeholders}) "
        "ORDER BY applied_at",
        subjects,
    ).fetchall()
    return [
        {"case_no": row[0], "subject_key": row[1], "slot_id": row[2],
         "match_name": row[3], "result": row[4], "source": row[5],
         "applied_at": row[6]}
        for row in rows
    ]


def record_rearrangement(
    db: sqlite3.Connection,
    case_no: str,
    slot_id: int,
    match_name: str = "",
    *,
    status: str = "待重排",
    source: str = "migration_receipt",
) -> bool:
    """场次编排保存可重排关联；重复调用返回 False（已存在）。"""
    ensure_schema(db)
    cursor = db.execute(
        "INSERT INTO protest_rearrangement(case_no, slot_id, match_name, status, "
        "source, recorded_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(case_no, slot_id) DO NOTHING",
        (case_no, slot_id, match_name, status, source, utc_now()),
    )
    return bool(cursor.rowcount)


def mark_rearrangement(
    db: sqlite3.Connection, case_no: str, slot_id: int, status: str
) -> bool:
    """更新可重排关联状态；重复标记为已办返回 False。"""
    ensure_schema(db)
    row = db.execute(
        "SELECT status FROM protest_rearrangement WHERE case_no=? AND slot_id=?",
        (case_no, slot_id),
    ).fetchone()
    if row is None or row[0] == status:
        return False
    db.execute(
        "UPDATE protest_rearrangement SET status=?, recorded_at=? "
        "WHERE case_no=? AND slot_id=?",
        (status, utc_now(), case_no, slot_id),
    )
    return True


def note_rearrangement_attempt(
    db: sqlite3.Connection, case_no: str, slot_id: int
) -> int:
    """场次尝试再发布的次数；同一场次只累计一次实际尝试。"""
    ensure_schema(db)
    row = db.execute(
        "SELECT attempts FROM protest_rearrangement_attempt "
        "WHERE case_no=? AND slot_id=?",
        (case_no, slot_id),
    ).fetchone()
    if row is not None:
        return int(row[0])
    db.execute(
        "INSERT INTO protest_rearrangement_attempt(case_no, slot_id, attempts, "
        "last_attempt_at) VALUES (?,?,?,?)",
        (case_no, slot_id, 1, utc_now()),
    )
    return 1


def rearrangement_for_slot(
    db: sqlite3.Connection, slot_id: int
) -> list[dict[str, Any]]:
    ensure_schema(db)
    rows = db.execute(
        "SELECT case_no, slot_id, match_name, status, source, recorded_at "
        "FROM protest_rearrangement WHERE slot_id=? ORDER BY recorded_at",
        (slot_id,),
    ).fetchall()
    return [
        {"case_no": row[0], "slot_id": row[1], "match_name": row[2],
         "status": row[3], "source": row[4], "recorded_at": row[5]}
        for row in rows
    ]


# ---------------------------------------------------------------------------
# 迁移：按批次可继续，逐案幂等
# ---------------------------------------------------------------------------

def _batch_case_status(
    db: sqlite3.Connection, batch: str, case_no: str | None = None,
    *, legacy_id: int | None = None,
) -> str | None:
    if legacy_id is not None:
        row = db.execute(
            "SELECT status FROM protest_migration_batch WHERE batch=? AND legacy_id=?",
            (batch, legacy_id),
        ).fetchone()
    elif case_no is not None:
        row = db.execute(
            "SELECT status FROM protest_migration_batch WHERE batch=? AND case_no=?",
            (batch, case_no),
        ).fetchone()
    else:
        return None
    return row[0] if row else None


def _mark_batch(
    db: sqlite3.Connection,
    batch: str,
    case_no: str,
    legacy_id: int | None,
    source_hash: str | None,
    status: str,
    error: str | None = None,
    *,
    increment: bool = True,
    inserted_by_arbitration: bool = False,
) -> None:
    """记录批次进度。已存在的记录只更新状态，不覆盖「仲裁先插入」标记。"""
    existing = db.execute(
        "SELECT inserted_by_arbitration, inserted_at FROM protest_migration_batch "
        "WHERE batch=? AND case_no=?",
        (batch, case_no),
    ).fetchone()
    attempts = (1 if increment else 0) + (
        int(db.execute(
            "SELECT attempts FROM protest_migration_batch WHERE batch=? AND case_no=?",
            (batch, case_no),
        ).fetchone()[0]) if existing else 0
    )
    inserted = bool(existing and existing[0]) or inserted_by_arbitration
    inserted_at = (existing[1] if existing else None) or (
        utc_now() if inserted_by_arbitration else None
    )
    db.execute(
        "INSERT INTO protest_migration_batch(batch, case_no, legacy_id, source_hash, "
        "status, attempts, error, inserted_by_arbitration, inserted_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(batch, case_no) DO UPDATE SET status=excluded.status, "
        "source_hash=excluded.source_hash, error=excluded.error, "
        "inserted_by_arbitration=excluded.inserted_by_arbitration, "
        "inserted_at=excluded.inserted_at, attempts=excluded.attempts, "
        "updated_at=excluded.updated_at",
        (
            batch, case_no, legacy_id, source_hash, status, attempts, error,
            1 if inserted else 0, inserted_at, utc_now(),
        ),
    )


def legacy_freeze_evidence(
    record: dict[str, Any],
    match_slots: list[dict[str, Any]],
    score_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """从旧结构推断某申诉实际施加过的场次冻结（只读，不写任何状态）。

    证据来自旧场次的撤回备注和旧成绩的 ``frozen_by_protest`` 标记；没有证据
    就返回空，避免把从未施加过的仲裁误认为已冻结。
    """
    legacy_id = _int_or_none(record.get("id"))
    label = desired_case_no(record, legacy_id)
    markers = {str(record.get("id") or ""), label, str(record.get("案号") or "")}
    if legacy_id is not None:
        markers.add(str(legacy_id))
        markers.add(default_case_no(legacy_id))
    markers.discard("")
    match_name = str(record.get("争议场次") or "")
    result = str(record.get("仲裁结果") or "")
    evidence: list[dict[str, Any]] = []
    for slot in match_slots:
        if (
            slot.get("id") is not None
            and slot.get("status") == "已撤回"
            and (match_name == "" or slot.get("所属赛项") == match_name)
            and any(
                f"申诉 {marker} " in str(slot.get("备注说明") or "")
                for marker in markers
            )
        ):
            evidence.append(
                {
                    "case_no": label,
                    "subject_key": f"slot:{slot['id']}",
                    "slot_id": slot["id"],
                    "match_name": str(slot.get("所属赛项") or match_name),
                    "result": result,
                    "source": "legacy-json",
                }
            )
    if not evidence:
        frozen_scores = [
            score for score in score_entries
            if str(score.get("frozen_by_protest") or "") in markers
            and (score.get("对应场次") or "").strip() == match_name.strip()
        ]
        if frozen_scores:
            resolved = slot_for_match(None, match_name, match_slots)
            evidence.append(
                {
                    "case_no": label,
                    "subject_key": f"slot:{resolved}" if resolved is not None
                    else f"match:{match_name}",
                    "slot_id": resolved,
                    "match_name": match_name,
                    "result": result,
                    "source": "legacy-json",
                }
            )
    return evidence


def _adopt_legacy_freeze(
    db: sqlite3.Connection,
    case_no: str,
    record: dict[str, Any],
    legacy_id: int,
    match_slots: list[dict[str, Any]],
    score_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把旧结构里已经实际施加的冻结登记为案件冻结证据。

    只登记旧记录中明确带有该申诉编号的场次/成绩，不重新执行仲裁，也不修改
    任何场次状态，因而重启迁移不会重复冻结。
    """
    evidence = legacy_freeze_evidence(record, match_slots, score_entries)
    if not evidence:
        return []
    return record_freeze(
        db, case_no, str(record.get("争议场次") or ""),
        [item["slot_id"] for item in evidence if item["slot_id"] is not None] or None,
        all_slots=match_slots,
        result=str(record.get("仲裁结果") or ""), source="legacy-adopt",
    )


def import_legacy_case(
    db: sqlite3.Connection,
    record: dict[str, Any],
    *,
    batch: str,
    match_slots: list[dict[str, Any]] | None = None,
    score_entries: list[dict[str, Any]] | None = None,
    include_batch: bool = True,
    entry_floor: int | None = None,
) -> dict[str, Any]:
    """导入一条旧结构申诉记录：保留案号、申诉方和争议场次，逐案幂等。"""
    ensure_schema(db)
    legacy_id = _int_or_none(record.get("id"))
    label = desired_case_no(record, legacy_id)
    if legacy_id is None:
        return {"case_no": label, "status": "跳过", "reason": "缺少原记录 id"}

    existing = resolve_case_no(db, f"legacy:{legacy_id}")
    created = False
    if existing is None:
        entry_id = legacy_id
        if resolve_case_no(db, f"case:{legacy_id}") is not None:
            # 该模块 id 已被迁移期间直接受理的案件占用：另取本地 id，
            # 原案号仍作为别名指向本案
            entry_id = None
        label, created = create_case(
            db, record, case_no=label, source="legacy", legacy_id=legacy_id,
            entry_id=entry_id, entry_floor=entry_floor,
        )
    else:
        label = existing
    if label is None or case_view(db, label) is None:
        _mark_batch(db, batch, label or "", legacy_id, None,
                    "失败", "无法按原案号建立案件", increment=False)
        return {"case_no": label, "status": "失败", "reason": "无法建立案件"}

    view = case_view(db, label)
    if _batch_case_status(db, batch, label) == READY:
        _adopt_legacy_freeze(
            db, label, record, legacy_id, match_slots or [], score_entries or []
        )
        return {"case_no": label, "status": "跳过", "reason": "该案件已迁移",
                "created": False}
    if view.get("source") == "intake":
        _mark_batch(db, batch, label, legacy_id, view.get("source_hash"),
                    READY, increment=False)
        return {"case_no": label, "status": "跳过", "reason": "该案件已由赛区直接受理",
                "created": False}

    # 旧结构在迁移期间可能被仲裁更新；已由案件存储施加的仲裁优先，不能回灌覆盖
    current = view
    incoming_hash = payload_hash(record)
    stored_hash = _case_row(db, label)[9]
    if created:
        changed = False
    elif stored_hash == incoming_hash:
        changed = False
    elif current.get("arbitration_applied"):
        changed = False
    else:
        update_case(db, label, record, status=record.get("status"))
        changed = True

    adopted = _adopt_legacy_freeze(
        db, label, record, legacy_id, match_slots or [], score_entries or []
    )
    if include_batch:
        _mark_batch(db, batch, label, legacy_id, incoming_hash, READY)
    return {
        "case_no": label,
        "status": READY,
        "created": created,
        "changed": changed,
        "adopted_freezes": len(adopted),
    }


def migrate_batch(
    db: sqlite3.Connection,
    records: list[dict[str, Any]],
    *,
    batch: str,
    limit: int | None = None,
    stop_after: int | None = None,
    match_slots: list[dict[str, Any]] | None = None,
    score_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按批次回填，可按 limit/stop_after 中断并由下一次调用继续。"""
    ensure_schema(db)
    if not db.execute("SELECT 1 FROM protest_migration_state WHERE id=1").fetchone():
        db.execute(
            "INSERT INTO protest_migration_state(id, batch, status, started_at, updated_at) "
            "VALUES (1,?,?,?,?)",
            (batch, RUNNING, utc_now(), utc_now()),
        )
    state = db.execute(
        "SELECT batch, cursor, total, status, switched FROM protest_migration_state "
        "WHERE id=1"
    ).fetchone()
    switched = bool(state[4])
    ordered = sorted(records, key=lambda row: _int_or_none(row.get("id")) or 0)
    total = max(int(state[2] or 0), len(ordered))
    processed = 0
    results: list[dict[str, Any]] = []
    # 以逐案批次状态继续，而不是依赖存储的光标：中途插入的案件不会让
    # 后续案件被跳过，已完成的案件也不会被重复处理。
    cursor = 0
    for offset, record in enumerate(ordered):
        legacy_id = _int_or_none(record.get("id"))
        label = desired_case_no(record, legacy_id)
        if (
            _batch_case_status(db, batch, legacy_id=legacy_id) == READY
            or (label and _batch_case_status(db, batch, label) == READY)
        ):
            continue
        if stop_after is not None and processed >= stop_after:
            db.execute(
                "UPDATE protest_migration_state SET status=?, total=?, updated_at=? "
                "WHERE id=1",
                (INTERRUPTED, total, utc_now()),
            )
            return {
                "batch": batch,
                "status": INTERRUPTED,
                "processed": processed,
                "cursor": cursor,
                "total": total,
                "results": results,
                "switched": switched,
            }
        result = import_legacy_case(
            db, record, batch=batch, match_slots=match_slots,
            score_entries=score_entries,
            entry_floor=max((_int_or_none(r.get("id")) or 0) for r in ordered),
        )
        results.append(result)
        processed += 1
        cursor = offset + 1
        if limit is not None and processed >= limit:
            db.execute(
                "UPDATE protest_migration_state SET status=?, cursor=?, total=?, "
                "updated_at=? WHERE id=1",
                (RUNNING, cursor, total, utc_now()),
            )
            return {
                "batch": batch,
                "status": RUNNING,
                "processed": processed,
                "cursor": cursor,
                "total": total,
                "results": results,
                "switched": switched,
            }
        if stop_after is not None and processed >= stop_after:
            # 到达中断点：本行已经提交，下一次从未完成行继续
            db.execute(
                "UPDATE protest_migration_state SET status=?, cursor=?, total=?, "
                "updated_at=? WHERE id=1",
                (INTERRUPTED, cursor, total, utc_now()),
            )
            return {
                "batch": batch,
                "status": INTERRUPTED,
                "processed": processed,
                "cursor": cursor,
                "total": total,
                "results": results,
                "switched": switched,
            }

    remaining = [
        record for record in ordered
        if _batch_case_status(db, batch, legacy_id=_int_or_none(record.get("id")))
        != READY
    ]
    status = READY if not remaining else RUNNING
    if status == READY:
        cursor = total
    db.execute(
        "UPDATE protest_migration_state SET batch=?, cursor=?, total=?, status=?, "
        "updated_at=? WHERE id=1",
        (batch, cursor, total, status, utc_now()),
    )
    return {
        "batch": batch,
        "status": status,
        "processed": processed,
        "cursor": cursor,
        "total": total,
        "remaining": len(remaining),
        "results": results,
        "switched": switched,
    }


def refresh_state(
    db: sqlite3.Connection, batch: str, record_count: int
) -> dict[str, Any]:
    """启动续跑后刷新批次进度：全部案件完成即标记已完成。"""
    ensure_schema(db)
    if not db.execute("SELECT 1 FROM protest_migration_state WHERE id=1").fetchone():
        db.execute(
            "INSERT INTO protest_migration_state(id, batch, total, status, "
            "started_at, updated_at) VALUES (1,?,?,?,?,?)",
            (batch, record_count, RUNNING, utc_now(), utc_now()),
        )
    unfinished = db.execute(
        "SELECT COUNT(*) FROM protest_migration_batch WHERE batch=? AND status<>?",
        (batch, READY),
    ).fetchone()[0]
    total = max(record_count, int(db.execute(
        "SELECT COUNT(*) FROM protest_migration_batch WHERE batch=?", (batch,)
    ).fetchone()[0]))
    status = READY if not unfinished and record_count else (
        RUNNING if record_count else NOT_STARTED
    )
    db.execute(
        "UPDATE protest_migration_state SET batch=?, total=?, cursor=?, status=?, "
        "updated_at=? WHERE id=1",
        (batch, total, total if status == READY else 0, status, utc_now()),
    )
    return migration_state(db)


def migration_state(db: sqlite3.Connection) -> dict[str, Any]:
    ensure_schema(db)
    row = db.execute(
        "SELECT batch, cursor, total, status, switched, receipt_id, started_at, "
        "updated_at FROM protest_migration_state WHERE id=1"
    ).fetchone()
    if row is None:
        return {
            "batch": None, "cursor": 0, "total": 0, "status": NOT_STARTED,
            "switched": False, "receipt_id": None, "started_at": None,
            "updated_at": None,
        }
    return {
        "batch": row[0],
        "cursor": row[1],
        "total": row[2],
        "status": row[3],
        "switched": bool(row[4]),
        "receipt_id": row[5],
        "started_at": row[6],
        "updated_at": row[7],
    }




def migration_overview(db: sqlite3.Connection) -> dict[str, Any]:
    """迁移核对视图：批次内每个案件的状态、是否中途插入、错误和进度。"""
    ensure_schema(db)
    state = migration_state(db)
    rows = db.execute(
        "SELECT batch, case_no, legacy_id, source_hash, status, attempts, error, "
        "inserted_by_arbitration, inserted_at, updated_at "
        "FROM protest_migration_batch ORDER BY batch, legacy_id, case_no"
    ).fetchall()
    items = [
        {
            "batch": row[0],
            "case_no": row[1],
            "legacy_id": row[2],
            "source_hash": row[3],
            "status": row[4],
            "attempts": row[5],
            "error": row[6],
            "inserted_by_arbitration": bool(row[7]),
            "inserted_at": row[8],
            "updated_at": row[9],
        }
        for row in rows
    ]
    by_status = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    return {
        "state": state,
        "cases": items,
        "by_status": by_status,
        "inserted_by_arbitration": sum(
            1 for item in items if item["inserted_by_arbitration"]
        ),
        "errors": [item for item in items if item["error"]],
    }


def _receipt_body(db: sqlite3.Connection, batch: str) -> dict[str, Any]:
    rows = db.execute(
        "SELECT case_no FROM protest_case ORDER BY entry_id"
    ).fetchall()
    cases: list[dict[str, Any]] = []
    aggregate: list[dict[str, Any]] = []
    for (case_no,) in rows:
        view = case_view(db, case_no)
        if view is None:
            continue
        freezes = view["frozen_slots"]
        rearrange = [
            {
                "case_no": case_no,
                "slot_id": freeze["slot_id"],
                "match_name": freeze["match_name"],
                "result": freeze["result"],
                "source": freeze["source"],
            }
            for freeze in freezes
            if freeze["slot_id"] is not None
        ]
        cases.append(
            {
                "case_no": case_no,
                "legacy_id": view.get("legacy_id"),
                "entry_id": view.get("id"),
                "zone": view.get("zone") or "",
                "source": view.get("source"),
                "status": view.get("status"),
                "protester": view.get("申诉方") or "",
                "disputed_match": view.get("争议场次") or "",
                "arbitration_result": view.get("仲裁结果") or "",
                "arbitration_applied": view.get("仲裁已施加", 0),
                "frozen_slots": [
                    {
                        "slot_id": freeze["slot_id"],
                        "match_name": freeze["match_name"],
                        "result": freeze["result"],
                        "source": freeze["source"],
                    }
                    for freeze in freezes
                ],
                "rearrangeable": rearrange,
                "source_hash": db.execute(
                    "SELECT source_hash FROM protest_case WHERE case_no=?",
                    (case_no,),
                ).fetchone()[0],
            }
        )
        aggregate.extend(rearrange)
    return {
        "batch": batch,
        "case_count": len(cases),
        "freeze_count": sum(len(case["frozen_slots"]) for case in cases),
        "cases": cases,
        "rearrangeable": aggregate,
    }


def _digest(body: dict[str, Any]) -> str:
    payload = {
        key: value
        for key, value in body.items()
        if key not in ("digest", "receipt_id", "generated_at", "generated")
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_receipt(
    db: sqlite3.Connection, batch: str | None = None
) -> dict[str, Any]:
    """生成迁移核对回执；迁移未完成时返回未就绪说明，不签发回执。"""
    ensure_schema(db)
    state = migration_state(db)
    batch = batch or state.get("batch") or "P18"
    if state.get("status") != READY:
        pending = db.execute(
            "SELECT COUNT(*) FROM protest_migration_batch WHERE status<>?",
            (READY,),
        ).fetchone()[0]
        return {
            "ok": False,
            "batch": batch,
            "status": state.get("status"),
            "message": "迁移尚未完成，暂不签发核对回执",
            "remaining": max(int(state.get("total") or 0) - int(state.get("cursor") or 0), 0),
            "unfinished": int(pending or 0),
        }
    body = _receipt_body(db, batch)
    digest = _digest(body)
    # 回执按批次与内容摘要命名：同一内容重发得到同一张回执，切换可重复校验
    receipt_id = f"MIG-{batch}-{digest[:10]}"
    body["receipt_id"] = receipt_id
    body["digest"] = digest
    db.execute(
        "INSERT INTO protest_migration_receipt(receipt_id, batch, digest, body, created_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT(receipt_id) DO UPDATE SET body=excluded.body",
        (receipt_id, batch, digest,
         json.dumps(body, ensure_ascii=False, sort_keys=True), utc_now()),
    )
    db.execute(
        "UPDATE protest_migration_state SET receipt_id=?, updated_at=? "
        "WHERE id=1 AND switched=0",
        (receipt_id, utc_now()),
    )
    return {"ok": True, **body}


def verify_receipt(
    db: sqlite3.Connection, receipt: dict[str, Any]
) -> dict[str, Any]:
    """校验回执摘要；返回规范化后的回执正文。"""
    ensure_schema(db)
    if isinstance(receipt, str):
        receipt = json.loads(receipt)
    body = dict(receipt)
    body.pop("ok", None)
    digest = body.get("digest") or _digest(body)
    actual = _digest(body)
    row = db.execute(
        "SELECT digest FROM protest_migration_receipt WHERE receipt_id=?",
        (body.get("receipt_id"),),
    ).fetchone()
    return {
        "ok": actual == digest and (row is None or row[0] == digest),
        "body": body,
        "digest": digest,
        "actual": actual,
    }


def switch_service(
    db: sqlite3.Connection,
    receipt: dict[str, Any] | str,
    *,
    fail_after: int | None = None,
    fail_write_after: int | None = None,
) -> dict[str, Any]:
    """部署切换：按回执把可重排案号与场次保存到场次编排。

    * 回执摘要校验失败直接拒绝。
    * 逐案保存关联，``fail_after`` / ``fail_write_after`` 用于模拟切换故障：
      处理到第 N 个案件后抛出异常，已保存的关联保留，重试幂等。
    * 切换时以当前案件存储对账，仲裁在回执签发后新增的冻结同样会被保存。
    """
    ensure_schema(db)
    verified = verify_receipt(db, receipt)
    if not verified["ok"]:
        return {
            "ok": False,
            "message": "迁移核对回执摘要不一致，拒绝切换",
            "expected": verified["digest"],
            "actual": verified["actual"],
        }
    body = verified["body"]
    batch = body.get("batch")
    state = migration_state(db)
    if batch and state.get("batch") and batch != state.get("batch"):
        return {
            "ok": False,
            "message": f"回执批次 {batch} 与当前迁移批次 {state['batch']} 不一致",
        }
    if state.get("status") != READY:
        return {
            "ok": False,
            "message": "迁移尚未完成，不能切换",
            "status": state.get("status"),
        }

    saved = 0
    examined = 0
    reconciled = 0
    seen: set[str] = set()
    for case in body.get("cases", []):
        case_no = resolve_case_no(db, case.get("case_no"))
        if case_no is None:
            continue
        if case_no in seen:
            continue
        seen.add(case_no)
        view = case_view(db, case_no)
        if view is None:
            continue
        examined += 1
        freezes = view.get("frozen_slots", [])
        receipt_slots = {
            (item.get("slot_id"), item.get("match_name"))
            for item in case.get("frozen_slots", [])
        }
        for freeze in freezes:
            slot_id = freeze.get("slot_id")
            if slot_id is None and freeze.get("subject_key"):
                # 回执签发时只拿到争议场次名：以回执记录重新解析具体场次
                for item in case.get("rearrangeable", []):
                    if item.get("match_name") == freeze.get("match_name"):
                        slot_id = item.get("slot_id")
                        break
            if slot_id is None:
                continue
            if (slot_id, freeze.get("match_name")) not in receipt_slots:
                reconciled += 1
            if record_rearrangement(
                db, case_no, int(slot_id), freeze.get("match_name") or "",
                status="待重排", source="migration_receipt",
            ):
                saved += 1
        if fail_after is not None and examined >= fail_after:
            raise RuntimeError(
                f"切换中断：已处理 {examined} 个案件，可重排关联已保存 {saved} 条"
            )
        if fail_write_after is not None and saved >= fail_write_after:
            raise RuntimeError(
                f"切换故障：写入 {saved} 条可重排关联后中断"
            )

    # 切换只置 switched 标志，保持迁移批次本身「已完成」，回执仍可按批重发
    db.execute(
        "UPDATE protest_migration_state SET switched=1, receipt_id=?, "
        "updated_at=? WHERE id=1",
        (body.get("receipt_id"), utc_now()),
    )
    recorded = db.execute(
        "SELECT COUNT(*) FROM protest_rearrangement"
    ).fetchone()[0]
    return {
        "ok": True,
        "message": "部署切换完成，可重排案号与场次已保存",
        "batch": batch,
        "receipt_id": body.get("receipt_id"),
        "cases_examined": examined,
        "associations_saved": saved,
        "reconciled_from_current": reconciled,
        "associations_total": int(recorded or 0),
        "switched": True,
    }


def latest_receipt(db: sqlite3.Connection) -> dict[str, Any] | None:
    ensure_schema(db)
    row = db.execute(
        "SELECT body FROM protest_migration_receipt "
        "ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return json.loads(row[0])


def reconciliation(
    db: sqlite3.Connection, *, slot_id: int | None = None
) -> dict[str, Any]:
    """供场次编排对账：当前可重排关联、冻结占用和最近回执摘要。"""
    ensure_schema(db)
    if slot_id is not None:
        rearrangements = rearrangement_for_slot(db, slot_id)
        freezes = freezes_for_slot(db, slot_id)
    else:
        rearrangements = [
            dict(zip(
                ("case_no", "slot_id", "match_name", "status", "source", "recorded_at"), row
            ))
            for row in db.execute(
                "SELECT case_no, slot_id, match_name, status, source, recorded_at "
                "FROM protest_rearrangement ORDER BY slot_id, case_no"
            ).fetchall()
        ]
        freezes = [
            dict(zip(
                ("case_no", "subject_key", "slot_id", "match_name", "result",
                 "source", "applied_at"), row
            ))
            for row in db.execute(
                "SELECT case_no, subject_key, slot_id, match_name, result, source, "
                "applied_at FROM protest_slot_freeze ORDER BY applied_at"
            ).fetchall()
        ]
    receipt = latest_receipt(db)
    return {
        "state": migration_state(db),
        "receipt_id": (receipt or {}).get("receipt_id"),
        "receipt_digest": (receipt or {}).get("digest"),
        "switched": bool(receipt and migration_state(db).get("switched")),
        "rearrangement": rearrangements,
        "freezes": freezes,
        "slot_id": slot_id,
    }


def freeze_summary(db: sqlite3.Connection) -> dict[str, int]:
    ensure_schema(db)
    return {
        "cases": int(db.execute("SELECT COUNT(*) FROM protest_case").fetchone()[0]),
        "freezes": int(db.execute("SELECT COUNT(*) FROM protest_slot_freeze").fetchone()[0]),
        "arbitrations": int(db.execute("SELECT COUNT(*) FROM protest_arbitration").fetchone()[0]),
        "rearrangements": int(db.execute("SELECT COUNT(*) FROM protest_rearrangement").fetchone()[0]),
    }


def slot_for_match(
    db: sqlite3.Connection | None,
    match_name: str,
    match_slots: list[dict[str, Any]],
) -> int | None:
    """把争议场次名解析到具体场次 id：优先唯一已撤回场次，其次唯一同赛项场次。"""
    name = (match_name or "").strip()
    if not name:
        return None
    candidates = [slot for slot in match_slots if slot.get("所属赛项") == name]
    if not candidates:
        return None
    withdrawn = [slot for slot in candidates if slot.get("status") == "已撤回"]
    selected = withdrawn or candidates
    if len(selected) == 1 and selected[0].get("id") is not None:
        return int(selected[0]["id"])
    if len(withdrawn) == 1 and withdrawn[0].get("id") is not None:
        return int(withdrawn[0]["id"])
    return None
