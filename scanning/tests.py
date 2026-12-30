from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.test import SimpleTestCase
from .services import sane


class DirectScanTests(SimpleTestCase):
    @mock.patch.object(sane.dcp7030, "brother_scanners", return_value={"dcp7030:002:005": "/dev/bus/usb/002/005"})
    @mock.patch.object(sane.dcp7030.subprocess, "run")
    def test_existing_brother_uses_printly(self, run, usb):
        name, _ = sane.resolve_device("brother:bus2;dev1")
        run.assert_not_called()
        run.return_value.stdout = (b"@" + (2480).to_bytes(2, "little") + b"A" * 2480) * 3508
        with TemporaryDirectory() as folder:
            result = sane.scan(sane.ScanRequest(name), Path(folder))
            self.assertTrue(result.pages[0].read_bytes().startswith(b"P5\n2480 3508\n255\n"))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], ["/usr/local/bin/dcp7030", "/dev/bus/usb/002/005"])

    @mock.patch.object(sane.dcp7030, "brother_scanners")
    def test_selection(self, usb):
        usb.return_value = {}
        with self.assertRaises(sane.SaneError):
            sane.resolve_device()
        usb.return_value = {"dcp7030:002:005": "", "dcp7030:002:006": ""}
        with self.assertRaises(sane.SaneError):
            sane.resolve_device("brother:bus2;dev1")
        self.assertEqual(sane.resolve_device("dcp7030:002:006")[0], "dcp7030:002:006")

    def test_direct_color_rejected(self):
        with TemporaryDirectory() as folder, self.assertRaises(sane.SaneError):
            sane.scan(sane.ScanRequest("dcp7030:002:005", mode="Color"), Path(folder))
