#ifndef IW_AVR128DA28_NVM_PAGE_FLOW_H_
#define IW_AVR128DA28_NVM_PAGE_FLOW_H_

// Provides the target-independent validation sequence for one NVM page.
#include "avr128da28_memory_layout.h"
#include "avr128da28_nvm_result.h"

namespace iw::avr128da28 {

template <typename Layout>
NvmResult ValidateApplicationPage(FlashAddress address) noexcept {
  if (!Layout::IsPageAligned(address)) return NvmResult::kUnalignedAddress;
  if (Layout::AdditionOverflows(address, Layout::kPageSize))
    return NvmResult::kAddressOverflow;
  if (!Layout::IsPhysicalPage(address)) return NvmResult::kOutOfRange;
  if (!Layout::IsApplicationPage(address)) return NvmResult::kProtectedRegion;
  return NvmResult::kOk;
}

template <typename Layout, typename ReadByte, typename ErasePage>
NvmResult EraseApplicationPageFlow(FlashAddress address, ReadByte read,
                                   ErasePage erase) noexcept {
  NvmResult result = ValidateApplicationPage<Layout>(address);
  if (result != NvmResult::kOk) return result;
  result = erase(address);
  if (result != NvmResult::kOk) return result;
  for (uint16_t index = 0U; index < Layout::kPageSize; ++index) {
    uint8_t actual = 0U;
    result = read(address + index, &actual);
    if (result != NvmResult::kOk) return result;
    if (actual != 0xFFU) return NvmResult::kVerifyFailed;
  }
  return NvmResult::kOk;
}

template <typename Layout, typename ReadByte, typename ProgramPage>
NvmResult ProgramApplicationPageFlow(FlashAddress address, const uint8_t* data,
                                     ReadByte read,
                                     ProgramPage program) noexcept {
  if (data == nullptr) return NvmResult::kInvalidArgument;
  NvmResult result = ValidateApplicationPage<Layout>(address);
  if (result != NvmResult::kOk) return result;
  for (uint16_t index = 0U; index < Layout::kPageSize; ++index) {
    uint8_t actual = 0U;
    result = read(address + index, &actual);
    if (result != NvmResult::kOk) return result;
    if (actual != 0xFFU) return NvmResult::kVerifyFailed;
  }
  result = program(address, data);
  if (result != NvmResult::kOk) return result;
  for (uint16_t index = 0U; index < Layout::kPageSize; ++index) {
    uint8_t actual = 0U;
    result = read(address + index, &actual);
    if (result != NvmResult::kOk) return result;
    if (actual != data[index]) return NvmResult::kVerifyFailed;
  }
  return NvmResult::kOk;
}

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
  const NvmResult validation = ValidateApplicationPage<Layout>(page_address);
  if (validation != NvmResult::kOk) return validation;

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
