# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Jaroslav Mikulík

from contextlib import closing
import re
import sys

from fido2.ctap import CtapError
from fido2.ctap2 import Ctap2
from fido2.hid import ConnectionFailure, list_descriptors, open_device


# The current firmware shares this AAGUID with upstream Pico FIDO.
CIPHRAKEY_AAGUID = bytes.fromhex("89fb94b706c936739b7e30526d968145")


class FidoUnavailable(Exception):
    pass


def read_fido_info(serial):
    if sys.platform != "linux":
        raise FidoUnavailable("FIDO HID diagnostics are available on Linux.")

    selected = None
    last_error = None
    for descriptor in list_descriptors():
        raw_serial = descriptor.serial_number or ""
        if serial is not None and (
            not re.fullmatch(r"[0-9A-Fa-f]{1,16}", raw_serial) or int(raw_serial, 16) != serial
        ):
            continue
        try:
            with closing(open_device(descriptor.path)) as device:
                info = Ctap2(device).info
                if info.aaguid != CIPHRAKEY_AAGUID:
                    continue
                firmware = ".".join(str(part) for part in device.device_version)
        except (ConnectionFailure, CtapError, OSError, ValueError) as exc:
            last_error = f"{descriptor.path}: {exc}"
            continue

        if selected is not None:
            raise FidoUnavailable("Multiple matching FIDO HID devices. Select one with --serial.")
        selected = (
            ("Transport", "FIDO HID"),
            ("Device", descriptor.path),
            ("USB VID:PID", f"{descriptor.vid:04X}:{descriptor.pid:04X}"),
            ("USB HID name", descriptor.product_name or "unavailable"),
            ("Serial", raw_serial or "unavailable"),
            ("Firmware", firmware),
            ("AAGUID", str(info.aaguid)),
            ("FIDO versions", ", ".join(info.versions)),
        )

    if selected is None:
        target = f" with serial number {serial:016X}" if serial is not None else ""
        details = f" Last error: {last_error}" if last_error else " Check access to /dev/hidraw*."
        raise FidoUnavailable(f"No matching FIDO HID device{target}.{details}")
    return selected
