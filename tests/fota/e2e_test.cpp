#include <assert.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "e2e_eeprom.h"
#include "receiver/app/fota_runner.h"
#include "receiver/bootloader/fota_boot_runner.h"
#include "reference_vectors.h"
#include "sender/fota_uart.h"

using crc::crc32_finalize;
using crc::crc32_update;

namespace {
using namespace fota;

constexpr int kSenderBank = 0;
constexpr int kReceiverBank = 1;
constexpr uint32_t kSyntheticBytes = 1100U;
constexpr uint32_t kFlashBytes = 0x20000U;
constexpr uint64_t kStageBase = 0U;
constexpr uint64_t kGoldenBase = config::kStorageGoldenBaseOffset;
constexpr size_t kInbox = 8U;

struct Inbox {
  uint8_t data[kInbox][kMaxPacketBytes];
  uint8_t length[kInbox];
  uint32_t ready_at[kInbox];
  uint8_t head;
  uint8_t count;
};

// One radio fault per direction, chosen by 1-based packet index (0 = none).
struct Fault {
  uint32_t drop_receiver = 0U;
  uint32_t drop_sender = 0U;
  uint32_t duplicate_receiver = 0U;
  uint32_t duplicate_sender = 0U;
  uint32_t delay_receiver = 0U;
  uint32_t delay_sender = 0U;
  bool drop_page_ack = false;
  uint32_t drop_ack_window = kWindowsPerPage - 1U;  // window whose ACK is lost
  bool hide_install_result = false;
  bool inject_stale_result = false;
  uint32_t blackout_sender_after = 0U;  // drop every Sender packet past N
};

constexpr uint32_t kDelayMs = 700U;

Fault Only(uint32_t Fault::* field, uint32_t index) {
  Fault fault{};
  fault.*field = index;
  return fault;
}

struct World {
  Fault fault{};
  uint32_t now = 100000U;
  Inbox to_sender{};
  Inbox to_receiver{};
  uint32_t receiver_packets = 0U;
  uint32_t sender_packets = 0U;
  uint32_t delivered_to_sender = 0U;
  uint32_t delivered_to_receiver = 0U;
  uint8_t start[config::kHeaderSize]{};
};

uint32_t Airtime(uint8_t length) {
  return 26U + ((3U * (static_cast<uint32_t>(length) + 4U)) / 2U);
}

void Deliver(Inbox& inbox, const uint8_t* packet, uint8_t length,
             uint32_t ready_at) {
  if (inbox.count < kInbox) {
    const size_t slot = (inbox.head + inbox.count) % kInbox;
    memcpy(inbox.data[slot], packet, length);
    inbox.length[slot] = length;
    inbox.ready_at[slot] = ready_at;
    ++inbox.count;
  }
}

bool Take(Inbox& inbox, uint8_t* out, uint8_t capacity, uint8_t& length,
          uint32_t now) {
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

uint8_t gImage[config::kStorageSlotBytes];
uint32_t gImageBytes = kSyntheticBytes;
uint8_t gFactoryBin[config::kStorageSlotBytes];
uint32_t gFactoryBytes = 0U;
uint8_t gExpectedHeader[config::kHeaderSize];
uint32_t gSenderVersion = 2U;
uint32_t gFactoryVersion = 1U;
uint8_t gFlash[kFlashBytes];
uint8_t gSd[256U * 1024U];

class SdCard {
 public:
  bool fail_stage_write = false;
  uint32_t stage_reads = 0U;  // chunk reads of the staging area
  bool read(uint64_t offset, uint8_t* data, uint16_t length) {
    if (offset + length > sizeof gSd) {
      return false;
    }
    if (offset < kGoldenBase) {
      ++stage_reads;
    }
    memcpy(data, &gSd[offset], length);
    return true;
  }
  bool write(uint64_t offset, const uint8_t* data, uint16_t length) {
    if ((fail_stage_write && offset < kGoldenBase) ||
        offset + length > sizeof gSd) {
      return false;
    }
    memcpy(&gSd[offset], data, length);
    return true;
  }
};

HeaderImage MakeHeader(const uint8_t* image, uint32_t size, uint32_t session,
                       uint32_t version,
                       const uint8_t* key = fota_test::kDeviceKey) {
  uint8_t chunk[config::kChunkSizeBytes];
  uint32_t crc = crc::CRC32_INITIAL;
  for (uint32_t offset = 0U; offset < size; offset += config::kChunkSizeBytes) {
    const uint32_t length = ((size - offset) < config::kChunkSizeBytes)
                                ? (size - offset)
                                : config::kChunkSizeBytes;
    memcpy(chunk, image + offset, static_cast<size_t>(length));
    crc = crc32_update(chunk, length, crc);
  }
  HeaderPacket header{};
  header.session_id = session;
  header.firmware_size = size;
  header.firmware_version = version;
  header.image_crc32 = crc32_finalize(crc);
  FirmwareHmac hmac;
  assert(hmac.Start(key, version, size, header.image_crc32) == FotaStatus::kOk);
  for (uint32_t offset = 0U; offset < size; offset += config::kChunkSizeBytes) {
    const uint32_t length = ((size - offset) < config::kChunkSizeBytes)
                                ? (size - offset)
                                : config::kChunkSizeBytes;
    assert(hmac.Append(&image[offset], length) == FotaStatus::kOk);
  }
  assert(hmac.Finish(key, header.image_hmac) == FotaStatus::kOk);
  HeaderImage out{};
  out.present = true;
  assert(EncodeHeader(header, out.bytes, sizeof out.bytes) == FotaStatus::kOk);
  return out;
}

HeaderImage gFactory;
HeaderImage gGolden;

class NativeUart {
 public:
  const char* Identity() const { return "0102030405060708090A0B0C0D0E0F10"; }
  uint32_t NowMs() const {
    timespec now{};
    assert(clock_gettime(CLOCK_MONOTONIC, &now) == 0);
    return static_cast<uint32_t>(static_cast<uint64_t>(now.tv_sec) * 1000U +
                                 static_cast<uint64_t>(now.tv_nsec) / 1000000U);
  }
  bool Connected() const { return connected_; }
  bool Send(const char* line) const {
    if (disconnect_ && strstr(line, " GET ") != nullptr) exit(0);
    return fputs(line, stdout) >= 0 && fflush(stdout) == 0;
  }
  int Get(int timeout = 0) {
    pollfd fd{STDIN_FILENO, POLLIN, 0};
    if (poll(&fd, 1, timeout) <= 0) return -1;
    uint8_t byte = 0U;
    if (read(STDIN_FILENO, &byte, 1U) == 1) return byte;
    connected_ = false;
    return -1;
  }
  void SetDisconnect(bool disconnect) { disconnect_ = disconnect; }

 private:
  bool connected_ = true;
  bool disconnect_ = false;
};

class SenderHw {
 public:
  explicit SenderHw(World& world) : world_(world) {}
  uint32_t NowMs() const { return world_.now; }
  bool RadioSend(const uint8_t* packet, uint8_t length) {
    if (length == config::kHeaderSize) {
      memcpy(world_.start, packet, sizeof world_.start);
      if (gFactoryBytes != 0U) {
        assert(memcmp(packet, gExpectedHeader, sizeof gExpectedHeader) == 0);
      }
    }
    ++world_.sender_packets;
    const Fault& f = world_.fault;
    const bool blackout = (f.blackout_sender_after != 0U) &&
                          (world_.sender_packets > f.blackout_sender_after);
    if ((world_.sender_packets != f.drop_sender) && !blackout) {
      const uint32_t at =
          world_.now + Airtime(length) +
          (world_.sender_packets == f.delay_sender ? kDelayMs : 0U);
      Deliver(world_.to_receiver, packet, length, at);
      if (world_.sender_packets == f.duplicate_sender) {
        Deliver(world_.to_receiver, packet, length, at);
      }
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
  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) {
    return Take(world_.to_sender, packet, capacity, length, world_.now);
  }
  uint32_t ImageSize() const {
    return stream == nullptr ? gImageBytes : stream->size();
  }
  uint32_t FirmwareVersion() const {
    return stream == nullptr ? gSenderVersion : stream->version();
  }
  bool ReadImage(uint32_t offset, uint8_t* out, uint16_t length) const {
    if (stream != nullptr) return stream->Read(offset, out, length);
    if (offset + length > gImageBytes) {
      return false;
    }
    memcpy(out, &gImage[offset], length);
    return true;
  }
  void Log(const char*, uint32_t, uint32_t) {}
  UartImage<NativeUart>* stream = nullptr;

 private:
  World& world_;
  bool done_ = false;
  uint32_t tx_end_ = 0U;
};

class ReceiverHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    if (address > sizeof gFlash || length > sizeof gFlash - address)
      return false;
    memcpy(out, &gFlash[address], length);
    return true;
  }
  explicit ReceiverHw(World& world) : world_(world) {}
  uint32_t NowMs() const { return world_.now; }
  bool RadioSend(const uint8_t* packet, uint8_t length) {
    ++world_.receiver_packets;
    const Fault& f = world_.fault;
    if (world_.receiver_packets != f.drop_receiver &&
        !DropPacket(packet, length)) {
      const uint32_t at =
          world_.now + Airtime(length) +
          (world_.receiver_packets == f.delay_receiver ? kDelayMs : 0U);
      Deliver(world_.to_sender, packet, length, at);
      if (world_.receiver_packets == f.duplicate_receiver) {
        Deliver(world_.to_sender, packet, length, at);
      }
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
  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) {
    return Take(world_.to_receiver, packet, capacity, length, world_.now);
  }
  bool RestoreRx() { return true; }
  bool SyncStorage() { return true; }
  void SoftwareReset() { reset_requested = true; }
  void WatchdogReset() { reset_requested = true; }
  void Log(const char*, uint32_t, uint32_t) {}
  bool reset_requested = false;

 private:
  void SendStaleResult() {
    ControlContext control{};
    control.device = config::kControlDevice;
    control.key_version = static_cast<uint8_t>(config::kControlKeyVersion);
    assert(DeriveControlKeys(fota_test::kDeviceKey, control.device,
                             control.key_version,
                             control.keys) == FotaStatus::kOk);
    HeaderPacket old{};
    assert(DecodeHeader(gFactory.bytes, sizeof gFactory.bytes, old) ==
           FotaStatus::kOk);
    old.session_id = 99U;
    uint8_t packet[kStatusSize];
    const StatusReport report{StatusPhase::kInstall, true, 0U, kNoPage};
    assert(EncodeStatus(control, old, report, packet, sizeof packet) ==
           FotaStatus::kOk);
    Deliver(world_.to_sender, packet, sizeof packet,
            world_.now + Airtime(sizeof packet));
  }

  bool DropPacket(const uint8_t* packet, uint8_t length) {
    const PacketKind kind = ClassifyPacket(packet, length);
    if (world_.fault.hide_install_result && kind == PacketKind::kStatus) {
      if (world_.fault.inject_stale_result) {
        SendStaleResult();
        world_.fault.inject_stale_result = false;
      }
      return true;
    }
    FeedbackPacket feedback{};
    const bool drop =
        world_.fault.drop_page_ack && kind == PacketKind::kFeedback &&
        DecodeFeedback(packet, length, feedback) == FotaStatus::kOk &&
        feedback.missing_bitmap == 0U &&
        feedback.window_index == world_.fault.drop_ack_window;
    if (drop) world_.fault.drop_page_ack = false;
    return drop;
  }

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
    if ((address < config::kAppStart) ||
        (address + config::kPageSizeBytes > kFlashBytes)) {
      return false;
    }
    memset(&gFlash[address], 0xFF, config::kPageSizeBytes);
    ++erases;
    return true;
  }
  bool FlashWrite(uint32_t address, const uint8_t* page) {
    if ((address < config::kAppStart) ||
        (address + config::kPageSizeBytes > kFlashBytes)) {
      return false;
    }
    if (interrupt_first_page) throw 1;
    memcpy(&gFlash[address], page, config::kPageSizeBytes);
    return true;
  }
  bool OpenStorage(const RawLayout&) {
    ++storage_opens;
    return storage_available;
  }
  void JumpToApplication(uint32_t address) {
    jumped = true;
    jump_address = address;
  }
  void HoldForUpdi() { held = true; }
  void Log(const char*, uint32_t, uint32_t) {}
  void Notice(const char* message) {
    // The handoff notice must precede the jump, which never returns.
    assert(notice_count < 4U);
    assert(!jumped || strcmp(message, "Handoff to APPCODE") != 0);
    notices[notice_count++] = message;
  }
  const char* notices[4] = {};
  unsigned notice_count = 0U;
  bool jumped = false;
  bool storage_available = true;
  unsigned storage_opens = 0U;
  bool held = false;
  bool interrupt_first_page = false;
  uint32_t erases = 0U;
  uint32_t jump_address = 0U;
};

void Provision(SdCard& sd, bool synthetic_image = true) {
  e2e_eeprom::Reset();
  memset(gFlash, 0xFF, sizeof gFlash);
  memset(gSd, 0xFF, sizeof gSd);
  if (gFactoryBytes == 0U) {
    if (synthetic_image) {
      for (uint32_t index = 0U; index < gImageBytes; ++index) {
        gImage[index] = static_cast<uint8_t>((index * 31U) + 7U);
      }
    }
    for (uint32_t index = 0U; index < 600U; ++index) {
      gFactoryBin[index] = static_cast<uint8_t>(index ^ 0x5AU);
    }
  }
  const uint32_t factory_bytes = gFactoryBytes == 0U ? 600U : gFactoryBytes;
  gFactory = MakeHeader(gFactoryBin, factory_bytes, 1U, gFactoryVersion);
  memcpy(&gFlash[config::kAppStart], gFactoryBin, factory_bytes);
  uint8_t golden[400];
  for (uint32_t index = 0U; index < sizeof golden; ++index) {
    golden[index] = static_cast<uint8_t>(index * 3U);
  }
  uint8_t key[kKeyBytes];
  assert(DeriveGoldenKey(fota_test::kDeviceKey, config::kControlDevice,
                         static_cast<uint8_t>(config::kControlKeyVersion),
                         key) == FotaStatus::kOk);
  gGolden = MakeHeader(golden, sizeof golden, 1U, 0U, key);
  uint8_t page[config::kPageSizeBytes];
  memset(page, 0xFF, sizeof page);
  memcpy(page, golden, sizeof golden);
  assert(sd.write(kGoldenBase, page, sizeof page));
  e2e_eeprom::Select(kReceiverBank);
  SlotStore initial;
  const RawLayout layout{0U, config::kStorageGoldenLba, config::kStorageRawLba,
                         gGolden};
  assert(initial.Open(1U, 1U, &layout) == FotaStatus::kOk);
  assert(initial.Finalize(gFactory, false) == FotaStatus::kOk);
  BootHw hw;
  BootRunner<BootHw, SdCard> boot(hw, sd, kStageBase, kGoldenBase);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(hw.jumped && !hw.held);
  assert(hw.notice_count == 2U &&
         strcmp(hw.notices[0], "Application verified") == 0 &&
         strcmp(hw.notices[1], "Handoff to APPCODE") == 0);
}

bool AppliedUpdateMatches() {
  if (memcmp(&gFlash[config::kAppStart], gImage, gImageBytes) != 0) {
    return false;
  }
  for (uint32_t index = gImageBytes;
       index < PageCount(gImageBytes) * config::kPageSizeBytes; ++index) {
    if (gFlash[config::kAppStart + index] != 0xFFU) {
      return false;
    }
  }
  return true;
}

void RunTransfer(World& world, SenderRunner<SenderHw>& sender,
                 ReceiverRunner<ReceiverHw, SdCard>& receiver,
                 ReceiverHw& receiver_hw, unsigned long limit) {
  for (unsigned long step = 0UL; (step < limit) && !receiver_hw.reset_requested;
       ++step) {
    world.now += 5U;
    e2e_eeprom::Select(kSenderBank);
    sender.Poll();
    e2e_eeprom::Select(kReceiverBank);
    receiver.Poll();
  }
}

void InstallStaged(SdCard& sd, bool interrupt_install) {
  if (interrupt_install) {
    BootHw interrupted_hw;
    interrupted_hw.interrupt_first_page = true;
    BootRunner<BootHw, SdCard> interrupted(interrupted_hw, sd, kStageBase,
                                           kGoldenBase);
    assert(interrupted.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
    try {
      interrupted.Poll();
      assert(false);
    } catch (int cut) {
      assert(cut == 1 && !interrupted_hw.jumped && !AppliedUpdateMatches());
    }
  }
  BootHw boot_hw;
  BootRunner<BootHw, SdCard> boot(boot_hw, sd, kStageBase, kGoldenBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(boot_hw.jumped && boot_hw.jump_address == config::kAppStart &&
         !boot_hw.held);
  assert(boot.context().state == BootState::kStopped);
  assert(AppliedUpdateMatches() != interrupt_install);
}

// Hardware provisioning writes one journal record. Starting the Receiver must
// pre-program the spare slot, so the first checkpoint does not have to program
// a whole never-written record inside its deadline.
void BeginPreparesTheSpareJournalSlot() {
  SdCard sd;
  Provision(sd);
  uint8_t* bank = e2e_eeprom::banks[kReceiverBank];
  memset(bank + kJournalSlotBytes, 0xFF, kJournalSlotBytes);  // cold spare
  World world;
  ReceiverHw receiver_hw(world);
  ReceiverRunner<ReceiverHw, SdCard> receiver(receiver_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  SlotStore view;
  Slot before{}, after{};
  bool present = false;
  assert(view.Open(1U, 1U) == FotaStatus::kOk);
  assert(view.Load(before, present) == FotaStatus::kOk && present);
  assert(bank[kJournalSlotBytes] == 0xFFU);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(view.Load(after, present) == FotaStatus::kOk && present);
  assert(after.kind == before.kind && after.pages_done == before.pages_done);
  assert(memcmp(bank, bank + kJournalSlotBytes, kJournalHeaderBytes) == 0);
}

void FullUpdateCycle(const Fault& fault, bool interrupt_install = false) {
  SdCard sd;
  Provision(sd);
  World world;
  world.fault = fault;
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
    fprintf(stderr,
            "stalled: sender state=%u op=%u page=%u window=%u reason=%u "
            "ticket=%u | receiver state=%u phase=%u op=%u page=%u mask=%u "
            "pages_done=%u | to_rx=%u to_tx=%u\n",
            static_cast<unsigned>(sender.context().state),
            static_cast<unsigned>(sender.context().operation),
            sender.context().page, sender.context().window,
            static_cast<unsigned>(sender.context().reason),
            sender.context().ticket,
            static_cast<unsigned>(receiver.context().state),
            static_cast<unsigned>(receiver.context().phase),
            static_cast<unsigned>(receiver.context().operation),
            receiver.context().page, receiver.context().mask,
            receiver.context().pages_done, world.delivered_to_receiver,
            world.delivered_to_sender);
  }
  assert(receiver_hw.reset_requested);
  assert(receiver.context().state == ReceiverState::kRebooting);
  assert(!sender.confirmed());
  InstallStaged(sd, interrupt_install);
  ReceiverHw receiver_v2_hw(world);
  ReceiverRunner<ReceiverHw, SdCard> receiver_v2(receiver_v2_hw, sd,
                                                 kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver_v2.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  for (unsigned long step = 0UL;
       (step < 200000UL) && !sender.confirmed() &&
       (sender.context().state != SenderState::kError ||
        sender.context().request_present);
       ++step) {
    world.now += 5U;
    e2e_eeprom::Select(kSenderBank);
    sender.Poll();
    e2e_eeprom::Select(kReceiverBank);
    receiver_v2.Poll();
  }
  assert(sender.confirmed() != interrupt_install);
  assert(sender.context().state ==
         (interrupt_install ? SenderState::kError : SenderState::kIdle));
  SlotStore slots;
  Slot slot{};
  bool present = false;
  e2e_eeprom::Select(kReceiverBank);
  assert(slots.Open(config::kControlDevice,
                    static_cast<uint8_t>(config::kControlKeyVersion)) ==
         FotaStatus::kOk);
  assert(slots.Load(slot, present) == FotaStatus::kOk && present);
  assert(slot.kind == SlotKind::kActive &&
         slot.reason == (interrupt_install ? kStatusError : 0U) &&
         slot.report != interrupt_install);
}

// Every early packet lost, duplicated or delayed once must still converge.
void FaultSweep() {
  for (uint32_t index = 1U; index <= 24U; ++index) {
    FullUpdateCycle(Only(&Fault::drop_receiver, index));
    FullUpdateCycle(Only(&Fault::drop_sender, index));
    FullUpdateCycle(Only(&Fault::duplicate_receiver, index));
    FullUpdateCycle(Only(&Fault::duplicate_sender, index));
    FullUpdateCycle(Only(&Fault::delay_receiver, index));
    FullUpdateCycle(Only(&Fault::delay_sender, index));
  }
}

// Packet count N means the first N Sender packets get through (N >= 1).
// A dead link must exhaust the bounded retries, never reboot, never touch
// flash.
void BlackoutExhaustsRetriesWithoutInstall(uint32_t sender_packets_before) {
  SdCard sd;
  Provision(sd);
  World world;
  world.fault.blackout_sender_after = sender_packets_before;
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
  assert(!receiver_hw.reset_requested);
  assert(!sender.confirmed());
  assert(sender.context().state == SenderState::kError);
  assert(memcmp(&gFlash[config::kAppStart], gFactoryBin, 600U) == 0);
}

// Staging-area reads of one clean `pages`-page update, up to the install
// request. `lost_ack_page` loses that page's final ACK once (kNoPage: none).
constexpr uint32_t kNoPage = 0xFFFFFFFFU;

uint32_t StageReads(uint32_t pages, uint32_t lost_ack_page = kNoPage) {
  const uint32_t saved_bytes = gImageBytes;
  gImageBytes = pages * config::kPageSizeBytes;
  SdCard sd;
  Provision(sd);
  sd.stage_reads = 0U;
  World world;
  if (lost_ack_page != kNoPage) {
    world.fault.drop_page_ack = true;
    world.fault.drop_ack_window =
        (lost_ack_page * kWindowsPerPage) + (kWindowsPerPage - 1U);
  }
  SenderHw sender_hw(world);
  ReceiverHw receiver_hw(world);
  SenderRunner<SenderHw> sender(sender_hw);
  ReceiverRunner<ReceiverHw, SdCard> receiver(receiver_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  e2e_eeprom::Select(kSenderBank);
  assert(sender.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(sender.StartUpdate() == FotaStatus::kOk);
  RunTransfer(world, sender, receiver, receiver_hw, 400000UL);
  assert(receiver_hw.reset_requested);
  const uint32_t reads = sd.stage_reads;
  InstallStaged(sd, false);
  assert(AppliedUpdateMatches());
  gImageBytes = saved_bytes;
  return reads;
}

// A checkpoint must not re-read the staged prefix: cost per page is constant.
void CheckpointReadsGrowLinearly() {
  const uint32_t eight = StageReads(8U);
  const uint32_t sixteen = StageReads(16U);
  assert(sixteen <= (2U * eight) + 16U);
}

// A resent last page is re-ACKed from the journal, not by re-reading the SD.
void LostPageAckIsReAckedFromJournal() {
  const uint32_t clean = StageReads(16U);
  const uint32_t lost = StageReads(16U, 14U);
  assert(lost <= clean + (4U * config::kFragmentsPerPage));
}

// A Sender that gave up mid-transfer leaves the Receiver waiting; a restarted
// Sender with a newer session must be able to finish the update.
void AbortedSessionIsSupersededByNewSend() {
  SdCard sd;
  Provision(sd);
  World world;
  world.fault.blackout_sender_after = 6U;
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
  assert(sender.context().state == SenderState::kError);
  assert(receiver.context().state == ReceiverState::kReceiving);
  const uint32_t abandoned = receiver.context().session;

  world.fault.blackout_sender_after = 0U;
  SenderRunner<SenderHw> restarted(sender_hw);
  e2e_eeprom::Select(kSenderBank);
  assert(restarted.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(restarted.StartUpdate() == FotaStatus::kOk);
  RunTransfer(world, restarted, receiver, receiver_hw, 200000UL);
  assert(receiver_hw.reset_requested);
  assert(receiver.context().state == ReceiverState::kRebooting);
  assert(receiver.context().session > abandoned);
  InstallStaged(sd, false);
  assert(AppliedUpdateMatches());
}

void TamperedStageHasSafeFallback(bool corrupt_active) {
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
  if (corrupt_active) gFlash[config::kAppStart] ^= 1U;
  BootHw boot_hw;
  BootRunner<BootHw, SdCard> boot(boot_hw, sd, kStageBase, kGoldenBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(boot_hw.jumped);
  assert(boot_hw.erases != 0U);
  assert(memcmp(&gFlash[config::kAppStart], gImage, 64U) != 0);
  assert(gFlash[config::kAppStart] == 0x00U);
  SlotStore store;
  Slot slot{};
  bool present = false;
  assert(store.Open(1U, 1U) == FotaStatus::kOk);
  assert(store.Load(slot, present) == FotaStatus::kOk && present);
  assert(slot.kind == SlotKind::kInstall && slot.active_golden);
  assert(slot.consumed == 1U && slot.reason == kStatusError);
  if (corrupt_active) {
    ReceiverHw recovered_hw(world);
    ReceiverRunner<ReceiverHw, SdCard> recovered(recovered_hw, sd, kStageBase);
    assert(recovered.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
    e2e_eeprom::Select(kSenderBank);
    assert(sender.context().request_present);
    for (unsigned long step = 0UL;
         step < 20000UL && sender.context().request_present; ++step) {
      world.now += 5U;
      e2e_eeprom::Select(kSenderBank);
      sender.Poll();
      e2e_eeprom::Select(kReceiverBank);
      recovered.Poll();
    }
    assert(sender.context().state == SenderState::kError &&
           !sender.context().request_present);
    e2e_eeprom::Select(kSenderBank);
    SenderRunner<SenderHw> next(sender_hw);
    assert(next.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
    assert(next.StartUpdate() == FotaStatus::kOk);
    RunTransfer(world, next, recovered, recovered_hw, 200000UL);
    assert(recovered_hw.reset_requested);
    BootHw next_hw;
    BootRunner<BootHw, SdCard> later(next_hw, sd, kStageBase, kGoldenBase);
    assert(later.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
    later.Poll();
    assert(next_hw.jumped && AppliedUpdateMatches());
    assert(store.Load(slot, present) == FotaStatus::kOk && present &&
           !slot.active_golden);
    assert(slot.consumed == 2U);
  }
}

uint32_t ReadImageFile(const char* path, uint8_t* data, size_t capacity) {
  FILE* file = fopen(path, "rb");
  assert(file != nullptr);
  const size_t size = fread(data, 1U, capacity, file);
  assert(size > 0U && fgetc(file) == EOF && !ferror(file));
  assert(fclose(file) == 0);
  return static_cast<uint32_t>(size);
}

void PowerCutDuringSecondStagedPageResumesCheckpoint() {
  SdCard sd;
  Provision(sd);
  World world;
  SenderHw tx_hw(world);
  ReceiverHw rx_hw(world);
  SenderRunner<SenderHw> sender(tx_hw);
  ReceiverRunner<ReceiverHw, SdCard> receiver(rx_hw, sd, kStageBase);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  e2e_eeprom::Select(kSenderBank);
  assert(sender.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  assert(sender.StartUpdate() == FotaStatus::kOk);
  for (unsigned step = 0U; step < 10000U && receiver.context().pages_done == 0U;
       ++step) {
    RunTransfer(world, sender, receiver, rx_hw, 1UL);
  }
  assert(receiver.context().pages_done == 1U);
  gSd[config::kPageSizeBytes] ^= 1U;
  BootHw boot_hw;
  BootRunner<BootHw, SdCard> boot(boot_hw, sd, kStageBase, kGoldenBase);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(boot_hw.jumped && boot_hw.erases == 0U);

  World restarted;
  ReceiverHw restarted_hw(restarted);
  ReceiverRunner<ReceiverHw, SdCard> resumed(restarted_hw, sd, kStageBase);
  assert(resumed.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  Deliver(restarted.to_receiver, world.start, config::kHeaderSize,
          restarted.now);
  resumed.Poll();
  assert(resumed.context().session == 1U && resumed.context().pages_done == 1U);
  uint8_t response[kMaxPacketBytes];
  uint8_t length = 0U;
  assert(Take(restarted.to_sender, response, sizeof response, length,
              restarted.now + 1000U));
  bool accepted = false;
  uint16_t page = 0U;
  assert(DecodeStartReply(response, length, world.start, sizeof world.start,
                          accepted, page) == FotaStatus::kOk);
  assert(accepted && page == 1U);
}

void GoldenSignedWithNormalKeyCannotErase() {
  SdCard sd;
  Provision(sd);
  gGolden = MakeHeader(&gSd[kGoldenBase], 400U, 1U, 0U);
  SlotStore slots;
  assert(slots.Open(1U, 1U) == FotaStatus::kOk);
  Slot slot{};
  bool present = false;
  assert(slots.Load(slot, present) == FotaStatus::kOk && present);
  slot.raw_layout.golden_header = gGolden;
  uint8_t payload[kSlotPayloadBytes];
  assert(EncodeSlot(slot, 1U, 1U, payload) == FotaStatus::kOk);
  Journal journal;
  assert(journal.Configure(kSlotPayloadBytes, 3U) == FotaStatus::kOk);
  assert(journal.Save(payload) == FotaStatus::kOk);
  gFlash[config::kAppStart] ^= 1U;
  BootHw hw;
  BootRunner<BootHw, SdCard> boot(hw, sd, kStageBase, kGoldenBase);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(hw.held && !hw.jumped && hw.erases == 0U);
}

void ActiveFlashBootsWithoutSd() {
  SdCard sd;
  Provision(sd);
  BootHw hw;
  hw.storage_available = false;
  BootRunner<BootHw, SdCard> boot(hw, sd, kStageBase, kGoldenBase);
  assert(boot.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  boot.Poll();
  assert(hw.jumped && !hw.held && hw.storage_opens == 0U && hw.erases == 0U);
  gFlash[config::kAppStart] ^= 1U;
  BootHw damaged;
  damaged.storage_available = false;
  BootRunner<BootHw, SdCard> recovery(damaged, sd, kStageBase, kGoldenBase);
  assert(recovery.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  recovery.Poll();
  assert(!damaged.jumped && damaged.held && damaged.erases == 0U);
  // A failed verification never announces a verified application or handoff.
  assert(damaged.notice_count == 0U);
}

// An authenticated image that does not raise the active version never starts.
void RollbackIsRejected(uint32_t factory_version, uint32_t sender_version) {
  gFactoryVersion = factory_version;
  gSenderVersion = sender_version;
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
  RunTransfer(world, sender, receiver, receiver_hw, 20000UL);
  assert(!receiver_hw.reset_requested);
  assert(receiver.context().state != ReceiverState::kRebooting);
  assert(receiver.context().pages_done == 0U);
  assert(!sender.confirmed());
  assert(memcmp(&gFlash[config::kAppStart], gFactoryBin, 600U) == 0);
  gFactoryVersion = 1U;
  gSenderVersion = 2U;
}
bool PageErrorReady(const World& world, const SenderContext& context) {
  if (context.state != SenderState::kSending ||
      context.window != kWindowsPerPage - 1U)
    return true;
  const Inbox& incoming = world.to_sender;
  return incoming.count != 0U && incoming.ready_at[incoming.head] <= world.now;
}

void SimulateUart(const char* path, const char* version, const char* fault) {
  gImageBytes = ReadImageFile(path, gImage, sizeof gImage);
  gSenderVersion = static_cast<uint32_t>(strtoul(version, nullptr, 10));
  SdCard sd;
  Provision(sd, false);
  sd.fail_stage_write = strcmp(fault, "sd-write") == 0;
  World world;
  world.fault.drop_page_ack = strcmp(fault, "lost-ack") == 0;
  world.fault.hide_install_result = strcmp(fault, "lost-install-result") == 0;
  world.fault.inject_stale_result = world.fault.hide_install_result;
  NativeUart io;
  io.SetDisconnect(strcmp(fault, "uart-disconnect") == 0);
  UartImage<NativeUart> image(io);
  SenderHw sender_hw(world);
  sender_hw.stream = &image;
  SenderRunner<SenderHw> sender(sender_hw);
  SenderUart<NativeUart, SenderHw> uart(io, image, sender);
  ReceiverHw receiver_hw(world);
  ReceiverRunner<ReceiverHw, SdCard> receiver(receiver_hw, sd, kStageBase);
  ReceiverHw reloaded_hw(world);
  ReceiverRunner<ReceiverHw, SdCard> reloaded(reloaded_hw, sd, kStageBase);
  e2e_eeprom::Select(kReceiverBank);
  assert(receiver.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
  e2e_eeprom::Select(kSenderBank);
  uart.Ready(sender.Open(fota_test::kDeviceKey) == FotaStatus::kOk);
  bool booted = false;
  while (io.Connected()) {
    e2e_eeprom::Select(kSenderBank);
    const int byte = io.Get(uart.running() ? 0 : 1);
    if (byte >= 0) (void)uart.Feed(byte);
    if (!uart.running()) continue;
    world.now += 5U;
    if (!sd.fail_stage_write || PageErrorReady(world, sender.context()))
      uart.Poll();
    if (!uart.running() && world.fault.hide_install_result) {
      assert(!world.fault.inject_stale_result);
      world.fault.hide_install_result = false;
    }
    e2e_eeprom::Select(kReceiverBank);
    if (booted) {
      reloaded.Poll();
    } else {
      receiver.Poll();
      if (receiver_hw.reset_requested) {
        assert(memcmp(gSd + kStageBase, gImage, gImageBytes) == 0);
        InstallStaged(sd, strcmp(fault, "boot-interruption") == 0);
        assert(reloaded.Begin(fota_test::kDeviceKey) == FotaStatus::kOk);
        booted = true;
      }
    }
  }
}

}  // namespace

int main(int argc, char** argv) {
  if (argc == 5 && strcmp(argv[1], "--uart") == 0) {
    SimulateUart(argv[2], argv[3], argv[4]);
    return 0;
  }
  BeginPreparesTheSpareJournalSlot();
  FullUpdateCycle({});
  FullUpdateCycle(Only(&Fault::drop_receiver, 5U));
  FullUpdateCycle(Only(&Fault::drop_sender, 4U));
  FullUpdateCycle({}, true);
  FaultSweep();
  BlackoutExhaustsRetriesWithoutInstall(1U);
  BlackoutExhaustsRetriesWithoutInstall(2U);
  BlackoutExhaustsRetriesWithoutInstall(6U);
  AbortedSessionIsSupersededByNewSend();
  CheckpointReadsGrowLinearly();
  LostPageAckIsReAckedFromJournal();
  TamperedStageHasSafeFallback(false);
  TamperedStageHasSafeFallback(true);
  PowerCutDuringSecondStagedPageResumesCheckpoint();
  GoldenSignedWithNormalKeyCannotErase();
  ActiveFlashBootsWithoutSd();
  RollbackIsRejected(2U, 2U);
  RollbackIsRejected(5U, 2U);
  if (argc == 4) {
    gFactoryBytes = ReadImageFile(argv[1], gFactoryBin, sizeof gFactoryBin);
    gImageBytes = ReadImageFile(argv[2], gImage, sizeof gImage);
    assert(ReadImageFile(argv[3], gExpectedHeader, sizeof gExpectedHeader) ==
           sizeof gExpectedHeader);
    FullUpdateCycle({});
    puts(
        "PASS actual V1/V2 BINs, independent Python HMAC and exact installed "
        "bytes");
  }
  return 0;
}
