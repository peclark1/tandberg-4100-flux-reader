import sys, json, numpy as np
sys.path.insert(0, '/home/claude/tandberg-4100-flux-reader')
from qicflux.pll import recover
from qicflux.blocks import find_markers
from qicflux.gcr import DEC
SR = 24e6; NS = 1e9 / SR
raw = np.memmap('/home/claude/cap5/full.bin', dtype=np.uint8, mode='r')
rep = [json.loads(l) for l in open('/tmp/full5.jsonl')]
b1 = next(b for b in rep if b['addr'] == 1)
st = b1['start_tick']; cell = b1['cell_ticks']

def edges(seg, ch):
    x = (seg >> ch) & 1
    return x, np.nonzero(np.diff(x.astype(np.int8)))[0] + 1

# --- decode a window around the block-1 marker with the real decoder
w0, w1 = int(st - 400 * cell), int(st + 300 * cell)
seg = np.asarray(raw[w0:w1])
x0, e0 = edges(seg, 0)
rise = e0[x0[e0] == 1] + w0
bo = recover(rise.astype(np.float64), cell)
mk = find_markers(bo.bits)
k = int(np.argmin(np.abs(np.interp(mk, bo.one_pos, bo.one_tick) - st)))
s = int(mk[k])                                 # first payload bit
bit_t = np.interp(np.arange(len(bo.bits)), bo.one_pos, bo.one_tick)

# --- trace view: 32 bits before payload start (preamble+marker) .. 60 bits after
a, z = s - 34, s + 60
t0 = bit_t[a] - cell / 2; t1 = bit_t[z] + cell / 2
i0, i1 = int(t0), int(t1)
tr = np.asarray(raw[i0:i1])
chans = {}
for ch, name in ((0, 'RPLSTST (pin 5) — flux'), (2, 'RCLK (pin 7) — drive read clock'), (4, 'Pin 10 — block-valid flag')):
    x, e = edges(tr, ch)
    chans[name] = {'init': int(x[0]), 'edges': [round(float(v) * NS, 1) for v in e]}
bits = []
for i in range(a, z):
    bits.append({'t': round(float(bit_t[i] - i0) * NS, 1), 'b': int(bo.bits[i])})
groups = []
for g in range(s - 10, z - 4, 5):              # marker 11111 00111 then payload symbols
    sym = int(''.join(str(int(v)) for v in bo.bits[g:g + 5]), 2)
    lab = 'sync' if g < s else ('%X' % DEC[sym] if DEC[sym] != 255 else '?')
    groups.append({'t0': round(float(bit_t[g] - i0 - cell / 2) * NS, 1),
                   't1': round(float(bit_t[g + 4] - i0 + cell / 2) * NS, 1),
                   'sym': format(sym, '05b'), 'nib': lab})
trace = {'span_ns': round((i1 - i0) * NS, 1), 'cell_ns': round(cell * NS, 1), 'channels': chans,
         'bits': bits, 'groups': groups, 'payload_t': round(float(bit_t[s] - i0 - cell / 2) * NS, 1)}

# --- pulse-interval histogram over blocks 1..200
lo = st; hi = next(b for b in rep if b['addr'] == 200)['start_tick']
seg = np.asarray(raw[lo:hi])
x, e = edges(seg, 0)
r = e[x[e] == 1]
d = np.diff(r) * NS
h, be = np.histogram(d, bins=np.arange(0, 3600, 25))
hist = {'bin_ns': 25, 'counts': h.tolist(), 'n': int(len(d)), 'cell_ns': round(cell * NS, 1)}

# --- per-block cell time across the read
seen = {}
speed = []
for b in rep:
    if b['addr'] < 0: continue
    speed.append([round((b['start_tick'] - rep[0]['start_tick']) / SR, 3), round(b['cell_ticks'] * NS, 1),
                  b['source']])
# --- block 1 payload
orig = open('/home/claude/cmp/test2m.bin', 'rb').read()
json.dump({'trace': trace, 'hist': hist, 'speed': speed, 'block1': orig[:512].hex(),
           'ctl': b1['ctl'], 'crc': '%04X' % b1['crc_stored']}, open('/home/claude/viz/data.json', 'w'))
print(trace['span_ns'], len(bits), [g['nib'] for g in groups][:16], hist['n'], len(speed))
