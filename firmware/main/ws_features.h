#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sdkconfig.h"

#if CONFIG_WS_HT_LTF || CONFIG_SOC_WIFI_HE_SUPPORT
#define WS_FEATURE_MAX_SUBCARRIERS 192
#else
/* The legacy LTF is 64 I/Q pairs on ESP32, S3 and C3. */
#define WS_FEATURE_MAX_SUBCARRIERS 64
#endif
#define WS_FEATURE_MASK_BYTES ((WS_FEATURE_MAX_SUBCARRIERS + 7) / 8)
#define WS_FEATURE_BREATH_ROWS 3
#define WS_FEATURE_TOP_K 16

/* WSF1 v3, little-endian. The header is followed by the valid-subcarrier
 * bitmap (low bit first), Q12 means, variances scaled by 2^(18-shift),
 * top-k compact column indices, and rows of [age_ms, Q12 amplitudes...].
 * Keep in sync with server/wifisense/protocol.py. */
typedef struct __attribute__((packed)) {
    char magic[4];
    uint8_t version;
    uint8_t flags;
    uint8_t rx_mac[6];
    uint8_t tx_mac[6];
    uint16_t duration_ms;
    uint16_t count;
    int16_t rssi_mean;     /* Q8 dBm */
    uint16_t rssi_std;     /* Q8 dB */
    uint8_t width;
    uint8_t top_k;
    uint8_t rows;
    uint8_t variance_shift;
    uint8_t channel;       /* v3: receiver's WiFi channel, as in the WSC1 header */
} ws_feature_hdr_t;

#define WS_FEATURE_PACKET_CAPACITY (sizeof(ws_feature_hdr_t) + WS_FEATURE_MASK_BYTES + \
    4 * WS_FEATURE_MAX_SUBCARRIERS + WS_FEATURE_TOP_K + \
    2 * WS_FEATURE_BREATH_ROWS * (1 + WS_FEATURE_TOP_K))

typedef struct {
    float mean[WS_FEATURE_MAX_SUBCARRIERS];
    float m2[WS_FEATURE_MAX_SUBCARRIERS];
    float variability[WS_FEATURE_MAX_SUBCARRIERS];
    uint16_t breathing[WS_FEATURE_BREATH_ROWS][WS_FEATURE_MAX_SUBCARRIERS];
    uint32_t breath_at[WS_FEATURE_BREATH_ROWS];
    uint32_t next_breath;
    uint32_t end;
    int32_t rssi_sum;
    uint32_t rssi_square_sum;
    uint16_t count;
    uint8_t width;
    uint8_t valid;
    uint8_t mask[WS_FEATURE_MASK_BYTES];
    uint8_t rows;
    uint8_t head;
    bool ranked;
    uint8_t flags;
    uint8_t channel;
} ws_feature_window_t;

void ws_features_add(ws_feature_window_t *w, const int8_t *iq, size_t len,
                     bool first_word_invalid, int8_t rssi, uint8_t flags, uint8_t channel,
                     uint32_t now, uint16_t duration_ms);
size_t ws_features_finish(ws_feature_window_t *w, uint16_t duration_ms,
                          const uint8_t *rx, const uint8_t *tx, uint8_t *packet);
