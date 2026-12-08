#ifndef SASEBO_ASCON_PROTOCOL_H
#define SASEBO_ASCON_PROTOCOL_H

#include <stdint.h>

#define HOST_BASE UINT32_C(0xf0010000)
#define HOST_STATUS UINT32_C(0x000)
#define HOST_CONTROL UINT32_C(0x004)
#define HOST_INFO UINT32_C(0x008)
#define HOST_KEY UINT32_C(0x100)
#define HOST_NONCE UINT32_C(0x110)
#define HOST_AD UINT32_C(0x120)
#define HOST_PLAINTEXT UINT32_C(0x140)
#define HOST_SEED UINT32_C(0x160)
#define HOST_CIPHERTEXT UINT32_C(0x180)
#define HOST_TAG UINT32_C(0x190)
#define HOST_JOB_PENDING UINT32_C(1)
#define HOST_COMPLETE UINT32_C(1)
#define HOST_INFO_READY UINT32_C(0x8000)
#define HOST_INFO_VERSION UINT32_C(0x0100)
#define HOST_INFO_CFU UINT32_C(0x0002)
#define HOST_INFO_MMIO_STUDY UINT32_C(0x0004)
#define HOST_INFO_TIGHT UINT32_C(0x0010)
#define HOST_INFO_SOFTWARE UINT32_C(0x0020)

#define ASCON_BASE UINT32_C(0xf1000000)
#define AEAD_CTRL UINT32_C(0x000)
#define AEAD_KEY UINT32_C(0x004)
#define AEAD_DATA UINT32_C(0x014)
#define AEAD_START_FLAG UINT32_C(1)
#define AEAD_BUSY_FLAG UINT32_C(2)
#define AEAD_DONE_FLAG UINT32_C(4)
#define AEAD_AD_LEN_SHIFT 4
#define AEAD_PT_LEN_SHIFT 18
#define AEAD_LENGTH_MASK UINT32_C(0x3fff)
#define AEAD_CTRL_VALUE(ad_len, pt_len) \
    (AEAD_START_FLAG | (((uint32_t)(ad_len) & AEAD_LENGTH_MASK) << AEAD_AD_LEN_SHIFT) | \
     (((uint32_t)(pt_len) & AEAD_LENGTH_MASK) << AEAD_PT_LEN_SHIFT))
#define AEAD_ROUND_COUNT 48

/* Each 128-bit bank consists of four 32-bit words, most significant first.
 * The bridge packs two consecutive big-endian host halfwords into one word. */
#define MMIO(base, offset) \
    (*(volatile uint32_t *)(uintptr_t)((base) + (offset)))

#endif
