#include "protocol.h"

#define STORE(word, value) \
    __asm__ volatile(".insn r 0x2b, 1, %c[offset], x0, %[data], x0" \
                     : : [offset] "i"((word)/4u), [data] "r"(value) : "memory")
#define LOAD(word, value) \
    __asm__ volatile(".insn r 0x2b, 0, %c[offset], %[data], x0, x0" \
                     : [data] "=r"(value) : [offset] "i"((word)/4u) : "memory")

/* Modes 0..40 are the B3 experiment. Mode 41 preserves the older tight
 * firmware's immediately adjacent START and blocking ciphertext read. */
#define NOISE_MODE_COUNT 41u
#define DIRECT_BLOCK_MODE NOISE_MODE_COUNT
#define STUDY_MAGIC 0x4e4f4953u
#define STUDY_VERSION 1u
#define COMMAND_AEAD 0xa5010000u
#define COMMAND_INFO 0xa5020000u
#define COMMAND_SET_SEED 0xa5030000u
#define COMMAND_SET_MODE 0xa5040000u
#define REPLY_SET_MODE 0x5a040000u
#define REPLY_ERROR 0x5aff0000u

static uint32_t current_mode = DIRECT_BLOCK_MODE;

static volatile uint32_t scratch[16];
static uint32_t noise_seed = 1;

/* All noise inputs are prepared before START, from an independent CPU seed. */
__attribute__((used)) static volatile uint32_t noise_values[12];

static uint32_t noise_next(uint32_t *state) {
    uint32_t value = *state;
    value ^= value << 13;
    value ^= value >> 17;
    value ^= value << 5;
    *state = value;
    return value;
}

static void prepare_noise(uint32_t mode) {
    uint32_t state = noise_seed ^ 0x6d2b79f5u;
    if (state == 0u) state = 1u;
    uint32_t decisions = noise_next(&state), branch_word = 0;
    uint32_t branch_pattern = mode >= 1u && mode <= 10u ? (mode - 1u) % 5u : 0u;
    for (uint32_t site = 0; site < 4u; site++) {
        uint32_t pair = (decisions >> (2u * site)) & 3u;
        uint32_t taken;
        if (branch_pattern == 0u) taken = 0;
        else if (branch_pattern == 1u) taken = 1;
        else if (branch_pattern == 2u) taken = pair == 0u;
        else if (branch_pattern == 3u) taken = (pair & 1u) == 0u;
        else taken = pair != 0u;
        branch_word |= (!taken) << site;
    }
    for (uint32_t i = 0; i < 12u; i++) noise_values[i] = noise_next(&state);
    if (mode >= 1u && mode <= 10u) noise_values[2] = branch_word;
    for (uint32_t i = 0; i < 16u; i++) scratch[i] = noise_next(&state);
    if (mode >= 27u && mode <= 32u) {
        uint32_t addressing = (mode - 27u) % 3u;
        for (uint32_t i = 0; i < 8u; i++) {
            uint32_t word = addressing == 0u ? 0u :
                            (addressing == 1u ? i : noise_next(&state) & 15u);
            noise_values[4u + i] = (uint32_t)&scratch[word];
        }
    }
}

#include "noise_cases.inc"

static inline uint32_t start_direct_block(void) {
    uint32_t first_ct;
    /* Keep START and the blocking read adjacent, with no settling NOPs. */
    __asm__ volatile(
        ".insn r 0x2b, 1, 0, x0, %[one], x0\n\t"
        ".insn r 0x2b, 0, 5, %[ct], x0, x0\n\t"
        : [ct] "=r"(first_ct)
        : [one] "r"(AEAD_CTRL_VALUE(16u, 16u))
        : "memory");
    return first_ct;
}

#define WORD_STATUS 0x000u
#define WORD_DATA 0x004u
#define WORD_DIRECTION 0x008u
#define RX_VALID (1u << 2)
#define TX_READY (1u << 3)
#define FIFO_EMPTY (1u << 12)

static void wait_status(uint32_t flag) {
    while ((MMIO(HOST_BASE, WORD_STATUS) & flag) == 0u) {}
}
static uint32_t receive_word(void) {
    wait_status(RX_VALID);
    return MMIO(HOST_BASE, WORD_DATA);
}
static void send_word(uint32_t word) {
    wait_status(TX_READY);
    MMIO(HOST_BASE, WORD_DATA) = word;
}
#define INPUT_BANK(offset) do { \
    STORE(offset, receive_word()); STORE((offset)+4, receive_word()); \
    STORE((offset)+8, receive_word()); STORE((offset)+12, receive_word()); \
} while (0)
#define OUTPUT_WORD(offset) do {uint32_t word; LOAD(offset, word); send_word(word);} while (0)

void irqCallback(void) {}

int main(void) {
    prepare_noise(current_mode);
    for (;;) {
        wait_status(FIFO_EMPTY);
        MMIO(HOST_BASE, WORD_DIRECTION) = 1;
        uint32_t command = receive_word();
        if (command == COMMAND_INFO) {
            MMIO(HOST_BASE, WORD_DIRECTION) = 0;
            send_word(0x5a020000u);
            send_word(STUDY_MAGIC); send_word(STUDY_VERSION);
            send_word(current_mode); send_word(noise_seed);
            continue;
        }
        if (command == COMMAND_SET_SEED) {
            noise_seed = receive_word();
            prepare_noise(current_mode);
            MMIO(HOST_BASE, WORD_DIRECTION) = 0;
            send_word(0x5a030000u); send_word(noise_seed);
            continue;
        }
        if (command == COMMAND_SET_MODE) {
            uint32_t requested_mode = receive_word();
            MMIO(HOST_BASE, WORD_DIRECTION) = 0;
            if (requested_mode > DIRECT_BLOCK_MODE) {
                send_word(REPLY_ERROR);
                continue;
            }
            current_mode = requested_mode;
            prepare_noise(current_mode);
            send_word(REPLY_SET_MODE); send_word(current_mode);
            continue;
        }
        if (command != COMMAND_AEAD) {
            MMIO(HOST_BASE, WORD_DIRECTION) = 0;
            send_word(REPLY_ERROR);
            continue;
        }
        INPUT_BANK(AEAD_KEY);
        INPUT_BANK(AEAD_DATA); /* nonce */
        INPUT_BANK(AEAD_DATA); /* 16-byte AD */
        INPUT_BANK(AEAD_DATA); /* 16-byte plaintext */
        MMIO(HOST_BASE, WORD_DIRECTION) = 0;
        uint32_t first = current_mode == DIRECT_BLOCK_MODE ?
                         start_direct_block() : start_ascon(current_mode);
        uint32_t status;
        LOAD(AEAD_CTRL, status);
        if ((status & (AEAD_DONE_FLAG | AEAD_BUSY_FLAG)) != AEAD_DONE_FLAG) {
            send_word(REPLY_ERROR);
            continue;
        }
        send_word(0x5a000000u); send_word(first);
        OUTPUT_WORD(AEAD_DATA+4); OUTPUT_WORD(AEAD_DATA+8);
        OUTPUT_WORD(AEAD_DATA+12); OUTPUT_WORD(AEAD_DATA);
        OUTPUT_WORD(AEAD_DATA+4); OUTPUT_WORD(AEAD_DATA+8); OUTPUT_WORD(AEAD_DATA+12);
    }
}
