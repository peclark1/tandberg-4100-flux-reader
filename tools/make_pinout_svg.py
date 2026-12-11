W, H = 940, 850
cE, cO = 420, 480                       # even column (bottom row on drive), odd column (top row)
r = lambda n: 150 + (n - 1) * 46        # row n holds pins 2n-1 (odd) and 2n (even)
INK, MUTE, EDGE = '#16181b', '#5b626c', '#9aa1aa'
OK, OBS, BAD, GND, KEY = '#00874b', '#b37800', '#d61f1a', '#6b7280', '#9aa1aa'
WIRE = {5: ('#f2c200', 'D0 yellow'), 6: ('#1fa34a', 'D1 green'), 7: ('#1f5fd6', 'D2 blue'),
        8: ('#8a3fd1', 'D3 purple'), 10: ('#ffffff', 'D4 white'), 12: ('#111111', 'GND')}
pins = {
 1: (OK,  'OUT', 'BRDOUT*, service-port serial out'),
 2: (BAD, 'TEST', 'never ground at power-up'),
 3: (OK,  'IN', 'BRDIN*, service-port serial in'),
 4: (OBS, '—', 'not identified yet'),
 5: (OK,  'RPLSTST', 'read pulses = raw flux (confirmed)'),
 6: (BAD, 'BOOT?', 'steady high; never ground'),
 7: (OK,  'RCLK', 'drive read clock (confirmed)'),
 8: (OBS, '?', 'pulse bursts during reads, not identified'),
 9: (KEY, 'key', 'no pin'),
 10: (OBS, 'block flag', 'high while good blocks pass'),
 11: (OK, 'SELECT 2', 'SCSI ID jumper'), 13: (OK, 'SELECT 1', 'SCSI ID jumper'), 15: (OK, 'SELECT 0', 'SCSI ID jumper'),
 17: (OK, 'PARITY', 'parity strap'), 19: (OK, 'TPWR', 'SCSI termination power'),
}
for n in (12, 14, 16, 18, 20): pins[n] = (GND, 'GND', '')
esc = lambda s: s.replace('&', '&amp;').replace('<', '&lt;')
o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="Helvetica, Arial, sans-serif" font-size="13">',
     f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
     f'<text x="32" y="38" font-size="19" font-weight="700" fill="{INK}">Tandberg TDC 4100 — rear service header</text>',
     f'<text x="32" y="60" fill="{MUTE}">Viewed from the rear, power connector at the top. Odd pins = top row on the drive, even pins = bottom row. Identified with a logic analyzer, 2026-12-10.</text>',
     f'<rect x="{cE-116}" y="78" width="312" height="26" rx="6" fill="none" stroke="{EDGE}"/>',
     f'<text x="{(cE+cO)//2}" y="95" text-anchor="middle" fill="{MUTE}">Power connector (+5 V, GND, GND, +12 V)</text>',
     f'<rect x="{cE-26}" y="{r(1)-24}" width="{cO-cE+52}" height="{r(10)-r(1)+48}" rx="6" fill="#f4f5f7" stroke="{EDGE}"/>',
     f'<text x="{cE}" y="{r(10)+44}" text-anchor="middle" fill="{MUTE}" font-size="12">even</text>',
     f'<text x="{cO}" y="{r(10)+44}" text-anchor="middle" fill="{MUTE}" font-size="12">odd</text>',
     f'<text x="{(cE+cO)//2}" y="{r(10)+60}" text-anchor="middle" fill="{MUTE}" font-size="11.5">(bottom row)     (top row)</text>']
for n, (c, name, desc) in pins.items():
    row = (n + 1) // 2; x = cO if n % 2 else cE; y = r(row)
    if n == 9:
        o.append(f'<rect x="{x-12}" y="{y-12}" width="24" height="24" rx="3" fill="none" stroke="{KEY}" stroke-dasharray="3 3" stroke-width="1.4"/>')
    else:
        o.append(f'<rect x="{x-12}" y="{y-12}" width="24" height="24" rx="3" fill="{c}" fill-opacity="0.22" stroke="{c}" stroke-width="1.6"/>')
    o.append(f'<text x="{x}" y="{y+4.5}" text-anchor="middle" font-size="11.5" font-weight="700" fill="{INK}">{n}</text>')
    if n in (14, 16, 18, 20): continue
    odd = n % 2 == 1
    tx = cO + 34 if odd else cE - 34
    anchor = 'start' if odd else 'end'
    label = f'<tspan font-weight="700">{esc(name)}</tspan>' + (f'<tspan fill="{MUTE}">  {esc(desc)}</tspan>' if desc else '')
    if n == 12: label = '<tspan font-weight="700">GND</tspan><tspan fill="' + MUTE + '">  pins 12–20 (all even pins below)</tspan>'
    o.append(f'<text x="{tx}" y="{y+4.5}" text-anchor="{anchor}" fill="{INK}">{label}</text>')
    if n in WIRE:
        col, wl = WIRE[n]
        wx = W - 30 if odd else 30
        o.append(f'<circle cx="{wx - 6 if odd else wx + 6}" cy="{y}" r="6" fill="{col}" stroke="#333" stroke-width="1"/>')
        o.append(f'<text x="{wx - 18 if odd else wx + 18}" y="{y+4.5}" text-anchor="{"end" if odd else "start"}" font-size="12" fill="{MUTE}">{wl}</text>')
# bracket for GND
o.append(f'<path d="M{cE-30} {r(6)-12}h-6V{r(10)+12}h6" fill="none" stroke="{GND}" stroke-width="1.5"/>')
y0 = r(10) + 80
o.append(f'<rect x="{cE-116}" y="{y0}" width="312" height="26" rx="6" fill="none" stroke="{EDGE}"/>')
o.append(f'<text x="{(cE+cO)//2}" y="{y0+17}" text-anchor="middle" fill="{MUTE}">SCSI connector (50-pin)</text>')
# legend
ly = y0 + 54
for i, (c, t) in enumerate(((OK, 'identified'), (OBS, 'seen, not yet identified'), (BAD, 'do not ground'), (GND, 'ground'))):
    lx = 32 + i * 210
    o.append(f'<rect x="{lx}" y="{ly-11}" width="16" height="16" rx="3" fill="{c}" fill-opacity="0.22" stroke="{c}" stroke-width="1.6"/><text x="{lx+24}" y="{ly+2}" fill="{INK}">{t}</text>')
o.append(f'<circle cx="{32+4*210-0}" cy="{ly-3}" r="0"/>')
# boxes
by = ly + 26
o.append(f'<rect x="32" y="{by}" width="430" height="104" rx="8" fill="#eef6f1" stroke="{OK}" stroke-width="1.4"/>')
for i, t in enumerate(['Flux capture wiring (8-ch FX2 analyzer, 24 MHz, sigrok)',
                       'D0 ← pin 5 RPLSTST: decode this (rising edges)',
                       'D2 ← pin 7 RCLK   ·   D1/D3/D4 ← pins 6, 8, 10 (monitor only)',
                       'GND ← pin 12   ·   capture: scripts/capture_tape_read.sh']):
    o.append(f'<text x="48" y="{by+26+i*21}" fill="{INK}" font-size="{13.5 if i==0 else 12.5}" font-weight="{700 if i==0 else 400}">{esc(t)}</text>')
o.append(f'<rect x="478" y="{by}" width="430" height="104" rx="8" fill="#fbeeee" stroke="{BAD}" stroke-width="1.4"/>')
for i, t in enumerate(['TEST (pin 2) grounded at power-up runs a test',
                       'SCSI ID 0: burn-in · ID 1: self-test 2 · ID 7: wind/rewind',
                       'ID 5: ERASE · ID 6: WRITE + ERASE · IDs 2–4: drive locks',
                       'Never power up with TEST grounded and a tape inserted']):
    o.append(f'<text x="494" y="{by+26+i*21}" fill="{INK}" font-size="{13.5 if i==0 else 12.5}" font-weight="{700 if i in (0,2) else 400}">{esc(t)}</text>')
o.append('</svg>')
open(__import__('sys').argv[1] if len(__import__('sys').argv) > 1 else 'docs/header-pinout.svg', 'w').write('\n'.join(o))
