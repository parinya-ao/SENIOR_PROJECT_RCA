#include "sd-utils.h"

#define PARTITION_ID_FAT16 0x06
#define PARTITION_ID_FAT16_LBA 0x0E

/**************************
 * Find configuration, data, and log partitions on an SD card.
 *
 * If found, start sector and the number of sectors of each partition are
 * returned via the specified pointers.
 */
void get_data_and_log_partitions(Sd2Card& card, uint8_t* config_part_idx,
                                 uint32_t* data_start, uint32_t* data_size,
                                 uint32_t* log_start, uint32_t* log_size) {
  if (config_part_idx) *config_part_idx = 0;
  if (data_start) *data_start = 0;
  if (data_size) *data_size = 0;
  if (log_start) *log_start = 0;
  if (log_size) *log_size = 0;
  mbr_t mbr{};
  if (!card.readBlock(0, reinterpret_cast<uint8_t*>(&mbr)) ||
      mbr.mbrSig0 != 0x55 || mbr.mbrSig1 != 0xaa) {
    return;
  }

  bool data_found = false;
  bool log_found = false;
  for (uint8_t i = 0; i < 4; ++i) {
    const auto& partition = mbr.part[i];
    if (config_part_idx && *config_part_idx == 0 &&
        (partition.type == PARTITION_ID_FAT16 ||
         partition.type == PARTITION_ID_FAT16_LBA)) {
      *config_part_idx = i + 1;
    }
    if (!data_found && partition.type == STORAGE_PARTITION_ID) {
      if (data_start) *data_start = partition.firstSector;
      if (data_size) *data_size = partition.totalSectors;
      data_found = true;
    }
    if (!log_found && partition.type == LOG_PARTITION_ID) {
      if (log_start) *log_start = partition.firstSector;
      if (log_size) *log_size = partition.totalSectors;
      log_found = true;
    }
  }
}

/*********************************************************
 * Open specified file located in the root folder of the specified volume
 */
bool open_file_in_root(SdFile& file, SdVolume& volume, const char* filename,
                       uint8_t oflag) {
  SdFile root;
  if (!root.openRoot(volume)) {
    return false;
  }

  if (!file.open(&root, filename, oflag)) {
    root.close();
    return false;
  }

  root.close();
  return true;
}

/*****************************************************
 * Read one line from the specified open file on SD
 */
char* read_line(SdFile& file) {
  static char buf[128];
  uint8_t pos = 0;

  while (true) {
    int c = file.read();
    if (c == -1) {
      if (pos == 0) return nullptr;
      break;
    }
    if (c == '\n' || c == '\r') break;
    if (pos < sizeof(buf) - 1U) {
      buf[pos++] = static_cast<char>(c);
    }
    // Continue to the delimiter after filling the buffer so the next call
    // starts at the next record instead of parsing the tail of this line.
  }
  buf[pos] = '\0';
  return buf;
}
