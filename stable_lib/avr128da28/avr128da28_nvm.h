#ifndef IW_AVR128DA28_NVM_H_
#define IW_AVR128DA28_NVM_H_

#include <stdint.h>

#if defined(__AVR__) && !defined(__AVR_AVR128DA28__)
#error "This project supports AVR128DA28 only."
#endif
#if defined(__AVR__)
#include <avr/io.h>
#endif

#include "avr128da28_memory_layout.h"
#include "avr128da28_nvm_result.h"

// A boot linker must place the write path below the verified BOOTEND.
// APPLICATION_BUILD compiles only the read path and a rejecting write API.
#ifndef BOOT_SECTION
#ifdef APPLICATION_BUILD
#define BOOT_SECTION
#else
#define BOOT_SECTION __attribute__((section(".bootloader")))
#endif
#endif

namespace iw::avr128da28 {

[[nodiscard]] BOOT_SECTION NvmResult
EraseApplicationPage(FlashAddress address) noexcept;
[[nodiscard]] BOOT_SECTION NvmResult
ProgramApplicationPage(FlashAddress address, const uint8_t* data) noexcept;

// Compares one APPCODE page and erases/programs it only when bytes differ.
[[nodiscard]] BOOT_SECTION __attribute__((noinline)) NvmResult
ProgramPageIfChanged(FlashAddress page_address,
                     const uint8_t* page_data) noexcept;

// Reads physical Flash bytes from BOOT, APPCODE, or APPDATA.  `length == 0`
// succeeds without dereferencing destination (including at kFlashEnd);
// otherwise destination must be non-null.  Overflowing/out-of-Flash ranges
// fail before any program-memory access.
[[nodiscard]] BOOT_SECTION __attribute__((noinline)) NvmResult
ReadFlash(FlashAddress address, uint8_t* destination, uint16_t length) noexcept;

#if defined(NVM_HIL) && !defined(APPLICATION_BUILD)
// Test-only seam used by the HIL fixture to prove that a caller's RAMPZ value
// survives a high-flash read. The register itself remains platform-owned.
[[nodiscard]] BOOT_SECTION NvmResult ReadFlashWithRampzSentinel(
    FlashAddress address, uint8_t* destination, uint16_t length,
    uint8_t sentinel, uint8_t* observed) noexcept;

struct NvmDiagnostics {
  uint32_t compared;               // Pages compared before deciding to write.
  uint32_t unchanged;              // Pages that already matched the input.
  uint32_t erased;                 // Individual page erase operations.
  uint32_t programmed;             // Individual page program operations.
  uint32_t word_program_triggers;  // SPM word-program command count.
  uint32_t verified;               // Pages verified after programming.
  uint32_t verify_failures;        // Readback mismatches.
  uint32_t timeouts;               // NVM ready polling timeouts.
  uint32_t controller_errors;      // NVMCTRL error flags observed.
  FlashAddress last_failure_address;  // Address associated with the last error.
  uint8_t last_status;                // Raw NVMCTRL status for diagnostics.
};

enum class NvmFault : uint8_t { kNone, kTimeout, kControllerError, kVerify };

// Clears the target diagnostics counters and last-error fields.
void ResetDiagnostics() noexcept;

// Returns the live diagnostic counters owned by the platform.
[[nodiscard]] const NvmDiagnostics& GetDiagnostics() noexcept;

// Injects one deterministic native/HIL failure for fault-path testing.
void SetFault(NvmFault fault) noexcept;
#endif

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_NVM_H_
