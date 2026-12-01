"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        active = self.active.get()
        if active:
            # Reentrant: use existing DB connection for nested edits
            db, _current, _records = active
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)
        else:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                records = self.read(db, module)
                token = self.active.set((db, module, records))
                try:
                    yield
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(records, ensure_ascii=False), module),
                    )
                finally:
                    self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    @contextmanager
    def case_edit(self):
        """申诉案件表的写事务：与活跃 JSON 事务共享连接，保证镜像原子提交。"""
        active = self.active.get()
        if active:
            yield active[0]
        else:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    @contextmanager
    def case_read(self):
        """申诉案件表的读取连接：活跃事务内复用，否则独立只读。"""
        active = self.active.get()
        if active:
            yield active[0]
        else:
            with closing(self.connect()) as db:
                yield db

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def cross_read(self, module: str) -> list[dict[str, Any]]:
        """跨模块只读查询：读取任意模块的全部记录，不依赖事务上下文。"""
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def find_by_field(self, module: str, field: str, value: str) -> list[dict[str, Any]]:
        """按字段值查找指定模块中的所有匹配记录。"""
        rows = self.cross_read(module)
        return [row for row in rows if str(row.get(field, "")) == value]

    def check_venue_availability(
        self, venue_name: str, time_slot: str, exclude_slot_id: int | None = None
    ) -> tuple[bool, str]:
        """校验场地可用性：检查指定时段内是否有其他已确认场次占用。"""
        venues = self.cross_read("venue_plan")
        venue = next(
            (v for v in venues if v.get("场地名称") == venue_name), None
        )
        if venue is None:
            return False, f"场地「{venue_name}」不存在"
        if venue.get("status") != "已确认":
            return False, f"场地「{venue_name}」尚未确认"

        match_slots = self.cross_read("match_slot")
        conflicts = [
            m for m in match_slots
            if (m.get("比赛时间") or "").strip() == time_slot.strip()
            and m.get("status") == "已确认"
            and (m.get("场地名称") or "").strip() == venue_name.strip()
            and (exclude_slot_id is None or m["id"] != exclude_slot_id)
        ]
        if conflicts:
            conflict_ids = [str(m["id"]) for m in conflicts]
            return False, f"场地「{venue_name}」在时段「{time_slot}」已被场次 {', '.join(conflict_ids)} 占用"
        return True, "场地可用"

    def check_referee_availability(
        self, referee_name: str, time_slot: str, sport_event_name: str,
        exclude_slot_id: int | None = None
    ) -> tuple[bool, str]:
        """校验裁判可用性：检查裁判项目资格和时段冲突。"""
        referees = self.cross_read("referee")
        referee = next(
            (r for r in referees if r.get("裁判姓名") == referee_name), None
        )
        if referee is None:
            return False, f"裁判「{referee_name}」不存在"
        if referee.get("status") != "已确认":
            return False, f"裁判「{referee_name}」尚未确认"

        referee_events = (referee.get("执裁项目") or "").strip()
        if referee_events and referee_events != sport_event_name:
            return False, f"裁判「{referee_name}」的执裁项目为「{referee_events}」，不匹配赛项「{sport_event_name}」"

        referee_available = (referee.get("可执裁时段") or "").strip()
        # 日期级比较：裁判可执裁时段通常为日期，场次比赛时间可能包含具体时间
        if referee_available and not (time_slot.strip().startswith(referee_available)):
            return False, f"裁判「{referee_name}」的可执裁时段为「{referee_available}」，不匹配「{time_slot}」"

        match_slots = self.cross_read("match_slot")
        conflicts = [
            m for m in match_slots
            if (m.get("比赛时间") or "").strip() == time_slot.strip()
            and m.get("status") == "已确认"
            and (m.get("裁判安排") or "").strip() == referee_name.strip()
            and (exclude_slot_id is None or m["id"] != exclude_slot_id)
        ]
        if conflicts:
            return False, f"裁判「{referee_name}」在时段「{time_slot}」已有其他场次安排"
        return True, "裁判可用"

    def check_equipment_ready(
        self, equipment_names: list[str]
    ) -> tuple[bool, list[str]]:
        """校验器材准备状态：检查所需器材是否全部为「已就绪」。"""
        equipments = self.cross_read("equipment")
        not_ready = []
        for name in equipment_names:
            name = name.strip()
            if not name:
                continue
            found = [e for e in equipments if e.get("器材名称") == name]
            if not found:
                not_ready.append(f"器材「{name}」不存在")
                continue
            eq = found[0]
            if eq.get("准备状态") != "已就绪":
                not_ready.append(f"器材「{name}」未就绪（当前状态：{eq.get('准备状态', '未知')}）")
            if eq.get("status") != "已确认":
                not_ready.append(f"器材「{name}」尚未确认")
        return len(not_ready) == 0, not_ready

    def check_team_roster_reviewed(self, team_name: str) -> tuple[bool, str]:
        """校验代表队名册是否已审核。"""
        rosters = self.cross_read("team_roster")
        roster = next(
            (r for r in rosters if r.get("代表队名称") == team_name), None
        )
        if roster is None:
            return False, f"代表队「{team_name}」不存在"
        if roster.get("status") != "已确认":
            return False, f"代表队「{team_name}」名册尚未审核"
        return True, "名册已审核"

    def find_slots_by_time(self, venue_id: int | None, time_str: str) -> list[dict[str, Any]]:
        """按场地和时间段查找所有场次记录，用于冲突检测。"""
        if not time_str:
            return []
        match_slots = self.cross_read("match_slot")
        results = []
        for m in match_slots:
            m_time = (m.get("比赛时间") or "").strip()
            if m_time != time_str.strip():
                continue
            if venue_id is not None:
                venues = self.cross_read("venue_plan")
                venue_name = (m.get("场地名称") or "").strip()
                venue = next((v for v in venues if v.get("场地名称") == venue_name), None)
                if venue is None or venue.get("id") != venue_id:
                    continue
            results.append(m)
        return results

    def count_athletes_by_team(self, team_id: int) -> int:
        """统计某代表队下的运动员总数。"""
        rosters = self.cross_read("team_roster")
        team = next((r for r in rosters if r.get("id") == team_id), None)
        if team is None:
            return 0
        team_name = (team.get("代表队名称") or "").strip()
        athletes = self.cross_read("athlete")
        return sum(1 for a in athletes if (a.get("所属队伍") or "").strip() == team_name)

    def get_scores_for_match(self, match_id: int) -> list[dict[str, Any]]:
        """获取指定场次下所有已确认的成绩记录。"""
        match_slots = self.cross_read("match_slot")
        match = next((m for m in match_slots if m.get("id") == match_id), None)
        if match is None:
            return []
        event_name = (match.get("所属赛项") or "").strip()
        score_entries = self.cross_read("score_entry")
        return [
            s for s in score_entries
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == event_name
        ]

    def recalculate_ranking(self, event_id: int) -> dict[str, Any]:
        """根据指定赛项已确认的成绩重新计算排名。"""
        events = self.cross_read("sport_event")
        event = next((e for e in events if e.get("id") == event_id), None)
        if event is None:
            return {"ok": False, "message": f"赛项 {event_id} 不存在"}

        event_name = (event.get("项目名称") or "").strip()
        score_entries = self.cross_read("score_entry")
        event_scores = [
            s for s in score_entries
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == event_name
        ]

        # 径赛：分数越小排名越靠前（时间）；田赛：分数越大排名越靠前（距离/分数）
        sport_type = (event.get("组别分类") or "")
        reverse = False
        # 短跑类：按时间升序（小越好）
        if any(kw in event_name for kw in ["跑", "接力", "游泳", "跳水"]):
            reverse = False
        else:
            # 跳远、铅球等：按成绩降序（大越好）
            reverse = True

        ranked = sorted(
            event_scores,
            key=lambda x: float(str(x.get("得分", "0")).strip() or "0"),
            reverse=reverse,
        )

        result_stats = {
            "event_id": event_id,
            "event_name": event_name,
            "total_scores": len(ranked),
            "rankings": []
        }

        for idx, entry in enumerate(ranked):
            result_stats["rankings"].append({
                "rank": idx + 1,
                "participant": entry.get("参赛方", ""),
                "score": entry.get("得分", ""),
                "match_id": entry.get("对应场次", ""),
            })

        return {"ok": True, "data": result_stats}

    def recalculate_rankings(self, event_name: str) -> list[dict[str, Any]]:
        """根据成绩录入数据重新计算排名。"""
        score_entries = [
            s for s in self.cross_read("score_entry")
            if s.get("status") == "已确认"
        ]
        event_scores = [
            s for s in score_entries
            if (s.get("对应场次") or "").strip() == event_name.strip()
        ]
        # Sort by score descending (higher score = better rank)
        ranked = sorted(
            event_scores,
            key=lambda x: float(str(x.get("得分", "0")).strip() or "0"),
            reverse=True,
        )
        rankings = []
        for idx, entry in enumerate(ranked):
            rankings.append({
                "rank": idx + 1,
                "participant": entry.get("参赛方", ""),
                "score": entry.get("得分", ""),
                "match_slot": entry.get("对应场次", ""),
            })
        return rankings

    def write_to_module(self, module: str, records: list[dict]) -> None:
        """将 records 写入某个模块，使用当前活跃事务。"""
        active = self.active.get()
        if active:
            db, _, _ = active
            db.execute(
                "UPDATE modules SET records=? WHERE name=?",
                (json.dumps(records, ensure_ascii=False), module),
            )
        else:
            with closing(self.connect()) as db, db:
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )

    def read_current(self, module: str) -> list[dict[str, Any]]:
        """通过活跃事务连接读取模块当前数据。"""
        active = self.active.get()
        if active:
            db, _, _ = active
            return self.read(db, module)
        return self.cross_read(module)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()