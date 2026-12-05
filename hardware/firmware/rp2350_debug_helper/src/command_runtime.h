#ifndef DUTCHMATE_COMMAND_RUNTIME_H
#define DUTCHMATE_COMMAND_RUNTIME_H

#include "command_decode.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct device;

int dutchmate_command_runtime_initialize(const struct device *cdc_device);
bool dutchmate_command_runtime_on_cdc_rx_ready(
	const struct device *cdc_device
);
void dutchmate_command_runtime_discard_input(void);
int dutchmate_command_runtime_start_epoch(void);
int dutchmate_command_runtime_end_epoch(void);
bool dutchmate_command_runtime_faulted(void);
bool dutchmate_command_runtime_take_response(
	const char **response,
	size_t *response_length
);
void dutchmate_command_runtime_response_sent(void);
enum dmh_command_kind dutchmate_command_runtime_take_uart_command(uint32_t *baudrate);
void dutchmate_command_runtime_uart_command_completed(void);
bool dutchmate_command_runtime_take_sense_configuration(bool *enabled);

#endif
