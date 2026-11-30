#include "sd_link.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "crc32.h"
#include "sender/updi_block.h"

namespace {

constexpr uint32_t kSectors = 64U;

// A card in memory. Writes are refused outside the armed window, like the
// firmware's diskio gate.
struct Card {
  uint8_t data[kSectors][512]{};
  uint32_t window_start = 0U, window_count = 0U;
  bool fail_write = false, corrupt_write = false, fail_read = false;
  // Last SD command, its R1 response and the driver status, as the firmware reports them.
  uint32_t Detail() const { return 0x0011FF02U; }

  uint32_t Sectors() const { return kSectors; }
  bool Read(uint32_t lba, uint8_t* out) {
    if (lba >= kSectors || fail_read) return false;
    memcpy(out, data[lba], 512U);
    return true;
  }
  void Allow(uint32_t start, uint32_t count) {
    window_start = start;
    window_count = count;
  }
  bool Write(uint32_t lba, const uint8_t* in) {
    if (fail_write || lba < window_start || lba - window_start >= window_count)
      return false;
    memcpy(data[lba], in, 512U);
    if (corrupt_write) data[lba][7] ^= 1U;
    return true;
  }
};

struct Rig {
  fota::UpdiBlock block;
  Card card;
  uint8_t buffer[512]{};
  sd_lab::SdLink<fota::UpdiBlock, Card> link{block, card, buffer};
  Rig() { block.Init(); }

  // The host sends one frame and collects the one line the firmware answers.
  const char* Ask(const char* frame) {
    fota::UpdiMailbox& box = block.mailbox();
    const size_t length = strlen(frame);
    memcpy(box.rx, frame, length);
    box.rx[length] = '\n';
    box.rx_len = static_cast<uint8_t>(length + 1U);
    box.rx_full = 1U;
    link.Service();
    assert(box.rx_full == 0U);
    static char reply[160];
    if (box.tx_full == 0U) return "";
    memcpy(reply, box.tx, box.tx_len);
    reply[box.tx_len - 1U] = '\0';
    box.tx_full = 0U;
    return reply;
  }
  uint32_t Crc() const {
    return crc::crc32_finalize(
        crc::crc32_update(buffer, sizeof buffer, crc::CRC32_INITIAL));
  }
};

void AnnounceReportsCapacityAndBufferAddress() {
  Rig rig;
  rig.link.Announce();
  char expected[64];
  snprintf(expected, sizeof expected, "SD READY 00000040 %04X",
           static_cast<unsigned>(reinterpret_cast<uintptr_t>(rig.buffer) &
                                 0xFFFFU));
  fota::UpdiMailbox& box = rig.block.mailbox();
  assert(box.tx_full == 1U);
  assert(strncmp(reinterpret_cast<const char*>(box.tx), expected,
                 strlen(expected)) == 0);
}

void StatusRepeatsTheAnnouncement() {
  Rig rig;
  assert(strncmp(rig.Ask("@S"), "SD READY 00000040 ", 18U) == 0);
  assert(strcmp(rig.Ask("@S x"), "SD ERROR frame") == 0);
}

void ReadReturnsTheSectorInTheBufferWithItsCrc() {
  Rig rig;
  for (uint16_t i = 0U; i < 512U; ++i) rig.card.data[5][i] = uint8_t(i * 3U);
  const char* reply = rig.Ask("@R 00000005");
  char expected[40];
  snprintf(expected, sizeof expected, "SD R 00000005 %08X", rig.Crc());
  assert(strcmp(reply, expected) == 0);
  assert(rig.buffer[10] == uint8_t(30U));
}

void DiskFailureReportsTheLastSdCommandAndResponse() {
  Rig rig;
  rig.card.fail_read = true;
  assert(strcmp(rig.Ask("@R 00000005"), "SD ERROR read 0011FF02") == 0);
}

void ReadBeyondTheCardIsRefused() {
  Rig rig;
  assert(strcmp(rig.Ask("@R 00000040"), "SD ERROR range") == 0);
}

void WriteNeedsAnArmedWindow() {
  Rig rig;
  memset(rig.buffer, 0xA5, sizeof rig.buffer);
  char frame[40];
  snprintf(frame, sizeof frame, "@W 00000003 %08X", rig.Crc());
  assert(strcmp(rig.Ask(frame), "SD ERROR window") == 0);
  assert(rig.card.data[3][0] == 0U);
}

void ArmedWriteIsVerifiedByReadback() {
  Rig rig;
  assert(strcmp(rig.Ask("@A 00000003 00000002"), "SD ARMED 00000003 00000002") ==
         0);
  memset(rig.buffer, 0xA5, sizeof rig.buffer);
  const uint32_t crc = rig.Crc();
  char frame[40], expected[40];
  snprintf(frame, sizeof frame, "@W 00000004 %08X", crc);
  snprintf(expected, sizeof expected, "SD W 00000004 %08X", crc);
  assert(strcmp(rig.Ask(frame), expected) == 0);
  assert(rig.card.data[4][100] == 0xA5U);
  snprintf(frame, sizeof frame, "@W 00000005 %08X", crc);  // outside the window
  assert(strcmp(rig.Ask(frame), "SD ERROR window") == 0);
  assert(rig.card.data[5][0] == 0U);
}

void CorruptHostBufferIsNotWritten() {
  Rig rig;
  rig.Ask("@A 00000003 00000001");
  memset(rig.buffer, 0x11, sizeof rig.buffer);
  char frame[40];
  snprintf(frame, sizeof frame, "@W 00000003 %08X", rig.Crc() ^ 1U);
  assert(strcmp(rig.Ask(frame), "SD ERROR crc") == 0);
  assert(rig.card.data[3][0] == 0U);
}

void WriteFailureAndReadbackMismatchAreReported() {
  Rig rig;
  rig.Ask("@A 00000003 00000001");
  memset(rig.buffer, 0x22, sizeof rig.buffer);
  char frame[40];
  snprintf(frame, sizeof frame, "@W 00000003 %08X", rig.Crc());
  rig.card.fail_write = true;
  assert(strcmp(rig.Ask(frame), "SD ERROR write 0011FF02") == 0);
  rig.card.fail_write = false;
  rig.card.corrupt_write = true;
  assert(strcmp(rig.Ask(frame), "SD ERROR verify 0011FF02") == 0);
}

void WindowMustFitTheCard() {
  Rig rig;
  assert(strcmp(rig.Ask("@A 0000003F 00000002"), "SD ERROR range") == 0);
  assert(strcmp(rig.Ask("@A 00000001 00000000"), "SD ERROR range") == 0);
}

void MalformedFramesAreRejectedAndTheNextOneWorks() {
  Rig rig;
  assert(strcmp(rig.Ask("@R 5"), "SD ERROR frame") == 0);
  assert(strcmp(rig.Ask("@R 0000000g"), "SD ERROR frame") == 0);
  assert(strcmp(rig.Ask("@R 0000000a"), "SD ERROR frame") == 0);
  assert(strcmp(rig.Ask("@X"), "SD ERROR frame") == 0);
  assert(strcmp(rig.Ask("@R 00000001 extra"), "SD ERROR frame") == 0);
  assert(strncmp(rig.Ask("@R 00000001"), "SD R 00000001", 13U) == 0);
}

}  // namespace

int main() {
  AnnounceReportsCapacityAndBufferAddress();
  StatusRepeatsTheAnnouncement();
  ReadReturnsTheSectorInTheBufferWithItsCrc();
  DiskFailureReportsTheLastSdCommandAndResponse();
  ReadBeyondTheCardIsRefused();
  WriteNeedsAnArmedWindow();
  ArmedWriteIsVerifiedByReadback();
  CorruptHostBufferIsNotWritten();
  WriteFailureAndReadbackMismatchAreReported();
  WindowMustFitTheCard();
  MalformedFramesAreRejectedAndTheNextOneWorks();
  return 0;
}
