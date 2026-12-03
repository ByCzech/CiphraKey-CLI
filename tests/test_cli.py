import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ciphrakey import PhyData
from ciphrakey_cli import main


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


def test_no_reader_does_not_fall_back_to_usb(add_card, capsys):
    assert main(["info"]) == 1

    assert "No CiphraKey found through PC/SC" in capsys.readouterr().err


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
    (PROFILE.replace(b"\x0B\x01\x0F", b""), "would add a USB interface mask"),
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
