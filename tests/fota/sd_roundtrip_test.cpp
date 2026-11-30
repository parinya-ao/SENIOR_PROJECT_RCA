#include "receiver/app/sd_roundtrip.h"

#include <assert.h>
#include <stdint.h>
#include <string.h>

namespace {

// In-memory file with switchable faults.
struct FakeIo {
  uint8_t data[4096]{};
  uint32_t size = 0, pos = 0;
  bool fail_create = false, short_write = false, flip_read = false;
  bool short_read = false;
  bool Create() {
    size = pos = 0;
    return !fail_create;
  }
  bool OpenRead() {
    pos = 0;
    return true;
  }
  uint16_t Write(const uint8_t* in, uint16_t n) {
    if (short_write && n > 1U) --n;
    memcpy(data + pos, in, n);
    pos += n;
    size = pos;
    return n;
  }
  uint16_t Read(uint8_t* out, uint16_t n) {
    if (short_read && n > 1U) --n;
    memcpy(out, data + pos, n);
    if (flip_read) out[0] ^= 0x01U;
    pos += n;
    return n;
  }
  uint32_t Size() const { return size; }
  bool Close() { return true; }
};

}  // namespace

int main() {
  uint8_t buffer[512];
  {
    FakeIo io;
    const auto r = fota::RoundTrip(io, buffer, sizeof buffer, 2048U);
    assert(r.ok && r.written == 2048U && r.read == 2048U && r.mismatches == 0U);
    assert(io.data[5] == fota::RoundTripByte(5U));
  }
  {  // a total that is not a multiple of the chunk
    FakeIo io;
    const auto r = fota::RoundTrip(io, buffer, sizeof buffer, 1000U);
    assert(r.ok && r.written == 1000U && r.read == 1000U);
  }
  {
    FakeIo io;
    io.fail_create = true;
    const auto r = fota::RoundTrip(io, buffer, sizeof buffer, 512U);
    assert(!r.ok && r.written == 0U);
  }
  {
    FakeIo io;
    io.short_write = true;
    assert(!fota::RoundTrip(io, buffer, sizeof buffer, 512U).ok);
  }
  {
    FakeIo io;
    io.flip_read = true;
    const auto r = fota::RoundTrip(io, buffer, sizeof buffer, 2048U);
    assert(!r.ok && r.mismatches == 4U && r.read == 2048U);
  }
  {
    FakeIo io;
    io.short_read = true;
    assert(!fota::RoundTrip(io, buffer, sizeof buffer, 512U).ok);
  }
}
