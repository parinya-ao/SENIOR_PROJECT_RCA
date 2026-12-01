#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

// Host-only SD card in SPI mode. Reacts to MOSI bytes while CS is low and
// records the frames it decodes, so tests assert what crossed the wire.
struct SdModel {
  enum Kind : uint8_t { kAbsent, kSdhc, kSdsc };
  static constexpr uint32_t kForever = 0xFFFFFFFFUL;
  static constexpr unsigned kFrames = 256;
  static constexpr unsigned kQueue = 600;

  Kind kind = kAbsent;
  bool legacy = false;
  uint32_t sectors = 0;
  uint8_t* medium = nullptr;
  uint32_t medium_sectors = 0;
  uint8_t csd[16]{};
  uint8_t ncr = 1;
  uint8_t token_gap = 2;
  uint64_t silent = 0;
  int16_t force_r1[64];
  uint8_t r7_pattern_xor = 0;
  uint8_t r7_voltage_xor = 0;
  uint32_t acmd41_busy = 0;
  bool ocr_override = false;
  uint32_t ocr = 0;
  bool low_until_cmd0 = false;  // DO is held low until the first command frame
  bool cmd0_release_glitch = false;  // DO release shows up as 0x3F before R1
  bool no_token = false;
  uint8_t bad_token = 0;
  uint8_t write_resp = 0x05;
  // NWR: bytes the host must clock between the R1 of a write and its start
  // token. A token that comes sooner is missed and the block gets no response.
  uint8_t write_gap_min = 0;
  uint32_t write_busy = 3;
  bool no_write_resp = false;
  uint32_t fail_after = kForever;
  uint32_t block_cmds = 0;

  uint8_t frames[kFrames][6]{};
  unsigned frame_count = 0;
  uint8_t last_block[512]{};
  uint32_t last_write_lba = 0;
  unsigned writes = 0;
  unsigned blocks_completed = 0;
  uint32_t transfers = 0;
  uint32_t high_transfers = 0;
  uint32_t high_at_first_frame = 0;
  bool cs_low = false;

  SdModel() {
    for (auto& f : force_r1) f = -1;
  }

  void Cs(bool low) {
    if (low == cs_low) return;
    cs_low = low;
    if (!low) {
      head_ = tail_ = 0;
      popped_ = pushed_;
      cmd_len_ = 0;
      state_ = kIdle;
    }
  }

  uint8_t Transfer(uint8_t in) {
    ++transfers;
    if (!cs_low) ++high_transfers;
    if (kind == kAbsent || !cs_low) return 0xFF;
    const uint8_t out = Next();
    Feed(in);
    if (r1_pending_) {
      r1_pending_ = false;
      r1_seen_ = true;
    }
    return out;
  }

  void Busy(uint32_t transfers_busy) { busy_ = transfers_busy; }

  uint8_t ByteAt(uint32_t lba, unsigned i) const {
    if (medium != nullptr && lba < medium_sectors) {
      return medium[static_cast<size_t>(lba) * 512U + i];
    }
    const uint32_t offset = lba * 512U + i;
    return static_cast<uint8_t>((offset * 31U + (offset >> 8U)) & 0xFFU);
  }

  void SetCsdV2(uint32_t sector_count) {
    memset(csd, 0, sizeof csd);
    const uint32_t c_size = sector_count / 1024U - 1U;
    csd[0] = 0x40;
    csd[7] = static_cast<uint8_t>((c_size >> 16U) & 0x3FU);
    csd[8] = static_cast<uint8_t>(c_size >> 8U);
    csd[9] = static_cast<uint8_t>(c_size);
  }

  void SetCsdV1(uint32_t sector_count) {
    memset(csd, 0, sizeof csd);
    const uint32_t c_size = sector_count / 512U - 1U;
    csd[5] = 0x59;
    csd[6] = static_cast<uint8_t>((c_size >> 10U) & 0x03U);
    csd[7] = static_cast<uint8_t>(c_size >> 2U);
    csd[8] = static_cast<uint8_t>((c_size & 0x03U) << 6U);
    csd[9] = 0x03;
    csd[10] = 0x80;
  }

 private:
  enum State : uint8_t { kIdle, kWaitToken, kData };

  uint8_t queue_[kQueue]{};
  unsigned head_ = 0, tail_ = 0;
  uint32_t pushed_ = 0, popped_ = 0, block_end_ = kForever;
  uint8_t frame_[6]{};
  unsigned cmd_len_ = 0;
  State state_ = kIdle;
  bool idle_ = true;
  bool app_cmd_ = false;
  uint32_t busy_ = 0;
  uint8_t buf_[514]{};
  unsigned buf_len_ = 0;
  uint32_t write_lba_ = 0;
  bool nwr_armed_ = false, r1_pending_ = false, r1_seen_ = false;
  uint8_t nwr_gap_ = 0;
  uint32_t r1_index_ = 0;

  void Push(uint8_t value) {
    if (tail_ < kQueue) queue_[tail_++] = value;
    ++pushed_;
  }

  uint8_t Next() {
    if (head_ < tail_) {
      const uint8_t value = queue_[head_++];
      if (nwr_armed_ && popped_ == r1_index_) r1_pending_ = true;
      if (popped_++ == block_end_) ++blocks_completed;
      return value;
    }
    if (low_until_cmd0 && frame_count == 0U) return 0x00;
    if (busy_ != 0U) {
      if (busy_ != kForever) --busy_;
      return 0x00;
    }
    return 0xFF;
  }

  bool R1(uint8_t cmd, uint8_t natural) {
    if (((silent >> cmd) & 1U) != 0U) return false;
    for (uint8_t i = 0; i < ncr; ++i) Push(0xFF);
    if (cmd == 0U && cmd0_release_glitch) Push(0x3F);
    Push(force_r1[cmd] >= 0 ? static_cast<uint8_t>(force_r1[cmd]) : natural);
    return true;
  }

  uint8_t LastR1() const { return queue_[tail_ - 1U]; }

  void PushBlock(const uint8_t* data, uint32_t lba) {
    for (uint8_t i = 0; i < token_gap; ++i) Push(0xFF);
    if (no_token) return;
    Push(bad_token != 0U ? bad_token : 0xFE);
    for (unsigned i = 0; i < 512U; ++i) {
      Push(data != nullptr ? data[i] : ByteAt(lba, i));
    }
    Push(0xA5);
    block_end_ = pushed_;
    Push(0x5A);
  }

  void Feed(uint8_t in) {
    if (state_ == kWaitToken) {
      if (in == 0xFE) {
        if (r1_seen_ && nwr_gap_ < write_gap_min) {
          state_ = kIdle;  // the card was not listening yet: the block is lost
        } else {
          state_ = kData;
          buf_len_ = 0;
        }
        nwr_armed_ = r1_seen_ = false;
      } else if (r1_seen_) {
        ++nwr_gap_;
      }
      return;
    }
    if (state_ == kData) {
      buf_[buf_len_++] = in;
      if (buf_len_ == sizeof buf_) FinishWrite();
      return;
    }
    if (cmd_len_ == 0U && (in & 0xC0U) != 0x40U) return;
    frame_[cmd_len_++] = in;
    if (cmd_len_ == 6U) {
      cmd_len_ = 0;
      Execute();
    }
  }

  void FinishWrite() {
    state_ = kIdle;
    if (no_write_resp) return;
    Push(static_cast<uint8_t>(0xE0U | write_resp));
    if (write_resp == 0x05U) {
      memcpy(last_block, buf_, 512);
      last_write_lba = write_lba_;
      ++writes;
      if (medium != nullptr && write_lba_ < medium_sectors) {
        memcpy(medium + static_cast<size_t>(write_lba_) * 512U, buf_, 512);
      }
    }
    busy_ = write_busy;
  }

  void Execute() {
    if (frame_count == 0U) high_at_first_frame = high_transfers;
    if (frame_count < kFrames) memcpy(frames[frame_count], frame_, 6);
    ++frame_count;
    const uint8_t cmd = frame_[0] & 0x3FU;
    const uint32_t arg = (static_cast<uint32_t>(frame_[1]) << 24U) |
                         (static_cast<uint32_t>(frame_[2]) << 16U) |
                         (static_cast<uint32_t>(frame_[3]) << 8U) | frame_[4];
    const bool app = app_cmd_;
    app_cmd_ = false;
    const uint8_t idle_bit = idle_ ? 0x01U : 0x00U;
    const bool block_addressed = kind == kSdhc;
    switch (cmd) {
      case 0:
        idle_ = true;
        R1(0, 0x01);
        break;
      case 8:
        if (legacy) {
          R1(8, 0x05);
        } else if (R1(8, idle_bit) && LastR1() <= 1U) {
          Push(0x00);
          Push(0x00);
          Push(static_cast<uint8_t>(((arg >> 8U) & 0x0FU) ^ r7_voltage_xor));
          Push(static_cast<uint8_t>((arg & 0xFFU) ^ r7_pattern_xor));
        }
        break;
      case 9:
        if (R1(9, 0x00) && LastR1() == 0U) {
          for (uint8_t i = 0; i < token_gap; ++i) Push(0xFF);
          Push(0xFE);
          for (const uint8_t byte : csd) Push(byte);
          Push(0xA5);
          Push(0x5A);
        }
        break;
      case 16:
        R1(16, 0x00);
        break;
      case 13:
        if (R1(13, idle_bit) && LastR1() == 0U) Push(0x00);
        break;
      case 17: {
        const uint32_t lba = block_addressed ? arg : arg / 512U;
        const bool bad =
            (!block_addressed && (arg % 512U) != 0U) || lba >= sectors;
        const bool injected = block_cmds++ >= fail_after;
        if (R1(17, injected ? 0x04 : bad ? 0x40 : 0x00) && LastR1() == 0U) {
          PushBlock(nullptr, lba);
        }
        break;
      }
      case 24: {
        const uint32_t lba = block_addressed ? arg : arg / 512U;
        const bool bad =
            (!block_addressed && (arg % 512U) != 0U) || lba >= sectors;
        const bool injected = block_cmds++ >= fail_after;
        if (R1(24, injected ? 0x04 : bad ? 0x40 : 0x00) && LastR1() == 0U) {
          write_lba_ = lba;
          state_ = kWaitToken;
          nwr_armed_ = true;
          r1_pending_ = r1_seen_ = false;
          nwr_gap_ = 0;
          r1_index_ = pushed_ - 1U;
        }
        break;
      }
      case 41:
        if (!app) {
          R1(41, 0x05);
        } else if (acmd41_busy != 0U) {
          if (acmd41_busy != kForever) --acmd41_busy;
          R1(41, 0x01);
        } else {
          idle_ = false;
          R1(41, 0x00);
        }
        break;
      case 55:
        app_cmd_ = true;
        R1(55, idle_bit);
        break;
      case 58:
        if (R1(58, idle_bit) && LastR1() <= 1U) {
          const uint32_t value = ocr_override
                                     ? ocr
                                     : (idle_ ? 0x00FF8000UL : 0x80FF8000UL) |
                                           (kind == kSdhc ? 0x40000000UL : 0UL);
          Push(static_cast<uint8_t>(value >> 24U));
          Push(static_cast<uint8_t>(value >> 16U));
          Push(static_cast<uint8_t>(value >> 8U));
          Push(static_cast<uint8_t>(value));
        }
        break;
      default:
        R1(cmd, 0x05);
        break;
    }
  }
};

inline SdModel sd_model;
