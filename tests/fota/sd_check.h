#pragma once
#include <stdio.h>

namespace sd_check {

inline const char* open_case = nullptr;
inline unsigned case_failures = 0;
inline unsigned total_failures = 0;
inline unsigned total_cases = 0;
inline const char* group = "UNIT";

inline void End() {
  if (open_case == nullptr) return;
  printf("[%s] %s %s\n", group, open_case,
         case_failures == 0U ? "PASS" : "FAIL");
  total_failures += case_failures;
  open_case = nullptr;
}

inline void Begin(const char* id) {
  End();
  open_case = id;
  case_failures = 0;
  ++total_cases;
}

inline int Finish() {
  End();
  printf("[%s] cases=%u failures=%u\n", group, total_cases, total_failures);
  return total_failures == 0U ? 0 : 1;
}

}  // namespace sd_check

#define CHECK(condition)                                                    \
  do {                                                                      \
    if (!(condition)) {                                                     \
      ++sd_check::case_failures;                                            \
      printf("  check failed %s:%d: %s\n", __FILE__, __LINE__, #condition); \
    }                                                                       \
  } while (0)

#define CASE(id) sd_check::Begin(id)
