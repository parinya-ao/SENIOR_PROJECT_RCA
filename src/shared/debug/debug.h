// One bounded, nonblocking diagnostics pipeline shared by both roles. A record
// is framed as `[role] message\r\n` and queued whole or dropped whole; logging
// loss never changes protocol, radio or storage behavior.
#ifndef FOTA_SHARED_DEBUG_DEBUG_H_
#define FOTA_SHARED_DEBUG_DEBUG_H_

#include <stdint.h>

namespace debug {

inline constexpr uint8_t kRoleLimit = 12U;
inline constexpr uint8_t kMessageLimit = 120U;
inline constexpr uint16_t kQueueBytes = 1024U;
/// Flush bound used before a reset or jump; unmeasured on hardware.
inline constexpr uint16_t kFlushAttempts = 60000U;

/// Queues one `[role] message` line. Strings are borrowed for the call and
/// truncated to kRoleLimit/kMessageLimit bytes. Nothing is queued when
/// the UPDI link is off or logging is disabled by the build. A record that
/// does not fit is dropped whole and counted. Foreground only; not ISR-safe.
void Log(const char* role, const char* message);

/// Transmits at most one queued byte when the UPDI mailbox is ready. Call once
/// per main-loop pass.
void Service();

/// Calls Service() up to `attempts` times, stopping once the queue is empty.
/// Use before a reset or jump so the last record is not lost. Bounded, so a
/// monitor that stops reading cannot hang the caller.
void Flush(uint16_t attempts);

/// Returns the saturating count of records dropped because the queue was full.
uint16_t Dropped();

/// Writes `width` uppercase hexadecimal digits and a NUL terminator. `output`
/// must have width+1 bytes and width must be at most 8.
void FormatHex(char* output, uint32_t value, uint8_t width);

}  // namespace debug

#endif  // FOTA_SHARED_DEBUG_DEBUG_H_
