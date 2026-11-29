#include <SPI.h>
#include <assert.h>
#include <string.h>

#include "fatfs_file.h"
#include "sd_file_check.h"
#include "sd_power.h"

struct Pins {
  bool routes = true;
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
  void IdleBus() { Record('H'); }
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
  const char* expected[]{"Igls", "IgLusV", "IglSu", "IgRLuSuHm",
                         "IGls", "IGLusV", "IGlSu", "IGRLuSuHm"};
  for (unsigned mask = 0; mask < 8U; ++mask) {
    const sd_lab::Power power{(mask & 1U) != 0, (mask & 2U) != 0,
                              (mask & 4U) != 0};
    Pins pins;
    const auto result = sd_lab::Start(pins, power);
    assert((result == sd_lab::Bus::kReady) == (power.lora && power.sd));
    assert(strcmp(pins.events, expected[mask]) == 0);
  }
  Pins failed;
  failed.routes = false;
  assert(sd_lab::Start(failed, {true, true, false}) ==
         sd_lab::Bus::kRouteFailed);
  assert(strcmp(failed.events, "IgR") == 0);
}

void FileEvidence() {
  sd_lab::StandaloneFile standalone{};
  assert(sd_lab::ParseStandalone("C07001", standalone));
  assert(strcmp(standalone.path, "0:/S07001.BIN") == 0);
  assert(standalone.length == 512U);
  assert(sd_lab::ParseStandalone("V14001", standalone));
  assert(strcmp(standalone.path, "0:/S14001.BIN") == 0);
  assert(standalone.length == 65536UL);
  assert(sd_lab::ParseStandalone("W01099", standalone));
  assert(standalone.length == 0U);
  assert(!sd_lab::ParseStandalone("W07000", standalone));
  assert(!sd_lab::ParseStandalone("W15001", standalone));
  assert(!sd_lab::ParseStandalone("W07X01", standalone));
  constexpr BYTE expected[]{0, 29, 58, 87};
  constexpr BYTE corrupt[]{0, 29, 57, 87};
  assert(sd_lab::Complete(FR_OK, 4U, 3U) == sd_lab::kShort);
  assert(sd_lab::Complete(FR_DISK_ERR, 4U, 4U) == FR_DISK_ERR);
  assert(sd_lab::Complete(FR_OK, 4U, 4U) == FR_OK);
  assert(sd_lab::Matches(expected, 0, sizeof expected));
  assert(!sd_lab::Matches(corrupt, 0, sizeof corrupt));
  assert(sd_lab::FirstFailure(FR_DISK_ERR, FR_OK) == FR_DISK_ERR);
  assert(sd_lab::FirstFailure(sd_lab::kShort, FR_DISK_ERR) == sd_lab::kShort);
}
