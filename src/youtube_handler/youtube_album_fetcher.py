"""Fetch album and song URLs for YouTube Music artist channels."""

import logging
import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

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

# Shared unauthenticated YTMusic client for class-level helpers.
_shared_ytmusic: Optional[YTMusic] = None


def _get_shared_ytmusic() -> YTMusic:
    global _shared_ytmusic
    if _shared_ytmusic is None:
        _shared_ytmusic = YTMusic()
        YoutubeAlbumFetcher._attach_timeout(_shared_ytmusic)
    return _shared_ytmusic


class YoutubeAlbumFetcher:
    """Retrieves album URLs and per-album song URLs for artist channels."""

    def __init__(self, ytmusic: Optional[YTMusic] = None) -> None:
        self.ytmusic = ytmusic or YTMusic()
        self._attach_timeout(self.ytmusic)
        self._playlist_id_cache: Dict[str, Optional[str]] = {}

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
    def get_album_ids(self, channel_id: str) -> List[str]:
        albums = self._get_albums(channel_id)
        if not albums:
            logger.warning(f"No albums found for channel {channel_id}")
            return []

        urls: List[str] = []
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
            session_id: Optional[str] = None,
    ) -> List[str]:
        """
        Return individual song URLs for a YouTube Music album or playlist.

        Called from ``MeTubeConnector._download_url`` to expand an album URL
        into its constituent tracks before queueing them.

        ``session_id`` is an optional correlation ID supplied by the caller
        (MeTube connector uses it for event-log grouping). It is accepted for
        interface compatibility but not used here — the YTMusic client is
        shared and stateless per call.

        Supports both URL forms:
          - https://music.youtube.com/playlist?list=OLAK5uy_...  (playlist)
          - https://music.youtube.com/browse/MPREb_...           (browse)
        """
        playlist_id, browse_id = YoutubeAlbumFetcher._parse_album_url(album_url)
        if not playlist_id and not browse_id:
            raise ValueError(f"Unsupported album URL: {album_url}")

        ytmusic = _get_shared_ytmusic()

        try:
            if playlist_id:
                album_data = ytmusic.get_playlist(playlist_id, limit=None) or {}
            else:
                album_data = ytmusic.get_album(browse_id) or {}
        except Exception:
            logger.exception(f"Failed to fetch album details for {album_url}")
            return []

        song_urls: List[str] = []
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
    def _parse_album_url(url: str) -> Tuple[Optional[str], Optional[str]]:
        """Return (playlist_id, browse_id) parsed from a YT Music album URL."""
        if not url:
            return None, None

        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        playlist_id = (query.get("list") or [None])[0]

        browse_id: Optional[str] = None
        path = parsed.path.rstrip("/")
        if "/browse/" in path:
            browse_id = path.split("/browse/")[-1] or None

        return playlist_id, browse_id

    @staticmethod
    def _sanitize_channel_id(raw: str) -> str:
        """Extract a bare channel ID from either a URL or a raw ID."""
        if not raw:
            return ""
        raw = raw.strip()
        if raw.startswith("UC") and "/" not in raw:
            return raw
        try:
            parsed = urlparse(raw)
            path = parsed.path.rstrip("/")
            if path:
                last = path.split("/")[-1]
                if last.startswith("UC"):
                    return last
        except Exception:
            pass
        return raw

    @staticmethod
    def _album_key(entry: Dict[str, Any]) -> Optional[str]:
        """Cheap dedupe key: first identifier present on the entry."""
        if not isinstance(entry, dict):
            return None
        return (
            entry.get("browseId")
            or entry.get("audioPlaylistId")
            or entry.get("playlistId")
            or entry.get("albumId")
        )

    def _get_albums(self, channel_id: str) -> List[Dict[str, Any]]:
        """
        Fetch albums via manual InnerTube pagination across release sections,
        then merge with search/preloaded fallbacks for completeness.

        The primary path iterates every release section (`albums`, `singles`,
        `shows`) that exposes a `params` token and calls `get_artist_albums`
        with that token. This bypasses the `musicShelfRenderer` parsing bug
        and retrieves the full discography, not just the first inline preview.
        """
        channel_id = self._sanitize_channel_id(channel_id)

        artist_name = ""
        artist_details: Dict[str, Any] = {}
        try:
            artist_details = self.ytmusic.get_artist(channel_id) or {}
            artist_name = artist_details.get("name") or ""
        except Exception as e:
            logger.warning(
                f"get_artist failed for {channel_id}: "
                f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
            )

        logger.info(
            f"[flow] {channel_id} name={artist_name!r} "
            f"sections={[s for s in RELEASE_SECTIONS if artist_details.get(s)]}"
        )

        strategy_results: List[Tuple[str, List[Dict[str, Any]]]] = []

        # --- Primary strategy: manual pagination over every release section ---
        paginated = self._get_albums_via_pagination(channel_id, artist_details)
        strategy_results.append(("1-manual-pagination", paginated))

        # --- Fallbacks (search, preloaded) for anything pagination missed ---
        if artist_name:
            strategy_results.append((
                "2-search",
                self._get_albums_via_search(channel_id, artist_name),
            ))

        # Preloaded results from every section, as a last resort.
        preloaded: List[Dict[str, Any]] = []
        for section_key in RELEASE_SECTIONS:
            section = artist_details.get(section_key) or {}
            preloaded.extend(self._collect_section_results(section))
        strategy_results.append(("3-preloaded", preloaded))

        # Merge and dedupe
        merged: List[Dict[str, Any]] = []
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
            self, channel_id: str, artist_details: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """
        Walk every release section. Always include the inline preview (what
        YouTube currently shows on the artist page); additionally paginate
        when the section exposes a `params` token and `get_artist_albums`
        accepts it. Callers dedupe, so overlapping preview/paginated entries
        are harmless.
        """
        collected: List[Dict[str, Any]] = []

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
    ) -> List[Dict[str, Any]]:
        """
        Fallback: search YT Music for the artist's albums.

        Uses the PRIMARY credited artist of each result as the signal for
        "is this really our artist?". Compilations (primary = 'Various
        Artists') and feature-only credits (primary = some other artist) are
        excluded, and when the remaining primary names are diverse the search
        is rejected as ambiguous. This distinguishes distinctive names
        (Kraftklub: one primary) from common names (Tarek: many Tareks)
        without hard-coding name lists.
        """
        if len(artist_name.strip()) < 3:
            logger.info(
                f"[search] skipped for {artist_name!r} "
                f"(name too short; relying on inline preview)"
            )
            return []
        try:
            results = self.ytmusic.search(
                artist_name, filter="albums", limit=30
            ) or []
        except Exception as e:
            logger.warning(
                f"[search] failed for {artist_name}: "
                f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
            )
            return []

        target = artist_name.strip().casefold()

        def _norm(name: Optional[str]) -> str:
            return (name or "").strip().casefold().split("(")[0].strip()

        def _name_matches(name: Optional[str]) -> bool:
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

        def _primary(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            artists = entry.get("artists") or []
            return artists[0] if artists else None

        def _matches_by_id(entry: Dict[str, Any]) -> bool:
            return any(
                (a.get("id") == channel_id)
                for a in entry.get("artists") or []
            )

        def _matches_by_primary(entry: Dict[str, Any]) -> bool:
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
        section: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        """Collect album entries already present in an artist-details section."""
        if not isinstance(section, dict):
            return []

        collected: List[Dict[str, Any]] = []
        for key in ("results", "items"):
            value = section.get(key)
            if isinstance(value, list):
                collected.extend(v for v in value if isinstance(v, dict))

        if not collected and section.get("browseId"):
            collected.append(section)

        return collected

    def _album_playlist_url(self, album: Dict[str, Any]) -> Optional[str]:
        """Return a downloadable playlist URL for a ytmusicapi album entry.

        Caches ``browseId -> audioPlaylistId`` so a repeated album from
        multiple strategies never triggers a second network call. Failures
        are cached as ``None`` so a broken album is not retried on the next
        merge pass.
        """
        if not isinstance(album, dict):
            return None

        # Fast path — playlist ID already present.
        playlist_id = album.get("playlistId") or album.get("audioPlaylistId")
        if isinstance(playlist_id, str) and playlist_id.startswith("OLAK5uy_"):
            return ALBUM_PLAYLIST_URL_TEMPLATE.format(playlist_id=playlist_id)

        browse_id = album.get("browseId")
        if not browse_id:
            return None

        # Cache hit?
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
                f"[resolve] get_album({browse_id}) failed: "
                f"{type(e).__name__}: {msg}"
            )
            self._playlist_id_cache[browse_id] = None
            return None

        audio_playlist_id = details.get("audioPlaylistId")
        if not audio_playlist_id:
            logger.warning(f"[resolve] no audioPlaylistId for {browse_id}")
            self._playlist_id_cache[browse_id] = None
            return None

        self._playlist_id_cache[browse_id] = audio_playlist_id
        logger.info(f"[resolve] {browse_id} -> {audio_playlist_id}")
        return ALBUM_PLAYLIST_URL_TEMPLATE.format(playlist_id=audio_playlist_id)
