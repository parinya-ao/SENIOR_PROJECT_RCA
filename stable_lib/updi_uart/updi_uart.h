// Re-exports the pinned upditerm UART declarations used by board diagnostics.
#ifndef SENIOR_PROJECT_RCA_STABLE_LIB_UPDI_UART_SRC_UPDI_UART_H_
#define SENIOR_PROJECT_RCA_STABLE_LIB_UPDI_UART_SRC_UPDI_UART_H_

#include <stdint.h>

#if defined(__cplusplus) && !defined(_Bool)
// NOLINTNEXTLINE(bugprone-reserved-identifier): maps the C header's _Bool.
#define _Bool bool
#include "../../third_party/upditerm/updi_uart.h"
#undef _Bool
#else
#include "../../third_party/upditerm/updi_uart.h"
#endif

#endif  // SENIOR_PROJECT_RCA_STABLE_LIB_UPDI_UART_SRC_UPDI_UART_H_
