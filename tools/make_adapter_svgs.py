#!/usr/bin/env python3
"""Regenerate the service-port wiring diagrams:

    docs/service-port-dtech-ttl.svg    genuine FTDI USB-TTL cable (DTECH FT232RL), lines inverted in its EEPROM
    docs/service-port-usb-rs232.svg    plain USB-RS232 (DB9) adapter with pull-up and diode clamp

    python3 tools/make_adapter_svgs.py
"""
import os

INK, MUTE, EDGE, BG = '#16181b', '#5b626c', '#9aa1aa', '#f4f5f7'
RED, BLUE, GREEN, AMBER = '#d61f1a', '#1f5fd6', '#00874b', '#b37800'
W, H = 980, 600
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'docs')


def esc(s):
    return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


class Svg:
    def __init__(self, title, sub):
        self.o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
                  f'font-family="Helvetica, Arial, sans-serif" font-size="13">',
                  f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
                  f'<text x="32" y="38" font-size="19" font-weight="700" fill="{INK}">{esc(title)}</text>',
                  f'<text x="32" y="60" fill="{MUTE}">{esc(sub)}</text>']

    def text(self, x, y, s, anchor='start', size=13, weight=400, fill=INK):
        self.o.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}" '
                      f'fill="{fill}">{esc(s)}</text>')

    def line(self, pts, color=INK, width=2, dash=None):
        d = 'M' + ' L'.join(f'{x} {y}' for x, y in pts)
        da = f' stroke-dasharray="{dash}"' if dash else ''
        self.o.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{da} '
                      f'stroke-linejoin="round" stroke-linecap="round"/>')

    def dot(self, x, y, color=INK):
        self.o.append(f'<circle cx="{x}" cy="{y}" r="4" fill="{color}"/>')

    def box(self, x, y, w, h, title, note=None):
        self.o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{BG}" stroke="{EDGE}" stroke-width="1.5"/>')
        self.text(x + w / 2, y + 22, title, 'middle', 14, 700)
        if note:
            self.text(x + w / 2, y + 40, note, 'middle', 11.5, 400, MUTE)

    def pin(self, x, y, label, sub=None, side='right', color=INK):
        self.o.append(f'<rect x="{x - 6}" y="{y - 6}" width="12" height="12" rx="2" fill="#ffffff" stroke="{color}" stroke-width="1.6"/>')
        if side == 'right':      # label inside the box, to the left of a pin on the box's right edge
            self.text(x - 14, y + 4.5, label, 'end', 13, 700)
            if sub:
                self.text(x - 14, y + 19, sub, 'end', 11, 400, MUTE)
        else:
            self.text(x + 14, y + 4.5, label, 'start', 13, 700)
            if sub:
                self.text(x + 14, y + 19, sub, 'start', 11, 400, MUTE)

    def resistor_h(self, x0, x1, y, label, color=INK):
        """Horizontal zigzag between x0 and x1 (wire leads included)."""
        mid, half = (x0 + x1) / 2, 26
        pts = [(x0, y), (mid - half, y)]
        n = 6
        for i in range(n):
            pts.append((mid - half + (i + 0.5) * 2 * half / n, y + (-8 if i % 2 == 0 else 8)))
        pts += [(mid + half, y), (x1, y)]
        self.line(pts, color)
        self.text(mid, y - 14, label, 'middle', 12, 700, color)

    def resistor_v(self, x, y0, y1, label, color=INK):
        mid, half = (y0 + y1) / 2, 26
        pts = [(x, y0), (x, mid - half)]
        n = 6
        for i in range(n):
            pts.append((x + (-8 if i % 2 == 0 else 8), mid - half + (i + 0.5) * 2 * half / n))
        pts += [(x, mid + half), (x, y1)]
        self.line(pts, color)
        self.text(x + 16, mid + 4, label, 'start', 12, 700, color)

    def diode_v(self, x, y_anode, y_cathode, label):
        """Vertical diode; triangle points from anode to cathode, bar = cathode (the stripe)."""
        d = 1 if y_cathode > y_anode else -1
        mid = (y_anode + y_cathode) / 2
        self.line([(x, y_anode), (x, mid - 10 * d)])
        self.line([(x, mid + 10 * d), (x, y_cathode)])
        self.o.append(f'<path d="M{x - 10} {mid - 10 * d} L{x + 10} {mid - 10 * d} L{x} {mid + 10 * d} Z" fill="{INK}"/>')
        self.line([(x - 11, mid + 10 * d), (x + 11, mid + 10 * d)], INK, 2.5)
        self.text(x + 18, mid + 4, label, 'start', 12, 700)

    def ground(self, x, y):
        self.line([(x, y), (x, y + 10)])
        for i, w in enumerate((14, 9, 4)):
            self.line([(x - w, y + 10 + i * 5), (x + w, y + 10 + i * 5)], INK, 2)

    def notes(self, y, lines):
        for i, s in enumerate(lines):
            self.text(32, y + i * 20, s, 'start', 12.5, 400, INK if not s.startswith('  ') else MUTE)

    def save(self, name):
        self.o.append('</svg>')
        path = os.path.join(OUT, name)
        with open(path, 'w') as f:
            f.write('\n'.join(self.o) + '\n')
        print('wrote', os.path.relpath(path))


def drive_box(s, x, y):
    s.box(x, y, 250, 300, 'TDC 4100 rear service header', 'odd pins = top row')
    s.pin(x, y + 90, 'pin 1  OUT', 'BRDOUT*, open collector', side='left')
    s.pin(x, y + 170, 'pin 3  IN', 'BRDIN*, TTL input', side='left')
    s.pin(x, y + 250, 'pin 12  GND', None, side='left')
    return x, (y + 90, y + 170, y + 250)


def dtech():
    s = Svg('Service port with a genuine FTDI USB-TTL cable (DTECH FT232RL)',
            'TXD and RXD must be inverted in the adapter first (tools/ft232r_invert.py). 19,200 baud, 8N1.')
    ax, ay = 40, 100
    s.box(ax, ay, 260, 300, 'DTECH FT232RL USB-TTL (5 V)', 'set to inverted, serial ABBL9PZO')
    px = ax + 260
    yv, yr, yt, yg = ay + 64, ay + 130, ay + 190, ay + 250
    s.pin(px, yv, 'socket 3  VCC  (red)', '+5 V, pull-up only')
    s.pin(px, yr, 'socket 5  RXD  (yellow)', 'data in')
    s.pin(px, yt, 'socket 4  TXD  (orange)', 'data out')
    s.pin(px, yg, 'socket 1  GND  (black)')
    dx, (d1, d3, d12) = drive_box(s, 690, 100)
    # RX <- pin 1, with pull-up from pin 1 to VCC
    jx = 520
    s.line([(px + 6, yr), (jx, yr)], BLUE)
    s.line([(jx, d1), (dx - 6, d1)], BLUE)
    s.line([(jx, yr), (jx, d1)], BLUE)
    s.dot(jx, d1, BLUE)
    s.resistor_h(px + 6, jx, yv, '4.7 kΩ pull-up', RED)
    s.line([(jx, yv), (jx, d1)], RED)
    s.text(600, d1 - 8, 'drive → PC', 'start', 11, 400, BLUE)
    # TX -> 1k -> pin 3
    s.line([(px + 6, yt), (560, yt), (560, d3)], GREEN)
    s.resistor_h(560, dx - 6, d3, '1 kΩ (protection)', GREEN)
    s.text(600, d3 + 22, 'PC → drive', 'start', 11, 400, GREEN)
    # GND
    s.line([(px + 6, yg), (dx - 6, d12)], INK)
    s.notes(430, [
        'DTECH 6-pin socket (FTDI standard colours, confirmed from the DTECH pinout): 1 GND black, 2 CTS brown, 3 VCC red,',
        '  4 TXD orange, 5 RXD yellow, 6 RTS green. CTS and RTS stay unconnected.',
        'The drive\'s output (pin 1) can only pull low, so it needs the pull-up, tied to the cable\'s own VCC (+5 V on this',
        '  cable). On a 3.3 V cable, the same wiring pulls up to 3.3 V, which the drive still reads as high.',
        'No diode clamp is needed (that is only for an RS-232 adapter\'s ±12 V). Nothing else is connected to VCC.',
        'Check: python3 tools/svcport.py /dev/ttyUSB0 unlock -v   →  00',
    ])
    s.save('service-port-dtech-ttl.svg')


def rs232():
    s = Svg('Service port with a USB-RS232 (DB9) adapter (Gearmo GM-FTDI-LED)',
            'RS-232 is already inverted relative to TTL. Pull-up on the drive\'s output, clamp on its input. 19,200 baud, 8N1.')
    ax, ay = 40, 100
    s.box(ax, ay, 260, 300, 'Gearmo GM-FTDI-LED', 'USB-RS232, DB9 male, FT232R inside')
    px = ax + 260
    yr, yt, yg = ay + 90, ay + 170, ay + 250
    s.pin(px, yr, 'DB9 pin 2  RXD', 'data in')
    s.pin(px, yt, 'DB9 pin 3  TXD', 'data out, swings ±6…12 V')
    s.pin(px, yg, 'DB9 pin 5  GND')
    dx, (d1, d3, d12) = drive_box(s, 690, 100)
    # RX <- pin 1 with pull-up to +5 V
    s.line([(px + 6, yr), (dx - 6, d1)], BLUE)
    jx = 400
    s.dot(jx, yr, BLUE)
    s.line([(jx, yr), (jx, yr - 12)], RED)
    s.resistor_v(jx, yr - 12, yr - 72, '', RED)
    s.text(jx + 16, yr - 38, '4.7 kΩ pull-up', 'start', 12, 700, RED)
    s.text(jx, yr - 80, '+5 V', 'middle', 12, 700, RED)
    s.text(560, yr - 8, 'drive → PC', 'start', 11, 400, BLUE)
    # TX -> 4.7k -> pin 3, clamp diodes at pin 3
    s.resistor_h(px + 6, 470, yt, '4.7 kΩ', GREEN)
    s.line([(470, yt), (dx - 6, d3)], GREEN)
    cx = 500
    s.dot(cx, yt, GREEN)
    s.diode_v(cx, yt, yt - 60, '1N4148, stripe at +5 V')
    s.text(cx, yt - 68, '+5 V', 'middle', 12, 700, RED)
    s.diode_v(cx, yt + 60, yt, '1N4148, stripe at pin 3')
    s.ground(cx, yt + 60)
    # GND
    s.line([(px + 6, yg), (dx - 6, d12)], INK)
    s.notes(430, [
        '+5 V: the drive\'s power connector (red wire) or any 5 V supply, with its ground tied to pin 12.',
        'The clamp holds pin 3 between about −0.6 V and +5.6 V while the adapter\'s TXD swings ±6…12 V.',
        'RS-232 receivers switch at about +1 V, so the drive\'s 0…5 V output on pin 1 reads correctly.',
        'This is the connection that first worked (2026-12-11). Any USB-RS232 adapter works. Its FTDI chip must NOT be',
        '  inverted: it drives RS-232 line drivers. Its TXD/RXD LEDs show the traffic both ways.',
        'Check: python3 tools/svcport.py /dev/ttyUSB0 unlock -v   →  00',
    ])
    s.save('service-port-usb-rs232.svg')


if __name__ == '__main__':
    dtech()
    rs232()
