#!/usr/bin/env python3
"""Set or clear the FT232R "invert TXD / invert RXD" bits (EEPROM byte 0x0B) using libftdi's FT232R write
sequence (USB reset, poll modem status, latency timer 0x77, then word writes), changing only word 5 and the
checksum word. Dry run unless --apply. Needs pyusb; run with sudo; the ftdi_sio driver is detached and
re-attached automatically.

    sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py              # show current state, plan only
    sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py --apply      # invert TXD+RXD
    sudo ~/venvs/qicrecover/bin/python tools/ft232r_invert.py --off --apply   # back to normal
(any Python with pyusb installed). Unplug and replug the adapter afterwards, then run again without --apply:
a genuine FT232R now reports "invert TXD=on RXD=on"; a clone (common serial A50285BI) accepts the write
silently and still reports "off". See docs/BUILDING_AN_INTERFACE.md, "How to tell whether an FT232R adapter
can be programmed".
"""
import argparse
import sys
import time

import usb.core
import usb.util

OUT, IN = 0x40, 0xC0
RESET, POLL, LATENCY, RD, WR = 0x00, 0x05, 0x09, 0x90, 0x91
TXD, RXD = 0x01, 0x02


def checksum(b):
    c = 0xAAAA
    for i in range(0, 0x7E, 2):
        c ^= b[i] | b[i + 1] << 8
        c = ((c << 1) | (c >> 15)) & 0xFFFF
    return c


def read_all(dev):
    return bytes(b for w in range(64) for b in dev.ctrl_transfer(IN, RD, 0, w, 2, 1000))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="actually write (default: dry run)")
    ap.add_argument("--off", action="store_true", help="clear the invert bits instead of setting them")
    ap.add_argument("--serial", help="the adapter's USB serial number (required when more than one FT232R is "
                                     "plugged in)")
    a = ap.parse_args()

    devs = list(usb.core.find(find_all=True, idVendor=0x0403, idProduct=0x6001))
    if not devs:
        sys.exit("no FT232R (0403:6001) found")

    def serial_of(d):
        try:
            return usb.util.get_string(d, d.iSerialNumber) or "?"
        except Exception:                         # string read can fail while ftdi_sio holds the device
            return "?"
    found = [(serial_of(d), d) for d in devs]
    print("FT232R adapters plugged in: " + ", ".join(sn for sn, _ in found))
    if a.serial:
        found = [(sn, d) for sn, d in found if sn == a.serial]
        if not found:
            sys.exit(f"no FT232R with serial {a.serial}")
    elif len(found) > 1:
        sys.exit("more than one FT232R: unplug the others, or name one with --serial")
    sn, dev = found[0]
    print(f"working on serial {sn}" + ("  (A50285BI = common clone serial)" if sn == "A50285BI" else ""))
    reattach = False
    if dev.is_kernel_driver_active(0):
        dev.detach_kernel_driver(0)
        reattach = True
    try:
        cur = read_all(dev)
        if checksum(cur) != (cur[0x7E] | cur[0x7F] << 8):
            sys.exit("current EEPROM checksum does not match - refusing to write")
        want_bits = 0 if a.off else (TXD | RXD)
        new = bytearray(cur)
        new[0x0B] = (cur[0x0B] & ~(TXD | RXD)) | want_bits
        c = checksum(new)
        new[0x7E], new[0x7F] = c & 0xFF, c >> 8
        print(f"byte 0x0B: {cur[0x0B]:02x} -> {new[0x0B]:02x}   checksum: {cur[0x7F]:02x}{cur[0x7E]:02x} -> {c:04x}")
        print(f"invert TXD={'on' if cur[0x0B] & TXD else 'off'} RXD={'on' if cur[0x0B] & RXD else 'off'} (now)")
        if bytes(new) == cur:
            print("nothing to change")
            return
        if not a.apply:
            print("dry run - add --apply to write")
            return
        # libftdi FT232R sequence (traced from FTDI's MProg)
        dev.ctrl_transfer(OUT, RESET, 0, 1, b"", 1000)
        dev.ctrl_transfer(IN, POLL, 0, 1, 2, 1000)
        dev.ctrl_transfer(OUT, LATENCY, 0x77, 1, b"", 1000)
        for w in (4, 5, 0x3E, 0x3F):            # write as even/odd word pairs
            val = new[2 * w] | new[2 * w + 1] << 8
            dev.ctrl_transfer(OUT, WR, val, w, b"", 1000)
            time.sleep(0.01)
        dev.ctrl_transfer(OUT, LATENCY, 16, 1, b"", 1000)
        back = read_all(dev)
        print("read back now:", "matches" if back == bytes(new) else "unchanged (may need replug to show)")
        print("unplug and replug the adapter, then run again without --apply to confirm")
    finally:
        if reattach:
            try:
                usb.util.dispose_resources(dev)
                dev.attach_kernel_driver(0)
            except Exception:
                pass


if __name__ == "__main__":
    import usb.util  # noqa: E402
    main()
