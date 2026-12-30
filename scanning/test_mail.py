from django.test import TestCase
from django.utils import timezone

from .forms import MailAccountForm
from .models import MailAccount


class MailAccountFormTests(TestCase):
    def submit(self, **values):
        data = dict(address="test@example.com", mode="app_password",
                    smtp_host="smtp.gmail.com", smtp_port="587")
        data.update(values)
        form = MailAccountForm(data, instance=MailAccount.load() or MailAccount())
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        return MailAccount.load()

    def test_password_round_trip_and_edit(self):
        account = self.submit(app_password="abcd efgh ijkl mnop")
        self.assertTrue(account.is_ready)
        self.assertEqual(account.app_password, "abcdefghijklmnop")
        self.assertNotIn(account.app_password, MailAccountForm(instance=account).as_p())
        MailAccount.objects.update(verified_at=timezone.now())
        self.assertTrue(self.submit(app_password="", display_name="Scanpost").is_verified)
        changed = self.submit(app_password="ponmlkjihgfedcba")
        self.assertEqual(changed.app_password, "ponmlkjihgfedcba")
        self.assertFalse(changed.is_verified)

    def test_oauth_round_trip(self):
        account = self.submit(mode="oauth2", oauth_client_id="client",
                              oauth_client_secret="secret", oauth_refresh_token="token")
        self.assertTrue(account.is_ready)
        self.assertEqual(account.oauth_client_secret, "secret")
        self.assertEqual(account.oauth_refresh_token, "token")
