#include <raw-storage.h>
#include <string.h>

#include "sd_check.h"

namespace {

// The FatFs disk driver is the only SD driver; RawStorage reaches it through
// the diskio contract, so the test supplies the card behind those functions.
struct Card {
  static constexpr uint32_t kSectors = 8;
  uint8_t medium[kSectors][512]{};
  uint32_t fail_read_at = 0xFFFFFFFFUL;
  uint32_t fail_write_at = 0xFFFFFFFFUL;
  unsigned reads = 0;
  unsigned writes = 0;
  bool absent = false;
} card;

void Reset() { card = Card{}; }

uint8_t Byte(unsigned i) { return static_cast<uint8_t>(i * 13U + 5U); }

void Open() {
  Reset();
  RawStorage raw;
  CASE("RAW-00 Open reports the card capacity in sectors");
  CHECK(raw.open() == Card::kSectors);
  card.absent = true;
  RawStorage missing;
  CHECK(missing.open() == 0U);
}

void Contracts() {
  uint8_t out[1100];
  uint8_t in[1100];
  for (unsigned i = 0; i < sizeof in; ++i) in[i] = Byte(i);

  Reset();
  RawStorage raw;
  CASE("RAW-01 Write and read across sector boundaries");
  CHECK(raw.write(500, in, 1100));
  CHECK(raw.sync());
  CHECK(raw.read(500, out, 1100));
  CHECK(memcmp(in, out, 1100) == 0);
  CHECK(memcmp(card.medium[0] + 500, in, 12) == 0);
  CHECK(memcmp(card.medium[1], in + 12, 512) == 0);

  CASE("RAW-02 Partial block write preserves neighbours");
  Reset();
  memset(card.medium[2], 0xA5, 512);
  RawStorage partial;
  CHECK(partial.write(2 * 512 + 100, in, 10));
  CHECK(card.medium[2][99] == 0xA5 && card.medium[2][110] == 0xA5);
  CHECK(memcmp(card.medium[2] + 100, in, 10) == 0);

  CASE("RAW-03 Read failure is propagated");
  Reset();
  card.fail_read_at = 1;
  RawStorage failing_read;
  CHECK(!failing_read.read(512, out, 4));
  CHECK(!failing_read.read(500, out, 40));

  CASE("RAW-04 Write failure is propagated and sync reports it");
  Reset();
  card.fail_write_at = 3;
  RawStorage failing_write;
  CHECK(!failing_write.write(3 * 512, in, 512));
  CHECK(!failing_write.sync());
  CHECK(failing_write.write(0, in, 512));
  CHECK(failing_write.sync());

  CASE("RAW-05 Read-modify-write read failure writes nothing");
  Reset();
  card.fail_read_at = 4;
  RawStorage rmw;
  CHECK(!rmw.write(4 * 512 + 3, in, 5));
  CHECK(card.writes == 0U);

  CASE("RAW-06 Invalid arguments");
  Reset();
  RawStorage args;
  CHECK(!args.read(0, nullptr, 4));
  CHECK(!args.write(0, nullptr, 4));
  CHECK(args.read(0, nullptr, 0));
  CHECK(!args.read((static_cast<uint64_t>(UINT32_MAX) + 1U) * 512U, out, 1));
  CHECK(
      !args.write((static_cast<uint64_t>(UINT32_MAX) + 1U) * 512U - 1U, in, 2));
  CHECK(!args.write(Card::kSectors * 512U - 1U, in, 2));
  CHECK(card.writes == 1U);

  CASE("RAW-07 Failed write leaves no stale cache");
  Reset();
  RawStorage cache;
  CHECK(cache.write(0, in, 512));
  card.fail_write_at = 0;
  CHECK(!cache.write(0, in + 1, 512));
  CHECK(cache.read(0, out, 512));
  CHECK(memcmp(out, in, 512) == 0);

  CASE("RAW-08 sync drops the cache");
  Reset();
  RawStorage sync_cache;
  CHECK(sync_cache.write(0, in, 16));
  card.medium[0][0] ^= 0xFF;
  CHECK(sync_cache.sync());
  CHECK(sync_cache.read(0, out, 1));
  CHECK(out[0] == static_cast<uint8_t>(in[0] ^ 0xFFU));

  CASE("RAW-09 Persistence across a simulated reset");
  Reset();
  {
    RawStorage before;
    CHECK(before.write(700, in, 300));
    CHECK(before.sync());
  }
  RawStorage after;
  CHECK(after.read(700, out, 300));
  CHECK(memcmp(in, out, 300) == 0);
}

}  // namespace

extern "C" {
DSTATUS disk_initialize(BYTE) { return card.absent ? STA_NOINIT : 0; }
DSTATUS disk_status(BYTE) { return card.absent ? STA_NOINIT : 0; }
DRESULT disk_read(BYTE, BYTE* data, LBA_t sector, UINT count) {
  if (count != 1U) return RES_PARERR;
  ++card.reads;
  if (sector >= Card::kSectors || sector == card.fail_read_at) return RES_ERROR;
  memcpy(data, card.medium[sector], 512);
  return RES_OK;
}
DRESULT disk_write(BYTE, const BYTE* data, LBA_t sector, UINT count) {
  if (count != 1U) return RES_PARERR;
  ++card.writes;
  if (sector >= Card::kSectors || sector == card.fail_write_at)
    return RES_ERROR;
  memcpy(card.medium[sector], data, 512);
  return RES_OK;
}
DRESULT disk_ioctl(BYTE, BYTE command, void* out) {
  if (command != GET_SECTOR_COUNT) return RES_PARERR;
  *static_cast<LBA_t*>(out) = Card::kSectors;
  return RES_OK;
}
}

int main() {
  sd_check::group = "RAWSTORAGE";
  Open();
  Contracts();
  return sd_check::Finish();
}
