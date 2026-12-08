# Build rules for the tight RSRS_CEP firmware.
.DEFAULT_GOAL := all
FIRMWARE_ASCON_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PROJECT_ROOT := $(abspath $(FIRMWARE_ASCON_DIR)/../..)
SDK := $(PROJECT_ROOT)/firmware/sdk
DESIGN ?= tight
ifneq ($(DESIGN),tight)
$(error DESIGN must be tight, got '$(DESIGN)')
endif
ASCON_CFU := 0
ifneq ($(ASCON_CFU),0)
$(error ASCON_CFU must be 0 for tight firmware)
endif
BUILD_ROOT := $(if $(SASEBO_BUILD_ROOT),$(SASEBO_BUILD_ROOT),$(PROJECT_ROOT)/build/sasebo_giii)
OBJDIR ?= $(BUILD_ROOT)/tight/$(PROJNAME)/firmware
ASCON_VARIANT ?= rsrs_cep
ifneq ($(ASCON_VARIANT),rsrs_cep)
$(error ASCON_VARIANT must be rsrs_cep, got '$(ASCON_VARIANT)')
endif
TCM_BYTES ?= 16384
ifneq ($(TCM_BYTES),16384)
$(error unified tight RSRS_CEP firmware requires TCM_BYTES=16384 to match the generated RTL)
endif
STACK_SIZE ?= 1024
DEBUG ?= no
RISCV_PATH ?= $(PROJECT_ROOT)/tools/toolchain
RISCV_NAME ?= riscv64-unknown-elf
ASCON_MMIO_STUDY ?= 0
SASEBO_WORD_IO ?= 0
ifneq ($(SASEBO_WORD_IO),0)
ifneq ($(SASEBO_WORD_IO),1)
$(error SASEBO_WORD_IO must be 0 or 1)
endif
CFLAGS += -DSASEBO_WORD_IO=1
endif
RISCV_ISA ?= rv32im
ifneq ($(ASCON_NOISE)$(ASCON_MMIO_STUDY),00)
$(error ASCON_NOISE and ASCON_MMIO_STUDY are unsupported in tight firmware)
endif
ifneq ($(SASEBO_WORD_IO),1)
LDFLAGS += -Wl,--defsym=_ram_reserve=256
endif
CFLAGS += -std=c11 -Wall -Wextra -DASCON_NOISE=$(ASCON_NOISE) -DASCON_MMIO_STUDY=$(ASCON_MMIO_STUDY)
INC := -I$(FIRMWARE_ASCON_DIR)
OBJS := $(OBJDIR)/init.o $(OBJDIR)/main.o
LINKER := $(SDK)/vex.ld
include $(SDK)/build.mk

# Keep an explicit configuration prerequisite: callers may deliberately reuse
# OBJDIR, and make cannot otherwise detect changed compiler command lines.
CONFIG_STAMP := $(OBJDIR)/.build-config
.PHONY: FORCE_FIRMWARE_CONFIG
FORCE_FIRMWARE_CONFIG:
$(CONFIG_STAMP): FORCE_FIRMWARE_CONFIG | $(OBJDIR)
	@{ printf '%s\n' 'DESIGN=$(DESIGN)' 'ASCON_VARIANT=$(ASCON_VARIANT)' 'CC=$(RISCV_CC)' 'CFLAGS=$(CFLAGS)' 'LDFLAGS=$(LDFLAGS)'; } > "$@.tmp"
	@cmp -s "$@.tmp" "$@" && rm "$@.tmp" || mv "$@.tmp" "$@"

$(ELF): $(CONFIG_STAMP)
$(OBJDIR)/main.o: $(FIRMWARE_ASCON_DIR)/main.c $(FIRMWARE_ASCON_DIR)/noise_cases.inc $(FIRMWARE_ASCON_DIR)/protocol.h $(CONFIG_STAMP) | $(OBJDIR)
	$(RISCV_CC) -c $(CFLAGS) $(INC) -o $@ $<

$(OBJDIR)/init.o: $(SDK)/vex.S $(CONFIG_STAMP) | $(OBJDIR)
	$(RISCV_CC) -c $(CFLAGS) -D__ASSEMBLY__=1 -o $@ $<

-include $(OBJS:.o=.d)
