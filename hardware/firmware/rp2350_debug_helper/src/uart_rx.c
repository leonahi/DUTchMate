#include "uart_rx.h"

#include "platform_io.h"
#include "uart_tx.h"

#include <errno.h>
#include <stdint.h>

#include <hardware/timer.h>
#include <hardware/structs/uart.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/spinlock.h>

#define DUTCHMATE_DUT_UART_NODE DT_NODELABEL(uart0)
#define DUTCHMATE_DUT_UART_CHANNEL 0U
#define DUTCHMATE_UART_ISR_BUFFER_BYTES 64U

static const struct device *const dut_uart = DEVICE_DT_GET(DUTCHMATE_DUT_UART_NODE);
static struct dmh_uart_rx_ring rx_ring;
static struct k_spinlock rx_ring_lock;
static bool epoch_active;
static bool batch_acquisition;
static bool driver_faulted;

static void disable_uart(void)
{
	uart_irq_rx_disable(dut_uart);
	uart_irq_err_disable(dut_uart);
	hw_clear_bits(&uart0_hw->cr, UART_UARTCR_UARTEN_BITS | UART_UARTCR_RXE_BITS);
}

static void mark_driver_fault(void)
{
	k_spinlock_key_t key = k_spin_lock(&rx_ring_lock);

	driver_faulted = true;
	k_spin_unlock(&rx_ring_lock, key);
	dutchmate_uart_tx_driver_fault();
	uart_irq_rx_disable(dut_uart);
	uart_irq_err_disable(dut_uart);
}

static void dut_uart_callback(const struct device *device, void *user_data)
{
	uint8_t bytes[DUTCHMATE_UART_ISR_BUFFER_BYTES];
	uint64_t timestamp_us = time_us_64();
	bool pushed_in_callback = false;
	int result;

	ARG_UNUSED(user_data);
	result = uart_irq_update(device);
	if (result < 0) {
		mark_driver_fault();
		return;
	}
	result = uart_err_check(device);
	/* DUT reset can produce break/framing flags; checking clears them. */
	if (result < 0) {
		mark_driver_fault();
		return;
	}

	for (;;) {
		int ready = uart_irq_rx_ready(device);

		if (ready < 0) {
			mark_driver_fault();
			return;
		}
		if (ready == 0) {
			break;
		}

		int received = uart_fifo_read(device, bytes, sizeof(bytes));

		if (received < 0) {
			mark_driver_fault();
			return;
		}
		if (received == 0) {
			break;
		}

		K_SPINLOCK(&rx_ring_lock) {
			if (epoch_active) {
				/* Reads in this callback already share its entry timestamp. */
				if (batch_acquisition && pushed_in_callback &&
				    dmh_uart_rx_ring_extend_callback(
					    &rx_ring, bytes, (size_t)received, sizeof(bytes)
				    )) {
					continue;
				}
				pushed_in_callback = true;
				(void)dmh_uart_rx_ring_push(
					&rx_ring,
					DUTCHMATE_DUT_UART_CHANNEL,
					timestamp_us,
					bytes,
					(size_t)received
				);
			}
		}
	}
	dutchmate_uart_tx_handle_interrupt();
}

static int apply_baudrate(uint32_t baudrate)
{
	const struct uart_config config = {
		.baudrate = baudrate,
		.parity = UART_CFG_PARITY_NONE,
		.stop_bits = UART_CFG_STOP_BITS_1,
		.data_bits = UART_CFG_DATA_BITS_8,
		.flow_ctrl = UART_CFG_FLOW_CTRL_NONE,
	};
	struct uart_config actual;
	int result = uart_configure(dut_uart, &config);

	if (result != 0) {
		return result;
	}
	result = uart_config_get(dut_uart, &actual);
	if (result != 0 || actual.baudrate != baudrate || actual.parity != config.parity ||
	    actual.stop_bits != config.stop_bits || actual.data_bits != config.data_bits ||
	    actual.flow_ctrl != config.flow_ctrl) {
		return -EIO;
	}
	/* RX IRQs and the translator are off. Bound stale FIFO removal. */
	for (size_t count = 0; count <= DUTCHMATE_UART_ISR_BUFFER_BYTES; count++) {
		if ((uart0_hw->fr & UART_UARTFR_RXFE_BITS) != 0U) {
			if (uart_err_check(dut_uart) < 0) {
				return -EIO;
			}
			dutchmate_uart_tx_set_baudrate(baudrate);
			return 0;
		}
		(void)uart0_hw->dr;
	}
	return -EBUSY;
}

int dutchmate_uart_rx_initialize(void)
{
	int result;

	if (!device_is_ready(dut_uart)) {
		return -ENODEV;
	}
	result = uart_irq_callback_user_data_set(dut_uart, dut_uart_callback, NULL);
	if (result != 0) {
		return result;
	}

	disable_uart();
	dmh_uart_rx_ring_init(&rx_ring);
	epoch_active = false;
	driver_faulted = false;
	return 0;
}

static int start_uart(uint32_t baudrate, uint64_t *cutover_us)
{
	int result = apply_baudrate(baudrate);

	if (result != 0) {
		return result;
	}
	dmh_uart_rx_ring_init(&rx_ring);
	result = dutchmate_platform_uart_interface_set(true);
	if (result != 0) {
		return result;
	}

	K_SPINLOCK(&rx_ring_lock) {
		*cutover_us = time_us_64();
		driver_faulted = false;
		batch_acquisition = false;
		epoch_active = true;
	}
	hw_set_bits(&uart0_hw->cr, UART_UARTCR_RXE_BITS);
	uart_irq_err_enable(dut_uart);
	uart_irq_rx_enable(dut_uart);
	return 0;
}

int dutchmate_uart_rx_start(void)
{
	uint64_t cutover_us;

	return start_uart(DMH_UART_LEGACY_BAUDRATE, &cutover_us);
}

void dutchmate_uart_rx_enable_batching(void)
{
	K_SPINLOCK(&rx_ring_lock) {
		batch_acquisition = true;
	}
}

static int stop_uart(void)
{
	int result = dutchmate_platform_uart_interface_set(false);

	dutchmate_uart_tx_cancel();
	disable_uart();
	K_SPINLOCK(&rx_ring_lock) {
		epoch_active = false;
		dmh_uart_rx_ring_discard_retained(&rx_ring);
	}
	return result;
}

void dutchmate_uart_rx_stop(void)
{
	(void)stop_uart();
}

int dutchmate_uart_rx_configure(uint32_t baudrate, uint64_t *cutover_us)
{
	int result = stop_uart();

	if (result != 0) {
		return result;
	}
	/* Configuration is the first command. Any character already shifting
	 * at the legacy rate has finished before its divisor is changed.
	 */
	k_busy_wait(25);
	return start_uart(baudrate, cutover_us);
}

bool dutchmate_uart_rx_faulted(void)
{
	bool faulted;

	K_SPINLOCK(&rx_ring_lock) {
		faulted = driver_faulted;
	}
	return faulted;
}

int dutchmate_uart_rx_take_before(
	bool sequence_limit_active,
	uint64_t sequence_limit,
	uint8_t *output,
	size_t output_capacity,
	enum dmh_uart_rx_observation_kind *kind,
	struct dmh_uart_rx_chunk *chunk,
	struct dmh_uart_rx_overflow *overflow
)
{
	int result;

	K_SPINLOCK(&rx_ring_lock) {
		result = dmh_uart_rx_ring_take_before(
			&rx_ring,
			sequence_limit_active,
			sequence_limit,
			output,
			output_capacity,
			kind,
			chunk,
			overflow
		);
	}
	return result;
}

void dutchmate_uart_rx_snapshot_observation(
	struct dmh_uart_rx_snapshot *snapshot,
	uint64_t *observation_sequence
)
{
	K_SPINLOCK(&rx_ring_lock) {
		dmh_uart_rx_ring_snapshot_observation(
			&rx_ring,
			snapshot,
			observation_sequence
		);
	}
}

bool dutchmate_uart_rx_peek_chunk(
	bool limited, uint64_t limit, struct dmh_uart_rx_chunk *chunk
)
{
	bool available;

	K_SPINLOCK(&rx_ring_lock) {
		available = dmh_uart_rx_ring_peek_chunk(&rx_ring, limited, limit, chunk);
	}
	return available;
}
