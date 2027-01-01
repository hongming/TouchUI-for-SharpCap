# Host test fixtures — provenance and licence

These files exist only so the L1 offline host tests can compile code under
`firmware/main/` (and, for the bench fixtures, the unmodified `main.c`) on a
desktop host.  They are **not firmware**, are never included in a firmware
build (the product `firmware/main` tree never includes `host_tests/` or
`tests/fixtures/`), and are never packaged for users.

## Original to this repository

Everything not listed below was written for this repository (same project
licence): the header-level ESP-IDF / FreeRTOS / mbedtls / TinyUSB / NVS /
LVGL stand-ins, the raw-frame host harness (`usb_rt_tu.c`, `host_rt_hooks.inc`)
and the bench driver (`bench.py`, `compile.sh`, `bench_glue.c`, `standin*.c`,
`p15_ns.c`, `qnorm.py`).  The raw-frame harness was first written in the
ignored local Phase 15R4A-0 run tree and moved here in 15R4B-2 so the tests
compile the current `firmware/main/usb_link.c` (host hooks live in that file
under `#ifdef HOST_RT_HOOKS`, off in every firmware build); the bench harness
came from the same ignored tree in 15R4A-4 and was adjusted for its new
location and for Linux hosts (`.so` / `dlmopen` / `nm -D`).

## Third-party

- `cJSON.c`, `cJSON.h` (in `cJSON/`): cJSON 1.7.19 by Dave Gamble and cJSON
  contributors, MIT licence — the licence text is kept verbatim at the top of
  both files.  The same two files are committed in
  `firmware/host_tests/fixtures/raw_frame/cJSON/` and
  `tests/fixtures/esp32_finder/bench/cJSON/` so no machine-specific ESP-IDF
  path is needed.
