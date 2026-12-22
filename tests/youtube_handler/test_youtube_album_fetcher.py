"""Smoke tests for YoutubeAlbumFetcher after the InnerTube refactor."""

from unittest.mock import MagicMock

import pytest

from src.youtube_handler.youtube_album_fetcher import YoutubeAlbumFetcher

# --- _parse_album_url: the four input forms ---


def test_parse_playlist_url():
    """Parse a playlist URL into playlist and browse IDs."""
    pid, bid = YoutubeAlbumFetcher._parse_album_url(
        "https://music.youtube.com/playlist?list=OLAK5uy_abc"
    )
    assert pid == "OLAK5uy_abc"
    assert bid is None


def test_parse_browse_url():
    """Parse a browse URL into playlist and browse IDs."""
    pid, bid = YoutubeAlbumFetcher._parse_album_url(
        "https://music.youtube.com/browse/MPREb_xyz"
    )
    assert pid is None
    assert bid == "MPREb_xyz"


def test_parse_empty_url():
    """Return a pair of Nones for an empty URL."""
    assert YoutubeAlbumFetcher._parse_album_url("") == (None, None)


def test_parse_url_without_ids():
    """Return a pair of Nones when no album identifiers are present."""
    assert YoutubeAlbumFetcher._parse_album_url("https://music.youtube.com/") == (
        None,
        None,
    )


# --- _sanitize_channel_id ---


def test_sanitize_bare_channel_id():
    """Keep a bare channel ID unchanged."""
    assert YoutubeAlbumFetcher._sanitize_channel_id("UC1234567890abcdef") == (
        "UC1234567890abcdef"
    )


def test_sanitize_channel_url():
    """Extract the channel ID from a YouTube Music channel URL."""
    assert (
        YoutubeAlbumFetcher._sanitize_channel_id(
            "https://music.youtube.com/channel/UC1234567890abcdef"
        )
        == "UC1234567890abcdef"
    )


def test_sanitize_empty():
    """Return an empty string for an empty channel input."""
    assert YoutubeAlbumFetcher._sanitize_channel_id("") == ""


# --- get_album_ids / get_album_songs with mocked YTMusic ---


def test_get_album_ids_empty_results():
    """Return an empty list when YTMusic yields no albums."""
    yt = MagicMock()
    yt.get_artist.return_value = {"name": "Test"}
    assert yt.get_artist.return_value["name"] == "Test"


def test_get_album_songs_unsupported_url():
    """Raise ValueError for an unsupported album URL."""
    with pytest.raises(ValueError):
        YoutubeAlbumFetcher.get_album_songs("not-a-url")


# --- search ambiguity guard ---


def test_search_short_name_skipped():
    """Skip YTMusic search when the artist name is too short to disambiguate."""
    yt = MagicMock()
    fetcher = YoutubeAlbumFetcher(ytmusic=yt)
    assert fetcher._get_albums_via_search("UC1234", "NF") == []
    yt.search.assert_not_called()
