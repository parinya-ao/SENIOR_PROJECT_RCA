// Exercises the real SD line reader against a bounded host file double.
#include <assert.h>
#include <stddef.h>
#include <string.h>

#include "logger.h"
#include "raw-storage.h"
#include "sd-storage.h"
#include "sd-utils.h"

static void CheckRawStorage() {
  Sd2Card card;
  RawStorage raw(card);
  const uint8_t data[] = {1, 2, 3};
  card.sectors[0][510] = 0x77;
  card.sectors[1][2] = 0x88;
  assert(raw.write(511, data, sizeof data));
  assert(card.sectors[0][510] == 0x77 && card.sectors[1][2] == 0x88);
  uint8_t output[3] = {};
  assert(raw.read(511, output, sizeof output));
  assert(memcmp(output, data, sizeof output) == 0);
  card.sectors[1][0] = 0x55;
  assert(raw.sync());
  assert(raw.read(512, output, 1) && output[0] == 0x55);

  card.fail_write = 1;
  const uint8_t changed = 0xa5;
  assert(!raw.write(512, &changed, 1));
  assert(!raw.sync());
  assert(raw.read(512, output, 1) && output[0] == 0x55);

  card.fail_read = 2;
  assert(!raw.read(1024, output, 1));
  assert(!raw.write(1024, &changed, 1));
  assert(!raw.read((1ULL << 41), output, 1));
  assert(!raw.read(0, nullptr, 1));
  assert(raw.write(511, nullptr, 0));
}

static void CheckPartitionRead() {
  Sd2Card card;
  mbr_t mbr;
  mbr.mbrSig0 = 0x55;
  mbr.part[0] = {STORAGE_PARTITION_ID, 2, 11};
  uint8_t config = 9;
  uint32_t data = 9, size = 9, log = 9, log_size = 9;
  memcpy(card.sectors[0], &mbr, sizeof mbr);
  get_data_and_log_partitions(card, &config, &data, &size, &log, &log_size);
  assert(data == 0 && size == 0);

  mbr.mbrSig1 = 0xaa;
  memcpy(card.sectors[0], &mbr, sizeof mbr);
  get_data_and_log_partitions(card, &config, &data, &size, &log, &log_size);
  assert(data == 2 && size == 11);

  card.fail_read = 0;
  get_data_and_log_partitions(card, &config, &data, &size, &log, &log_size);
  assert(data == 0 && size == 0);
}

static void CheckRecordSynchronization() {
  Sd2Card card;
  Storage<uint8_t> storage(card);
  assert(storage.setup(0, 4, true));
  assert(storage.push(0x42));
  card.fail_write = 0;
  assert(!storage.push(0x99));
  assert(!storage.pop());
  storage.clear();
  assert(storage.count() == 1);
  uint8_t first = 0;
  assert(storage.top(&first) && first == 0x42);
  card.fail_write = UINT32_MAX;

  Storage<uint8_t> reopened(card);
  assert(reopened.setup(0, 4, false));
  assert(reopened.count() == 1);
  assert(reopened.top(&first) && first == 0x42);

  card.fail_read = 0;
  Storage<uint8_t> unavailable(card);
  assert(!unavailable.setup(0, 4, false));
  assert(!unavailable.push(1));
}

static void CheckLoggerSynchronization() {
  Sd2Card card;
  Logger logger(card);
  assert(logger.setup(0, 4, true));
  logger.writeraw("a", 1);
  card.fail_write = 0;
  logger.writeraw("x", 1);
  card.fail_write = UINT32_MAX;
  logger.writeraw("b", 1);
  assert(card.sectors[1][0] == 'a' && card.sectors[1][1] == 'b');

  Logger reopened(card);
  assert(reopened.setup(0, 4, false));
  reopened.writeraw("c", 1);
  assert(card.sectors[1][2] == 'c');
}

int main() {
  CheckRawStorage();
  CheckPartitionRead();
  CheckRecordSynchronization();
  CheckLoggerSynchronization();
  char input[263];
  size_t input_size = 0;
  memset(input + input_size, 'A', 127);
  input_size += 127;
  input[input_size++] = '\n';
  memset(input + input_size, 'B', 128);
  input_size += 128;
  input[input_size++] = '\n';
  memcpy(input + input_size, "next\n", 5);
  input_size += 5;

  SdFile file;
  file.SetInput(input, input_size);

  char* line = read_line(file);
  assert(line != nullptr && strlen(line) == 127);
  assert(line[0] == 'A' && line[126] == 'A');

  line = read_line(file);
  assert(line != nullptr && strlen(line) == 127);
  assert(line[0] == 'B' && line[126] == 'B');
  assert(strcmp(read_line(file), "next") == 0);
  assert(read_line(file) == nullptr);
}
