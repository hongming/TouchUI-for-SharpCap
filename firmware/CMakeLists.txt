# TouchUI for SharpCap — ESP32-P4 USB touch display firmware (TouchUI Finder 0.2.0-finder.alpha.1)
cmake_minimum_required(VERSION 3.5)

if(EXISTS "${CMAKE_CURRENT_LIST_DIR}/components/gen_bmgr_codes/board_manager.defaults")
    set(SDKCONFIG_DEFAULTS "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults;${CMAKE_CURRENT_LIST_DIR}/components/gen_bmgr_codes/board_manager.defaults")
else()
    message(FATAL_ERROR "Run 'idf.py bmgr -b esp32_p4_wifi6_touch_lcd_4b' before building (see firmware/README.md)")
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
add_compile_options(-Wno-format)
project(touchui_touch_display)
