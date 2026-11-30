#include "avr128da28_nvm.h"

#if defined(__AVR__)

#include <avr/interrupt.h>
#include <avr/io.h>
#if !defined(APPLICATION_BUILD)
#include <avr/xmega.h>

#include "avr128da28_nvm_page_flow.h"
#include "byte_codec.h"
#endif

// AVR128DA28 DS40002183C: FLPER erases one page; with FLWR selected, each
// spm store triggers one word program. There is no page-buffer commit.
//
// Erratum 2.7.1 ("Flash Mapping Into Data Space not Working Properly"): the
// inter-section Flash write-privilege check ignores the FLMAP bit field --
// it compares only the raw data-space offset (effective address minus
// 0x8000) against BOOTEND, so the BOOT-protected region is mirrored into
// every 32 KiB FLMAP section. Confirmed on real hardware: every legal
// APPCODE page whose offset *within its own FLMAP window* was < BOOTEND was
// rejected as if writing into BOOT (see PLAN.md's Stage 2 section for the
// full evidence trail; regression coverage in
// test/python/test_nvm_flmap_erratum.py). Documented Microchip workaround,
// applied throughout this file: write Flash with SPM and read it with
// LPM/ELPM, bypassing the FLMAP data-space window entirely. DxCore's own
// optiboot_dx bootloader (bootloaders/optiboot_dx/optiboot_dx.c) already
// uses this and explicitly notes it is "Not troubled by the flash errata on
// the AVR128DA".
//
// Z (R30:R31) + RAMPZ hold the 24-bit BYTE address for spm/lpm/elpm here --
// the same byte-addressed convention avr-libc's pgm_read_byte_far() uses.
// FLMAP/CTRLB is never touched by this file any more, so there is no
// "previous section" to save/restore around any operation.

namespace avr128da28 {
namespace {

#if !defined(APPLICATION_BUILD)

using core::LoadLittleEndian16;

constexpr uint8_t kBusyMask = NVMCTRL_FBUSY_bm | NVMCTRL_EEBUSY_bm;
constexpr uint32_t kReadyPollLimit = (F_CPU / 1000UL) * 12UL / 4UL + 1UL;

static_assert(DeviceLayout::kFlashSize % DeviceLayout::kPageSize == 0U,
              "Flash must contain whole pages");
static_assert(DeviceLayout::kPageSize % 2U == 0U,
              "SPM writes whole words -- page size must be even");
static_assert(DeviceLayout::kApplicationStart % DeviceLayout::kPageSize == 0U,
              "BOOT boundary must be page aligned");
static_assert(DeviceLayout::kBootSizePages != 0U,
              "NVM driver requires a protected BOOT region");
static_assert(DeviceLayout::kApplicationEnd % DeviceLayout::kPageSize == 0U,
              "APPCODE boundary must be page aligned");
static_assert(DeviceLayout::kApplicationStart <= DeviceLayout::kApplicationEnd,
              "BOOTSIZE must not exceed CODESIZE");
static_assert(DeviceLayout::kApplicationEnd <= DeviceLayout::kFlashSize,
              "CODESIZE exceeds physical Flash");

#ifdef NVM_HIL
// P10-NVM-001: HIL-only diagnostics are process state for the test seam and
// are not linked into production NVM images.
NvmDiagnostics diagnostics{};
// P10-NVM-001: HIL-only fault injection state is isolated from production.
NvmFault fault = NvmFault::kNone;

void RecordFailure(FlashAddress address, uint8_t status) noexcept {
  diagnostics.last_failure_address = address;
  diagnostics.last_status = status;
}
#else
inline void RecordFailure(FlashAddress, uint8_t) noexcept {}
#endif

BOOT_SECTION
__attribute__((noinline)) void WriteCommand(uint8_t command) noexcept {
  _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, command);
}

// Triggers one `spm` at `address` (RAMPZ set from the high byte, Z from the
// low 16 bits). `word` is loaded into r1:r0 (high:low) first -- only
// meaningful for NVMCTRL_CMD_FLWR_gc; FLPER ignores it and any address
// within the target page erases the whole page. The command (FLPER/FLWR)
// must already be selected via WriteCommand() before calling this.
BOOT_SECTION __attribute__((noinline)) void ExecuteSpm(FlashAddress address,
                                                       uint16_t word) noexcept {
  RAMPZ = static_cast<uint8_t>(address >> 16);
  __asm__ __volatile__(
      "movw r0, %[word]"
      "\n\t"
      "spm"
      "\n\t"
      "clr __zero_reg__"
      "\n\t"  // r1 must stay 0 -- avr-libc convention
      :
      : "z"(static_cast<uint16_t>(address)), [word] "r"(word)
      : "r0", "r1", "memory");
}

#endif  // !defined(APPLICATION_BUILD)

// Low Flash does not need RAMPZ.  Keeping this path separate also prevents a
// low read from changing an ISR's RAMPZ state.
BOOT_SECTION __attribute__((used, noinline, externally_visible)) uint8_t
LpmReadByte(FlashAddress address) noexcept {
  uint8_t result;
  __asm__ __volatile__("lpm %0, Z"
                       : "=r"(result)
                       : "z"(static_cast<uint16_t>(address))
                       : "memory");
  return result;
}

// One high-Flash byte via ELPM.  RAMPZ is global CPU state, so make the
// save/set/read/restore sequence indivisible to ISRs and preserve it for the
// interrupted code.  Interrupts remain enabled between calls (between bytes).
BOOT_SECTION __attribute__((used, noinline, externally_visible)) uint8_t
ElpmReadByte(FlashAddress address) noexcept {
  const uint8_t sreg = SREG;
  cli();
  const uint8_t saved_rampz = RAMPZ;
  RAMPZ = static_cast<uint8_t>(address >> 16);
  uint8_t result;
  __asm__ __volatile__("elpm %0, Z"
                       : "=r"(result)
                       : "z"(static_cast<uint16_t>(address))
                       : "memory");
  RAMPZ = saved_rampz;
  SREG = sreg;
  return result;
}

#if !defined(APPLICATION_BUILD)
NvmResult WaitUntilReady(FlashAddress address) noexcept {
#ifdef NVM_HIL
  if (fault == NvmFault::kTimeout) {
    ++diagnostics.timeouts;
    RecordFailure(address, NVMCTRL.STATUS);
    return NvmResult::kBusyTimeout;
  }
  if (fault == NvmFault::kControllerError) {
    ++diagnostics.controller_errors;
    RecordFailure(address, NVMCTRL_ERROR_ILLEGALCMD_gc);
    return NvmResult::kControllerError;
  }
#endif
  for (uint32_t poll = 0U; poll < kReadyPollLimit; ++poll) {
    const uint8_t status = NVMCTRL.STATUS;
    if ((status & NVMCTRL_ERROR_gm) != 0U) {
      NVMCTRL.STATUS = NVMCTRL_ERROR_gm;
#ifdef NVM_HIL
      ++diagnostics.controller_errors;
#endif
      RecordFailure(address, status);
      return NvmResult::kControllerError;
    }
    if ((status & kBusyMask) == 0U) {
      return NvmResult::kOk;
    }
  }
#ifdef NVM_HIL
  ++diagnostics.timeouts;
#endif
  RecordFailure(address, NVMCTRL.STATUS);
  return NvmResult::kBusyTimeout;
}

NvmResult ReadByte(FlashAddress address, uint8_t* destination) noexcept {
  if (destination == nullptr) {
    return NvmResult::kInvalidArgument;
  }
#ifdef NVM_HIL
  if (fault == NvmFault::kVerify) {
    return NvmResult::kVerifyFailed;
  }
#endif
  *destination =
      address < 0x10000UL ? LpmReadByte(address) : ElpmReadByte(address);
  return NvmResult::kOk;
}

NvmResult ErasePage(FlashAddress page_address) noexcept {
  NvmResult result = WaitUntilReady(page_address);
  if (result != NvmResult::kOk) {
    return result;
  }
  const uint8_t sreg = SREG;
  cli();
  WriteCommand(NVMCTRL_CMD_FLPER_gc);
  ExecuteSpm(page_address, 0U);
  result = WaitUntilReady(page_address);
  WriteCommand(NVMCTRL_CMD_NONE_gc);
  SREG = sreg;
  return result;
}

NvmResult ProgramPage(FlashAddress page_address,
                      const uint8_t* page_data) noexcept {
  const uint8_t sreg = SREG;
  cli();
  WriteCommand(NVMCTRL_CMD_FLWR_gc);
  for (uint16_t index = 0U; index < DeviceLayout::kPageSize; index += 2U) {
    const uint16_t word = LoadLittleEndian16(&page_data[index]);
    ExecuteSpm(page_address + index, word);
#ifdef NVM_HIL
    ++diagnostics.word_program_triggers;
#endif
    const NvmResult result = WaitUntilReady(page_address + index);
    if (result != NvmResult::kOk) {
      WriteCommand(NVMCTRL_CMD_NONE_gc);
      SREG = sreg;
      return result;
    }
  }
  WriteCommand(NVMCTRL_CMD_NONE_gc);
  SREG = sreg;
  return NvmResult::kOk;
}

#endif  // !defined(APPLICATION_BUILD)
}  // namespace

BOOT_SECTION NvmResult EraseApplicationPage(FlashAddress address) noexcept {
#if defined(APPLICATION_BUILD)
  (void)address;
  return NvmResult::kProtectedRegion;
#else
  if (FUSE.BOOTSIZE != DeviceLayout::kBootSizePages ||
      FUSE.CODESIZE != DeviceLayout::kCodeSizePages)
    return NvmResult::kProtectedRegion;
  return EraseApplicationPageFlow<DeviceLayout>(address, ReadByte, ErasePage);
#endif
}

BOOT_SECTION NvmResult ProgramApplicationPage(FlashAddress address,
                                              const uint8_t* data) noexcept {
#if defined(APPLICATION_BUILD)
  (void)address;
  (void)data;
  return NvmResult::kProtectedRegion;
#else
  if (FUSE.BOOTSIZE != DeviceLayout::kBootSizePages ||
      FUSE.CODESIZE != DeviceLayout::kCodeSizePages)
    return NvmResult::kProtectedRegion;
  return ProgramApplicationPageFlow<DeviceLayout>(address, data, ReadByte,
                                                  ProgramPage);
#endif
}

BOOT_SECTION NvmResult ProgramPageIfChanged(FlashAddress page_address,
                                            const uint8_t* page_data) noexcept {
#if defined(APPLICATION_BUILD)
  (void)page_address;
  (void)page_data;
  return NvmResult::kProtectedRegion;
#else
  if (FUSE.BOOTSIZE != DeviceLayout::kBootSizePages ||
      FUSE.CODESIZE != DeviceLayout::kCodeSizePages) {
    return NvmResult::kProtectedRegion;
  }
  const NvmResult result = ProgramPageFlow<DeviceLayout>(
      page_address, page_data, ReadByte, ErasePage, ProgramPage);
#ifdef NVM_HIL
  if (result == NvmResult::kUnchanged) ++diagnostics.unchanged;
  if (result == NvmResult::kOk) {
    ++diagnostics.erased;
    ++diagnostics.programmed;
    ++diagnostics.verified;
  }
  if (result == NvmResult::kVerifyFailed) ++diagnostics.verify_failures;
#endif
  return result;
#endif
}

BOOT_SECTION NvmResult ReadFlash(FlashAddress address, uint8_t* destination,
                                 uint16_t length) noexcept {
  if (DeviceLayout::AdditionOverflows(address, length)) {
    return NvmResult::kAddressOverflow;
  }
  if (!DeviceLayout::IsPhysicalRange(address, length)) {
    return NvmResult::kOutOfRange;
  }
  if (length == 0U) {
    return NvmResult::kOk;
  }
  if (destination == nullptr) {
    return NvmResult::kInvalidArgument;
  }
  for (uint16_t index = 0U; index < length; ++index) {
    const FlashAddress byte_address = address + index;
    destination[index] = byte_address < 0x10000UL ? LpmReadByte(byte_address)
                                                  : ElpmReadByte(byte_address);
  }
  return NvmResult::kOk;
}

#if defined(NVM_HIL) && !defined(APPLICATION_BUILD)
BOOT_SECTION NvmResult ReadFlashWithRampzSentinel(FlashAddress address,
                                                  uint8_t* destination,
                                                  uint16_t length,
                                                  uint8_t sentinel,
                                                  uint8_t* observed) noexcept {
  if (observed == nullptr) {
    return NvmResult::kInvalidArgument;
  }
  RAMPZ = sentinel;
  const NvmResult result = ReadFlash(address, destination, length);
  *observed = RAMPZ;
  return result;
}

void ResetDiagnostics() noexcept { diagnostics = {}; }
const NvmDiagnostics& GetDiagnostics() noexcept { return diagnostics; }
void SetFault(NvmFault selected) noexcept { fault = selected; }
#endif

}  // namespace avr128da28

#endif  // defined(__AVR__)
