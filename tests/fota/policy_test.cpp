#include "shared/fota/policy.h"

#include <assert.h>
#include <stdint.h>

int main() {
  // Policy on: only a strictly newer version may replace the active image.
  assert(!fota::RollsBack(true, true, 3U, 4U));
  assert(fota::RollsBack(true, true, 3U, 3U));
  assert(fota::RollsBack(true, true, 3U, 2U));
  assert(!fota::RollsBack(true, true, UINT32_MAX - 1U, UINT32_MAX));
  assert(fota::RollsBack(true, true, UINT32_MAX, UINT32_MAX));
  // Golden recovery leaves version 0 active: every normal image is newer.
  assert(!fota::RollsBack(true, true, 0U, 1U));
  // No active image yet: nothing to roll back from.
  assert(!fota::RollsBack(true, false, 0U, 1U));
  // Policy off: authenticated older images are accepted.
  assert(!fota::RollsBack(false, true, 5U, 4U));
  assert(!fota::RollsBack(false, true, 5U, 5U));
  return 0;
}
