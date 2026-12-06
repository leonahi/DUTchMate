#include "uart_event.h"

#include <errno.h>
#include <string.h>

static const char frame_prefix[] = "{\"type\":\"uart\",\"channel\":";
static const char timestamp_prefix[] = ",\"timestamp_us\":";
static const char data_prefix[] = ",\"data_b64\":\"";
static const char frame_suffix[] = "\"}\n";
static const char base64_alphabet[] =
	"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static size_t decimal_length(uint64_t value)
{
	size_t length = 1U;

	while (value >= 10U) {
		value /= 10U;
		length++;
	}
	return length;
}

static char *write_decimal(char *output, uint64_t value, size_t length)
{
	size_t index = length;

	do {
		index--;
		output[index] = (char)('0' + value % 10U);
		value /= 10U;
	} while (index > 0U);
	return output + length;
}

static char *write_base64(char *output, const uint8_t *data, size_t length)
{
	size_t index = 0U;

	while (length - index >= 3U) {
		uint32_t value = ((uint32_t)data[index] << 16U) |
				 ((uint32_t)data[index + 1U] << 8U) |
				 data[index + 2U];

		*output++ = base64_alphabet[(value >> 18U) & 0x3FU];
		*output++ = base64_alphabet[(value >> 12U) & 0x3FU];
		*output++ = base64_alphabet[(value >> 6U) & 0x3FU];
		*output++ = base64_alphabet[value & 0x3FU];
		index += 3U;
	}

	if (length - index == 1U) {
		uint32_t value = (uint32_t)data[index] << 16U;

		*output++ = base64_alphabet[(value >> 18U) & 0x3FU];
		*output++ = base64_alphabet[(value >> 12U) & 0x3FU];
		*output++ = '=';
		*output++ = '=';
	} else if (length - index == 2U) {
		uint32_t value = ((uint32_t)data[index] << 16U) |
				 ((uint32_t)data[index + 1U] << 8U);

		*output++ = base64_alphabet[(value >> 18U) & 0x3FU];
		*output++ = base64_alphabet[(value >> 12U) & 0x3FU];
		*output++ = base64_alphabet[(value >> 6U) & 0x3FU];
		*output++ = '=';
	}

	return output;
}

int dmh_uart_event_encode(
	uint8_t channel,
	uint64_t timestamp_us,
	const uint8_t *data,
	size_t data_length,
	char *output,
	size_t output_capacity,
	size_t *output_length
)
{
	size_t channel_length;
	size_t timestamp_length;
	size_t base64_length;
	size_t frame_length;
	char *cursor;

	if (data == NULL || output == NULL || output_length == NULL ||
	    data_length == 0U || data_length > DMH_UART_EVENT_MAX_DATA_BYTES) {
		return -EINVAL;
	}

	channel_length = decimal_length(channel);
	timestamp_length = decimal_length(timestamp_us);
	base64_length = 4U * ((data_length + 2U) / 3U);
	frame_length = sizeof(frame_prefix) - 1U + channel_length +
		       sizeof(timestamp_prefix) - 1U + timestamp_length +
		       sizeof(data_prefix) - 1U + base64_length +
		       sizeof(frame_suffix) - 1U;
	if (frame_length > output_capacity) {
		return -ENOSPC;
	}

	cursor = output;
	memcpy(cursor, frame_prefix, sizeof(frame_prefix) - 1U);
	cursor += sizeof(frame_prefix) - 1U;
	cursor = write_decimal(cursor, channel, channel_length);
	memcpy(cursor, timestamp_prefix, sizeof(timestamp_prefix) - 1U);
	cursor += sizeof(timestamp_prefix) - 1U;
	cursor = write_decimal(cursor, timestamp_us, timestamp_length);
	memcpy(cursor, data_prefix, sizeof(data_prefix) - 1U);
	cursor += sizeof(data_prefix) - 1U;
	cursor = write_base64(cursor, data, data_length);
	memcpy(cursor, frame_suffix, sizeof(frame_suffix) - 1U);
	*output_length = frame_length;
	return 0;
}

static const char batch_prefix[] = "{\"type\":\"uart_batch\",\"channel\":";
static const char chunks_prefix[] = ",\"chunks\":[";
static const char closing_bracket[] = "]";

#define BATCH_FIXED_BYTES (sizeof(batch_prefix) + sizeof(timestamp_prefix) + \
	sizeof(chunks_prefix) + sizeof(closing_bracket) + sizeof(data_prefix) + \
	sizeof(frame_suffix) - 6U)

static size_t small_decimal_length(uint16_t value)
{
	return 1U + (value >= 10U) + (value >= 100U);
}

static char *write_small_decimal(char *output, uint16_t value)
{
	size_t length = small_decimal_length(value);

	for (size_t position = length; position > 0U; position--) {
		output[position - 1U] = (char)('0' + value % 10U);
		value /= 10U;
	}
	return output + length;
}

bool dmh_uart_batch_append(struct dmh_uart_batch *batch, uint16_t offset_us,
			   size_t length, size_t capacity)
{
	if (batch->count == DMH_UART_BATCH_MAX_CHUNKS || offset_us > DMH_UART_BATCH_SPAN_US ||
	    length == 0U || length > DMH_UART_BATCH_DATA_BYTES - batch->payload_bytes) {
		return false;
	}
	size_t entries_bytes = batch->entries_bytes + 3U + (batch->count != 0U) +
		small_decimal_length(offset_us) + small_decimal_length((uint16_t)length);
	size_t payload_bytes = batch->payload_bytes + length;
	/* Use the largest channel and timestamp header while UART IRQs are masked. */
	size_t bounded_bytes = BATCH_FIXED_BYTES + 3U + 20U + entries_bytes +
		4U * ((payload_bytes + 2U) / 3U);

	if (bounded_bytes > capacity) {
		return false;
	}
	batch->entries[batch->count++] = (struct dmh_uart_batch_entry){
		.offset_us = offset_us, .length = (uint16_t)length,
	};
	batch->entries_bytes = entries_bytes;
	batch->payload_bytes = payload_bytes;
	return true;
}

int dmh_uart_batch_encode(
	const struct dmh_uart_batch *batch, uint8_t channel, uint64_t timestamp_us,
	const uint8_t *data, char *output, size_t capacity, size_t *written
)
{
	size_t channel_length = decimal_length(channel);
	size_t timestamp_length = decimal_length(timestamp_us);
	size_t length = BATCH_FIXED_BYTES + channel_length + timestamp_length +
		batch->entries_bytes + 4U * ((batch->payload_bytes + 2U) / 3U);
	char *cursor = output;

	if (batch->count < 2U || length > capacity) {
		return -EINVAL;
	}
	memcpy(cursor, batch_prefix, sizeof(batch_prefix) - 1U);
	cursor += sizeof(batch_prefix) - 1U;
	cursor = write_decimal(cursor, channel, channel_length);
	memcpy(cursor, timestamp_prefix, sizeof(timestamp_prefix) - 1U);
	cursor += sizeof(timestamp_prefix) - 1U;
	cursor = write_decimal(cursor, timestamp_us, timestamp_length);
	memcpy(cursor, chunks_prefix, sizeof(chunks_prefix) - 1U);
	cursor += sizeof(chunks_prefix) - 1U;
	for (size_t i = 0U; i < batch->count; i++) {
		const struct dmh_uart_batch_entry *entry = &batch->entries[i];

		if (i != 0U) {
			*cursor++ = ',';
		}
		*cursor++ = '[';
		cursor = write_small_decimal(cursor, entry->offset_us);
		*cursor++ = ',';
		cursor = write_small_decimal(cursor, entry->length);
		*cursor++ = ']';
	}
	*cursor++ = closing_bracket[0];
	memcpy(cursor, data_prefix, sizeof(data_prefix) - 1U);
	cursor += sizeof(data_prefix) - 1U;
	cursor = write_base64(cursor, data, batch->payload_bytes);
	memcpy(cursor, frame_suffix, sizeof(frame_suffix) - 1U);
	*written = length;
	return 0;
}
