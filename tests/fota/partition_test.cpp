#include <assert.h>
#include <string.h>

#include "byte_codec.h"
#include "receiver/app/fota_storage.h"

using core::StoreLittleEndian16;
using core::StoreLittleEndian32;

namespace {

using namespace fota::config;
constexpr uint32_t kFatStart = 2048U;
constexpr uint32_t kFatSectors = 126976U;
constexpr uint32_t kRawStart = kFatStart + kFatSectors;
constexpr uint32_t kRawSectors = 416U;
constexpr uint64_t kRawBase = static_cast<uint64_t>(kRawStart) * 512U;

struct Card {
  uint8_t mbr[512]{};
  uint8_t fat[512]{};
  uint64_t last_offset = 0U;
  unsigned writes = 0U;

  bool read(uint64_t offset, uint8_t* out, uint16_t length) {
    if (offset == 0U || offset == kFatStart * 512U) {
      memcpy(out, offset == 0U ? mbr : fat, length);
    }
    last_offset = offset;
    return true;
  }
  bool write(uint64_t offset, const uint8_t*, uint16_t) {
    ++writes;
    last_offset = offset;
    return true;
  }
};

void Partition(uint8_t* entry, uint8_t type, uint32_t start, uint32_t sectors) {
  entry[4] = type;
  StoreLittleEndian32(entry + 8, start);
  StoreLittleEndian32(entry + 12, sectors);
}

Card ValidCard() {
  Card card{};
  Partition(card.mbr + 446, 0x0CU, kFatStart, kFatSectors);
  Partition(card.mbr + 462, 0xDAU, kRawStart, kRawSectors);
  card.mbr[510] = card.fat[510] = 0x55U;
  card.mbr[511] = card.fat[511] = 0xAAU;
  StoreLittleEndian16(card.fat + 11, 512U);
  card.fat[13] = 1U;
  StoreLittleEndian16(card.fat + 14, 32U);
  card.fat[16] = 2U;
  StoreLittleEndian32(card.fat + 32, kFatSectors);
  StoreLittleEndian32(card.fat + 36, 1000U);
  StoreLittleEndian32(card.fat + 44, 2U);
  return card;
}

void BoundsAndWriteProtection() {
  auto card = ValidCard();
  fota::FotaStorage<Card> storage(card);
  uint8_t data[2]{};
  assert(!storage.read(0U, data, 1U));
  assert(storage.Open(kRawStart + kRawSectors));
  assert(storage.write(0U, data, 1U) && card.last_offset == kRawBase);
  assert(storage.write(0x19FFFU, data, 1U));
  assert(!storage.write(0x19FFFU, data, 2U));
  assert(!storage.write(0x1A000U, data, 1U));
  assert(!storage.write(0x34000U, data, 1U));
  assert(!storage.write(UINT64_MAX, data, 1U));
  assert(!storage.write(0x19FFFU, data, UINT16_MAX));
  assert(card.writes == 2U);
  assert(storage.read(0x1A000U, data, 1U) &&
         card.last_offset == kRawBase + 0x1A000U);
  assert(storage.read(0x33FFFU, data, 1U));
  assert(!storage.read(0x33FFFU, data, 2U));
  assert(!storage.read(0x34000U, data, 1U));
  assert(!storage.read(UINT64_MAX, data, 1U));
}

void InvalidGeometry() {
  auto card = ValidCard();
  fota::FotaStorage<Card> storage(card);
  constexpr uint32_t capacity = kRawStart + kRawSectors;
  assert(!storage.Open(capacity - 1U));
  Partition(card.mbr + 462, 0xDAU, kRawStart + 1U, kRawSectors);
  assert(!storage.Open(capacity + 1U));
  Partition(card.mbr + 462, 0xDAU, kRawStart - 1U, kRawSectors);
  assert(!storage.Open(capacity));
  Partition(card.mbr + 462, 0xDAU, kRawStart, kRawSectors - 1U);
  assert(!storage.Open(capacity));
  card = ValidCard();
  Partition(card.mbr + 478, 0x83U, kRawStart, 1U);
  assert(!storage.Open(capacity));
  card = ValidCard();
  StoreLittleEndian16(card.fat + 11, 1024U);
  assert(!storage.Open(capacity));
  card = ValidCard();
  StoreLittleEndian32(card.fat + 32, kFatSectors + 1U);
  assert(!storage.Open(capacity));
  card = ValidCard();
  assert(storage.Open(capacity));
  card.mbr[511] = 0U;
  assert(!storage.Open(capacity));
  uint8_t byte{};
  assert(!storage.read(0U, &byte, 1U));
}

}  // namespace

int main() {
  BoundsAndWriteProtection();
  InvalidGeometry();
}
