#include "sender/updi_block.h"

#include <assert.h>
#include <stddef.h>
#include <string.h>

using fota::UpdiBlock;
using fota::UpdiMailbox;

namespace {

// The host (third_party/upditerm/block_link.py) hard-codes this layout.
static_assert(offsetof(UpdiMailbox, magic) == 0U, "layout");
static_assert(offsetof(UpdiMailbox, mode) == 1U, "layout");
static_assert(offsetof(UpdiMailbox, rx_full) == 2U, "layout");
static_assert(offsetof(UpdiMailbox, tx_full) == 3U, "layout");
static_assert(offsetof(UpdiMailbox, tx_len) == 4U, "layout");
static_assert(offsetof(UpdiMailbox, rx_len) == 5U, "layout");
static_assert(offsetof(UpdiMailbox, rx) == 6U, "layout");
static_assert(offsetof(UpdiMailbox, tx) == 261U, "layout");

void HostWrites(UpdiBlock& block, const char* text) {
  UpdiMailbox& box = block.mailbox();
  const size_t length = strlen(text);
  memcpy(box.rx, text, length);
  box.rx_len = static_cast<uint8_t>(length);
  box.rx_full = 1U;
}

void EmptyMailboxYieldsNothing() {
  UpdiBlock block;
  block.Init();
  assert(block.mailbox().magic == fota::kMailboxMagic);
  assert(block.Get() == -1);
}

void BytesArriveInOrderThenTheBufferIsReleased() {
  UpdiBlock block;
  HostWrites(block, "ab\n");
  assert(block.Get() == 'a');
  assert(block.Get() == 'b');
  assert(block.mailbox().rx_full == 1U);
  assert(block.Get() == '\n');
  assert(block.mailbox().rx_full == 0U);
  assert(block.Get() == -1);
}

void FullLengthBlockIsDeliveredCompletely() {
  UpdiBlock block;
  block.Init();
  UpdiMailbox& box = block.mailbox();
  for (uint16_t i = 0U; i < fota::kMailboxRxBytes; ++i) {
    box.rx[i] = static_cast<uint8_t>(i);
  }
  box.rx_len = static_cast<uint8_t>(fota::kMailboxRxBytes);
  box.rx_full = 1U;
  for (uint16_t i = 0U; i < fota::kMailboxRxBytes; ++i) {
    assert(block.Get() == static_cast<int>(i & 0xFFU));
  }
  assert(box.rx_full == 0U);
  assert(block.Get() == -1);
}

void ZeroLengthIsReleased() {
  UpdiBlock block;
  HostWrites(block, "");
  assert(block.Get() == -1);
  assert(block.mailbox().rx_full == 0U);
}

bool PutLine(UpdiBlock& block, const char* line) {
  for (; *line != '\0'; ++line) {
    if (!block.PutByte(static_cast<uint8_t>(*line))) return false;
  }
  return true;
}

void OutputWaitsForTheHostToCollect() {
  UpdiBlock block;
  UpdiMailbox& box = block.mailbox();
  assert(PutLine(block, "hello"));
  assert(box.tx_full == 0U);  // nothing is published before Finish
  block.Finish();
  assert(box.tx_full == 1U);
  assert(box.tx_len == 6U);
  assert(memcmp(box.tx, "hello\n", 6U) == 0);
  assert(!block.PutByte('a'));  // the pending line must not be overwritten
  assert(box.tx_len == 6U);
  box.tx_full = 0U;  // the host collected it
  assert(PutLine(block, "again"));
  block.Finish();
  assert(box.tx_len == 6U);
  assert(memcmp(box.tx, "again\n", 6U) == 0);
}

void NewlineEndsAndPublishesTheLine() {
  UpdiBlock block;
  assert(block.PutByte('\n'));
  assert(block.mailbox().tx_full == 0U);  // an empty line is never published
  assert(
      PutLine(block, "reply\n"));  // what the firmware sends: text plus newline
  UpdiMailbox& box = block.mailbox();
  assert(box.tx_full == 1U);
  assert(box.tx_len == 6U);
  assert(memcmp(box.tx, "reply\n", 6U) == 0);
  assert(
      block.PutByte('\n'));  // a stray newline never republishes or clears it
  assert(box.tx_full == 1U && box.tx_len == 6U);
}

void RestartDropsAPartialLine() {
  UpdiBlock block;
  assert(PutLine(block, "partial"));  // a send that failed midway...
  block.Restart();                    // ...is dropped when the next send starts
  assert(PutLine(block, "next\n"));
  assert(block.mailbox().tx_len == 5U);
  assert(memcmp(block.mailbox().tx, "next\n", 5U) == 0);
}

void OverlongLineIsTruncatedToTheMailbox() {
  UpdiBlock block;
  for (uint16_t i = 0U; i < 300U; ++i) assert(block.PutByte('x'));
  block.Finish();
  assert(block.mailbox().tx_len == fota::kMailboxTxBytes);
  assert(block.mailbox().tx[fota::kMailboxTxBytes - 1U] == '\n');
}

void ActiveFollowsTheHostModeByte() {
  UpdiBlock block;
  assert(!block.Active());
  block.mailbox().mode = 1U;
  assert(block.Active());
  block.mailbox().mode = 2U;
  assert(!block.Active());
}

}  // namespace

int main() {
  EmptyMailboxYieldsNothing();
  BytesArriveInOrderThenTheBufferIsReleased();
  FullLengthBlockIsDeliveredCompletely();
  ZeroLengthIsReleased();
  OutputWaitsForTheHostToCollect();
  NewlineEndsAndPublishesTheLine();
  RestartDropsAPartialLine();
  OverlongLineIsTruncatedToTheMailbox();
  ActiveFollowsTheHostModeByte();
  return 0;
}
