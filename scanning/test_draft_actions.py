from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase
from django.template.loader import render_to_string

from .models import MailAccount, ScanJob, ScanRule
from .services import jobs
from .views import _approval_rules


class DraftActionTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        options = self.settings(DATA_DIR=Path(folder.name))
        options.enable()
        self.addCleanup(options.disable)
        MailAccount.objects.create(address="from@example.org", app_password="dummy")
        self.rule = ScanRule.objects.create(name="Büro", recipients="office@example.org")
        self.token = _approval_rules()[0].token
        self.ids = [ScanJob.objects.create(rule_name="Schnellscan", status=ScanJob.STATUS_REVIEW).pk
                    for _ in range(2)]

    def test_edit_without_sending_and_atomic_validation(self):
        jobs.process_drafts(self.ids, recipients="a@example.org, b@example.org")
        self.assertEqual(ScanJob.objects.filter(status=ScanJob.STATUS_REVIEW,
                         recipients="a@example.org\nb@example.org").count(), 2)
        with self.assertRaises(RuntimeError):
            jobs.process_drafts(self.ids, recipients="invalid")
        with self.assertRaises(RuntimeError):
            jobs.process_drafts(self.ids + [9999], recipients="other@example.org")
        self.assertEqual(ScanJob.objects.filter(recipients="a@example.org\nb@example.org").count(), 2)

    def test_stale_rule(self):
        for changes in ({"recipients": "new@example.org"}, {"enabled": False}):
            ScanRule.objects.update(**changes)
            with self.assertRaises(RuntimeError):
                jobs.process_drafts(self.ids, rule_token=self.token)
        self.assertEqual(ScanJob.objects.filter(status=ScanJob.STATUS_REVIEW).count(), 2)

    @patch.object(jobs, "_stored_documents", return_value=[Path("scan.pdf")])
    @patch.object(jobs.mailer, "send_message")
    def test_separate_delivery(self, send, stored):
        with patch.object(jobs, "_spawn", side_effect=lambda fn, ids: fn(ids)):
            with self.captureOnCommitCallbacks(execute=True):
                jobs.process_drafts(self.ids, rule_token=self.token)
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            self.assertEqual(call.args[1], ["office@example.org"])
        self.assertEqual(ScanJob.objects.filter(status=ScanJob.STATUS_SENT).count(), 2)
        with self.assertRaises(RuntimeError):
            jobs.process_drafts(self.ids, rule_token=self.token)

    def test_rule_first(self):
        draft = ScanJob.objects.first()
        context = dict(job=draft, job_list=[draft], is_review=True, approval_rules=_approval_rules())
        html = render_to_string("scanning/job_detail.html", context)
        self.assertLess(html.index("office@example.org"), html.index("approve-recipients"))
        self.assertIn("data-draft", render_to_string("scanning/jobs.html", context))
