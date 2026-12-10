/*
 * qicflux_t41 - QIC tape flux timestamp capturer for Teensy 4.1 (reference implementation)
 *
 * STATUS: design reference, NOT yet bench-tested.  See docs/BRINGUP.md for the checklist; every
 * register-level assumption that needs confirming on hardware is marked "VERIFY".
 *
 * Principle
 *   FLUX input (pin 10) -> QuadTimer1 channel 0 input capture, both edges, counter clocked by the
 *   150 MHz IPG bus clock (6.67 ns resolution).  Each capture raises a DMA request; eDMA copies the
 *   16-bit CAPT register into a 256 KB ring in OCRAM.  The CPU never touches individual edges.
 *   loop() streams the ring to the host over USB high-speed serial as PKT_CAPT16 packets and emits a
 *   PKT_BEACON every 200 us carrying (edges DMA'd so far, 64-bit CPU cycle count, live 16-bit timer)
 *   so the host can unwrap the 16-bit counter exactly across any signal gap.
 *   Low-rate auxiliary signals (stepper phases, hole sensor, write gate...) are timestamped by
 *   pin-change interrupts using the CPU cycle counter (PKT_AUX).
 *
 * Throughput: QIC-525 peak 2.4 M edges/s (preamble) -> 4.8 MB/s; data ~1.5 M edges/s -> 3 MB/s.
 *
 * Wire protocol (identical to the QFX file body; the host tool just prepends a JSON header):
 *   packet = 0xA5, type, u16 LE length, payload
 *   0x04 TEXT     utf-8
 *   0x05 OVERRUN  u32 edges lost
 *   0x07 CAPT16   u16[] raw capture values
 *   0x08 BEACON   u32 edges_total, u64 cpu_cycles, u16 timer_count
 *   0x02 AUX      { u32 cyc_lo, u32 cyc_hi, u32 pin_state }[]
 * Host commands (single chars on the serial port): 'S' start, 'X' stop, 'I' info.
 */
#include <Arduino.h>
#include <DMAChannel.h>

// ------------------------------------------------------------------ pins
static const int PIN_FLUX = 10;     // GPIO_B0_00, ALT1 = QTIMER1_TIMER0 (VERIFY against RT1060 RM pin mux)
static const int PIN_LED = 13;      // NB: pin 13 is the LED - do not use it as an input
// Auxiliary inputs (bit n of the AUX state word = AUX_PINS[n]).  Suggested wiring in docs/HARDWARE.md
static const uint8_t AUX_PINS[] = {2, 3, 4, 5, 6, 7, 8, 9};
static const int N_AUX = sizeof(AUX_PINS);

// ------------------------------------------------------------------ ring buffer
// eDMA CITER is 15 bits (max 32767 transfers per major loop), so the ring is built from
// NSEG scatter-gather segments of SEG_N entries that chain into a cycle.
#define SEG_N   16384u
#define NSEG    8u
#define RING_N  (SEG_N * NSEG)                 // 131072 edges = 256 KB = ~55 ms at peak rate
DMAMEM static uint16_t ring[RING_N] __attribute__((aligned(32)));

static DMAChannel dma;
static DMASetting seg[NSEG];
static volatile uint32_t ring_laps = 0;        // incremented when the last segment completes

static uint64_t sent_total = 0;                // edges already sent to host
static bool running = false;

// ------------------------------------------------------------------ 64-bit cycle counter
static uint32_t cyc_hi = 0, cyc_last = 0;
static inline uint64_t cycles64() {
  uint32_t c = ARM_DWT_CYCCNT;
  if (c < cyc_last) cyc_hi++;
  cyc_last = c;
  return ((uint64_t)cyc_hi << 32) | c;
}

// ------------------------------------------------------------------ aux event ring
struct AuxEv { uint32_t lo, hi, st; };
#define AUX_N 1024
static volatile AuxEv aux_ring[AUX_N];
static volatile uint32_t aux_w = 0;
static uint32_t aux_r = 0;

static void aux_isr() {
  uint32_t st = 0;
  for (int i = 0; i < N_AUX; i++) st |= (uint32_t)digitalReadFast(AUX_PINS[i]) << i;
  uint64_t c = cycles64();          // ISR and loop() both extend; wraps every 7 s so this is safe
  uint32_t w = aux_w;
  aux_ring[w % AUX_N].lo = (uint32_t)c;
  aux_ring[w % AUX_N].hi = (uint32_t)(c >> 32);
  aux_ring[w % AUX_N].st = st;
  aux_w = w + 1;
}

// ------------------------------------------------------------------ packet helpers
static void pkt(uint8_t type, const void *p, uint16_t n) {
  uint8_t h[4] = {0xA5, type, (uint8_t)(n & 0xFF), (uint8_t)(n >> 8)};
  Serial.write(h, 4);
  if (n) Serial.write((const uint8_t *)p, n);
}
static void text(const char *s) { pkt(0x04, s, strlen(s)); }

// ------------------------------------------------------------------ DMA
static void dma_lap_isr() {
  dma.clearInterrupt();
  ring_laps++;
  asm volatile("dsb");
}

static uint64_t edges_total() {
  // Position of the next DMA write, from the live destination address of the active TCD.
  uint32_t l1, l2, daddr;
  do {
    l1 = ring_laps;
    daddr = (uint32_t)dma.TCD->DADDR;
    l2 = ring_laps;
  } while (l1 != l2);
  uint32_t pos = (daddr - (uint32_t)ring) / 2;
  if (pos >= RING_N) pos = 0;           // DADDR may point one past the end just at a segment switch
  return (uint64_t)l1 * RING_N + pos;
}

static void setup_dma() {
  for (unsigned i = 0; i < NSEG; i++) {
    seg[i].source(IMXRT_TMR1.CH[0].CAPT);                  // 16-bit read
    seg[i].destinationBuffer(&ring[i * SEG_N], SEG_N * 2);
    seg[i].replaceSettingsOnCompletion(seg[(i + 1) % NSEG]);
    if (i == NSEG - 1) seg[i].interruptAtCompletion();
  }
  dma.begin(true);
  dma = seg[0];
  dma.attachInterrupt(dma_lap_isr);
  dma.triggerAtHardwareEvent(DMAMUX_SOURCE_QTIMER1_READ0);  // capture-read request (VERIFY name)
  dma.enable();
}

// ------------------------------------------------------------------ QuadTimer capture
static void setup_qtimer() {
  CCM_CCGR6 |= CCM_CCGR6_QTIMER1(CCM_CCGR_ON);
  // pad: ALT1 = QTIMER1_TIMER0, hysteresis on, 100k pull-down keeps an unconnected input quiet
  IOMUXC_SW_MUX_CTL_PAD_GPIO_B0_00 = 1;
  IOMUXC_SW_PAD_CTL_PAD_GPIO_B0_00 = IOMUXC_PAD_HYS | IOMUXC_PAD_PKE | IOMUXC_PAD_PUE | IOMUXC_PAD_PUS(0);
  // QTIMER1 TIMER0 input from the IOMUX pad, not XBAR (GPR6 bit 0)          VERIFY bit position
  IOMUXC_GPR_GPR6 &= ~(1u << 0);

  IMXRT_TMR_CH_t &ch = IMXRT_TMR1.CH[0];
  ch.CTRL = 0;                                // stop
  ch.SCTRL = 0;
  ch.CSCTRL = 0;
  ch.LOAD = 0;
  ch.COMP1 = 0xFFFF;                          // free-run through the full 16-bit range
  ch.CMPLD1 = 0xFFFF;
  ch.CNTR = 0;
  ch.FILT = 0;                                // no input filter: we want the raw edge timing
  // capture on both edges; IEF set on each capture; DMA request on IEF
  ch.SCTRL = TMR_SCTRL_CAPTURE_MODE(3);
  ch.DMA = TMR_DMA_IEFDE;                     // VERIFY: DMA read of CAPT must clear IEF
  // count mode 1 = rising edges of primary source; PCS 8 = IP bus clock /1 (150 MHz);
  // SCS 0 = secondary (capture) input is counter input pin 0
  ch.CTRL = TMR_CTRL_CM(1) | TMR_CTRL_PCS(8) | TMR_CTRL_SCS(0);
}

// ------------------------------------------------------------------ start / stop
static uint32_t last_beacon_cyc = 0;

static void beacon() {
  uint16_t cnt = IMXRT_TMR1.CH[0].CNTR;       // 1) live counter
  uint64_t cyc = cycles64();                  // 2) CPU time
  uint64_t e = edges_total();                 // 3) DMA progress (read last: see host resolver)
  uint8_t p[14];
  uint32_t e32 = (uint32_t)e;
  memcpy(p, &e32, 4);
  memcpy(p + 4, &cyc, 8);
  memcpy(p + 12, &cnt, 2);
  pkt(0x08, p, 14);
}

static void start_capture() {
  sent_total = edges_total();
  aux_r = aux_w;
  running = true;
  char buf[160];
  snprintf(buf, sizeof buf, "qicflux_t41 start tick_hz=%lu cpu_hz=%lu ring=%u", (unsigned long)F_BUS_ACTUAL,
           (unsigned long)F_CPU_ACTUAL, (unsigned)RING_N);
  text(buf);
  // Host needs the first beacon BEFORE the first edge it receives (see _resolve_capt16)
  beacon();
}

// ------------------------------------------------------------------ arduino
void setup() {
  pinMode(PIN_LED, OUTPUT);
  ARM_DEMCR |= ARM_DEMCR_TRCENA;
  ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
  for (int i = 0; i < N_AUX; i++) {
    pinMode(AUX_PINS[i], INPUT_PULLDOWN);
    attachInterrupt(digitalPinToInterrupt(AUX_PINS[i]), aux_isr, CHANGE);
  }
  Serial.begin(0);                            // USB: baud is ignored
  setup_dma();
  setup_qtimer();
}

void loop() {
  // ---- host commands
  while (Serial.available()) {
    int c = Serial.read();
    if (c == 'S') start_capture();
    else if (c == 'X') { running = false; text("stop"); }
    else if (c == 'I') {
      char buf[160];
      snprintf(buf, sizeof buf, "qicflux_t41 edges=%llu sent=%llu laps=%lu", edges_total(), sent_total,
               (unsigned long)ring_laps);
      text(buf);
    }
  }
  if (!running) { cycles64(); return; }
  digitalWriteFast(PIN_LED, (millis() >> 8) & 1);

  // ---- beacons every ~200 us (30000 ticks < 65536 wrap)
  uint32_t now = ARM_DWT_CYCCNT;
  if ((uint32_t)(now - last_beacon_cyc) >= F_CPU_ACTUAL / 5000) {
    last_beacon_cyc = now;
    beacon();
  }

  // ---- stream new captures
  uint64_t have = edges_total();
  if (have - sent_total > RING_N - 1024) {      // host too slow: ring overwritten
    uint32_t lost = (uint32_t)(have - sent_total - (RING_N / 2));
    pkt(0x05, &lost, 4);
    sent_total += lost;
    beacon();                                   // re-anchor timing after the hole
  }
  while (sent_total < have) {
    uint32_t pos = (uint32_t)(sent_total % RING_N);
    uint32_t n = (uint32_t)min<uint64_t>(have - sent_total, RING_N - pos);   // contiguous part
    n = min<uint32_t>(n, 16384);                                             // <= 32 KB per packet
    if ((uint32_t)Serial.availableForWrite() < 2 * n + 64 && n > 256) n = 256;
    pkt(0x07, &ring[pos], (uint16_t)(2 * n));
    sent_total += n;
    if ((uint32_t)(ARM_DWT_CYCCNT - last_beacon_cyc) >= F_CPU_ACTUAL / 5000) break;  // keep beacons on time
  }

  // ---- aux events
  uint32_t w = aux_w;
  if (w != aux_r) {
    AuxEv tmp[64];
    uint32_t n = 0;
    while (aux_r != w && n < 64) {
      tmp[n].lo = aux_ring[aux_r % AUX_N].lo;
      tmp[n].hi = aux_ring[aux_r % AUX_N].hi;
      tmp[n].st = aux_ring[aux_r % AUX_N].st;
      aux_r++;
      n++;
    }
    pkt(0x02, tmp, n * sizeof(AuxEv));
  }
}
