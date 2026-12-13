"""Bangumi and MoviePilot Media Recognition & Matcher."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.context import MediaInfo
from app.core.metainfo import MetaInfo
from app.log import logger
from app.schemas.types import MediaType

_SEASON_MARK_RE = re.compile(
    r"(?:第\s*[0-9一二三四五六七八九十]+\s*[季期]|"
    r"Season\s*\d+|S\d{1,2}|Part\s*\d+|"
    r"\d+(?:st|nd|rd|th)\s+Season|"
    r"年番|最终季|最终章|完结篇|完結編|Final\s*Season|The\s*Final)",
    re.IGNORECASE,
)
_BRACKET_RE = re.compile(r"[【】\[\]（）()「」『』]")
_SPACE_RE = re.compile(r"\s+")


class BangumiMatcher:
    @staticmethod
    def _base_title(title: str) -> str:
        text = _SEASON_MARK_RE.sub(" ", str(title or ""))
        text = _BRACKET_RE.sub(" ", text)
        return _SPACE_RE.sub(" ", text).strip(" -_·")

    @staticmethod
    def _meta_for_query(query: str, year: str) -> Any:
        meta = MetaInfo(query)
        name = str(query or "").strip()
        has_year = bool(year and name.endswith(f" {year}"))
        if has_year:
            name = name[: -(len(year) + 1)].strip()
        try:
            meta.name = name
            meta.title = name
            if has_year:
                meta.year = year
        except Exception:
            pass
        return meta

    @staticmethod
    def _is_anime(mediainfo: MediaInfo) -> bool:
        genre_ids = getattr(mediainfo, "genre_ids", []) or []
        genres = getattr(mediainfo, "genres", []) or []
        category = str(getattr(mediainfo, "category", "") or "")
        return (
            16 in genre_ids
            or any("动画" in str(g) or "Animation" in str(g) for g in genres)
            or "动漫" in category
        )

    @staticmethod
    def _queries(name_cn: str, name: str, year: str) -> List[Tuple[str, str]]:
        """完整标题优先，基础标题（去掉第N季/年番等）兜底。"""
        items: List[Tuple[str, str]] = []
        seen = set()

        def add(value: str, kind: str) -> None:
            value = str(value or "").strip()
            if value and value not in seen:
                seen.add(value)
                items.append((value, kind))

        for title in (name_cn, name):
            if not title:
                continue
            if year:
                add(f"{title} {year}", "full")
            add(title, "full")
        for title in (BangumiMatcher._base_title(name_cn), BangumiMatcher._base_title(name)):
            if not title or title in (name_cn, name):
                continue
            add(title, "base")
            if year:
                add(f"{title} {year}", "base")
        return items

    @staticmethod
    def match_subject_to_mediainfo(chain, subject: Dict[str, Any]) -> Tuple[Optional[MediaInfo], Optional[MetaInfo]]:
        """
        基于 Bangumi 条目元数据智能匹配 MoviePilot 媒体识别。
        强制锁定动画 TV/电影类型并核验动画分类，杜绝同名真人版电影误识别。
        """
        sid = subject.get("id")
        name_cn = str(subject.get("name_cn") or "").strip()
        name = str(subject.get("name") or "").strip()
        date_str = str(subject.get("date") or "").strip()
        year = date_str[:4] if len(date_str) >= 4 and date_str[:4].isdigit() else ""
        platform = str(subject.get("platform") or "").upper()
        eps = int(subject.get("eps") or 0)

        # 1. 严格推导媒体类型：剧场版/单集为 MOVIE，多集/TV/Web/OVA 强制锁定为 TV
        if platform == "MOVIE" or (eps == 1 and platform not in ["TV", "WEB", "OVA"]):
            expected_mtype = MediaType.MOVIE
        else:
            expected_mtype = MediaType.TV

        # 2. 优先利用 MoviePilot 原生内置的 Bangumi ↔ TMDb 官方映射库
        if sid:
            try:
                mediainfo = chain.recognize_media(bangumiid=sid, mtype=expected_mtype)
                if mediainfo and mediainfo.tmdb_id:
                    if expected_mtype == MediaType.TV and mediainfo.type == MediaType.MOVIE:
                        logger.warning(f"Bangumi ID [{sid}] 映射为电影，转标题搜索: {mediainfo.title}")
                    elif not BangumiMatcher._is_anime(mediainfo) and (name_cn or name):
                        logger.warning(f"Bangumi ID [{sid}] 映射非动画，转标题搜索: {mediainfo.title}")
                    else:
                        meta = BangumiMatcher._meta_for_query(name_cn or name or mediainfo.title, year)
                        logger.info(f"Bangumi ID [{sid}] 直连映射成功: {mediainfo.title} ({mediainfo.year}) [TMDb: {mediainfo.tmdb_id}]")
                        return mediainfo, meta
            except Exception as err:
                logger.debug(f"Bangumi ID [{sid}] 直连识别跳过: {err}")

        # 3. 完整标题 → 基础标题，两层搜索
        rejected: List[str] = []
        for query, _kind in BangumiMatcher._queries(name_cn, name, year):
            try:
                meta = BangumiMatcher._meta_for_query(query, year)
                # 显式传入 expected_mtype 封死反向跨类型搜索
                mediainfo = chain.recognize_media(meta=meta, mtype=expected_mtype)
                if not mediainfo or not mediainfo.tmdb_id:
                    continue

                # 4. 防真人版与跨类型防误识校验
                if expected_mtype == MediaType.TV and mediainfo.type == MediaType.MOVIE:
                    rejected.append(f"{mediainfo.title}[电影]")
                    continue

                # 5. 核验动画分类属性（TMDb 动画分类 ID 为 16）
                if not BangumiMatcher._is_anime(mediainfo) and (name_cn or name):
                    rejected.append(f"{mediainfo.title}[非动画]")
                    continue

                logger.info(f"媒体识别成功: [{query}] -> {mediainfo.title} ({mediainfo.year}) [TMDb: {mediainfo.tmdb_id}]")
                return mediainfo, meta
            except Exception as err:
                logger.debug(f"媒体识别异常 [{query}]: {err}")
                continue

        if rejected:
            unique = list(dict.fromkeys(rejected))[:5]
            logger.warning(f"未能匹配动画条目 [{name_cn or name}]；已排除：{', '.join(unique)}")

        # 6. MoviePilot 的标题识别可能优先命中真人版，最后用 TMDb 直搜按动画分类兜底
        for base in (BangumiMatcher._base_title(name_cn), BangumiMatcher._base_title(name)):
            if not base:
                continue
            try:
                from app.modules.themoviedb.tmdbapi import TmdbApi

                api = TmdbApi()
                results = []
                for search_year in ("", year):
                    if expected_mtype == MediaType.MOVIE:
                        results.extend(api.search_movies(base, search_year or "") or [])
                    else:
                        results.extend(api.search_tvs(base, search_year or "") or [])
                hit = next((r for r in results if 16 in (r.get("genre_ids") or [])), None)
                if not hit:
                    continue
                mediainfo = chain.recognize_media(tmdbid=hit.get("id"), mtype=expected_mtype, cache=False)
                if mediainfo and mediainfo.tmdb_id:
                    meta = BangumiMatcher._meta_for_query(base, year)
                    logger.info(f"TMDb 动画直搜命中: [{base}] -> {mediainfo.title} ({mediainfo.year}) [TMDb: {mediainfo.tmdb_id}]")
                    return mediainfo, meta
            except Exception as err:
                logger.debug(f"TMDb 动画直搜失败 [{base}]: {err}")
        return None, None

    @staticmethod
    def _tmdb_info(chain, mediainfo: Optional[MediaInfo]) -> Dict[str, Any]:
        if not mediainfo:
            return {}
        tmdb_info = getattr(mediainfo, "tmdb_info", None)
        if not tmdb_info and hasattr(chain, "tmdb_info") and mediainfo.tmdb_id:
            try:
                tmdb_info = chain.tmdb_info(tmdbid=mediainfo.tmdb_id, mtype=MediaType.TV)
            except Exception:
                tmdb_info = None
        return tmdb_info if isinstance(tmdb_info, dict) else {}

    @staticmethod
    def infer_season(
        chain,
        subject: Dict[str, Any],
        mediainfo: Optional[MediaInfo],
        meta: Optional[MetaInfo] = None,
        tmdb_info: Optional[Dict[str, Any]] = None,
    ) -> int:
        """
        基于 Bangumi 条目元数据与 TMDb 各季首播日期精准推导季度 (Season Number)。
        彻底解决“完结篇/最终季/分期”被误判为第 1 季的结构性冲突。
        """
        if not mediainfo or mediainfo.type != MediaType.TV:
            return 1

        bgm_date = str(subject.get("date") or "").strip()
        bgm_name_cn = str(subject.get("name_cn") or "")
        bgm_name = str(subject.get("name") or "")
        combined_title = f"{bgm_name_cn} {bgm_name}".strip()

        # 1. 尝试从 TMDb 获取该剧集的所有 Season 元数据
        if tmdb_info is None:
            tmdb_info = BangumiMatcher._tmdb_info(chain, mediainfo)

        seasons = (tmdb_info.get("seasons") if isinstance(tmdb_info, dict) else None) or []
        valid_seasons = [s for s in seasons if isinstance(s, dict) and (s.get("season_number") or 0) > 0]

        # 2. 精准首播日期对齐：比对 Bangumi 首播日期与 TMDb 各季度的 air_date
        if bgm_date and len(bgm_date) >= 7 and valid_seasons:
            bgm_ym = bgm_date[:7]
            bgm_year = bgm_date[:4]
            # 2.1 年月完全一致 (如 2026-01 == 2026-01)
            for s in valid_seasons:
                s_air = str(s.get("air_date") or "").strip()
                if s_air.startswith(bgm_ym):
                    logger.info(f"季度精准年月对齐: [{combined_title}] ({bgm_date}) -> Season {s['season_number']}")
                    return int(s["season_number"])
            # 2.2 年份完全一致
            year_matched = [s for s in valid_seasons if str(s.get("air_date") or "").startswith(bgm_year)]
            if len(year_matched) == 1:
                logger.info(f"季度年份唯一对齐: [{combined_title}] ({bgm_date}) -> Season {year_matched[0]['season_number']}")
                return int(year_matched[0]["season_number"])

        # 3. 动漫语义规则推导
        # 3.1 最终季 / 最终章 / 完结篇 -> 自动对齐 TMDb 最新最大季
        if any(w in combined_title for w in ["最终季", "最终章", "完结篇", "完結編", "Final Season", "The Final"]):
            if valid_seasons:
                max_s = max(s.get("season_number", 1) for s in valid_seasons)
                logger.info(f"动漫语义推导 [最终季/完结篇]: [{combined_title}] -> 最大 Season {max_s}")
                return int(max_s)

        # 3.2 标题含有明确季数：第X季 / 第X期 / Season X / Part X
        patterns = [
            r"第\s*([0-9一二三四五六七八九十]+)\s*[季期]",
            r"(?:Season|S)\s*(\d+)",
            r"(\d+)(?:st|nd|rd|th)\s+Season",
            r"Part\s*(\d+)",
        ]
        cn_num = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        for pat in patterns:
            match = re.search(pat, combined_title, re.IGNORECASE)
            if match:
                val = match.group(1)
                num = cn_num.get(val) if val in cn_num else (int(val) if val.isdigit() else None)
                if num and num > 0:
                    logger.info(f"动漫语义推导 [季数提取]: [{combined_title}] -> Season {num}")
                    return int(num)

        # 4. MetaInfo 提取兜底
        if meta and meta.begin_season:
            return int(meta.begin_season)

        return 1

    @staticmethod
    def resolve_season(
        chain,
        subject: Dict[str, Any],
        mediainfo: Optional[MediaInfo],
        meta: Optional[MetaInfo] = None,
    ) -> Tuple[Optional[int], str, str]:
        """
        在推导季基础上校验 TMDb 实际季结构。
        返回 (season, status, reason)，status: ok / fallback_single / upcoming / ambiguous / no_episodes。
        """
        if not mediainfo or mediainfo.type != MediaType.TV:
            return 1, "ok", "非 TV 条目按第 1 季处理"

        tmdb_info = BangumiMatcher._tmdb_info(chain, mediainfo)
        if not tmdb_info:
            return BangumiMatcher.infer_season(chain, subject, mediainfo, meta, tmdb_info={}), "ok", "无 TMDb 季信息，沿用推导季"

        seasons = [
            s for s in (tmdb_info.get("seasons") or [])
            if isinstance(s, dict) and (s.get("season_number") or 0) > 0
        ]
        valid = [s for s in seasons if (s.get("episode_count") or 0) > 0]
        inferred = BangumiMatcher.infer_season(chain, subject, mediainfo, meta, tmdb_info=tmdb_info)
        all_numbers = {int(s["season_number"]) for s in seasons}
        valid_numbers = {int(s["season_number"]) for s in valid}

        if inferred in valid_numbers:
            return inferred, "ok", f"Season {inferred} 有效"
        if inferred in all_numbers:
            return None, "upcoming", f"Season {inferred} 尚无集数"
        if len(valid) == 1:
            only = int(valid[0]["season_number"])
            last_air = str(tmdb_info.get("last_air_date") or "")
            bgm_date = str(subject.get("date") or "")
            if only < inferred and len(last_air) >= 4 and len(bgm_date) >= 4:
                try:
                    if int(bgm_date[:4]) > int(last_air[:4]) + 1:
                        return None, "upcoming", f"TMDb 仅 Season {only} 且最后播出 {last_air[:4]}，推导季 {inferred} 尚未上线"
                except Exception:
                    pass
            return only, "fallback_single", f"TMDb 仅 Season {only} 有集数，回退"
        if not valid:
            return None, "no_episodes", "TMDb 没有可用季"
        return None, "ambiguous", f"推导 Season {inferred} 不存在，TMDb 有效季 {sorted(valid_numbers)}"

    @staticmethod
    def match_mediainfo_to_subject(client, mediainfo: Any, extra_info: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """
        根据 MoviePilot 的订阅元数据反向匹配 Bangumi Subject ID。
        支持从媒体标识 (bangumi:12345) 直接提取或根据标题检索。
        """
        if extra_info:
            bgm_id = extra_info.get("bangumiid") or extra_info.get("bangumi_id") or extra_info.get("mediaid") or ""
            if str(bgm_id).startswith(("bangumi:", "bgm:")):
                raw_id = str(bgm_id).split(":")[-1]
                if raw_id.isdigit():
                    return int(raw_id)
            elif isinstance(bgm_id, int) and bgm_id > 0:
                return bgm_id

        year = ""
        title = ""
        cn_title = ""
        if isinstance(mediainfo, dict):
            mediaid = mediainfo.get("mediaid") or mediainfo.get("bangumiid") or mediainfo.get("bangumi_id") or ""
            if str(mediaid).startswith(("bangumi:", "bgm:")):
                raw_id = str(mediaid).split(":")[-1]
                if raw_id.isdigit():
                    return int(raw_id)
            year = str(mediainfo.get("year") or "").strip()
            title = mediainfo.get("original_title") or mediainfo.get("title") or mediainfo.get("name") or ""
            cn_title = mediainfo.get("title") or ""
        elif mediainfo:
            year = str(getattr(mediainfo, "year", "") or "").strip()
            title = getattr(mediainfo, "original_title", "") or getattr(mediainfo, "title", "") or ""
            cn_title = getattr(mediainfo, "title", "") or ""

        queries = [str(q).strip() for q in [title, cn_title] if str(q).strip()]
        for q in queries:
            subjects = client.search_subjects(q)
            if subjects:
                if year:
                    for s in subjects:
                        s_date = str(s.get("date") or "")[:4]
                        if s_date == year:
                            return s.get("id")
                return subjects[0].get("id")

        return None
