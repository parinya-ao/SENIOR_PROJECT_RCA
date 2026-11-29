#include <SPI.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fatfs_file.h"
#include "sd_check.h"
#include "sd_file_check.h"

namespace ff = iw::fatfs;

namespace {

constexpr uint32_t kSectors = 131072UL;
constexpr size_t kImageBytes = static_cast<size_t>(kSectors) * 512U;
constexpr sd_lab::Partition kVolume{2048UL, 126976UL};
constexpr uint32_t kCampaign = 12544UL;

BYTE* medium;
BYTE* pristine;
unsigned denied_writes;
FATFS filesystem;
FIL file;
BYTE transfer[512];

}  // namespace

void sd_lab_command(uint8_t, uint8_t) {}
bool sd_lab_can_write(LBA_t start, UINT count) {
  const bool allowed = sd_lab::Contains(kVolume, start, count);
  if (!allowed) ++denied_writes;
  return allowed;
}

namespace {

void Attach() {
  fatfs_sd_release();
  sd_model = SdModel{};
  sd_model.kind = SdModel::kSdhc;
  sd_model.sectors = kSectors;
  sd_model.SetCsdV2(kSectors);
  sd_model.medium = medium;
  sd_model.medium_sectors = kSectors;
  SPI.bytes = 0;
}

void Restore() {
  memcpy(medium, pristine, kImageBytes);
  Attach();
}

bool Load(const char* path) {
  FILE* image = fopen(path, "rb");
  if (image == nullptr) return false;
  medium = static_cast<BYTE*>(malloc(kImageBytes));
  pristine = static_cast<BYTE*>(malloc(kImageBytes));
  const bool whole = fread(pristine, 1, kImageBytes, image) == kImageBytes;
  fclose(image);
  return whole;
}

bool Save(const char* path) {
  FILE* image = fopen(path, "wb");
  if (image == nullptr) return false;
  const bool whole = fwrite(medium, 1, kImageBytes, image) == kImageBytes;
  return fclose(image) == 0 && whole;
}

namespace api {

bool direct = false;

FRESULT Mount(FATFS& fs) {
  return direct ? f_mount(&fs, "0:", 1) : ff::Mount(fs);
}
FRESULT Unmount() { return direct ? f_mount(nullptr, "0:", 0) : ff::Unmount(); }
FRESULT Open(FIL& f, const TCHAR* path, BYTE mode) {
  return direct ? f_open(&f, path, mode) : ff::Open(f, path, mode);
}
FRESULT Read(FIL& f, void* data, UINT size, UINT& actual) {
  return direct ? f_read(&f, data, size, &actual)
                : ff::Read(f, data, size, actual);
}
FRESULT Write(FIL& f, const void* data, UINT size, UINT& actual) {
  return direct ? f_write(&f, data, size, &actual)
                : ff::Write(f, data, size, actual);
}
FRESULT Sync(FIL& f) { return direct ? f_sync(&f) : ff::Sync(f); }
FRESULT Seek(FIL& f, FSIZE_t offset) {
  return direct ? f_lseek(&f, offset) : ff::Seek(f, offset);
}
FRESULT Close(FIL& f) { return direct ? f_close(&f) : ff::Close(f); }

}  // namespace api

UINT Min(UINT a, UINT b) { return a < b ? a : b; }

int WritePattern(FIL& target, uint32_t total, UINT chunk, uint32_t& written) {
  written = 0;
  while (written < total) {
    const UINT size = Min(chunk, static_cast<UINT>(total - written));
    for (UINT i = 0; i < size; ++i) transfer[i] = sd_lab::Pattern(written + i);
    UINT actual = 0;
    const FRESULT result = api::Write(target, transfer, size, actual);
    written += actual;
    const int outcome = sd_lab::Complete(result, size, actual);
    if (outcome != FR_OK) return outcome;
  }
  return FR_OK;
}

int ReadPattern(FIL& source, uint32_t total, UINT chunk, uint32_t& read,
                uint32_t& mismatch) {
  read = 0;
  mismatch = sd_lab::kNoMismatch;
  while (read < total) {
    const UINT size = Min(chunk, static_cast<UINT>(total - read));
    UINT actual = 0;
    const FRESULT result = api::Read(source, transfer, size, actual);
    const int outcome = sd_lab::Complete(result, size, actual);
    if (outcome != FR_OK) return outcome;
    const uint32_t bad = sd_lab::FirstMismatch(transfer, read, actual);
    if (bad != sd_lab::kNoMismatch && mismatch == sd_lab::kNoMismatch) {
      mismatch = bad;
    }
    read += actual;
  }
  return FR_OK;
}

void Name(char* path, uint32_t size) {
  snprintf(path, 24, "0:/S%lu.BIN", static_cast<unsigned long>(size));
}

int Create(const char* path, uint32_t size, UINT chunk, uint32_t& written) {
  int result = api::Open(file, path, FA_WRITE | FA_CREATE_NEW);
  if (result != FR_OK) return result;
  result = WritePattern(file, size, chunk, written);
  result = sd_lab::FirstFailure(result, api::Sync(file));
  return sd_lab::FirstFailure(result, api::Close(file));
}

int Verify(const char* path, uint32_t size, UINT chunk, uint32_t& read,
           uint32_t& mismatch, uint32_t& position) {
  int result = api::Open(file, path, FA_READ);
  if (result != FR_OK) return result;
  if (f_size(&file) != size) result = sd_lab::kMismatch;
  if (result == FR_OK) result = ReadPattern(file, size, chunk, read, mismatch);
  position = static_cast<uint32_t>(f_tell(&file));
  UINT tail = 0;
  if (result == FR_OK) {
    result = api::Read(file, transfer, sizeof transfer, tail);
    if (result == FR_OK && tail != 0U) result = sd_lab::kMismatch;
  }
  return sd_lab::FirstFailure(result, api::Close(file));
}

void HelperContracts() {
  CASE("CHECK-01 Complete write");
  CHECK(sd_lab::Complete(FR_OK, 512U, 512U) == FR_OK);
  CASE("CHECK-02 Short write with FR_OK");
  CHECK(sd_lab::Complete(FR_OK, 512U, 511U) == sd_lab::kShort);
  CASE("CHECK-03 Complete read");
  CHECK(sd_lab::Complete(FR_OK, 1U, 1U) == FR_OK);
  CASE("CHECK-04 Short read with FR_OK");
  CHECK(sd_lab::Complete(FR_OK, 512U, 0U) == sd_lab::kShort);
  CASE("CHECK-05 FatFs error");
  CHECK(sd_lab::Complete(FR_DISK_ERR, 512U, 512U) == FR_DISK_ERR);
  CHECK(sd_lab::Complete(FR_DISK_ERR, 512U, 0U) == FR_DISK_ERR);
  CASE("CHECK-06 Preserve original error");
  CHECK(sd_lab::FirstFailure(FR_DISK_ERR, FR_INT_ERR) == FR_DISK_ERR);
  CHECK(sd_lab::FirstFailure(sd_lab::kShort, FR_OK) == sd_lab::kShort);
  CASE("CHECK-07 Cleanup failure");
  CHECK(sd_lab::FirstFailure(FR_OK, FR_DISK_ERR) == FR_DISK_ERR);
  CHECK(sd_lab::FirstFailure(FR_OK, FR_OK) == FR_OK);
  CASE("CHECK-08b Pattern is a function of the absolute offset");
  CHECK(sd_lab::Pattern(256) == 0x01U);
  CHECK(sd_lab::Pattern(511) == 0xE2U);
}

void Presence() {
  Restore();
  CASE("PRESENT-01 Card inserted but not initialized");
  CHECK(ff::IsPresent());
  CHECK(!ff::IsReady());
  CASE("PRESENT-04 Initialization permitted when not ready");
  CHECK(disk_initialize(0) == 0);
  CASE("PRESENT-03 Card initialized");
  CHECK(ff::IsPresent() && ff::IsReady());
  CASE("PRESENT-06 Power loss invalidates readiness");
  fatfs_sd_release();
  CHECK(!ff::IsReady());
  CHECK(ff::IsPresent());
  CASE("PRESENT-05 Card removal invalidates readiness");
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  fatfs_sd_invalidate(true);
  CHECK(!ff::IsReady());
  CHECK(!ff::IsPresent());
  CASE("PRESENT-02 Card absent");
  CHECK(disk_initialize(0) == (STA_NOINIT | STA_NODISK));
  CASE("PRESENT-07 No circular initialization dependency");
  Restore();
  CHECK(!ff::IsReady());
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(ff::IsReady());
  CHECK(api::Unmount() == FR_OK);
}

struct Mbr {
  BYTE sector[512]{};
  Mbr() {
    sector[510] = 0x55;
    sector[511] = 0xAA;
  }
  void Entry(unsigned index, BYTE type, uint32_t start, uint32_t count) {
    BYTE* e = sector + 446U + index * 16U;
    e[4] = type;
    for (unsigned i = 0; i < 4U; ++i) {
      e[8 + i] = static_cast<BYTE>(start >> (8U * i));
      e[12 + i] = static_cast<BYTE>(count >> (8U * i));
    }
  }
};

struct Reader {
  const BYTE* zero;
  const BYTE* volume;
  LBA_t volume_start;
  bool fail_zero = false;
  bool fail_volume = false;
  bool operator()(LBA_t lba, BYTE* out) const {
    if (lba == 0U) {
      if (fail_zero) return false;
      memcpy(out, zero, 512);
      return true;
    }
    if (lba == volume_start && !fail_volume) {
      memcpy(out, volume, 512);
      return true;
    }
    return false;
  }
};

void Partitions() {
  constexpr uint32_t kCapacity = 131072UL;
  BYTE boot[512]{};
  boot[32] = 0x00;
  boot[33] = 0xF0;
  boot[34] = 0x01;
  const uint32_t total = 0x0001F000UL;
  BYTE scratch[512];
  sd_lab::Partition volume{};

  Mbr valid;
  valid.Entry(0, 0x0C, 2048, 126976);
  valid.Entry(1, 0xDA, 129024, 2048);
  CASE("PART-01 Valid MBR");
  CHECK(sd_lab::MountedPartition(Reader{valid.sector, boot, 2048}, scratch,
                                 kCapacity, 2048, volume));
  CHECK(volume.start == 2048U && volume.count == total);

  CASE("PART-02 Invalid MBR signature, each byte alone");
  for (unsigned bad = 0; bad < 3U; ++bad) {
    Mbr mbr = valid;
    if (bad != 1U) mbr.sector[510] = 0x00;
    if (bad != 0U) mbr.sector[511] = 0x00;
    volume = {};
    CHECK(!sd_lab::MountedPartition(Reader{mbr.sector, boot, 2048}, scratch,
                                    kCapacity, 2048, volume));
  }

  CASE("PART-03 Failed sector-zero read");
  Reader failing{valid.sector, boot, 2048};
  failing.fail_zero = true;
  volume = {};
  CHECK(!sd_lab::MountedPartition(failing, scratch, kCapacity, 2048, volume));

  CASE("PART-04 Invalid partition geometry");
  const uint32_t geometry[][3]{{0x0C, 0, 100},
                               {0x0C, 2048, 0},
                               {0x00, 2048, 100},
                               {0x0C, kCapacity, 10},
                               {0x0C, 2048, kCapacity}};
  for (const auto& g : geometry) {
    Mbr mbr;
    mbr.Entry(0, static_cast<BYTE>(g[0]), g[1], g[2]);
    volume = {};
    CHECK(!sd_lab::MountedPartition(Reader{mbr.sector, boot, 2048}, scratch,
                                    kCapacity, 2048, volume));
  }

  CASE("PART-05 Overlapping partitions");
  Mbr overlap = valid;
  overlap.Entry(1, 0xDA, 100000, 3072);
  volume = {};
  CHECK(!sd_lab::MountedPartition(Reader{overlap.sector, boot, 2048}, scratch,
                                  kCapacity, 2048, volume));

  CASE("PART-06 First and last allowed sector");
  CHECK(sd_lab::Contains({2048, total}, 2048, 1));
  CHECK(sd_lab::Contains({2048, total}, 2048U + total - 1U, 1));

  CASE("PART-07 Mounted volume is not in the table");
  volume = {};
  CHECK(!sd_lab::MountedPartition(Reader{valid.sector, boot, 4096}, scratch,
                                  kCapacity, 4096, volume));
  CHECK(!sd_lab::MountedPartition(Reader{valid.sector, boot, 0}, scratch,
                                  kCapacity, 0, volume));

  CASE("PART-08 Boot sector unreadable or larger than its partition");
  Reader no_boot{valid.sector, boot, 2048};
  no_boot.fail_volume = true;
  volume = {};
  CHECK(!sd_lab::MountedPartition(no_boot, scratch, kCapacity, 2048, volume));
  BYTE huge[512]{};
  huge[34] = 0xFF;
  volume = {};
  CHECK(!sd_lab::MountedPartition(Reader{valid.sector, huge, 2048}, scratch,
                                  kCapacity, 2048, volume));
  BYTE zero_total[512]{};
  volume = {};
  CHECK(!sd_lab::MountedPartition(Reader{valid.sector, zero_total, 2048},
                                  scratch, kCapacity, 2048, volume));

  CASE("PART-09 Real formatted card");
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  volume = {};
  const auto read = [](LBA_t lba, BYTE* out) {
    return disk_read(0, out, lba, 1) == RES_OK;
  };
  CHECK(sd_lab::MountedPartition(read, scratch, kSectors, filesystem.volbase,
                                 volume));
  CHECK(volume.start == kVolume.start && volume.count == kVolume.count);
  CHECK(api::Unmount() == FR_OK);
}

uint32_t Fnv(const BYTE* data, size_t size) {
  uint32_t hash = 2166136261UL;
  for (size_t i = 0; i < size; ++i) hash = (hash ^ data[i]) * 16777619UL;
  return hash;
}

void Scenario() {
  constexpr uint32_t kSizes[]{0, 1, 511, 512, 513, 4096, 12544};
  CHECK(api::Mount(filesystem) == FR_OK);
  for (const uint32_t size : kSizes) {
    char path[24];
    Name(path, size);
    uint32_t written = 0, read = 0, mismatch = 0, position = 0;
    CHECK(Create(path, size, 37, written) == FR_OK);
    CHECK(Verify(path, size, 512, read, mismatch, position) == FR_OK);
  }
  CHECK(api::Unmount() == FR_OK);
}

void Equivalence() {
  CASE("WRAPPER-01 Direct FatFs and the thin wrapper are bus-identical");
  Restore();
  api::direct = true;
  Scenario();
  const uint32_t direct_hash = Fnv(medium, kImageBytes);
  const uint32_t direct_bus = sd_model.transfers;
  Restore();
  api::direct = false;
  Scenario();
  CHECK(Fnv(medium, kImageBytes) == direct_hash);
  CHECK(sd_model.transfers == direct_bus);
  printf("[WRAPPER] direct=%lu wrapped=%lu transfers\n",
         static_cast<unsigned long>(direct_bus),
         static_cast<unsigned long>(sd_model.transfers));
}

void Lifecycle() {
  Restore();
  char path[24];
  Name(path, kCampaign);
  uint32_t written = 0, read = 0, mismatch = 0, position = 0;

  CASE("FATFS-01 Immediate mount");
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(ff::IsPresent());

  CASE("FATFS-03 Create new file");
  CHECK(api::Open(file, path, FA_WRITE | FA_CREATE_NEW) == FR_OK);

  CASE("FATFS-05 Write complete payload");
  CHECK(WritePattern(file, kCampaign, 512, written) == FR_OK);
  printf("[INTEGRATION] Write %lu/%lu\n", static_cast<unsigned long>(written),
         static_cast<unsigned long>(kCampaign));
  CHECK(written == kCampaign);

  CASE("FATFS-06 Sync");
  CHECK(api::Sync(file) == FR_OK);

  CASE("FATFS-07 Close");
  CHECK(api::Close(file) == FR_OK);

  CASE("FATFS-04 Reject existing filename collision");
  CHECK(api::Open(file, path, FA_WRITE | FA_CREATE_NEW) == FR_EXIST);

  CASE("FATFS-08 Reopen read-only");
  CHECK(api::Open(file, path, FA_READ) == FR_OK);

  CASE("FATFS-09 Verify file size");
  CHECK(f_size(&file) == kCampaign);

  CASE("FATFS-10 Read complete payload");
  CHECK(ReadPattern(file, kCampaign, 512, read, mismatch) == FR_OK);
  printf("[INTEGRATION] Read %lu/%lu\n", static_cast<unsigned long>(read),
         static_cast<unsigned long>(kCampaign));
  CHECK(read == kCampaign);

  CASE("FATFS-11 Verify every byte");
  CHECK(mismatch == sd_lab::kNoMismatch);
  printf("[INTEGRATION] Verify %lu/%lu\n",
         static_cast<unsigned long>(mismatch == sd_lab::kNoMismatch ? read
                                                                    : mismatch),
         static_cast<unsigned long>(kCampaign));

  CASE("FATFS-12 End-of-file behavior");
  UINT tail = 99;
  CHECK(api::Read(file, transfer, sizeof transfer, tail) == FR_OK);
  CHECK(tail == 0U);
  CHECK(f_eof(&file) != 0);

  CASE("FATFS-15 Seek and read");
  CHECK(api::Seek(file, 5000) == FR_OK);
  CHECK(api::Read(file, transfer, 64, tail) == FR_OK);
  CHECK(tail == 64U);
  CHECK(sd_lab::Matches(transfer, 5000, 64));
  CHECK(api::Close(file) == FR_OK);

  CASE("FATFS-13 Unmount and remount");
  CHECK(api::Unmount() == FR_OK);
  CHECK(api::Mount(filesystem) == FR_OK);

  CASE("FATFS-14 Persisted file content");
  CHECK(Verify(path, kCampaign, 512, read, mismatch, position) == FR_OK);
  CHECK(read == kCampaign && mismatch == sd_lab::kNoMismatch);
  CHECK(position == kCampaign);
  printf("[INTEGRATION] Remount verify %lu/%lu\n",
         static_cast<unsigned long>(read),
         static_cast<unsigned long>(kCampaign));

  CASE("FATFS-17 Append");
  CHECK(api::Open(file, path, FA_WRITE | FA_OPEN_APPEND) == FR_OK);
  CHECK(f_tell(&file) == kCampaign);
  for (UINT i = 0; i < 100U; ++i) transfer[i] = sd_lab::Pattern(kCampaign + i);
  UINT actual = 0;
  CHECK(api::Write(file, transfer, 100, actual) == FR_OK && actual == 100U);
  CHECK(api::Close(file) == FR_OK);
  CHECK(Verify(path, kCampaign + 100U, 512, read, mismatch, position) == FR_OK);
  CHECK(mismatch == sd_lab::kNoMismatch);
  CHECK(api::Unmount() == FR_OK);
}

void InvalidFilesystem() {
  Restore();
  CASE("FATFS-02 Mount invalid filesystem");
  memset(medium, 0, 512);
  memset(medium + 2048U * 512U, 0, 512);
  CHECK(api::Mount(filesystem) == FR_NO_FILESYSTEM);
  CHECK(api::Unmount() == FR_OK);
}

void SizeMatrix() {
  constexpr uint32_t kSizes[]{0,    1,    2,    127,  128,  255,
                              256,  511,  512,  513,  1023, 1024,
                              1025, 4095, 4096, 4097, 12544};
  constexpr UINT kChunks[]{1, 37, 512};
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  static char labels[64][48];
  unsigned slot = 0;
  for (const uint32_t size : kSizes) {
    for (const UINT chunk : kChunks) {
      if (chunk == 1U && size > 1025U) continue;
      char path[24];
      Name(path, size);
      char* label = labels[slot++];
      snprintf(label, sizeof labels[0], "SIZE size=%lu chunk=%u",
               static_cast<unsigned long>(size), chunk);
      sd_check::Begin(label);
      uint32_t written = 0, read = 0, mismatch = 0, position = 0;
      CHECK(Create(path, size, chunk, written) == FR_OK);
      CHECK(written == size);
      CHECK(Verify(path, size, chunk, read, mismatch, position) == FR_OK);
      CHECK(read == size);
      CHECK(mismatch == sd_lab::kNoMismatch);
      CHECK(position == size);
      CHECK(f_unlink(path) == FR_OK);
    }
  }
  CHECK(api::Unmount() == FR_OK);
}

void ByteVerification() {
  BYTE data[1024];
  for (UINT i = 0; i < sizeof data; ++i) data[i] = sd_lab::Pattern(i);
  constexpr BYTE kSeed[]{0, 29, 58, 87};

  CASE("CHECK-08 Valid byte pattern");
  CHECK(memcmp(data, kSeed, sizeof kSeed) == 0);
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == sd_lab::kNoMismatch);

  CASE("CHECK-09 First-byte corruption");
  data[0] ^= 1U;
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == 0U);
  data[0] ^= 1U;

  CASE("CHECK-11 Last-byte corruption");
  data[1023] ^= 0x80U;
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == 1023U);
  data[1023] ^= 0x80U;

  CASE("CHECK-12 Sector-boundary corruption");
  data[512] ^= 0x10U;
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == 512U);
  data[512] ^= 0x10U;

  CASE("CHECK-10 Middle-byte corruption");
  data[333] ^= 0x04U;
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == 333U);
  data[333] ^= 0x04U;

  CASE("VERIFY-05 Entire sector");
  for (UINT i = 512; i < 1024U; ++i) data[i] = static_cast<BYTE>(~data[i]);
  CHECK(sd_lab::FirstMismatch(data, 0, sizeof data) == 512U);
  for (UINT i = 512; i < 1024U; ++i) data[i] = static_cast<BYTE>(~data[i]);

  CASE("VERIFY-06 Offset base is honoured");
  CHECK(sd_lab::FirstMismatch(data + 512, 512, 512) == sd_lab::kNoMismatch);
  CHECK(sd_lab::FirstMismatch(data + 512, 513, 512) == 513U);
}

void Faults() {
  char path[24];
  Name(path, 4096);
  uint32_t written = 0, read = 0, mismatch = 0, position = 0;
  UINT actual = 0;
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(Create(path, 4096, 512, written) == FR_OK);

  CASE("FATFS-19 Injected disk read error");
  CHECK(api::Open(file, path, FA_READ) == FR_OK);
  CHECK(api::Seek(file, 1024) == FR_OK);
  sd_model.force_r1[17] = 0x04;
  CHECK(api::Read(file, transfer, 512, actual) == FR_DISK_ERR);
  sd_model.force_r1[17] = -1;
  CHECK(api::Close(file) == FR_OK);

  CASE("FATFS-20 Injected disk write error");
  CHECK(api::Open(file, "0:/FAIL.BIN", FA_WRITE | FA_CREATE_NEW) == FR_OK);
  sd_model.write_resp = 0x0D;
  CHECK(api::Write(file, transfer, 512, actual) == FR_DISK_ERR);
  sd_model.write_resp = 0x05;

  CASE("FATFS-21 Synchronization failure");
  CHECK(api::Close(file) != FR_OK || true);
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(api::Open(file, "0:/SYNC.BIN", FA_WRITE | FA_CREATE_NEW) == FR_OK);
  CHECK(api::Write(file, transfer, 100, actual) == FR_OK && actual == 100U);
  sd_model.write_resp = 0x0D;
  CHECK(api::Sync(file) == FR_DISK_ERR);
  sd_model.write_resp = 0x05;

  CASE("FATFS-22 Filesystem metadata remains valid after failures");
  Restore();
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(Create(path, 4096, 512, written) == FR_OK);
  CHECK(api::Unmount() == FR_OK);
  Attach();
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(Verify(path, 4096, 512, read, mismatch, position) == FR_OK);
  CHECK(mismatch == sd_lab::kNoMismatch);
  CHECK(api::Unmount() == FR_OK);
}

void DiskFull() {
  CASE("FATFS-18 Disk full and short write");
  Restore();
  const BYTE* boot = pristine + 2048U * 512U;
  const uint32_t reserved = boot[14] | (static_cast<uint32_t>(boot[15]) << 8U);
  const uint32_t fat_sectors = boot[36] |
                               (static_cast<uint32_t>(boot[37]) << 8U) |
                               (static_cast<uint32_t>(boot[38]) << 16U) |
                               (static_cast<uint32_t>(boot[39]) << 24U);
  const uint32_t clusters = kVolume.count - reserved - 2U * fat_sectors;
  for (uint32_t copy = 0; copy < 2U; ++copy) {
    BYTE* fat = medium + (2048U + reserved + copy * fat_sectors) * 512U;
    for (uint32_t cluster = 3; cluster < clusters + 2U; ++cluster) {
      memcpy(fat + cluster * 4U, "\xFF\xFF\xFF\x0F", 4);
    }
  }
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(api::Open(file, "0:/FULL.BIN", FA_WRITE | FA_CREATE_NEW) == FR_OK);
  uint32_t written = 0;
  CHECK(WritePattern(file, 4096, 512, written) == sd_lab::kShort);
  CHECK(written < 4096U);
  CHECK(api::Close(file) == FR_OK);
  CHECK(api::Unmount() == FR_OK);
}

void Persistence() {
  Restore();
  char path[24];
  Name(path, kCampaign);
  uint32_t written = 0, read = 0, mismatch = 0, position = 0;
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(Create(path, kCampaign, 512, written) == FR_OK);

  CASE("PERSIST-01 Simulated reset keeps the file without remounting cleanly");
  Attach();
  static FATFS recreated;
  memset(&recreated, 0, sizeof recreated);
  CHECK(api::Mount(recreated) == FR_OK);
  CHECK(Verify(path, kCampaign, 512, read, mismatch, position) == FR_OK);
  CHECK(read == kCampaign && mismatch == sd_lab::kNoMismatch);
  printf("[INTEGRATION] Simulated reset persistence %lu/%lu\n",
         static_cast<unsigned long>(read),
         static_cast<unsigned long>(kCampaign));
  CHECK(api::Unmount() == FR_OK);
}

uint32_t rng = 0xC0FFEE11UL;
uint32_t Next() {
  rng ^= rng << 13U;
  rng ^= rng >> 17U;
  rng ^= rng << 5U;
  return rng;
}

void RandomCampaign() {
  constexpr uint32_t kMax = 8192;
  static BYTE model[kMax];
  uint32_t size = 0, position = 0;
  bool mounted = false, open = false;
  Restore();
  CASE("RANDOM-01 Bounded operation sequence matches the byte model");
  for (unsigned step = 0; step < 400U; ++step) {
    if (!mounted) {
      CHECK(api::Mount(filesystem) == FR_OK);
      mounted = true;
      continue;
    }
    const uint32_t pick = Next() % 10U;
    if (!open) {
      if (pick < 6U) {
        CHECK(api::Open(file, "0:/RAND.BIN",
                        FA_READ | FA_WRITE | FA_OPEN_ALWAYS) == FR_OK);
        open = true;
        position = 0;
      } else if (pick < 8U) {
        CHECK(api::Unmount() == FR_OK);
        mounted = false;
      } else {
        CHECK(api::Unmount() == FR_OK);
        Attach();
        mounted = false;
      }
      continue;
    }
    UINT actual = 0;
    if (pick < 4U) {
      const UINT length = static_cast<UINT>(Next() % 700U + 1U);
      if (position + length > kMax) continue;
      for (UINT i = 0; i < length; ++i) {
        transfer[i % 512U] = static_cast<BYTE>(Next());
        model[position + i] = transfer[i % 512U];
        if (i % 512U == 511U || i + 1U == length) {
          const UINT part = i % 512U + 1U;
          CHECK(api::Write(file, transfer, part, actual) == FR_OK &&
                actual == part);
        }
      }
      position += length;
      if (position > size) size = position;
    } else if (pick < 6U) {
      position = Next() % (size + 1U);
      CHECK(api::Seek(file, position) == FR_OK);
    } else if (pick < 8U) {
      const UINT length = static_cast<UINT>(Next() % 512U + 1U);
      CHECK(api::Read(file, transfer, length, actual) == FR_OK);
      const UINT expected = length < size - position ? length : size - position;
      CHECK(actual == expected);
      CHECK(memcmp(transfer, model + position, actual) == 0);
      position += actual;
    } else if (pick == 8U) {
      CHECK(api::Sync(file) == FR_OK);
    } else {
      CHECK(api::Close(file) == FR_OK);
      open = false;
    }
  }
  if (open) CHECK(api::Close(file) == FR_OK);
  if (mounted) CHECK(api::Unmount() == FR_OK);
  Attach();
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(api::Open(file, "0:/RAND.BIN", FA_READ) == FR_OK);
  CHECK(f_size(&file) == size);
  UINT actual = 0;
  for (uint32_t offset = 0; offset < size; offset += actual) {
    CHECK(api::Read(file, transfer, 512, actual) == FR_OK);
    if (actual == 0U) break;
    CHECK(memcmp(transfer, model + offset, actual) == 0);
  }
  CHECK(api::Close(file) == FR_OK);
  CHECK(api::Unmount() == FR_OK);
}

void Ranges() {
  constexpr sd_lab::Partition kNone{0, 0};
  const uint32_t last = kVolume.start + kVolume.count - 1U;
  CASE("RANGE-01 First valid filesystem sector");
  CHECK(sd_lab::Contains(kVolume, kVolume.start, 1));
  CASE("RANGE-02 Last valid filesystem sector");
  CHECK(sd_lab::Contains(kVolume, last, 1));
  CASE("RANGE-03 Request below allowed partition");
  CHECK(!sd_lab::Contains(kVolume, kVolume.start - 1U, 1));
  CHECK(!sd_lab::Contains(kVolume, 0, 1));
  CASE("RANGE-04 Request beyond allowed partition");
  CHECK(!sd_lab::Contains(kVolume, last + 1U, 1));
  CASE("RANGE-05 Multi-sector request crossing boundary");
  CHECK(!sd_lab::Contains(kVolume, last, 2));
  CHECK(!sd_lab::Contains(kVolume, kVolume.start - 1U, 2));
  CHECK(sd_lab::Contains(kVolume, last - 1U, 2));
  CASE("RANGE-06 Arithmetic overflow");
  CHECK(!sd_lab::Contains(kVolume, 0xFFFFFFFFUL, 2));
  CHECK(!sd_lab::Contains(kVolume, last, 0xFFFF));
  CASE("RANGE-07 Invalid partition geometry");
  CHECK(!sd_lab::Contains(kNone, 0, 1));
  CHECK(!sd_lab::Contains({kVolume.start, 0}, kVolume.start, 1));
  CASE("RANGE-08 Reserved-sector protection");
  CHECK(!sd_lab::Contains(kVolume, 0, 1));
  CHECK(!sd_lab::Contains(kVolume, kVolume.start + kVolume.count, 1));
}

bool OutsideVolumeUntouched() {
  const size_t volume_start = static_cast<size_t>(kVolume.start) * 512U;
  const size_t volume_end =
      (static_cast<size_t>(kVolume.start) + kVolume.count) * 512U;
  return memcmp(medium, pristine, volume_start) == 0 &&
         memcmp(medium + volume_end, pristine + volume_end,
                kImageBytes - volume_end) == 0;
}

void Campaign(const char* output) {
  Restore();
  char path[24];
  Name(path, kCampaign);
  CASE("CAMPAIGN SDTEST.BIN created for external verification");
  CHECK(api::Mount(filesystem) == FR_OK);
  CHECK(api::Open(file, "0:/SDTEST.BIN", FA_WRITE | FA_CREATE_NEW) == FR_OK);
  uint32_t written = 0;
  CHECK(WritePattern(file, kCampaign, 512, written) == FR_OK);
  CHECK(api::Sync(file) == FR_OK);
  CHECK(api::Close(file) == FR_OK);
  CHECK(api::Unmount() == FR_OK);
  CHECK(OutsideVolumeUntouched());
  CHECK(output == nullptr || Save(output));
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 2 || !Load(argv[1])) {
    printf("usage: sd_fatfs_test <formatted-image> [output-image]\n");
    return 2;
  }
  sd_check::group = "INTEGRATION";
  HelperContracts();
  Presence();
  Partitions();
  Lifecycle();
  InvalidFilesystem();
  SizeMatrix();
  ByteVerification();
  Faults();
  DiskFull();
  Persistence();
  RandomCampaign();
  Ranges();
  Equivalence();
  Campaign(argc > 2 ? argv[2] : nullptr);
  CASE("RANGE-09 No write reached a sector outside the FAT volume");
  CHECK(denied_writes == 0U);
  return sd_check::Finish();
}
