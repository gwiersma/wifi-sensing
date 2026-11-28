/*
 * WiFi Sensing node
 *
 * Elke node:
 *   1. verbindt als station met het access point,
 *   2. broadcast periodiek een ESP-NOW "sensing frame" (OFDM 6 Mbps),
 *   3. meet Channel State Information (CSI) op de sensing frames van de
 *      andere nodes (en optioneel op ping-antwoorden van de router),
 *   4. stuurt elke CSI-meting als UDP-pakket naar de wifisense server.
 *
 * Met N nodes ontstaan zo N*(N-1) links door de kamer; de server gebruikt die
 * om personen te lokaliseren (radio tomografie) en hun houding te schatten.
 *
 * Pakketformaat (little endian), zie server/wifisense/protocol.py:
 *   char     magic[4]   "WSC1"
 *   uint8    version    1
 *   uint8    flags      bit0 = frame van het access point
 *   uint8    rx_mac[6]  deze node
 *   uint8    tx_mac[6]  zender van het gemeten frame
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
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "lwip/netdb.h"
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

typedef struct {
    ws_pkt_hdr_t hdr;
    int8_t       csi[WS_MAX_CSI_LEN];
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

    if (xQueueSend(s_queue, &pkt, 0) != pdTRUE) {
        s_dropped++;
    }
}

static void csi_init(void)
{
#if CONFIG_SOC_WIFI_HE_SUPPORT
    /* ESP32-C5/C6 (WiFi 6) gebruiken een andere CSI-configuratie */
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
        .channel = 0, /* = huidig kanaal (dat van het AP) */
        .ifidx = WIFI_IF_STA,
        .encrypt = false,
    };
    memcpy(peer.peer_addr, BROADCAST, 6);
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));

    /* CSI wordt alleen gemeten op OFDM frames; de ESP-NOW default (1 Mbps
     * 802.11b / DSSS) levert geen CSI op. */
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
static void ping_gateway_start(void)
{
    esp_netif_t *netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    esp_netif_ip_info_t ip;
    if (!netif || esp_netif_get_ip_info(netif, &ip) != ESP_OK || ip.gw.addr == 0) {
        ESP_LOGW(TAG, "geen gateway bekend, ping uitgeschakeld");
        return;
    }

    esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
    ip_addr_set_ip4_u32(&cfg.target_addr, ip.gw.addr);
    cfg.count = ESP_PING_COUNT_INFINITE;
    cfg.interval_ms = 1000 / CONFIG_WS_PING_RATE_HZ;
    cfg.timeout_ms = 1000;
    cfg.data_size = 1;
    cfg.task_stack_size = 3072;

    esp_ping_callbacks_t cbs = {0};
    esp_ping_handle_t ping;
    if (esp_ping_new_session(&cfg, &cbs, &ping) == ESP_OK) {
        esp_ping_start(ping);
        ESP_LOGI(TAG, "ping naar gateway " IPSTR " gestart", IP2STR(&ip.gw));
    }
}
#endif

/* ------------------------------------------------------------------- WiFi */

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_events, CONNECTED_BIT);
        ESP_LOGW(TAG, "verbinding verbroken, opnieuw verbinden...");
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
        wifi_event_sta_connected_t *ev = data;
        memcpy(s_ap_bssid, ev->bssid, 6);
        s_have_bssid = true;
#if CONFIG_WS_PING_GATEWAY
        peer_register(s_ap_bssid);
#endif
        ESP_LOGI(TAG, "verbonden met AP " MACSTR " op kanaal %d", MAC2STR(ev->bssid), ev->channel);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = data;
        ESP_LOGI(TAG, "IP adres " IPSTR, IP2STR(&ev->ip_info.ip));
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
    strlcpy((char *)cfg.sta.ssid, CONFIG_WS_WIFI_SSID, sizeof(cfg.sta.ssid));
    strlcpy((char *)cfg.sta.password, CONFIG_WS_WIFI_PASSWORD, sizeof(cfg.sta.password));
    cfg.sta.threshold.authmode = strlen(CONFIG_WS_WIFI_PASSWORD) ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    cfg.sta.pmf_cfg.capable = true;
    unsigned int b[6];
    if (sscanf(CONFIG_WS_WIFI_BSSID, "%x:%x:%x:%x:%x:%x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) == 6) {
        for (int i = 0; i < 6; i++) {
            cfg.sta.bssid[i] = (uint8_t)b[i];
        }
        cfg.sta.bssid_set = true;
        ESP_LOGI(TAG, "vastgezet op AP %s", CONFIG_WS_WIFI_BSSID);
    }

    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    /* eenheid is 0.25 dBm; toegestaan bereik 8..84 */
    ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(CONFIG_WS_TX_POWER_DBM * 4 < 8 ? 8 : CONFIG_WS_TX_POWER_DBM * 4));
    ESP_LOGI(TAG, "max zendvermogen %d dBm", CONFIG_WS_TX_POWER_DBM);
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, s_own_mac));
}

/* ----------------------------------------------------------------- sender */

static int resolve_server(struct sockaddr_in *addr)
{
    memset(addr, 0, sizeof(*addr));
    addr->sin_family = AF_INET;
    addr->sin_port = htons(CONFIG_WS_SERVER_PORT);
    if (inet_pton(AF_INET, CONFIG_WS_SERVER_HOST, &addr->sin_addr) == 1) {
        return 0;
    }
    struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_DGRAM};
    struct addrinfo *res = NULL;
    if (getaddrinfo(CONFIG_WS_SERVER_HOST, NULL, &hints, &res) != 0 || !res) {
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
        ESP_LOGW(TAG, "kan server '%s' niet resolven, opnieuw over 5s", CONFIG_WS_SERVER_HOST);
        vTaskDelay(pdMS_TO_TICKS(5000));
    }

    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));
    ESP_LOGI(TAG, "CSI stream naar %s:%d", CONFIG_WS_SERVER_HOST, CONFIG_WS_SERVER_PORT);

    ws_pkt_t pkt;
    uint32_t sent = 0;
    int64_t last_log = esp_timer_get_time();
    for (;;) {
        if (xQueueReceive(s_queue, &pkt, pdMS_TO_TICKS(1000)) == pdTRUE) {
            size_t len = sizeof(ws_pkt_hdr_t) + pkt.hdr.csi_len;
            if (sendto(sock, &pkt, len, 0, (struct sockaddr *)&dest, sizeof(dest)) > 0) {
                sent++;
            }
        }
        int64_t now = esp_timer_get_time();
        if (now - last_log > 10000000LL) {
            int peers = 0;
            for (int i = 0; i < WS_MAX_PEERS; i++) {
                peers += s_peers[i].used;
            }
            ESP_LOGI(TAG, "%lu pakketten/10s verstuurd, %d zenders gezien, %lu gedropt",
                     (unsigned long)sent, peers, (unsigned long)s_dropped);
            sent = 0;
            last_log = now;
        }
    }
}

/* ------------------------------------------------------------------- main */

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    s_events = xEventGroupCreate();
    s_queue = xQueueCreate(WS_QUEUE_LEN, sizeof(ws_pkt_t));

    wifi_init();
    ESP_LOGI(TAG, "node MAC " MACSTR, MAC2STR(s_own_mac));

    xTaskCreate(sender_task, "ws_sender", 4096, NULL, 5, NULL);

    xEventGroupWaitBits(s_events, CONNECTED_BIT, false, true, portMAX_DELAY);
    csi_init();
    espnow_init();
#if CONFIG_WS_PING_GATEWAY
    ping_gateway_start();
#endif
}
