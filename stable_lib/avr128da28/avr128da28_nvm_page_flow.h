#ifndef IW_AVR128DA28_NVM_PAGE_FLOW_H_
#define IW_AVR128DA28_NVM_PAGE_FLOW_H_

// Provides the target-independent validation sequence for one NVM page.
#include "avr128da28_memory_layout.h"
#include "avr128da28_nvm_result.h"

namespace iw::avr128da28 {

// Header-only so target code and the native fake backend exercise the same
// validation, compare, erase/program, and verification sequence.
// read_byte, erase_page, and program_page are non-owning callbacks supplied
// by the platform implementation or native test fixture.
template <typename Layout, typename ReadByte, typename ErasePage,
          typename ProgramPage>
NvmResult ProgramPageFlow(FlashAddress page_address, const uint8_t* page_data,
                          ReadByte read_byte, ErasePage erase_page,
                          ProgramPage program_page) noexcept {
  if (page_data == nullptr) {
    return NvmResult::kInvalidArgument;
  }
  if (!Layout::IsPageAligned(page_address)) {
    return NvmResult::kUnalignedAddress;
  }
  if (Layout::AdditionOverflows(page_address, Layout::kPageSize)) {
    return NvmResult::kAddressOverflow;
  }
  if (!Layout::IsPhysicalPage(page_address)) {
    return NvmResult::kOutOfRange;
  }
  if (!Layout::IsApplicationPage(page_address)) {
    return NvmResult::kProtectedRegion;
  }

  uint16_t index = 0U;
  for (; index < Layout::kPageSize; ++index) {
    uint8_t actual = 0U;
    const NvmResult result = read_byte(page_address + index, &actual);
    if (result != NvmResult::kOk) {
      return result;
    }
    if (actual != page_data[index]) {
      break;
    }
  }
  if (index == Layout::kPageSize) {
    return NvmResult::kUnchanged;
  }

  NvmResult result = erase_page(page_address);
  if (result != NvmResult::kOk) {
    return result;
  }
  result = program_page(page_address, page_data);
  if (result != NvmResult::kOk) {
    return result;
  }
  for (index = 0U; index < Layout::kPageSize; ++index) {
    uint8_t actual = 0U;
    result = read_byte(page_address + index, &actual);
    if (result != NvmResult::kOk) {
      return result;
    }
    if (actual != page_data[index]) {
      return NvmResult::kVerifyFailed;
    }
  }
  return NvmResult::kOk;
}

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_NVM_PAGE_FLOW_H_
