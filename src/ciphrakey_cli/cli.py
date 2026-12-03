# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Jaroslav Mikulík

import argparse
from contextlib import ExitStack, contextmanager
import re
import sys

from ciphrakey import (
    APDUResponse,
    CiphraKey,
    CiphraKeyError,
    CiphraKeyNotFoundError,
    CiphraKeyOutcomeUnknownError,
    PhyLedDriver,
    PhyLedOrder,
    PhyTag,
)


class CliError(Exception):
    pass


def serial_number(value):
    if not re.fullmatch(r"(?:0[xX])?[0-9A-Fa-f]{1,16}", value) or int(value, 16) == 0:
        raise argparse.ArgumentTypeError("expected a nonzero hexadecimal serial number")
    return int(value, 16)


def reader_slot(value):
    try:
        index = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a nonnegative reader slot") from None
    if index < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative reader slot")
    return index


def brightness(value):
    try:
        level = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("expected an integer from 0 to 255") from None
    if not 0 <= level <= 255:
        raise argparse.ArgumentTypeError("expected an integer from 0 to 255")
    return level


@contextmanager
def open_key(slot, serial):
    try:
        from smartcard.Exceptions import SmartcardException
        from smartcard.System import readers
    except ImportError as exc:
        raise CliError(f"Unable to load PC/SC support: {exc}") from exc

    with ExitStack() as sessions:
        selected = None
        try:
            slots = (slot,) if slot is not None else range(len(readers()))
            for index in slots:
                try:
                    candidate = CiphraKey(slot=index, serial_number=serial)
                except CiphraKeyNotFoundError:
                    if slot is not None:
                        raise
                    continue
                sessions.callback(candidate.close)
                if selected is not None:
                    raise CliError("Multiple CiphraKeys match. Select one with --serial or --slot.")
                selected = candidate
        except SmartcardException as exc:
            raise CliError(f"PC/SC error: {exc}") from exc
        if selected is None:
            target = f" with serial number {serial:016X}" if serial is not None else ""
            raise CliError(f"No CiphraKey{target} found through PC/SC.")
        yield selected


def show_info(key, args):
    secure = key.secure_info()
    firmware = ".".join(str(part) for part in key.version)
    build = key.build_number
    print(f"Platform: {key.platform.name}")
    print(f"Product: {key.product.name}")
    print(f"Serial: {key.serial_number:016X}" if key.serial_number else "Serial: unavailable")
    print(f"Firmware: {firmware}" + (f" (build {build})" if build is not None else ""))
    print(f"Secure Boot: {'enabled' if secure['enabled'] else 'disabled'}")
    print(f"Secure Boot lock: {'locked' if secure['locked'] else 'unlocked'}")
    print(f"Boot key: {secure['boot_key']}")


def enum_label(enum, value):
    if value is None:
        return None
    try:
        return enum(value).name
    except ValueError:
        return f"0x{value:02X}"


def show_phy(key, args):
    profile = key.get_phy()
    vidpid = None if profile.vidpid is None else f"{profile.vid:04X}:{profile.pid:04X}"
    fields = (
        ("USB VID:PID", vidpid),
        ("USB product", profile.usb_product),
        ("USB interfaces", None if profile.enabled_usb_itf is None else f"0x{profile.enabled_usb_itf:02X}"),
        ("LED GPIO", profile.led_gpio),
        ("LED driver", enum_label(PhyLedDriver, profile.led_driver)),
        ("LED color order", enum_label(PhyLedOrder, profile.led_order)),
        ("LED brightness", profile.led_brightness),
        ("User Presence timeout (seconds)", profile.up_btn),
        ("Options", f"0x{profile.opts:04X}"),
        ("Enabled curves", None if profile.enabled_curves is None else f"0x{profile.enabled_curves:08X}"),
    )
    for label, value in fields:
        print(f"{label}: {'unset' if value is None else value}")
    print(f"PHY TLV: {profile.serialize().hex(' ')}")


def check_writable_profile(data):
    # The supported firmware rebuilds the PHY profile when applying a write.
    # It drops unknown fields and fills in a missing USB interface mask.
    tags = set()
    offset = 0
    known_tags = {tag.value for tag in PhyTag}
    while offset < len(data):
        tag, length = data[offset:offset + 2]
        if tag not in known_tags:
            raise CliError(f"PHY tag 0x{tag:02X} could be lost during a write.")
        if tag == PhyTag.USB_PRODUCT:
            value = data[offset + 2:offset + 2 + length]
            if not value.endswith(b"\x00") or b"\x00" in value[:-1]:
                raise CliError("The firmware could normalize the USB product name during the write.")
        tags.add(tag)
        offset += 2 + length
    if PhyTag.ENABLED_USB_ITF not in tags:
        raise CliError("The firmware would add a USB interface mask during the brightness write.")
    if PhyTag.OPTS not in tags:
        raise CliError("The firmware would add an options field during the brightness write.")


def set_led(key, args):
    profile = key.get_phy()
    original = profile.serialize()
    old_level = profile.led_brightness
    if old_level == args.brightness:
        print(f"LED brightness is already {old_level}.")
        return

    check_writable_profile(original)
    profile.led_brightness = args.brightness
    expected = profile.serialize()
    old_label = "unset" if old_level is None else str(old_level)
    serial = f"{key.serial_number:016X}" if key.serial_number else "unavailable"
    print(f"Serial: {serial}")
    print(f"LED brightness: {old_label} -> {args.brightness}")
    if args.dry_run:
        return

    if not args.yes:
        try:
            answer = input("Apply this change? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            raise CliError("PHY write cancelled.")
    if key.get_phy().serialize() != original:
        raise CliError("The PHY profile changed after the preview. Read it again before writing.")

    print("Confirm the write on the device when prompted.", flush=True)
    try:
        key.set_phy(profile)
    except (CiphraKeyOutcomeUnknownError, KeyboardInterrupt) as exc:
        raise CliError(
            f"Write outcome unknown. Run phy show on the same key before repeating the write. {exc}"
        ) from exc
    try:
        actual = key.get_phy().serialize()
    except (APDUResponse, CiphraKeyError, ValueError, OSError, KeyboardInterrupt) as exc:
        raise CliError(f"The write returned, but PHY readback failed. Verify the device state. {exc}") from exc
    if actual != expected:
        raise CliError(
            "PHY readback differs after the write.\n"
            f"Expected: {expected.hex(' ')}\n"
            f"Read:     {actual.hex(' ')}"
        )
    print("PHY profile verified.")


def build_parser():
    parser = argparse.ArgumentParser(description="Manage CiphraKey devices through PC/SC.")
    parser.add_argument("--serial", type=serial_number, metavar="HEX", help="select a key by serial number")
    parser.add_argument("--slot", type=reader_slot, metavar="INDEX", help="use a specific PC/SC reader slot")
    commands = parser.add_subparsers(dest="command", required=True)
    info = commands.add_parser("info", help="show device identity and Secure Boot status")
    info.set_defaults(handler=show_info)

    phy = commands.add_parser("phy", help="read or change the device PHY profile")
    phy_commands = phy.add_subparsers(dest="phy_command", required=True)
    show = phy_commands.add_parser("show", help="show the current PHY profile")
    show.set_defaults(handler=show_phy)
    led = phy_commands.add_parser("set-led", help="change the LED brightness")
    led.add_argument("--brightness", type=brightness, metavar="0-255", required=True)
    led.add_argument("--dry-run", action="store_true", help="preview the change without writing")
    led.add_argument("-y", "--yes", action="store_true", help="skip the terminal confirmation prompt")
    led.set_defaults(handler=set_led)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        with open_key(args.slot, args.serial) as key:
            args.handler(key, args)
    except (CliError, APDUResponse, CiphraKeyError, OSError, ValueError) as exc:
        print(f"ciphrakey: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ciphrakey: Interrupted.", file=sys.stderr)
        return 130
    return 0
