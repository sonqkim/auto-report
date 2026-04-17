"""
Auto Daily Report - Python 변환본
원본: main.js (Electron 앱 백엔드 로직)

이 모듈은 Electron IPC 핸들러 로직을 Python 함수로 변환한 것입니다.
Electron의 GUI 부분(BrowserWindow, Tray 등)은 제외하고
데이터 처리, 파일 I/O, 이메일 발송, 스케줄링 로직만 포함합니다.
"""

import os
import json
import time
import math
import random
import threading
import smtplib
import logging
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
from typing import Optional, Any

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 앱 데이터 경로 설정
# ---------------------------------------------------------------------------

APP_DATA_DIR = Path(os.environ.get("APPDATA", Path.home() / ".config")) / "AutoDailyReport"
APP_DATA_DIR.mkdir(parents=True, exist_ok=True)


def get_user_data_path() -> Path:
    return APP_DATA_DIR / "user-info.json"


def get_todo_data_path() -> Path:
    return APP_DATA_DIR / "todo-list.json"


def get_email_config_path() -> Path:
    return APP_DATA_DIR / "email-config.json"


def get_monthly_goals_path() -> Path:
    return APP_DATA_DIR / "monthly-goals.json"


def get_special_note_path() -> Path:
    return APP_DATA_DIR / "special-note.json"


def get_weekly_data_path() -> Path:
    return APP_DATA_DIR / "weekly-data.json"


def get_send_state_path() -> Path:
    return APP_DATA_DIR / "send-state.json"


def get_todo_migration_state_path() -> Path:
    return APP_DATA_DIR / "todo-migrations.json"


# ---------------------------------------------------------------------------
# 날짜 유틸리티
# ---------------------------------------------------------------------------

def get_local_date_string(dt: Optional[datetime] = None) -> str:
    """로컬 시간 기준 날짜 문자열 반환 (YYYY-MM-DD)"""
    if dt is None:
        dt = datetime.now()
    return dt.strftime("%Y-%m-%d")


def get_days_diff_from_iso_dates(start_iso: str, end_iso: str) -> float:
    """두 ISO 날짜 문자열 사이의 일수 차이 반환"""
    try:
        start = datetime.fromisoformat(start_iso)
        end = datetime.fromisoformat(end_iso)
        diff = (end - start).total_seconds() / (24 * 60 * 60)
        return round(diff)
    except (ValueError, TypeError):
        return float("nan")


def get_weekly_cycle_range(base_date: Optional[datetime] = None) -> dict:
    """화요일 기준 주간 사이클 범위 반환"""
    if base_date is None:
        base_date = datetime.now()
    today = base_date.replace(hour=0, minute=0, second=0, microsecond=0)
    # 0=월, 1=화, ..., 6=일 (Python)
    # 화요일(1)을 기준으로 사이클 시작
    # JS: (day + 5) % 7 에서 day는 0=일, 1=월, ..., 6=토
    # Python: 0=월, 1=화, 2=수, 3=목, 4=금, 5=토, 6=일
    # 화요일(weekday=1)을 주 시작으로: days_since_tuesday = (weekday + 6) % 7
    days_since_tuesday = (today.weekday() + 6) % 7
    cycle_start = today - timedelta(days=days_since_tuesday)
    cycle_end = cycle_start + timedelta(days=6)
    return {"cycleStart": cycle_start, "cycleEnd": cycle_end}


def create_week_key(base_date: Optional[datetime] = None) -> str:
    """주간 키 생성 (사이클 시작일 기준)"""
    if base_date is None:
        base_date = datetime.now()
    cycle = get_weekly_cycle_range(base_date)
    return get_local_date_string(cycle["cycleStart"])


def get_weekly_cycle_key_from_date(date_str: str) -> str:
    """날짜 문자열로부터 주간 사이클 키 반환"""
    try:
        dt = datetime.fromisoformat(date_str)
        cycle = get_weekly_cycle_range(dt)
        return get_local_date_string(cycle["cycleStart"])
    except (ValueError, TypeError):
        return ""


# ---------------------------------------------------------------------------
# ID 생성
# ---------------------------------------------------------------------------

def create_unique_id() -> int:
    """고유 ID 생성 (타임스탬프 + 랜덤)"""
    return int(time.time() * 1000) + random.randint(0, 999999)


# ---------------------------------------------------------------------------
# 발송 상태 관리
# ---------------------------------------------------------------------------

def normalize_send_state(state: Any) -> dict:
    if not isinstance(state, dict):
        state = {}
    return {
        "lastManualDailyRequestAt": state.get("lastManualDailyRequestAt") if isinstance(state.get("lastManualDailyRequestAt"), str) else None,
        "lastManualDailySentAt": state.get("lastManualDailySentAt") if isinstance(state.get("lastManualDailySentAt"), str) else None,
        "lastAutoDailySentAt": state.get("lastAutoDailySentAt") if isinstance(state.get("lastAutoDailySentAt"), str) else None,
    }


def read_send_state() -> dict:
    path = get_send_state_path()
    if not path.exists():
        return normalize_send_state({})
    try:
        return normalize_send_state(json.loads(path.read_text("utf-8")))
    except Exception:
        return normalize_send_state({})


def write_send_state(state: dict) -> dict:
    path = get_send_state_path()
    normalized = normalize_send_state(state)
    path.write_text(json.dumps(normalized, indent=2, ensure_ascii=False), "utf-8")
    return normalized


def record_daily_send_request(requested_at: Optional[datetime] = None) -> dict:
    """수동 발송 요청 기록"""
    if requested_at is None:
        requested_at = datetime.now()
    state = read_send_state()
    state["lastManualDailyRequestAt"] = requested_at.isoformat()
    return write_send_state(state)


def record_daily_send_success(is_auto: bool = False, sent_at: Optional[datetime] = None) -> dict:
    """발송 성공 기록"""
    if sent_at is None:
        sent_at = datetime.now()
    state = read_send_state()
    if is_auto:
        state["lastAutoDailySentAt"] = sent_at.isoformat()
    else:
        state["lastManualDailySentAt"] = sent_at.isoformat()
    return write_send_state(state)


def should_skip_scheduled_daily_send(hour: int, minute: int, now: Optional[datetime] = None) -> bool:
    """오늘 수동 발송이 이미 있었으면 자동 발송 건너뛰기"""
    if now is None:
        now = datetime.now()
    state = read_send_state()
    if not state.get("lastManualDailyRequestAt"):
        return False
    try:
        manual_request_at = datetime.fromisoformat(state["lastManualDailyRequestAt"])
    except (ValueError, TypeError):
        return False
    if get_local_date_string(manual_request_at) != get_local_date_string(now):
        return False
    scheduled_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return manual_request_at < scheduled_at


# ---------------------------------------------------------------------------
# 마이그레이션 상태 관리
# ---------------------------------------------------------------------------

def normalize_todo_migration_state(state: Any) -> dict:
    if not isinstance(state, dict):
        state = {}
    return {"rootTaskBackfillV1": bool(state.get("rootTaskBackfillV1", False))}


def read_todo_migration_state() -> dict:
    path = get_todo_migration_state_path()
    if not path.exists():
        return normalize_todo_migration_state({})
    try:
        return normalize_todo_migration_state(json.loads(path.read_text("utf-8")))
    except Exception:
        return normalize_todo_migration_state({})


def write_todo_migration_state(state: dict) -> dict:
    path = get_todo_migration_state_path()
    normalized = normalize_todo_migration_state(state)
    path.write_text(json.dumps(normalized, indent=2), "utf-8")
    return normalized


# ---------------------------------------------------------------------------
# 투두 관련 유틸리티
# ---------------------------------------------------------------------------

def normalize_todo_text(text: Any) -> str:
    """투두 텍스트 정규화 (소문자, 앞뒤 공백 제거)"""
    return text.strip().lower() if isinstance(text, str) else ""


def ensure_root_task_id(todo: dict) -> bool:
    """rootTaskId가 없으면 설정"""
    if not isinstance(todo, dict):
        return False
    existing = todo.get("rootTaskId")
    root_task_id = (
        existing if isinstance(existing, int) and math.isfinite(existing)
        else (todo["id"] if isinstance(todo.get("id"), int) and math.isfinite(todo["id"])
              else create_unique_id())
    )
    if todo.get("rootTaskId") == root_task_id:
        return False
    todo["rootTaskId"] = root_task_id
    return True


def normalize_children(children: Any) -> list:
    """자식 항목 정규화 및 order 정렬"""
    if not isinstance(children, list):
        return []
    normalized = []
    for index, child in enumerate(children):
        if not isinstance(child, dict):
            child = {}
        order_val = child.get("order")
        normalized.append({
            **child,
            "id": child["id"] if isinstance(child.get("id"), int) and math.isfinite(child["id"]) else create_unique_id(),
            "text": child["text"] if isinstance(child.get("text"), str) else "",
            "completed": bool(child.get("completed", False)),
            "weekly": bool(child.get("weekly", False)),
            "order": order_val if isinstance(order_val, (int, float)) and math.isfinite(order_val) else index,
            "remark": child["remark"] if isinstance(child.get("remark"), str) else "",
        })
    normalized.sort(key=lambda c: (
        c["order"] if isinstance(c.get("order"), (int, float)) and math.isfinite(c["order"]) else float("inf"),
        c["id"]
    ))
    for idx, child in enumerate(normalized):
        child["order"] = idx
    return normalized


def clone_children_for_new_day(children: Any) -> list:
    """새날을 위한 자식 항목 복사 (완료 상태 초기화, 새 ID 부여)"""
    normalized = normalize_children(children)
    return [
        {**child, "id": create_unique_id(), "completed": False, "order": idx}
        for idx, child in enumerate(normalized)
    ]


def sync_todo_completion(todo: dict) -> bool:
    """자식 항목의 완료 상태를 기반으로 부모 완료 상태 동기화"""
    children = normalize_children(todo.get("children"))
    modified = False

    if not isinstance(todo.get("children"), list) or json.dumps(todo["children"], sort_keys=True) != json.dumps(children, sort_keys=True):
        todo["children"] = children
        modified = True

    if children:
        all_completed = all(bool(child.get("completed")) for child in children)
        if bool(todo.get("completed")) != all_completed:
            todo["completed"] = all_completed
            modified = True

    return modified


def backfill_legacy_root_task_ids(todos: list) -> bool:
    """레거시 데이터의 rootTaskId 소급 적용"""
    if not todos:
        return False

    groups: dict[str, list] = {}
    for todo in todos:
        if not isinstance(todo, dict):
            continue
        text_key = normalize_todo_text(todo.get("text"))
        date_key = todo.get("date") if isinstance(todo.get("date"), str) else ""
        if not text_key or not date_key:
            continue
        cycle_key = get_weekly_cycle_key_from_date(date_key)
        if not cycle_key:
            continue
        key = f"{cycle_key}|{text_key}"
        groups.setdefault(key, []).append(todo)

    modified = False
    for items in groups.values():
        ordered = sorted(items, key=lambda t: (
            t.get("date", ""),
            t.get("order", float("inf")) if isinstance(t.get("order"), (int, float)) else float("inf"),
            t.get("id", 0)
        ))

        chain_root_task_id = None
        prev_date = None

        for todo in ordered:
            current_root_task_id = (
                todo["rootTaskId"] if isinstance(todo.get("rootTaskId"), int) and math.isfinite(todo["rootTaskId"])
                else todo.get("id")
            )
            day_diff = get_days_diff_from_iso_dates(prev_date, todo["date"]) if prev_date else float("nan")
            should_start_new_chain = math.isnan(day_diff) or day_diff <= 0 or day_diff > 7

            if chain_root_task_id is None or should_start_new_chain:
                chain_root_task_id = current_root_task_id
            elif isinstance(chain_root_task_id, int) and math.isfinite(chain_root_task_id):
                if todo.get("rootTaskId") != chain_root_task_id:
                    todo["rootTaskId"] = chain_root_task_id
                    modified = True

            prev_date = todo.get("date")

    return modified


# ---------------------------------------------------------------------------
# 이메일 설정 관리
# ---------------------------------------------------------------------------

DEFAULT_DOCUMENTS_DIR = Path.home() / "Documents" / "DailyAutoReport"


def init_email_config():
    """이메일 설정 파일 초기화"""
    config_path = get_email_config_path()
    if not config_path.exists():
        default_save_path = str(DEFAULT_DOCUMENTS_DIR)
        default_weekly_save_path = str(DEFAULT_DOCUMENTS_DIR / "Weekly")
        default_config = {
            "host": "smtp.gmail.com",
            "port": 587,
            "secure": False,
            "user": "",
            "pass": "",
            "to": "",
            "savePath": default_save_path,
            "weeklySavePath": default_weekly_save_path,
            "body": "총장님 안녕하십니까\n{username}입니다.\n금일 업무일지 송부드립니다.\n\n오늘도 고생하셨습니다.",
            "scheduledTime": "",
            "weeklyDay": "",
            "weeklyTime": "",
        }
        config_path.write_text(json.dumps(default_config, indent=2, ensure_ascii=False), "utf-8")
        logger.info("이메일 설정 파일 초기화 완료")


def read_email_config() -> dict:
    """이메일 설정 읽기"""
    config_path = get_email_config_path()
    if not config_path.exists():
        return {}
    try:
        return json.loads(config_path.read_text("utf-8"))
    except Exception:
        return {}


def save_settings(config: dict) -> dict:
    """설정 저장 및 스케줄 재설정"""
    config_path = get_email_config_path()
    current_config = read_email_config()
    new_config = {**current_config, **config}
    config_path.write_text(json.dumps(new_config, indent=2, ensure_ascii=False), "utf-8")
    schedule_email_job()
    return {"success": True}


# ---------------------------------------------------------------------------
# 사용자 정보 관리
# ---------------------------------------------------------------------------

def login(team: str, name: str, rank: str) -> dict:
    """로그인 처리"""
    file_path = get_user_data_path()
    today = datetime.now().strftime("%Y. %m. %d.")
    last_run_date = today

    if file_path.exists():
        try:
            existing = json.loads(file_path.read_text("utf-8"))
            if existing.get("lastRunDate"):
                last_run_date = existing["lastRunDate"]
        except Exception:
            pass

    user_info = {"team": team, "name": name, "rank": rank, "lastRunDate": last_run_date}
    file_path.write_text(json.dumps(user_info, ensure_ascii=False), "utf-8")
    return {"success": True, "message": f"환영합니다, {team}팀 {name} {rank}님!"}


def logout() -> dict:
    """로그아웃 처리"""
    file_path = get_user_data_path()
    if file_path.exists():
        try:
            file_path.unlink()
        except Exception as e:
            logger.error(f"로그아웃 실패: {e}")
            return {"success": False}
    return {"success": True}


def check_login() -> dict:
    """로그인 상태 확인"""
    user_path = get_user_data_path()
    today = datetime.now().strftime("%Y. %m. %d.")

    if user_path.exists():
        try:
            user_info = json.loads(user_path.read_text("utf-8"))
            if user_info.get("lastRunDate") != today:
                user_info["lastRunDate"] = today
                user_path.write_text(json.dumps(user_info, ensure_ascii=False), "utf-8")
            email_config = read_email_config()
            return {"loggedIn": True, "userInfo": user_info, "emailConfig": email_config}
        except Exception:
            pass
    return {"loggedIn": False}


def get_user_name() -> str:
    """현재 로그인된 사용자 이름 반환"""
    user_path = get_user_data_path()
    if user_path.exists():
        try:
            user_info = json.loads(user_path.read_text("utf-8"))
            return user_info.get("name", "User")
        except Exception:
            pass
    return "User"


# ---------------------------------------------------------------------------
# 투두 리스트 관리
# ---------------------------------------------------------------------------

def get_todos() -> list:
    """투두 리스트 불러오기 (업무 승계 로직 포함)"""
    file_path = get_todo_data_path()
    if not file_path.exists():
        return []

    try:
        raw_data = file_path.read_text("utf-8")
        todos = json.loads(raw_data)
        if not isinstance(todos, list):
            todos = []
    except Exception:
        todos = []

    today = get_local_date_string()
    modified = False
    migration_state = read_todo_migration_state()

    # 1. 날짜 없는 항목 오늘 날짜로 설정 및 데이터 정규화
    for t in todos:
        if not isinstance(t, dict):
            continue
        if not t.get("date"):
            t["date"] = today
            modified = True
        if ensure_root_task_id(t):
            modified = True
        normalized_children = normalize_children(t.get("children"))
        if not isinstance(t.get("children"), list) or json.dumps(t["children"], sort_keys=True) != json.dumps(normalized_children, sort_keys=True):
            t["children"] = normalized_children
            modified = True
        if not isinstance(t.get("remark"), str):
            t["remark"] = ""
            modified = True
        if sync_todo_completion(t):
            modified = True

    if not migration_state.get("rootTaskBackfillV1"):
        if backfill_legacy_root_task_ids(todos):
            modified = True
        migration_state["rootTaskBackfillV1"] = True
        write_todo_migration_state(migration_state)

    # 2. 업무 승계 로직
    today_todo_by_text: dict[str, dict] = {
        t["text"]: t for t in todos if isinstance(t, dict) and t.get("date") == today
    }
    today_todos_orders = [
        t.get("order", -1) for t in todos
        if isinstance(t, dict) and t.get("date") == today and isinstance(t.get("order"), (int, float))
    ]
    next_today_order = (max(today_todos_orders) + 1) if today_todos_orders else 0

    past_todos = [t for t in todos if isinstance(t, dict) and t.get("date", "") < today]

    if past_todos:
        past_todos.sort(key=lambda t: t.get("date", ""), reverse=True)
        last_active_date = past_todos[0]["date"]
        last_day_todos = [t for t in past_todos if t.get("date") == last_active_date]

        ids_to_remove: set = set()

        for t in last_day_todos:
            today_todo = today_todo_by_text.get(t.get("text", ""))
            children = normalize_children(t.get("children"))
            has_children = len(children) > 0
            incomplete_children = [c for c in children if not c.get("completed")]
            completed_children = [c for c in children if c.get("completed")]

            should_carry = (len(incomplete_children) > 0) if has_children else not t.get("completed")

            # 2-1) pinned 업무: 복사
            if t.get("pinned"):
                if today_todo:
                    if not today_todo.get("pinned"):
                        today_todo["pinned"] = True
                        modified = True
                    continue

                new_todo = {
                    **t,
                    "text": t.get("text", ""),
                    "completed": False,
                    "id": create_unique_id(),
                    "rootTaskId": t["rootTaskId"] if isinstance(t.get("rootTaskId"), int) else t.get("id"),
                    "date": today,
                    "pinned": True,
                    "weekly": bool(t.get("weekly")),
                    "remark": "",
                    "children": clone_children_for_new_day(t.get("children")),
                    "order": next_today_order,
                }
                next_today_order += 1
                todos.append(new_todo)
                today_todo_by_text[t.get("text", "")] = new_todo
                modified = True
                continue

            # 2-2) 일반 업무 승계
            if should_carry:
                if today_todo:
                    if has_children and completed_children:
                        if len(t.get("children", [])) != len(completed_children):
                            t["children"] = completed_children
                            t["completed"] = True
                            modified = True
                    else:
                        ids_to_remove.add(t.get("id"))
                        modified = True
                    continue

                if has_children and completed_children:
                    new_todo = {
                        **t,
                        "id": create_unique_id(),
                        "rootTaskId": t["rootTaskId"] if isinstance(t.get("rootTaskId"), int) else t.get("id"),
                        "date": today,
                        "children": clone_children_for_new_day(incomplete_children),
                        "completed": False,
                        "order": next_today_order,
                    }
                    next_today_order += 1
                    todos.append(new_todo)
                    today_todo_by_text[new_todo.get("text", "")] = new_todo
                    t["children"] = completed_children
                    sync_todo_completion(t)
                    modified = True
                else:
                    t["date"] = today
                    t["order"] = next_today_order
                    next_today_order += 1
                    t["completed"] = False
                    today_todo_by_text[t.get("text", "")] = t
                    modified = True

        if ids_to_remove:
            todos = [t for t in todos if t.get("id") not in ids_to_remove]

    if modified:
        file_path.write_text(json.dumps(todos, indent=2, ensure_ascii=False), "utf-8")

    return todos


def save_todos(todos: list) -> None:
    """투두 리스트 저장"""
    file_path = get_todo_data_path()
    if not isinstance(todos, list):
        todos = []

    normalized = []
    for todo in todos:
        if not isinstance(todo, dict):
            continue
        root_task_id = (
            todo["rootTaskId"] if isinstance(todo.get("rootTaskId"), int) and math.isfinite(todo["rootTaskId"])
            else (todo["id"] if isinstance(todo.get("id"), int) and math.isfinite(todo.get("id", float("nan"))) else create_unique_id())
        )
        next_todo = {**todo, "rootTaskId": root_task_id, "children": normalize_children(todo.get("children"))}
        sync_todo_completion(next_todo)
        normalized.append(next_todo)

    try:
        file_path.write_text(json.dumps(normalized, ensure_ascii=False), "utf-8")
    except Exception as e:
        logger.error(f"투두 저장 실패: {e}")


# ---------------------------------------------------------------------------
# 월간 목표 관리
# ---------------------------------------------------------------------------

def get_monthly_goals() -> str:
    """월간 목표 불러오기"""
    file_path = get_monthly_goals_path()
    if file_path.exists():
        try:
            return file_path.read_text("utf-8")
        except Exception:
            pass
    return ""


def save_monthly_goals(content: str) -> None:
    """월간 목표 저장"""
    try:
        get_monthly_goals_path().write_text(content, "utf-8")
    except Exception as e:
        logger.error(f"월간 목표 저장 실패: {e}")


# ---------------------------------------------------------------------------
# 특이사항 관리
# ---------------------------------------------------------------------------

def get_special_note() -> str:
    """특이사항 불러오기"""
    file_path = get_special_note_path()
    if file_path.exists():
        try:
            return file_path.read_text("utf-8")
        except Exception:
            pass
    return ""


def save_special_note(content: str) -> None:
    """특이사항 저장"""
    try:
        get_special_note_path().write_text(content, "utf-8")
    except Exception as e:
        logger.error(f"특이사항 저장 실패: {e}")


# ---------------------------------------------------------------------------
# 주간 보고 데이터 관리
# ---------------------------------------------------------------------------

def normalize_weekly_record(record: Any) -> dict:
    """주간 보고 레코드 정규화"""
    if not isinstance(record, dict):
        record = {}
    base_date_str = record.get("cycleStartDate")
    try:
        base_date = datetime.fromisoformat(base_date_str) if isinstance(base_date_str, str) else datetime.now()
    except ValueError:
        base_date = datetime.now()

    cycle = get_weekly_cycle_range(base_date)
    cycle_start = cycle["cycleStart"]
    cycle_end = cycle["cycleEnd"]

    week_key = record.get("weekKey") if isinstance(record.get("weekKey"), str) and record.get("weekKey") else get_local_date_string(cycle_start)
    status = "finalized" if record.get("status") == "finalized" else "draft"

    raw_plans = record.get("plans", [])
    plans = [
        {
            "content": p.get("content", "") if isinstance(p, dict) and isinstance(p.get("content"), str) else "",
            "note": p.get("note", "") if isinstance(p, dict) and isinstance(p.get("note"), str) else "",
        }
        for p in raw_plans
    ] if isinstance(raw_plans, list) else []

    return {
        "weekKey": week_key,
        "cycleStartDate": get_local_date_string(cycle_start),
        "cycleEndDate": get_local_date_string(cycle_end),
        "plans": plans,
        "note": record.get("note", "") if isinstance(record.get("note"), str) else "",
        "status": status,
        "createdAt": record.get("createdAt") if isinstance(record.get("createdAt"), str) else datetime.now().isoformat(),
        "updatedAt": record.get("updatedAt") if isinstance(record.get("updatedAt"), str) else datetime.now().isoformat(),
        "finalizedAt": record.get("finalizedAt") if (status == "finalized" and isinstance(record.get("finalizedAt"), str)) else None,
    }


def create_weekly_record(base_date: Optional[datetime] = None, overrides: Optional[dict] = None) -> dict:
    """새 주간 보고 레코드 생성"""
    if base_date is None:
        base_date = datetime.now()
    if overrides is None:
        overrides = {}
    cycle = get_weekly_cycle_range(base_date)
    now_iso = datetime.now().isoformat()
    return normalize_weekly_record({
        "weekKey": get_local_date_string(cycle["cycleStart"]),
        "cycleStartDate": get_local_date_string(cycle["cycleStart"]),
        "cycleEndDate": get_local_date_string(cycle["cycleEnd"]),
        "plans": [],
        "note": "",
        "status": "draft",
        "createdAt": now_iso,
        "updatedAt": now_iso,
        "finalizedAt": None,
        **overrides,
    })


def read_weekly_store() -> dict:
    """주간 보고 저장소 읽기"""
    file_path = get_weekly_data_path()
    if not file_path.exists():
        return {"version": 2, "records": []}
    try:
        parsed = json.loads(file_path.read_text("utf-8"))
        if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            return {
                "version": 2,
                "records": sorted(
                    [normalize_weekly_record(r) for r in parsed["records"]],
                    key=lambda r: r["weekKey"]
                ),
            }
        # 이전 단일 초안 포맷 마이그레이션
        if isinstance(parsed, dict) and (isinstance(parsed.get("plans"), list) or isinstance(parsed.get("note"), str)):
            migrated = create_weekly_record(datetime.now(), {
                "plans": parsed.get("plans", []) if isinstance(parsed.get("plans"), list) else [],
                "note": parsed.get("note", "") if isinstance(parsed.get("note"), str) else "",
            })
            return {"version": 2, "records": [migrated]}
    except Exception:
        pass
    return {"version": 2, "records": []}


def write_weekly_store(store: dict) -> dict:
    """주간 보고 저장소 쓰기"""
    file_path = get_weekly_data_path()
    records = store.get("records", []) if isinstance(store, dict) else []
    normalized = {
        "version": 2,
        "records": sorted(
            [normalize_weekly_record(r) for r in records],
            key=lambda r: r["weekKey"]
        ),
    }
    file_path.write_text(json.dumps(normalized, indent=2, ensure_ascii=False), "utf-8")
    return normalized


def get_weekly_record_by_week_key(store: dict, week_key: str, create_if_missing: bool = False) -> Optional[dict]:
    """weekKey로 주간 레코드 조회"""
    for record in store.get("records", []):
        if record.get("weekKey") == week_key:
            return record
    if create_if_missing:
        try:
            new_record = create_weekly_record(datetime.fromisoformat(week_key))
        except ValueError:
            new_record = create_weekly_record()
        store.setdefault("records", []).append(new_record)
        return new_record
    return None


def get_current_weekly_record(store: dict, create_if_missing: bool = True) -> Optional[dict]:
    """현재 주간 레코드 조회"""
    week_key = create_week_key()
    return get_weekly_record_by_week_key(store, week_key, create_if_missing)


def get_pending_weekly_record(store: dict) -> Optional[dict]:
    """미확정 과거 주간 레코드 조회"""
    current_week_key = create_week_key()
    pending = [
        r for r in store.get("records", [])
        if r.get("weekKey", "") < current_week_key and r.get("status") != "finalized"
    ]
    pending.sort(key=lambda r: r.get("weekKey", ""), reverse=True)
    return pending[0] if pending else None


def get_weekly_status() -> dict:
    """주간 보고 상태 조회"""
    store = write_weekly_store(read_weekly_store())
    current_record = get_current_weekly_record(store, True)
    pending_record = get_pending_weekly_record(store)
    return {"currentRecord": current_record, "pendingRecord": pending_record}


def get_weekly_data(request: Optional[dict] = None) -> dict:
    """주간 데이터 불러오기"""
    store = write_weekly_store(read_weekly_store())
    target = request.get("target") if isinstance(request, dict) else None
    record = None

    if isinstance(request, dict) and isinstance(request.get("weekKey"), str) and request["weekKey"]:
        record = get_weekly_record_by_week_key(store, request["weekKey"], True)
    elif target == "pending":
        record = get_pending_weekly_record(store)
    else:
        record = get_current_weekly_record(store, True)

    return {
        "record": record,
        "currentRecord": get_current_weekly_record(store, True),
        "pendingRecord": get_pending_weekly_record(store),
    }


def save_weekly_data(data: dict) -> dict:
    """주간 데이터 저장"""
    store = read_weekly_store()
    requested_week_key = (
        data.get("weekKey") if isinstance(data, dict) and isinstance(data.get("weekKey"), str) and data["weekKey"]
        else create_week_key()
    )
    record = get_weekly_record_by_week_key(store, requested_week_key, True)

    if record is None:
        return {"success": False}

    raw_plans = data.get("plans", []) if isinstance(data, dict) else []
    record["plans"] = [
        {
            "content": p.get("content", "") if isinstance(p, dict) and isinstance(p.get("content"), str) else "",
            "note": p.get("note", "") if isinstance(p, dict) and isinstance(p.get("note"), str) else "",
        }
        for p in raw_plans
    ] if isinstance(raw_plans, list) else []
    record["note"] = data.get("note", "") if isinstance(data, dict) and isinstance(data.get("note"), str) else ""
    if record.get("status") != "finalized":
        record["status"] = "draft"
    record["updatedAt"] = datetime.now().isoformat()

    normalized_store = write_weekly_store(store)
    saved_record = next(
        (r for r in normalized_store["records"] if r.get("weekKey") == record.get("weekKey")),
        record
    )
    return {"success": True, "record": saved_record}


def finalize_weekly_data(data: dict) -> dict:
    """주간 데이터 마감 처리"""
    store = read_weekly_store()
    requested_week_key = (
        data.get("weekKey") if isinstance(data, dict) and isinstance(data.get("weekKey"), str) and data["weekKey"]
        else create_week_key()
    )
    record = get_weekly_record_by_week_key(store, requested_week_key, True)

    if record is None:
        return {"success": False}

    now_iso = datetime.now().isoformat()
    record["status"] = "finalized"
    record["finalizedAt"] = now_iso
    record["updatedAt"] = now_iso

    normalized_store = write_weekly_store(store)
    saved_record = next(
        (r for r in normalized_store["records"] if r.get("weekKey") == record.get("weekKey")),
        record
    )
    return {
        "success": True,
        "record": saved_record,
        "currentRecord": get_current_weekly_record(normalized_store, True),
        "pendingRecord": get_pending_weekly_record(normalized_store),
    }


# ---------------------------------------------------------------------------
# PDF 저장 및 이메일 발송
# ---------------------------------------------------------------------------

def get_save_path(is_weekly: bool = False) -> Path:
    """저장 경로 반환"""
    config = read_email_config()
    if is_weekly and config.get("weeklySavePath"):
        save_dir = Path(config["weeklySavePath"])
    elif config.get("savePath"):
        save_dir = Path(config["savePath"])
    else:
        save_dir = DEFAULT_DOCUMENTS_DIR

    now = datetime.now()
    year_dir = save_dir / f"{now.year}년"
    month_dir = year_dir / f"{now.month:02d}월"
    month_dir.mkdir(parents=True, exist_ok=True)
    return month_dir


def get_pdf_filename(is_weekly: bool = False, user_name: str = "User") -> str:
    """PDF 파일명 생성"""
    now = datetime.now()
    yy = str(now.year)[-2:]
    mm = f"{now.month:02d}"
    dd = f"{now.day:02d}"
    if is_weekly:
        return f"{user_name}_{yy}{mm}{dd}_주간업무보고.pdf"
    return f"{user_name}_{yy}{mm}{dd}_업무일지.pdf"


def send_email_with_attachment(file_path: Path, is_weekly: bool = False, is_auto: bool = False) -> dict:
    """이메일 발송 (PDF 첨부)"""
    config = read_email_config()
    user_name = get_user_name()

    if not config.get("user") or not config.get("pass") or not config.get("to"):
        return {
            "success": True,
            "emailSent": False,
            "message": "이메일 설정(Settings)이 완료되지 않아 파일만 저장되었습니다.",
        }

    if not get_user_data_path().exists():
        return {
            "success": True,
            "emailSent": False,
            "message": "로그아웃 상태에서는 이메일 발송이 차단되어 파일만 저장되었습니다.",
        }

    try:
        mail_body = config.get("body", "총장님 안녕하십니까\n{username}입니다.\n금일 업무일지 송부드립니다.\n\n오늘도 고생하셨습니다.")
        mail_body = mail_body.replace("{username}", user_name)

        file_name = file_path.name
        subject = f"[주간업무보고] {file_name.replace('.pdf', '')}" if is_weekly else f"[업무일지] {file_name.replace('.pdf', '')}"

        msg = MIMEMultipart()
        msg["From"] = config["user"]
        msg["To"] = config["to"]
        msg["Subject"] = subject
        msg.attach(MIMEText(mail_body, "plain", "utf-8"))

        with open(file_path, "rb") as f:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", f'attachment; filename="{file_name}"')
            msg.attach(part)

        port = int(config.get("port", 587))
        host = config.get("host", "smtp.gmail.com")
        secure = config.get("secure", False)

        if secure:
            with smtplib.SMTP_SSL(host, port) as server:
                server.login(config["user"], config["pass"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port) as server:
                server.ehlo()
                server.starttls()
                server.login(config["user"], config["pass"])
                server.send_message(msg)

        if not is_weekly:
            record_daily_send_success(is_auto=is_auto)

        return {
            "success": True,
            "emailSent": True,
            "message": "파일 저장 및 이메일 발송이 완료되었습니다.",
        }

    except Exception as e:
        logger.error(f"이메일 발송 실패: {e}")
        return {"success": False, "message": str(e)}


# ---------------------------------------------------------------------------
# 스케줄링
# ---------------------------------------------------------------------------

_scheduled_job_timer: Optional[threading.Timer] = None
_auto_send_callback = None  # 자동 발송 시 호출할 콜백 함수 (외부에서 등록)


def set_auto_send_callback(callback):
    """자동 발송 시 호출할 콜백 등록"""
    global _auto_send_callback
    _auto_send_callback = callback


def _schedule_tick():
    """10초마다 실행되는 스케줄 체크"""
    global _scheduled_job_timer
    config = read_email_config()

    if config.get("scheduledTime"):
        try:
            parts = config["scheduledTime"].split(":")
            hour, minute = int(parts[0]), int(parts[1])
            now = datetime.now()
            if now.hour == hour and now.minute == minute and now.second < 10:
                if should_skip_scheduled_daily_send(hour, minute, now):
                    logger.info("수동 발송 이력이 있어 오늘 자동 발송을 건너뜁니다.")
                else:
                    logger.info("자동 발송 트리거")
                    if _auto_send_callback:
                        _auto_send_callback(is_weekly=False)
        except (ValueError, IndexError) as e:
            logger.error(f"스케줄 시간 파싱 실패: {e}")

    _scheduled_job_timer = threading.Timer(10.0, _schedule_tick)
    _scheduled_job_timer.daemon = True
    _scheduled_job_timer.start()


def schedule_email_job():
    """이메일 스케줄 설정/재설정"""
    global _scheduled_job_timer
    if _scheduled_job_timer:
        _scheduled_job_timer.cancel()
        _scheduled_job_timer = None

    config = read_email_config()
    if config.get("scheduledTime"):
        _scheduled_job_timer = threading.Timer(10.0, _schedule_tick)
        _scheduled_job_timer.daemon = True
        _scheduled_job_timer.start()
        logger.info(f"이메일 스케줄 설정 완료: {config['scheduledTime']}")


def stop_schedule():
    """스케줄 중지"""
    global _scheduled_job_timer
    if _scheduled_job_timer:
        _scheduled_job_timer.cancel()
        _scheduled_job_timer = None
        logger.info("스케줄 중지됨")


# ---------------------------------------------------------------------------
# 앱 초기화
# ---------------------------------------------------------------------------

def initialize_app():
    """앱 초기화 (이메일 설정 + 스케줄 시작)"""
    init_email_config()
    schedule_email_job()
    logger.info("앱 초기화 완료")


# ---------------------------------------------------------------------------
# 직접 실행 시 간단한 CLI 예시
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 업무(Task) 관리 - 큰 업무 + 세부 업무 구조
# ---------------------------------------------------------------------------

def get_tasks_path() -> Path:
    return APP_DATA_DIR / "tasks.json"


def read_tasks() -> list:
    path = get_tasks_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def write_tasks(tasks: list) -> None:
    get_tasks_path().write_text(json.dumps(tasks, indent=2, ensure_ascii=False), "utf-8")


def get_today_tasks() -> list:
    today = get_local_date_string()
    tasks = read_tasks()
    return sorted(
        [t for t in tasks if t.get("date") == today],
        key=lambda t: t.get("order", 9999)
    )


# ---------------------------------------------------------------------------
# PDF 생성 (fpdf2 사용, 한글 폰트 지원)
# ---------------------------------------------------------------------------

FONT_DIR = APP_DATA_DIR / "fonts"
FONT_PATH = FONT_DIR / "NanumGothic.ttf"
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/nanumgothic/NanumGothic-Regular.ttf"


def ensure_korean_font() -> bool:
    FONT_DIR.mkdir(exist_ok=True)
    if FONT_PATH.exists():
        return True
    try:
        import urllib.request
        logger.info("한글 폰트 다운로드 중...")
        urllib.request.urlretrieve(FONT_URL, FONT_PATH)
        logger.info("폰트 다운로드 완료")
        return True
    except Exception as e:
        logger.warning(f"폰트 다운로드 실패: {e}")
        return False


def generate_daily_pdf(report_rows: list, user_info: dict, date_str: str, output_path: Path) -> bool:
    """일일 업무일지 PDF 생성"""
    try:
        from fpdf import FPDF

        has_font = ensure_korean_font()

        class PDF(FPDF):
            pass

        pdf = PDF(orientation="P", unit="mm", format="A4")
        pdf.add_page()
        pdf.set_margins(15, 15, 15)
        pdf.set_auto_page_break(auto=True, margin=15)

        if has_font and FONT_PATH.exists():
            pdf.add_font("NanumGothic", "", str(FONT_PATH))
            font_name = "NanumGothic"
        else:
            font_name = "Helvetica"

        # 제목
        pdf.set_font(font_name, size=16)
        pdf.cell(0, 10, "일 일 업 무 일 지", align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

        # 날짜 파싱
        try:
            dt = datetime.fromisoformat(date_str)
            date_label = f"{dt.year}년 {dt.month}월 {dt.day}일 ({['월','화','수','목','금','토','일'][dt.weekday()]})"
        except Exception:
            date_label = date_str

        # 작성 정보
        pdf.set_font(font_name, size=10)
        team = user_info.get("team", "")
        name = user_info.get("name", "")
        rank = user_info.get("rank", "")
        pdf.cell(0, 7, f"작성일: {date_label}    소속: {team}팀    성명: {name}    직급: {rank}",
                 align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)

        # 구분선
        pdf.set_draw_color(100, 100, 100)
        pdf.line(15, pdf.get_y(), 195, pdf.get_y())
        pdf.ln(3)

        # 테이블 헤더
        col_w = [12, 55, 65, 22, 26]
        headers = ["번호", "업무명", "세부 업무 내용", "진행상태", "비고"]

        pdf.set_fill_color(60, 60, 80)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font(font_name, size=9)
        for i, (h, w) in enumerate(zip(headers, col_w)):
            pdf.cell(w, 8, h, border=1, align="C", fill=True)
        pdf.ln()

        status_map = {"pending": "대기중", "in_progress": "진행중", "completed": "완료", "": ""}

        pdf.set_text_color(0, 0, 0)
        pdf.set_font(font_name, size=9)

        for row in report_rows:
            task_name = row.get("name", "")
            sub_tasks = row.get("subTasks", [])
            task_num = str(row.get("num", ""))
            row_count = max(len(sub_tasks), 1)

            fill = False
            if not sub_tasks:
                pdf.set_fill_color(245, 245, 250)
                pdf.cell(col_w[0], 8, task_num, border=1, align="C", fill=fill)
                pdf.cell(col_w[1], 8, task_name, border=1, fill=fill)
                pdf.cell(col_w[2], 8, "", border=1, fill=fill)
                pdf.cell(col_w[3], 8, "", border=1, align="C", fill=fill)
                pdf.cell(col_w[4], 8, "", border=1, fill=fill)
                pdf.ln()
            else:
                for idx, sub in enumerate(sub_tasks):
                    fill = (idx % 2 == 1)
                    if fill:
                        pdf.set_fill_color(245, 245, 250)
                    else:
                        pdf.set_fill_color(255, 255, 255)

                    if idx == 0:
                        y_start = pdf.get_y()
                        pdf.cell(col_w[0], 8, task_num, border="LTB" if row_count > 1 else 1, align="C", fill=False)
                        pdf.cell(col_w[1], 8, task_name, border="LTB" if row_count > 1 else 1, fill=False)
                    else:
                        pdf.cell(col_w[0], 8, "", border="LB" if idx < row_count - 1 else "LBR", align="C", fill=False)
                        pdf.cell(col_w[1], 8, "", border="LB" if idx < row_count - 1 else "LBR", fill=False)

                    content = sub.get("content", "")
                    status = status_map.get(sub.get("status", ""), sub.get("status", ""))
                    remark = sub.get("remark", "")

                    if idx == row_count - 1:
                        num_border = "LRB"
                        name_border = "LRB"
                    else:
                        num_border = "LR"
                        name_border = "LR"

                    pdf.cell(col_w[2], 8, content, border=1, fill=fill)
                    pdf.cell(col_w[3], 8, status, border=1, align="C", fill=fill)
                    pdf.cell(col_w[4], 8, remark, border=1, fill=fill)
                    pdf.ln()

        pdf.output(str(output_path))
        return True

    except Exception as e:
        logger.error(f"PDF 생성 실패: {e}")
        return False


if __name__ == "__main__":
    initialize_app()

    print("=== Auto Daily Report (Python) ===")
    print(f"데이터 폴더: {APP_DATA_DIR}")

    login_result = check_login()
    if login_result["loggedIn"]:
        user = login_result["userInfo"]
        print(f"로그인됨: {user['team']}팀 {user['name']} {user['rank']}")
    else:
        print("로그인 상태 아님")
        demo = login("개발", "홍길동", "대리")
        print(demo["message"])

    todos = get_todos()
    print(f"\n투두 개수: {len(todos)}개")

    weekly = get_weekly_status()
    current = weekly.get("currentRecord")
    if current:
        print(f"\n현재 주간 기간: {current['cycleStartDate']} ~ {current['cycleEndDate']} ({current['status']})")
    pending = weekly.get("pendingRecord")
    if pending:
        print(f"미확정 주간 보고: {pending['weekKey']}")

    print("\n초기화 완료. 스케줄러가 백그라운드에서 실행 중입니다.")
    print("Ctrl+C로 종료하세요.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        stop_schedule()
        print("\n종료됨")
