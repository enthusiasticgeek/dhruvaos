# Media HAL: audio, display and camera contracts (design, 2026-12-31)

Status: design; step 1 (DMA claims) and step 2 (audio input) written
2026-12-31. Prompted by the INMP441 microphone (docs/TODO.md,
"Microphone input") and the user's note: rethink display and camera
contracts, decide where DMA and FIFOs belong, keep the RTOS rules, and stay
portable to other boards.

## What exists, and what is wrong with it

| Piece | Today | Problem |
|---|---|---|
| hal/display.vani | `display_mode_open/get/release`; `display_mode_get(0)` hands the UI the framebuffer's raw address and the UI writes pixels itself | Portable code assumes a linear, CPU-addressable framebuffer. Most other boards' displays (SPI/parallel LCD panels such as ST7789 or ILI9341) have none: they need "send this rectangle". Every pixel is an uncached store into GPU memory (slow on the ARM1176), there is no "frame done" event, and nothing prevents tearing. |
| hal/audio.vani (out) | `audio_out_write/service`: the caller tops up a ring and polls `audio_out_service` every 4 ms | Works, but it wakes 250 times a second whether or not a buffer finished. The hardware already knows when one finished. |
| DMA | No contract. drivers/uart and drivers/audio/bcm2835_pwm.vani each program the BCM2835 DMA controller directly; `ao_pick_channel` takes "the highest granted channel except the UART's" | A second audio driver written the same way picks the SAME channel as audio out: a latent collision, and it gets worse with display and camera DMA. Ring setup, channel reset and position reading are copied per driver. |
| Camera | None (CSI-2 out of scope on the Pi 1 B since 2026-12-18) | No contract to write a driver against when hardware arrives. |

## Principles

1. **Contracts never say DMA, FIFO, mailbox or register.** They say what
   portable code needs: formats, buffers, events, counters. A board
   implements them with DMA, interrupts plus a FIFO, a PIO block, or (in
   QEMU) a synthetic source. That is what keeps the layers portable
   (docs/ARCHITECTURE.md rule 3).
2. **One stream shape for every media device: a buffer queue.** The same
   model works for audio in, audio out, camera and display presentation,
   and is what proven RTOS media APIs use (Zephyr's I2S and video APIs,
   V4L2's queue/dequeue):
   - The driver owns a fixed set of N buffers, allocated once at open from
     the device-shared pool and never freed (the never-free heap rule).
   - Each buffer belongs to exactly one side at a time: the application,
     or the driver/hardware. Ownership passes only through `*_dequeue`
     and `*_queue`. Nobody shares a buffer, so the data path needs no lock.
   - `*_dequeue(timeout)` blocks in an event wait. The completion
     interrupt (or the driver's tick for polled hardware) wakes it, so there
     is one wakeup per block (20 ms of audio, one frame), not a polling
     loop.
   - Every loss is counted and the policy is part of the contract: audio
     in overwrites the oldest block (the microphone cannot be paused),
     audio out plays silence, camera drops the new frame when no buffer is
     free, display presents the latest.
3. **Software FIFOs where the unit is small; buffer queues where it is
   big.** Bytes and events (UART, HID keys, BLE notifications) keep their
   single-producer/single-consumer rings, ISR to task. Media moves in
   blocks: per-sample FIFOs would cost a wakeup or a copy per sample.
4. **Hardware FIFOs and DMA tuning stay in the driver.** PCM FIFO
   thresholds, DREQ and panic levels, and AXI priority are board facts.
5. **Bounded interference (RTOS).** Media runs in the best-effort or soft
   real-time band. ISR work is a few stores and a wake, with a WCET budget
   like every ISR. Bus bandwidth is a shared resource on the Pi 1: USB
   (WiFi, Bluetooth) is the most sensitive DMA client. Bulk media DMA
   (display copies, camera frames) runs at a low AXI priority with a cap on
   bytes per second, so it cannot add latency to USB or to audio.
6. **Cache correctness is in the contract.** A buffer the CPU processes
   (filtering, encoding) is cached and synced explicitly:
   `dma_sync_for_cpu` after the device wrote it, `dma_sync_for_device`
   before the device reads it. Buffers are cache-line aligned and a whole
   number of lines, so an invalidate never discards a neighbour's data.
   Descriptor rings and control blocks use the never-cached pool.
7. **Capabilities, not assumptions.** Portable code asks what the device
   can do (`*_caps`): rates, formats, sizes, vsync, whether a CPU-mapped
   framebuffer exists. It does not assume.
8. **Every contract has a QEMU backend** with a known synthetic signal, so
   the portable path is tested in the suite (as audio out already is).

## The DMA engine: a board-internal contract

`kernel/drivers/dma/` gets a small engine layer that the board's drivers
use. Portable code never sees it; another board implements its own.

```text
dmaeng_claim(owner: Str, need: u32) -> i64       channel, or -1; owner shown by `dma`
dmaeng_release(ch: i64) -> i64
dmaeng_cyclic(ch, dreq, dev_bus_addr, dir, bufs, nbuf, buf_bytes) -> i64
                                               a ring of control blocks, plays forever
dmaeng_position(ch: i64) -> i64                  block the engine is in now (CONBLK_AD)
dmaeng_copy2d(ch, src, dst, w_bytes, rows, src_stride, dst_stride) -> i64
                                               display copies, low priority
dmaeng_on_block(ch: i64, ev: u32) -> i64         completion interrupt sets event flag ev
dmaeng_stop(ch: i64) -> i64                      pause, reset, wait for idle (bounded)
```

- The claim table ends the collision: UART, audio out, audio in and display
  each hold a named channel, and the `dma` command lists who owns what.
  Need flags: "2D" (BCM2835: full channels 0-6 only; the lite channels'
  2D support is still to be checked against the datasheet), "lite OK".
- Interrupt on block completion (control block `INTEN`) replaces polling,
  routed through the existing IRQ dispatch with a WCET budget.
- The PWM audio driver and the UART TX DMA move onto it first, so the
  layer is proven by code that already works before new drivers use it.

## Audio

`hal/audio.vani` keeps `audio_out_*` and gains a capture side of the same
shape. The output also moves onto the buffer queue later; the current
write/service calls stay until then.

```text
audio_in_caps(field: i64) -> i64          rates, channels, bits, block frames, ring ms, FIFO overflows
audio_in_open(rate: u32) -> i64           0 ok, -1 rate, -2 no DMA, -3 pins driven as GPIO
audio_in_read(dst, off, frames) -> i64    copy out what is ready (signed 32-bit, left-justified)
audio_in_avail() -> i64
audio_in_close() -> i64
audio_in_overruns() -> u32                frames the ring wrapped over before they were read
audio_in_rate() -> u32
```

Built 2026-12-31 as copy-out reads rather than dequeue/queue. Audio is
64 KB/s at 16 kHz, so a copy costs nothing worth saving. The PCM DMA ring
is cyclic and cannot be paused, so handing a block to the application
would only let the hardware overwrite it while it is held. Zero-copy
dequeue/queue stays the shape for camera frames and display presents,
where a copy does cost. The reader polls for now (the capture task sleeps
until a datagram's worth is ready); a block-completion interrupt and an
`audio_in_wait(timeout)` come with the DMA engine's interrupt support.

Pi 1 B: drivers/audio/bcm2835_pcm.vani. The PCM block is clock and frame
master, with RX DMA on DREQ 3 into a cyclic ring of 32 blocks of 512 frames
(64 KB, about 1 s at 16 kHz) in the never-cached pool. It drops the
INMP441's start-up zeros (8 blocks) and holds GPIO 28-30, which the `gpio`
command then refuses. The QEMU backend gives a 440 Hz tone at -40 dBFS,
paced by the clock.

Above the contract (portable, services/): DC blocking, gain to 16-bit,
level meter, WAV recording, and the capture task that streams to the PC
over UDP (IPv4 and IPv6).

## Display

The application draws into a back buffer in ordinary cached RAM, which is
fast. It then asks the driver to present the rectangles it changed.

```text
display_caps(field: i64) -> i64              native w/h, formats, has_vsync, has_linear_fb
display_open(w: i64, h: i64, fmt: i64) -> i64
display_surface(field: i64) -> i64           back buffer: address, w, h, stride (cached RAM)
display_present(x: i64, y: i64, w: i64, h: i64) -> i64   queue a damaged rectangle; never blocks
display_wait(timeout_ms: u32) -> i64         until queued presents are on screen
display_close() -> i64
display_stats(field: i64) -> i64             presents, bytes moved, worst present time
```

- Pi 1 B: present = `dma_sync_for_device` on the rectangle, then
  `dmaeng_copy2d` into the VideoCore framebuffer at low priority, or a
  word-wise CPU copy as the first step. The firmware's virtual offset can
  later give page flipping and vsync.
- An SPI panel on another board: present = set the panel's window, then
  SPI DMA of the rectangle. The same UI code runs unchanged.
- The console and UI stop touching the framebuffer address.
  `display_mode_get(0)` stays only inside drivers/ during the migration,
  and `layer_deps` then forbids it in portable code.
- Bounded work: a present is queued and the DMA does the copy, so the UI
  task's CPU time per frame no longer grows with the number of pixels
  drawn.

## Camera

Defined now, implemented when hardware exists. The shape is the same:

```text
camera_caps(field: i64) -> i64               formats (JPEG, YUV422, RGB565), sizes
camera_open(w: i64, h: i64, fmt: i64, nbuf: i64) -> i64
camera_capture() -> i64                      one still (the voice-assistant case)
camera_dequeue(timeout_ms: u32) -> i64       a filled frame buffer (bytes used in the header)
camera_queue(buf: i64) -> i64
camera_close() -> i64
camera_drops() -> u32
```

### MIPI CSI-2 on the Pi 1 B (assessed 2027-01-01, DEFERRED)

**Decision (user, 2027-01-01): no camera implementation on the Pi 1 B. It
comes later, on more capable hardware; this hardware is for voice and
audio.** Kept below is the assessment, so the work can restart from here:
CSI-2 on this board is feasible but hard. The Unicam registers are
undocumented (the Linux driver is the only reference), the receiver needs
firmware mailbox power and clocks, there is no QEMU model, sensor bring-up
takes hundreds of I2C writes, the ISP and JPEG encoding are software (an
estimated 1-3 s per 640x480 still on the ARM1176), and full-resolution raw
frames exceed the 1 MB DMA pool. An SPI camera with an on-board JPEG
encoder would be the low-risk option here if a camera is ever wanted on
this board.


The 2026-12-18 cut assumed a camera needs the closed VideoCore ISP. It does
not. The BCM2835's CSI-2 receiver (Unicam, CAM1) can be driven from the
ARM, as Linux's upstream `bcm2835-unicam` driver does. A raw-output sensor
streams Bayer frames through it into memory by DMA; everything after that
is our own software.

Wiring (official rev 2.0 schematic RPI00022, sheet 4, connector S5, 15-pin
FFC): two data lanes plus the clock lane (CAM1), pin 11 CAM_GPIO = GPIO 21
(the module's power enable), pin 12 CAM_CLK = GPIO 5 (the module LED on
the v1 camera), pin 13 SCL0 = GPIO 1, pin 14 SDA0 = GPIO 0 (I2C0, 1.6 k
pull-ups on the board), pin 15 +3.3 V. The camera modules carry their own
clock oscillator.

Layers. Each piece is portable except the two board drivers:

```text
services/camera      `camera` command; stills to a file or the network
  camera ISP         debayer, black level, white balance, gamma, scaling (portable)
  JPEG encoder       baseline JPEG (portable; a kosh package if none exists)
hal/camera.vani      camera_caps / camera_open / camera_capture / camera_dequeue /
                     camera_queue / camera_close / camera_drops (raw Bayer or YUV frames)
  sensor driver      OV5647 (Pi Camera v1), IMX219 (v2): register tables over hal/i2c
  CSI-2 receiver     drivers/camera/bcm2835_unicam.vani: lanes, data type (RAW10),
                     image buffer, line/frame interrupts, firmware power domain + clock
hal/i2c.vani         the sensor's control bus (BSC0 on GPIO 0/1)
```

- **Frames:** buffer queue, zero-copy. The receiver writes into buffers from
  the device-shared pool, and the ISP reads them. One 2592x1944 RAW10 frame
  is 6.3 MB, so stills use binned or cropped modes (640x480 or 1296x972)
  unless the memory map grants more.
- **Cost on a 700 MHz ARM1176** (to be measured): a software debayer plus
  a JPEG encode of a 640x480 still is expected to take well under a second.
  That's enough for "a still every few seconds". A continuous video stream
  stays out, since the 2026-12-18 reasons still hold (WiFi and USB load).
- **RTOS bounds:** capture runs in the best-effort band. The receiver's
  interrupts are a few stores and a wake, with WCET budgets. ISP and JPEG
  work is chunked by rows so a still never holds the CPU in one long burst.
- **QEMU** models no Unicam, so the QEMU backend produces synthetic Bayer
  frames (colour bars and a gradient). The ISP, the JPEG encoder and the
  whole path above the contract are then checked exactly: colours,
  dimensions, and a JPEG that a standard decoder on the PC reads back.
- **Facts still to verify before the driver is written:** the Unicam
  register map and programming sequence (Linux `bcm2835-unicam.c`), the
  firmware mailbox power domain and clocks it needs, and the OV5647 / IMX219
  register tables (Linux `ov5647.c`, `imx219.c`).

Other options, behind the same contract:
- An SPI camera module with an on-board JPEG encoder (OV2640-based): no
  ISP work at all.
- A later board with its own CSI-2 receiver.
- A USB UVC webcam: possible, but its isochronous bandwidth competes with
  WiFi on the Pi 1 B's one USB controller. Not recommended.

## Order of work

1. DMA engine layer and channel claims; PWM audio and UART TX moved onto
   it. This fixes the latent channel collision. The QEMU suite and the
   real board must still play audio and run DMA UART.
2. `audio_in_*` contract, Pi 1 B PCM driver, QEMU backend; `audio mic`,
   `audio rec`, `audio stream` (UDP, IPv4 and IPv6); tests and tutorial.
   The real recording waits for the user to wire the microphone.
3. Display: `display_surface` and `display_present` with a cached back
   buffer; the UI and console migrated; CPU copy first, DMA 2D second;
   `layer_deps` forbids the raw address in portable code.
4. Audio out moved onto the buffer queue (completion interrupt, no 4 ms
   polling).
5. Camera: deferred to more capable hardware (decision 2027-01-01); the
   contract shape above stands for when it returns.
