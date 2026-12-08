# Unified tight RSRS_CEP firmware entry.
PROJNAME := ascon
ASCON_NOISE ?= 0
DESIGN ?= tight
ASCON_VARIANT ?= rsrs_cep
SASEBO_WORD_IO ?= 1
RISCV_ISA ?= rv32im
TCM_BYTES ?= 16384
include $(dir $(abspath $(lastword $(MAKEFILE_LIST))))firmware.mk
