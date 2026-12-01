#ifndef FOTA_SENDER_UPDI_BLOCK_H_
#define FOTA_SENDER_UPDI_BLOCK_H_

#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace fota {

// SRAM mailbox the UPDI host reads and writes directly with REPEAT block
// transfers. The layout is the host protocol;
// third_party/upditerm/block_link.py mirrors it. Each byte has one writer at a
// time: the owner of a *_full flag writes the data first and the flag last, the
// other side clears the flag.
constexpr uint8_t kMailboxMagic = 0xB1U;
constexpr uint16_t kMailboxRxBytes = 255U;
constexpr uint8_t kMailboxTxBytes = 128U;

struct UpdiMailbox {
  uint8_t magic;
  volatile uint8_t mode;     // host: 1 once block mode is on (cleared by reset)
  volatile uint8_t rx_full;  // host sets after filling rx; the MCU clears
  volatile uint8_t tx_full;  // MCU sets after filling tx; the host clears
  volatile uint8_t tx_len;
  volatile uint8_t rx_len;
  uint8_t rx[kMailboxRxBytes];  // guarded by rx_full; the host writes via UPDI
  uint8_t tx[kMailboxTxBytes];  // guarded by tx_full
};

class UpdiBlock {
 public:
  // All state is zero-initialized (.bss); Init() makes the mailbox visible.
  void Init() { box_.magic = kMailboxMagic; }
  UpdiMailbox& mailbox() { return box_; }
  bool Active() const { return box_.mode == 1U; }

  // Next host byte, or -1 when no block is pending. The host never publishes
  // an empty block; a zero length is released without delivering data.
  __attribute__((noinline)) int Get() {
    if (box_.rx_full == 0U) return -1;
    const uint8_t length = box_.rx_len;
    const int byte = length != 0U ? box_.rx[position_++] : -1;
    if (position_ >= length) {
      position_ = 0U;
      box_.rx_full = 0U;
    }
    return byte;
  }

  // Append one byte of the line being built. A newline ends the line and
  // publishes it (an empty line publishes nothing); it is never stored. False
  // while the host has not yet collected the previous line.
  bool PutByte(uint8_t byte) {
    if (byte == '\n') {
      Finish();
      return true;
    }
    if (box_.tx_full != 0U) return false;
    if (tx_pos_ < kMailboxTxBytes - 1U) box_.tx[tx_pos_++] = byte;
    return true;
  }

  // Drop a partial line left by a send that failed midway.
  void Restart() { tx_pos_ = 0U; }

  // Publish the line built so far for the host.
  void Finish() {
    if (tx_pos_ == 0U) return;
    box_.tx[tx_pos_] = '\n';
    box_.tx_len = static_cast<uint8_t>(tx_pos_ + 1U);
    tx_pos_ = 0U;
    Barrier();
    box_.tx_full = 1U;
  }

 private:
  static void Barrier() { __asm__ __volatile__("" ::: "memory"); }

  UpdiMailbox box_{};
  uint8_t position_ = 0U;
  uint8_t tx_pos_ = 0U;
};

}  // namespace fota

#endif  // FOTA_SENDER_UPDI_BLOCK_H_
