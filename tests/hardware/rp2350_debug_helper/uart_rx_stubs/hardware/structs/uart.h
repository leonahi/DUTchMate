#include "uart_rx_zephyr_stubs.h"

typedef struct {
	volatile uint32_t cr;
	volatile uint32_t fr;
	volatile uint32_t dr;
} uart_hw_t;

extern uart_hw_t fake_uart_registers;
#define uart0_hw (&fake_uart_registers)
#define UART_UARTCR_UARTEN_BITS 0x001U
#define UART_UARTCR_RXE_BITS 0x200U
#define UART_UARTFR_RXFE_BITS 0x010U

static inline void hw_clear_bits(volatile uint32_t *reg, uint32_t mask)
{
	*reg &= ~mask;
}

static inline void hw_set_bits(volatile uint32_t *reg, uint32_t mask)
{
	*reg |= mask;
}
