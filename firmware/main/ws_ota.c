#include "ws_ota.h"

#include <stdio.h>
#include <string.h>
#include <time.h>
#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif_sntp.h"
#include "esp_partition.h"
#include "esp_random.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define TAG "ws_ota"
#define OTA_CONFIG_OFFSET 375

/* This optional record follows ws_settings_t in the USB installer partition. */
typedef struct {
    char magic[4];
    char base[192];
    char token[65];
} ota_config_t;

_Static_assert(sizeof(ota_config_t) == 261, "Unexpected OTA installer record layout");
static ota_config_t config;
static char mac_text[18];
static char boot_id[17];
static char build_id[65];
static char authorization[72];

static esp_http_client_config_t http_config(const char *url)
{
    return (esp_http_client_config_t){
        .url = url,
        .timeout_ms = 8000,
        .disable_auto_redirect = true,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
}

static esp_err_t ota_http_init(esp_http_client_handle_t client)
{
    return esp_http_client_set_header(client, "Authorization", authorization);
}

static void report(const char *status, const char *job, int progress, char next_job[33])
{
    char url[sizeof(config.base) + 20];
    snprintf(url, sizeof(url), "%s/api/ota/node", config.base);
    esp_http_client_config_t settings = http_config(url);
    esp_http_client_handle_t client = esp_http_client_init(&settings);
    if (!client) {
        return;
    }
    const esp_app_desc_t *app = esp_app_get_description();
    cJSON *payload = cJSON_CreateObject();
    if (!payload) {
        esp_http_client_cleanup(client);
        return;
    }
    cJSON_AddStringToObject(payload, "mac", mac_text);
    cJSON_AddStringToObject(payload, "chip", CONFIG_IDF_TARGET);
    cJSON_AddStringToObject(payload, "version", app->version);
    cJSON_AddStringToObject(payload, "build", build_id);
    cJSON_AddStringToObject(payload, "boot", boot_id);
    cJSON_AddStringToObject(payload, "status", status);
    cJSON_AddStringToObject(payload, "job", job);
    cJSON_AddNumberToObject(payload, "progress", progress);
    char *body = cJSON_PrintUnformatted(payload);
    if (body) {
        esp_http_client_set_method(client, HTTP_METHOD_POST);
        ota_http_init(client);
        esp_http_client_set_header(client, "Content-Type", "application/json");
        size_t length = strlen(body);
        if (esp_http_client_open(client, length) == ESP_OK &&
            esp_http_client_write(client, body, length) == length &&
            esp_http_client_fetch_headers(client) >= 0 && next_job &&
            esp_http_client_get_status_code(client) == 200) {
            char response[64] = {0};
            int read = esp_http_client_read_response(client, response, sizeof(response) - 1);
            if (read == 32 && strspn(response, "0123456789abcdef") == 32) {
                memcpy(next_job, response, 33);
            }
        }
        cJSON_free(body);
    }
    cJSON_Delete(payload);
    esp_http_client_cleanup(client);
}

static esp_err_t update(const char *job)
{
    char url[sizeof(config.base) + 80];
    snprintf(url, sizeof(url), "%s/api/ota/image/%s/%s", config.base, mac_text, job);
    esp_http_client_config_t settings = http_config(url);
    esp_https_ota_config_t ota = {.http_config = &settings, .http_client_init_cb = ota_http_init};
    esp_https_ota_handle_t handle;
    report("downloading", job, 0, NULL);
    esp_err_t result = esp_https_ota_begin(&ota, &handle);
    if (result != ESP_OK) {
        return result;
    }
    int reported = 0;
    int length = esp_https_ota_get_image_size(handle);
    do {
        result = esp_https_ota_perform(handle);
        int progress = length > 0 ? esp_https_ota_get_image_len_read(handle) * 100 / length : 0;
        if (progress >= reported + 10 && progress < 100) {
            report("downloading", job, progress, NULL);
            reported = progress;
        }
    } while (result == ESP_ERR_HTTPS_OTA_IN_PROGRESS);

    if (result != ESP_OK || !esp_https_ota_is_complete_data_received(handle)) {
        esp_https_ota_abort(handle);
        return result == ESP_OK ? ESP_FAIL : result;
    }
    return esp_https_ota_finish(handle);
}

static void ota_task(void *arg)
{
    if (strncmp(config.base, "https://", 8) == 0 && time(NULL) < 1700000000) {
        esp_sntp_config_t sntp = ESP_NETIF_SNTP_DEFAULT_CONFIG("pool.ntp.org");
        if (esp_netif_sntp_init(&sntp) == ESP_OK) {
            while (esp_netif_sntp_sync_wait(pdMS_TO_TICKS(15000)) != ESP_OK) {
                ESP_LOGW(TAG, "Waiting for clock synchronization before HTTPS OTA");
            }
            esp_netif_sntp_deinit();
        }
    }
    for (;;) {
        char job[33] = {0};
        report("ready", "", 0, job);
        if (job[0]) {
            esp_err_t result = update(job);
            if (result == ESP_OK) {
                report("rebooting", job, 100, NULL);
                esp_restart();
            }
            ESP_LOGW(TAG, "Update failed: %s", esp_err_to_name(result));
            report("failed", job, 0, NULL);
        }
        vTaskDelay(pdMS_TO_TICKS(5000));
    }
}

void ws_ota_start(const uint8_t mac[6])
{
    const esp_partition_t *partition = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, 0x40, "ws_config");
    if (!partition || esp_partition_read(partition, OTA_CONFIG_OFFSET, &config, sizeof(config)) != ESP_OK ||
        memcmp(config.magic, "WOTA", 4) != 0 ||
        !memchr(config.base, 0, sizeof(config.base)) ||
        !memchr(config.token, 0, sizeof(config.token)) ||
        (strncmp(config.base, "https://", 8) != 0 && strncmp(config.base, "http://", 7) != 0) ||
        strlen(config.token) < 32) {
        return;
    }
    snprintf(mac_text, sizeof(mac_text), MACSTR, MAC2STR(mac));
    snprintf(boot_id, sizeof(boot_id), "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
    const esp_app_desc_t *app = esp_app_get_description();
    for (size_t i = 0; i < sizeof(app->app_elf_sha256); i++) {
        snprintf(build_id + 2 * i, 3, "%02x", app->app_elf_sha256[i]);
    }
    snprintf(authorization, sizeof(authorization), "Bearer %s", config.token);
    xTaskCreate(ota_task, "ws_ota", 8192, NULL, 4, NULL);
}
