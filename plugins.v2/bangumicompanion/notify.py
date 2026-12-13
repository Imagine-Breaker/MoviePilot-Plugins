"""候选通知、订阅通知与 Telegram 按钮回调。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.log import logger
from app.schemas.message import Notification
from app.schemas.types import ContentType, MediaType, NotificationType

try:
    from app.plugins.bangumicompanion import ledger
except ImportError:
    try:
        from . import ledger
    except ImportError:
        import ledger

PLUGIN_ID = "BangumiCompanion"
CALLBACK_PREFIX = f"[PLUGIN]{PLUGIN_ID}|"


def _season_text(season: Any) -> str:
    try:
        return f" S{int(season):02d}" if season else ""
    except Exception:
        return f" {season}" if season else ""


def _candidate_text(item: Dict[str, Any]) -> str:
    lines = [
        f"TMDb：{item.get('tmdb_title') or '-'} ({item.get('year') or '-'})",
        f"季号：{_season_text(item.get('season')).strip() or 'S01'}",
        f"评分：{item.get('score') or '无'}",
        f"来源：{item.get('source') or '想看'}",
    ]
    link = item.get("bgm_link")
    if link:
        lines.append(f"Bangumi：{link}")
    return "\n".join(lines)


def _send(plugin: Any, notification: Notification) -> None:
    payload = notification.model_dump(exclude_none=True)
    plugin.post_message(**payload)


def _candidate_title(item: Dict[str, Any]) -> str:
    return f"🎬 Bangumi 新候选：{item.get('bgm_title') or item.get('tmdb_title')}{_season_text(item.get('season'))}"


def _candidate_buttons(item: Dict[str, Any], state: str = "pending") -> List[List[dict]]:
    """候选消息按钮：pending 可操作，sub/ignored 只保留状态文案，点击为空动作。"""
    sid = item.get("subject_id")
    if state == "sub":
        first = {"text": "✅ 已订阅", "callback_data": f"{CALLBACK_PREFIX}done:{sid}"}
        second = {"text": "❌ 忽略", "callback_data": f"{CALLBACK_PREFIX}done:{sid}"}
    elif state == "ignored":
        first = {"text": "✅ 订阅", "callback_data": f"{CALLBACK_PREFIX}done:{sid}"}
        second = {"text": "❌ 已忽略", "callback_data": f"{CALLBACK_PREFIX}done:{sid}"}
    else:
        first = {"text": "✅ 订阅", "callback_data": f"{CALLBACK_PREFIX}sub:{sid}"}
        second = {"text": "❌ 忽略", "callback_data": f"{CALLBACK_PREFIX}ignore:{sid}"}
    rows = [[first, second]]
    link = item.get("bgm_link")
    if link:
        rows.append([{"text": "🔗 Bangumi 条目", "url": link}])
    return rows


def build_candidate(item: Dict[str, Any]) -> Notification:
    link = item.get("bgm_link")
    return Notification(
        mtype=NotificationType.Plugin,
        title=_candidate_title(item),
        text=_candidate_text(item),
        image=item.get("poster") or None,
        link=link or None,
        buttons=_candidate_buttons(item),
        save_history=False,
    )


def _edit_candidate(plugin: Any, data: Dict[str, Any], item: Dict[str, Any], state: str) -> bool:
    """就地更新候选消息：正文与标题保持不变，只替换按钮文案。"""
    message_id = data.get("original_message_id")
    chat_id = data.get("original_chat_id")
    if not message_id or not chat_id:
        return False
    try:
        return bool(
            plugin.chain.edit_message(
                channel=data.get("channel"),
                source=data.get("source"),
                message_id=message_id,
                chat_id=chat_id,
                title=_candidate_title(item),
                text=_candidate_text(item),
                buttons=_candidate_buttons(item, state),
            )
        )
    except Exception as err:
        logger.warning(f"候选消息编辑失败 [{item.get('bgm_title')}]: {err}")
        return False


def push_candidates(plugin: Any, items: List[Dict[str, Any]]) -> None:
    for item in items:
        try:
            _send(plugin, build_candidate(item))
            logger.info(f"已推送候选通知: {item.get('bgm_title')} -> TMDb {item.get('tmdb_id')}")
        except Exception as err:
            logger.warning(f"候选通知推送失败 [{item.get('bgm_title')}]: {err}")


def _resolve_mediainfo(plugin: Any, item: Dict[str, Any]) -> Optional[Any]:
    """取回订阅项对应的 MediaInfo，供 MP 全局通知模板渲染使用。"""
    tmdb_id = item.get("tmdb_id")
    if not tmdb_id:
        return None
    mtype = MediaType.TV
    raw_mtype = item.get("mtype")
    if raw_mtype:
        try:
            mtype = MediaType(raw_mtype)
        except Exception:
            mtype = MediaType.TV
    try:
        media = plugin.chain.recognize_media(tmdbid=tmdb_id, mtype=mtype, cache=True)
    except Exception as err:
        logger.warning(f"订阅通知取回媒体信息失败 [TMDb {tmdb_id}]: {err}")
        return None
    if not media:
        return None
    season = item.get("season")
    if season:
        try:
            media.season = int(season)
        except Exception:
            pass
    return media


def send_subscribe_added(plugin: Any, item: Dict[str, Any]) -> None:
    sid = item.get("subject_id")
    title = f"🎞 {item.get('bgm_title') or item.get('tmdb_title')}{_season_text(item.get('season'))} 已添加订阅"
    lines = [
        f"TMDb：{item.get('tmdb_title') or '-'} ({item.get('year') or '-'})",
        f"季号：{_season_text(item.get('season')).strip() or 'S01'}",
        f"评分：{item.get('score') or '无'}",
        f"来源：{item.get('source') or '自动'}",
    ]
    link = item.get("bgm_link") or (f"https://bgm.tv/subject/{sid}" if sid else None)
    if link:
        lines.append(f"Bangumi：{link}")

    # 优先走 MP 全局通知模板（订阅成功模板由用户自行维护）
    media = _resolve_mediainfo(plugin, item)
    if media is not None:
        try:
            plugin.chain.post_message(
                Notification(
                    mtype=NotificationType.Subscribe,
                    ctype=ContentType.SubscribeAdded,
                    image=item.get("poster") or None,
                    link=link,
                    username="Bangumi",
                    save_history=True,
                ),
                mediainfo=media,
                username="Bangumi",
            )
            logger.info(f"已通过 MP 模板推送订阅成功通知: {title}")
            return
        except Exception as err:
            logger.warning(f"MP 模板通知发送失败，回退自管文案 [{title}]: {err}")

    try:
        _send(
            plugin,
            Notification(
                mtype=NotificationType.Subscribe,
                ctype=ContentType.SubscribeAdded,
                title=title,
                text="\n".join(lines),
                image=item.get("poster") or None,
                link=link,
                username="Bangumi",
                save_history=True,
            ),
        )
    except Exception as err:
        logger.warning(f"订阅成功通知发送失败 [{title}]: {err}")


def _reply(plugin: Any, data: Dict[str, Any], title: str, text: Optional[str] = None) -> None:
    try:
        _send(
            plugin,
            Notification(
                channel=data.get("channel"),
                source=data.get("source"),
                mtype=NotificationType.Plugin,
                title=title,
                text=text,
                userid=data.get("userid"),
                username=data.get("username"),
                original_message_id=data.get("original_message_id"),
                original_chat_id=data.get("original_chat_id"),
                save_history=False,
            ),
        )
    except Exception as err:
        logger.warning(f"候选操作回执发送失败: {err}")


def handle_action(plugin: Any, event: Any) -> None:
    data = event.event_data or {}
    target_id = str(data.get("plugin_id") or data.get("__mp_target_plugin_id") or "").strip().lower()
    if target_id not in ("bangumicompanion", "bangumi_companion"):
        return
    text = str(data.get("text") or "").strip()
    action, sep, sid_text = text.partition(":")
    if not sep or action not in ("sub", "ignore"):
        return
    sid = sid_text.strip()
    candidates = plugin.get_data("candidates") or []
    target = next((c for c in candidates if str(c.get("subject_id")) == sid), None)
    if not target:
        _reply(plugin, data, "该候选不存在或已处理。")
        return
    title = target.get("bgm_title") or target.get("tmdb_title") or f"Bangumi {sid}"
    season_text = _season_text(target.get("season"))

    if action == "sub":
        ok, msg = plugin._execute_subscribe(target, notify_added=False)
        if ok:
            plugin.save_data("candidates", [c for c in candidates if str(c.get("subject_id")) != sid])
            if not _edit_candidate(plugin, data, target, "sub"):
                _reply(plugin, data, f"✅ 已订阅：{title}{season_text}")
        else:
            _reply(plugin, data, f"❌ 订阅失败：{title}{season_text}", str(msg or "未知错误"))
        return

    plugin.save_data("candidates", [c for c in candidates if str(c.get("subject_id")) != sid])
    ledger.mark_ignored(plugin, sid, target.get("tmdb_id"), target.get("season"), "用户忽略候选")
    plugin._record_history(
        title=title,
        category="已忽略候选",
        link=target.get("bgm_link") or f"https://bgm.tv/subject/{sid}",
        poster=target.get("poster"),
        score=target.get("score"),
        unique_id=f"bgm:{sid}",
    )
    if not _edit_candidate(plugin, data, target, "ignored"):
        _reply(plugin, data, f"已忽略：{title}{season_text}")
