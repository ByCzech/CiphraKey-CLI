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
```

| Command | Purpose |
| --- | --- |
| `info` | Show the platform, firmware product, hardware serial number, firmware version and build, and Secure Boot status. |
| `phy show` | Show the PHY settings and the raw profile as hexadecimal TLV bytes. |
| `phy set OPTIONS` | Change the specified PHY settings in one write. Unspecified settings retain their values. |
| `phy set-led --brightness LEVEL` | Change just the brightness, using a level from 0 to 255. |
| `phy export` | Print the current PHY profile as JSON. |
| `phy apply FILE` | Apply a PHY profile exported by `phy export`. |

With a single matching PC/SC device, device selection is optional. When
multiple devices are connected, put `--serial HEX` or `--slot INDEX` before
the command. The serial number may have a `0x` prefix. A slot is a
zero-based index in the current PC/SC reader list. Use the hardware serial
number to identify the same key after changing its USB VID, PID, or name.

## PHY settings

Combine any settings you want to change in one `phy set` command:

```sh
ciphrakey phy set --brightness 48 --led-order grb --up-timeout 20 --dry-run
```

### USB identity and interfaces

| Option | Value and effect |
| --- | --- |
| `--vidpid VID:PID` | Set the USB vendor and product IDs. Use four hex digits per ID and a nonzero VID. |
| `--vendor NAME` | Select a VID/PID pair from the table below. Use this option or `--vidpid`. |
| `--usb-product NAME` | Set the USB product string to up to 31 ASCII characters. Quote names containing spaces. |
| `--usb-interfaces MASK` | Set the complete USB interface mask. Use decimal or a `0x`-prefixed value. Keep the CCID bit enabled for PC/SC access. |

`--vendor` sets the USB IDs. The product string is configured separately,
and the firmware supplies the protocols and FIDO AAGUID.

| Preset name | VID:PID |
| --- | --- |
| `Nitrokey HSM` | `20a0:4230` |
| `Nitrokey FIDO2` | `20a0:42b1` |
| `Nitrokey Pro` | `20a0:4108` |
| `Nitrokey 3` | `20a0:42b2` |
| `Nitrokey Start` | `20a0:4211` |
| `Yubikey 4/5` | `1050:0407` |
| `Yubikey NEO` | `1050:0116` |
| `Yubico YubiHSM` | `1050:0030` |
| `FSIJ Gnuk` | `234b:0000` |
| `GnuPG e.V.` | `1209:2440` |
| `Pico Default` | `feff:fcfd` |

| USB mask bit | Interface |
| --- | --- |
| `0x01` | CCID for PC/SC |
| `0x02` | WebCCID/WCID |
| `0x04` | FIDO HID |
| `0x08` | Keyboard HID |
| `0x10` | lwIP networking, available on builds with USB networking |

Combine bits to keep the corresponding interfaces enabled. For example,
`0x05` selects CCID and FIDO HID. A fresh profile may show the mask as
`unset`. The firmware uses all enabled-in-build interfaces in that case and
stores the default mask `0x1f` on the first write unless you supply a mask.

```sh
ciphrakey phy set --vendor 'Yubikey 4/5' --usb-product 'Test Key' --dry-run
ciphrakey phy set --usb-interfaces 0x05 --dry-run
```

A VID/PID change can require updating host permissions or the CCID reader
configuration. Reconnect the key after changing USB settings or LED hardware
and check the new configuration with `phy show`.

### LED, User Presence, and reset

| Option | Value and effect |
| --- | --- |
| `--led-driver DRIVER` | Select `pico`, `pimoroni`, `ws2812`, `cyw43`, or `neopixel` for a matching firmware build and board. |
| `--led-gpio PIN` | Set the LED GPIO. On supported Pico boards, the range is 0–29. With `pimoroni`, choose 1–28 because that driver also uses the neighboring pins. |
| `--led-order ORDER` | Set `rgb`, `rbg`, `grb`, `gbr`, `brg`, or `bgr` for `ws2812` or `neopixel`. |
| `--brightness LEVEL` | Set the LED brightness from 0 to 255, for drivers that support brightness control. |
| `--led-dimmable {on,off}` | Enable or disable dimming on drivers that support it. |
| `--led-steady {on,off}` | Enable or disable steady LED mode. |
| `--up-timeout SECONDS` | Set the physical confirmation timeout from 1 to 255 seconds. |
| `--power-cycle-reset {on,off}` | Control the power-on window for future reset requests. On FIDO builds with this feature, `on` requires a reset request within 10 seconds of power-on and `off` removes the time limit. |

CYW43 requires a board-specific firmware build. The CLI accepts `cyw43`
when the key already reports that driver. On RP2040 or RP2350, use `ws2812`
for a compatible addressable LED. The `neopixel` driver is for ESP builds.
Choose the driver and GPIO for the actual board wiring.

### Curve settings

| Option | Value and effect |
| --- | --- |
| `--curves MASK` | Replace the complete curve mask with a 32-bit unsigned decimal or `0x`-prefixed value. |
| `--secp256k1 {on,off}` | Set or clear the secp256k1 bit while preserving other bits. Use this option or `--curves`. |

The PHY format defines these bits. The firmware and applet determine which
curve settings take effect.

| Curve | Bit |
| --- | --- |
| secp256r1 | `0x0001` |
| secp384r1 | `0x0002` |
| secp521r1 | `0x0004` |
| secp256k1 | `0x0008` |
| brainpoolP256r1 | `0x0010` |
| brainpoolP384r1 | `0x0020` |
| brainpoolP512r1 | `0x0040` |
| Ed25519 | `0x0080` |
| Ed448 | `0x0100` |
| Curve25519 | `0x0200` |
| Curve448 | `0x0400` |

```sh
ciphrakey phy set --secp256k1 on --dry-run
```

### Save and restore a profile

Export the current PHY profile before changing it:

```sh
ciphrakey --serial 0123456789ABCDEF phy export > phy.json
ciphrakey --serial 0123456789ABCDEF phy apply phy.json --dry-run
```

The JSON contains the format ID `ciphrakey-phy`, version `1`, the MCU
platform, and the original profile TLV in hex. Apply profiles on the same
MCU platform and use a matching board type so the LED driver and GPIO fit
the hardware. Applying a profile replaces its settings together. An active
User Presence timeout and PC/SC access must be retained.

### Preview, confirmation, and readback

`phy set`, `phy set-led`, and `phy apply` accept `--dry-run` to show the
proposed changes without writing. Repeat the command with the dry-run
option removed to apply the changes. The CLI asks for confirmation in the
terminal. `--yes` or `-y` skips that prompt, and the firmware still controls
confirmation on the key.

The CLI checks the original profile immediately before writing and compares
the expected profile byte for byte with the readback. If the result is
uncertain, use `phy show` on the same key to check its state before repeating
the command.

The command returns 0 on success, 1 on an operation error, 2 on invalid
arguments and 130 on interruption before the write.

## License

GNU Affero General Public License, version 3. See [LICENSE](LICENSE).
