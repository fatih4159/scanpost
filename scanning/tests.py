from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from .services import sane


class ResolveDeviceTests(SimpleTestCase):
    devices = [
        sane.ScannerDevice("brother:bus1;dev0", "Brother DCP 7030"),
        sane.ScannerDevice("brother2:bus1;dev1", "Brother DCP 7020"),
    ]

    @mock.patch.object(sane, "list_devices")
    def test_configured_device_is_kept(self, list_devices):
        list_devices.return_value = self.devices
        self.assertEqual(sane.resolve_device("brother2:bus1;dev1"), ("brother2:bus1;dev1", ""))

    @mock.patch.object(sane, "list_devices")
    def test_unknown_device_falls_back_to_first_detected(self, list_devices):
        list_devices.return_value = self.devices
        device, notice = sane.resolve_device("dcp7020")
        self.assertEqual(device, "brother:bus1;dev0")
        self.assertIn("dcp7020", notice)
        self.assertIn("brother:bus1;dev0", notice)

    @mock.patch.object(sane, "list_devices")
    def test_empty_preference_uses_first_detected(self, list_devices):
        list_devices.return_value = self.devices
        self.assertEqual(sane.resolve_device(""), ("brother:bus1;dev0", ""))

    @mock.patch.object(sane, "list_devices")
    def test_no_devices_raises(self, list_devices):
        list_devices.return_value = []
        with self.assertRaisesMessage(sane.SaneError, "Kein Scanner gefunden"):
            sane.resolve_device("dcp7020")


class FriendlyErrorTests(SimpleTestCase):
    def test_unknown_device_name_is_not_reported_as_bad_parameter(self):
        message = sane.friendly_error("scanimage: open of device dcp7020 failed: Invalid argument\n")
        self.assertIn("nicht öffnen", message)
        self.assertNotIn("Parameter", message)
        self.assertIn("open of device dcp7020", message)

    def test_rejected_parameter_contains_scanimage_detail(self):
        message = sane.friendly_error("scanimage: setting of option --mode failed (Invalid argument)\n")
        self.assertIn("Parameter", message)
        self.assertIn("setting of option --mode", message)

    def test_permission_denied_gets_usb_hint(self):
        message = sane.friendly_error(
            "scanimage: open of device brother:bus1;dev0 failed: Permission denied\n"
        )
        self.assertIn("privileged: true", message)

    def test_scan_start_invalid_argument_is_not_reported_as_bad_parameter(self):
        message = sane.friendly_error("scanimage: sane_start: Invalid argument\n")
        self.assertIn("starten", message)
        self.assertNotIn("Parameter", message)
        self.assertIn("sane_start: Invalid argument", message)

    def test_symbol_lookup_error_asks_for_image_rebuild(self):
        message = sane.friendly_error(
            "scanimage: /usr/bin/scanimage: symbol lookup error: "
            "/usr/local/lib/libbrscandec.so.1: undefined symbol: ZEXT816\n"
        )
        self.assertIn("neu gebaut", message)
        self.assertIn("ZEXT816", message)


class DockerModelEntryTests(SimpleTestCase):
    def test_build_defines_missing_ghidra_helpers(self):
        dockerfile = (Path(settings.BASE_DIR) / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("docker/brother_helpers.c", dockerfile)
        helpers = Path(settings.BASE_DIR) / "docker" / "brother_helpers.c"
        content = helpers.read_text(encoding="utf-8")
        for symbol in ("ZEXT816", "ZEXT416", "SUB168", "CONCAT88", "movlpd"):
            self.assertIn(symbol, content)

    def test_dcp7030_entry_keeps_usb_endpoints(self):
        dockerfile = (Path(settings.BASE_DIR) / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn('0x01ea,2,2,"DCP-7030",131,4', dockerfile)
