#include <SPI.h>
#include <assert.h>
#include <string.h>

#include "fatfs_file.h"
#include "sd_file_check.h"
#include "sd_power.h"

struct Pins {
  bool routes = true;
  bool safe = true;
  char events[16]{};
  unsigned count = 0;

  void Record(char event) { events[count++] = event; }
  void Release() { Record('I'); }
  void LoRa(bool on) { Record(on ? 'L' : 'l'); }
  void Sd(bool on) { Record(on ? 'S' : 's'); }
  void Gnss(bool on) { Record(on ? 'G' : 'g'); }
  bool Route() {
    Record('R');
    return routes;
  }
  void WaitUs(unsigned us) {
    assert(us == 100U);
    Record('u');
  }
  void WaitMs(unsigned ms) {
    assert(ms == 1000U);
    Record('m');
  }
  bool SharedBusSafe() {
    Record('P');
    return safe;
  }
  void IdleBus(bool radio) { Record(radio ? 'H' : 'h'); }
  void CheckLoRaLiveness() { Record('V'); }
};

namespace ff = iw::fatfs;
static bool fail_sync;

extern "C" FRESULT f_mount(FATFS* fs, const TCHAR* path, BYTE immediate) {
  assert(strcmp(path, "0:") == 0);
  assert(immediate == (fs == nullptr ? 0 : 1));
  return FR_OK;
}

extern "C" FRESULT f_write(FIL*, const void*, UINT size, UINT* actual) {
  *actual = size - 1;
  return FR_OK;
}

extern "C" FRESULT f_sync(FIL*) { return fail_sync ? FR_DISK_ERR : FR_OK; }

void FileContract() {
  FATFS fs{};
  FIL file{};
  const BYTE bytes[]{1, 2};
  UINT actual = 0;
  assert(!ff::IsReady());
  assert(ff::Mount(fs) == FR_OK);
  assert(ff::Write(file, bytes, sizeof(bytes), actual) == FR_OK);
  assert(actual == 1);
  fail_sync = true;
  assert(ff::Sync(file) == FR_DISK_ERR);
  assert(ff::Unmount() == FR_OK);
  assert(!ff::IsReady());
}

void Removal() {
  fatfs_sd_invalidate(true);
  assert(disk_status(0) == (STA_NOINIT | STA_NODISK));
  assert(disk_initialize(0) == (STA_NOINIT | STA_NODISK));
  BYTE data = 0;
  assert(disk_read(0, &data, 0, 1) == RES_NOTRDY);
  assert(SPI.bytes == 0);
  assert(!ff::IsReady());
  fatfs_sd_release();
  assert(disk_status(0) == STA_NOINIT);
  assert(disk_initialize(0) == STA_NOINIT);
  assert(SPI.bytes >= 10);
}

void FileEvidence();

int main() {
  FileEvidence();
  Removal();
  FileContract();
  const char* expected[]{"Igls", "IgLusV", "IglSuPRhm", "IgLuSuHmR",
                         "IGls", "IGLusV", "IGlSuPRhm", "IGLuSuHmR"};
  for (unsigned mask = 0; mask < 8U; ++mask) {
    const sd_lab::Power power{(mask & 1U) != 0, (mask & 2U) != 0,
                              (mask & 4U) != 0};
    Pins pins;
    const auto result = sd_lab::Start(pins, power);
    assert((result == sd_lab::Bus::kReady) == power.sd);
    assert(strcmp(pins.events, expected[mask]) == 0);
  }
  Pins failed;
  failed.routes = false;
  assert(sd_lab::Start(failed, {true, true, false}) ==
         sd_lab::Bus::kRouteFailed);
  assert(strcmp(failed.events, "IgLuSuHmR") == 0);
  // SD-only: a clamped shared line stops the sequence before SPI1 is routed.
  Pins unsafe;
  unsafe.safe = false;
  assert(sd_lab::Start(unsafe, {false, true, false}) == sd_lab::Bus::kUnsafe);
  assert(strcmp(unsafe.events, "IglSuP") == 0);
}

void FileEvidence() {
  sd_lab::StandaloneFile standalone{};
  assert(sd_lab::ParseStandalone("CA", standalone));
  assert(strcmp(standalone.path, "0:/A.BIN") == 0);
  assert(standalone.length == 512U);
  assert(sd_lab::ParseStandalone("CB", standalone));
  assert(strcmp(standalone.path, "0:/B.BIN") == 0);
  assert(standalone.length == 512U);
  assert(sd_lab::ParseStandalone("CR", standalone));
  assert(strcmp(standalone.path, "0:/R100K.BIN") == 0);
  assert(standalone.length == 102400UL);
  assert(!sd_lab::ParseStandalone("CX", standalone));
  assert(!sd_lab::ParseStandalone("WA", standalone));
  assert(!sd_lab::ParseStandalone("Ca", standalone));
  assert(sd_lab::Complete(FR_OK, 4U, 3U) == sd_lab::kShort);
  assert(sd_lab::Complete(FR_DISK_ERR, 4U, 4U) == FR_DISK_ERR);
  assert(sd_lab::Complete(FR_OK, 4U, 4U) == FR_OK);
  assert(sd_lab::FirstFailure(FR_DISK_ERR, FR_OK) == FR_DISK_ERR);
  assert(sd_lab::FirstFailure(sd_lab::kShort, FR_DISK_ERR) == sd_lab::kShort);
}
