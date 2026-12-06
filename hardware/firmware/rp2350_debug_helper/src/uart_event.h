#ifndef DUTCHMATE_UART_EVENT_H
#define DUTCHMATE_UART_EVENT_H

#include <stddef.h>
#include <stdint.h>

#define DMH_UART_EVENT_MAX_DATA_BYTES 1024U
#define DMH_UART_EVENT_FRAME_CAPACITY 1536U

int dmh_uart_event_encode(
	uint8_t channel,
	uint64_t timestamp_us,
	const uint8_t *data,
	size_t data_length,
	char *output,
	size_t output_capacity,
	size_t *output_length
);

#include <stdbool.h>

#define DMH_UART_BATCH_SPAN_US 500U
#define DMH_UART_BATCH_DATA_BYTES 128U
#define DMH_UART_BATCH_MAX_CHUNKS 16U

struct dmh_uart_batch_entry {
	uint16_t offset_us;
	uint16_t length;
};

struct dmh_uart_batch {
	struct dmh_uart_batch_entry entries[DMH_UART_BATCH_MAX_CHUNKS];
	size_t count;
	size_t payload_bytes;
	size_t entries_bytes;
};

bool dmh_uart_batch_append(struct dmh_uart_batch *batch, uint16_t offset_us,
			   size_t length, size_t capacity);
int dmh_uart_batch_encode(
	const struct dmh_uart_batch *batch, uint8_t channel, uint64_t timestamp_us,
	const uint8_t *data, char *output, size_t capacity, size_t *written
);

#endif
