# youtube_album_fetcher.py
#
# Fetches every album belonging to a YouTube Music artist channel.
#
# Fix: ytmusicapi.get_artist_albums expects `params` to be a continuation
# token string (artist_details["albums"]["params"]), NOT the full artist
# dictionary. Passing the dict caused the call to fall back to the default
# first page (~10–25 albums). Passing the correct token with limit=None
# lets ytmusicapi paginate through the artist's entire discography.

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional

from ytmusicapi import YTMusic

logger = logging.getLogger(__name__)


class YoutubeAlbumFetcher:
    """Retrieves album (browse) IDs / URLs for a given artist channel."""

    def __init__(self, ytmusic: Optional[YTMusic] = None) -> None:
        # Allow injection for testing; default to an unauthenticated client.
        self.ytmusic = ytmusic or YTMusic()

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def get_album_ids(self, channel_id: str) -> List[str]:
        """
        Return the browse IDs (or URLs) of every album for `channel_id`.

        The previous implementation capped out around ten albums because it
        passed the wrong `params` value into `get_artist_albums`. This method
        now uses the album section's continuation token so that the full
        discography is returned.
        """
        albums = self._get_albums(channel_id)
        if not albums:
            logger.warning("No albums found for channel %s", channel_id)
            return []

        album_ids: List[str] = []
        seen: set[str] = set()

        for album in albums:
            album_id = self._extract_album_id(album)
            if not album_id or album_id in seen:
                continue
            seen.add(album_id)
            album_ids.append(album_id)

        logger.info(
            "Collected %d album(s) for channel %s", len(album_ids), channel_id
        )
        return album_ids

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #
    def _get_albums(self, channel_id: str) -> List[Dict[str, Any]]:
        """
        Fetch the full album list for an artist channel.

        The critical fix is in how `params` is obtained. We must fetch the
        artist details first, then pull the `params` token out of the
        `albums` section and hand *that string* to `get_artist_albums`.
        """
        try:
            artist_details = self.ytmusic.get_artist(channel_id) or {}
        except Exception:  # noqa: BLE001 - ytmusicapi raises assorted errors
            logger.exception("Failed to fetch artist details for %s", channel_id)
            return []

        albums_section = artist_details.get("albums") or {}
        params_token = albums_section.get("params")

        # Primary path: paginate using the correct continuation token.
        if params_token:
            try:
                albums = self.ytmusic.get_artist_albums(
                    channel_id,
                    params=params_token,
                    limit=None,  # follow all continuation pages
                )
                if albums:
                    return albums
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Paginated get_artist_albums failed for %s; "
                    "falling back to section results",
                    channel_id,
                )

        # Fallback 1: what the artist-details response already gave us.
        section_albums = self._collect_section_results(albums_section)
        if section_albums:
            logger.info(
                "Using %d album(s) embedded in artist details for %s",
                len(section_albums),
                channel_id,
            )
            return section_albums

        # Fallback 2: ask ytmusicapi directly without a token (best effort).
        try:
            fallback = self.ytmusic.get_artist_albums(channel_id, limit=None)
            return fallback or []
        except Exception:  # noqa: BLE001
            logger.exception(
                "Fallback get_artist_albums failed for %s", channel_id
            )
            return []

    @staticmethod
    def _collect_section_results(section: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Collect any album entries already present in the artist-details
        section payload. Handles both `results` and `browseId`-style shapes
        that different ytmusicapi versions have used.
        """
        if not isinstance(section, dict):
            return []

        collected: List[Dict[str, Any]] = []

        # Common shape: {"results": [ {...album...}, ... ]}
        for key in ("results", "items"):
            value = section.get(key)
            if isinstance(value, list):
                collected.extend(v for v in value if isinstance(v, dict))

        # Some versions expose a single browse entry under "browseId".
        if not collected and section.get("browseId"):
            collected.append(section)

        return collected

    @staticmethod
    def _extract_album_id(album: Dict[str, Any]) -> Optional[str]:
        """
        Pull a usable album identifier out of a ytmusicapi album entry.

        Prefers the browse ID; falls back to parsing it out of a URL.
        """
        if not isinstance(album, dict):
            return None

        browse_id = album.get("browseId")
        if browse_id:
            return browse_id

        album_id = album.get("albumId")
        if album_id:
            return album_id

        playlist_id = album.get("playlistId")
        if playlist_id:
            return playlist_id

        url = album.get("url") or album.get("link")
        if isinstance(url, str) and url:
            # e.g. https://music.youtube.com/browse/MPREb_...
            parts = [p for p in url.split("?")[0].split("/") if p]
            if parts:
                return parts[-1]

        return None


# ---------------------------------------------------------------------- #
# Convenience wrapper (optional)
# ---------------------------------------------------------------------- #
def fetch_all_album_ids(
    channel_id: str, ytmusic: Optional[YTMusic] = None
) -> List[str]:
    """Module-level helper mirroring YoutubeAlbumFetcher.get_album_ids."""
    return YoutubeAlbumFetcher(ytmusic=ytmusic).get_album_ids(channel_id)


def iter_album_ids(
    channel_ids: Iterable[str], ytmusic: Optional[YTMusic] = None
) -> Iterable[str]:
    """Yield album IDs across multiple artist channels, deduplicated."""
    seen: set[str] = set()
    fetcher = YoutubeAlbumFetcher(ytmusic=ytmusic)
    for channel_id in channel_ids:
        for album_id in fetcher.get_album_ids(channel_id):
            if album_id in seen:
                continue
            seen.add(album_id)
            yield album_id