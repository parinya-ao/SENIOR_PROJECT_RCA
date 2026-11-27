#ifndef IW_AVR128DA28_NVM_RESULT_H_
#define IW_AVR128DA28_NVM_RESULT_H_

// Enumerates bounded NVM operation outcomes shared by target and native code.
#include <stdint.h>

namespace iw::avr128da28 {

enum class NvmResult : uint8_t {
  kOk,
  kUnchanged,
  kInvalidArgument,
  kUnalignedAddress,
  kOutOfRange,
  kAddressOverflow,
  kBusyTimeout,
  kControllerError,
  kVerifyFailed,
  // A real Flash page, but outside the self-programmable APPCODE area.
  kProtectedRegion,
};

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_NVM_RESULT_H_
