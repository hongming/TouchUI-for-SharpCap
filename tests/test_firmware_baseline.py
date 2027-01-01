"""Static baseline checks for the TouchUI Finder ESP32-P4 firmware (Phase 01).

Skipped when the firmware tree is not present (e.g. inside a shipped package).
No toolchain or hardware is required.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
MAIN = FW / "main"


@unittest.skipUnless((MAIN / "finder_config.h").is_file(), "firmware tree not present")
class FirmwareBaselineTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def test_product_identity_is_centralised(self):
        cfg = self.read("finder_config.h")
        self.assertIn('#define FINDER_PRODUCT_NAME      "TouchUI Finder"', cfg)
        self.assertIn('#define FINDER_FIRMWARE_VERSION  "0.2.0-finder.alpha.1"', cfg)
        self.assertIn('#define FINDER_FIRMWARE_ID       "touchui-p4-0.2"', cfg)
        self.assertIn("FINDER_FIRMWARE_ID", self.read("usb_link.c"))

    def test_kconfig_options_exist_and_are_used(self):
        kconfig = self.read("Kconfig.projbuild")
        self.assertIn("config TOUCHUI_FINDER_VERBOSE_LOGS", kconfig)
        self.assertIn("default n", kconfig)
        self.assertIn("config TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY", kconfig)
        cfg = self.read("finder_config.h")
        self.assertIn("CONFIG_TOUCHUI_FINDER_PREVIEW_JPEG_QUALITY", cfg)

    def test_log_tags_and_verbose_gate(self):
        log_h = self.read("app_log.h")
        for tag in ("finder", "finder.link", "finder.ui", "finder.pv"):
            self.assertIn('"%s"' % tag, log_h)
        self.assertIn("CONFIG_TOUCHUI_FINDER_VERBOSE_LOGS", log_h)
        self.assertIn("#define FINDER_LOGD", log_h)
        # High-rate touch/preview diagnostics must be gated, never plain ESP_LOGI.
        main_c = self.read("main.c")
        for line in main_c.splitlines():
            if "touch points" in line and "ESP_LOG" in line:
                self.fail("raw touch logging must use FINDER_LOGD: %s" % line.strip())
        for pattern in (r"ESP_LOGI\([^;]*(zoom|pinch|tap|preview frame)",):
            self.assertIsNone(re.search(pattern, main_c), pattern)

    def test_no_credential_or_secret_logging(self):
        # Log statements must not emit the device secret, HMAC tags, pairing
        # codes or full device IDs.
        for name in ("main.c", "usb_link.c"):
            text = self.read(name)
            for line in text.splitlines():
                if "ESP_LOG" in line or "FINDER_LOGD" in line:
                    lowered = line.lower()
                    if "s_device_id" in line and "%.8s" not in line:
                        self.fail("full device id logged: %s" % line.strip())
                    for word in ("secret", "hmac", "token", "pin", "pairing code"):
                        if re.search(r"\b%s\b" % word, lowered):
                            self.fail("sensitive term %r in log line: %s" % (word, line.strip()))

    def test_no_prohibited_device_commands_in_firmware(self):
        # V0.2/V0.3 invariant plus Phase 12B's explicit, limited authorization:
        # the ESP32 may call SharpCap's camera.list/camera.select only for an
        # explicit user-confirmed camera open; it still never sends mount
        # movement/tracking/connection, sync, focuser or capture commands.
        blob = (MAIN / "main.c").read_text(encoding="utf-8") + (MAIN / "usb_link.c").read_text(encoding="utf-8")
        for authorized in ("camera.list", "camera.select"):
            self.assertIn(authorized, blob)
        for forbidden in (
            "mount.goto",
            "mount.sync",
            "mount.tracking",
            "mount.jog",
            "mount.stop",
            "mount.connect",
            "mount.disconnect",
            "focuser.move",
            "focuser.stop",
            "focuser.connect",
            "focuser.disconnect",
            "camera.capture",
            "camera.recording",
        ):
            self.assertNotIn(forbidden, blob)


if __name__ == "__main__":
    unittest.main()
