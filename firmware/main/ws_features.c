#include "sdkconfig.h"

#if !CONFIG_WS_SEND_RAW
#include "ws_features.h"

#include <math.h>
#include <string.h>

#define BREATH_PERIOD_US (1000000U / CONFIG_WS_FEATURE_BREATH_RATE_HZ)
#define PROFILE_SCALE 4096.0f
#define VARIANCE_SCALE (1U << 18)

_Static_assert(sizeof(ws_feature_hdr_t) == 31, "Unexpected WSF1 header layout");

static uint16_t quantize(float value)
{
    return (uint16_t)fminf(value + 0.5f, 65535.0f);
}

static void put_u16(uint8_t **p, uint16_t value)
{
    *(*p)++ = (uint8_t)value;
    *(*p)++ = (uint8_t)(value >> 8);
}

void ws_features_add(ws_feature_window_t *w, const int8_t *iq, size_t len,
                     bool first_word_invalid, int8_t rssi, uint8_t flags, uint8_t channel,
                     uint32_t now, uint16_t duration_ms)
{
    size_t width = len / 2;
    if (width < 4 || width > WS_FEATURE_MAX_SUBCARRIERS || (w->width && width != w->width)) {
        return;
    }
    if (first_word_invalid && (w->mask[0] & 3)) {
        return;  /* Do not mix invalid hardware words into a previously valid tone. */
    }

    float amplitude[WS_FEATURE_MAX_SUBCARRIERS];
    float sum = 0.0f;
    uint8_t valid = 0;
    for (size_t i = first_word_invalid ? 2 : 0; i < width; i++) {
        bool selected = w->mask[i / 8] & (1U << (i % 8));
        if (w->width && !selected) {
            continue;
        }
        int real = iq[2 * i + 1];
        int imag = iq[2 * i];
        int power = real * real + imag * imag;
        if (!w->width) {
            if (power <= 1) {
                continue;
            }
            w->mask[i / 8] |= 1U << (i % 8);
        }
        float a = sqrtf((float)power);
        amplitude[valid++] = a;
        sum += a;
    }
    if (valid < 4) {
        memset(w->mask, 0, sizeof(w->mask));
        return;
    }
    if (sum == 0.0f) {
        return;
    }
    w->width = (uint8_t)width;
    w->valid = valid;

    if (!w->count) {
        uint32_t duration_us = 1000U * duration_ms;
        /* Preserve the window phase while frames arrive regularly. */
        if ((uint32_t)(now - w->end) >= duration_us || !w->ranked) {
            w->end = now;
        }
        w->end += duration_us;
        if (!w->ranked || (int32_t)(now - w->next_breath) >= 2 * (int32_t)BREATH_PERIOD_US) {
            w->next_breath = now;
        }
    }
    bool breath = (int32_t)(now - w->next_breath) >= 0;
    if (breath) {
        do {
            w->next_breath += BREATH_PERIOD_US;
        } while ((int32_t)(now - w->next_breath) >= 0);
    }
    float normalize = valid / sum;
    float inv_count = 1.0f / ++w->count;
    for (unsigned i = 0; i < valid; i++) {
        float value = amplitude[i] * normalize;
        float delta = value - w->mean[i];
        w->mean[i] += delta * inv_count;
        w->m2[i] += delta * (value - w->mean[i]);
        if (breath) {
            w->breathing[w->head][i] = quantize(value * PROFILE_SCALE);
        }
    }
    if (breath) {
        w->breath_at[w->head] = now;
        w->head = (w->head + 1) % WS_FEATURE_BREATH_ROWS;
        if (w->rows < WS_FEATURE_BREATH_ROWS) {
            w->rows++;
        }
    }
    w->rssi_sum += rssi;
    w->rssi_square_sum += rssi * rssi;
    w->flags |= flags;
    w->channel = channel;
}

size_t ws_features_finish(ws_feature_window_t *w, uint16_t duration_ms,
                          const uint8_t *rx, const uint8_t *tx, uint8_t *packet)
{
    float inv_count = 1.0f / w->count;
    float rssi_mean = w->rssi_sum * inv_count;
    float rssi_var = w->rssi_square_sum * inv_count - rssi_mean * rssi_mean;
    uint8_t k = w->rows ? (w->valid < WS_FEATURE_TOP_K ? w->valid : WS_FEATURE_TOP_K) : 0;
    ws_feature_hdr_t header = {
        .magic = {'W', 'S', 'F', '1'}, .version = 3, .flags = w->flags, .channel = w->channel,
        .duration_ms = duration_ms, .count = w->count,
        .rssi_mean = (int16_t)roundf(rssi_mean * 256.0f),
        .rssi_std = quantize(sqrtf(fmaxf(rssi_var, 0.0f)) * 256.0f),
        .width = w->width, .top_k = k, .rows = w->rows,
    };
    memcpy(header.rx_mac, rx, 6);
    memcpy(header.tx_mac, tx, 6);
    float max_variance = 0.0f;
    for (unsigned i = 0; i < w->valid; i++) {
        w->m2[i] = fmaxf(w->m2[i] * inv_count, 0.0f);
        max_variance = fmaxf(max_variance, w->m2[i]);
        /* Rank by a moving average so tones persist across packet boundaries. */
        if (w->ranked) {
            w->variability[i] += 0.05f * (w->m2[i] - w->variability[i]);
        } else {
            w->variability[i] = w->m2[i];
        }
    }
    float variance_scale = VARIANCE_SCALE;
    while (max_variance * variance_scale > 65535.0f && header.variance_shift < 10) {
        header.variance_shift++;
        variance_scale *= 0.5f;
    }

    memcpy(packet, &header, sizeof(header));
    uint8_t *p = packet + sizeof(header);
    size_t mask_len = (w->width + 7) / 8;
    memcpy(p, w->mask, mask_len);
    p += mask_len;
    for (unsigned i = 0; i < w->valid; i++) {
        put_u16(&p, quantize(w->mean[i] * PROFILE_SCALE));
    }
    for (unsigned i = 0; i < w->valid; i++) {
        put_u16(&p, quantize(w->m2[i] * variance_scale));
    }

    uint8_t *channels = p;
    bool selected[WS_FEATURE_MAX_SUBCARRIERS] = {0};
    for (unsigned j = 0; j < k; j++) {
        float best = -1.0f;
        unsigned index = 0;
        for (unsigned i = 0; i < w->valid; i++) {
            if (!selected[i] && w->variability[i] > best) {
                index = i;
                best = w->variability[i];
            }
        }
        selected[index] = true;
        *p++ = (uint8_t)index;
    }
    for (unsigned j = 0; j < w->rows; j++) {
        unsigned row = (w->head + WS_FEATURE_BREATH_ROWS - w->rows + j) % WS_FEATURE_BREATH_ROWS;
        put_u16(&p, (uint16_t)((w->end - w->breath_at[row]) / 1000));
        for (unsigned i = 0; i < k; i++) {
            put_u16(&p, w->breathing[row][channels[i]]);
        }
    }

    w->count = 0;
    w->rssi_sum = 0;
    w->rssi_square_sum = 0;
    w->rows = 0;
    w->flags = 0;
    w->ranked = true;
    memset(w->mean, 0, w->valid * sizeof(w->mean[0]));
    memset(w->m2, 0, w->valid * sizeof(w->m2[0]));
    return (size_t)(p - packet);
}
#endif
