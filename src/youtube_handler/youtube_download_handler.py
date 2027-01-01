"""Handler for downloading music from YouTube."""

import logging
from urllib.parse import urlparse

import src.logging_config  # noqa: F401
from src.database_connector import DatabaseConnector
from src.download_handler_base import DownloadHandlerBase
from src.logging.event_logger import log_event
from src.youtube_handler.me_tube_connector import MeTubeConnector
from src.youtube_handler.youtube_album_fetcher import (
    ALBUM_PLAYLIST_URL_TEMPLATE,
    YoutubeAlbumFetcher,
)

logger = logging.getLogger("app.yt_download_handler")
logger.setLevel(logging.INFO)


@log_event("youtube.album.added")
def _log_added_album(
    album_url: str,
    database_album_id: int,
    channel_url: str,
    session_id: str | None = None,
) -> dict[str, str | int]:
    """Log the addition of an album to the database."""
    return {
        "album_url": album_url,
        "database_album_id": database_album_id,
        "channel_url": channel_url,
    }


@log_event("youtube.song.added")
def _log_added_song(
    song_url: str,
    database_song_id: int,
    album_url: str | None,
    session_id: str | None = None,
) -> dict[str, str | int | None]:
    """Log the addition of a song to the database."""
    return {
        "song_url": song_url,
        "database_song_id": database_song_id,
        "album_url": album_url,
    }


def _normalize_album_url(album_url: str) -> str:
    """Normalize an album playlist URL or bare playlist ID to a full URL."""
    cleaned = album_url.strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    playlist_id = cleaned.removeprefix("VL")
    return ALBUM_PLAYLIST_URL_TEMPLATE.format(playlist_id=playlist_id)


def _strip_query_params(url: str) -> str:
    """Strip tracking query parameters from a URL while preserving path."""
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        return cleaned
    parsed = urlparse(cleaned)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


class YoutubeDownloadHandler(DownloadHandlerBase):
    """Handler for downloading music from YouTube."""

    def __init__(self, db_connector: DatabaseConnector) -> None:
        """Initialize YoutubeDownloadHandler."""
        self.mt_connector = MeTubeConnector()
        self.db_connector = db_connector

    @log_event("youtube.download")
    def download(
        self,
        url: str,
        auto_download: bool = False,
        download_format: str = "mp3",
        quality: str = "Best",
        session_id: str | None = None,
        **kwargs,
    ) -> None:
        """Download music from a YouTube URL."""
        add_without_download = kwargs.get("add_without_download", False)

        if "channel" in url or "/@" in url or url.strip().startswith("@"):
            self._handle_channel_url(
                url,
                auto_download,
                quality=quality,
                download_format=download_format,
                add_without_download=add_without_download,
                session_id=session_id,
            )
        elif "playlist" in url or "watch?v=" in url:
            self.mt_connector.queue_download(
                url,
                quality=quality,
                download_format=download_format,
                add_without_download=add_without_download,
                session_id=session_id,
            )
        else:
            raise ValueError(f"Unsupported YouTube URL format: {url}")

    @log_event("youtube.handle_channel")
    def _handle_channel_url(
        self,
        channel_url: str,
        auto_download: bool,
        quality: str,
        download_format: str,
        add_without_download: bool = False,
        session_id: str | None = None,
    ) -> None:
        """Handle adding a YouTube channel URL to the database."""
        clean_channel_url = _strip_query_params(channel_url)
        fetcher = YoutubeAlbumFetcher()
        canonical_channel_id = fetcher.resolve_channel_id(clean_channel_url)
        has_uc_id = canonical_channel_id.startswith("UC") and (
                "/" not in canonical_channel_id
        )
        canonical_channel_url = (
            f"https://music.youtube.com/channel/{canonical_channel_id}"
            if has_uc_id
            else clean_channel_url
        )

        lookup_target = canonical_channel_id if has_uc_id else clean_channel_url
        album_urls = fetcher.get_album_ids(lookup_target, session_id=session_id)

        self.db_connector.add_artist(canonical_channel_url, auto_download=auto_download)
        for raw_album_url in album_urls:
            album_url = _normalize_album_url(raw_album_url)
            try:
                self.mt_connector.queue_download(
                    album_url,
                    quality=quality,
                    download_format=download_format,
                    add_without_download=add_without_download,
                    session_id=session_id,
                )
            except Exception as e:
                raise RuntimeError(
                    f"Error queuing download for album {album_url}: {e}"
                ) from e

            database_album_id = self.db_connector.add_album(album_url)

            if database_album_id is None:
                logger.warning(
                    f"Failed to add album {album_url} to database "
                    f"for channel {canonical_channel_url}"
                )
                continue

            album_id = (
                database_album_id[0]
                if hasattr(database_album_id, "__getitem__")
                else database_album_id
            )
            _log_added_album(
                album_url, album_id, canonical_channel_url, session_id=session_id
            )

            songs = YoutubeAlbumFetcher.get_album_songs(
                album_url, session_id=session_id
            )
            for song_url in songs:
                database_song_id = self.db_connector.add_song(song_url)

                if database_song_id is None:
                    logger.warning(
                        f"Failed to add song {song_url} to database "
                        f"for album {album_url}"
                    )
                    continue

                song_id = (
                    database_song_id[0]
                    if hasattr(database_song_id, "__getitem__")
                    else database_song_id
                )
                _log_added_song(song_url, song_id, album_url, session_id=session_id)

    def get_warning(self, url: str) -> str | None:
        """Get a warning message for the given URL, if applicable."""
        if "youtube.com" in url and "music.youtube.com" not in url:
            return (
                "Using youtube.com links instead of music.youtube.com links "
                "is discouraged."
            )
        return None
