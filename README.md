# CiphraKey-CLI

Command-line management for CiphraKey devices through PC/SC.

## Installation

Install the local CiphraKey-Python checkout with patches through 0015 applied
together with this checkout. The library version remains 1.3.2 throughout that
patch series.

From the directory containing both repositories:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install ./CiphraKey-Python ./CiphraKey-CLI
```

A working PC/SC service and an accessible device are required. Activate the
environment for the commands below, or use `.venv/bin/ciphrakey`.

## Running from the source checkout

If the `ciphrakey` library is already available to your Python interpreter,
run the CLI from the root of this checkout:

```sh
PYTHONPATH=src python3 -m ciphrakey_cli info
```

Use the same arguments as for the installed `ciphrakey` command.

## Usage

```sh
ciphrakey info
ciphrakey --serial 0123456789ABCDEF phy show
ciphrakey --serial 0123456789ABCDEF phy set-led --brightness 48 --dry-run
ciphrakey --serial 0123456789ABCDEF phy set-led --brightness 48
```

## Configure a key

`phy set` updates the specified PHY settings in one write. Start with a
preview, and repeat without `--dry-run` to apply the changes:

```sh
ciphrakey phy set --brightness 48 --led-order grb --up-timeout 20 --dry-run
ciphrakey phy set --usb-product 'Test Key' --dry-run
ciphrakey phy set --help
```

Use `--vidpid VID:PID` for explicit USB IDs or `--vendor NAME` for a known
preset. USB interface mask bits are `0x01` for CCID, `0x02` for WebCCID/WCID,
`0x04` for FIDO HID, `0x08` for the keyboard and `0x10` for networking on
builds that implement it. Keep CCID enabled for PC/SC access. A USB ID change
can require adjusting host permissions or the CCID reader configuration.
Reconnect the key after changing USB settings or LED hardware.

Use the LED driver and GPIO for your board. CYW43 requires a build for a
Wi-Fi board, and NeoPixel is for ESP builds. The timeout for User Presence
can be set to 1–255 seconds.

Export the current profile as versioned JSON and use it to configure a key on
the same MCU platform. Use profiles from the same board type so the GPIO and
driver settings match:

```sh
ciphrakey phy export > phy.json
ciphrakey phy apply phy.json --dry-run
```

With a single matching PC/SC device, the serial number is optional. For multiple
devices, use `--serial HEX` or `--slot INDEX` (the zero-based PC/SC reader index).

A PHY write previews the change and asks for confirmation. Use `--yes`
(or `-y`) to skip the terminal prompt. Confirm on the key when the firmware asks
for User Presence. The command succeeds after a byte-for-byte PHY readback.
The existing dimming option is preserved. If the result
is uncertain, run `phy show` on the same key to check its state before repeating
the command.

The command returns 0 on success, 1 on an operation error, 2 on invalid
arguments and 130 on interruption before the write.

## License

GNU Affero General Public License, version 3. See [LICENSE](LICENSE).
