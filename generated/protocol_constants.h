// GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml
// Generator: tools/config/fota_config.py
// Source SHA256: 9af10eb6222bc3d8c0bdc785174e7d8d0eae31fdb935c720a52dcf6755d6777a
#ifndef FOTA_PROTOCOL_CONSTANTS_H_
#define FOTA_PROTOCOL_CONSTANTS_H_

#include <stdint.h>
#include "fota_memory_layout.h"

namespace fota::config {

inline constexpr uint8_t kProtocolVersion = 1U;
inline constexpr uint16_t kChunkSizeBytes = 128U;
inline constexpr uint16_t kWindowSize = 1U;
inline constexpr uint16_t kPageSizeBytes = kFlashPageBytes;
inline constexpr uint16_t kFragmentsPerPage = 4U;
inline constexpr uint16_t kFeedbackBitmapSize = 1U;
inline constexpr uint16_t kFeedbackWindowFlag = 32768U;
inline constexpr uint16_t kHmacTagSize = 32U;
inline constexpr uint8_t kHeaderPacketType = 1U;
inline constexpr uint8_t kDataPacketType = 2U;
inline constexpr uint8_t kFeedbackPacketType = 3U;
inline constexpr uint16_t kCrc16Polynomial = 4129U;
inline constexpr uint16_t kCrc16Initial = 65535U;
inline constexpr uint16_t kCrc16XorOutput = 0U;
inline constexpr uint16_t kCrc16Check = 10673U;
inline constexpr bool kCrc16ReflectInput = false;
inline constexpr bool kCrc16ReflectOutput = false;
inline constexpr uint32_t kCrc32Polynomial = 79764919U;
inline constexpr uint32_t kCrc32Initial = 4294967295U;
inline constexpr uint32_t kCrc32XorOutput = 4294967295U;
inline constexpr uint32_t kCrc32Check = 3421780262U;
inline constexpr bool kCrc32ReflectInput = true;
inline constexpr bool kCrc32ReflectOutput = true;
inline constexpr uint16_t kHeaderPacketTypeOffset = 0U;
inline constexpr uint16_t kHeaderProtocolVersionOffset = 1U;
inline constexpr uint16_t kHeaderSessionIdOffset = 2U;
inline constexpr uint16_t kHeaderFirmwareSizeOffset = 6U;
inline constexpr uint16_t kHeaderFirmwareVersionOffset = 10U;
inline constexpr uint16_t kHeaderImageCrc32Offset = 14U;
inline constexpr uint16_t kHeaderImageHmacSha256Offset = 18U;
inline constexpr uint16_t kHeaderCrcCoveredSize = 50U;
inline constexpr uint16_t kHeaderSize = 52U;
inline constexpr uint16_t kDataPacketTypeOffset = 0U;
inline constexpr uint16_t kDataSessionIdOffset = 1U;
inline constexpr uint16_t kDataFragmentIndexOffset = 5U;
inline constexpr uint16_t kDataPayloadLenOffset = 7U;
inline constexpr uint16_t kDataPayloadOffset = 8U;
inline constexpr uint16_t kDataCrcCoveredSize = 136U;
inline constexpr uint16_t kDataSize = 138U;
inline constexpr uint16_t kFeedbackPacketTypeOffset = 0U;
inline constexpr uint16_t kFeedbackSessionIdOffset = 1U;
inline constexpr uint16_t kFeedbackWindowIndexOffset = 5U;
inline constexpr uint16_t kFeedbackMissingBitmapOffset = 7U;
inline constexpr uint16_t kFeedbackCrcCoveredSize = 8U;
inline constexpr uint16_t kFeedbackSize = 10U;
inline constexpr uint16_t kAuthMetadataProtocolVersionOffset = 0U;
inline constexpr uint16_t kAuthMetadataFirmwareVersionOffset = 1U;
inline constexpr uint16_t kAuthMetadataFirmwareSizeOffset = 5U;
inline constexpr uint16_t kAuthMetadataImageCrc32Offset = 9U;
inline constexpr uint16_t kAuthMetadataSize = 13U;
inline constexpr bool kDebugEnabled = true;
inline constexpr uint8_t kSenderStartRetries = 1U;
inline constexpr uint8_t kSenderFragmentRetries = 0U;
inline constexpr uint8_t kSenderPageRetries = 1U;
inline constexpr uint32_t kReceiverReceiveRetries = 1U;
inline constexpr uint32_t kReceiverSyncRetries = 1U;
inline constexpr uint32_t kReceiverWriteRetries = 3U;
inline constexpr uint32_t kReceiverWriteTimeMs = 3000U;
inline constexpr uint32_t kReceiverSyncTimeMs = 5000U;
inline constexpr uint32_t kReceiverCheckpointTimeMs = 1000U;
inline constexpr uint32_t kReceiverNegotiationTimeMs = 15000U;
inline constexpr uint32_t kReceiverLaunchToleranceMs = 0U;
inline constexpr uint32_t kReceiverVerifyTimeMs = 60000U;
inline constexpr uint32_t kReceiverCommitTimeMs = 1000U;
inline constexpr uint32_t kReceiverResetTimeMs = 2000U;
inline constexpr uint32_t kBootloaderInstallRetries = 2U;
inline constexpr uint32_t kTimingDataAirtimeMs = 240U;
inline constexpr uint32_t kTimingFeedbackAirtimeMs = 50U;
inline constexpr uint32_t kTimingSlotMs = 300U;
inline constexpr uint32_t kTimingTurnaroundMs = 50U;
inline constexpr uint32_t kTimingMarginMs = 20U;
inline constexpr uint32_t kTimingLaunchToleranceMs = 5U;
inline constexpr uint32_t kTimingAckWindowMs = 2000U;
inline constexpr uint32_t kTimingStartTimeoutMs = 20000U;
inline constexpr uint32_t kTimingPollMs = 1000U;
inline constexpr uint32_t kTimingResultMs = 4600000U;
inline constexpr uint32_t kControlDevice = 1U;
inline constexpr uint32_t kControlKeyVersion = 1U;
inline constexpr uint32_t kImageFlashAddress = 51200U;
inline constexpr uint32_t kStorageSectorBytes = 512U;
inline constexpr uint32_t kStorageRawPartitionType = 218U;
inline constexpr uint32_t kStorageStageBaseOffset = 0U;
inline constexpr uint32_t kStorageGoldenBaseOffset = 106496U;
inline constexpr uint32_t kStorageExtent = 212992U;
inline constexpr uint32_t kStorageSlotBytes = 106496U;
inline constexpr uint32_t kStorageMaxFirmwareBytes = 106496U;
inline constexpr uint32_t kStorageRawLba = 129024U;
inline constexpr uint32_t kStorageGoldenLba = 129232U;
inline constexpr uint32_t kApplicationSlowIntervalMs = 2000U;
inline constexpr uint32_t kApplicationFastIntervalMs = 200U;
inline constexpr uint16_t kEepromJournalSlots = 2U;
inline constexpr uint16_t kEepromFormatVersion = 3U;
inline constexpr uint16_t kEepromCommitMarker = 165U;
inline constexpr uint32_t kRadioFrequencyHz = 915000000U;
inline constexpr uint32_t kRadioSpreadingFactor = 7U;
inline constexpr uint32_t kRadioBandwidthHz = 125000U;
inline constexpr uint32_t kRadioCodingRate = 5U;
inline constexpr uint32_t kRadioPreambleSymbols = 8U;
inline constexpr uint32_t kRadioSyncWord = 18U;
inline constexpr bool kRadioCrcEnabled = true;
inline constexpr bool kRadioImplicitHeader = false;
inline constexpr bool kRadioInvertIq = false;
inline constexpr uint32_t kRadioTxPowerDbm = 2U;

}  // namespace fota::config

#endif
