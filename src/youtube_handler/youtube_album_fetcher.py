"""Fetch album and song URLs for YouTube Music artist channels."""

import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from ytmusicapi import YTMusic

logger = logging.getLogger("app.youtube_album_fetcher")
logger.setLevel(logging.INFO)

# Playlist URL form works with MeTube / yt-dlp; /browse/MPREb_... does not.
ALBUM_PLAYLIST_URL_TEMPLATE = "https://music.youtube.com/playlist?list={playlist_id}"

# Song URL form understood by yt-dlp / MeTube.
SONG_URL_TEMPLATE = "https://music.youtube.com/watch?v={video_id}"

# Release sections to paginate on an artist page.
# `shows` often holds audio-drama or podcast-style catalogs that appear
# nowhere else; `albums` and `singles` are the standard sections.
RELEASE_SECTIONS = ("albums", "singles", "shows")

_CHANNEL_ID_RE = re.compile(r"\b(UC[a-zA-Z0-9_-]{22})\b")
_CANONICAL_CHANNEL_RE = re.compile(
    r"https?://(?:www\.|music\.)?youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})"
)
_EXTERNAL_ID_RE = re.compile(
    r'"(?:externalId|channelId|browseId)"\s*:\s*"(UC[a-zA-Z0-9_-]{22})"'
)

# Shared unauthenticated YTMusic client for class-level helpers.
_shared_ytmusic: YTMusic | None = None


def _get_shared_ytmusic() -> YTMusic:
    """Return a lazily initialized shared YTMusic client with timeout."""
    global _shared_ytmusic
    if _shared_ytmusic is None:
        _shared_ytmusic = YTMusic()
        YoutubeAlbumFetcher._attach_timeout(_shared_ytmusic)
    return _shared_ytmusic


class YoutubeAlbumFetcher:
    """Retrieves album URLs and per-album song URLs for artist channels."""

    def __init__(self, ytmusic: YTMusic | None = None) -> None:
        """Initialize YoutubeAlbumFetcher."""
        self.ytmusic = ytmusic or YTMusic()
        self._attach_timeout(self.ytmusic)
        self._playlist_id_cache: dict[str, str | None] = {}
        self._handle_cache: dict[str, str] = {}

    @staticmethod
    def _attach_timeout(yt: YTMusic, timeout: float = 15.0) -> None:
        """Force a per-request timeout on ytmusicapi's internal session.

        ytmusicapi does not expose a timeout kwarg, and its default session
        waits forever on a stalled socket (rate-limited, TCP reset, etc.).
        Patching the session's ``request`` method makes every call fail fast
        with a ``requests.Timeout`` instead of hanging the pipeline.
        """
        session = getattr(yt, "_session", None)
        if session is None:
            return
        original = session.request

        def request_with_timeout(method, url, **kwargs):
            kwargs.setdefault("timeout", timeout)
            return original(method, url, **kwargs)

        session.request = request_with_timeout  # type: ignore[assignment]

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def resolve_channel_id(self, channel_or_handle: str) -> str:
        """Resolve a channel ID, /channel/UC... URL, or @handle to a channel ID."""
        cleaned = self._sanitize_channel_id(channel_or_handle)
        if cleaned.startswith("UC") and "/" not in cleaned:
            return cleaned

        handle = self._extract_handle(channel_or_handle)
        if not handle:
            return cleaned

        handle_key = handle.casefold()
        cached = self._handle_cache.get(handle_key)
        if cached:
            return cached

        resolved = self._resolve_handle_channel_id(handle)
        if not resolved:
            resolved = self._resolve_handle_via_search(handle)
        if resolved:
            self._handle_cache[handle_key] = resolved
            logger.info(f"[handle] Resolved {handle} -> {resolved}")
            return resolved

        return cleaned

    def get_album_ids(
        self, channel_id: str, session_id: str | None = None
    ) -> list[str]:
        """Return playlist URLs for every album of ``channel_id``.

        ``session_id`` is accepted for interface compatibility with the
        download handler and is currently ignored here.
        """
        albums = self._get_albums(channel_id)
        if not albums:
            logger.warning(f"No albums found for channel {channel_id}")
            return []

        urls: list[str] = []
        seen: set[str] = set()
        skipped = 0
        for album in albums:
            url = self._album_playlist_url(album)
            if not url or url in seen:
                skipped += 1
                continue
            seen.add(url)
            urls.append(url)

        logger.info(
            f"Collected {len(urls)} album(s) for channel {channel_id} "
            f"(skipped {skipped} of {len(albums)})"
        )
        return urls

    @staticmethod
    def get_album_songs(
        album_url: str,
        session_id: str | None = None,
    ) -> list[str]:
        """Return individual song URLs for a YouTube Music album or playlist."""
        playlist_id, browse_id = YoutubeAlbumFetcher._parse_album_url(album_url)
        if not playlist_id and not browse_id:
            raise ValueError(f"Unsupported album URL: {album_url}")

        ytmusic = _get_shared_ytmusic()

        try:
            if playlist_id:
                album_data = (
                    ytmusic.get_playlist(playlist_id.removeprefix("VL"), limit=None)
                    or {}
                )
            elif browse_id:
                album_data = ytmusic.get_album(browse_id) or {}
            else:
                return []
        except Exception:
            logger.exception(f"Failed to fetch album details for {album_url}")
            return []

        song_urls: list[str] = []
        seen: set[str] = set()
        for track in album_data.get("tracks", []) or []:
            video_id = track.get("videoId")
            if not video_id:
                continue
            url = SONG_URL_TEMPLATE.format(video_id=video_id)
            if url in seen:
                continue
            seen.add(url)
            song_urls.append(url)

        logger.info(
            f"Expanded {album_url} into {len(song_urls)} song(s)"
            + (f" (session {session_id})" if session_id else "")
        )
        return song_urls

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_album_url(url: str) -> tuple[str | None, str | None]:
        """Return (playlist_id, browse_id) parsed from a YT Music album URL."""
        if not url:
            return None, None

        cleaned = url.strip()
        if cleaned.startswith(("OLAK5uy_", "VLOLAK5uy_")):
            return cleaned.removeprefix("VL"), None
        if cleaned.startswith("MPREb_"):
            return None, cleaned

        parsed = urlparse(cleaned)
        query = parse_qs(parsed.query)
        playlist_values = query.get("list") or []
        playlist_id = playlist_values[0] if playlist_values else None

        browse_id: str | None = None
        path = parsed.path.rstrip("/")
        if "/browse/" in path:
            browse_id = path.split("/browse/")[-1] or None

        return playlist_id, browse_id

    @staticmethod
    def _extract_handle(raw: str) -> str | None:
        """Return '@handle' if input is a handle or /@handle URL, else None."""
        value = raw.strip()
        if not value:
            return None
        if value.startswith("@"):
            return value.split("/", 1)[0].split("?", 1)[0]
        parsed = urlparse(value)
        path = parsed.path.lstrip("/")
        if path.startswith("@"):
            return path.split("/", 1)[0]
        return None

    @staticmethod
    def _resolve_handle_channel_id(handle: str, timeout: float = 10.0) -> str | None:
        """Resolve a YouTube / YT Music @handle to a canonical UC... channel ID."""
        headers = {"User-Agent": "Mozilla/5.0"}
        cookies = {"CONSENT": "PENDING+987"}
        candidates = (
            f"https://music.youtube.com/{handle}",
            f"https://www.youtube.com/{handle}",
        )
        for url in candidates:
            try:
                resp = requests.get(
                    url,
                    headers=headers,
                    cookies=cookies,
                    timeout=timeout,
                    allow_redirects=True,
                )
                if not resp.ok or "consent.youtube.com" in resp.url:
                    continue
                if match := _CHANNEL_ID_RE.search(resp.url):
                    return match.group(1)
                if match := _CANONICAL_CHANNEL_RE.search(resp.text):
                    return match.group(1)
                if match := _EXTERNAL_ID_RE.search(resp.text):
                    return match.group(1)
            except requests.RequestException:
                continue
        return None

    def _resolve_handle_via_search(self, handle: str) -> str | None:
        """Fallback: resolve an @handle via YTMusic artist search."""
        raw_name = handle.lstrip("@").replace("_", " ").replace("-", " ")
        spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", raw_name).strip()
        no_official = re.sub(r"\bofficial\b", "", spaced, flags=re.IGNORECASE).strip()

        queries: list[str] = []
        for q in (no_official, spaced, raw_name):
            if len(q) >= 2 and q.casefold() not in {x.casefold() for x in queries}:
                queries.append(q)

        target_compact = re.sub(r"[^a-z0-9]", "", handle.casefold())
        target_no_official = re.sub(r"official$", "", target_compact)
        tokens = [
            t
            for t in re.split(r"[^a-z0-9]+", no_official.casefold())
            if len(t) >= 3
        ]

        for query in queries:
            try:
                results = self.ytmusic.search(query, filter="artists", limit=5) or []
            except Exception:
                continue

            fallback_uc: str | None = None
            for item in results:
                browse_id = item.get("browseId") or item.get("channelId") or ""
                if not _CHANNEL_ID_RE.fullmatch(browse_id):
                    continue
                if fallback_uc is None:
                    fallback_uc = browse_id

                artist_name = item.get("artist") or item.get("name") or ""
                name_compact = re.sub(r"[^a-z0-9]", "", artist_name.casefold())
                if (
                    name_compact == target_compact
                    or (target_no_official and name_compact == target_no_official)
                    or (target_no_official and target_no_official in name_compact)
                    or (name_compact and target_compact.startswith(name_compact))
                    or any(tok in name_compact for tok in tokens)
                ):
                    return browse_id

            if fallback_uc:
                return fallback_uc
        return None

    @classmethod
    def _sanitize_channel_id(cls, raw: str) -> str:
        """Extract or resolve a channel ID from a URL, @handle, or raw ID."""
        if not raw:
            return ""
        cleaned = raw.strip()
        if cleaned.startswith("UC") and "/" not in cleaned:
            return cleaned
        try:
            parsed = urlparse(cleaned)
            path = parsed.path.rstrip("/")
            if path:
                last = path.split("/")[-1]
                if last.startswith("UC"):
                    return last
        except Exception:
            pass

        handle = cls._extract_handle(cleaned)
        if handle:
            resolved = cls._resolve_handle_channel_id(handle)
            if resolved:
                return resolved

        return cleaned

    @staticmethod
    def _album_key(entry: dict[str, Any]) -> str | None:
        """Cheap dedupe key: first identifier present on the entry."""
        if not isinstance(entry, dict):
            return None
        return (
            entry.get("browseId")
            or entry.get("audioPlaylistId")
            or entry.get("playlistId")
            or entry.get("albumId")
        )

    def _get_albums(self, channel_id: str) -> list[dict[str, Any]]:
        """Fetch albums via manual InnerTube pagination plus fallbacks."""
        channel_id = self.resolve_channel_id(channel_id)

        artist_name = ""
        artist_details: dict[str, Any] = {}
        if _CHANNEL_ID_RE.fullmatch(channel_id):
            try:
                artist_details = self.ytmusic.get_artist(channel_id) or {}
                artist_name = artist_details.get("name") or ""
            except Exception as e:
                logger.warning(
                    f"get_artist failed for {channel_id}: "
                    f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
                )
        else:
            logger.warning(
                f"Skipping get_artist for non-UC channel identifier: {channel_id!r}"
            )

        logger.info(
            f"[flow] {channel_id} name={artist_name!r} "
            f"sections={[s for s in RELEASE_SECTIONS if artist_details.get(s)]}"
        )

        strategy_results: list[tuple[str, list[dict[str, Any]]]] = []

        paginated = self._get_albums_via_pagination(channel_id, artist_details)
        strategy_results.append(("1-manual-pagination", paginated))

        if artist_name:
            strategy_results.append(
                (
                    "2-search",
                    self._get_albums_via_search(channel_id, artist_name),
                )
            )

        preloaded: list[dict[str, Any]] = []
        for section_key in RELEASE_SECTIONS:
            section = artist_details.get(section_key) or {}
            preloaded.extend(self._collect_section_results(section))
        strategy_results.append(("3-preloaded", preloaded))

        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for label, entries in strategy_results:
            added = 0
            for entry in entries or []:
                key = self._album_key(entry)
                if not key or key in seen:
                    continue
                seen.add(key)
                merged.append(entry)
                added += 1
            logger.info(
                f"[merge] {label}: {len(entries or [])} raw, "
                f"{added} new, total {len(merged)}"
            )

        if not merged:
            logger.warning(f"[merge] no albums at all for {channel_id}")
        return merged

    def _get_albums_via_pagination(
        self, channel_id: str, artist_details: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Walk every release section, inline preview plus pagination."""
        collected: list[dict[str, Any]] = []

        for section_key in RELEASE_SECTIONS:
            section = artist_details.get(section_key) or {}
            if not isinstance(section, dict):
                continue

            inline = self._collect_section_results(section)
            collected.extend(inline)

            params = section.get("params")
            if not params:
                logger.info(
                    f"[pagination] {section_key}: no params; "
                    f"inline preview only ({len(inline)})"
                )
                continue

            try:
                albums = self.ytmusic.get_artist_albums(
                    channel_id, params=params, limit=None
                )
                if albums:
                    logger.info(
                        f"[pagination] {section_key}: paginated "
                        f"{len(albums)} (inline was {len(inline)})"
                    )
                    collected.extend(albums)
                else:
                    logger.info(
                        f"[pagination] {section_key}: pagination returned 0; "
                        f"inline only ({len(inline)})"
                    )
            except KeyError:
                logger.warning(
                    f"[pagination] {section_key}: parser mismatch; "
                    f"inline only ({len(inline)})"
                )
            except Exception as e:
                msg = str(e).splitlines()[0][:200]
                logger.warning(
                    f"[pagination] {section_key}: failed for {channel_id}: "
                    f"{type(e).__name__}: {msg}; inline only ({len(inline)})"
                )

        return collected

    def _get_albums_via_search(
        self, channel_id: str, artist_name: str
    ) -> list[dict[str, Any]]:
        """Fallback: search YT Music for the artist's albums."""
        if len(artist_name.strip()) < 3:
            logger.info(
                f"[search] skipped for {artist_name!r} "
                f"(name too short; relying on inline preview)"
            )
            return []
        try:
            results = self.ytmusic.search(artist_name, filter="albums", limit=30) or []
        except Exception as e:
            logger.warning(
                f"[search] failed for {artist_name}: "
                f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
            )
            return []

        target = artist_name.strip().casefold()

        def _norm(name: str | None) -> str:
            return (name or "").strip().casefold().split("(")[0].strip()

        def _name_matches(name: str | None) -> bool:
            n = _norm(name)
            if not n or not target:
                return False
            if n == target:
                return True
            if n.startswith(target + " "):
                return True
            if target.startswith(n + " "):
                return True
            return False

        def _primary(entry: dict[str, Any]) -> dict[str, Any] | None:
            artists = entry.get("artists") or []
            return artists[0] if artists else None

        def _matches_by_id(entry: dict[str, Any]) -> bool:
            return any((a.get("id") == channel_id) for a in entry.get("artists") or [])

        def _matches_by_primary(entry: dict[str, Any]) -> bool:
            p = _primary(entry)
            return bool(p and _name_matches(p.get("name")))

        by_id = [r for r in results if _matches_by_id(r)]
        by_primary = [r for r in results if _matches_by_primary(r)]

        primary_names: set[str] = set()
        for r in by_primary:
            p = _primary(r)
            if p:
                primary_names.add(_norm(p.get("name")))

        if by_id:
            matched = by_id
            reason = f"by id ({len(by_id)})"
        elif len(primary_names) > 3:
            matched = []
            sample = sorted(primary_names)[:5]
            reason = (
                f"ambiguous — {len(primary_names)} distinct primary "
                f"artists among {len(by_primary)} name matches "
                f"(e.g. {sample})"
            )
        elif by_primary:
            matched = by_primary
            reason = (
                f"by primary name — {len(primary_names)} distinct "
                f"primary artist(s): {sorted(primary_names)}"
            )
        else:
            matched = []
            reason = "no primary artist matched"

        logger.info(
            f"[search] {len(results)} raw, {len(by_id)} by id, "
            f"{len(by_primary)} by primary, {len(matched)} used for "
            f"{artist_name!r} ({reason})"
        )
        return matched

    @staticmethod
    def _collect_section_results(
        section: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Collect album entries already present in an artist-details section."""
        if not isinstance(section, dict):
            return []

        collected: list[dict[str, Any]] = []
        for key in ("results", "items"):
            value = section.get(key)
            if isinstance(value, list):
                collected.extend(v for v in value if isinstance(v, dict))

        if not collected and section.get("browseId"):
            collected.append(section)

        return collected

    def _album_playlist_url(self, album: dict[str, Any]) -> str | None:
        """Return a downloadable playlist URL for a ytmusicapi album entry."""
        if not isinstance(album, dict):
            return None

        playlist_id = album.get("playlistId") or album.get("audioPlaylistId")
        if isinstance(playlist_id, str) and playlist_id.startswith(
            ("OLAK5uy_", "VLOLAK5uy_")
        ):
            return ALBUM_PLAYLIST_URL_TEMPLATE.format(
                playlist_id=playlist_id.removeprefix("VL")
            )

        browse_id = album.get("browseId")
        if not isinstance(browse_id, str) or not browse_id:
            return None

        if browse_id in self._playlist_id_cache:
            cached = self._playlist_id_cache[browse_id]
            return (
                ALBUM_PLAYLIST_URL_TEMPLATE.format(playlist_id=cached)
                if cached
                else None
            )

        try:
            details = self.ytmusic.get_album(browse_id) or {}
        except Exception as e:
            msg = str(e).splitlines()[0][:120]
            logger.warning(
                f"[resolve] get_album({browse_id}) failed: {type(e).__name__}: {msg}"
            )
            self._playlist_id_cache[browse_id] = None
            return None

        audio_playlist_id = details.get("audioPlaylistId")
        if not audio_playlist_id:
            logger.warning(f"[resolve] no audioPlaylistId for {browse_id}")
            self._playlist_id_cache[browse_id] = None
            return None

        clean_playlist_id = str(audio_playlist_id).removeprefix("VL")
        self._playlist_id_cache[browse_id] = clean_playlist_id
        logger.info(f"[resolve] {browse_id} -> {clean_playlist_id}")
        return ALBUM_PLAYLIST_URL_TEMPLATE.format(playlist_id=clean_playlist_id)