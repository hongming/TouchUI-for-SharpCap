set(TOUCHUI_FINDER_SRCS
          "main.c" "usb_link.c" "finder_prefs.c" "finder_prefs_core.c" "finder_red_preview.c"
          "finder_tap.c"
          "finder_coords.c"
          "finder_orientation.c"
          "finder_fov.c"
          "finder_reticle.c"
          "finder_overlay.c"
          "finder_lock.c"
          "finder_freshness.c"
          "finder_gain.c"
          "finder_calibration.c"
          "finder_diag.c"
          "finder_perf.c"
          "finder_camera.c"
          "finder_camera_store.c"
          "finder_health.c"
          "finder_link_tx.c"
          "finder_rx_policy.c"
          "finder_jpeg_layout.c"
          "finder_validity.c"
          "finder_poll_policy.c"
          "finder_preview_policy.c"
          "finder_image_transform.c")
# Phase 15B: default production builds must not compile the SIM-only STOP
# state machine; it is added only with the explicit simulator Kconfig gate.
if(CONFIG_TOUCHUI_FINDER_SIM_STOP)
    list(APPEND TOUCHUI_FINDER_SRCS "finder_stop.c")
    list(APPEND TOUCHUI_FINDER_SRCS "finder_sync_ui.c")
    # Phase 15R4: SIM-only observability counters/ring (default build: absent)
    list(APPEND TOUCHUI_FINDER_SRCS "finder_obs.c")
endif()
idf_component_register(SRCS ${TOUCHUI_FINDER_SRCS}
                       INCLUDE_DIRS "."
                       REQUIRES esp_tinyusb nvs_flash mbedtls json esp_new_jpeg esp_driver_jpeg)
