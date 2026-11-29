"""Package an ESP-IDF build as a WiFi Sensing browser installer bundle."""

import argparse
import base64
import json
import struct
from pathlib import Path

TARGETS = ("esp32", "esp32s3", "esp32c3", "esp32c6")
# Advertise the option only when the application contains the settings reader.
BROWNOUT_LOG = b"Brownout detector disabled by USB installer setting"


def settings_address(table: bytes) -> int:
    for offset in range(0, len(table), 32):
        magic, kind, subtype, address, size, name, flags = struct.unpack_from("<HBBII16sI", table, offset)
        if magic != 0x50AA:
            break
        if name.rstrip(b"\0") == b"ws_config" and (kind, subtype, size, flags) == (1, 0x40, 4096, 0):
            return address
    raise ValueError("Build firmware with the WiFi Sensing partition table (partitions.csv).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="ESP-IDF build directory")
    parser.add_argument("output", type=Path, help="Installer bundle output directory")
    args = parser.parse_args()

    try:
        flash = json.loads((args.build / "flasher_args.json").read_text())
        target = flash["extra_esptool_args"]["chip"]
        if target not in TARGETS:
            raise ValueError(f"Unsupported target {target!r}")
        images = {}
        supports_brownout_disable = False
        parts = ["bootloader", "partition-table", "app"]
        if "otadata" in flash:
            parts.append("otadata")
        for part in parts:
            entry = flash[part]
            data = (args.build / entry["file"]).read_bytes()
            images[part] = {"address": int(entry["offset"], 0), "data": base64.b64encode(data).decode("ascii")}
            if part == "partition-table":
                config = settings_address(data)
            if part == "app":
                supports_brownout_disable = target == "esp32" and BROWNOUT_LOG in data
    except (OSError, ValueError, KeyError, struct.error) as exc:
        parser.error(str(exc))

    args.output.mkdir(parents=True, exist_ok=True)
    filename = args.output / f"firmware-{target}.json"
    bundle = {"version": 1, "target": target, "settingsAddress": config, "images": images}
    if supports_brownout_disable:
        bundle["supportsBrownoutDisable"] = True
    filename.write_text(json.dumps(bundle))
    print(filename)


if __name__ == "__main__":
    main()
