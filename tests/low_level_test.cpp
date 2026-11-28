#include <assert.h>
#include <stdint.h>
#include <string.h>

#include "SHA256.h"
#include "avr128da28_nvm_page_flow.h"
#include "crc16.h"
#include "crc32.h"

namespace {
using iw::avr128da28::NvmResult;
using iw::avr128da28::ProgramPageFlow;

// Four simulated pages. Only page one is APPCODE.
struct Layout {
  static constexpr uint32_t kPageSize = 4;
  static bool IsPageAligned(uint32_t address) {
    return address % kPageSize == 0;
  }
  static bool AdditionOverflows(uint32_t address, uint32_t size) {
    return address > UINT32_MAX - size;
  }
  static bool IsPhysicalPage(uint32_t address) { return address < 16; }
  static bool IsApplicationPage(uint32_t address) { return address == 4; }
};

void CheckPageFlow() {
  uint8_t memory[16] = {};
  const uint8_t replacement[] = {0x5a, 0, 0, 0};
  unsigned erase_count = 0;
  bool fail_program = false;
  const auto read = [&](uint32_t address, uint8_t* value) {
    *value = memory[address];
    return NvmResult::kOk;
  };
  const auto erase = [&](uint32_t address) {
    ++erase_count;
    memset(&memory[address], 0xff, Layout::kPageSize);
    return NvmResult::kOk;
  };
  const auto program = [&](uint32_t address, const uint8_t* input) {
    if (!fail_program) memcpy(&memory[address], input, Layout::kPageSize);
    return NvmResult::kOk;
  };
  assert(ProgramPageFlow<Layout>(0, replacement, read, erase, program) ==
         NvmResult::kProtectedRegion);
  assert(ProgramPageFlow<Layout>(5, replacement, read, erase, program) ==
         NvmResult::kUnalignedAddress);
  assert(erase_count == 0);
  assert(ProgramPageFlow<Layout>(4, replacement, read, erase, program) ==
         NvmResult::kOk);
  assert(ProgramPageFlow<Layout>(4, replacement, read, erase, program) ==
         NvmResult::kUnchanged);
  assert(erase_count == 1);
  fail_program = true;
  const uint8_t other[] = {0, 1, 2, 3};
  assert(ProgramPageFlow<Layout>(4, other, read, erase, program) ==
         NvmResult::kVerifyFailed);
  assert(erase_count == 2);
  assert(iw::avr128da28::EraseApplicationPageFlow<Layout>(0, read, erase) ==
         NvmResult::kProtectedRegion);
  assert(iw::avr128da28::EraseApplicationPageFlow<Layout>(4, read, erase) ==
         NvmResult::kOk);
  assert(memory[4] == 0xff && erase_count == 3);
  fail_program = false;
  assert(iw::avr128da28::ProgramApplicationPageFlow<Layout>(
             4, other, read, program) == NvmResult::kOk);
  assert(erase_count == 3 && memcmp(memory + 4, other, sizeof other) == 0);
  assert(iw::avr128da28::ProgramApplicationPageFlow<Layout>(
             4, replacement, read, program) == NvmResult::kVerifyFailed);
}

void CheckCrc() {
  using namespace iw::crc;
  constexpr uint8_t digits[] = "123456789";
  const uint16_t kermit = crc16(digits, 4, 0);
  assert(crc16(digits + 4, 5, kermit) == 0x2189);
  assert(Crc16CcittFalse(digits, 9) == 0x29b1);
  const uint32_t partial = crc32_update(digits, 4, CRC32_INITIAL);
  assert(crc32_finalize(crc32_update(digits + 4, 5, partial)) == 0xcbf43926);
}

void CheckSha() {
  // SHA-256("abc") and RFC 4231 HMAC-SHA-256 test case 1.
  constexpr uint8_t abc_digest[32] = {
      0xba, 0x78, 0x16, 0xbf, 0x8f, 0x01, 0xcf, 0xea, 0x41, 0x41, 0x40,
      0xde, 0x5d, 0xae, 0x22, 0x23, 0xb0, 0x03, 0x61, 0xa3, 0x96, 0x17,
      0x7a, 0x9c, 0xb4, 0x10, 0xff, 0x61, 0xf2, 0x00, 0x15, 0xad};
  constexpr uint8_t hmac_digest[32] = {
      0xb0, 0x34, 0x4c, 0x61, 0xd8, 0xdb, 0x38, 0x53, 0x5c, 0xa8, 0xaf,
      0xce, 0xaf, 0x0b, 0xf1, 0x2b, 0x88, 0x1d, 0xc2, 0x00, 0xc9, 0x83,
      0x3d, 0xa7, 0x26, 0xe9, 0x37, 0x6c, 0x2e, 0x32, 0xcf, 0xf7};
  SHA256 sha;
  uint8_t result[32];
  sha.update("a", 1);
  sha.update("bc", 2);
  sha.finalize(result, sizeof result);
  assert(memcmp(result, abc_digest, sizeof result) == 0);
  uint8_t key[20];
  memset(key, 0x0b, sizeof key);
  sha.resetHMAC(key, sizeof key);
  sha.update("Hi There", 8);
  sha.finalizeHMAC(key, sizeof key, result, sizeof result);
  assert(memcmp(result, hmac_digest, sizeof result) == 0);
}
}  // namespace

int main() {
  CheckPageFlow();
  CheckCrc();
  CheckSha();
}
