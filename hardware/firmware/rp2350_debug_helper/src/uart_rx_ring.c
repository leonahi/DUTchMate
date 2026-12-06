#include "uart_rx_ring.h"

#include <errno.h>
#include <limits.h>
#include <string.h>

_Static_assert(
	sizeof(struct dmh_uart_rx_descriptor) == 24U,
	"Unexpected UART RX descriptor size"
);

static uint64_t saturating_add_u64(uint64_t value, uint64_t increment)
{
	return increment > UINT64_MAX - value ? UINT64_MAX : value + increment;
}

static uint64_t next_observation_sequence(struct dmh_uart_rx_ring *ring)
{
	ring->next_observation_sequence++;
	return ring->next_observation_sequence;
}

static struct dmh_uart_rx_descriptor *oldest_descriptor(
	struct dmh_uart_rx_ring *ring
)
{
	return &ring->descriptors[ring->descriptor_head];
}

static void remove_empty_oldest_descriptor(struct dmh_uart_rx_ring *ring)
{
	ring->descriptor_head =
		(ring->descriptor_head + 1U) % DMH_UART_RX_DESCRIPTOR_CAPACITY;
	ring->descriptor_count--;
}

static void drop_oldest_bytes(struct dmh_uart_rx_ring *ring, size_t length)
{
	while (length > 0U) {
		struct dmh_uart_rx_descriptor *descriptor = oldest_descriptor(ring);
		size_t dropped = length < descriptor->length ? length : descriptor->length;

		ring->read_index =
			(ring->read_index + dropped) % DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES;
		ring->used_bytes -= dropped;
		descriptor->length -= (uint32_t)dropped;
		length -= dropped;
		if (descriptor->length == 0U) {
			remove_empty_oldest_descriptor(ring);
		}
	}
}

static void record_drop(
	struct dmh_uart_rx_ring *ring,
	size_t dropped,
	uint64_t timestamp_us
)
{
	if (dropped == 0U) {
		return;
	}

	ring->dropped_bytes_total = saturating_add_u64(
		ring->dropped_bytes_total,
		(uint64_t)dropped
	);
	if (!ring->episode_active) {
		ring->episode_active = true;
		ring->episode_first_drop_timestamp_us = timestamp_us;
		ring->episode_dropped_bytes = 0U;
		ring->episode_observation_sequence = next_observation_sequence(ring);
		ring->overflow_events = saturating_add_u64(ring->overflow_events, 1U);
	}
	ring->episode_dropped_bytes = saturating_add_u64(
		ring->episode_dropped_bytes,
		(uint64_t)dropped
	);
}

static void copy_into_ring(
	struct dmh_uart_rx_ring *ring,
	const uint8_t *data,
	size_t length
)
{
	size_t write_index =
		(ring->read_index + ring->used_bytes) %
		DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES;
	size_t first_length = DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES - write_index;

	if (first_length > length) {
		first_length = length;
	}
	memcpy(&ring->bytes[write_index], data, first_length);
	memcpy(ring->bytes, data + first_length, length - first_length);
}

static void append_descriptor(
	struct dmh_uart_rx_ring *ring,
	uint8_t channel,
	uint64_t timestamp_us,
	size_t length
)
{
	size_t index =
		(ring->descriptor_head + ring->descriptor_count) %
		DMH_UART_RX_DESCRIPTOR_CAPACITY;

	ring->descriptors[index].timestamp_us = timestamp_us;
	ring->descriptors[index].observation_sequence = next_observation_sequence(ring);
	ring->descriptors[index].length = (uint32_t)length;
	ring->descriptors[index].channel = channel;
	ring->descriptor_count++;
}

void dmh_uart_rx_ring_init(struct dmh_uart_rx_ring *ring)
{
	memset(ring, 0, sizeof(*ring));
}

int dmh_uart_rx_ring_push(
	struct dmh_uart_rx_ring *ring,
	uint8_t channel,
	uint64_t timestamp_us,
	const uint8_t *data,
	size_t length
)
{
	size_t retained_length;
	size_t input_drop;
	size_t retained_drop = 0U;

	if (ring == NULL || (data == NULL && length > 0U)) {
		return -EINVAL;
	}
	if (length == 0U) {
		return 0;
	}

	retained_length = length;
	if (retained_length > DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES) {
		retained_length = DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES;
	}
	input_drop = length - retained_length;

	if (ring->descriptor_count == DMH_UART_RX_DESCRIPTOR_CAPACITY) {
		retained_drop = oldest_descriptor(ring)->length;
		drop_oldest_bytes(ring, retained_drop);
	}
	if (ring->used_bytes > DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES - retained_length) {
		size_t byte_space_drop =
			ring->used_bytes -
			(DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES - retained_length);

		drop_oldest_bytes(ring, byte_space_drop);
		retained_drop += byte_space_drop;
	}

	record_drop(ring, input_drop, timestamp_us);
	record_drop(ring, retained_drop, timestamp_us);
	data += input_drop;
	copy_into_ring(ring, data, retained_length);
	append_descriptor(ring, channel, timestamp_us, retained_length);
	ring->used_bytes += retained_length;
	if (ring->used_bytes > ring->high_water_bytes) {
		ring->high_water_bytes = ring->used_bytes;
	}

	return 0;
}

bool dmh_uart_rx_ring_extend_callback(
	struct dmh_uart_rx_ring *ring, const uint8_t *data,
	size_t length, size_t max_descriptor_bytes
)
{
	if (ring->descriptor_count == 0U ||
	    length > DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES - ring->used_bytes) {
		return false;
	}
	size_t newest = (ring->descriptor_head + ring->descriptor_count - 1U) %
		DMH_UART_RX_DESCRIPTOR_CAPACITY;
	struct dmh_uart_rx_descriptor *descriptor = &ring->descriptors[newest];

	if (descriptor->observation_sequence != ring->next_observation_sequence ||
	    descriptor->length + length > max_descriptor_bytes) {
		return false;
	}
	copy_into_ring(ring, data, length);
	descriptor->length += (uint32_t)length;
	ring->used_bytes += length;
	if (ring->used_bytes > ring->high_water_bytes) {
		ring->high_water_bytes = ring->used_bytes;
	}
	return true;
}

int dmh_uart_rx_ring_take(
	struct dmh_uart_rx_ring *ring,
	uint8_t *output,
	size_t output_capacity,
	struct dmh_uart_rx_chunk *chunk
)
{
	struct dmh_uart_rx_descriptor *descriptor;
	size_t length;
	size_t first_length;

	if (ring == NULL || output == NULL || chunk == NULL) {
		return -EINVAL;
	}
	chunk->length = 0U;
	if (output_capacity == 0U || ring->descriptor_count == 0U) {
		return 0;
	}
	if (dmh_uart_rx_ring_next_observation(ring) ==
	    DMH_UART_RX_OBSERVATION_OVERFLOW) {
		return -EAGAIN;
	}

	descriptor = oldest_descriptor(ring);
	length = output_capacity < descriptor->length ?
		output_capacity : descriptor->length;
	first_length = DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES - ring->read_index;
	if (first_length > length) {
		first_length = length;
	}
	memcpy(output, &ring->bytes[ring->read_index], first_length);
	memcpy(output + first_length, ring->bytes, length - first_length);

	chunk->timestamp_us = descriptor->timestamp_us;
	chunk->observation_sequence = descriptor->observation_sequence;
	chunk->channel = descriptor->channel;
	chunk->length = length;
	drop_oldest_bytes(ring, length);
	return 0;
}

int dmh_uart_rx_ring_take_before(
	struct dmh_uart_rx_ring *ring,
	bool sequence_limit_active,
	uint64_t sequence_limit,
	uint8_t *output,
	size_t output_capacity,
	enum dmh_uart_rx_observation_kind *kind,
	struct dmh_uart_rx_chunk *chunk,
	struct dmh_uart_rx_overflow *overflow
)
{
	uint64_t sequence;

	if (ring == NULL || output == NULL || kind == NULL || chunk == NULL ||
	    overflow == NULL) {
		return -EINVAL;
	}
	*kind = DMH_UART_RX_OBSERVATION_NONE;
	if (!dmh_uart_rx_ring_peek_observation(ring, kind, &sequence)) {
		return 0;
	}
	if (sequence_limit_active && sequence >= sequence_limit) {
		*kind = DMH_UART_RX_OBSERVATION_NONE;
		return 0;
	}
	if (*kind == DMH_UART_RX_OBSERVATION_OVERFLOW) {
		(void)dmh_uart_rx_ring_claim_overflow(ring, overflow);
		return 0;
	}
	return dmh_uart_rx_ring_take(ring, output, output_capacity, chunk);
}

void dmh_uart_rx_ring_snapshot(
	const struct dmh_uart_rx_ring *ring,
	struct dmh_uart_rx_snapshot *snapshot
)
{
	snapshot->capacity_bytes = DUTCHMATE_UART_RING_BUFFER_SIZE_BYTES;
	snapshot->used_bytes = ring->used_bytes;
	snapshot->high_water_bytes = ring->high_water_bytes;
	snapshot->dropped_bytes_total = ring->dropped_bytes_total;
	snapshot->overflow_events = ring->overflow_events;
}

void dmh_uart_rx_ring_snapshot_observation(
	struct dmh_uart_rx_ring *ring,
	struct dmh_uart_rx_snapshot *snapshot,
	uint64_t *observation_sequence
)
{
	dmh_uart_rx_ring_snapshot(ring, snapshot);
	*observation_sequence = next_observation_sequence(ring);
}

bool dmh_uart_rx_ring_claim_overflow(
	struct dmh_uart_rx_ring *ring,
	struct dmh_uart_rx_overflow *overflow
)
{
	if (ring == NULL || overflow == NULL || !ring->episode_active) {
		return false;
	}

	overflow->first_drop_timestamp_us = ring->episode_first_drop_timestamp_us;
	overflow->dropped_bytes = ring->episode_dropped_bytes;
	overflow->observation_sequence = ring->episode_observation_sequence;
	ring->episode_active = false;
	ring->episode_dropped_bytes = 0U;
	return true;
}

enum dmh_uart_rx_observation_kind dmh_uart_rx_ring_next_observation(
	const struct dmh_uart_rx_ring *ring
)
{
	if (ring->descriptor_count == 0U) {
		return ring->episode_active ?
			DMH_UART_RX_OBSERVATION_OVERFLOW : DMH_UART_RX_OBSERVATION_NONE;
	}
	if (!ring->episode_active ||
	    ring->descriptors[ring->descriptor_head].observation_sequence <
		    ring->episode_observation_sequence) {
		return DMH_UART_RX_OBSERVATION_CHUNK;
	}
	return DMH_UART_RX_OBSERVATION_OVERFLOW;
}

bool dmh_uart_rx_ring_peek_observation(
	const struct dmh_uart_rx_ring *ring,
	enum dmh_uart_rx_observation_kind *kind,
	uint64_t *observation_sequence
)
{
	*kind = dmh_uart_rx_ring_next_observation(ring);
	if (*kind == DMH_UART_RX_OBSERVATION_NONE) {
		return false;
	}
	if (*kind == DMH_UART_RX_OBSERVATION_CHUNK) {
		*observation_sequence =
			ring->descriptors[ring->descriptor_head].observation_sequence;
	} else {
		*observation_sequence = ring->episode_observation_sequence;
	}
	return true;
}

void dmh_uart_rx_ring_discard_retained(struct dmh_uart_rx_ring *ring)
{
	ring->read_index = 0U;
	ring->used_bytes = 0U;
	ring->descriptor_head = 0U;
	ring->descriptor_count = 0U;
	ring->episode_active = false;
	ring->episode_dropped_bytes = 0U;
}

bool dmh_uart_rx_ring_peek_chunk(
	const struct dmh_uart_rx_ring *ring, bool limited, uint64_t limit,
	struct dmh_uart_rx_chunk *chunk
)
{
	if (dmh_uart_rx_ring_next_observation(ring) != DMH_UART_RX_OBSERVATION_CHUNK) {
		return false;
	}
	const struct dmh_uart_rx_descriptor *head = &ring->descriptors[ring->descriptor_head];

	if (limited && head->observation_sequence >= limit) {
		return false;
	}
	*chunk = (struct dmh_uart_rx_chunk){
		.timestamp_us = head->timestamp_us,
		.observation_sequence = head->observation_sequence,
		.length = head->length,
		.channel = head->channel,
	};
	return true;
}
