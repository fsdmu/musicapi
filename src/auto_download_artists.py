"""Automatically download albums from artists marked for auto-download."""

import logging
import re

import src.logging_config  # initialize logging  # noqa: F401
from src.database_connector import DatabaseConnector
from src.youtube_handler.me_tube_connector import MeTubeConnector
from src.youtube_handler.youtube_album_fetcher import YoutubeAlbumFetcher

logger = logging.getLogger("app.auto_download_artists")
logger.setLevel(logging.INFO)

_CHANNEL_ID_RE = re.compile(r"^UC[a-zA-Z0-9_-]{22}$")


def main():
    """Automatically downloads albums from artists marked for auto-download."""
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)-7s %(name)s: %(message)s"
    )
    db = DatabaseConnector()
    mt = MeTubeConnector(base_url=None)

    # Instantiate once and reuse — avoids rebuilding a YTMusic client per artist.
    fetcher = YoutubeAlbumFetcher()

    artist_urls = db.get_auto_download_artists()
    for artist_url in artist_urls:
        try:
            resolved_id = fetcher.resolve_channel_id(artist_url)
            if not _CHANNEL_ID_RE.fullmatch(resolved_id):
                logger.warning(
                    f"Skipping artist {artist_url}: "
                    f"could not resolve to a UC channel ID "
                    f"(got {resolved_id!r})"
                )
                continue

            album_urls = fetcher.get_album_ids(resolved_id)
            if not album_urls:
                logger.warning(f"No albums found for artist {artist_url}")
                continue
            mt.queue_download(album_urls)
            logger.info(f"Queued {len(album_urls)} album(s) for artist {artist_url}")
        except Exception as e:
            logger.error(f"Error processing artist {artist_url}: {e}")


if __name__ == "__main__":
    main()
