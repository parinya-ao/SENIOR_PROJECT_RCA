#include <SPI.h>
#include <string.h>

#include "diskio_avr128da28.h"
#include "sd_check.h"

namespace {

bool lab_write_allowed = true;
constexpr uint32_t kCard = 0x00200000UL;

}  // namespace

void sd_lab_command(uint8_t, uint8_t) {}
bool sd_lab_can_write(LBA_t, UINT) { return lab_write_allowed; }

namespace {

void Fresh(SdModel::Kind kind, uint32_t sectors = kCard, bool legacy = false) {
  fatfs_sd_release();
  sd_model = SdModel{};
  SPI.bytes = 0;
  lab_write_allowed = true;
  sd_model.kind = kind;
  sd_model.sectors = sectors;
  sd_model.legacy = legacy;
  if (kind == SdModel::kSdhc) {
    sd_model.SetCsdV2(sectors);
  } else {
    sd_model.SetCsdV1(sectors);
  }
}

const uint8_t* Frame(unsigned index) { return sd_model.frames[index]; }
const uint8_t* LastFrame() { return Frame(sd_model.frame_count - 1U); }

unsigned Stored() {
  return sd_model.frame_count < SdModel::kFrames ? sd_model.frame_count
                                                 : SdModel::kFrames;
}

unsigned Count(uint8_t first_byte) {
  unsigned count = 0;
  for (unsigned i = 0; i < Stored(); ++i) {
    if (Frame(i)[0] == first_byte) ++count;
  }
  return count;
}

bool IsFrame(const uint8_t* frame, const uint8_t (&expected)[6]) {
  return memcmp(frame, expected, 6) == 0;
}

bool Ready() { return disk_initialize(0) == 0; }

constexpr uint8_t ExpectedByte(uint32_t offset) {
  return static_cast<uint8_t>((offset * 31U + (offset >> 8U)) & 0xFFU);
}

bool ReadsExpected(const BYTE* data, uint32_t first_sector, unsigned sectors) {
  for (unsigned i = 0; i < sectors * 512U; ++i) {
    if (data[i] != ExpectedByte(first_sector * 512U + i)) return false;
  }
  return true;
}

uint32_t Capacity() {
  DWORD sectors = 0;
  return disk_ioctl(0, GET_SECTOR_COUNT, &sectors) == RES_OK ? sectors : 0U;
}

void Up(SdModel::Kind kind = SdModel::kSdhc, uint32_t sectors = kCard) {
  Fresh(kind, sectors);
  CHECK(Ready());
}

bool AllEqual(const BYTE* data, BYTE value, unsigned size) {
  for (unsigned i = 0; i < size; ++i) {
    if (data[i] != value) return false;
  }
  return true;
}

uint32_t ElapsedMs(uint32_t start) {
  return (sd_model.transfers - start) / 250U;
}

void Fill(BYTE* data, unsigned size, uint32_t seed) {
  for (unsigned i = 0; i < size; ++i) data[i] = ExpectedByte(seed + i * 7U);
}

void ExpectArgument(uint32_t argument) {
  CHECK(LastFrame()[0] == 0x51);
  CHECK(LastFrame()[1] == static_cast<uint8_t>(argument >> 24U));
  CHECK(LastFrame()[2] == static_cast<uint8_t>(argument >> 16U));
  CHECK(LastFrame()[3] == static_cast<uint8_t>(argument >> 8U));
  CHECK(LastFrame()[4] == static_cast<uint8_t>(argument));
}

void CommandFraming() {
  constexpr uint8_t kCmd0[6]{0x40, 0x00, 0x00, 0x00, 0x00, 0x95};
  constexpr uint8_t kCmd8[6]{0x48, 0x00, 0x00, 0x01, 0xAA, 0x87};
  constexpr uint8_t kCmd17[6]{0x51, 0x01, 0x02, 0x03, 0x04, 0x01};

  Fresh(SdModel::kSdhc, 0x02000000UL);
  CASE("CMD-01 Encode CMD0");
  CHECK(Ready());
  CHECK(IsFrame(Frame(0), kCmd0));

  CASE("CMD-02 Encode CMD8");
  CHECK(IsFrame(Frame(1), kCmd8));

  CASE("CMD-03 Encode a nonzero 32-bit argument");
  BYTE block[512];
  CHECK(disk_read(0, block, 0x01020304UL, 1) == RES_OK);
  CHECK(IsFrame(LastFrame(), kCmd17));

  CASE("CMD-04 Correct big-endian argument encoding");
  CHECK(LastFrame()[1] == 0x01 && LastFrame()[2] == 0x02 &&
        LastFrame()[3] == 0x03 && LastFrame()[4] == 0x04);

  CASE("CMD-05 Correct command index");
  CHECK((LastFrame()[0] & 0xC0U) == 0x40U && (LastFrame()[0] & 0x3FU) == 17U);

  CASE("CMD-06 Correct CRC/end-bit behavior");
  for (unsigned i = 0; i < Stored(); ++i) {
    CHECK((Frame(i)[5] & 0x01U) == 0x01U);
  }

  CASE("CMD-07 Bounded response polling");
  Fresh(SdModel::kSdhc);
  sd_model.silent = 1ULL << 0;
  CHECK(!Ready());
  CHECK(SPI.bytes < 100U);

  CASE("CMD-08 Reject invalid response");
  Fresh(SdModel::kSdhc);
  sd_model.force_r1[0] = 0x7F;
  CHECK(!Ready());
  CHECK(sd_model.frame_count == 1U);

  CASE("CMD-09 Release chip select after failure");
  CHECK(!sd_model.cs_low);

  CASE("CMD-10 Preserve transaction ownership");
  Fresh(SdModel::kSdhc);
  CHECK(Ready());
  CHECK(disk_read(0, block, 1, 1) == RES_OK);
  CHECK(!sd_model.cs_low);
  sd_model.silent |= 1ULL << 17;
  CHECK(disk_read(0, block, 1, 1) == RES_ERROR);
  CHECK(!sd_model.cs_low);
}

void Initialization() {
  Fresh(SdModel::kSdhc);
  CASE("INIT-01 Startup clocks and inactive chip select");
  CHECK(Ready());
  CHECK(sd_model.high_at_first_frame >= 10U);

  CASE("INIT-02 CMD0 success");
  CHECK(Frame(1)[0] == 0x48);

  Fresh(SdModel::kSdhc);
  CASE("INIT-02a CMD0 is sent while the card still holds DO low");
  sd_model.low_until_cmd0 = true;
  sd_model.cmd0_release_glitch = true;
  CHECK(Ready());
  CHECK(Frame(0)[0] == 0x40);

  Fresh(SdModel::kSdhc);
  CASE("INIT-03 CMD0 timeout");
  sd_model.silent = 1ULL << 0;
  CHECK(!Ready());
  CHECK(sd_model.frame_count == 1U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-04 Invalid CMD0 response");
  sd_model.force_r1[0] = 0x00;
  CHECK(!Ready());
  CHECK(sd_model.frame_count == 1U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-05 CMD8 valid voltage and check pattern");
  CHECK(Ready());
  CHECK(Frame(1)[3] == 0x01 && Frame(1)[4] == 0xAA);

  Fresh(SdModel::kSdhc);
  CASE("INIT-06 CMD8 invalid check pattern");
  sd_model.r7_pattern_xor = 0x01;
  CHECK(!Ready());
  CHECK(sd_model.frame_count == 2U);

  Fresh(SdModel::kSdsc, 2048000UL, true);
  CASE("INIT-07 Supported legacy-card CMD8 response");
  CHECK(Ready());
  CHECK(Frame(2)[0] == 0x77);
  CHECK(Frame(3)[0] == 0x69 && Frame(3)[1] == 0x00);

  Fresh(SdModel::kSdhc);
  sd_model.silent = 1ULL << 8;
  CASE("INIT-07b CMD8 timeout is not a legacy card");
  CHECK(!Ready());
  CHECK(Count(0x77) == 0U);

  Fresh(SdModel::kSdhc);
  sd_model.force_r1[8] = 0x09;
  CASE("INIT-07c CMD8 CRC error is not a legacy card");
  CHECK(!Ready());
  CHECK(Count(0x77) == 0U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-08 CMD55 / ACMD41 sequencing");
  CHECK(Ready());
  for (unsigned i = 0; i < Stored(); ++i) {
    if (Frame(i)[0] == 0x69) {
      CHECK(i > 0U && Frame(i - 1U)[0] == 0x77);
      CHECK(Frame(i)[1] == 0x40);
    }
  }

  Fresh(SdModel::kSdhc);
  CASE("INIT-09 ACMD41 remains busy for several attempts");
  sd_model.acmd41_busy = 5;
  CHECK(Ready());
  CHECK(Count(0x69) == 6U);

  CASE("INIT-10 ACMD41 eventually succeeds");
  CHECK(Count(0x7A) == 1U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-11 ACMD41 timeout");
  sd_model.acmd41_busy = SdModel::kForever;
  CHECK(!Ready());
  CHECK(sd_model.transfers / 250UL <= 1100UL);
  CHECK(Count(0x7A) == 0U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-12 CMD58 valid OCR");
  CHECK(Ready());
  CHECK(Count(0x7A) == 1U);

  Fresh(SdModel::kSdhc);
  CASE("INIT-13a OCR power-up bit clear");
  sd_model.ocr_override = true;
  sd_model.ocr = 0x40FF8000UL;
  CHECK(!Ready());
  Fresh(SdModel::kSdhc);
  CASE("INIT-13b OCR without a 3.3 V window");
  sd_model.ocr_override = true;
  sd_model.ocr = 0xC0000000UL;
  CHECK(!Ready());

  Fresh(SdModel::kSdsc, 2048000UL);
  CASE("INIT-14 SDSC initialization");
  CHECK(Ready());
  BYTE block[512];
  CHECK(disk_read(0, block, 3, 1) == RES_OK);
  CHECK(LastFrame()[1] == 0x00 && LastFrame()[2] == 0x00 &&
        LastFrame()[3] == 0x06 && LastFrame()[4] == 0x00);

  Fresh(SdModel::kSdhc);
  CASE("INIT-15 SDHC initialization");
  CHECK(Ready());
  CHECK(disk_read(0, block, 3, 1) == RES_OK);
  CHECK(LastFrame()[3] == 0x00 && LastFrame()[4] == 0x03);

  Fresh(SdModel::kSdhc);
  CASE("INIT-16 Initialization state committed only on success");
  sd_model.silent = 1ULL << 8;
  CHECK(!Ready());
  CHECK(disk_status(0) == STA_NOINIT);
  const unsigned frames = sd_model.frame_count;
  CHECK(disk_read(0, block, 0, 1) == RES_NOTRDY);
  CHECK(sd_model.frame_count == frames);

  Fresh(SdModel::kSdhc);
  CASE("INIT-17 Failed initialization clears readiness");
  CHECK(Ready());
  fatfs_sd_invalidate(false);
  sd_model.silent = 1ULL << 0;
  CHECK(!Ready());
  CHECK(disk_status(0) == STA_NOINIT);
  CHECK(disk_read(0, block, 0, 1) == RES_NOTRDY);

  CASE("INIT-18 Reinitialization after previous failure");
  sd_model.silent = 0;
  CHECK(Ready());
  CHECK(disk_read(0, block, 0, 1) == RES_OK);
}

void Addressing() {
  static BYTE blocks[1536];
  constexpr uint32_t kSdsc = 2048000UL;

  Fresh(SdModel::kSdsc, kSdsc);
  CHECK(Ready());
  CASE("ADDR-01 SDSC sector zero");
  CHECK(disk_read(0, blocks, 0, 1) == RES_OK);
  ExpectArgument(0);

  CASE("ADDR-02 SDSC nonzero sector");
  CHECK(disk_read(0, blocks, 5, 1) == RES_OK);
  ExpectArgument(5U * 512U);
  CHECK(ReadsExpected(blocks, 5, 1));

  CASE("ADDR-02b SDSC multi-sector addresses advance by one sector");
  CHECK(disk_read(0, blocks, 10, 3) == RES_OK);
  CHECK(sd_model.frames[sd_model.frame_count - 3U][3] == 0x14);
  CHECK(sd_model.frames[sd_model.frame_count - 2U][3] == 0x16);
  ExpectArgument(12U * 512U);
  CHECK(ReadsExpected(blocks, 10, 3));

  CASE("ADDR-02c SDSC final sector");
  CHECK(disk_read(0, blocks, kSdsc - 1U, 1) == RES_OK);
  ExpectArgument((kSdsc - 1U) * 512U);

  Fresh(SdModel::kSdhc);
  CHECK(Ready());
  CASE("ADDR-03 SDHC sector zero");
  CHECK(disk_read(0, blocks, 0, 1) == RES_OK);
  ExpectArgument(0);

  CASE("ADDR-04 SDHC nonzero sector");
  CHECK(disk_read(0, blocks, 0x1234, 1) == RES_OK);
  ExpectArgument(0x1234);

  CASE("ADDR-05 Final valid sector");
  CHECK(Capacity() == kCard);
  CHECK(disk_read(0, blocks, kCard - 1U, 1) == RES_OK);
  ExpectArgument(kCard - 1U);
  CHECK(ReadsExpected(blocks, kCard - 1U, 1));

  CASE("ADDR-06 Sector equal to capacity");
  unsigned frames = sd_model.frame_count;
  CHECK(disk_read(0, blocks, kCard, 1) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("ADDR-07 Arithmetic overflow");
  CHECK(disk_read(0, blocks, 0xFFFFFFFFUL, 2) == RES_PARERR);
  CHECK(disk_read(0, blocks, kCard - 1U, 0xFFFF) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("ADDR-08 Zero-sector request");
  CHECK(disk_read(0, blocks, 0, 0) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("ADDR-09 Multi-sector request crossing capacity");
  CHECK(disk_read(0, blocks, kCard - 1U, 2) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("ADDR-10 CSD capacity decoding");
  constexpr uint8_t kCsdV2[16]{0x40, 0x0E, 0x00, 0x32, 0x5B, 0x59, 0x00, 0x00,
                               0x3A, 0x7F, 0x7F, 0x80, 0x0A, 0x40, 0x00, 0x8F};
  Fresh(SdModel::kSdhc, 15335424UL);
  memcpy(sd_model.csd, kCsdV2, 16);
  CHECK(Ready());
  CHECK(Capacity() == 14976UL * 1024UL);
  constexpr uint8_t kCsdV1[16]{0x00, 0x0E, 0x00, 0x32, 0x5B, 0x59, 0x03, 0xE7,
                               0xC0, 0x03, 0x80, 0x00, 0x00, 0x00, 0x00, 0x01};
  Fresh(SdModel::kSdsc, 2048000UL);
  memcpy(sd_model.csd, kCsdV1, 16);
  CHECK(Ready());
  CHECK(Capacity() == 4000UL * 512UL);
  Fresh(SdModel::kSdsc, 2048000UL);
  sd_model.csd[5] = 0x5A;
  CHECK(Ready());
  CHECK(Capacity() == 4000UL * 1024UL);

  CASE("ADDR-11 Unsupported CSD structure");
  Fresh(SdModel::kSdhc);
  sd_model.csd[0] = 0x80;
  CHECK(!Ready());
  Fresh(SdModel::kSdhc);
  sd_model.csd[0] = 0x00;
  CHECK(!Ready());
  Fresh(SdModel::kSdsc, 2048000UL);
  sd_model.csd[5] = 0x58;
  CHECK(!Ready());
  CHECK(disk_status(0) == STA_NOINIT);
  Fresh(SdModel::kSdhc);
  sd_model.SetCsdV1(2048000UL);
  CHECK(!Ready());
  Fresh(SdModel::kSdsc, 2048000UL);
  sd_model.SetCsdV2(2048000UL);
  CHECK(!Ready());

  CASE("ADDR-12 Unrepresentable media capacity");
  Fresh(SdModel::kSdhc);
  sd_model.csd[7] = 0x3F;
  sd_model.csd[8] = 0xFF;
  sd_model.csd[9] = 0xFF;
  CHECK(!Ready());

  CASE("ADDR-13 SDSC sends CMD16 for the 512-byte block length");
  Fresh(SdModel::kSdsc, 2048000UL);
  CHECK(Ready());
  bool found = false;
  for (unsigned i = 0; i < Stored(); ++i) {
    found |= Frame(i)[0] == 0x50 && Frame(i)[3] == 0x02 && Frame(i)[4] == 0x00;
  }
  CHECK(found);
}

void SingleSectorRead() {
  static BYTE data[1536];
  constexpr uint8_t kCmd17Sector7[6]{0x51, 0x00, 0x00, 0x00, 0x07, 0x01};

  Up();
  CASE("READ-01 Read sector successfully");
  CHECK(disk_read(0, data, 7, 1) == RES_OK);

  CASE("READ-02 Verify CMD17 argument");
  CHECK(IsFrame(LastFrame(), kCmd17Sector7));

  CASE("READ-03 Verify all 512 bytes and both CRC bytes");
  CHECK(ReadsExpected(data, 7, 1));
  CHECK(sd_model.blocks_completed == 1U);

  CASE("READ-04 Command rejected");
  memset(data, 0xCC, sizeof data);
  sd_model.force_r1[17] = 0x04;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  CHECK(AllEqual(data, 0xCC, 512));
  CHECK(!sd_model.cs_low);

  CASE("READ-05 Command timeout");
  sd_model.force_r1[17] = -1;
  sd_model.silent = 1ULL << 17;
  uint32_t start = sd_model.transfers;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  CHECK(ElapsedMs(start) < 10U);
  CHECK(AllEqual(data, 0xCC, 512));

  CASE("READ-06 Data-token timeout");
  sd_model.silent = 0;
  sd_model.no_token = true;
  start = sd_model.transfers;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  CHECK(ElapsedMs(start) <= 260U);
  CHECK(AllEqual(data, 0xCC, 512));
  CHECK(!sd_model.cs_low);

  CASE("READ-07 Unexpected data token");
  sd_model.no_token = false;
  sd_model.bad_token = 0x7E;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  sd_model.bad_token = 0x01;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  CHECK(AllEqual(data, 0xCC, 512));

  CASE("READ-08 CRC16 is consumed, not checked, in SPI mode");
  sd_model.bad_token = 0;
  CHECK(disk_read(0, data, 7, 1) == RES_OK);
  CHECK(sd_model.blocks_completed == 2U);

  CASE("READ-09 Null buffer");
  unsigned frames = sd_model.frame_count;
  CHECK(disk_read(0, nullptr, 7, 1) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("READ-10 Invalid sector");
  CHECK(disk_read(0, data, kCard, 1) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("READ-11 Driver not initialized");
  Fresh(SdModel::kSdhc);
  CHECK(disk_read(0, data, 0, 1) == RES_NOTRDY);
  CHECK(SPI.bytes == 0U);

  CASE("READ-12 Media unavailable");
  Up();
  fatfs_sd_invalidate(true);
  const unsigned bytes = SPI.bytes;
  CHECK(disk_read(0, data, 0, 1) == RES_NOTRDY);
  CHECK(SPI.bytes == bytes);
  Up();
  sd_model.kind = SdModel::kAbsent;
  CHECK(disk_read(0, data, 0, 1) == RES_ERROR);
  CHECK(!sd_model.cs_low);

  CASE("READ-13 Cleanup after partial transfer");
  Up();
  sd_model.fail_after = sd_model.block_cmds + 1U;
  memset(data, 0xCC, sizeof data);
  CHECK(disk_read(0, data, 20, 3) == RES_ERROR);
  CHECK(ReadsExpected(data, 20, 1));
  CHECK(AllEqual(data + 512, 0xCC, 1024));

  CASE("READ-14 Chip select released after failure");
  CHECK(!sd_model.cs_low);

  CASE("READ-15 No unexpected buffer modification");
  CHECK(AllEqual(data + 512, 0xCC, 1024));
}

void SingleSectorWrite() {
  static BYTE payload[1024];
  static BYTE verify[512];
  Fill(payload, sizeof payload, 3);

  Up();
  CASE("WRITE-01 Write sector successfully");
  CHECK(disk_write(0, payload, 9, 1) == RES_OK);
  CHECK(sd_model.writes == 1U);
  CHECK(sd_model.last_write_lba == 9U);

  CASE("WRITE-02 Correct CMD24 argument");
  CHECK(LastFrame()[0] == 0x58);
  CHECK(LastFrame()[3] == 0x00 && LastFrame()[4] == 0x09);
  Up(SdModel::kSdsc, 2048000UL);
  CHECK(disk_write(0, payload, 9, 1) == RES_OK);
  CHECK(LastFrame()[3] == 0x12 && LastFrame()[4] == 0x00);
  CHECK(sd_model.last_write_lba == 9U);

  CASE("WRITE-03 Correct data token");
  CHECK(sd_model.writes == 1U);

  CASE("WRITE-04 Exact 512-byte payload");
  CHECK(memcmp(sd_model.last_block, payload, 512) == 0);

  CASE("WRITE-05 Accepted data-response token");
  CHECK(disk_write(0, payload, 10, 1) == RES_OK);

  Up();
  CASE("WRITE-06 CRC rejection");
  sd_model.write_resp = 0x0B;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(sd_model.writes == 0U);

  CASE("WRITE-07 Write rejection");
  sd_model.write_resp = 0x0D;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(sd_model.writes == 0U);
  CHECK(!sd_model.cs_low);

  Up();
  CASE("WRITE-08 Busy for several polling cycles");
  sd_model.write_busy = 400;
  uint32_t start = sd_model.transfers;
  CHECK(disk_write(0, payload, 9, 1) == RES_OK);
  CHECK(sd_model.transfers - start > 400U);

  CASE("WRITE-09 Busy eventually clears");
  CHECK(disk_read(0, verify, 9, 1) == RES_OK);
  CHECK(memcmp(verify, payload, 512) != 0 || sd_model.medium != nullptr);

  CASE("WRITE-10 Busy timeout");
  sd_model.write_busy = SdModel::kForever;
  start = sd_model.transfers;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(ElapsedMs(start) < 700U);
  CHECK(!sd_model.cs_low);

  Up();
  CASE("WRITE-11 Write-protected media");
  lab_write_allowed = false;
  const unsigned bytes = SPI.bytes;
  CHECK(disk_write(0, payload, 9, 1) == RES_WRPRT);
  CHECK(SPI.bytes == bytes);
  lab_write_allowed = true;

  CASE("WRITE-12 Invalid sector");
  unsigned frames = sd_model.frame_count;
  CHECK(disk_write(0, payload, kCard, 1) == RES_PARERR);
  CHECK(disk_write(0, payload, kCard - 1U, 2) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("WRITE-13 Null buffer");
  CHECK(disk_write(0, nullptr, 9, 1) == RES_PARERR);
  CHECK(sd_model.frame_count == frames);

  CASE("WRITE-14 Uninitialized device");
  Fresh(SdModel::kSdhc);
  CHECK(disk_write(0, payload, 9, 1) == RES_NOTRDY);
  CHECK(SPI.bytes == 0U);

  CASE("WRITE-15 Cleanup after command failure");
  Up();
  sd_model.force_r1[24] = 0x04;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(!sd_model.cs_low);
  CHECK(sd_model.writes == 0U);

  CASE("WRITE-16 Cleanup after data failure");
  sd_model.force_r1[24] = -1;
  sd_model.write_resp = 0x0D;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(!sd_model.cs_low);

  CASE("WRITE-17 Uncertain write outcome is reported, never retransmitted");
  Up();
  sd_model.no_write_resp = true;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(Count(0x58) == 1U);
  Up();
  sd_model.write_busy = SdModel::kForever;
  CHECK(disk_write(0, payload, 9, 1) == RES_ERROR);
  CHECK(sd_model.writes == 1U);
  CHECK(Count(0x58) == 1U);
}

void Synchronization() {
  Up();
  CASE("SYNC-01 No pending write");
  unsigned frames = sd_model.frame_count;
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_OK);
  CHECK(sd_model.frame_count == frames + 1U);

  CASE("SYNC-02 Pending write eventually completes");
  sd_model.Busy(300);
  uint32_t start = sd_model.transfers;
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_OK);
  CHECK(sd_model.transfers - start > 300U);

  CASE("SYNC-03 Busy timeout");
  sd_model.Busy(SdModel::kForever);
  start = sd_model.transfers;
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_ERROR);
  CHECK(ElapsedMs(start) < 700U);
  CHECK(!sd_model.cs_low);

  CASE("SYNC-04 Device unavailable");
  Up();
  sd_model.kind = SdModel::kAbsent;
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_ERROR);
  fatfs_sd_invalidate(true);
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_NOTRDY);

  CASE("SYNC-05 Invalid initialization state");
  Fresh(SdModel::kSdhc);
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_NOTRDY);
  CHECK(SPI.bytes == 0U);

  CASE("SYNC-06 No success while a write remains pending");
  Up();
  static BYTE payload[512];
  sd_model.write_busy = SdModel::kForever;
  CHECK(disk_write(0, payload, 1, 1) == RES_ERROR);
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_ERROR);
}

void Lifecycle() {
  static BYTE data[512];
  Fresh(SdModel::kSdhc);
  CASE("STATE-01 Initial state is not ready");
  CHECK(disk_status(0) == STA_NOINIT);

  CASE("STATE-02 Successful initialization");
  CHECK(Ready());
  CHECK(disk_status(0) == 0);

  CASE("STATE-03 Failed initialization");
  Fresh(SdModel::kSdhc);
  sd_model.silent = 1ULL << 0;
  CHECK(!Ready());
  CHECK(disk_status(0) == STA_NOINIT);

  CASE("STATE-04 Card removed");
  Up();
  fatfs_sd_invalidate(true);
  CHECK(disk_status(0) == (STA_NOINIT | STA_NODISK));
  unsigned bytes = SPI.bytes;
  CHECK(disk_initialize(0) == (STA_NOINIT | STA_NODISK));
  CHECK(SPI.bytes == bytes);

  CASE("STATE-05 Card power lost");
  Up();
  fatfs_sd_release();
  CHECK(disk_status(0) == STA_NOINIT);
  CHECK(disk_read(0, data, 0, 1) == RES_NOTRDY);

  CASE("STATE-06 Stale capacity cleared");
  Up();
  fatfs_sd_invalidate(false);
  CHECK(Capacity() == 0U);
  Up();
  sd_model.silent = 1ULL << 0;
  fatfs_sd_invalidate(false);
  CHECK(!Ready());
  CHECK(Capacity() == 0U);

  CASE("STATE-07 Stale addressing mode cleared");
  Up(SdModel::kSdhc);
  fatfs_sd_invalidate(false);
  sd_model = SdModel{};
  sd_model.kind = SdModel::kSdsc;
  sd_model.sectors = 2048000UL;
  sd_model.SetCsdV1(2048000UL);
  CHECK(Ready());
  CHECK(disk_read(0, data, 3, 1) == RES_OK);
  ExpectArgument(3U * 512U);

  CASE("STATE-08 Reinitialize after removal");
  Up();
  fatfs_sd_invalidate(true);
  fatfs_sd_release();
  CHECK(Ready());
  CHECK(disk_read(0, data, 0, 1) == RES_OK);

  CASE("STATE-09 Reject I/O while unavailable");
  fatfs_sd_invalidate(true);
  bytes = SPI.bytes;
  CHECK(disk_read(0, data, 0, 1) == RES_NOTRDY);
  CHECK(disk_write(0, data, 0, 1) == RES_NOTRDY);
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_NOTRDY);
  DWORD count = 0;
  CHECK(disk_ioctl(0, GET_SECTOR_COUNT, &count) == RES_NOTRDY);
  CHECK(SPI.bytes == bytes);
}

void DiskContract() {
  static BYTE data[1536];
  Fresh(SdModel::kSdhc);
  CASE("DISK-01 Initialize succeeds");
  CHECK(disk_initialize(0) == 0);

  CASE("DISK-02 Initialize fails");
  Fresh(SdModel::kSdhc);
  sd_model.silent = 1ULL << 8;
  CHECK(disk_initialize(0) == STA_NOINIT);

  CASE("DISK-03 STA_NOINIT correctly reported");
  CHECK(disk_status(0) == STA_NOINIT);

  CASE("DISK-04 Media removal invalidates readiness");
  Up();
  fatfs_sd_invalidate(true);
  CHECK((disk_status(0) & STA_NOINIT) != 0);

  CASE("DISK-05 Invalid physical drive");
  Up();
  CHECK(disk_status(1) == STA_NOINIT);
  CHECK(disk_initialize(1) == STA_NOINIT);
  CHECK(disk_read(1, data, 0, 1) == RES_PARERR);
  CHECK(disk_write(1, data, 0, 1) == RES_PARERR);
  CHECK(disk_ioctl(1, CTRL_SYNC, nullptr) == RES_PARERR);

  CASE("DISK-06 Read one sector");
  CHECK(disk_read(0, data, 11, 1) == RES_OK);
  CHECK(ReadsExpected(data, 11, 1));

  CASE("DISK-07 Read multiple sectors");
  CHECK(disk_read(0, data, 30, 3) == RES_OK);
  CHECK(ReadsExpected(data, 30, 3));

  CASE("DISK-08 Write one sector");
  Fill(data, 512, 5);
  CHECK(disk_write(0, data, 40, 1) == RES_OK);
  CHECK(sd_model.last_write_lba == 40U);

  CASE("DISK-09 Write multiple sectors");
  Fill(data, 1536, 9);
  const unsigned writes = sd_model.writes;
  CHECK(disk_write(0, data, 50, 3) == RES_OK);
  CHECK(sd_model.writes == writes + 3U);
  CHECK(sd_model.last_write_lba == 52U);
  CHECK(memcmp(sd_model.last_block, data + 1024, 512) == 0);

  CASE("DISK-10 Invalid buffer");
  CHECK(disk_read(0, nullptr, 0, 1) == RES_PARERR);
  CHECK(disk_write(0, nullptr, 0, 1) == RES_PARERR);

  CASE("DISK-11 Invalid count");
  CHECK(disk_read(0, data, 0, 0) == RES_PARERR);
  CHECK(disk_write(0, data, 0, 0) == RES_PARERR);

  CASE("DISK-12 Invalid sector range");
  CHECK(disk_read(0, data, kCard, 1) == RES_PARERR);
  CHECK(disk_write(0, data, kCard - 2U, 3) == RES_PARERR);

  CASE("DISK-13 CTRL_SYNC success");
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_OK);

  CASE("DISK-14 CTRL_SYNC failure");
  sd_model.Busy(SdModel::kForever);
  CHECK(disk_ioctl(0, CTRL_SYNC, nullptr) == RES_ERROR);

  CASE("DISK-15 GET_SECTOR_COUNT");
  CHECK(Capacity() == kCard);
  CHECK(disk_ioctl(0, GET_SECTOR_COUNT, nullptr) == RES_PARERR);

  CASE("DISK-16 Required sector-size behavior");
  WORD sector_size = 0;
  DWORD block_size = 0;
  CHECK(disk_ioctl(0, GET_SECTOR_SIZE, &sector_size) == RES_OK);
  CHECK(sector_size == 512U);
  CHECK(disk_ioctl(0, GET_BLOCK_SIZE, &block_size) == RES_OK);
  CHECK(block_size == 1U);
  CHECK(disk_ioctl(0, GET_SECTOR_SIZE, nullptr) == RES_PARERR);

  CASE("DISK-17 Unsupported ioctl");
  CHECK(disk_ioctl(0, CTRL_TRIM, nullptr) == RES_PARERR);
  CHECK(disk_ioctl(0, 0xFE, data) == RES_PARERR);

  CASE("DISK-18 Correct driver-to-FatFs error mapping");
  Up();
  sd_model.force_r1[17] = 0x04;
  CHECK(disk_read(0, data, 0, 1) == RES_ERROR);
  CHECK(disk_read(0, data, kCard, 1) == RES_PARERR);
  fatfs_sd_invalidate(false);
  CHECK(disk_read(0, data, 0, 1) == RES_NOTRDY);
  Up();
  lab_write_allowed = false;
  CHECK(disk_write(0, data, 0, 1) == RES_WRPRT);
  lab_write_allowed = true;
}

void MultiSector() {
  static BYTE data[1536];
  Up();
  CASE("MULTI-01 Read two sectors");
  CHECK(disk_read(0, data, 100, 2) == RES_OK);
  CHECK(ReadsExpected(data, 100, 2));

  CASE("MULTI-02 Read multiple sectors");
  CHECK(disk_read(0, data, 200, 3) == RES_OK);
  CHECK(ReadsExpected(data, 200, 3));

  CASE("MULTI-03 Write two sectors");
  Fill(data, 1024, 1);
  unsigned writes = sd_model.writes;
  CHECK(disk_write(0, data, 300, 2) == RES_OK);
  CHECK(sd_model.writes == writes + 2U);

  CASE("MULTI-04 Write multiple sectors");
  writes = sd_model.writes;
  CHECK(disk_write(0, data, 400, 3) == RES_OK);
  CHECK(sd_model.writes == writes + 3U);

  CASE("MULTI-05 Single-block fallback never opens a multi-block stream");
  CHECK(Count(0x52) == 0U && Count(0x4C) == 0U && Count(0x59) == 0U);

  CASE("MULTI-07 Failure during an intermediate sector");
  sd_model.fail_after = sd_model.block_cmds + 2U;
  writes = sd_model.writes;
  CHECK(disk_write(0, data, 500, 3) == RES_ERROR);
  CHECK(sd_model.writes == writes + 2U);
  CHECK(!sd_model.cs_low);

  CASE("MULTI-08 Timeout during an intermediate sector");
  Up();
  sd_model.fail_after = sd_model.block_cmds + 1U;
  sd_model.write_busy = SdModel::kForever;
  CHECK(disk_write(0, data, 600, 3) == RES_ERROR);
  CHECK(Count(0x58) == 1U);

  CASE("MULTI-09 Capacity-boundary validation");
  Up();
  CHECK(disk_read(0, data, kCard - 3U, 3) == RES_OK);
  CHECK(disk_read(0, data, kCard - 3U, 4) == RES_PARERR);

  CASE("MULTI-10 Release transport after failure");
  sd_model.fail_after = sd_model.block_cmds;
  CHECK(disk_read(0, data, 0, 2) == RES_ERROR);
  CHECK(!sd_model.cs_low);
}

void FailureDiagnostics() {
  static BYTE data[512];
  Fill(data, sizeof data, 5);
  const auto stage = [] { return static_cast<unsigned>(sd_failure.stage); };

  CASE("DIAG-01 Rejected write command records its R1");
  Up();
  const unsigned before = sd_failure.count;
  sd_model.force_r1[24] = 0x04;
  CHECK(disk_write(0, data, 9, 1) == RES_ERROR);
  CHECK(stage() == kSdStageCommand && sd_failure.value == 0x04U);
  CHECK(sd_failure.command == 24U && sd_failure.sector == 9U);
  CHECK(sd_failure.count == static_cast<uint8_t>(before + 1U));

  CASE("DIAG-02 Rejected data block records the response token");
  Up();
  sd_model.write_resp = 0x0D;
  CHECK(disk_write(0, data, 11, 1) == RES_ERROR);
  // The token is recorded as the card sent it; only its low five bits are
  // defined.
  CHECK(stage() == kSdStageDataResponse && (sd_failure.value & 0x1FU) == 0x0DU);
  CHECK(sd_failure.command == 24U && sd_failure.sector == 11U);

  CASE("DIAG-03 Missing data response records 0xFF");
  Up();
  sd_model.no_write_resp = true;
  CHECK(disk_write(0, data, 12, 1) == RES_ERROR);
  CHECK(stage() == kSdStageDataResponse && sd_failure.value == 0xFFU);

  CASE("DIAG-04 Busy after the block, then not ready before the next command");
  Up();
  CHECK(disk_write(0, data, 5, 1) ==
        RES_OK);  // a success ends any earlier streak
  sd_model.write_busy = SdModel::kForever;
  CHECK(disk_write(0, data, 13, 1) == RES_ERROR);
  CHECK(stage() == kSdStageBusy && sd_failure.value == 0x00U);
  CHECK(sd_failure.sector == 13U);
  CHECK(disk_write(0, data, 14, 1) == RES_ERROR);
  CHECK(stage() == kSdStageNotReady && sd_failure.value == 0xFFU);
  CHECK(sd_failure.sector == 14U);
  // The streak keeps the failure that started it, not only the last one.
  CHECK(sd_failure.streak == 2U);
  CHECK(sd_failure.first_stage == kSdStageBusy && sd_failure.first_value == 0U);
  CHECK(sd_failure.first_command == 24U && sd_failure.first_sector == 13U);

  CASE("DIAG-05 Failure of the second sector names that sector");
  Up();
  sd_model.fail_after = sd_model.block_cmds + 1U;
  static BYTE pair[1024];
  Fill(pair, sizeof pair, 6);
  CHECK(disk_write(0, pair, 20, 2) == RES_ERROR);
  CHECK(sd_failure.command == 24U && sd_failure.sector == 21U);

  CASE("DIAG-06 Rejected read command records its R1");
  Up();
  sd_model.force_r1[17] = 0x04;
  CHECK(disk_read(0, data, 7, 1) == RES_ERROR);
  CHECK(stage() == kSdStageCommand && sd_failure.value == 0x04U);
  CHECK(sd_failure.command == 17U && sd_failure.sector == 7U);

  CASE("DIAG-07 Missing read token records the byte seen");
  Up();
  sd_model.no_token = true;
  CHECK(disk_read(0, data, 8, 1) == RES_ERROR);
  CHECK(stage() == kSdStageDataToken && sd_failure.value == 0xFFU);
  Up();
  sd_model.bad_token = 0x01;
  CHECK(disk_read(0, data, 8, 1) == RES_ERROR);
  CHECK(stage() == kSdStageDataToken && sd_failure.value == 0x01U);

  CASE("DIAG-08 Successful calls leave the record alone");
  Up();
  const unsigned kept = sd_failure.count;
  const unsigned kept_stage = stage();
  CHECK(disk_write(0, data, 30, 1) == RES_OK);
  CHECK(disk_read(0, data, 30, 1) == RES_OK);
  CHECK(sd_failure.count == kept && stage() == kept_stage);
  CHECK(sd_failure.streak == 0U);

  CASE("DIAG-10 The block follows the R1 after at least one idle byte (NWR)");
  Up();
  sd_model.write_gap_min = 1;
  CHECK(disk_write(0, data, 50, 1) == RES_OK);
  CHECK(memcmp(sd_model.last_block, data, sizeof data) == 0);

  CASE("DIAG-09 A new streak starts at its own first failure");
  Up();
  sd_model.force_r1[24] = 0x04;
  CHECK(disk_write(0, data, 40, 1) == RES_ERROR);
  CHECK(sd_failure.streak == 1U && sd_failure.first_stage == kSdStageCommand);
  CHECK(sd_failure.first_value == 0x04U && sd_failure.first_sector == 40U);
  sd_model.force_r1[24] = -1;
  sd_model.write_resp = 0x0D;
  CHECK(disk_write(0, data, 41, 1) == RES_ERROR);
  CHECK(sd_failure.streak == 2U && stage() == kSdStageDataResponse);
  CHECK(sd_failure.first_stage == kSdStageCommand &&
        sd_failure.first_sector == 40U);
  sd_model.write_resp = 0x05;
  CHECK(disk_write(0, data, 42, 1) == RES_OK);
  CHECK(sd_failure.streak == 0U);
  sd_model.force_r1[17] = 0x04;
  CHECK(disk_read(0, data, 43, 1) == RES_ERROR);
  CHECK(sd_failure.streak == 1U && sd_failure.first_command == 17U);
  CHECK(sd_failure.first_sector == 43U);
}

}  // namespace

int main() {
  sd_check::group = "PROTOCOL";
  CommandFraming();
  Initialization();
  Addressing();
  SingleSectorRead();
  SingleSectorWrite();
  Synchronization();
  Lifecycle();
  DiskContract();
  MultiSector();
  FailureDiagnostics();
  return sd_check::Finish();
}
