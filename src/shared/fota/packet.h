#ifndef FOTA_SHARED_FOTA_PACKET_H_
#define FOTA_SHARED_FOTA_PACKET_H_

#include <stddef.h>
#include <stdint.h>

#include "protocol_constants.h"
#include "shared/fota/model.h"

namespace fota {

static_assert(config::kFeedbackBitmapSize == 1U);
static_assert(config::kWindowSize <= 8U);

struct HeaderPacket {
  uint32_t session_id;
  uint32_t firmware_size;
  uint32_t firmware_version;
  uint32_t image_crc32;
  uint8_t image_hmac[config::kHmacTagSize];
};

struct DataPacket {
  uint32_t session_id;
  uint16_t fragment_index;
  uint8_t payload_len;
  uint8_t payload[config::kChunkSizeBytes];
};

struct FeedbackPacket {
  uint32_t session_id;
  uint16_t window_index;
  uint8_t missing_bitmap;
};

[[nodiscard]] FotaStatus EncodeHeader(const HeaderPacket& header,
                                      uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus DecodeHeader(const uint8_t* input, size_t length,
                                      HeaderPacket& header);
[[nodiscard]] FotaStatus EncodeData(const DataPacket& data, uint8_t* output,
                                    size_t capacity);
[[nodiscard]] FotaStatus DecodeData(const uint8_t* input, size_t length,
                                    DataPacket& data);
[[nodiscard]] FotaStatus EncodeFeedback(const FeedbackPacket& feedback,
                                        uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus DecodeFeedback(const uint8_t* input, size_t length,
                                        FeedbackPacket& feedback);
[[nodiscard]] FotaStatus ValidateFeedbackWindow(const FeedbackPacket& feedback,
                                                uint32_t firmware_size);

}  // namespace fota

#endif
