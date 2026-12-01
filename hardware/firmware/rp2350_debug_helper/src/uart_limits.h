#ifndef DUTCHMATE_UART_LIMITS_H
#define DUTCHMATE_UART_LIMITS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define DMH_UART_SEND_MAX_BYTES 1024U
#define DMH_UART_LEGACY_BAUDRATE 460800U
#define DMH_UART_TX_MARGIN_US 100000U

static inline bool dmh_uart_baudrate_supported(uint32_t baudrate)
{
	switch (baudrate) {
	case 300: case 600: case 1200: case 2400: case 4800: case 9600:
	case 19200: case 38400: case 57600: case 115200: case 230400:
	case DMH_UART_LEGACY_BAUDRATE: case 921600:
		return true;
	default:
		return false;
	}
}

static inline uint64_t dmh_uart_tx_timeout_us(uint32_t baudrate, size_t length)
{
	if (baudrate == DMH_UART_LEGACY_BAUDRATE) {
		return DMH_UART_TX_MARGIN_US;
	}
	uint64_t divisor = 99ULL * baudrate;
	uint64_t wire_ms = (1000000ULL * length + divisor - 1U) / divisor;

	return wire_ms * 1000U + DMH_UART_TX_MARGIN_US;
}

#endif
