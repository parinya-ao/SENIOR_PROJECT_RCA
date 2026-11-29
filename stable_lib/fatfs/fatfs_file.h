#pragma once

#include "diskio_avr128da28.h"

namespace iw::fatfs {

inline bool IsReady() { return (disk_status(0) & STA_NOINIT) == 0; }
inline bool IsPresent() { return (disk_status(0) & STA_NODISK) == 0; }

inline FRESULT Mount(FATFS& fs) { return f_mount(&fs, "0:", 1); }
inline FRESULT Unmount() { return f_mount(nullptr, "0:", 0); }

inline FRESULT Open(FIL& file, const TCHAR* path, BYTE mode) {
  return f_open(&file, path, mode);
}

inline FRESULT Read(FIL& file, void* data, UINT size, UINT& actual) {
  return f_read(&file, data, size, &actual);
}

inline FRESULT Write(FIL& file, const void* data, UINT size, UINT& actual) {
  return f_write(&file, data, size, &actual);
}

inline FRESULT Sync(FIL& file) { return f_sync(&file); }
inline FRESULT Seek(FIL& file, FSIZE_t offset) {
  return f_lseek(&file, offset);
}
inline FRESULT Close(FIL& file) { return f_close(&file); }

}  // namespace iw::fatfs
