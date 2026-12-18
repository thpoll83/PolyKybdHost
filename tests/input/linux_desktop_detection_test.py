"""input/unicode_input._linux_de_os: which OsType each $XDG_CURRENT_DESKTOP gives, and
device/PolyKybd.set_os: the protocol-45 desktops fall back to plain Linux on older
firmware, which NACKs an OS value of 8 or more."""
import unittest
import unittest.mock as mock

from polyhost.device.command_ids import OsType
from polyhost.handler.common import normalize_os, os_match_keys
from polyhost.input import unicode_input


def _detect(value):
    env = {"XDG_CURRENT_DESKTOP": value}
    with mock.patch.dict("os.environ", env, clear=True):
        return unicode_input._linux_de_os()


class DetectionTest(unittest.TestCase):
    def test_each_desktop(self):
        cases = {
            "XFCE": OsType.LINUX_XFCE,
            "X-Cinnamon": OsType.LINUX_CINNAMON,
            "COSMIC": OsType.LINUX_COSMIC,
            "MATE": OsType.LINUX_MATE,
            "ubuntu:GNOME": OsType.LINUX_GNOME,
            "KDE": OsType.LINUX_KDE,
            "LXQt": OsType.LINUX,
            "Hyprland": OsType.LINUX,
            "": OsType.LINUX,
        }
        for value, want in cases.items():
            self.assertIs(_detect(value), want, value)

    def test_mate_matches_the_whole_entry_only(self):
        # A desktop name that merely contains "mate" is not MATE.
        self.assertIs(_detect("Ultimate"), OsType.LINUX)


class OverlayKeysTest(unittest.TestCase):
    def test_desktop_keys_fall_back_to_linux(self):
        for os_type, key in ((OsType.LINUX_XFCE, "linux_xfce"),
                             (OsType.LINUX_CINNAMON, "linux_cinnamon"),
                             (OsType.LINUX_COSMIC, "linux_cosmic"),
                             (OsType.LINUX_MATE, "linux_mate")):
            self.assertEqual(os_match_keys(os_type), [key, "linux"])
            self.assertEqual(normalize_os(key.split("_", 1)[1]), key)
            self.assertEqual(normalize_os(os_type.value), key)


class SetOsGateTest(unittest.TestCase):
    def test_older_firmware_gets_plain_linux(self):
        from polyhost.device.poly_kybd import PolyKybd
        for protocol, want in ((44, OsType.LINUX.value), (45, OsType.LINUX_XFCE.value)):
            kb = PolyKybd.__new__(PolyKybd)
            kb.log = mock.Mock()
            kb.supports = lambda feature, p=protocol: {"os": True,
                                                        "linux_desktops_45": p >= 45}[feature]
            kb.hid = mock.Mock()
            kb.hid.send_and_read_validate.return_value = (True, b"P\x1d.")
            kb.set_os(OsType.LINUX_XFCE)
            sent = kb.hid.send_and_read_validate.call_args[0][0]
            self.assertEqual(sent[2], want, protocol)

    def test_the_mock_keyboard_falls_back_the_same_way(self):
        from polyhost.device.device_settings import DeviceSettings
        from polyhost.device.poly_kybd_mock import PolyKybdMock
        for protocol, want in ((44, OsType.LINUX.value), (45, OsType.LINUX_XFCE.value)):
            kb = PolyKybdMock(DeviceSettings(), protocol=protocol)
            self.assertEqual(kb.set_os(OsType.LINUX_XFCE), (True, ""))
            self.assertEqual(kb.get_os(), (True, want), protocol)

    def test_gnome_and_kde_are_unchanged_on_older_firmware(self):
        from polyhost.device.poly_kybd import PolyKybd
        kb = PolyKybd.__new__(PolyKybd)
        kb.log = mock.Mock()
        kb.supports = lambda feature: {"os": True, "linux_desktops_45": False}[feature]
        kb.hid = mock.Mock()
        kb.hid.send_and_read_validate.return_value = (True, b"P\x1d.")
        kb.set_os(OsType.LINUX_KDE)
        self.assertEqual(kb.hid.send_and_read_validate.call_args[0][0][2], OsType.LINUX_KDE.value)
