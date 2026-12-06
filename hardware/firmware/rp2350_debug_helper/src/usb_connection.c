#include "usb_connection.h"

#include "cdc_tx.h"
#include "command_runtime.h"
#include "command_response.h"
#include "connection_epoch.h"
#include "hello.h"
#include "output_drain.h"
#include "platform_io.h"
#ifdef CONFIG_DUTCHMATE_STACK_PROBE
#include "stack_probe.h"
#endif
#include "telemetry.h"
#include "uart_event.h"
#include "uart_limits.h"
#include "uart_rx.h"

#include <errno.h>
#include <stddef.h>
#include <stdint.h>

#include <hardware/timer.h>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/irq.h>
#include <zephyr/sys/util.h>

#define DUTCHMATE_CDC_NODE DT_NODELABEL(cdc_acm_uart0)
#define DUTCHMATE_DEVELOPMENT_VID 0x2E8A
#define DUTCHMATE_DEVELOPMENT_PID 0x000A
#define CDC_TX_POLL_INTERVAL K_MSEC(1)
#define DTR_POLL_INTERVAL K_MSEC(10)
#define OUTPUT_DRAIN_BATCH_BUDGET 32U
#define BATCHED_OUTPUT_MIN_BAUDRATE 230400U
#define BATCHED_UART_CHUNK_BYTES 128U
#define BATCHED_FRAME_BYTES 256U
#define HIGH_RATE_BAUDRATE 921600U
#define CDC_TX_NO_PROGRESS_TIMEOUT_US 250000ULL
#define CDC_TX_HIGH_RATE_NO_PROGRESS_TIMEOUT_US 750000ULL

BUILD_ASSERT(sizeof(CONFIG_DUTCHMATE_FIRMWARE_VERSION) > 1U);
BUILD_ASSERT(sizeof(CONFIG_DUTCHMATE_FIRMWARE_VERSION) <= 65U);
BUILD_ASSERT(
	!IS_ENABLED(CONFIG_DUTCHMATE_PRODUCTION_BUILD) ||
	CONFIG_CDC_ACM_SERIAL_VID != DUTCHMATE_DEVELOPMENT_VID ||
	CONFIG_CDC_ACM_SERIAL_PID != DUTCHMATE_DEVELOPMENT_PID,
	"Production builds must override development USB VID/PID"
);
BUILD_ASSERT(DMH_HELLO_FRAME_CAPACITY <= DMH_CDC_TX_MAX_FRAME_BYTES);
BUILD_ASSERT(DMH_COMMAND_RESPONSE_FRAME_CAPACITY <= DMH_CDC_TX_MAX_FRAME_BYTES);
BUILD_ASSERT(DMH_TELEMETRY_FRAME_CAPACITY <= DMH_CDC_TX_MAX_FRAME_BYTES);
BUILD_ASSERT(DMH_UART_EVENT_FRAME_CAPACITY <= DMH_CDC_TX_MAX_FRAME_BYTES);
BUILD_ASSERT(DMH_TELEMETRY_FRAME_CAPACITY <= BATCHED_FRAME_BYTES);
/* A v1 UART frame adds fewer than 80 bytes to its padded base64 payload. */
BUILD_ASSERT(4U * DIV_ROUND_UP(BATCHED_UART_CHUNK_BYTES, 3U) + 80U <= BATCHED_FRAME_BYTES);

static const struct device *const cdc = DEVICE_DT_GET(DUTCHMATE_CDC_NODE);
static uint8_t uart_staging[DMH_UART_EVENT_MAX_DATA_BYTES];
static char evidence_frame[DMH_UART_EVENT_FRAME_CAPACITY];
static struct dmh_vio_sense vio_sense;
static struct dmh_vio_observation pending_vio;
static uint64_t vio_observation_sequence;
static bool vio_pending;
static bool uart_batch_enabled;
static uint32_t active_uart_baudrate = DMH_UART_LEGACY_BAUDRATE;

static int configure_uart(struct dmh_telemetry_schedule *schedule, uint32_t baudrate);

static void stage_vio(void)
{
	bool enabled;
	if (dutchmate_command_runtime_take_sense_configuration(&enabled)) {
		(void)dmh_vio_sense_configure(&vio_sense, enabled, time_us_64());
		if (!enabled) vio_pending = false;
	}
	struct dmh_uart_rx_snapshot snapshot;
	uint64_t sequence;
	unsigned int key = irq_lock();
	uint64_t now_us = time_us_64();
	dutchmate_uart_rx_snapshot_observation(&snapshot, &sequence);
	irq_unlock(key);
	dmh_vio_sense_poll(&vio_sense, now_us, sequence);
	if (dmh_vio_sense_take_observation(&vio_sense, &pending_vio)) {
		vio_observation_sequence = pending_vio.observation_sequence;
		vio_pending = true;
	}
}

static int publish_host_ready(void)
{
	int dcd_result = uart_line_ctrl_set(
		cdc,
		UART_LINE_CTRL_DCD,
		1U
	);
	int dsr_result = uart_line_ctrl_set(
		cdc,
		UART_LINE_CTRL_DSR,
		1U
	);

	return dcd_result != 0 ? dcd_result : dsr_result;
}

static int require_dtr(void)
{
	uint32_t dtr = 0;
	int result = uart_line_ctrl_get(cdc, UART_LINE_CTRL_DTR, &dtr);

	return result != 0 ? result : dtr != 0 ? 0 : -ENOTCONN;
}

static int write_cdc(const char *data, size_t length, uint64_t no_progress_timeout_us)
{
	enum dmh_cdc_tx_result tx_result;
	int result = require_dtr();

	if (result != 0) {
		return result;
	}

	tx_result = dutchmate_cdc_tx_start((const uint8_t *)data, length, no_progress_timeout_us);
	if (tx_result != DMH_CDC_TX_PENDING) {
		return tx_result == DMH_CDC_TX_INVALID_ARGUMENT ? -EINVAL : -EIO;
	}
	for (;;) {
		result = require_dtr();
		if (result != 0) {
			dutchmate_cdc_tx_cancel();
			return result;
		}
		tx_result = dutchmate_cdc_tx_poll();
		if (tx_result == DMH_CDC_TX_COMPLETED) {
			return 0;
		}
		if (tx_result != DMH_CDC_TX_PENDING) {
			return -EIO;
		}
		if (uart_batch_enabled) {
			dutchmate_cdc_tx_wait_completion();
		} else {
			k_sleep(CDC_TX_POLL_INTERVAL);
		}
	}
}

static void stage_status_if_due(struct dmh_telemetry_schedule *schedule)
{
	struct dmh_buffer_status_observation observation;
	uint64_t now_us = time_us_64();

	if (!dmh_telemetry_status_due(schedule, now_us)) {
		return;
	}
	unsigned int key = irq_lock();
	observation.timestamp_us = time_us_64();
	dutchmate_uart_rx_snapshot_observation(
		&observation.snapshot,
		&observation.observation_sequence
	);
	irq_unlock(key);
	dmh_telemetry_schedule_stage_status(schedule, &observation);
}

BUILD_ASSERT(DMH_UART_BATCH_DATA_BYTES == BATCHED_UART_CHUNK_BYTES);

/* The caller masks IRQs across peek and take. No observation is held for a
 * later transfer or fetched after the current IRQ-masked selection window.
 */
static int take_batch_extras(
	bool limited, uint64_t limit, const struct dmh_uart_rx_chunk *first,
	size_t capacity, struct dmh_uart_batch *batch
)
{
	if (!dmh_uart_batch_append(batch, 0U, first->length, capacity)) {
		return 0;
	}
	uint64_t last_timestamp = first->timestamp_us;

	while (batch->count < DMH_UART_BATCH_MAX_CHUNKS) {
		struct dmh_uart_rx_chunk next;

		if (!dutchmate_uart_rx_peek_chunk(limited, limit, &next) ||
		    next.channel != first->channel || next.timestamp_us < last_timestamp ||
		    next.timestamp_us - first->timestamp_us > DMH_UART_BATCH_SPAN_US) {
			break;
		}
		size_t offset = batch->payload_bytes;
		uint16_t delta = (uint16_t)(next.timestamp_us - first->timestamp_us);

		if (!dmh_uart_batch_append(batch, delta, next.length, capacity)) {
			break;
		}
		enum dmh_uart_rx_observation_kind kind;
		struct dmh_uart_rx_chunk taken;
		struct dmh_uart_rx_overflow overflow;
		int result = dutchmate_uart_rx_take_before(
			limited, limit, uart_staging + offset, next.length, &kind, &taken, &overflow
		);

		if (result != 0 || kind != DMH_UART_RX_OBSERVATION_CHUNK ||
		    taken.observation_sequence != next.observation_sequence ||
		    taken.length != next.length) {
			return result < 0 ? result : -EIO;
		}
		last_timestamp = next.timestamp_us;
	}
	return 0;
}

static int stage_one_evidence(
	struct dmh_telemetry_schedule *schedule,
	char *output, size_t capacity, size_t uart_capacity, size_t *length
)
{
	const struct dmh_buffer_status_observation *status;
	bool send_vio;
	struct dmh_uart_rx_chunk chunk;
	struct dmh_uart_rx_overflow overflow;
	enum dmh_uart_rx_observation_kind kind;
	struct dmh_uart_batch compact = {0};
	size_t frame_length;
	int result;

	for (;;) {
		/* Check between every frame, including a completion racing this poll. */
		stage_vio();
		unsigned int key = irq_lock();
		if (dutchmate_platform_vio_completion_ready()) {
			irq_unlock(key);
			continue;
		}
		status = dmh_telemetry_pending_status(schedule);
		send_vio = vio_pending && (status == NULL ||
			vio_observation_sequence < status->observation_sequence ||
			(vio_observation_sequence == status->observation_sequence &&
			 pending_vio.timestamp_us <= status->timestamp_us));
		bool limited = send_vio || status != NULL;
		uint64_t limit = send_vio ? vio_observation_sequence :
			status != NULL ? status->observation_sequence : 0U;

		result = dutchmate_uart_rx_take_before(
			limited, limit, uart_staging, uart_capacity, &kind, &chunk, &overflow
		);
		if (result == 0 && kind == DMH_UART_RX_OBSERVATION_CHUNK && uart_batch_enabled) {
			result = take_batch_extras(limited, limit, &chunk, capacity, &compact);
		}
		irq_unlock(key);
		break;
	}
	if (result != 0) {
		return result < 0 ? result : -EIO;
	}
	if (compact.count > 1U) {
		result = dmh_uart_batch_encode(
			&compact, chunk.channel, chunk.timestamp_us, uart_staging,
			output, capacity, &frame_length
		);
	} else if (kind == DMH_UART_RX_OBSERVATION_CHUNK) {
		result = dmh_uart_event_encode(
			chunk.channel,
			chunk.timestamp_us,
			uart_staging,
			chunk.length,
			output,
			capacity,
			&frame_length
		);
	} else if (kind == DMH_UART_RX_OBSERVATION_OVERFLOW) {
		result = dmh_buffer_overflow_encode(
			0U,
			overflow.first_drop_timestamp_us,
			overflow.dropped_bytes,
			output,
			capacity,
			&frame_length
		);
	} else if (send_vio) {
		result = dmh_dut_vio_encode(&pending_vio, output, capacity, &frame_length);
	} else if (status != NULL) {
		result = dmh_buffer_status_encode(
			status->timestamp_us,
			&status->snapshot,
			output,
			capacity,
			&frame_length
		);
	} else {
		return 0;
	}
	if (result != 0) {
		return result < 0 ? result : -EIO;
	}
	*length = frame_length;
	if (kind == DMH_UART_RX_OBSERVATION_NONE) {
		if (send_vio) vio_pending = false;
		else dmh_telemetry_schedule_status_sent(schedule);
	}
	return 1;
}

static int drain_evidence(struct dmh_telemetry_schedule *schedule)
{
	const bool batch = active_uart_baudrate >= BATCHED_OUTPUT_MIN_BAUDRATE;
	const size_t frame_capacity = batch ? BATCHED_FRAME_BYTES : sizeof(evidence_frame);
	const size_t uart_capacity = batch ? BATCHED_UART_CHUNK_BYTES : sizeof(uart_staging);
	size_t used = 0;

	/* Return to command arbitration after one bounded transfer. Reserve a
	 * full frame before consuming an observation, so nothing is staged
	 * across an acknowledgement that changes UART or VIO acquisition.
	 */
	while (sizeof(evidence_frame) - used >= frame_capacity) {
		size_t length;
		int result = stage_one_evidence(schedule, evidence_frame + used,
					       frame_capacity, uart_capacity, &length);
		if (result < 0) {
			return result;
		}
		if (result == 0) {
			break;
		}
		used += length;
	}
	if (used == 0) {
		return 0;
	}
	const uint64_t timeout_us = active_uart_baudrate == HIGH_RATE_BAUDRATE ?
		CDC_TX_HIGH_RATE_NO_PROGRESS_TIMEOUT_US : CDC_TX_NO_PROGRESS_TIMEOUT_US;
	int result = write_cdc(evidence_frame, used, timeout_us);
	return result == 0 ? 1 : result;
}

static int enable_uart_batch(void)
{
	static const char rejected[] = "UART batch requires 921600 baud and one opt-in per connection";
	bool valid = active_uart_baudrate == HIGH_RATE_BAUDRATE && !uart_batch_enabled;
	size_t response_length;
	int result;

	if (valid) {
		result = dmh_uart_batch_response_encode(
			time_us_64(), evidence_frame, sizeof(evidence_frame), &response_length
		);
	} else {
		result = dmh_error_response_encode(
			DMH_COMMAND_ERROR_INVALID_ARGUMENT, rejected, sizeof(rejected) - 1U,
			evidence_frame, sizeof(evidence_frame), &response_length
		);
	}
	if (result == 0) {
		result = write_cdc(evidence_frame, response_length, CDC_TX_NO_PROGRESS_TIMEOUT_US);
	}
	if (result != 0) {
		return result;
	}
	if (valid) {
		dutchmate_uart_rx_enable_batching();
		uart_batch_enabled = true;
	}
	dutchmate_command_runtime_uart_command_completed();
	return 1;
}

static int drain_one_output(struct dmh_telemetry_schedule *schedule)
{
	const char *response;
	size_t response_length;
	uint32_t baudrate;

	enum dmh_command_kind uart_command = dutchmate_command_runtime_take_uart_command(&baudrate);

	if (uart_command == DMH_COMMAND_CONFIGURE_UART) {
		return configure_uart(schedule, baudrate);
	}
	if (uart_command == DMH_COMMAND_ENABLE_UART_BATCH) {
		return enable_uart_batch();
	}

	if (dutchmate_command_runtime_take_response(
		&response, &response_length
	)) {
		int result = write_cdc(response, response_length, CDC_TX_NO_PROGRESS_TIMEOUT_US);

		if (result != 0) {
			return result;
		}
		dutchmate_command_runtime_response_sent();
		/* Apply an acknowledged disable before any subsequent telemetry frame. */
		stage_vio();
		return 1;
	}
	return drain_evidence(schedule);
}

static int configure_uart(struct dmh_telemetry_schedule *schedule, uint32_t baudrate)
{
	static const char fault[] = "DUT UART configuration failed";
	uint64_t cutover_us;
	size_t response_length;
	int result = require_dtr();

	if (result != 0) {
		return result;
	}
	int applied = dutchmate_uart_rx_configure(baudrate, &cutover_us);

	dmh_telemetry_schedule_stop(schedule);
	if (applied != 0) {
		(void)dutchmate_platform_io_force_safe();
		result = dmh_error_response_encode(
			DMH_COMMAND_ERROR_HARDWARE_FAULT, fault, sizeof(fault) - 1U,
			evidence_frame, sizeof(evidence_frame), &response_length
		);
	} else {
		active_uart_baudrate = baudrate;
		result = dmh_uart_config_response_encode(
			cutover_us, baudrate, evidence_frame, sizeof(evidence_frame), &response_length
		);
	}
	if (result == 0) {
		result = write_cdc(evidence_frame, response_length, CDC_TX_NO_PROGRESS_TIMEOUT_US);
	}
	if (result != 0) {
		return result;
	}
	if (applied != 0) {
		/* Keep commands blocked and the interface safe until DTR falls. */
		return 1;
	}
	dmh_telemetry_schedule_start(schedule, cutover_us);
	schedule->next_status_due_us = cutover_us;
	stage_status_if_due(schedule);
	dutchmate_command_runtime_uart_command_completed();
	return 1;
}

static int drain_one_output_adapter(void *context)
{
	return drain_one_output(context);
}

static int end_active_epoch(struct dmh_telemetry_schedule *schedule)
{
	int result;

	dmh_telemetry_schedule_stop(schedule);
	dmh_vio_sense_end_epoch(&vio_sense);
	vio_pending = false;
	uart_batch_enabled = false;
	dutchmate_cdc_tx_cancel();
	dutchmate_uart_rx_stop();
	result = dutchmate_command_runtime_end_epoch();
	if (dutchmate_platform_io_force_safe() != 0 && result == 0) {
		result = -EIO;
	}
#ifdef CONFIG_DUTCHMATE_STACK_PROBE
	dutchmate_stack_probe_epoch_ended();
#endif
	return result;
}

int dutchmate_usb_connection_run(void)
{
	struct dmh_vio_adc_port vio_adc = dutchmate_platform_vio_port();
	struct dmh_connection_epoch epoch;
	struct dmh_telemetry_schedule telemetry_schedule;
	struct dmh_output_drain_result drain_result;
	char hello_frame[DMH_HELLO_FRAME_CAPACITY];
	size_t hello_length;
	int result;
	dmh_vio_sense_init(&vio_sense, &vio_adc, CONFIG_DUTCHMATE_ADC_REFERENCE_MV,
			   IS_ENABLED(CONFIG_DUTCHMATE_ADC_REFERENCE_MEASURED));

	if (!device_is_ready(cdc)) {
		return -ENODEV;
	}
	result = dutchmate_cdc_tx_initialize(cdc);
	if (result != 0) {
		return result;
	}
	result = dutchmate_command_runtime_initialize(cdc);
	if (result != 0) {
		return result;
	}
	result = dmh_hello_encode(
		CONFIG_DUTCHMATE_FIRMWARE_VERSION,
		hello_frame,
		sizeof(hello_frame),
		&hello_length
	);
	if (result != 0) {
		return result;
	}

	dmh_connection_epoch_init(&epoch);
	dmh_telemetry_schedule_init(&telemetry_schedule);
	for (;;) {
		enum dmh_epoch_transition transition;
		uint32_t dtr = 0U;

		result = uart_line_ctrl_get(cdc, UART_LINE_CTRL_DTR, &dtr);
		transition = dmh_connection_epoch_update(
			&epoch,
			result == 0 && dtr != 0U,
			time_us_64()
		);
		if (transition == DMH_EPOCH_STARTED) {
			active_uart_baudrate = DMH_UART_LEGACY_BAUDRATE;
#if defined(CONFIG_DUTCHMATE_STACK_PROBE) || defined(CONFIG_DUTCHMATE_SENSE_PAD_REPORT)
			char firmware[65];

#ifdef CONFIG_DUTCHMATE_SENSE_PAD_REPORT
			if (dutchmate_platform_sense_probe_firmware(
				    firmware, sizeof(firmware)) != 0) {
				return -EINVAL;
			}
#else
			if (dutchmate_stack_probe_firmware(
				    firmware, sizeof(firmware)) != 0) {
				return -EINVAL;
			}
#endif
			result = dmh_hello_encode(
				firmware,
				hello_frame,
				sizeof(hello_frame),
				&hello_length
			);
			if (result != 0) {
				return result;
			}
#endif
			dutchmate_command_runtime_discard_input();
			result = publish_host_ready();
			if (result != 0) {
				(void)dutchmate_platform_io_force_safe();
				return result;
			}
			result = write_cdc(hello_frame, hello_length, CDC_TX_NO_PROGRESS_TIMEOUT_US);
			if (result == -ENOTCONN) {
				(void)dmh_connection_epoch_update(
					&epoch,
					false,
					time_us_64()
				);
				if (dutchmate_platform_io_force_safe() != 0) {
					return -EIO;
				}
				continue;
			}
			if (result != 0) {
				(void)dutchmate_platform_io_force_safe();
				return result;
			}
#ifdef CONFIG_DUTCHMATE_STACK_PROBE
			dutchmate_stack_probe_hello_sent();
#endif
			result = dutchmate_uart_rx_start();
			if (result != 0) {
				(void)dutchmate_platform_io_force_safe();
				return result;
			}
			result = dutchmate_command_runtime_start_epoch();
			if (result != 0) {
				dutchmate_uart_rx_stop();
				(void)dutchmate_platform_io_force_safe();
				return result;
			}
			dmh_telemetry_schedule_start(
				&telemetry_schedule,
				time_us_64()
			);
		} else if (transition == DMH_EPOCH_ENDED) {
			result = end_active_epoch(&telemetry_schedule);
			if (result != 0) {
				return result;
			}
		}
		if (epoch.active && (dutchmate_uart_rx_faulted() ||
				     dutchmate_command_runtime_faulted())) {
			(void)end_active_epoch(&telemetry_schedule);
			return -EIO;
		}
		if (epoch.active) {
			stage_vio();
			stage_status_if_due(&telemetry_schedule);
			result = dmh_output_drain_batch(
				drain_one_output_adapter,
				&telemetry_schedule,
				OUTPUT_DRAIN_BATCH_BUDGET,
				&drain_result
			);
			if (result == -ENOTCONN) {
				(void)dmh_connection_epoch_update(
					&epoch,
					false,
					time_us_64()
				);
				result = end_active_epoch(&telemetry_schedule);
				if (result != 0) {
					return result;
				}
				continue;
			}
			if (result != 0) {
				(void)end_active_epoch(&telemetry_schedule);
				return result;
			}
			if (!drain_result.idle) {
				continue;
			}
		}
		k_sleep(DTR_POLL_INTERVAL);
	}

	return 0;
}
