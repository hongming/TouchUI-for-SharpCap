# TouchUI Finder firmware — third-party components

The firmware itself (`firmware/main`, `firmware/components/esp32_p4_wifi6_touch_lcd_4b`
and `firmware/host_tests`) is licensed under the repository licence (`LICENSE`
at the repository root, MIT).  The board compatibility component
`firmware/components/esp32_p4_wifi6_touch_lcd_4b` keeps its Apache-2.0
`LICENSE` file from the Waveshare factory example.

The firmware build pulls the following ESP-IDF managed components through
`firmware/main/idf_component.yml` and
`firmware/components/esp32_p4_wifi6_touch_lcd_4b/idf_component.yml`
(ESP-IDF Component Manager, versions as resolved for ESP-IDF v5.5.6).
They are downloaded at configure time and are **not** committed to this
repository; each keeps its own licence in the downloaded component directory.

| Component | Resolved version |
|---|---|
| `waveshare/waveshare_boards` | 0.3.9 |
| `waveshare/esp_lcd_st7703` | 2.0.1 |
| `espressif/esp_board_manager` | 0.7.6 |
| `espressif/esp_boards` | 0.7.3 |
| `espressif/button` | 4.2.3 |
| `espressif/cmake_utilities` | 0.5.3 |
| `espressif/esp_cam_sensor` | 2.7.0 |
| `espressif/esp_codec_dev` | 2.0.0-beta5 |
| `espressif/esp_h264` | 1.4.1 |
| `espressif/esp_ipa` | 2.5.0 |
| `espressif/esp_lcd_jd9365` | 2.0.2 |
| `espressif/esp_lcd_touch` | 1.2.1 |
| `espressif/esp_lcd_touch_gt911` | 1.2.1 |
| `espressif/esp_lv_decoder` | 0.5.1 |
| `espressif/esp_lv_fs` | 1.0.1 |
| `espressif/esp_lvgl_adapter` | 0.6.3 |
| `espressif/esp_mmap_assets` | 2.0.1 |
| `espressif/esp_new_jpeg` | 1.0.2 |
| `espressif/esp_sccb_intf` | 1.1.0 |
| `espressif/esp_tinyusb` | 3.0.1 |
| `espressif/esp_video` | 2.6.0 |
| `espressif/freetype` | 2.15.0 |
| `espressif/knob` | 1.1.0 |
| `espressif/libpng` | 1.6.59~1 |
| `espressif/qoi` | 0.20260529.0 |
| `espressif/usb_host_uac` | 1.5.1 |
| `espressif/usb_host_uvc` | 2.6.1 |
| `espressif/zlib` | 1.4.0 |
| `lvgl/lvgl` | 9.3.0 |

The versions above are the result of the Component Manager resolution on the
development machine with ESP-IDF 5.5.6; a fresh resolution may pick newer
patch releases allowed by the manifests.

## Host test fixtures

For the offline host tests, cJSON 1.7.19 (MIT, Dave Gamble and cJSON
contributors) is committed verbatim with its licence header in
`firmware/host_tests/fixtures/raw_frame/cJSON/` and
`../tests/fixtures/esp32_finder/bench/cJSON/`; see the `PROVENANCE.md` files
in those directories.
