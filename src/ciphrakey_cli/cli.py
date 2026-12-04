# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Jaroslav Mikulík

import argparse
from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import re
import sys

from ciphrakey import (
    APDUResponse,
    CiphraKey,
    CiphraKeyAmbiguousDeviceError,
    CiphraKeyError,
    CiphraKeyInvalidStateError,
    CiphraKeyNotFoundError,
    CiphraKeyOutcomeUnknownError,
    KnownVendor,
    PhyCurve,
    PhyData,
    PhyLedDriver,
    PhyLedOrder,
    PhyTag,
    PhyUsbItf,
    Platform,
)
from .fido import FidoUnavailable, read_fido_info

PHY_TAG_ORDER = (
    PhyTag.VIDPID, PhyTag.LED_GPIO, PhyTag.LED_BTNESS, PhyTag.OPTS,
    PhyTag.UP_BTN, PhyTag.USB_PRODUCT, PhyTag.ENABLED_CURVES,
    PhyTag.ENABLED_USB_ITF, PhyTag.LED_DRIVER,
)
USB_INTERFACES = sum(PhyUsbItf)
LED_DRIVERS = {driver.name.lower(): driver for driver in PhyLedDriver if driver != PhyLedDriver.NONE}
LED_ORDERS = {order.name.lower(): order for order in PhyLedOrder}
VENDORS = KnownVendor.get_all()


class CliError(Exception):
    pass


class RescueUnavailable(CliError):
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


def usb_id(value):
    if not re.fullmatch(r"[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}", value) or value.startswith("0000:"):
        raise argparse.ArgumentTypeError("expected VID:PID in hex with a nonzero VID")
    return bytes.fromhex(value.replace(":", ""))


def bit_mask(value):
    try:
        mask = int(value, 16 if value.lower().startswith("0x") else 10)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a decimal or 0x-prefixed mask") from None
    if not 0 <= mask <= 0xFFFFFFFF:
        raise argparse.ArgumentTypeError("expected a 32-bit unsigned mask")
    return mask


def presence_timeout(value):
    seconds = brightness(value)
    if seconds == 0:
        raise argparse.ArgumentTypeError("expected a timeout from 1 to 255 seconds")
    return seconds


@contextmanager
def open_pcsc_key(slot, serial):
    try:
        from smartcard.Exceptions import SmartcardException
        from smartcard.System import readers
    except ImportError as exc:
        raise RescueUnavailable(f"Unable to load PC/SC support: {exc}") from exc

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
        except CiphraKeyAmbiguousDeviceError:
            raise
        except (SmartcardException, CiphraKeyInvalidStateError) as exc:
            error = CliError if selected is not None else RescueUnavailable
            raise error(f"PC/SC error: {exc}") from exc
        if selected is None:
            target = f" with serial number {serial:016X}" if serial is not None else ""
            raise RescueUnavailable(f"No CiphraKey{target} found through PC/SC.")
        yield selected


@contextmanager
def open_key(slot, serial, transport):
    with ExitStack() as sessions:
        pcsc_error = None
        if transport != "usb":
            try:
                key = sessions.enter_context(open_pcsc_key(slot, serial))
            except RescueUnavailable as exc:
                if transport == "pcsc" or slot is not None:
                    raise
                pcsc_error = exc
            else:
                yield key
                return

        try:
            key = CiphraKey(force_rescue=True, serial_number=serial)
        except CiphraKeyAmbiguousDeviceError:
            raise
        except (CiphraKeyNotFoundError, CiphraKeyInvalidStateError, OSError) as exc:
            prefix = f"{pcsc_error} " if pcsc_error else ""
            raise RescueUnavailable(f"{prefix}USB Rescue: {exc}") from exc
        with closing(key):
            yield key


def show_fido_info(serial):
    for label, value in read_fido_info(serial):
        print(f"{label}: {value}")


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


def phy_fields(profile):
    vidpid = None if profile.vidpid is None else f"{profile.vid:04X}:{profile.pid:04X}"
    return (
        ("USB VID:PID", vidpid),
        ("USB product", profile.usb_product),
        ("USB interfaces", None if profile.enabled_usb_itf is None else f"0x{profile.enabled_usb_itf:02X}"),
        ("LED GPIO", profile.led_gpio),
        ("LED driver", enum_label(PhyLedDriver, profile.led_driver)),
        ("LED color order", enum_label(PhyLedOrder, profile.led_order)),
        ("LED brightness", profile.led_brightness),
        ("LED dimmable", "on" if profile.is_led_dimmable else "off"),
        ("LED steady", "on" if profile.is_led_steady else "off"),
        ("Power-cycle reset", "off" if profile.is_power_reset_disabled else "on"),
        ("User Presence timeout (seconds)", profile.up_btn),
        ("Options", f"0x{profile.opts:04X}"),
        ("Enabled curves", None if profile.enabled_curves is None else f"0x{profile.enabled_curves:08X}"),
    )


def show_phy(key, args):
    profile = key.get_phy()
    for label, value in phy_fields(profile):
        print(f"{label}: {'unset' if value is None else value}")
    print(f"PHY TLV: {profile.serialize().hex(' ')}")


def export_phy(key, args):
    print(json.dumps({
        "format": "ciphrakey-phy",
        "version": 1,
        "platform": key.platform.name,
        "tlv": key.get_phy().serialize().hex(" "),
    }, indent=2))


def apply_phy(key, args):
    data = json.loads(args.file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != "ciphrakey-phy" or data.get("version") != 1:
        raise CliError("Expected a CiphraKey PHY profile exported in version 1 format.")
    if data.get("platform") != key.platform.name:
        raise CliError(f"The profile must target platform {key.platform.name}.")
    if not isinstance(data.get("tlv"), str):
        raise CliError("The exported profile must contain PHY TLV bytes in hex.")
    profile = PhyData.parse(bytes.fromhex(data["tlv"]))
    write_phy(key, args, key.get_phy(), profile)


def writable_profile(data):
    # Match the order and defaults of the firmware's PHY serializer.
    records = {}
    offset = 0
    while offset < len(data):
        tag, length = data[offset:offset + 2]
        if tag not in PHY_TAG_ORDER:
            raise CliError(f"PHY tag 0x{tag:02X} could be lost during a write.")
        if tag == PhyTag.USB_PRODUCT:
            value = data[offset + 2:offset + 2 + length]
            if not value.endswith(b"\x00") or b"\x00" in value[:-1]:
                raise CliError("The firmware could normalize the USB product name during the write.")
        records[tag] = data[offset + 2:offset + 2 + length]
        offset += 2 + length
    records.setdefault(PhyTag.OPTS, b"\x00\x00")
    records.setdefault(PhyTag.ENABLED_USB_ITF, bytes([USB_INTERFACES]))
    return b"".join(bytes([tag, len(records[tag])]) + records[tag] for tag in PHY_TAG_ORDER if tag in records)


def validate_phy_changes(key, current, updated):
    if current.vidpid != updated.vidpid and updated.vid == 0:
        raise CliError("The USB vendor ID must be nonzero.")
    if current.enabled_usb_itf != updated.enabled_usb_itf:
        if updated.enabled_usb_itf & ~USB_INTERFACES:
            raise CliError("USB interface mask contains unsupported bits.")
        if not updated.enabled_usb_itf & PhyUsbItf.CCID:
            raise CliError("Keep the CCID interface enabled to retain access through PC/SC.")
    if current.up_btn and not updated.up_btn:
        raise CliError("Use a nonzero timeout to retain User Presence.")
    if current.led_driver != updated.led_driver:
        if updated.led_driver is not None and updated.led_driver not in LED_DRIVERS.values():
            raise CliError("Unknown or unsupported LED driver.")
        if updated.led_driver == PhyLedDriver.CYW43:
            raise CliError("CYW43 requires a board-specific firmware build.")
        if updated.led_driver == PhyLedDriver.NEOPIXEL and key.platform in (Platform.RP2040, Platform.RP2350):
            raise CliError("Use the WS2812 driver for an addressable LED on RP2040 or RP2350.")
    if (current.led_gpio, current.led_driver) != (updated.led_gpio, updated.led_driver):
        if updated.led_gpio is not None and key.platform in (Platform.RP2040, Platform.RP2350):
            low, high = (1, 28) if updated.led_driver == PhyLedDriver.PIMORONI else (0, 29)
            if not low <= updated.led_gpio <= high:
                raise CliError(f"LED GPIO must be between {low} and {high} for this driver on Pico boards.")
    if current.led_order != updated.led_order and updated.led_order is not None:
        if updated.led_driver not in (PhyLedDriver.WS2812, PhyLedDriver.NEOPIXEL):
            raise CliError("LED color order requires a WS2812 or NeoPixel driver.")


def set_led(key, args):
    current = key.get_phy()
    if current.led_brightness == args.brightness:
        print(f"LED brightness is already {current.led_brightness}.")
        return
    profile = current.copy()
    profile.led_brightness = args.brightness
    write_phy(key, args, current, profile)


def set_phy_settings(key, args):
    current = key.get_phy()
    profile = current.copy()
    for field in ("vidpid", "usb_product", "enabled_usb_itf", "led_gpio", "led_brightness",
                  "up_btn", "enabled_curves"):
        value = getattr(args, field)
        if value is not None:
            setattr(profile, field, value)
    if args.vendor is not None:
        profile.set_vidpid_from_vendor(VENDORS[args.vendor])
    if args.led_driver is not None:
        profile.led_driver = LED_DRIVERS[args.led_driver]
    if args.led_order is not None:
        profile.led_order = LED_ORDERS[args.led_order]
    for option in ("led_dimmable", "led_steady"):
        value = getattr(args, option)
        if value is not None:
            setattr(profile, f"is_{option}", value == "on")
    if args.power_cycle_reset is not None:
        profile.is_power_reset_disabled = args.power_cycle_reset == "off"
    if args.secp256k1 is not None:
        enabled = args.secp256k1 == "on"
        if enabled != bool((profile.enabled_curves or 0) & PhyCurve.SECP256K1):
            profile.set_curve(PhyCurve.SECP256K1, enabled)
    write_phy(key, args, current, profile)


def write_phy(key, args, current, profile):
    original = current.serialize()
    requested = profile.serialize()
    if requested == original:
        print("PHY profile is already up to date.")
        return
    writable_profile(original)
    expected = writable_profile(requested)
    updated = PhyData.parse(expected)
    validate_phy_changes(key, current, updated)
    previous_fields = dict(phy_fields(current))
    serial = f"{key.serial_number:016X}" if key.serial_number else "unavailable"
    print(f"Serial: {serial}")
    for label, value in phy_fields(updated):
        old = previous_fields[label]
        if old != value:
            print(f"{label}: {'unset' if old is None else old} -> {'unset' if value is None else value}")
    current_interfaces = USB_INTERFACES if current.enabled_usb_itf is None else current.enabled_usb_itf
    if current_interfaces != updated.enabled_usb_itf or any(
        getattr(current, field) != getattr(updated, field)
        for field in ("vidpid", "usb_product", "led_driver", "led_gpio", "led_order")
    ):
        print("Reconnect the key after writing to apply USB or LED hardware settings.")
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
        key.set_phy(updated)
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


def add_write_options(parser):
    parser.add_argument("--dry-run", action="store_true", help="preview the change without writing")
    parser.add_argument("-y", "--yes", action="store_true", help="skip the terminal confirmation prompt")


def build_parser():
    parser = argparse.ArgumentParser(description="Manage CiphraKey devices.")
    parser.add_argument("--serial", type=serial_number, metavar="HEX", help="select a key by serial number")
    parser.add_argument("--slot", type=reader_slot, metavar="INDEX", help="use a specific PC/SC reader slot")
    parser.add_argument("--transport", choices=("auto", "pcsc", "usb", "hid"), default="auto",
                        help="select a transport (default: auto; hid is for info on Linux)")
    commands = parser.add_subparsers(dest="command", required=True)
    info = commands.add_parser("info", help="show device identity and Secure Boot status")
    info.set_defaults(handler=show_info)

    phy = commands.add_parser("phy", help="read or change the device PHY profile")
    phy_commands = phy.add_subparsers(dest="phy_command", required=True)
    show = phy_commands.add_parser("show", help="show the current PHY profile")
    show.set_defaults(handler=show_phy)
    export = phy_commands.add_parser("export", help="export the current PHY profile as JSON")
    export.set_defaults(handler=export_phy)
    apply = phy_commands.add_parser("apply", help="apply a previously exported PHY profile")
    apply.add_argument("file", type=Path, help="JSON file produced by phy export")
    add_write_options(apply)
    apply.set_defaults(handler=apply_phy)
    led = phy_commands.add_parser("set-led", help="change the LED brightness")
    led.add_argument("--brightness", type=brightness, metavar="0-255", required=True)
    add_write_options(led)
    led.set_defaults(handler=set_led)

    settings = phy_commands.add_parser("set", help="change selected PHY settings")
    usb_identity = settings.add_mutually_exclusive_group()
    usb_identity.add_argument("--vidpid", type=usb_id, metavar="VID:PID", help="set the USB IDs in hex")
    usb_identity.add_argument("--vendor", choices=VENDORS, metavar="NAME", help="use a known VID:PID preset")
    settings.add_argument("--usb-product", metavar="NAME", help="set the USB product name")
    settings.add_argument("--usb-interfaces", dest="enabled_usb_itf", type=bit_mask, metavar="MASK",
                          help="set the USB interface mask (CCID must remain enabled)")
    settings.add_argument("--led-gpio", type=brightness, metavar="PIN", help="set the LED GPIO")
    settings.add_argument("--brightness", dest="led_brightness", type=brightness, metavar="0-255",
                          help="set the LED brightness")
    settings.add_argument("--led-driver", choices=LED_DRIVERS, help="select the LED driver")
    settings.add_argument("--led-order", choices=LED_ORDERS, help="set the addressable LED color order")
    settings.add_argument("--led-dimmable", choices=("on", "off"), help="control LED dimming")
    settings.add_argument("--led-steady", choices=("on", "off"), help="control steady LED mode")
    settings.add_argument("--power-cycle-reset", choices=("on", "off"), help="control power-cycle reset")
    settings.add_argument("--up-timeout", dest="up_btn", type=presence_timeout, metavar="SECONDS",
                          help="set the User Presence timeout (1-255 seconds)")
    curves = settings.add_mutually_exclusive_group()
    curves.add_argument("--curves", dest="enabled_curves", type=bit_mask, metavar="MASK",
                        help="set the curve mask")
    curves.add_argument("--secp256k1", choices=("on", "off"), help="enable or disable secp256k1")
    add_write_options(settings)
    settings.set_defaults(handler=set_phy_settings)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.slot is not None and args.transport in ("usb", "hid"):
        parser.error("--slot selects a PC/SC reader")
    if args.transport == "hid" and args.command != "info":
        parser.error("--transport hid supports only info")
    try:
        if args.transport == "hid":
            show_fido_info(args.serial)
        else:
            with ExitStack() as sessions:
                try:
                    key = sessions.enter_context(open_key(args.slot, args.serial, args.transport))
                except RescueUnavailable as exc:
                    if args.transport != "auto" or args.slot is not None or args.command != "info" or sys.platform != "linux":
                        raise
                    try:
                        show_fido_info(args.serial)
                    except FidoUnavailable as hid_error:
                        raise CliError(f"{exc}. {hid_error}") from hid_error
                else:
                    args.handler(key, args)
    except (CliError, FidoUnavailable, APDUResponse, CiphraKeyError, OSError, ValueError) as exc:
        print(f"ciphrakey: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("ciphrakey: Interrupted.", file=sys.stderr)
        return 130
    return 0
