# Half-duplex timing audit, v2 transfer attempt 2 (2026-12-01)

Hardware evidence. Receiver is the enrolled board (AVR serial ...0134), Gateway the enrolled Gateway.
Logs next to this file:
`20261201T040021Z-v2-attempt2.log` (Sender trace) and
`20261201T040021Z-v2-attempt2-receiver-fsm.log` (read-only UPDI poll of the Receiver FSM).
Nothing was written to either board during the run.

## How each number was obtained

| Source | Method | Resolution |
|---|---|---|
| Receiver | `lds8` of ReceiverContext state, phase, pages_done, operation and PORTD.IN, polled continuously over UPDI | about 25 ms per sample |
| Gateway | host timestamps of the Gateway's `GET` (chunk read) and `PAGE` frames | a few ms; the Gateway emits `GET` right before it transmits a fragment |

The production images have debug logging off. No debug build was flashed, so there is no
Gateway TxDone timestamp. TxDone is derived from the ACK window (see below), not read.

## Measured, 99 pages (session 8, pages 0-98)

| Interval | min | median | max |
|---|---|---|---|
| Receiver: checkpoint start to PageAck TX start (EEPROM commit plus readback) | 2.555 s | 2.575 s | 2.594 s |
| Receiver: PageAck TX (SendingReply to WaitRound) | 0.050 s | 0.051 s | 0.052 s |
| Receiver: SD write, sync, readback, CRC | under one sample, 0.026 s | | |
| Receiver: window ACK of fragments 1 to 3, reply delay / TX | 0.025 / 0.025 s | 0.103 / 0.051 s | 0.129 / 0.052 s |
| Gateway: GET of fragment 4 to retry GET of fragment 4 | 2.567 s | 2.569 s | 2.574 s |
| Gateway: GET to GET between fragments of one page | 0.623 s | 0.733 s | 0.738 s |
| Gateway: `ack_ms` of the retry (PAGE frame) | 56 ms | 61 ms | 69 ms |
| Page cycle (PAGE to PAGE) | 5.39 s | 5.39 s | 5.41 s |

Last fragment TxDone to PageAck fully received: about 2.63 s (Gateway side) and 2.61 to 2.70 s
(Receiver side sum of the rows above). The two sources agree.

## Why every page consumed one retry

1. The Receiver commits each page by writing the journal slot to EEPROM one byte at a time
   (`WriteEepromVerified`, command `EEERWR`, interrupts off per byte, about 233 bytes).
   That takes 2.555 to 2.594 s on every page. It is deterministic.
2. The Sender waits `kTimingAckWindowMs` = 2000 ms after the last fragment. The PageAck is sent
   about 2.6 s after the fragment, so the first ACK window always expires. The Gateway then
   re-reads and retransmits the last fragment (the repeated `GET` offset on 99 of 99 pages) and
   the retry counter goes up by one. `page_retries = 1` is then used up.
3. The original PageAck is still in flight. The Sender finishes the retry transmission about
   0.57 s after its retry `GET`, which is 5 to 20 ms before the Receiver starts the PageAck.
   The Sender hears it only because of that 5 to 20 ms. `ack_ms` is 56 to 69 ms, of which about
   51 ms is the ACK airtime.
4. If the ACK starts before the Sender is listening, it is lost and the page fails with
   `retries-exhausted`. That happened at page 57 (attempt 1) and page 99 (attempt 2); the
   Receiver had already committed that page (pages_done 99 while the Sender reported 98).

This is not RF loss. It is a fixed Receiver latency above the fixed ACK window, and success
depended on a margin of a few milliseconds.

## Receiver RX restoration before the next page

After the PageAck the Receiver is back in WaitRound within 0.05 s. The next fragment arrives
0.56 to 0.63 s later. Receiver RX was restored with more than 0.5 s to spare on every page.

## Derived constants (hardware bound)

| Quantity | Value |
|---|---|
| Worst observed TxDone to PageAck end | 2.70 s |
| Hard bound from the EEPROM driver poll cap (12 ms per byte, about 234 bytes) plus SD and ACK | 2.93 s |
| Minimum safe fixed ACK window (worst observed plus turnaround 50 ms plus margin 20 ms) | 2.77 s |
| Chosen `ack_window_ms` | 3000 ms (covers the hard bound) |
| Turnaround guard | unchanged, 50 ms |

With a 3000 ms window the PageAck (arrives at about 2.63 s) falls inside the first window, so the
expected retry delta per page is 0 and `ack_ms` is about the full commit time.
