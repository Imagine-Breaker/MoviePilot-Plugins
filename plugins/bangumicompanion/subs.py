"""MoviePilot 订阅存在性直查。

绕开 MP 原生 exists() 对 season / episode_group / media_source 的组合要求，
直接按 TMDb / Bangumi ID 查询订阅表与订阅历史表。

注意：MP 在订阅完成时会删除 subscribe 行并写入 subscribehistory，
因此必须同时查两张表，否则已完结的番每次运行都会被重新 add() 并重复通知。
"""

from __future__ import annotations

import datetime
from typing import Any, List, Optional

from app.log import logger
from app.schemas.types import MediaType

try:
    from app.plugins.bangumicompanion import ledger
    from app.plugins.bangumicompanion.matcher import BangumiMatcher
except ImportError:
    try:
        from . import ledger
        from .matcher import BangumiMatcher
    except ImportError:
        import ledger
        from matcher import BangumiMatcher


def _subscribed_seasons(tmdb_id: Any, bangumi_id: Any) -> List[int]:
    """查询同媒体的已订阅季号（订阅表 + 订阅历史表）。"""
    from sqlalchemy import or_, select
    from app.db import SessionFactory
    from app.db.models.subscribe import Subscribe
    from app.db.models.subscribehistory import SubscribeHistory

    seasons: List[int] = []
    db = SessionFactory()
    try:
        for table in (Subscribe, SubscribeHistory):
            conditions = []
            if tmdb_id:
                conditions.append(table.tmdbid == tmdb_id)
            if bangumi_id:
                conditions.append(table.bangumiid == bangumi_id)
            if not conditions:
                continue
            rows = db.execute(select(table).where(or_(*conditions))).scalars().all()
            seasons.extend(int(row.season or 1) for row in rows)
    finally:
        db.close()
    return seasons


def find_subscription_state(
        mediainfo: Any,
        season: Optional[int] = None,
        is_tv: bool = False,
) -> Optional[bool]:
    """
    查询同媒体订阅状态。

    :return: None=从未订阅过；True=该季已订阅/已完结；False=订阅过但不是这一季
    """
    try:
        seasons = _subscribed_seasons(
            getattr(mediainfo, "tmdb_id", None),
            getattr(mediainfo, "bangumi_id", None),
        )
        if not seasons:
            return None
        if not is_tv or not season:
            return True
        return int(season) in seasons
    except Exception as err:
        logger.debug(f"订阅存在性直查失败: {err}")
        return None


def find_duplicate_subscription(mediainfo: Any, season: Optional[int] = None) -> Optional[dict]:
    """
    查找“同名同季但 TMDb ID 不同”的已有订阅。

    TMDb 存在同一部番的多个条目（如《遮天》224839 与 278875），
    直接按新条目订阅会造成重复订阅与重复搜索，这里按标题+年份+季号兜底拦截。
    """
    title = str(getattr(mediainfo, "title", "") or "").strip()
    if not title:
        return None
    target_tmdb = int(getattr(mediainfo, "tmdb_id", 0) or 0)
    try:
        target_year = int(str(getattr(mediainfo, "year", "") or "0")[:4])
    except Exception:
        target_year = 0
    target_season = int(season or 1)

    from sqlalchemy import select
    from app.db import SessionFactory
    from app.db.models.subscribe import Subscribe
    from app.db.models.subscribehistory import SubscribeHistory

    rows = []
    db = SessionFactory()
    try:
        for table in (Subscribe, SubscribeHistory):
            rows.extend(db.execute(select(table).where(table.name == title)).scalars().all())
    except Exception as err:
        logger.debug(f"同名订阅直查失败: {err}")
        return None
    finally:
        db.close()

    for row in rows:
        try:
            if int(row.tmdbid or 0) == target_tmdb:
                continue
            if int(row.season or 1) != target_season:
                continue
            try:
                row_year = int(str(row.year or "0")[:4])
            except Exception:
                row_year = 0
            if target_year and row_year and abs(target_year - row_year) > 2:
                continue
        except Exception:
            continue
        return {
            "tmdb_id": row.tmdbid,
            "season": row.season,
            "name": row.name,
            "year": row.year,
        }
    return None


def is_subscribed(plugin: Any, mediainfo: Any, meta: Any, season: int) -> bool:
    """已订阅判定：优先直查订阅表/历史表，查不到该媒体时才回退 MP 原生 exists。"""
    is_tv = getattr(mediainfo, "type", None) == MediaType.TV
    state = find_subscription_state(mediainfo, season=season if is_tv else None, is_tv=is_tv)
    if state is not None:
        return state
    try:
        return bool(plugin.subscribechain.exists(mediainfo=mediainfo, meta=meta))
    except Exception as err:
        logger.debug(f"MP 订阅存在性判定失败: {err}")
        return False


def remember_subscribed(plugin: Any, sid: Any, tmdb_id: Any = None, season: Any = None) -> None:
    """持久化“该 Bangumi 条目已处理”，跨运行、跨重启幂等。"""
    if not sid:
        return
    ledger.mark_subscribed(plugin, sid, tmdb_id, season)
    # 兼容 1.0.4 的旧账本，1.0.6 可移除
    data = plugin.get_data("subscribed") or {}
    data[f"bgm:{sid}"] = {
        "tmdb_id": tmdb_id,
        "season": season,
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    plugin.save_data("subscribed", data)


def handle_subscribe_added(plugin: Any, event: Any) -> None:
    """MP 订阅反向同步：只要在 MP 订阅番剧，自动在 Bangumi 标记为在看。"""
    if not plugin._enabled or not plugin._sync_mp_subscribe or not plugin.client or not plugin._token:
        return
    try:
        event_data = event.event_data or {}
        # 本插件自己添加的订阅已在 _execute_subscribe 中标记，避免重复请求 Bangumi
        if str(event_data.get("username") or "") == "Bangumi":
            return
        mediainfo = event_data.get("mediainfo") or {}
        sub_id = BangumiMatcher.match_mediainfo_to_subject(plugin.client, mediainfo, event_data.get("extra_info"))
        if not sub_id:
            return
        ok = plugin.client.update_collection_status(sub_id, status=3)
        title = mediainfo.get("title") or mediainfo.get("name") or "番剧"
        if ok:
            logger.info(f"MP 订阅反向同步 Bangumi 成功: {title} (ID: {sub_id}) -> 已标为在看")
            plugin._record_history(
                title=f"{title}",
                category="订阅同步 (在看)",
                link=f"https://bgm.tv/subject/{sub_id}",
                poster=mediainfo.get("poster_path") or "",
                unique_id=f"mp_sub:{sub_id}",
            )
    except Exception as e:
        logger.error(f"MP 订阅反向同步 Bangumi 失败: {e}")


def apply_subscribe_filter(plugin: Any, sub_id: int) -> None:
    """把插件配置的包含/排除规则写入新建订阅。"""
    try:
        from app.db import SessionFactory
        from app.db.models.subscribe import Subscribe

        db = SessionFactory()
        try:
            record = Subscribe.get(db, sub_id)
            if not record:
                return
            if plugin._include:
                record.include = plugin._include
            if plugin._exclude:
                record.exclude = plugin._exclude
            record.update(db=db, payload=record.to_dict())
        finally:
            db.close()
    except Exception as err:
        logger.debug(f"设置过滤规则跳过: {err}")
