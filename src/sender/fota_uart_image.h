#ifndef FOTA_SENDER_UART_IMAGE_H_
#define FOTA_SENDER_UART_IMAGE_H_

#include <stdint.h>
#include <string.h>

#include "crc32.h"
#include "shared/fota/model.h"

namespace fota {

inline constexpr uint32_t kUartWaitMs = 8000U;
inline constexpr uint8_t kUartAttempts = 2U;

inline int HexNibble(char byte) {
  if (byte >= '0' && byte <= '9') return byte - '0';
  if (byte >= 'A' && byte <= 'F') return byte - 'A' + 10;
  return -1;
}

inline bool HexWord(const char*& text, uint32_t& value) {
  if (*text != ' ') return false;
  ++text;
  value = 0U;
  for (uint8_t i = 0U; i < 8U; ++i) {
    const int n = HexNibble(*text);
    if (n < 0) return false;
    ++text;
    value = (value << 4U) | static_cast<uint32_t>(n);
  }
  return true;
}

inline char* AppendText(char* out, const char* text) {
  while (*text != '\0') *out++ = *text++;
  return out;
}

inline char* AppendHex(char* out, uint32_t value) {
  for (uint8_t i = 8U; i != 0U; --i) {
    const uint8_t digit = static_cast<uint8_t>(value >> 28U);
    *out++ = static_cast<char>(digit < 10U ? '0' + digit : 'A' + digit - 10);
    value <<= 4U;
  }
  return out;
}

// '@' resynchronizes the parser after a partial frame or a closed terminal.
class UartFrame {
 public:
  bool Feed(int byte) {
    if (byte == '@') {
      receiving_ = true;
      length_ = 0U;
    } else if (!receiving_) {
      return false;
    } else if (byte == '\n') {
      receiving_ = false;
      text_[length_] = '\0';
    } else if (length_ < sizeof text_ - 1U) {
      if (byte < ' ' || byte > '~') {
        length_ = sizeof text_ - 1U;
      } else {
        text_[length_++] = static_cast<char>(byte);
      }
    }
    return true;
  }

  const char* complete() const {
    return !receiving_ && length_ < sizeof text_ - 1U ? text_ : "";
  }

 private:
  char text_[32U + 2U * config::kChunkSizeBytes]{};
  uint16_t length_ = 0U;
  bool receiving_ = false;
};

template <typename Io>
class UartImage {
 public:
  explicit UartImage(Io& io) : io_(io) {}

  void Select(uint32_t run, uint32_t size, uint32_t version) {
    run_ = run;
    size_ = size;
    version_ = version;
    sequence_ = 0U;
    failed_ = false;
  }

  uint32_t size() const { return size_; }
  uint32_t version() const { return version_; }
  bool failed() const { return failed_; }
  UartFrame& input() { return input_; }

  bool Read(uint32_t offset, uint8_t* out, uint16_t length) {
    if (failed_ || offset > size_ || length > size_ - offset || length == 0U ||
        length > config::kChunkSizeBytes) {
      return false;
    }
    ++sequence_;
    const uint32_t fields[] = {sequence_, offset, length};
    for (uint8_t attempt = 0U; attempt < kUartAttempts; ++attempt) {
      if (!Send(run_, "GET", fields, 3U)) break;
      if (Receive(out, length)) return true;
    }
    failed_ = true;
    return false;
  }

  bool Send(uint32_t run, const char* message, const uint32_t* values = nullptr,
            uint8_t count = 0U) {
    char line[112];
    char* out = AppendHex(AppendText(line, "[GATEWAY] UART1 "), run);
    *out++ = ' ';
    out = AppendText(out, message);
    for (uint8_t i = 0U; i < count; ++i) {
      *out++ = ' ';
      out = AppendHex(out, values[i]);
    }
    *out++ = '\n';
    *out = '\0';
    return io_.Send(line);
  }

 private:
  bool Receive(uint8_t* out, uint16_t length) {
    const uint32_t started = io_.NowMs();
    while (io_.Connected() && io_.NowMs() - started < kUartWaitMs) {
      const int byte = io_.Get();
      if (byte >= 0 && input_.Feed(byte) && byte == '\n' &&
          Decode(input_.complete(), out, length))
        return true;
    }
    return false;
  }

  bool Decode(const char* text, uint8_t* out, uint16_t length) const {
    uint32_t run = 0U;
    uint32_t seq = 0U;
    uint32_t crc = 0U;
    if (*text++ != 'D' || !HexWord(text, run) || run != run_ ||
        !HexWord(text, seq) || seq != sequence_ || !HexWord(text, crc) ||
        *text++ != ' ' || strlen(text) != 2U * length) {
      return false;
    }
    for (uint16_t i = 0U; i < length; ++i) {
      const int a = HexNibble(*text++);
      const int b = HexNibble(*text++);
      if (a < 0 || b < 0) return false;
      out[i] = static_cast<uint8_t>(16 * a + b);
    }
    return crc::crc32_finalize(
               crc::crc32_update(out, length, crc::CRC32_INITIAL)) == crc;
  }

  Io& io_;
  UartFrame input_;
  uint32_t run_ = 0U;
  uint32_t size_ = 0U;
  uint32_t version_ = 0U;
  uint32_t sequence_ = 0U;
  bool failed_ = false;
};

}  // namespace fota

#endif
