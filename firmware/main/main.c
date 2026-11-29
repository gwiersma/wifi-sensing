/*
 * WiFi Sensing node
 *
 * Every node:
 *   1. joins the access point as a station,
 *   2. periodically broadcasts an ESP-NOW "sensing frame" (OFDM 6 Mbps),
 *   3. measures Channel State Information (CSI) on the sensing frames of the
 *      other nodes (and optionally on ping replies from the router),
 *   4. sends per-link feature windows, or raw CSI for debugging, over UDP.
 *
 * N nodes give N*(N-1) links across the room; the server uses them to
 * locate people (radio tomographic imaging) and estimate their posture.
 *
 * Raw packet format (little endian), see server/wifisense/protocol.py.
 * The feature packet layout is in ws_features.h.
 *   char     magic[4]   "WSC1"
 *   uint8    version    1
 *   uint8    flags      bit0 = frame from the access point
 *   uint8    rx_mac[6]  this node
 *   uint8    tx_mac[6]  transmitter of the measured frame
 *   int8     rssi
 *   int8     noise_floor
 *   uint8    channel
 *   uint8    reserved
 *   uint32   timestamp_us
 *   uint16   seq
 *   uint16   csi_len
 *   int8     csi[csi_len]  (per subcarrier: imag, real)
 */
#include <string.h>
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/event_groups.h"
#include "esp_log.h"
#include "esp_err.h"
#include "esp_event.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "lwip/netdb.h"
#include "ws_ota.h"
#if !CONFIG_WS_SEND_RAW
#include "ws_features.h"
#endif
#if CONFIG_WS_PING_GATEWAY
#include "ping/ping_sock.h"
#endif

#define TAG "wifisense"

#define WS_MAGIC          "WSC1"
#define WS_VERSION        1
#define WS_FLAG_FROM_AP   0x01
#define WS_MAX_CSI_LEN    384
#define WS_QUEUE_LEN      24
#define WS_MAX_PEERS      16
#define ESPNOW_MAGIC      "WSN1"

#if CONFIG_WS_HT_LTF
#define WS_HT_LTF true
#else
#define WS_HT_LTF false
#endif

typedef struct __attribute__((packed)) {
    char     magic[4];
    uint8_t  version;
    uint8_t  flags;
    uint8_t  rx_mac[6];
    uint8_t  tx_mac[6];
    int8_t   rssi;
    int8_t   noise_floor;
    uint8_t  channel;
    uint8_t  reserved;
    uint32_t timestamp_us;
    uint16_t seq;
    uint16_t csi_len;
} ws_pkt_hdr_t;

_Static_assert(sizeof(ws_pkt_hdr_t) == 30, "Unexpected WSC1 header layout");

typedef struct {
    ws_pkt_hdr_t hdr;
    int8_t       csi[WS_MAX_CSI_LEN];
#if !CONFIG_WS_SEND_RAW
    uint8_t peer_index;
    bool first_word_invalid;
#endif
} ws_pkt_t;

typedef struct {
    uint8_t mac[6];
    int64_t last_report_us;
    bool    used;
} ws_peer_t;

typedef struct __attribute__((packed)) {
    char     magic[4];
    uint32_t seq;
} espnow_payload_t;

static QueueHandle_t      s_queue;
static EventGroupHandle_t s_events;
static const int          CONNECTED_BIT = BIT0;

static uint8_t   s_own_mac[6];
static uint8_t   s_ap_bssid[6];
static bool      s_have_bssid;
static ws_peer_t s_peers[WS_MAX_PEERS];
static portMUX_TYPE s_peer_lock = portMUX_INITIALIZER_UNLOCKED;
static uint16_t  s_seq;
static uint32_t  s_dropped;
#if !CONFIG_WS_SEND_RAW
static ws_feature_window_t s_feature_windows[WS_MAX_PEERS];
_Static_assert(WS_MAX_CSI_LEN / 2 >= WS_FEATURE_MAX_SUBCARRIERS, "CSI width mismatch");
_Static_assert(sizeof(s_feature_windows) <= 56 * 1024, "Feature window RAM budget exceeded");
#endif

static const uint8_t BROADCAST[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};

/* ------------------------------------------------------------------ peers */

static ws_peer_t *peer_find(const uint8_t *mac)
{
    for (int i = 0; i < WS_MAX_PEERS; i++) {
        if (s_peers[i].used && memcmp(s_peers[i].mac, mac, 6) == 0) {
            return &s_peers[i];
        }
    }
    return NULL;
}

static void peer_register(const uint8_t *mac)
{
    taskENTER_CRITICAL(&s_peer_lock);
    if (!peer_find(mac)) {
        for (int i = 0; i < WS_MAX_PEERS; i++) {
            if (!s_peers[i].used) {
                memcpy(s_peers[i].mac, mac, 6);
                s_peers[i].last_report_us = 0;
                s_peers[i].used = true;
                break;
            }
        }
    }
    taskEXIT_CRITICAL(&s_peer_lock);
}

/* -------------------------------------------------------------------- CSI */

static void csi_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf || info->len <= 0) {
        return;
    }

    bool from_ap = s_have_bssid && memcmp(info->mac, s_ap_bssid, 6) == 0;
    int64_t now = esp_timer_get_time();
    const int64_t min_interval = 1000000LL / CONFIG_WS_MAX_RATE_PER_LINK_HZ;
    bool accept = false;

    taskENTER_CRITICAL(&s_peer_lock);
    ws_peer_t *peer = peer_find(info->mac);
    if (peer && now - peer->last_report_us >= min_interval) {
        peer->last_report_us = now;
        accept = true;
    }
    taskEXIT_CRITICAL(&s_peer_lock);

    if (!accept) {
        return;
    }

    ws_pkt_t pkt;
    memcpy(pkt.hdr.magic, WS_MAGIC, 4);
    pkt.hdr.version = WS_VERSION;
    pkt.hdr.flags = from_ap ? WS_FLAG_FROM_AP : 0;
    memcpy(pkt.hdr.rx_mac, s_own_mac, 6);
    memcpy(pkt.hdr.tx_mac, info->mac, 6);
    pkt.hdr.rssi = info->rx_ctrl.rssi;
    pkt.hdr.noise_floor = info->rx_ctrl.noise_floor;
    pkt.hdr.channel = info->rx_ctrl.channel;
    pkt.hdr.reserved = 0;
    pkt.hdr.timestamp_us = (uint32_t)now;
    pkt.hdr.seq = s_seq++;

    int len = info->len > WS_MAX_CSI_LEN ? WS_MAX_CSI_LEN : info->len;
    pkt.hdr.csi_len = len;
    memcpy(pkt.csi, info->buf, len);
#if !CONFIG_WS_SEND_RAW
    pkt.peer_index = peer - s_peers;
    pkt.first_word_invalid = info->first_word_invalid;
#endif

    if (xQueueSend(s_queue, &pkt, 0) != pdTRUE) {
        s_dropped++;
    }
}

static void csi_init(void)
{
#if CONFIG_SOC_WIFI_HE_SUPPORT
    /* ESP32-C5/C6 (WiFi 6) use a different CSI configuration */
    wifi_csi_config_t cfg = {
        .enable = true,
        .acquire_csi_legacy = true,
        .acquire_csi_ht20 = WS_HT_LTF,
        .acquire_csi_ht40 = false,
        .acquire_csi_su = false,
        .acquire_csi_mu = false,
        .acquire_csi_dcm = false,
        .acquire_csi_beamformed = false,
        .acquire_csi_he_stbc = 0,
        .val_scale_cfg = 0,
        .dump_ack_en = false,
    };
#else
    wifi_csi_config_t cfg = {
        .lltf_en = true,
        .htltf_en = WS_HT_LTF,
        .stbc_htltf2_en = false,
        .ltf_merge_en = true,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = 0,
    };
#endif
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(csi_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

/* ---------------------------------------------------------------- ESP-NOW */

static void espnow_recv_cb(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    if (len >= (int)sizeof(espnow_payload_t) && memcmp(data, ESPNOW_MAGIC, 4) == 0) {
        peer_register(info->src_addr);
    }
}

static void espnow_tx_timer_cb(void *arg)
{
    static uint32_t seq;
    espnow_payload_t p;
    memcpy(p.magic, ESPNOW_MAGIC, 4);
    p.seq = seq++;
    esp_now_send(BROADCAST, (const uint8_t *)&p, sizeof(p));
}

static void espnow_init(void)
{
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_recv_cb(espnow_recv_cb));

    esp_now_peer_info_t peer = {
        .channel = 0, /* = current channel (the AP's) */
        .ifidx = WIFI_IF_STA,
        .encrypt = false,
    };
    memcpy(peer.peer_addr, BROADCAST, 6);
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));

    /* CSI is only measured on OFDM frames; the ESP-NOW default (1 Mbps
     * 802.11b / DSSS) yields no CSI. */
    esp_now_rate_config_t rate = {
        .phymode = WIFI_PHY_MODE_11G,
        .rate = WIFI_PHY_RATE_6M,
        .ersu = false,
        .dcm = false,
    };
    ESP_ERROR_CHECK(esp_now_set_peer_rate_config(BROADCAST, &rate));

    const esp_timer_create_args_t args = {
        .callback = espnow_tx_timer_cb,
        .name = "espnow_tx",
    };
    esp_timer_handle_t timer;
    ESP_ERROR_CHECK(esp_timer_create(&args, &timer));
    ESP_ERROR_CHECK(esp_timer_start_periodic(timer, 1000000ULL / CONFIG_WS_TX_RATE_HZ));
}

/* ------------------------------------------------------------------- ping */

#if CONFIG_WS_PING_GATEWAY
/* Optional installer record at offset 636 (after ws_settings_t and the OTA record).
 * Keep in sync with flash.js. rate_hz 0 turns pinging off. */
#define PING_CONFIG_OFFSET 636
typedef struct {
    char magic[4];
    uint8_t rate_hz;
} ping_config_t;

/* Returns the installer's ping rate, or -1 when the installer did not set one. */
static int installer_ping_rate(void)
{
    const esp_partition_t *partition = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, 0x40, "ws_config");
    ping_config_t cfg;
    if (!partition || esp_partition_read(partition, PING_CONFIG_OFFSET, &cfg, sizeof(cfg)) != ESP_OK ||
        memcmp(cfg.magic, "WPNG", 4) != 0 || cfg.rate_hz > 50) {
        return -1;
    }
    return cfg.rate_hz;
}

static void ping_gateway_start(void)
{
    int rate = installer_ping_rate();
    if (rate < 0) {
        rate = CONFIG_WS_PING_RATE_HZ;
    }
    if (rate == 0) {
        ESP_LOGI(TAG, "gateway ping disabled by installer");
        return;
    }

    esp_netif_t *netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    esp_netif_ip_info_t ip;
    if (!netif || esp_netif_get_ip_info(netif, &ip) != ESP_OK || ip.gw.addr == 0) {
        ESP_LOGW(TAG, "no gateway known, ping disabled");
        return;
    }

    esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
    ip_addr_set_ip4_u32(&cfg.target_addr, ip.gw.addr);
    cfg.count = ESP_PING_COUNT_INFINITE;
    cfg.interval_ms = 1000 / rate;
    cfg.timeout_ms = 1000;
    cfg.data_size = 1;
    cfg.task_stack_size = 3072;

    esp_ping_callbacks_t cbs = {0};
    esp_ping_handle_t ping;
    if (esp_ping_new_session(&cfg, &cbs, &ping) == ESP_OK) {
        esp_ping_start(ping);
        ESP_LOGI(TAG, "pinging gateway " IPSTR, IP2STR(&ip.gw));
    }
}
#endif

/* ------------------------------------------------------------------- WiFi */

/* USB installer record. Keep the field sizes in sync with flash.js. */
typedef struct {
    char magic[4];
    char ssid[33];
    char password[64];
    char host[254];
    char bssid[18];
    uint8_t port[2];
} ws_settings_t;

_Static_assert(sizeof(ws_settings_t) == 375, "Unexpected installer record layout");
static ws_settings_t s_settings = {
    .ssid = CONFIG_WS_WIFI_SSID,
    .password = CONFIG_WS_WIFI_PASSWORD,
    .host = CONFIG_WS_SERVER_HOST,
    .bssid = CONFIG_WS_WIFI_BSSID,
    .port = {CONFIG_WS_SERVER_PORT & 0xff, CONFIG_WS_SERVER_PORT >> 8},
};

static void load_installer_settings(void)
{
    const esp_partition_t *partition = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, 0x40, "ws_config");
    ws_settings_t cfg;
    if (!partition || esp_partition_read(partition, 0, &cfg, sizeof(cfg)) != ESP_OK ||
        memcmp(cfg.magic, "WSCF", sizeof(cfg.magic)) != 0 ||
        !cfg.ssid[0] || !cfg.host[0] || !(cfg.port[0] || cfg.port[1]) ||
        !memchr(cfg.ssid, 0, sizeof(cfg.ssid)) || !memchr(cfg.password, 0, sizeof(cfg.password)) ||
        !memchr(cfg.host, 0, sizeof(cfg.host)) || !memchr(cfg.bssid, 0, sizeof(cfg.bssid))) {
        return;
    }
    s_settings = cfg;
    ESP_LOGI(TAG, "loaded USB installer settings");
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_events, CONNECTED_BIT);
        ESP_LOGW(TAG, "disconnected, reconnecting...");
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        wifi_event_sta_connected_t *ev = data;
        memcpy(s_ap_bssid, ev->bssid, 6);
        s_have_bssid = true;
#if CONFIG_WS_PING_GATEWAY
        peer_register(s_ap_bssid);
#endif
        ESP_LOGI(TAG, "connected to AP " MACSTR " channel %d", MAC2STR(ev->bssid), ev->channel);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = data;
        ESP_LOGI(TAG, "IP address " IPSTR, IP2STR(&ev->ip_info.ip));
        xEventGroupSetBits(s_events, CONNECTED_BIT);
    }
}

static void wifi_init(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event_handler, NULL));

    wifi_config_t cfg = {0};
    memcpy(cfg.sta.ssid, s_settings.ssid, sizeof(cfg.sta.ssid));
    strlcpy((char *)cfg.sta.password, s_settings.password, sizeof(cfg.sta.password));
    cfg.sta.threshold.authmode = s_settings.password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    cfg.sta.pmf_cfg.capable = true;
    unsigned int b[6];
    if (sscanf(s_settings.bssid, "%x:%x:%x:%x:%x:%x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) == 6) {
        for (int i = 0; i < 6; i++) {
            cfg.sta.bssid[i] = (uint8_t)b[i];
        }
        cfg.sta.bssid_set = true;
        ESP_LOGI(TAG, "locked to AP %s", s_settings.bssid);
    }

    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    /* unit is 0.25 dBm; allowed range 8..84 */
    ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(CONFIG_WS_TX_POWER_DBM * 4 < 8 ? 8 : CONFIG_WS_TX_POWER_DBM * 4));
    ESP_LOGI(TAG, "max TX power %d dBm", CONFIG_WS_TX_POWER_DBM);
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, s_own_mac));
}

/* ----------------------------------------------------------------- sender */

static int resolve_server(struct sockaddr_in *addr)
{
    memset(addr, 0, sizeof(*addr));
    addr->sin_family = AF_INET;
    addr->sin_port = htons(s_settings.port[0] | (s_settings.port[1] << 8));
    if (inet_pton(AF_INET, s_settings.host, &addr->sin_addr) == 1) {
        return 0;
    }
    struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_DGRAM};
    struct addrinfo *res = NULL;
    if (getaddrinfo(s_settings.host, NULL, &hints, &res) != 0 || !res) {
        return -1;
    }
    addr->sin_addr = ((struct sockaddr_in *)res->ai_addr)->sin_addr;
    freeaddrinfo(res);
    return 0;
}

static void sender_task(void *arg)
{
    xEventGroupWaitBits(s_events, CONNECTED_BIT, false, true, portMAX_DELAY);

    struct sockaddr_in dest;
    while (resolve_server(&dest) != 0) {
        ESP_LOGW(TAG, "cannot resolve server '%s', retrying in 5s", s_settings.host);
        vTaskDelay(pdMS_TO_TICKS(5000));
    }

    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));
    ESP_LOGI(TAG, "CSI stream to %s:%u", s_settings.host, (unsigned)ntohs(dest.sin_port));

    ws_pkt_t pkt;
    uint32_t sent = 0;
    int64_t last_log = esp_timer_get_time();
#if !CONFIG_WS_SEND_RAW
    uint8_t feature_packet[WS_FEATURE_PACKET_CAPACITY];
    ESP_LOGI(TAG, "Feature windows: %u bytes for %u peers, %d ms per window",
             (unsigned)sizeof(s_feature_windows), (unsigned)WS_MAX_PEERS, CONFIG_WS_FEATURE_WINDOW_MS);
#endif
    for (;;) {
#if CONFIG_WS_SEND_RAW
        if (xQueueReceive(s_queue, &pkt, pdMS_TO_TICKS(1000)) == pdTRUE) {
            size_t len = sizeof(ws_pkt_hdr_t) + pkt.hdr.csi_len;
            if (sendto(sock, &pkt, len, 0, (struct sockaddr *)&dest, sizeof(dest)) > 0) {
                sent++;
            }
        }
#else
        bool received = xQueueReceive(s_queue, &pkt, pdMS_TO_TICKS(20) + 1) == pdTRUE;
        /* Advance windows in capture order, even if the CSI queue is backlogged. */
        uint32_t capture = received ? pkt.hdr.timestamp_us : (uint32_t)esp_timer_get_time();
        for (int i = 0; i < WS_MAX_PEERS; i++) {
            ws_feature_window_t *w = &s_feature_windows[i];
            if (w->count && (int32_t)(capture - w->end) >= 0) {
                size_t len = ws_features_finish(w, CONFIG_WS_FEATURE_WINDOW_MS, s_own_mac,
                                                s_peers[i].mac, feature_packet);
                if (sendto(sock, feature_packet, len, 0, (struct sockaddr *)&dest, sizeof(dest)) > 0) {
                    sent++;
                }
            }
        }
        if (received) {
            ws_features_add(&s_feature_windows[pkt.peer_index], pkt.csi, pkt.hdr.csi_len,
                            pkt.first_word_invalid, pkt.hdr.rssi, pkt.hdr.flags, pkt.hdr.channel,
                            capture, CONFIG_WS_FEATURE_WINDOW_MS);
        }
#endif
        int64_t now = esp_timer_get_time();
        if (now - last_log > 10000000LL) {
            int peers = 0;
            for (int i = 0; i < WS_MAX_PEERS; i++) {
                peers += s_peers[i].used;
            }
            ESP_LOGI(TAG, "%lu packets/10s sent, %d senders seen, %lu dropped",
                     (unsigned long)sent, peers, (unsigned long)s_dropped);
            sent = 0;
            last_log = now;
        }
    }
}

/* ------------------------------------------------------------------- main */

void app_main(void)
{
    esp_ota_img_states_t ota_state;
    bool pending = esp_ota_get_state_partition(esp_ota_get_running_partition(), &ota_state) == ESP_OK &&
                   ota_state == ESP_OTA_IMG_PENDING_VERIFY;
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    load_installer_settings();

    s_events = xEventGroupCreate();
    s_queue = xQueueCreate(WS_QUEUE_LEN, sizeof(ws_pkt_t));

    wifi_init();
    ESP_LOGI(TAG, "node MAC " MACSTR, MAC2STR(s_own_mac));

    xTaskCreate(sender_task, "ws_sender", 4096, NULL, 5, NULL);

    EventBits_t bits = xEventGroupWaitBits(s_events, CONNECTED_BIT, false, true,
                                          pending ? pdMS_TO_TICKS(60000) : portMAX_DELAY);
    if (!(bits & CONNECTED_BIT)) {
        ESP_ERROR_CHECK(esp_ota_mark_app_invalid_rollback_and_reboot());
        return;
    }
    csi_init();
    espnow_init();
#if CONFIG_WS_PING_GATEWAY
    ping_gateway_start();
#endif
    if (pending) {
        ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
    }
    ws_ota_start(s_own_mac);
}
