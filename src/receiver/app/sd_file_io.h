#ifndef FOTA_RECEIVER_SD_FILE_IO_H_
#define FOTA_RECEIVER_SD_FILE_IO_H_

#include <stdint.h>

#include "fatfs_file.h"

namespace fota {

// Adapts a FatFs file to fota::RoundTrip. The caller mounts the volume; the
// file lives in the FAT partition's root directory only.
class SdFileIo {
 public:
  bool Create() {
    return fatfs::Open(file_, kName, FA_CREATE_ALWAYS | FA_WRITE) == FR_OK;
  }
  bool OpenRead() { return fatfs::Open(file_, kName, FA_READ) == FR_OK; }
  uint16_t Write(const uint8_t* data, uint16_t size) {
    UINT done = 0U;
    return fatfs::Write(file_, data, size, done) == FR_OK
               ? static_cast<uint16_t>(done)
               : 0U;
  }
  uint16_t Read(uint8_t* data, uint16_t size) {
    UINT done = 0U;
    return fatfs::Read(file_, data, size, done) == FR_OK
               ? static_cast<uint16_t>(done)
               : 0U;
  }
  uint32_t Size() { return static_cast<uint32_t>(f_size(&file_)); }
  bool Close() { return fatfs::Close(file_) == FR_OK; }

 private:
  static constexpr const char* kName = "SELFTEST.TXT";
  FIL file_;
};

}  // namespace fota

#endif  // FOTA_RECEIVER_SD_FILE_IO_H_
