import os
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from api.models import Account, Review
from spotify.exceptions import InvalidSpotifyToken
from spotify.models import Album, Search, Track
from spotify.services.token import execute_spotify_with_token_retry, get_spotify_token
from users.models import CustomUser


def _spotify_album_payload(album_id="sp_alb_1", name="Kid A"):
    return {
        "id": album_id,
        "name": name,
        "album_type": "album",
        "images": [{"url": "https://i.scdn.co/image/kida"}],
        "artists": [{"name": "Radiohead"}],
        "release_date": "2000-10-02",
        "total_tracks": 2,
        "tracks": {
            "items": [
                {
                    "id": f"{album_id}_t1",
                    "name": "Everything In Its Right Place",
                    "artists": [{"name": "Radiohead"}],
                    "explicit": False,
                },
                {
                    "id": f"{album_id}_t2",
                    "name": "Kid A",
                    "artists": [{"name": "Radiohead"}],
                    "explicit": True,
                },
            ]
        },
    }


def _mock_http_response(status_code=200, json_data=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data if json_data is not None else {}
    resp.text = text
    return resp


class SpotifyTokenServiceTests(APITestCase):
    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "cached-token"}, clear=False)
    @patch("spotify.services.token.requests.post")
    def test_get_spotify_token_returns_cached_env_without_http_call(self, mock_post):
        token = get_spotify_token()
        self.assertEqual(token, "cached-token")
        mock_post.assert_not_called()

    @patch("spotify.services.token.requests.post")
    def test_get_spotify_token_fetches_lazily_when_missing(self, mock_post):
        mock_post.return_value = _mock_http_response(200, {"access_token": "lazy-token"})
        with patch.dict(
            os.environ,
            {"SPOTIFY_CLIENT_ID": "cid", "SPOTIFY_CLIENT_SECRET": "csec"},
            clear=False,
        ):
            os.environ.pop("SPOTIFY_ACCESS_TOKEN", None)
            token = get_spotify_token()

            self.assertEqual(token, "lazy-token")
            self.assertEqual(os.environ.get("SPOTIFY_ACCESS_TOKEN"), "lazy-token")
            mock_post.assert_called_once()

    @patch("spotify.services.token.setup_spotify_token", return_value="refreshed-token")
    def test_execute_spotify_with_token_retry_refreshes_and_retries_once(self, mock_setup):
        calls = {"count": 0}

        def flaky_action(value):
            calls["count"] += 1
            if calls["count"] == 1:
                raise InvalidSpotifyToken()
            return f"ok:{value}"

        result = execute_spotify_with_token_retry(flaky_action, "album-1")
        self.assertEqual(result, "ok:album-1")
        self.assertEqual(calls["count"], 2)
        mock_setup.assert_called_once()

    @patch("spotify.services.token.setup_spotify_token", return_value="refreshed-token")
    def test_execute_spotify_with_token_retry_propagates_persistent_failure(self, mock_setup):
        def always_invalid():
            raise InvalidSpotifyToken()

        with self.assertRaises(InvalidSpotifyToken):
            execute_spotify_with_token_retry(always_invalid)
        mock_setup.assert_called_once()


class SpotifyAlbumEndpointTests(APITestCase):
    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "valid-token"}, clear=False)
    @patch("spotify.services.album.requests.get")
    def test_get_album_fetches_persists_and_serves_from_local_cache(self, mock_get):
        mock_get.return_value = _mock_http_response(200, _spotify_album_payload("alb_cache", "Kid A"))

        first_resp = self.client.get("/spotify/albums/alb_cache/")
        self.assertEqual(first_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(first_resp.data["id"], "alb_cache")
        self.assertEqual(first_resp.data["name"], "Kid A")
        self.assertTrue(first_resp.data["explicit"])
        self.assertEqual(Album.objects.filter(id="alb_cache").count(), 1)
        self.assertEqual(Track.objects.filter(album_id="alb_cache").count(), 2)
        self.assertEqual(mock_get.call_count, 1)

        # Second call within 12h must be served from DB cache without HTTP call
        second_resp = self.client.get("/spotify/albums/alb_cache/")
        self.assertEqual(second_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(second_resp.data["name"], "Kid A")
        self.assertEqual(mock_get.call_count, 1)

    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "expired-token"}, clear=False)
    @patch("spotify.services.token.requests.post")
    @patch("spotify.services.album.requests.get")
    def test_get_album_retries_on_401_invalid_token(self, mock_get, mock_post):
        mock_post.return_value = _mock_http_response(200, {"access_token": "fresh-token"})
        mock_get.side_effect = [
            _mock_http_response(401, text="Unauthorized"),
            _mock_http_response(200, _spotify_album_payload("alb_retry", "OK Computer")),
        ]

        response = self.client.get("/spotify/albums/alb_retry/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["name"], "OK Computer")
        self.assertEqual(mock_get.call_count, 2)
        mock_post.assert_called_once()
        self.assertEqual(os.environ.get("SPOTIFY_ACCESS_TOKEN"), "fresh-token")

    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "valid-token"}, clear=False)
    @patch("spotify.services.album.requests.get")
    def test_get_album_propagates_spotify_error_status(self, mock_get):
        mock_get.return_value = _mock_http_response(404, text="Not Found")

        response = self.client.get("/spotify/albums/missing_id/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data["spotify_error"]["status"], 404)


class SpotifySearchEndpointTests(APITestCase):
    def test_search_without_query_returns_400(self):
        response = self.client.get("/spotify/search/")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "valid-token"}, clear=False)
    @patch("spotify.services.search.is_in_valid_search_interval", return_value=True)
    @patch("requests.get")
    def test_search_fetches_saves_and_uses_cached_search(self, mock_get, _mock_interval):
        mock_get.side_effect = [
            _mock_http_response(200, {"albums": {"items": [{"id": "sp_s1"}]}}),
            _mock_http_response(200, {"albums": [_spotify_album_payload("sp_s1", "Amnesiac")]}),
        ]

        first_resp = self.client.get("/spotify/search/", {"q": "radiohead"})
        self.assertEqual(first_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(first_resp.data), 1)
        self.assertEqual(first_resp.data[0]["name"], "Amnesiac")
        self.assertTrue(Search.objects.filter(q="radiohead").exists())
        self.assertEqual(mock_get.call_count, 2)

        # Second call via path action hits cached Search without HTTP calls
        second_resp = self.client.get("/spotify/search/radiohead/")
        self.assertEqual(second_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(second_resp.data[0]["name"], "Amnesiac")
        self.assertEqual(mock_get.call_count, 2)

    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "expired-token"}, clear=False)
    @patch("requests.post")
    @patch("requests.get")
    def test_search_retries_on_401_invalid_token(self, mock_get, mock_post):
        mock_post.return_value = _mock_http_response(200, {"access_token": "new-search-token"})
        mock_get.side_effect = [
            _mock_http_response(401, text="Unauthorized"),
            _mock_http_response(200, {"albums": {"items": [{"id": "sp_s2"}]}}),
            _mock_http_response(200, {"albums": [_spotify_album_payload("sp_s2", "The Bends")]}),
        ]

        response = self.client.get("/spotify/search/", {"q": "bends"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["name"], "The Bends")
        self.assertEqual(mock_get.call_count, 3)
        mock_post.assert_called_once()


class SpotifyTokenAndMaintenanceEndpointTests(APITestCase):
    def setUp(self):
        self.regular_user = CustomUser.objects.create_user(
            username="listener",
            email="listener@example.com",
            name="Listener",
            password="Password123!",
        )
        self.account = Account.objects.create(user=self.regular_user)
        self.admin_user = CustomUser.objects.create_superuser(
            username="staff",
            email="staff@example.com",
            name="Staff",
            password="AdminPassword123!",
        )

    @patch.dict(os.environ, {"SPOTIFY_ACCESS_TOKEN": "secret-token"}, clear=False)
    def test_spotify_token_endpoint_restricted_to_admin(self):
        self.assertEqual(self.client.get("/spotify/token/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.regular_user)
        self.assertEqual(self.client.get("/spotify/token/").status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/spotify/token/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"access_token": "secret-token"})

    def test_old_cleanup_endpoints_validate_chunk_size_bounds(self):
        self.client.force_authenticate(user=self.admin_user)
        for url in ("/spotify/old-searches/", "/spotify/old-albums/"):
            self.assertEqual(
                self.client.post(url, {"chunk_size": 1001}, format="json").status_code,
                status.HTTP_400_BAD_REQUEST,
            )
            self.assertEqual(
                self.client.post(url, {"chunk_size": 0}, format="json").status_code,
                status.HTTP_400_BAD_REQUEST,
            )
            self.assertEqual(
                self.client.post(url, {"chunk_size": 1000}, format="json").status_code,
                status.HTTP_200_OK,
            )

    def test_old_albums_and_searches_cleanup_preserves_reviewed_albums(self):
        self.assertEqual(self.client.post("/spotify/old-albums/", {}, format="json").status_code, status.HTTP_401_UNAUTHORIZED)

        old_time = timezone.now() - timedelta(days=5)
        stale_unreviewed = Album.objects.create(id="stale_1", data={"id": "stale_1", "name": "Stale"})
        stale_reviewed = Album.objects.create(id="stale_2", data={"id": "stale_2", "name": "Reviewed"})
        Review.objects.create(account=self.account, album=stale_reviewed, score=Decimal("8.5"))
        Album.objects.filter(id__in=["stale_1", "stale_2"]).update(updated_at=old_time)

        stale_search = Search.objects.create(q="old query")
        Search.objects.filter(q=stale_search.q).update(updated_at=old_time)

        self.client.force_authenticate(user=self.admin_user)

        albums_resp = self.client.post(
            "/spotify/old-albums/",
            {"days": 1, "detailed": True, "clean": True},
            format="json",
        )
        self.assertEqual(albums_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(albums_resp.data["count"], 1)
        self.assertFalse(Album.objects.filter(id="stale_1").exists())
        self.assertTrue(Album.objects.filter(id="stale_2").exists())

        searches_resp = self.client.post(
            "/spotify/old-searches/",
            {"days": 1, "detailed": True, "clean": True},
            format="json",
        )
        self.assertEqual(searches_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(searches_resp.data["count"], 1)
        self.assertEqual(searches_resp.data["deleted_count"], 1)
        self.assertEqual(searches_resp.data["searches"], ["old query"])
        self.assertFalse(Search.objects.filter(q="old query").exists())

    @patch("spotify.services.search.get_current_search_hours_interval")
    def test_old_albums_preserves_active_search_and_chunks_deletions(self, mock_interval):
        from spotify.services.album import old_albums
        from spotify.services.search import old_searches

        # Freeze the active search window so the test never flakes at interval boundaries.
        mock_interval.return_value = timezone.now() - timedelta(hours=1)
        old_time = timezone.now() - timedelta(days=3)

        stale_albums = [
            Album.objects.create(id=f"chunk_alb_{i}", data={"id": f"chunk_alb_{i}", "name": f"Album {i}"})
            for i in range(5)
        ]
        for alb in stale_albums:
            Track.objects.create(id=f"trk_{alb.id}", album=alb, data={"id": f"trk_{alb.id}", "name": "Track 1"})

        active_search_album = Album.objects.create(
            id="active_search_alb",
            data={"id": "active_search_alb", "name": "Active Search Album"},
        )
        Album.objects.filter(
            id__in=[a.id for a in stale_albums] + [active_search_album.id]
        ).update(updated_at=old_time)

        active_search = Search.objects.create(q="fresh search")
        active_search.albums.add(active_search_album)

        stale_searches = [Search.objects.create(q=f"stale_q_{i}") for i in range(5)]
        Search.objects.filter(q__in=[s.q for s in stale_searches]).update(updated_at=old_time)

        # Dry-run should not delete anything
        dry_albums = old_albums(days=1, detailed=True, clean=False, chunk_size=2)
        self.assertEqual(dry_albums["count"], 5)
        self.assertEqual(len(dry_albums["albums"]), 5)
        self.assertNotIn("deleted_count", dry_albums)
        self.assertEqual(Album.objects.filter(id__startswith="chunk_alb_").count(), 5)

        # Clean albums in chunks of 2; active_search_album must be preserved
        cleaned_albums = old_albums(days=1, detailed=False, clean=True, chunk_size=2)
        self.assertEqual(cleaned_albums["count"], 5)
        self.assertEqual(cleaned_albums["deleted_count"], 5)
        self.assertEqual(cleaned_albums["deleted_cascade_count"], 10)  # 5 albums + 5 tracks
        self.assertEqual(cleaned_albums["skipped_count"], 0)
        self.assertEqual(Album.objects.filter(id__startswith="chunk_alb_").count(), 0)
        self.assertTrue(Album.objects.filter(id="active_search_alb").exists())

        # Clean stale searches in chunks of 2; active search must be preserved
        cleaned_searches = old_searches(days=1, detailed=True, clean=True, chunk_size=2)
        self.assertEqual(cleaned_searches["count"], 5)
        self.assertEqual(cleaned_searches["deleted_count"], 5)
        self.assertEqual(Search.objects.filter(q__startswith="stale_q_").count(), 0)
        self.assertTrue(Search.objects.filter(q="fresh search").exists())

    def test_old_albums_fallback_on_protected_error_counts_skipped(self):
        from django.db.models.deletion import ProtectedError
        from django.db.models.query import QuerySet
        from spotify.services.album import old_albums

        old_time = timezone.now() - timedelta(days=3)
        alb_ok = Album.objects.create(id="prot_ok", data={"id": "prot_ok", "name": "OK"})
        alb_blocked = Album.objects.create(id="prot_blocked", data={"id": "prot_blocked", "name": "Blocked"})
        Album.objects.filter(id__in=[alb_ok.id, alb_blocked.id]).update(updated_at=old_time)

        real_delete = QuerySet.delete

        def flaky_delete(qs):
            pks = list(qs.values_list("pk", flat=True))
            if "prot_blocked" in pks:
                raise ProtectedError("protected", set())
            return real_delete(qs)

        with patch.object(QuerySet, "delete", autospec=True, side_effect=flaky_delete):
            result = old_albums(days=1, clean=True, chunk_size=10)

        self.assertEqual(result["count"], 2)
        self.assertEqual(result["deleted_count"], 1)
        self.assertEqual(result["skipped_count"], 1)
        self.assertFalse(Album.objects.filter(id="prot_ok").exists())
        self.assertTrue(Album.objects.filter(id="prot_blocked").exists())

    def test_cleanup_spotify_cache_management_command(self):
        from io import StringIO
        from django.core.management import call_command

        old_time = timezone.now() - timedelta(days=3)
        stale_album = Album.objects.create(id="cmd_stale", data={"id": "cmd_stale", "name": "Cmd Stale"})
        reviewed_album = Album.objects.create(id="cmd_reviewed", data={"id": "cmd_reviewed", "name": "Cmd Reviewed"})
        Review.objects.create(account=self.account, album=reviewed_album, score=Decimal("8.0"))
        Album.objects.filter(id__in=[stale_album.id, reviewed_album.id]).update(updated_at=old_time)

        stale_search = Search.objects.create(q="cmd old search")
        stale_search.albums.add(stale_album)
        Search.objects.filter(q=stale_search.q).update(updated_at=old_time)

        dry_out = StringIO()
        call_command("cleanup_spotify_cache", "--days", "1", stdout=dry_out)
        self.assertIn("mode=DRY-RUN", dry_out.getvalue())
        self.assertTrue(Search.objects.filter(q=stale_search.q).exists())
        self.assertTrue(Album.objects.filter(id=stale_album.id).exists())

        clean_out = StringIO()
        call_command(
            "cleanup_spotify_cache",
            "--days",
            "1",
            "--clean",
            "--search-chunk-size",
            "1",
            "--album-chunk-size",
            "1",
            stdout=clean_out,
        )
        output = clean_out.getvalue()
        self.assertIn("mode=CLEAN", output)
        self.assertIn("[searches] eligible=1 deleted=1", output)
        self.assertIn("[albums] eligible=1 deleted=1", output)
        self.assertFalse(Search.objects.filter(q=stale_search.q).exists())
        self.assertFalse(Album.objects.filter(id=stale_album.id).exists())
        self.assertTrue(Album.objects.filter(id=reviewed_album.id).exists())
