/* pcf85063_decode: portable conversion between PCF85063A calendar registers and UTC. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "clock/pcf85063/pcf85063_regs.h"

bool pcf85063_regs_to_utc(const uint8_t regs[PCF85063_REG_COUNT], int64_t* out);
bool pcf85063_utc_to_regs(int64_t utc_s, uint8_t regs[PCF85063_REG_COUNT]);
