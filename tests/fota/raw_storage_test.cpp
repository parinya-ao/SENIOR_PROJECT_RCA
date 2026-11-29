#include <SD.h>
#include <raw-storage.h>
#include <string.h>

#include "sd_check.h"

namespace {

Sd2Card card;

void Reset() { card = Sd2Card{}; }

uint8_t Byte(unsigned i) { return static_cast<uint8_t>(i * 13U + 5U); }

void Contracts() {
  uint8_t out[1100];
  uint8_t in[1100];
  for (unsigned i = 0; i < sizeof in; ++i) in[i] = Byte(i);

  Reset();
  RawStorage raw(card);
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
  RawStorage partial(card);
  CHECK(partial.write(2 * 512 + 100, in, 10));
  CHECK(card.medium[2][99] == 0xA5 && card.medium[2][110] == 0xA5);
  CHECK(memcmp(card.medium[2] + 100, in, 10) == 0);

  CASE("RAW-03 Read failure is propagated");
  Reset();
  card.fail_read_at = 1;
  RawStorage failing_read(card);
  CHECK(!failing_read.read(512, out, 4));
  CHECK(!failing_read.read(500, out, 40));

  CASE("RAW-04 Write failure is propagated and sync reports it");
  Reset();
  card.fail_write_at = 3;
  RawStorage failing_write(card);
  CHECK(!failing_write.write(3 * 512, in, 512));
  CHECK(!failing_write.sync());
  CHECK(failing_write.write(0, in, 512));
  CHECK(failing_write.sync());

  CASE("RAW-05 Read-modify-write read failure writes nothing");
  Reset();
  card.fail_read_at = 4;
  RawStorage rmw(card);
  CHECK(!rmw.write(4 * 512 + 3, in, 5));
  CHECK(card.writes == 0U);

  CASE("RAW-06 Invalid arguments");
  Reset();
  RawStorage args(card);
  CHECK(!args.read(0, nullptr, 4));
  CHECK(!args.write(0, nullptr, 4));
  CHECK(args.read(0, nullptr, 0));
  CHECK(!args.read((static_cast<uint64_t>(UINT32_MAX) + 1U) * 512U, out, 1));
  CHECK(
      !args.write((static_cast<uint64_t>(UINT32_MAX) + 1U) * 512U - 1U, in, 2));
  CHECK(!args.write(Sd2Card::kSectors * 512U - 1U, in, 2));
  CHECK(card.writes == 1U);

  CASE("RAW-07 Failed write leaves no stale cache");
  Reset();
  RawStorage cache(card);
  CHECK(cache.write(0, in, 512));
  card.fail_write_at = 0;
  CHECK(!cache.write(0, in + 1, 512));
  CHECK(cache.read(0, out, 512));
  CHECK(memcmp(out, in, 512) == 0);

  CASE("RAW-08 sync drops the cache");
  Reset();
  RawStorage sync_cache(card);
  CHECK(sync_cache.write(0, in, 16));
  card.medium[0][0] ^= 0xFF;
  CHECK(sync_cache.sync());
  CHECK(sync_cache.read(0, out, 1));
  CHECK(out[0] == static_cast<uint8_t>(in[0] ^ 0xFFU));

  CASE("RAW-09 Persistence across a simulated reset");
  Reset();
  {
    RawStorage before(card);
    CHECK(before.write(700, in, 300));
    CHECK(before.sync());
  }
  RawStorage after(card);
  CHECK(after.read(700, out, 300));
  CHECK(memcmp(in, out, 300) == 0);
}

}  // namespace

int main() {
  sd_check::group = "RAWSTORAGE";
  Contracts();
  return sd_check::Finish();
}
