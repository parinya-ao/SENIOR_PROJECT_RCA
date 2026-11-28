#include "protocol_constants.h"

namespace {
using namespace fota::config;

static_assert(kProtocolVersion == 1U);
static_assert(kChunkSizeBytes == 128U);
static_assert(kWindowSize == 1U);
static_assert(kPageSizeBytes == 512U);
static_assert(kFragmentsPerPage == 4U);
static_assert(kFeedbackBitmapSize == 1U);
static_assert(kHmacTagSize == 32U);
static_assert(kHeaderPacketType == 1U);
static_assert(kDataPacketType == 2U);
static_assert(kFeedbackPacketType == 3U);
static_assert(kFeedbackWindowFlag == 0x8000U);
static_assert(kHeaderSize == 52U);
static_assert(kHeaderCrcCoveredSize == 50U);
static_assert(kHeaderSessionIdOffset == 2U);
static_assert(kHeaderFirmwareSizeOffset == 6U);
static_assert(kHeaderFirmwareVersionOffset == 10U);
static_assert(kHeaderImageCrc32Offset == 14U);
static_assert(kHeaderImageHmacSha256Offset == 18U);
static_assert(kDataSize == 138U);
static_assert(kDataCrcCoveredSize == 136U);
static_assert(kDataFragmentIndexOffset == 5U);
static_assert(kDataPayloadLenOffset == 7U);
static_assert(kDataPayloadOffset == 8U);
static_assert(kFeedbackSize == 10U);
static_assert(kFeedbackWindowIndexOffset == 5U);
static_assert(kFeedbackMissingBitmapOffset == 7U);
static_assert(kAuthMetadataSize == 13U);
static_assert(kAuthMetadataFirmwareVersionOffset == 1U);
static_assert(kAuthMetadataFirmwareSizeOffset == 5U);
static_assert(kAuthMetadataImageCrc32Offset == 9U);
static_assert(sizeof(kDebugEnabled) == 1U);
static_assert(kAppStart == 0x6000U);
static_assert(kFlashBytes == 131072U);
static_assert(kFlashPageBytes == 512U);
static_assert(kBootBytes == 24576U);
static_assert(kAppBytes == 106496U);
static_assert(kAppPages == 208U);
static_assert(kAppEnd == 0x20000U);
static_assert(kBootloaderBootPages == 0x30U);
static_assert(kBootloaderCodePages == 0U);
static_assert(kStorageStageBaseOffset == 0U);
static_assert(kStorageGoldenBaseOffset == 0x1A000U);
static_assert(kStorageMetadataOffset == 0x34000U);
static_assert(kStorageExtent == 0x34200U);
static_assert(kSenderStartRetries == 1U);
static_assert(kReceiverWriteTimeMs == 3000U);
}  // namespace

int main() { return 0; }
