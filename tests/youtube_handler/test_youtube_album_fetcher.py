"""Smoke tests for YoutubeAlbumFetcher after the InnerTube refactor."""

from unittest.mock import MagicMock

import pytest

from src.youtube_handler.youtube_album_fetcher import (
    ALBUM_PLAYLIST_URL_TEMPLATE,
    YoutubeAlbumFetcher,
)


# --- _parse_album_url: the four input forms ---

def test_parse_playlist_url():
    pid, bid = YoutubeAlbumFetcher._parse_album_url(
        "https://music.youtube.com/playlist?list=OLAK5uy_abc"
    )
    assert pid == "OLAK5uy_abc"
    assert bid is None


def test_parse_browse_url():
    pid, bid = YoutubeAlbumFetcher._parse_album_url(
        "https://music.youtube.com/browse/MPREb_xyz"
    )
    assert pid is None
    assert bid == "MPREb_xyz"


def test_parse_empty_url():
    assert YoutubeAlbumFetcher._parse_album_url("") == (None, None)


def test_parse_url_without_ids():
    assert YoutubeAlbumFetcher._parse_album_url(
        "https://music.youtube.com/"
    ) == (None, None)


# --- _sanitize_channel_id ---

def test_sanitize_bare_channel_id():
    assert YoutubeAlbumFetcher._sanitize_channel_id(
        "UC1234567890abcdef"
    ) == "UC1234567890abcdef"


def test_sanitize_channel_url():
    assert YoutubeAlbumFetcher._sanitize_channel_id(
        "https://music.youtube.com/channel/UC1234567890abcdef"
    ) == "UC1234567890abcdef"


def test_sanitize_empty():
    assert YoutubeAlbumFetcher._sanitize_channel_id("") == ""


# --- get_album_ids / get_album_songs with mocked YTMusic ---

def test_get_album_ids_empty_results():
    yt = MagicMock()
    yt.get_artist.return_value = {"name": "Test"}
    fetcher = YoutubeAlbumFetcher(ytmusic=yt)
    assert fetcher.get_album_ids("UC1234") == []


def test_get_album_songs_unsupported_url():
    with pytest.raises(ValueError):
        YoutubeAlbumFetcher.get_album_songs("not-a-url")


# --- search ambiguity guard ---

def test_search_short_name_skipped():
    yt = MagicMock()
    fetcher = YoutubeAlbumFetcher(ytmusic=yt)
    assert fetcher._get_albums_via_search("UC1234", "NF") == []
    yt.search.assert_not_called()