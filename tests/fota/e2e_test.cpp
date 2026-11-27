#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "e2e_eeprom.h"
#include "receiver/bootloader/fota_boot_runner.h"
#include "receiver/fota_runner.h"
#include "reference_vectors.h"
#include "sender/fota_runner.h"

namespace {
using namespace fota;

constexpr int kSenderBank = 0;
constexpr int kReceiverBank = 1;
constexpr uint32_t kImageBytes = 1100U;
constexpr uint32_t kFlashBytes = 0x20000U;
constexpr uint64_t kStageBase = 0U;
constexpr uint64_t kGoldenBase = 128ULL * 1024ULL;
constexpr size_t kInbox = 8U;

struct Inbox {
  uint8_t data[kInbox][kMaxPacketBytes];
  uint8_t length[kInbox];
  uint32_t ready_at[kInbox];
  uint8_t head;
  uint8_t count;
};

struct World {
  uint32_t now = 100000U;
  Inbox to_sender{};
  Inbox to_receiver{};
  uint32_t drop_receiver_packet = 0U;
  uint32_t receiver_packets = 0U;
  uint32_t drop_sender_packet = 0U;
  uint32_t sender_packets = 0U;
  uint32_t delivered_to_sender = 0U;
  uint32_t delivered_to_receiver = 0U;
};

uint32_t Airtime(uint8_t length) { return 26U + ((3U * (static_cast<uint32_t>(length) + 4U)) / 2U); }

void Deliver(Inbox& inbox, const uint8_t* packet, uint8_t length, uint32_t ready_at) {
  if (inbox.count < kInbox) {
    const size_t slot = (inbox.head + inbox.count) % kInbox;
    memcpy(inbox.data[slot], packet, length);
    inbox.length[slot] = length;
    inbox.ready_at[slot] = ready_at;
    ++inbox.count;
  }
}

bool Take(Inbox& inbox, uint8_t* out, uint8_t capacity, uint8_t& length, uint32_t now) {
  if ((inbox.count == 0U) || (inbox.ready_at[inbox.head] > now)) {
    return false;
  }
  length = inbox.length[inbox.head];
  assert(length <= capacity);
  memcpy(out, inbox.data[inbox.head], length);
  inbox.head = static_cast<uint8_t>((inbox.head + 1U) % kInbox);
  --inbox.count;
  return true;
}

uint8_t gImage[kImageBytes];
uint8_t gFlash[kFlashBytes];
uint8_t gSd[256U * 1024U];

class SdCard {
 public:
  bool read(uint64_t offset, uint8_t* data, uint16_t length) {
    if (offset + length > sizeof gSd) {
      return false;
    }
    memcpy(data, &gSd[offset], length);
    return true;
  }
  bool write(uint64_t offset, const uint8_t* data, uint16_t length) {
    if (offset + length > sizeof gSd) {
      return false;
    }
    memcpy(&gSd[offset], data, length);
    return true;
  }
};

HeaderImage MakeHeader(const uint8_t* image, uint32_t size, uint32_t session, uint32_t version) {
  uint8_t chunk[config::kChunkSizeBytes];
  uint32_t crc = iw::crc::CRC32_INITIAL;
  for (uint32_t offset = 0U; offset < size; offset += config::kChunkSizeBytes) {
    const uint32_t length = ((size - offset) < config::kChunkSizeBytes) ? (size - offset) : config::kChunkSizeBytes;
    memcpy(chunk, image + offset, static_cast<size_t>(length));
    crc = iw::crc::crc32_update(chunk, length, crc);
  }
  HeaderPacket header{};
  header.session_id = session;
  header.firmware_size = size;
  header.firmware_version = version;
  header.image_crc32 = iw::crc::crc32_finalize(crc);
  FirmwareHmac hmac;
  assert(hmac.Start(fota_test::kDeviceKey, version, size, header.image_crc32) == FotaStatus::kOk);
  for (uint32_t offset = 0U; offset < size; offset += config::kChunkSizeBytes) {
    const uint32_t length = ((size - offset) < config::kChunkSizeBytes) ? (size - offset) : config::kChunkSizeBytes;
    assert(hmac.Append(&image[offset], length) == FotaStatus::kOk);
  }
  assert(hmac.Finish(fota_test::kDeviceKey, header.image_hmac) == FotaStatus::kOk);
  HeaderImage out{};
  out.present = true;
  assert(EncodeHeader(header, out.bytes, sizeof out.bytes) == FotaStatus::kOk);
  return out;
}

HeaderImage gFactory;
HeaderImage gGolden;

class SenderHw {
 public:
  explicit SenderHw(World& world) : world_(world) {}
  uint32_t NowMs() const { return world_.now; }
  bool RadioSend(const uint8_t* packet, uint8_t length) {
    ++world_.sender_packets;
    if (world_.sender_packets != world_.drop_sender_packet) {
      Deliver(world_.to_receiver, packet, length, world_.now + Airtime(length));
      ++world_.delivered_to_receiver;
    }
    done_ = true;
    tx_end_ = world_.now + Airtime(length);
    return true;
  }
  bool RadioSendDone() {
    const bool value = done_ && (world_.now >= tx_end_);
    done_ = done_ && !value;
    return value;
  }
  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) { return Take(world_.to_sender, packet, capacity, length, world_.now); }
  uint32_t ImageSize() const { return kImageBytes; }
  uint32_t FirmwareVersion() const { return 2U; }
  bool ReadImage(uint32_t offset, uint8_t* out, uint16_t length) const {
    if (offset + length > kImageBytes) {
      return false;
    }
    memcpy(out, &gImage[offset], length);
    return true;
  }
  void Log(const char*, uint32_t, uint32_t) {}

 private:
  World& world_;
  bool done_ = false;
  uint32_t tx_end_ = 0U;
};

class ReceiverHw {
 public:
  explicit ReceiverHw(World& world) : world_(world) {}
  uint32_t NowMs() const { return world_.now; }
  bool RadioSend(const uint8_t* packet, uint8_t length) {
    ++world_.receiver_packets;
    if (world_.receiver_packets != world_.drop_receiver_packet) {
      Deliver(world_.to_sender, packet, length, world_.now + Airtime(length));
      ++world_.delivered_to_sender;
    }
    done_ = true;
    tx_end_ = world_.now + Airtime(length);
    return true;
  }
  bool RadioSendDone() {
    const bool value = done_ && (world_.now >= tx_end_);
    done_ = done_ && !value;
    return value;
  }
  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) { return Take(world_.to_receiver, packet, capacity, length, world_.now); }
  bool RestoreRx() { return true; }
  bool SyncStorage() { return true; }
  void FactoryHeader(HeaderImage& out) const { out = gFactory; }
  void SoftwareReset() { reset_requested = true; }
  void WatchdogReset() { reset_requested = true; }
  void Log(const char*, uint32_t, uint32_t) {}
  bool reset_requested = false;

 private:
  World& world_;
  bool done_ = false;
  uint32_t tx_end_ = 0U;
};

class BootHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    if (address + length > kFlashBytes) {
      return false;
    }
    memcpy(out, &gFlash[address], length);
    return true;
  }
  bool FlashErase(uint32_t address) {
    if ((address < config::kAppStart) || (address + config::kPageSizeBytes > kFlashBytes)) {
      return false;
    }
    memset(&gFlash[address], 0xFF, config::kPageSizeBytes);
    return true;
  }
  bool FlashWrite(uint32_t address, const uint8_t* page) {
    if ((address < config::kAppStart) || (address + config::kPageSizeBytes > kFlashBytes)) {
      return false;
    }
    memcpy(&gFlash[address], page, config::kPageSizeBytes);
    return true;
  }
  void FactoryHeader(HeaderImage& out) const { out = gFactory; }
  void GoldenHeader(HeaderImage& out) const { out = gGolden; }
  void JumpToApplication(uint32_t address) {
    jumped = true;
    jump_address = address;
  }
  void HoldForUpdi() { held = true; }
  void Log(const char*, uint32_t, uint32_t) {}
  bool jumped = false;
  bool held = false;
  uint32_t jump_address = 0U;
};

void Provision(SdCard& sd) {
  e2e_eeprom::Reset();
  memset(gFlash, 0xFF, sizeof gFlash);
  memset(gSd, 0xFF, sizeof gSd);
  for (uint32_t index = 0U; index < kImageBytes; ++index) {
    gImage[index] = static_cast<uint8_t>((index * 31U) + 7U);
  }
  uint8_t v1[600];
  for (uint32_t index = 0U; index < sizeof v1; ++index) {
    v1[index] = static_cast<uint8_t>(index ^ 0x5AU);
  }
  gFactory = MakeHeader(v1, sizeof v1, 1U, 1U);
  memcpy(&gFlash[config::kAppStart], v1, sizeof v1);
  uint8_t golden[400];
  for (uint32_t index = 0U; index < sizeof golden; ++index) {
    golden[index] = static_cast<uint8_t>(index * 3U);
  }
  gGolden = MakeHeader(golden, sizeof golden, 1U, 0U);
  uint8_t page[config::kPageSizeBytes];
  memset(page, 0xFF, sizeof page);
  memcpy(page, golden, sizeof golden);
  assert(sd.write(kGoldenBase, page, sizeof page));
}

bool AppliedUpdateMatches() {
  if (memcmp(&gFlash[config::kAppStart], gImage, kImageBytes) != 0) {
    return false;
  }
  for (uint32_t index = kImageBytes; index < 1536U; ++index) {
    if (gFlash[config::kAppStart + index] != 0xFFU) {
      return false;
    }
  }
  return true;
}

void RunTransfer(World& world, SenderRunner<SenderHw>& sender, ReceiverRunner<ReceiverHw, SdCard>& receiver, ReceiverHw& receiver_hw,
                 unsigned long limit) {
  for (unsigned long step = 0UL; (step < limit) && !receiver_hw.reset_requested; ++step) {
    world.now += 5U;
    e2e_eeprom::Select(kSenderBank);
    sender.Poll();
    e2e_eeprom::Select(kReceiverBank);
    receiver.Poll();
  }
}

void FullUpdateCycle(uint32_t drop_receiver, uint32_t drop_sender) {
  SdCard sd;
  Provision(sd);
  World world;
  world.drop_receiver_packet = drop_receiver;
  world.drop_sender_packet = drop_sender;
  SenderHw sender_hw(world);
  ReceiverHw receiver_hw(world);
  SenderRunner<SenderHw> sender(sender_hw);
  ReceiverRunner<ReceiverHw, SdCard> receiver(receiver_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  e2e_eeprom::Select(kSenderBank);
  assert(sender.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(sender.StartUpdate() == FotaStatus::kOk);
  RunTransfer(world, sender, receiver, receiver_hw, 200000UL);
  if (!receiver_hw.reset_requested) {
    fprintf(stderr, "stalled: sender state=%u op=%u page=%u window=%u reason=%u ticket=%u | receiver state=%u phase=%u op=%u page=%u mask=%u pages_done=%u | to_rx=%u to_tx=%u\n",
            static_cast<unsigned>(sender.context().state), static_cast<unsigned>(sender.context().operation),
            sender.context().page, sender.context().window, static_cast<unsigned>(sender.context().reason), sender.context().ticket,
            static_cast<unsigned>(receiver.context().state), static_cast<unsigned>(receiver.context().phase),
            static_cast<unsigned>(receiver.context().operation), receiver.context().page, receiver.context().mask,
            receiver.context().pages_done, world.delivered_to_receiver, world.delivered_to_sender);
  }
  assert(receiver_hw.reset_requested);
  assert(receiver.context().state == ReceiverState::kRebooting);
  assert(!sender.confirmed());
  BootHw boot_hw;
  BootRunner<BootHw, SdCard> boot(boot_hw, sd, kStageBase, kGoldenBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(boot_hw.jumped && boot_hw.jump_address == config::kAppStart && !boot_hw.held);
  assert(boot.context().state == BootState::kStopped);
  assert(AppliedUpdateMatches());
  ReceiverHw receiver_v2_hw(world);
  ReceiverRunner<ReceiverHw, SdCard> receiver_v2(receiver_v2_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver_v2.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  for (unsigned long step = 0UL; (step < 200000UL) && !sender.confirmed(); ++step) {
    world.now += 5U;
    e2e_eeprom::Select(kSenderBank);
    sender.Poll();
    e2e_eeprom::Select(kReceiverBank);
    receiver_v2.Poll();
  }
  assert(sender.confirmed());
  assert(sender.context().state == SenderState::kIdle);
  SlotStore slots;
  Slot slot{};
  bool present = false;
  e2e_eeprom::Select(kReceiverBank);
  assert(slots.Open(config::kControlDevice, static_cast<uint8_t>(config::kControlKeyVersion)) == FotaStatus::kOk);
  assert(slots.Load(slot, present) == FotaStatus::kOk && present);
  assert(slot.kind == SlotKind::kActive && slot.reason == 0U && slot.report);
}

void TamperedStageIsRejectedAndGoldenRestored() {
  SdCard sd;
  Provision(sd);
  World world;
  SenderHw sender_hw(world);
  ReceiverHw receiver_hw(world);
  SenderRunner<SenderHw> sender(sender_hw);
  ReceiverRunner<ReceiverHw, SdCard> receiver(receiver_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  e2e_eeprom::Select(kSenderBank);
  assert(sender.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(sender.StartUpdate() == FotaStatus::kOk);
  RunTransfer(world, sender, receiver, receiver_hw, 200000UL);
  assert(receiver_hw.reset_requested);
  gSd[kStageBase + 700U] = static_cast<uint8_t>(gSd[kStageBase + 700U] ^ 1U);
  BootHw boot_hw;
  BootRunner<BootHw, SdCard> boot(boot_hw, sd, kStageBase, kGoldenBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(boot_hw.jumped);
  assert(memcmp(&gFlash[config::kAppStart], gImage, 64U) != 0);
  assert(gFlash[config::kAppStart + 0U] == 0x00U);
}
}  // namespace

int main() {
  FullUpdateCycle(0U, 0U);
  FullUpdateCycle(5U, 0U);
  FullUpdateCycle(0U, 4U);
  TamperedStageIsRejectedAndGoldenRestored();
  return 0;
}
