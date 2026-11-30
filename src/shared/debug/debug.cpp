#include "shared/debug/debug.h"

#include "updi_uart.h"
#ifndef IW_DEBUG_REQUIRED
#include "protocol_constants.h"
#endif

namespace debug {
namespace {

#ifdef IW_DEBUG_REQUIRED
constexpr bool kEnabled = true;
#else
constexpr bool kEnabled = fota::config::kDebugEnabled;
#endif

// Only the main loop produces and drains this queue; radio ISRs do not log.
uint8_t gQueue[kQueueBytes];
uint16_t gHead;
uint16_t gCount;
uint16_t gDropped;

uint8_t BoundedLength(const char* text, uint8_t limit) {
  uint8_t length = 0U;
  while ((text != nullptr) && (length < limit) && (text[length] != '\0')) {
    ++length;
  }
  return length;
}

// The caller has reserved space for the whole record.
void Push(uint8_t value) {
  gQueue[(gHead + gCount) % kQueueBytes] = value;
  ++gCount;
}

}  // namespace

void Log(const char* role, const char* message) {
  if (!kEnabled || !updi_uart_enabled()) {
    return;
  }
  const uint8_t role_length = BoundedLength(role, kRoleLimit);
  const uint8_t message_length = BoundedLength(message, kMessageLimit);
  if (kQueueBytes - gCount < 5U + role_length + message_length) {
    if (gDropped != UINT16_MAX) {
      ++gDropped;
    }
    return;
  }
  Push('[');
  for (uint8_t i = 0U; i < role_length; ++i) {
    Push(static_cast<uint8_t>(role[i]));
  }
  Push(']');
  Push(' ');
  for (uint8_t i = 0U; i < message_length; ++i) {
    Push(static_cast<uint8_t>(message[i]));
  }
  Push('\r');
  Push('\n');
}

void Service() {
  if (!kEnabled) {
    return;
  }
  if ((gCount != 0U) && updi_uart_try_tx(gQueue[gHead])) {
    gHead = static_cast<uint16_t>((gHead + 1U) % kQueueBytes);
    --gCount;
  }
}

void Flush(uint16_t attempts) {
  for (uint16_t i = 0U; (i < attempts) && (gCount != 0U); ++i) {
    Service();
  }
}

uint16_t Dropped() { return gDropped; }

void FormatHex(char* output, uint32_t value, uint8_t width) {
  static constexpr char kDigits[] = "0123456789ABCDEF";
  for (uint8_t i = 0U; i < width; ++i) {
    const uint8_t shift = static_cast<uint8_t>(
        4U * (static_cast<unsigned>(width) - static_cast<unsigned>(i) - 1U));
    output[i] = kDigits[(value >> shift) & 0x0FU];
  }
  output[width] = '\0';
}

}  // namespace debug
