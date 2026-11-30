#pragma once

#include <stddef.h>
#include <stdint.h>

#include "crc32.h"

namespace sd_lab {

// Raw SD sector service for the host, carried by the SRAM mailbox
// (src/sender/updi_block.h). One 512-byte buffer lives in SRAM: the host reads
// it (R) or fills it (W) directly over UPDI, so no sector bytes travel through
// text lines. Every transfer is CRC-32 checked, writes are only accepted inside
// a window the host armed first (A), and each write is read back and compared.
//
// Frames (uppercase 8-digit hex fields, one line each):
//   @S            -> SD READY sectors buffer
//   @R lba        -> SD R lba crc   | SD ERROR range | SD ERROR read detail
//   @A lba count  -> SD ARMED lba count | SD ERROR range
//   @W lba crc    -> SD W lba crc   | SD ERROR crc|window|write|verify
// Anything else answers SD ERROR frame.
//
// Disk: Sectors(), Read(lba, out), Write(lba, in), Allow(start, count), Detail().
template <typename Block, typename Disk>
class SdLink {
 public:
  SdLink(Block& block, Disk& disk, uint8_t* buffer)
      : block_(block), disk_(disk), buffer_(buffer) {}

  // Tell the host the card capacity and where the sector buffer lives.
  void Announce() {
    char text[40];
    size_t end = Append(text, 0U, "SD READY ");
    end = Hex(text, end, disk_.Sectors(), 8U);
    text[end++] = ' ';
    end = Hex(text, end, static_cast<uint16_t>(reinterpret_cast<uintptr_t>(buffer_)), 4U);
    Send(text, end);
  }

  void Error(const char* what) {
    char text[24];
    size_t end = Append(text, 0U, "SD ERROR ");
    end = Append(text, end, what);
    Send(text, end);
  }

  // Consume host bytes; answers each complete frame with one line.
  void Service() {
    for (int byte = block_.Get(); byte >= 0; byte = block_.Get()) {
      if (byte == '\r') continue;
      if (byte != '\n') {
        if (length_ < sizeof frame_) frame_[length_] = static_cast<char>(byte);
        ++length_;
        continue;
      }
      Dispatch();
      length_ = 0U;
    }
  }

 private:
  static constexpr size_t kSector = 512U;
  static constexpr size_t kFrame = 24U;  // "@A " + two 8-digit fields + spare

  void Dispatch() {
    uint32_t a = 0U, b = 0U;
    if (length_ > kFrame || length_ < 2U || frame_[0] != '@') return Error("frame");
    switch (frame_[1]) {
      case 'S':
        if (length_ != 2U) return Error("frame");
        return Announce();
      case 'R':
        if (!Fields(1U, a, b)) return Error("frame");
        return Read(a);
      case 'A':
        if (!Fields(2U, a, b)) return Error("frame");
        return Arm(a, b);
      case 'W':
        if (!Fields(2U, a, b)) return Error("frame");
        return Write(a, b);
      default:
        return Error("frame");
    }
  }

  // Parse `count` space-separated 8-digit uppercase hex fields after "@X ".
  bool Fields(uint8_t count, uint32_t& first, uint32_t& second) const {
    const size_t expected = 2U + 9U * count;
    if (length_ != expected) return false;
    size_t at = 2U;
    for (uint8_t field = 0U; field < count; ++field, at += 9U) {
      if (frame_[at] != ' ') return false;
      uint32_t value = 0U;
      for (size_t i = 1U; i <= 8U; ++i) {
        const char c = frame_[at + i];
        uint32_t nibble = 16U;
        if (c >= '0' && c <= '9') nibble = static_cast<uint32_t>(c - '0');
        if (c >= 'A' && c <= 'F') nibble = static_cast<uint32_t>(c - 'A') + 10U;
        if (nibble > 15U) return false;
        value = (value << 4U) | nibble;
      }
      (field == 0U ? first : second) = value;
    }
    return true;
  }

  uint32_t BufferCrc() const {
    return crc::crc32_finalize(crc::crc32_update(buffer_, kSector, crc::CRC32_INITIAL));
  }

  void Read(uint32_t lba) {
    if (lba >= disk_.Sectors()) return Error("range");
    if (!disk_.Read(lba, buffer_)) return Failure("read");
    Reply("SD R ", lba, BufferCrc());
  }

  void Arm(uint32_t lba, uint32_t count) {
    const uint32_t sectors = disk_.Sectors();
    if (count == 0U || lba >= sectors || count > sectors - lba) return Error("range");
    window_start_ = lba;
    window_count_ = count;
    disk_.Allow(lba, count);
    Reply("SD ARMED ", lba, count);
  }

  void Write(uint32_t lba, uint32_t crc) {
    if (BufferCrc() != crc) return Error("crc");
    if (window_count_ == 0U || lba < window_start_ || lba - window_start_ >= window_count_)
      return Error("window");
    if (!disk_.Write(lba, buffer_)) return Failure("write");
    if (!disk_.Read(lba, buffer_) || BufferCrc() != crc) return Failure("verify");
    Reply("SD W ", lba, crc);
  }

  // A card or driver failure: the host also gets the last SD command, its R1 response
  // and the driver status (Disk::Detail) so the cause is visible, not guessed.
  void Failure(const char* what) {
    char text[40];
    size_t end = Append(text, 0U, "SD ERROR ");
    end = Append(text, end, what);
    text[end++] = ' ';
    end = Hex(text, end, disk_.Detail(), 8U);
    Send(text, end);
  }

  void Reply(const char* head, uint32_t first, uint32_t second) {
    char text[40];
    size_t end = Append(text, 0U, head);
    end = Hex(text, end, first, 8U);
    text[end++] = ' ';
    end = Hex(text, end, second, 8U);
    Send(text, end);
  }

  static size_t Append(char* out, size_t at, const char* text) {
    while (*text != '\0') out[at++] = *text++;
    return at;
  }

  static size_t Hex(char* out, size_t at, uint32_t value, uint8_t digits) {
    for (uint8_t i = digits; i > 0U; --i) {
      const uint32_t nibble = (value >> (4U * (i - 1U))) & 0xFU;
      out[at++] = static_cast<char>(nibble < 10U ? '0' + nibble : 'A' + nibble - 10U);
    }
    return at;
  }

  // A reply the host has not room for is dropped whole, never half-published.
  void Send(const char* text, size_t size) {
    for (size_t i = 0U; i < size; ++i) {
      if (!block_.PutByte(static_cast<uint8_t>(text[i]))) return block_.Restart();
    }
    block_.PutByte('\n');
  }

  Block& block_;
  Disk& disk_;
  uint8_t* buffer_;
  char frame_[kFrame + 1U]{};
  size_t length_ = 0U;
  uint32_t window_start_ = 0U, window_count_ = 0U;
};

}  // namespace sd_lab
