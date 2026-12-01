# EEPROM checkpoint fix, staging base and SD write failure (2026-12-01)

Receiver: enrolled board (AVR serial ...0134). Gateway: enrolled Gateway (...0126). All transfers ran through
`tools/sender.py` only. The Receiver was never written during a transfer. This note replaces the conclusion of
`20261201-half-duplex-timing.md` (an ACK window of 3000 ms). That window was not needed; see "EEPROM fix".

## Hardware evidence

### Clock and checkpoint root cause (old firmware)
Interrupts were masked for each EEPROM byte program (about 11.0 ms). One pending TCB2 flag stood for many missed
ticks, so `millis()` advanced 281 ms while 2.542 s of wall time passed (ratio 0.111). The 1000 ms checkpoint deadline
never fired, and every checkpoint wrote about 233 bytes. Page cycle 5.39 s, one retry per page.

### EEPROM fix on hardware
Run `20261201T053024Z-v2-nopoll-retry-sender.log`, no UPDI access during the transfer, 43 pages acknowledged:

| Quantity | Old firmware | New firmware |
|---|---|---|
| Retries per page | 1 | 0 (sum over 43 pages) |
| `ack_ms` median | 56 to 69 ms after one retry | 203 ms (min 193, max 687 for the first page) |
| Page cycle | 5.39 s | 2.97 to 2.99 s |

`ack_ms` includes about 51 ms of ACK airtime, so 203 ms is an upper bound on the Receiver's processing latency. The
checkpoint latency alone was not isolated because no clock poller ran. The first page took 687 ms, which matches
58 changed bytes at 11 ms. The target of at most 200 ms for the checkpoint alone is not proven by this run.

### Staging base address is correct
Frozen Receiver after the failures (`20261201-nopoll-v2-receiver-error-sram.txt`):
- `FotaStorage.base_` = 0x03F00000 = 129024 x 512 = `kStorageRawLba` x sector size. It is set only after `Open()` has
  validated the MBR, the 0xDA partition at LBA 129024 and the FAT32 geometry.
- `Staging.base_` = 0 = `kStorageStageBaseOffset`. It is a partition-relative offset, and `FotaStorage` adds the
  absolute base. The value 0 is by design, not an unset field.
- `RawStorage._cached_pos` = 129024 after page 0, so page 0 reached the correct sector and succeeded.

### Failure 1: first checkpoint into a never-programmed journal slot
Run `20261201T051326Z-v2-nopoll-sender.log`. The Receiver stopped in state Error, phase Checkpoint, operation
CheckpointWrite, `write_left` 3 (the SD write had succeeded). The journal had slot 0 = generation 1 and slot 1 =
generation 2 with `pages_done` 1 and CRC c7f353aa, so the save completed. `operation_deadline` 248664 ms
(started 247664), and the next event came at about 250538 ms: the save took about 2.9 s against
`checkpoint_time_ms` 1000. Slot 1 had never been programmed, so almost every byte had to be written.

With accurate time the deadline now fires. Before the fix, the slow clock hid it. The slot is now warm: both slots
hold records, and later saves differ by few bytes.

### Failure 2: SD write fails four times at page 43
Run `20261201T053024Z-v2-nopoll-retry-sender.log`, no UPDI access. Receiver state Error, phase Writing,
`write_left` 0, `RawStorage._write_ok` 0, `_cached_pos` invalid, `disk_state` 0, `card_type` 0x0C (SDHC).
From the last fragment to the error took 0.928 s; a successful page takes 0.331 s. Pages 0 to 42 wrote to sectors
129024 to 129066 without error.
- The poller does not cause it: nothing polled the Receiver in this run.
- The base, range and layout guards are not the cause: they would fail at page 0, not at page 43.
- The exact SD command and response are NOT isolated. Production firmware has no SD trace, and nothing after the
  failure records which of CMD24 response, data response or busy wait failed.

## Host evidence
- Replay of the hardware journal bytes through `SlotStore` (`20261201-journal-replay-test.cpp.txt`, result in
  `20261201-journal-replay-result.txt`): a first checkpoint into a virgin slot programs 248 bytes (2.73 s at 11 ms)
  and the resulting slot 1 equals the hardware slot 1 byte for byte. The next save programs 58 bytes (0.64 s).
- `fota_storage.h` has compile-time asserts for the layout (stage base 0, Golden = slot size, extent = two slots,
  sector and page alignment). `partition_test.cpp` has write-side overflow cases. These pin existing guards and did
  not fail before.

## Not done
- No physical power-loss test (host fault injection only).
- The datasheet sections 10.3.2.3 and 37.8 were not read (download refused). Timings are measured values.
- Supply voltage during an SD write was not measured.
- No A to B to A to B sequence has completed. No version has been installed by FOTA yet.
- The Receiver was reset over UPDI (with OCD_RUN release) twice to leave Error, between transfers, never during one.
