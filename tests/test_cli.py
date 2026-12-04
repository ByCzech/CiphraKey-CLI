import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fido2.webauthn import Aaguid

from ciphrakey import CiphraKey, PhyData
from ciphrakey_cli import main
from ciphrakey_cli import fido


SERIAL = "C08A010BFDBDD3EC"
OTHER_SERIAL = "C08A010BFDBDD3ED"
PROFILE = bytes.fromhex("000410500407 040116 05010F 06020002 0B010F 0C020302")
SET_BRIGHTNESS = ["phy", "set-led", "--brightness", "48"]


class SimulatedCard:
    def __init__(self, serial, profile):
        self.identity = bytes.fromhex("01020802 " + serial + " 0000046A")
        self.profile = profile
        self.commands = []
        self.writes = []
        self.write_error = None
        self.write_result = None
        self.connect = Mock()
        self.disconnect = Mock()
        self.release = Mock()

    def getATR(self):
        return [0x3B, 0x00]

    def transmit(self, command):
        self.commands.append(bytes(command))
        header = bytes(command[:4])
        if header == bytes.fromhex("00A40404"):
            return list(self.identity), 0x90, 0x00
        if header == bytes.fromhex("801E0300"):
            return [0x00, 0x00, 0xFF], 0x90, 0x00
        if header == bytes.fromhex("801E0100"):
            return list(self.profile), 0x90, 0x00
        if header == bytes.fromhex("801C0100"):
            size = int.from_bytes(bytes(command[5:7]), "big")
            payload = bytes(command[7:7 + size])
            self.writes.append(payload)
            if self.write_error is not None:
                raise self.write_error
            self.profile = payload if self.write_result is None else self.write_result
            return [], 0x90, 0x00
        pytest.fail(f"Unexpected APDU: {bytes(command).hex()}")


@pytest.fixture()
def add_card(monkeypatch):
    class SmartcardException(Exception):
        pass

    class CardConnectionException(SmartcardException):
        pass

    class NoCardException(SmartcardException):
        pass

    available = []
    monkeypatch.setitem(sys.modules, "smartcard.Exceptions", SimpleNamespace(
        SmartcardException=SmartcardException, CardConnectionException=CardConnectionException,
        NoCardException=NoCardException,
    ))
    monkeypatch.setitem(sys.modules, "smartcard.scard", SimpleNamespace(SCARD_LEAVE_CARD=0))
    monkeypatch.setitem(sys.modules, "smartcard.System", SimpleNamespace(readers=lambda: available.copy()))

    def add(serial=SERIAL, profile=PROFILE):
        card = SimulatedCard(serial, profile)
        available.append(SimpleNamespace(createConnection=lambda: card))
        return card

    return add


def test_info_selects_by_serial_across_readers(add_card, capsys):
    other = add_card(OTHER_SERIAL)
    selected = add_card()

    assert main(["--serial", SERIAL, "info"]) == 0

    output = capsys.readouterr().out
    assert "Platform: RP2350" in output
    assert "Product: FIDO" in output
    assert f"Serial: {SERIAL}" in output
    assert "Firmware: 8.2 (build 1130)" in output
    assert "Secure Boot: disabled" in output
    assert len(other.commands) == 1
    other.release.assert_called_once()
    selected.release.assert_called_once()


def test_multiple_candidates_are_closed(add_card, capsys):
    first = add_card()
    second = add_card(OTHER_SERIAL)

    assert main(["info"]) == 1

    assert "Multiple CiphraKeys" in capsys.readouterr().err
    first.release.assert_called_once()
    second.release.assert_called_once()


@pytest.fixture
def usb_cards(monkeypatch):
    candidates = []
    monkeypatch.setattr(CiphraKey, "_usb_candidates", staticmethod(lambda: iter(candidates)))
    monkeypatch.setattr(CiphraKey, "_monitor_card", lambda self: None)
    return candidates


def test_phy_write_falls_back_to_direct_usb(add_card, usb_cards, capsys):
    card = SimulatedCard(SERIAL, PROFILE)
    usb_cards.append(card)

    assert main(["phy", "set", "--vidpid", "2E8A:10FE", "--yes"]) == 0

    assert card.writes == [PROFILE.replace(bytes.fromhex("10500407"), bytes.fromhex("2E8A10FE"))]
    assert "PHY profile verified" in capsys.readouterr().out
    card.release.assert_called_once()


def test_explicit_pcsc_slot_does_not_fall_back(add_card, usb_cards, capsys):
    card = SimulatedCard(SERIAL, PROFILE)
    usb_cards.append(card)

    assert main(["--slot", "0", "info"]) == 1

    assert "PC/SC reader slot 0 not found" in capsys.readouterr().err
    assert card.commands == []


def test_info_falls_back_to_hid_and_keeps_serial_selection(add_card, usb_cards, monkeypatch, capsys):
    monkeypatch.setattr(fido, "sys", SimpleNamespace(platform="linux"))
    other = SimpleNamespace(path="/dev/hidraw1", serial_number=OTHER_SERIAL)
    selected = SimpleNamespace(path="/dev/hidraw2", serial_number=SERIAL,
                               vid=0x2E8A, pid=0x10FE, product_name="ByCzech CiphraKey")
    device = Mock(device_version=(8, 2, 0))
    open_device = Mock(return_value=device)
    monkeypatch.setattr(fido, "list_descriptors", lambda: [other, selected])
    monkeypatch.setattr(fido, "open_device", open_device)
    info = SimpleNamespace(aaguid=Aaguid(fido.CIPHRAKEY_AAGUID), versions=["FIDO_2_1"])
    monkeypatch.setattr(fido, "Ctap2", lambda _: SimpleNamespace(info=info))

    assert main(["--serial", SERIAL, "info"]) == 0

    output = capsys.readouterr().out
    assert "Transport: FIDO HID" in output
    assert "USB VID:PID: 2E8A:10FE" in output
    assert "FIDO versions: FIDO_2_1" in output
    assert "Secure Boot" not in output
    open_device.assert_called_once_with("/dev/hidraw2")
    device.close.assert_called_once()


def test_ambiguous_usb_does_not_fall_back_to_hid(add_card, usb_cards, monkeypatch, capsys):
    usb_cards.extend([SimulatedCard(SERIAL, PROFILE), SimulatedCard(OTHER_SERIAL, PROFILE)])
    list_hid = Mock()
    monkeypatch.setattr(fido, "list_descriptors", list_hid)

    assert main(["info"]) == 1

    assert "Multiple CiphraKeys" in capsys.readouterr().err
    list_hid.assert_not_called()


def test_phy_never_falls_back_to_hid(add_card, usb_cards, monkeypatch, capsys):
    list_hid = Mock()
    monkeypatch.setattr(fido, "list_descriptors", list_hid)

    assert main(["phy", "show"]) == 1

    assert "No CiphraKey found through PC/SC" in capsys.readouterr().err
    list_hid.assert_not_called()


def test_phy_show_preserves_raw_profile(add_card, capsys):
    add_card()

    assert main(["phy", "show"]) == 0

    output = capsys.readouterr().out
    assert "LED driver: WS2812" in output
    assert "LED color order: GRB" in output
    assert "LED brightness: 15" in output
    assert f"PHY TLV: {PROFILE.hex(' ')}" in output


@pytest.mark.parametrize("options", [[], ["--yes"]])
def test_dry_run_does_not_write(add_card, capsys, options):
    card = add_card()

    assert main([*SET_BRIGHTNESS, "--dry-run", *options]) == 0

    assert "LED brightness: 15 -> 48" in capsys.readouterr().out
    assert card.writes == []


@pytest.mark.parametrize(("profile", "error"), [
    (PROFILE + b"\x80\x01\xFF", "tag 0x80 could be lost"),
    (PROFILE + b"\x09\x03foo", "normalize the USB product name"),
])
def test_unsafe_profile_is_never_written(add_card, capsys, profile, error):
    card = add_card(profile=profile)

    assert main([*SET_BRIGHTNESS, "--dry-run"]) == 1

    assert error in capsys.readouterr().err
    assert card.writes == []


def test_confirmed_write_changes_only_brightness(add_card, monkeypatch, capsys):
    card = add_card()
    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    assert main(["--slot", "0", *SET_BRIGHTNESS]) == 0

    expected = PROFILE.replace(b"\x05\x01\x0F", b"\x05\x01\x30")
    assert card.writes == [expected]
    assert card.profile == expected
    assert "PHY profile verified" in capsys.readouterr().out


def test_set_led_on_an_unconfigured_key_uses_default_usb_mask(add_card, capsys):
    profile = bytes.fromhex("0004FEFFFCFD 040116 06020000 0C0103")
    card = add_card(profile=profile)

    assert main([*SET_BRIGHTNESS, "--yes"]) == 0

    expected = bytes.fromhex("0004FEFFFCFD 040116 050130 06020000 0B011F 0C0103")
    assert card.writes == [expected]
    assert "USB interfaces: unset -> 0x1F" in capsys.readouterr().out


def test_phy_set_writes_selected_fields_in_firmware_order(add_card, capsys):
    profile = bytes.fromhex("000410500407 040116 06028002 0A0480000000 0B010F 0C0101")
    card = add_card(profile=profile)
    args = [
        "phy", "set", "--vidpid", "1209:2440", "--usb-product", "Test Key",
        "--usb-interfaces", "0x05", "--led-gpio", "23", "--brightness", "48",
        "--led-driver", "ws2812", "--led-order", "bgr", "--led-dimmable", "off",
        "--led-steady", "on", "--power-cycle-reset", "off", "--up-timeout", "20",
        "--secp256k1", "on", "--yes",
    ]

    assert main([*args, "--dry-run"]) == 0
    assert card.writes == []
    assert "USB VID:PID: 1050:0407 -> 1209:2440" in capsys.readouterr().out

    assert main(args) == 0

    expected = bytes.fromhex(
        "000412092440 040117 050130 0602800C 080114 "
        "090954657374204B657900 0A0480000008 0B0105 0C020305"
    )
    assert card.writes == [expected]
    assert "PHY profile verified" in capsys.readouterr().out


@pytest.mark.parametrize(("options", "error"), [
    (["--usb-interfaces", "0x04"], "Keep the CCID interface enabled"),
    (["--led-driver", "pimoroni", "--led-gpio", "0"], "between 1 and 28"),
])
def test_phy_set_rejects_unsupported_settings(add_card, capsys, options, error):
    card = add_card()

    assert main(["phy", "set", *options, "--yes"]) == 1

    assert error in capsys.readouterr().err
    assert card.writes == []


def test_phy_export_and_apply_round_trip(add_card, capsys, tmp_path):
    add_card()

    assert main(["--serial", SERIAL, "phy", "export"]) == 0

    export = capsys.readouterr().out
    assert bytes.fromhex(json.loads(export)["tlv"]) == PROFILE
    file = tmp_path / "phy.json"
    file.write_text(export, encoding="utf-8")
    card = add_card(OTHER_SERIAL, PROFILE.replace(b"\x05\x01\x0F", b"\x05\x01\x30"))

    assert main(["--serial", OTHER_SERIAL, "phy", "apply", str(file), "--yes"]) == 0

    assert card.writes == [PROFILE]


def test_phy_apply_does_not_remove_an_active_presence_timeout(add_card, capsys, tmp_path):
    profile = PROFILE.replace(b"\x0B\x01\x0F", b"\x08\x01\x0F\x0B\x01\x0F")
    card = add_card(profile=profile)
    file = tmp_path / "phy.json"
    file.write_text(json.dumps({
        "format": "ciphrakey-phy", "version": 1, "platform": "RP2350", "tlv": PROFILE.hex(),
    }), encoding="utf-8")

    assert main(["phy", "apply", str(file), "--yes"]) == 1

    assert "nonzero timeout" in capsys.readouterr().err
    assert card.writes == []


@pytest.mark.parametrize("flag", ["--yes", "-y"])
def test_yes_skips_terminal_confirmation(add_card, monkeypatch, capsys, flag):
    card = add_card()
    prompt = Mock(return_value="")
    monkeypatch.setattr("builtins.input", prompt)

    assert main([*SET_BRIGHTNESS, flag]) == 0

    prompt.assert_not_called()
    assert card.writes == [PROFILE.replace(b"\x05\x01\x0F", b"\x05\x01\x30")]
    output = capsys.readouterr().out
    assert "LED brightness: 15 -> 48" in output
    assert "Confirm the write on the device when prompted." in output
    assert "PHY profile verified." in output


def test_declined_write_leaves_profile_unchanged(add_card, monkeypatch, capsys):
    card = add_card()
    monkeypatch.setattr("builtins.input", lambda prompt: "")

    assert main(SET_BRIGHTNESS) == 1

    assert "PHY write cancelled" in capsys.readouterr().err
    assert card.writes == []


def test_profile_change_after_preview_stops_write(add_card, monkeypatch, capsys):
    card = add_card()

    def changed_after_preview(prompt):
        profile = PhyData.parse(card.profile)
        profile.led_brightness = 32
        card.profile = profile.serialize()
        return "y"

    monkeypatch.setattr("builtins.input", changed_after_preview)

    assert main(SET_BRIGHTNESS) == 1

    assert "changed after the preview" in capsys.readouterr().err
    assert card.writes == []


def test_uncertain_write_is_not_replayed(add_card, monkeypatch, capsys):
    card = add_card()
    card.write_error = OSError("connection lost")
    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    assert main(SET_BRIGHTNESS) == 1

    assert "Write outcome unknown" in capsys.readouterr().err
    assert len(card.writes) == 1


def test_write_with_unexpected_readback_fails(add_card, monkeypatch, capsys):
    card = add_card()
    card.write_result = PROFILE
    monkeypatch.setattr("builtins.input", lambda prompt: "y")

    assert main(SET_BRIGHTNESS) == 1

    assert "PHY readback differs after the write" in capsys.readouterr().err
    assert len(card.writes) == 1


def test_invalid_brightness_fails_before_pcsc_access(add_card):
    card = add_card()
    with pytest.raises(SystemExit) as result:
        main(["phy", "set-led", "--brightness", "256"])

    assert result.value.code == 2
    card.connect.assert_not_called()
