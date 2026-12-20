#!/usr/bin/env python3
"""Read a unified kernel image (UKI): a PE binary with the kernel, its
command line and its initrd in sections.

    uki.py cmdline UKI      the kernel command line (.cmdline)
    uki.py initrd UKI       the paths in its initrd (.initrd), one per line:
                            every cpio archive in it, each zstd-compressed
                            (zstd on PATH) or not

The build checks of a base that boots a UKI use it.
"""

import struct
import subprocess
import sys

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def sections(data: bytes) -> dict[str, bytes]:
    """The sections of a PE binary, by name."""
    if data[:2] != b"MZ":
        sys.exit("not a PE binary")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        sys.exit("not a PE binary")
    count, = struct.unpack_from("<H", data, pe + 6)
    optional_size, = struct.unpack_from("<H", data, pe + 20)
    table = pe + 24 + optional_size
    result = {}
    for i in range(count):
        entry = table + 40 * i
        name = data[entry : entry + 8].rstrip(b"\0").decode()
        virtual_size, _, raw_size, raw_offset = struct.unpack_from("<IIII", data, entry + 8)
        result[name] = data[raw_offset : raw_offset + min(virtual_size, raw_size)]
    return result


def cpio_paths(data: bytes) -> list[str]:
    """The paths in a sequence of "newc" cpio archives, padded with zeros."""
    paths = []
    offset = 0
    while offset < len(data):
        if data[offset : offset + 1] == b"\0":
            offset += 1
            continue
        if data[offset : offset + 4] == ZSTD_MAGIC:
            # zstd decodes this frame and the frames that follow it, and
            # stops with an error at what isn't one, such as the padding
            # between two initrds: what it decoded until then counts.
            decoded = subprocess.run(
                ["zstd", "-dcq"], input=data[offset:], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ).stdout
            if not decoded:
                sys.exit(f"zstd decodes nothing at offset {offset}")
            return paths + cpio_paths(decoded)
        magic = data[offset : offset + 6]
        if magic not in (b"070701", b"070702"):
            sys.exit(f"no cpio archive at offset {offset}")
        header = data[offset : offset + 110]
        filesize = int(header[54:62], 16)
        namesize = int(header[94:102], 16)
        name = data[offset + 110 : offset + 110 + namesize - 1].decode(errors="replace")
        offset += 110 + namesize
        offset = (offset + 3) & ~3
        offset += filesize
        offset = (offset + 3) & ~3
        if name != "TRAILER!!!":
            paths.append(name)
    return paths


def main(argv: list[str]) -> None:
    if len(argv) != 2 or argv[0] not in ("cmdline", "initrd"):
        sys.exit(__doc__)
    with open(argv[1], "rb") as f:
        found = sections(f.read())
    if argv[0] == "cmdline":
        print(found[".cmdline"].rstrip(b"\0").decode().strip())
    else:
        for path in cpio_paths(found[".initrd"]):
            print(path)


if __name__ == "__main__":
    main(sys.argv[1:])
