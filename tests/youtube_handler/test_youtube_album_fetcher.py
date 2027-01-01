"""Smoke and unit tests for YoutubeAlbumFetcher after the InnerTube refactor."""

from unittest.mock import MagicMock, patch

import pytest

from src.youtube_handler.youtube_album_fetcher import YoutubeAlbumFetcher

# --- _parse_album_url: the four input forms + bare IDs ---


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


def test_parse_bare_playlist_id():
    """Parse a bare OLAK5uy_ or VLOLAK5uy_ ID into a playlist ID."""
    assert YoutubeAlbumFetcher._parse_album_url("OLAK5uy_abc") == ("OLAK5uy_abc", None)
    assert YoutubeAlbumFetcher._parse_album_url("VLOLAK5uy_abc") == (
        "OLAK5uy_abc",
        None,
    )


def test_parse_empty_url():
    """Return a pair of Nones for an empty URL."""
    assert YoutubeAlbumFetcher._parse_album_url("") == (None, None)


def test_parse_url_without_ids():
    """Return a pair of Nones when no album identifiers are present."""
    assert YoutubeAlbumFetcher._parse_album_url("https://music.youtube.com/") == (
        None,
        None,
    )


# --- _sanitize_channel_id / resolve_channel_id ---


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


def test_resolve_handle_url_to_channel_id():
    """Resolve an @handle URL to its canonical UC... channel ID."""
    channel_id = "UC1234567890abcdefghijkl"
    mock_resp = MagicMock()
    mock_resp.ok = True
    mock_resp.url = f"https://music.youtube.com/channel/{channel_id}"
    mock_resp.text = ""

    with patch(
        "src.youtube_handler.youtube_album_fetcher.requests.get",
        return_value=mock_resp,
    ):
        fetcher = YoutubeAlbumFetcher(ytmusic=MagicMock())
        resolved = fetcher.resolve_channel_id("https://music.youtube.com/@Apsilon_21")

    assert resolved == channel_id


def test_resolve_handle_via_search_fallback_and_cache():
    """Fall back to YTMusic artist search when HTML sniffing returns nothing."""
    channel_id = "UC1234567890abcdefghijkl"
    yt = MagicMock()
    yt.search.return_value = [
        {"browseId": channel_id, "artist": "Falling In Reverse"},
    ]

    with patch(
        "src.youtube_handler.youtube_album_fetcher.requests.get",
        return_value=MagicMock(ok=False, url="", text=""),
    ) as mock_get:
        fetcher = YoutubeAlbumFetcher(ytmusic=yt)
        resolved = fetcher.resolve_channel_id(
            "https://music.youtube.com/@FallingInReverse"
        )
        cached = fetcher.resolve_channel_id(
            "https://music.youtube.com/@fallinginreverse"
        )

    assert resolved == channel_id
    assert cached == channel_id
    assert mock_get.call_count == 2
    assert yt.search.call_count == 1


# --- get_album_ids / get_album_songs with mocked YTMusic ---


def test_get_album_ids_empty_results():
    """Return an empty list when YTMusic yields no albums."""
    yt = MagicMock()
    yt.get_artist.return_value = {"name": "Test"}
    fetcher = YoutubeAlbumFetcher(ytmusic=yt)
    assert fetcher.get_album_ids("UC1234567890abcdefghijkl") == []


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


def test_resolve_handle_consent_redirect_falls_back_to_search():
    """Fall back to YTMusic artist search when HTML requests redirect to consent."""
    channel_id = "UCXVEAxcQ_B17zRsFXYSjQDg"
    yt = MagicMock()
    yt.search.return_value = [
        {"browseId": channel_id, "artist": "BSK"},
        {"browseId": "UCcjSaC3ScSPYlRFQRR_FWCQ", "artist": "BSK"},
    ]

    consent_resp = MagicMock(
        ok=True,
        url="https://consent.youtube.com/ml?continue=https://www.youtube.com/@bsk_punk",
        text="",
    )

    with patch(
        "src.youtube_handler.youtube_album_fetcher.requests.get",
        return_value=consent_resp,
    ) as mock_get:
        fetcher = YoutubeAlbumFetcher(ytmusic=yt)
        resolved = fetcher.resolve_channel_id("https://music.youtube.com/@bsk_punk")
        cached = fetcher.resolve_channel_id("https://music.youtube.com/@BSK_PUNK")

    assert resolved == channel_id
    assert cached == channel_id
    assert mock_get.call_count == 2
    assert yt.search.call_count == 1
