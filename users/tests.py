from unittest.mock import patch

from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from api.models import Account
from users.models import CustomUser


class AccountRegistrationTests(APITestCase):
    def test_register_account_creates_user_with_hashed_password(self):
        payload = {
            "user": {
                "username": "alice",
                "email": "alice@example.com",
                "name": "Alice",
                "password": "StrongPassword123!",
            },
            "bio": "Music lover",
        }
        response = self.client.post("/accounts/", payload, format="json")

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertNotIn("password", response.data["user"])

        user = CustomUser.objects.get(username="alice")
        self.assertTrue(user.check_password("StrongPassword123!"))
        self.assertNotEqual(user.password, "StrongPassword123!")
        self.assertTrue(Account.objects.filter(user=user, bio="Music lover").exists())

    def test_register_account_rejects_duplicate_username_and_email(self):
        user = CustomUser.objects.create_user(
            username="existing",
            email="existing@example.com",
            name="Existing",
            password="Password123!",
        )
        Account.objects.create(user=user)

        dup_username = {
            "user": {
                "username": "existing",
                "email": "new@example.com",
                "name": "New",
                "password": "Password123!",
            }
        }
        response = self.client.post("/accounts/", dup_username, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        dup_email = {
            "user": {
                "username": "newuser",
                "email": "existing@example.com",
                "name": "New",
                "password": "Password123!",
            }
        }
        response = self.client.post("/accounts/", dup_email, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TokenAuthTests(APITestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            username="bob",
            email="bob@example.com",
            name="Bob",
            password="ValidPassword123!",
        )

    def test_token_auth_returns_token_for_valid_credentials(self):
        response = self.client.post(
            "/users/token-auth/",
            {"username": "bob", "password": "ValidPassword123!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("token", response.data)
        self.assertTrue(Token.objects.filter(user=self.user, key=response.data["token"]).exists())

    def test_token_auth_rejects_invalid_credentials(self):
        response = self.client.post(
            "/users/token-auth/",
            {"username": "bob", "password": "WrongPassword!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("token", response.data)


class AuthPermissionTests(APITestCase):
    def setUp(self):
        self.regular_user = CustomUser.objects.create_user(
            username="regular",
            email="regular@example.com",
            name="Regular",
            password="Password123!",
        )
        self.regular_account = Account.objects.create(user=self.regular_user)

        self.no_account_user = CustomUser.objects.create_user(
            username="noaccount",
            email="noaccount@example.com",
            name="No Account",
            password="Password123!",
        )

        self.admin_user = CustomUser.objects.create_superuser(
            username="admin",
            email="admin@example.com",
            name="Admin",
            password="AdminPassword123!",
        )

    def test_accounts_list_requires_admin(self):
        self.assertEqual(self.client.get("/accounts/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.regular_user)
        self.assertEqual(self.client.get("/accounts/").status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin_user)
        self.assertEqual(self.client.get("/accounts/").status_code, status.HTTP_200_OK)

    def test_my_account_requires_authenticated_user_with_account(self):
        self.assertEqual(self.client.get("/my/account/").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.no_account_user)
        self.assertEqual(self.client.get("/my/account/").status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.regular_user)
        response = self.client.get("/my/account/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["user"]["username"], "regular")

    def test_auth_user_endpoint_respects_default_admin_permission(self):
        self.assertEqual(self.client.get("/users/auth-user").status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.regular_user)
        self.assertEqual(self.client.get("/users/auth-user").status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/users/auth-user")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["username"], "admin")


class PasswordResetTests(APITestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            username="carol",
            email="carol@example.com",
            name="Carol",
            password="OldPassword123!",
        )

    def test_password_reset_request_validates_email(self):
        response = self.client.post("/users/password-reset-request", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.post(
            "/users/password-reset-request",
            {"email": "missing@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("users.views.password.resend.Emails.send")
    def test_password_reset_request_sends_email_via_resend(self, mock_send):
        response = self.client.post(
            "/users/password-reset-request",
            {"email": "carol@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        mock_send.assert_called_once()
        sent_payload = mock_send.call_args[0][0]
        self.assertEqual(sent_payload["to"], ["carol@example.com"])

    @patch("users.views.password.resend.Emails.send", side_effect=RuntimeError("Resend down"))
    def test_password_reset_request_returns_500_on_provider_error(self, mock_send):
        response = self.client.post(
            "/users/password-reset-request",
            {"email": "carol@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        mock_send.assert_called_once()

    def test_password_reset_confirm_updates_password_and_invalidates_token(self):
        auth_token = Token.objects.create(user=self.user)
        u_id_b64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        reset_token = default_token_generator.make_token(self.user)

        response = self.client.post(
            f"/users/password-reset/{u_id_b64}/{reset_token}/",
            {"new_password": "NewPassword456!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewPassword456!"))
        self.assertFalse(Token.objects.filter(key=auth_token.key).exists())

    def test_password_reset_confirm_rejects_invalid_token(self):
        u_id_b64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        response = self.client.post(
            f"/users/password-reset/{u_id_b64}/invalid-token/",
            {"new_password": "NewPassword456!"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
