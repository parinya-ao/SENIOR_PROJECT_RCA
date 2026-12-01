# Physical LoRa FOTA campaign

## Original Receiver baseline

The completed provisioning readback verified the enrolled Receiver’s bootloader and A v1. The canonical digest of its artifact manifest was `a0d295f880cf63a0f1ee4425e8883f057033eb1ca3dfafb940b4b467456ad8fc`. The first-boot probe read Idle with `millis()` advancing 5,990 ms over 6,002 ms. LED1 edges at 1.66 s, 3.66 s, and 5.67 s gave intervals of 2,000 and 2,010 ms. The Sender verified the enrolled Gateway as `READY` before the approved v2 transfer. [Cold boot journal samples](20261201-cold-boot-journal-and-sd-failure-record.txt) · [Sender trace](20261201T061204Z-v2-diag-nopoll-sender.log)

The complete EEPROM read after the failed transfer and before reset showed all 248 header, payload, and CRC bytes identical. The CRC16 was `0x0256`. The active marker was `0xA5`, the spare marker was `0xFF`, and the active application was v1. Zero durable pages and the unchanged journal show that the write failed before the first checkpoint. This confirms cold-slot preparation. The 1,000 ms checkpoint deadline still needs a successful physical page 0 acknowledgement. [Receiver snapshot](20261201T061204Z-v2-diag-nopoll-receiver-raw.json)

## Session `0x0000000D`

The Gateway accepted START at 214.855 s and received an authenticated page error at 217.636 s. The Receiver was in `Error`, phase `Writing`, after four attempts at zero-based page 0. The operation was `SdWrite`, with deadline 276,067 ms and no writes left. The staging deadline was 299,058 ms. Sync, readback, checkpoint, install, and boot handoff were unreached. The image was 78,780 bytes, with 154 pages. [Sender trace](20261201T061204Z-v2-diag-nopoll-sender.log) · [Receiver snapshot](20261201T061204Z-v2-diag-nopoll-receiver-raw.json)

| End of streak | Command | Sector | Boundary | Observed value |
|---|---|---:|---|---|
| First | `CMD24` | 129,024 | Write data response after accepted `R1=0x00` | `0xFF`, no data-response token sampled |
| Last | `CMD24` | 129,024 | Command R1 | `0xFF`, no R1 received |

After the error, `PORTMUX.SPIROUTEA=0x00` routed SPI1 to PC0–PC3. SPI1 was enabled in host mode and mode 0 (`CTRLA=0x23`, `CTRLB=0x04`). SPI0 was disabled. SD CS (PC3) and LoRa CS (PD0) were high, SCK (PC2) sampled low, and the active-low SD enable (PD6) was asserted. These are post-error register and pin snapshots. The SPI waveform and card supply at the instant of failure were unobserved. [Frozen SPI registers](20261201-session0d-frozen-spi-registers.json)

## CMD24 timing correction

The SD Association’s SPI write timing requires at least one byte of clocks between the write command’s R1 and the data block (`N_WR`, Table 7-7). Commit `a678d8a` adds one `0xFF` transfer with SD CS asserted. The focused regression drove the production `disk_write` boundary against the SPI card model. The original driver emitted `R1 00 → FE → DATA` and failed. The fixed driver emitted `R1 00 → FF → FE → DATA` and passed, with the complete 512-byte payload received. The Receiver ELF also contains the added `0xFF` transfer immediately before `0xFE`. The physical test uses durable page acknowledgements to establish that the board progressed past the write. [SD Physical Layer Specification, §7.5](https://gaoyichao.com/Xiaotu/resource/refs/sd_part1_v2.00_2006.pdf#page=165) · [Focused red–green trace](20261201-cmd24-nwr-focused-red-green.log) · [Receiver disassembly](20261201-cmd24-avr-sequence.log)

## Fixed Receiver baseline

The digest-gated provisioning verified the fixed Receiver’s BOOT and A v1 flash and the SD Golden contents. All 19 offline gate steps passed, including authentication, recovery, and anti-rollback tests. The cold-start journal samples showed matching headers and trailers with markers `0xA5` and `0xFF`, and a clear breadcrumb. The approved v2 image is 78,790 bytes, 154 pages, and CRC32 `38687983`. [Provisioning readback](20261201-nwr-provisioning-readback.txt) · [Cold-start journal](20261201-nwr-build-cold-boot-journal.txt)

The first fixed-build run lost its Gateway monitor at 87.300 s, after requesting sealing chunk 254 of 616. It had no LoRa session and had not reached START. The same approved image was retried after the enrolled Gateway reported `READY` again. [Sealing interruption](20261201T063648Z-v2-nwr-nopoll-sender.log) · [v2 retry](20261201T063931Z-v2-nwr-nopoll-retry-sender.log)

Session `0x0000000E` completed sealing and accepted START at 215.398 s. Zero-based page 0 reached a durable acknowledgement at 218.846 s, with 512 bytes durable, `ack_ms=667`, and zero retries. A durable acknowledgement follows successful SD write, sync, readback, and the deadline-gated journal checkpoint and readback. This directly verifies the cold-checkpoint deadline on hardware. The 667 ms figure is the Gateway’s acknowledgement latency and includes other work in the exchange. [v2 retry](20261201T063931Z-v2-nwr-nopoll-retry-sender.log)

Zero-based page 43, the previous failure point, reached a durable acknowledgement at 347.611 s. The trace showed 44 of 154 pages, 22,528 bytes durable, `ack_ms=203`, and zero retries. [v2 retry](20261201T063931Z-v2-nwr-nopoll-retry-sender.log)

## Physical installation results

### A v1 → B v2

At 663.229 s the Gateway reported 149/154 pages and 76,288 durable bytes. At 680.295 s it acknowledged all 154 pages and 78,790 durable bytes. INSTALL began at 680.345 s and the matching authenticated `VERIFIED` result arrived at 770.292 s for session `0x0000000E`, version 2, and CRC32 `38687983`. Sender exited zero. Across all pages the acknowledgement latency was 193–686 ms with a 203 ms median. The Gateway recorded one retry while the second fragment of page 96 was being transferred. The page was subsequently durable. [Sender trace](20261201T063931Z-v2-nwr-nopoll-retry-sender.log)

The Receiver booted into Idle with a valid active v2 journal, matching session and CRC32, and a clear post-boot SD breadcrumb. Read-only GPIO measurements after the exchange showed 194.10–203.76 ms LED edge intervals. The Receiver probe was closed before v3. This is the first verified physical installation. [Receiver handoff](20261201-v2-installed-receiver.json)

### B v2 → A v3

Session `0x0000000F` accepted START at 215.184 s. The durable acknowledgements for zero-based pages 0 and 43 took 641 ms and 210 ms. The Gateway reached 149/154 at 670.793 s and 154/154 at 687.899 s, with all 78,790 bytes durable. INSTALL began at 687.948 s. The authenticated `VERIFIED` result arrived at 778.565 s and matched session `0x0000000F`, version 3, and CRC32 `015A1F0D`. Sender exited zero. Acknowledgement latencies were 199–712 ms with a 209 ms median. Four Gateway retries recovered. [Sender trace](20261201T065400Z-v3-nwr-nopoll-sender.log)

The Receiver booted into Idle with a valid active v3 journal, matching session and CRC32, and a clear post-boot SD breadcrumb. LED edge intervals were 2,004.36 ms and 2,007.71 ms. The Receiver probe was closed before v4. This is the second verified physical installation. [Receiver handoff](20261201-v3-installed-receiver.json)

### A v3 → B v4

The approved digest was `78799d74ba2eb9190d36dee177eb2af415ad19735793ceed25d3aff684f00774` (dry run: [v4 dry run](20261201-v4-dry-run.log)). Session `0x00000010` accepted START at 214.979 s. The durable acknowledgements for zero-based pages 0 and 43 took 642 ms and 209 ms. The Gateway reached 149/154 at 662.918 s and 154/154 at 680.017 s, with all 78,790 bytes durable, and entered `wait-result` at 680.065 s. The authenticated `VERIFIED` result arrived at 770.605 s and matched session `0x00000010`, size 78,790 bytes, version 4, and CRC32 `39AE3BDB`. Sender exited zero. Acknowledgement latencies were 199–712 ms with a 209 ms median. The Gateway recorded one retry, on the 37th page acknowledgement, and the page was subsequently durable. [Sender trace](20261201T070740Z-v4-nwr-nopoll-sender.log)

The Receiver, probed read-only over UPDI after RF was closed, was in state 0 with no failed state, reset cause `0x00`, an active journal of kind 3 at generation 478 with session `0x10`, version 4, and CRC32 `39AE3BDB`, and an SD failure count of 0. LED edge intervals were 193.51–204.21 ms over nine intervals. The Receiver probe was closed afterwards. This is the third verified physical installation. [Receiver handoff](20261201-v4-installed-receiver.json)

### Campaign verdict

All three ordered LoRa installations passed with 154/154 durable pages, matching authenticated results and the expected LED timing. The three successful exchanges ran without Receiver UPDI polling, manual resets, or UPDI flashing. [Provisioning readback and offline gate](20261201-nwr-provisioning-readback.txt)

The Gateway reported six recovered retries across the three exchanges. Its trace does not identify the per-fragment NACK or timeout reason. The post-boot SD breadcrumbs were clear and all pages reached durable acknowledgement. The electrical SPI waveform was unobserved during RF.
