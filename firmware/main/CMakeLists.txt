idf_component_register(SRCS "main.c" "ws_ota.c" "ws_features.c"
                       INCLUDE_DIRS "."
                       PRIV_REQUIRES esp_wifi esp_netif esp_event esp_partition nvs_flash esp_timer lwip
                                     app_update esp_app_format esp_https_ota esp_http_client json mbedtls)
