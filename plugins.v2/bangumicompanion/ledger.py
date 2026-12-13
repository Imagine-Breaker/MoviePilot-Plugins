"""轻量订阅账本：已订阅、已忽略、待播出、匹配失败的状态与重试时间。"""

from __future__ import annotations

import datetime
from typing import Any, Dict, Optional

from app.log import logger

STATUS_SUBSCRIBED = "subscribed"
STATUS_IGNORED = "ignored"
STATUS_UPCOMING = "upcoming"
STATUS_FAILED = "failed"

MAX_ENTRIES = 1000
TIME_FMT = "%Y-%m-%d %H:%M:%S"


def _key(sid: Any) -> str:
    value = str(sid or "").strip()
    return value if value.startswith("bgm:") else f"bgm:{value}"


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _parse_time(value: Any) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.strptime(str(value or ""), TIME_FMT)
    except Exception:
        return None


def load(plugin: Any) -> Dict[str, dict]:
    data = plugin.get_data("ledger") or {}
    return data if isinstance(data, dict) else {}


def _prune(data: Dict[str, dict]) -> Dict[str, dict]:
    if len(data) <= MAX_ENTRIES:
        return data
    priority = {
        STATUS_SUBSCRIBED: 0,
        STATUS_IGNORED: 1,
        STATUS_UPCOMING: 2,
        STATUS_FAILED: 3,
    }

    def sort_key(item: tuple[str, dict]) -> tuple[int, str]:
        value = item[1] if isinstance(item[1], dict) else {}
        return priority.get(str(value.get("status") or ""), 4), str(value.get("time") or "")

    keep = dict(sorted(data.items(), key=sort_key)[:MAX_ENTRIES])
    return keep


def _save(plugin: Any, data: Dict[str, dict]) -> None:
    plugin.save_data("ledger", _prune(data))


def get(plugin: Any, sid: Any) -> dict:
    return load(plugin).get(_key(sid)) or {}


def should_skip(plugin: Any, sid: Any) -> bool:
    entry = get(plugin, sid)
    if not entry:
        return False
    status = str(entry.get("status") or "")
    if status in (STATUS_SUBSCRIBED, STATUS_IGNORED):
        return True
    if status in (STATUS_UPCOMING, STATUS_FAILED):
        next_check = _parse_time(entry.get("next_check"))
        return bool(next_check and next_check > _now())
    return False


def mark(
    plugin: Any,
    sid: Any,
    status: str,
    tmdb_id: Any = None,
    season: Any = None,
    reason: str = "",
    ttl_days: Optional[int] = None,
) -> None:
    if not sid:
        return
    data = load(plugin)
    key = _key(sid)
    entry = data.get(key) if isinstance(data.get(key), dict) else {}
    entry["status"] = status
    entry["time"] = _now().strftime(TIME_FMT)
    if tmdb_id:
        entry["tmdb_id"] = tmdb_id
    if season:
        entry["season"] = season
    if reason:
        entry["reason"] = str(reason)[:200]
    else:
        entry.pop("reason", None)
    if ttl_days:
        entry["next_check"] = (_now() + datetime.timedelta(days=ttl_days)).strftime(TIME_FMT)
    else:
        entry.pop("next_check", None)
    data[key] = entry
    _save(plugin, data)


def mark_subscribed(plugin: Any, sid: Any, tmdb_id: Any = None, season: Any = None) -> None:
    mark(plugin, sid, STATUS_SUBSCRIBED, tmdb_id=tmdb_id, season=season)


def mark_ignored(plugin: Any, sid: Any, tmdb_id: Any = None, season: Any = None, reason: str = "") -> None:
    mark(plugin, sid, STATUS_IGNORED, tmdb_id=tmdb_id, season=season, reason=reason)


def mark_upcoming(plugin: Any, sid: Any, tmdb_id: Any = None, season: Any = None, reason: str = "", ttl_days: int = 3) -> None:
    mark(plugin, sid, STATUS_UPCOMING, tmdb_id=tmdb_id, season=season, reason=reason, ttl_days=ttl_days)


def mark_failed(plugin: Any, sid: Any, tmdb_id: Any = None, season: Any = None, reason: str = "", ttl_days: int = 7) -> None:
    mark(plugin, sid, STATUS_FAILED, tmdb_id=tmdb_id, season=season, reason=reason, ttl_days=ttl_days)


def migrate(plugin: Any) -> None:
    """从旧 subscribed 与 history 迁移一次，缺失的条目不重复写入。"""
    data = load(plugin)
    changed = False
    legacy = plugin.get_data("subscribed") or {}
    if isinstance(legacy, dict):
        for raw_key, raw_value in legacy.items():
            key = _key(raw_key)
            if key in data:
                continue
            value = raw_value if isinstance(raw_value, dict) else {}
            data[key] = {
                "status": STATUS_SUBSCRIBED,
                "tmdb_id": value.get("tmdb_id"),
                "season": value.get("season"),
                "time": value.get("time") or _now().strftime(TIME_FMT),
            }
            changed = True

    history = plugin.get_data("history") or []
    if isinstance(history, list):
        for item in history:
            if not isinstance(item, dict):
                continue
            unique = str(item.get("unique") or "").strip()
            if not unique.startswith("bgm:") or unique in data:
                continue
            category = str(item.get("type") or "")
            if "忽略" in category:
                status = STATUS_IGNORED
            elif "订阅" in category:
                status = STATUS_SUBSCRIBED
            else:
                continue
            data[unique] = {
                "status": status,
                "time": item.get("time") or _now().strftime(TIME_FMT),
            }
            changed = True

    if changed:
        _save(plugin, data)
        logger.info(f"订阅账本迁移完成，共 {len(data)} 条")


def clear(plugin: Any) -> None:
    plugin.save_data("ledger", {})
