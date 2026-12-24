import os
import socket
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import requests
from django.db import IntegrityError
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from api.models import Account, AlbumClick, Follow, Review, SearchClick, ShareClick, TrackScore
from api.views.proxy import PROXY_STRICT_VALIDATION_FLAG
from infra.models import Flag
from spotify.models import Album, Track
from users.models import CustomUser


def _make_album(album_id="alb1", name="Test Album", release_date=None):
    if release_date is None:
        release_date = timezone.now().date().isoformat()
    album = Album.objects.create(
        id=album_id,
        data={
            "id": album_id,
            "name": name,
            "type": "album",
            "cover": "https://i.scdn.co/image/cover1",
            "artists": ["Test Artist"],
            "date": release_date,
            "tracks_count": 2,
            "total_tracks": 2,
            "explicit": False,
        },
    )
    track1 = Track.objects.create(
        id=f"{album_id}_t1",
        album=album,
        data={"id": f"{album_id}_t1", "name": "Track 1", "artists": ["Test Artist"], "explicit": False, "number": 1},
    )
    track2 = Track.objects.create(
        id=f"{album_id}_t2",
        album=album,
        data={"id": f"{album_id}_t2", "name": "Track 2", "artists": ["Test Artist"], "explicit": False, "number": 2},
    )
    return album, [track1, track2]


def _make_account(username, email=None, is_admin=False):
    email = email or f"{username}@example.com"
    if is_admin:
        user = CustomUser.objects.create_superuser(
            username=username,
            email=email,
            name=username.title(),
            password="Password123!",
        )
    else:
        user = CustomUser.objects.create_user(
            username=username,
            email=email,
            name=username.title(),
            password="Password123!",
        )
    account = Account.objects.create(user=user)
    return user, account


class MyReviewsCRUDAndPermissionsTests(APITestCase):
    def setUp(self):
        self.user_a, self.account_a = _make_account("alice")
        self.user_b, self.account_b = _make_account("bob")
        self.no_account_user = CustomUser.objects.create_user(
            username="noaccount",
            email="noaccount@example.com",
            name="No Account",
            password="Password123!",
        )
        self.album, self.tracks = _make_album("alb_crud", "In Rainbows")

    def test_anonymous_and_no_account_users_cannot_access_my_reviews(self):
        self.assertEqual(self.client.get("/my/reviews/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.no_account_user)
        self.assertEqual(self.client.get("/my/reviews/").status_code, status.HTTP_403_FORBIDDEN)

    def test_review_full_crud_with_track_scores(self):
        self.client.force_authenticate(user=self.user_a)

        create_payload = {
            "album": self.album.id,
            "score": 9.3,
            "is_best_new": True,
            "text": "Masterpiece",
            "track_scores": [
                {"track": self.tracks[0].id, "score": 9.5},
                {"track": self.tracks[1].id, "score": 9.0},
            ],
        }
        create_resp = self.client.post("/my/reviews/", create_payload, format="json")
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.filter(account=self.account_a, album=self.album).count(), 1)
        self.assertEqual(TrackScore.objects.filter(account=self.account_a).count(), 2)

        list_resp = self.client.get("/my/reviews/")
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(list_resp.data["count"], 1)
        self.assertEqual(list_resp.data["results"][0]["album"]["id"], self.album.id)

        detail_resp = self.client.get(f"/my/reviews/{self.album.id}/")
        self.assertEqual(detail_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_resp.data["score"], Decimal("9.3"))
        self.assertEqual(len(detail_resp.data["track_scores"]), 2)

        patch_payload = {
            "score": 9.6,
            "text": "Even better on relisten",
            "track_scores": [{"track": self.tracks[0].id, "score": 10.0}],
        }
        patch_resp = self.client.patch(f"/my/reviews/{self.album.id}/", patch_payload, format="json")
        self.assertEqual(patch_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_resp.data["score"], Decimal("9.6"))
        self.assertEqual(
            TrackScore.objects.get(account=self.account_a, track=self.tracks[0]).score,
            Decimal("10.0"),
        )

        delete_resp = self.client.delete(f"/my/reviews/{self.album.id}/")
        self.assertEqual(delete_resp.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Review.objects.filter(account=self.account_a, album=self.album).exists())
        self.assertEqual(TrackScore.objects.filter(account=self.account_a).count(), 0)

    def test_duplicate_review_for_same_account_and_album_is_blocked(self):
        Review.objects.create(account=self.account_a, album=self.album, score=Decimal("8.0"))
        with self.assertRaises(IntegrityError):
            Review.objects.create(account=self.account_a, album=self.album, score=Decimal("9.0"))

    def test_owner_isolation_blocks_other_users_from_reading_updating_or_deleting(self):
        Review.objects.create(
            account=self.account_a,
            album=self.album,
            score=Decimal("8.5"),
            text="Alice review",
        )

        self.client.force_authenticate(user=self.user_b)
        self.assertEqual(self.client.get(f"/my/reviews/{self.album.id}/").status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(
            self.client.patch(f"/my/reviews/{self.album.id}/", {"score": 1.0}, format="json").status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(self.client.delete(f"/my/reviews/{self.album.id}/").status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(Review.objects.get(account=self.account_a, album=self.album).score, Decimal("8.5"))


class FollowAndProfileTests(APITestCase):
    def setUp(self):
        self.user_a, self.account_a = _make_account("alice")
        self.user_b, self.account_b = _make_account("bob")

    def test_follow_and_unfollow_flow_and_profile_flags(self):
        self.assertEqual(
            self.client.post("/my/profile/bob/follow/").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        self.client.force_authenticate(user=self.user_a)

        resp = self.client.post("/my/profile/bob/follow/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data, {"status": "followed"})
        self.assertTrue(Follow.objects.filter(follower=self.account_a, following=self.account_b).exists())

        # Idempotent repeat follow
        resp_repeat = self.client.post("/my/profile/bob/follow/")
        self.assertEqual(resp_repeat.status_code, status.HTTP_200_OK)
        self.assertEqual(Follow.objects.filter(follower=self.account_a, following=self.account_b).count(), 1)

        profile_resp = self.client.get("/my/profile/bob/")
        self.assertEqual(profile_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(profile_resp.data["is_account_owner"])
        self.assertTrue(profile_resp.data["is_following"])
        self.assertFalse(profile_resp.data["is_followed_by"])

        unfollow_resp = self.client.post("/my/profile/bob/unfollow/")
        self.assertEqual(unfollow_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(unfollow_resp.data, {"status": "unfollowed"})
        self.assertFalse(Follow.objects.filter(follower=self.account_a, following=self.account_b).exists())

    def test_self_follow_and_unknown_username_return_400(self):
        self.client.force_authenticate(user=self.user_a)

        self.assertEqual(self.client.post("/my/profile/alice/follow/").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.post("/my/profile/alice/unfollow/").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.post("/my/profile/ghost/follow/").status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.post("/my/profile/ghost/unfollow/").status_code, status.HTTP_400_BAD_REQUEST)


class FeedTests(APITestCase):
    def setUp(self):
        self.user_a, self.account_a = _make_account("alice")
        self.user_b, self.account_b = _make_account("bob")
        self.user_c, self.account_c = _make_account("charlie")

        self.album1, _ = _make_album("alb_f1", "Album One")
        self.album2, _ = _make_album("alb_f2", "Album Two")
        self.album3, _ = _make_album("alb_f3", "Album Three")

        self.account_a.follow(self.account_b)

        self.r_own = Review.objects.create(account=self.account_a, album=self.album1, score=Decimal("8.0"))
        self.r_followed = Review.objects.create(account=self.account_b, album=self.album2, score=Decimal("9.0"))
        self.r_unfollowed = Review.objects.create(account=self.account_c, album=self.album3, score=Decimal("7.0"))

    def test_feed_requires_auth_and_returns_own_and_followed_in_reverse_chronological_order(self):
        self.assertEqual(self.client.get("/my/feed/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.user_a)
        response = self.client.get("/my/feed/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 2)

        returned_album_ids = [item["review"]["album"]["id"] for item in response.data["results"]]
        self.assertEqual(returned_album_ids, ["alb_f2", "alb_f1"])
        self.assertNotIn("alb_f3", returned_album_ids)


class ProxySSRFTests(APITestCase):
    def setUp(self):
        self.strict_flag = Flag.objects.create(name=PROXY_STRICT_VALIDATION_FLAG, enabled=True)

    def _mock_public_dns(self, host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def _mock_private_dns(self, host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    def _mock_metadata_dns(self, host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    def _make_response(self, status_code=200, content_type="image/jpeg", chunks=(b"\xff\xd8\xff",), is_redirect=False):
        resp = MagicMock()
        resp.status_code = status_code
        resp.headers = {"Content-Type": content_type}
        resp.is_redirect = is_redirect
        resp.content = b"".join(chunks)
        resp.iter_content.return_value = iter(chunks)
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_missing_url_returns_400(self):
        response = self.client.get("/proxy/")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("api.views.proxy.requests.get")
    def test_legacy_mode_when_strict_flag_disabled(self, mock_get):
        self.strict_flag.enabled = False
        self.strict_flag.save()

        bad_scheme = self.client.get("/proxy/", {"url": "file:///etc/passwd"})
        self.assertEqual(bad_scheme.status_code, status.HTTP_400_BAD_REQUEST)

        mock_get.return_value = self._make_response(content_type="image/png", chunks=(b"LEGACY",))
        ok_resp = self.client.get("/proxy/", {"url": "https://example.com/pic.png"})
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.content, b"LEGACY")

    def test_invalid_scheme_credentials_and_disallowed_hosts_return_403(self):
        blocked_urls = [
            "file:///etc/passwd",
            "ftp://i.scdn.co/image/abc",
            "javascript:alert(1)",
            "https://user:pass@i.scdn.co/image/abc",
            "https://evil.example.com/image.png",
            "http://127.0.0.1:8000/admin/",
            "http://localhost/secret",
            "http://169.254.169.254/latest/meta-data/",
        ]
        for url in blocked_urls:
            with self.subTest(url=url):
                response = self.client.get("/proxy/", {"url": url})
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    @patch("api.views.proxy.socket.getaddrinfo")
    def test_allowed_domain_resolving_to_private_or_metadata_ip_is_blocked(self, mock_getaddrinfo):
        mock_getaddrinfo.side_effect = self._mock_private_dns
        resp_loopback = self.client.get("/proxy/", {"url": "https://i.scdn.co/image/abc"})
        self.assertEqual(resp_loopback.status_code, status.HTTP_403_FORBIDDEN)

        mock_getaddrinfo.side_effect = self._mock_metadata_dns
        resp_metadata = self.client.get("/proxy/", {"url": "https://i.scdn.co/image/abc"})
        self.assertEqual(resp_metadata.status_code, status.HTTP_403_FORBIDDEN)

    @patch("api.views.proxy.requests.get")
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_valid_spotify_cdn_image_succeeds(self, mock_getaddrinfo, mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        mock_get.return_value = self._make_response(content_type="image/png", chunks=(b"PNG", b"DATA"))

        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/image/cover123"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response.content, b"PNGDATA")
        mock_get.assert_called_once_with(
            "https://i.scdn.co/image/cover123",
            stream=True,
            timeout=10,
            allow_redirects=False,
        )

    @patch.dict(os.environ, {"PROXY_ALLOWED_DOMAINS": "cdn.custom.org"})
    @patch("api.views.proxy.requests.get")
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_proxy_allowed_domains_env_override(self, mock_getaddrinfo, mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        mock_get.return_value = self._make_response(content_type="image/webp", chunks=(b"WEBP",))

        self.assertEqual(
            self.client.get("/proxy/", {"url": "https://i.scdn.co/image/abc"}).status_code,
            status.HTTP_403_FORBIDDEN,
        )
        ok_resp = self.client.get("/proxy/", {"url": "https://cdn.custom.org/pic.webp"})
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_resp.content, b"WEBP")

    @patch("api.views.proxy.requests.get")
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_redirect_response_is_blocked_with_403(self, mock_getaddrinfo, mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        mock_get.return_value = self._make_response(status_code=302, is_redirect=True)

        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/image/redirect"})
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(mock_get.call_count, 1)

    @patch("api.views.proxy.requests.get")
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_non_image_content_type_returns_415(self, mock_getaddrinfo, mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        mock_get.return_value = self._make_response(content_type="text/html", chunks=(b"<html></html>",))

        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/page.html"})
        self.assertEqual(response.status_code, status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)

    @patch("api.views.proxy.MAX_CONTENT_BYTES", 10)
    @patch("api.views.proxy.requests.get")
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_oversized_response_returns_413(self, mock_getaddrinfo, mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        mock_get.return_value = self._make_response(content_type="image/jpeg", chunks=(b"123456", b"78901"))

        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/big.jpg"})
        self.assertEqual(response.status_code, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)

    @patch("api.views.proxy.requests.get", side_effect=requests.exceptions.Timeout)
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_upstream_timeout_returns_504(self, mock_getaddrinfo, _mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/slow.jpg"})
        self.assertEqual(response.status_code, status.HTTP_504_GATEWAY_TIMEOUT)

    @patch("api.views.proxy.requests.get", side_effect=requests.exceptions.ConnectionError)
    @patch("api.views.proxy.socket.getaddrinfo")
    def test_upstream_request_error_returns_502(self, mock_getaddrinfo, _mock_get):
        mock_getaddrinfo.side_effect = self._mock_public_dns
        response = self.client.get("/proxy/", {"url": "https://i.scdn.co/down.jpg"})
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)


class TestSMTPViewTests(APITestCase):
    def setUp(self):
        self.regular_user, _ = _make_account("regular")
        self.admin_user, _ = _make_account("admin", is_admin=True)

    def test_smtp_endpoint_restricted_to_admin(self):
        self.assertEqual(self.client.get("/test-smtp/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.regular_user)
        self.assertEqual(self.client.get("/test-smtp/").status_code, status.HTTP_403_FORBIDDEN)

    @patch.dict(os.environ, {"EMAIL_HOST": "smtp.example.com", "EMAIL_PORT": "587"})
    @patch("common.views.socket.create_connection")
    def test_smtp_endpoint_returns_ok_for_admin(self, mock_connect):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/test-smtp/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"smtp": "OK"})
        mock_connect.assert_called_once_with(("smtp.example.com", 587), timeout=10)


class RankingTests(APITestCase):
    def setUp(self):
        _, self.account_a = _make_account("alice")
        _, self.account_b = _make_account("bob")

        today = timezone.now().date()
        recent_date = (today - timedelta(days=2)).isoformat()
        old_date = (today - timedelta(days=500)).isoformat()

        self.recent_album, _ = _make_album("alb_recent", "Recent Hit", release_date=recent_date)
        self.old_album, _ = _make_album("alb_old", "Classic Album", release_date=old_date)
        self.unreviewed_album, _ = _make_album("alb_none", "No Reviews", release_date=recent_date)

        Review.objects.create(account=self.account_a, album=self.recent_album, score=Decimal("9.0"))
        Review.objects.create(account=self.account_b, album=self.recent_album, score=Decimal("8.0"))
        Review.objects.create(account=self.account_a, album=self.old_album, score=Decimal("9.5"))

    def test_album_and_account_rankings(self):
        new_resp = self.client.get("/ranking/album/")
        self.assertEqual(new_resp.status_code, status.HTTP_200_OK)
        self.assertEqual([item["album"]["id"] for item in new_resp.data], ["alb_recent"])

        year_resp = self.client.get("/ranking/album/year/")
        self.assertEqual(year_resp.status_code, status.HTTP_200_OK)
        self.assertEqual([item["album"]["id"] for item in year_resp.data], ["alb_recent"])

        all_resp = self.client.get("/ranking/album/all/")
        self.assertEqual(all_resp.status_code, status.HTTP_200_OK)
        self.assertEqual([item["album"]["id"] for item in all_resp.data], ["alb_recent", "alb_old"])

        acc_resp = self.client.get("/ranking/account/")
        self.assertEqual(acc_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(acc_resp.data[0]["album"], "alice")
        self.assertEqual(acc_resp.data[0]["reviews_count"], 2)


class ClickReportTests(APITestCase):
    def setUp(self):
        self.admin_user, _ = _make_account("admin", is_admin=True)

    def test_click_reports_allow_anonymous_post_and_restrict_get_to_admin(self):
        self.assertEqual(
            self.client.post("/report/search-click/", {"q": "Radiohead"}, format="json").status_code,
            status.HTTP_201_CREATED,
        )
        self.assertEqual(
            self.client.post(
                "/report/album-click/",
                {"album_id": "alb1", "album_name": "OK Computer"},
                format="json",
            ).status_code,
            status.HTTP_201_CREATED,
        )
        self.assertEqual(
            self.client.post(
                "/report/share-click/",
                {"album_id": "alb1", "album_name": "OK Computer", "review_score": 9.5, "type": "square"},
                format="json",
            ).status_code,
            status.HTTP_201_CREATED,
        )

        self.assertEqual(self.client.get("/report/search-click/ranking/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.admin_user)
        SearchClick.objects.create(q="radiohead")
        ranking_resp = self.client.get("/report/search-click/ranking/")
        self.assertEqual(ranking_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ranking_resp.data, [{"q": "radiohead", "count": 2}])
        self.assertEqual(AlbumClick.objects.count(), 1)
        self.assertEqual(ShareClick.objects.count(), 1)
