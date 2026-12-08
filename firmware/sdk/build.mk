# Minimal RISC-V bare-metal build. No C library, operating system, or runtime SDK.
RISCV_CC := $(RISCV_PATH)/bin/$(RISCV_NAME)-gcc
RISCV_OBJCOPY := $(RISCV_PATH)/bin/$(RISCV_NAME)-objcopy
RISCV_OBJDUMP := $(RISCV_PATH)/bin/$(RISCV_NAME)-objdump
RISCV_ISA ?= rv32i
ifneq ($(RISCV_ISA),rv32i)
ifneq ($(RISCV_ISA),rv32im)
$(error RISCV_ISA must be rv32i or rv32im, got '$(RISCV_ISA)')
endif
endif
CFLAGS += -march=$(RISCV_ISA) -mabi=ilp32 -mcmodel=medany
ifeq ($(DEBUG),yes)
CFLAGS += -g3 -O0
else
CFLAGS += -g -Os -fno-unroll-loops
endif
CFLAGS += -ffunction-sections -fdata-sections -MD -MP -fstrict-volatile-bitfields -ffreestanding
CFLAGS += -fno-builtin-memcpy -fno-builtin-memset -fno-builtin-memcmp -fno-builtin-memmove
LDFLAGS += -Wl,--defsym=_stack_size=$(STACK_SIZE) -Wl,--defsym=_ram_size=$(TCM_BYTES)
LDFLAGS += -Wl,--gc-sections -nostdlib -nostartfiles -lgcc -mcmodel=medany -ffreestanding
LDFLAGS += -Wl,-Bstatic,-T,$(LINKER) -Wl,-Map,$(OBJDIR)/$(PROJNAME).map,--print-memory-usage

ELF := $(OBJDIR)/$(PROJNAME).elf
BIN := $(OBJDIR)/$(PROJNAME).bin
HEX := $(OBJDIR)/$(PROJNAME).hex
MEM := $(addprefix $(OBJDIR)/$(PROJNAME),0.mem 1.mem 2.mem 3.mem)
.PHONY: all clean
.SECONDARY: $(OBJS)
all: $(ELF) $(BIN) $(HEX) $(MEM) $(OBJDIR)/$(PROJNAME).asm
	@echo "Firmware ready: $(ELF)"

$(OBJDIR):
	@mkdir -p $@
$(ELF): $(OBJS) $(LINKER) | $(OBJDIR)
	$(RISCV_CC) $(CFLAGS) -o $@ $(OBJS) $(LDFLAGS)
$(BIN): $(ELF)
	$(RISCV_OBJCOPY) -O binary $< $@
$(HEX): $(BIN)
	od -t x4 -v -An -w4 $< | sed 's/^ *//' > $@
# GNU make grouped targets ensure one writer when a parallel build requests all banks.
$(MEM) &: $(HEX)
	awk '{ print substr($$1,7,2) > "$(OBJDIR)/$(PROJNAME)0.mem"; print substr($$1,5,2) > "$(OBJDIR)/$(PROJNAME)1.mem"; print substr($$1,3,2) > "$(OBJDIR)/$(PROJNAME)2.mem"; print substr($$1,1,2) > "$(OBJDIR)/$(PROJNAME)3.mem"; }' $<
$(OBJDIR)/$(PROJNAME).asm: $(ELF)
	$(RISCV_OBJDUMP) -S -d $< > $@
clean:
	rm -rf "$(OBJDIR)"
