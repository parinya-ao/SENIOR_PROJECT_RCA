#include "shared/debug/debug.h"

#include <assert.h>
#include <stdint.h>
#include <string.h>

namespace {
bool gEnabled = true;
bool gReady = true;
unsigned gBlockingWrites = 0U;
char gWire[4096];
size_t gWireLength = 0U;
}  // namespace

extern "C" {
bool updi_uart_enabled(void) { return gEnabled; }
void updi_uart_tx(uint8_t) { ++gBlockingWrites; }
bool updi_uart_try_tx(uint8_t byte) {
  if (!gReady) return false;
  gWire[gWireLength++] = static_cast<char>(byte);
  gWire[gWireLength] = '\0';
  return true;
}
}

namespace {
void ClearWire() {
  gWireLength = 0U;
  gWire[0] = '\0';
}

bool WireIs(const char* expected) { return strcmp(gWire, expected) == 0; }

void Drain() {
  for (unsigned guard = 0U; guard < 4096U; ++guard) debug::Service();
}
}  // namespace

int main() {
  // One record is framed, queued, and sent without blocking the foreground.
  debug::Log("RECEIVER", "FOTA_READY");
  assert(gWireLength == 0U);
  Drain();
  assert(WireIs("[RECEIVER] FOTA_READY\r\n"));
  assert(gBlockingWrites == 0U && debug::Dropped() == 0U);

  // A busy mailbox never loses a queued byte.
  ClearWire();
  gReady = false;
  debug::Log("SENDER", "A");
  Drain();
  assert(gWireLength == 0U);
  gReady = true;
  Drain();
  assert(WireIs("[SENDER] A\r\n"));

  // Role and message are truncated to their bounds.
  ClearWire();
  char long_message[301];
  memset(long_message, 'x', 300U);
  long_message[300] = '\0';
  debug::Log("ROLE_NAME_FAR_TOO_LONG", long_message);
  Drain();
  assert(strncmp(gWire, "[ROLE_NAME_FA] ", 15U) == 0);
  assert(gWireLength == 15U + debug::kMessageLimit + 2U);
  assert(strcmp(&gWire[gWireLength - 2U], "\r\n") == 0);

  // Overflow drops whole records, counts them, and never blocks.
  ClearWire();
  for (unsigned i = 0U; i < 200U; ++i) debug::Log("R", "0123456789");
  const uint16_t dropped = debug::Dropped();
  assert(dropped > 0U && gBlockingWrites == 0U);
  Drain();
  constexpr size_t kRecord = sizeof("[R] 0123456789\r\n") - 1U;
  assert(gWireLength % kRecord == 0U);
  assert(gWireLength / kRecord + dropped == 200U);

  // A disabled link queues nothing.
  ClearWire();
  gEnabled = false;
  debug::Log("R", "ignored");
  Drain();
  assert(gWireLength == 0U);
  gEnabled = true;

  // Flush sends a queued record before a reset or jump, within a bounded wait.
  ClearWire();
  debug::Log("APPCODE", "Software restart requested");
  debug::Flush(4096U);
  assert(WireIs("[APPCODE] Software restart requested\r\n"));
  ClearWire();
  gReady = false;
  debug::Log("R", "stuck");
  debug::Flush(100U);  // returns although the mailbox never accepts a byte
  assert(gWireLength == 0U);
  gReady = true;
  debug::Flush(4096U);
  assert(WireIs("[R] stuck\r\n"));

  char hex[9];
  debug::FormatHex(hex, 0x0A1B2C3DU, 8U);
  assert(strcmp(hex, "0A1B2C3D") == 0);
  debug::FormatHex(hex, 0xABU, 2U);
  assert(strcmp(hex, "AB") == 0);
  return 0;
}
