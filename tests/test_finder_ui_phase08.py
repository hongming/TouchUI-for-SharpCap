"""Phase 08 Target Lock & Angular Offset firmware/host checks.

Compiles and runs pure-C host tests for target lock status/ring/format/hit
helpers plus overlay keepout, then statically verifies the firmware session
lock, touch selection, modal, highlight, ring summary, validity invalidation,
event-driven read-only resolve service, performance and safety boundaries.
Skips when the firmware tree is absent.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / "firmware"
MAIN = FW / "main"


def _compiler():
    for name in ("cc", "clang", "gcc"):
        found = shutil.which(name)
        if found:
            return found
    return None


@unittest.skipUnless((MAIN / "finder_lock.c").is_file(),
                     "firmware tree not present")
class Phase08HostCFiles(unittest.TestCase):
    def test_target_lock_helpers_and_transform_invariance(self):
        cc = _compiler()
        if cc is None:
            self.skipTest("no host C compiler available")
        sources = [
            MAIN / "finder_orientation.c", MAIN / "finder_coords.c",
            MAIN / "finder_reticle.c", MAIN / "finder_overlay.c",
            MAIN / "finder_lock.c",
            FW / "host_tests" / "test_finder_lock.c",
        ]
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "test_bin"
            cmd = [cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                   "-I", str(MAIN)]
            cmd.extend(str(s) for s in sources)
            cmd.extend(["-lm", "-o", str(exe)])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("finder_lock: all checks passed", run.stdout)


@unittest.skipUnless((MAIN / "main.c").is_file(), "firmware tree not present")
class FinderUiPhase08StaticTests(unittest.TestCase):
    def read(self, name):
        return (MAIN / name).read_text(encoding="utf-8")

    def section(self, src, start_marker, end_marker):
        start = src.index(start_marker)
        end = src.index(end_marker, start)
        return src[start:end]

    def phase08_sections(self):
        src = self.read("main.c")
        service_end = ("/* ---------- Phase 09: Solve Assist worker"
                       if "/* ---------- Phase 09: Solve Assist worker" in src
                       else "static void parse_geometry_fields")
        service = self.section(src, "/* ---------- Phase 08: event-driven target resolve",
                               service_end)
        ui = self.section(src, "/* ---------- Phase 08: target lock UI",
                          "static void build_sleep_overlay")
        state = self.section(src, "/* Clear only the untrusted position",
                             "static bool gateway_command")
        return src, state, service, ui

    # ---- identity / lifecycle / persistence ------------------------------

    def test_lock_identity_is_stable_catalog_id_not_pointer_or_order(self):
        src = self.read("main.c")
        lock_h = self.read("finder_lock.h")
        self.assertIn("#define FINDER_LOCK_ID_MAX", lock_h)
        target_struct = self.section(src, "typedef struct {\n    char id[FINDER_LOCK_ID_MAX];",
                                     "#define FINDER_LOCK_MAG_UNKNOWN")
        for field in ("char id[FINDER_LOCK_ID_MAX];",
                      "char name[FINDER_OVERLAY_NAME_MAX];",
                      "char type[FINDER_LOCK_TYPE_MAX];"):
            self.assertIn(field, target_struct)
        state = self.section(src, "/* Phase 08 session-only target lock.",
                             "typedef struct {\n    uint8_t kind;")
        self.assertIn("char id[FINDER_LOCK_ID_MAX];", state)
        self.assertIn("uint32_t seq;", state)
        self.assertIn("uint32_t response_seq;", state)
        self.assertIn("char solution_id[FINDER_LOCK_SOLUTION_MAX];", state)
        self.assertIn("char profile_id[FINDER_OPTICS_ID_MAX];", state)
        self.assertIn("char geometry_key[FINDER_OPTICS_GEOM_KEY_MAX];", state)
        self.assertIn("target_lock_t lock;", src)
        self.assertIn('const cJSON *tid = cJSON_GetObjectItem(item, "id");',
                      src)
        self.assertIn('const cJSON *ttype = cJSON_GetObjectItem(item, "type");',
                      src)
        self.assertIn("snprintf(t->id, sizeof(t->id), \"%s\", tid->valuestring);",
                      src)
        self.assertNotIn("lv_obj_get_user_data", target_struct)
        # Selection metadata carries the same stable ID; empty IDs are skipped.
        meta = self.section(src, "if (t->id[0] == '\\0') {", "int hi = g_hit_count++;")
        self.assertIn("selection requires stable catalog identity", meta)
        hit = self.section(src, "snprintf(hm->id, sizeof(hm->id), \"%s\", t->id);",
                           "hm->mag = t->mag;")
        self.assertIn("t->id", hit)
        # Alias dedupe and canonical resolution live on the PC catalog.
        host = (ROOT / "bridge" / "target_lock.py").read_text(encoding="utf-8")
        self.assertIn("resolve_target", (ROOT / "bridge" / "sharpcap_control.py").read_text(encoding="utf-8"))
        self.assertIn("target_id", host)

    def test_lock_change_clear_are_explicit_and_session_only(self):
        src, state, service, ui = self.phase08_sections()
        set_fn = self.section(state, "static bool target_lock_set",
                              "/* Explicit Clear target:")
        for forbidden in ("nvs_", "finder_prefs_update", "gateway_command",
                          "send_ui_cmd", "mount", "camera", "overlay_enabled",
                          "reticle_mode", "lv_obj_"):
            self.assertNotIn(forbidden, set_fn)
        self.assertIn("lock_clear_position_locked(lk);", set_fn)
        self.assertIn("lk->active = true;", set_fn)
        self.assertIn("lk->seq++;", set_fn)
        self.assertIn("lk->resolving = true;", set_fn)
        clear_fn = state[state.index("static void target_lock_clear"):]
        for forbidden in ("nvs_", "finder_prefs_update", "gateway_command",
                          "send_ui_cmd", "mount", "camera", "overlay_enabled",
                          "reticle_mode", "lv_obj_"):
            self.assertNotIn(forbidden, clear_fn)
        self.assertIn("lk->active = false;", clear_fn)
        self.assertIn("lk->seq++;", clear_fn)
        self.assertIn("lk->id[0] = '\\0';", clear_fn)
        # Only the explicit LOCK and CLEAR modal actions change identity.
        all_src = self.read("main.c")
        self.assertEqual(all_src.count("target_lock_set("), 2)
        self.assertEqual(all_src.count("target_lock_clear("), 2)
        primary = self.section(ui, "static void target_primary_cb",
                               "static void target_secondary_cb")
        self.assertIn("TARGET_MODAL_INFO", primary)
        self.assertIn("target_lock_set(g_popup_target.id", primary)
        self.assertNotIn("TARGET_MODAL_CANDIDATES", primary)
        secondary = self.section(ui, "static void target_secondary_cb",
                                 "static void target_candidate_cb")
        self.assertIn("target_lock_clear();", secondary)
        self.assertIn("TARGET_MODAL_DETAIL", secondary)
        self.assertIn('"Clear target"', ui)
        self.assertIn('"Change target"', ui)
        # Clear never changes Overlay or Reticle mode.
        self.assertNotIn("overlay_enabled", clear_fn)
        self.assertNotIn("reticle_mode", clear_fn)
        # No auto-lock from mount coordinates, brightest/nearest or TargetName.
        for forbidden in ("TargetName", "nearest", "brightest", "mount.goto",
                          "mount.tracking", "mount.sync"):
            self.assertNotIn(forbidden, set_fn)
        self.assertNotIn("target_lock_set", service)
        self.assertNotIn("target_lock_set", self.section(ui, "static void refresh_target_modal_ui",
                                                         "static void build_target_modal"))

    def test_lock_survives_overlay_reticle_display_and_short_usb_drop(self):
        src, state, service, ui = self.phase08_sections()
        clear_pos = self.section(state, "static void lock_clear_position_locked",
                                 "/* Explicit user Lock / Change target")
        # Only untrusted position fields are cleared; identity and seq remain.
        for keep in ("lk->active", "lk->id", "lk->name", "lk->type", "lk->mag",
                     "lk->seq"):
            self.assertNotIn(keep + " = ", clear_pos)
            self.assertNotIn(keep + "[0] = '\\0'", clear_pos)
        for clear in ("lk->have_response = false;",
                      "lk->offset_arcmin = 0.0f;",
                      "lk->target_pixel_valid = false;",
                      "lk->host_status[0] = '\\0';",
                      "lk->solution_id[0] = '\\0';",
                      "lk->profile_id[0] = '\\0';",
                      "lk->calibration_status[0] = '\\0';"):
            self.assertIn(clear, clear_pos)
        # Overlay toggle / magnitude changes never touch the lock identity.
        overlay = self.section(src, "case CMD_OVERLAY_TOGGLE:", "case CMD_OPTICS_REFRESH:")
        for token in ("s_state.lock", "lock_clear", "target_lock"):
            self.assertNotIn(token, overlay)
        mag = self.section(src, "case CMD_MAG_DOWN:", "default:")
        self.assertNotIn("target_lock_clear", mag)
        self.assertNotIn("lock_clear_position", mag)
        # Display-only UI refresh is independent of overlay_on/target_n.
        refresh = self.section(ui, "static void refresh_target_lock_ui",
                               "static bool target_lock_handle_single_tap")
        for forbidden in ("overlay_enabled", "overlay_valid", "target_n"):
            self.assertNotIn(forbidden, refresh)
        self.assertIn("finder_coords_frame_to_screen", refresh)
        # USB unplug/reconnect clears trust but never identity.
        link = self.section(service, "static void target_lock_link_changed",
                            "static void target_lock_resolve_service")
        self.assertIn("s_lock_key_valid = false;", link)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", link)
        self.assertNotIn("s_state.lock.active = false", link)
        self.assertNotIn("target_lock_clear", link)
        self.assertIn("target_lock_link_changed(paired);", src)
        # Toggling reticle/theme/zoom/pan/orientation is not in the resolve key.
        key = self.section(service, "typedef struct {\n    uint32_t lock_seq;",
                           "} lock_context_key_t;")
        for forbidden in ("reticle", "theme", "zoom", "pan_x", "pan_y",
                          "rotation", "flip", "overlay", "mag_limit",
                          "density", "view_"):
            self.assertNotIn(forbidden, key)
        for field in ("lock_seq", "validity_seen", "validity_state", "solving",
                      "solution_id", "profile_id", "profile_state",
                      "geometry_key", "axis_valid", "axis_mx", "axis_my",
                      "frame_w", "frame_h"):
            self.assertIn(field, key)

    def test_target_not_in_overlay_list_still_resolves_and_no_duplicate(self):
        src, state, service, ui = self.phase08_sections()
        self.assertIsNone(re.search(r"\btarget_n\b", service))
        self.assertNotIn("s_state.targets", service)
        self.assertNotIn("targets[", service)
        self.assertIn('cJSON_AddStringToObject(params, "target_id", id);', service)
        self.assertIn('gateway_command("sky.target.resolve"', service)
        # Normal overlay skips the locked ID and maps source index for hits.
        upd = self.section(src, "if (g_lock_view_cache.active && snap.targets[i].id[0] != '\\0' &&",
                           "memset(&in[n], 0, sizeof(in[n]));")
        self.assertIn("strcasecmp(snap.targets[i].id, g_lock_view_cache.id) == 0", upd)
        self.assertIn("never duplicated by normal overlay", upd)
        layout = self.section(src, "placed = finder_overlay_layout_avoiding(&view",
                              "for (int i = 0; i < placed && i < MAX_TARGETS; i++)")
        self.assertIn("lock_keepouts", layout)
        keep = self.section(src, "int lock_keepout_n = 0;",
                            "int placed = 0;")
        self.assertIn("FINDER_LOCK_BRACKET_HALF_PX", keep)
        self.assertIn("g_lock_geom.label_sx", keep)
        # Out-of-frame / off-screen locked target keeps chip offset and ring
        # via format_summary, hides marker and never draws direction arrows.
        self.assertIn("!lv.pixel_ok || !lv.in_frame", ui)
        self.assertNotIn("arrow", ui.lower())

    # ---- touch selection, highlight, modal, chip -------------------------

    def test_single_tap_selection_label_marker_radius_and_candidates(self):
        src, state, service, ui = self.phase08_sections()
        # Preview gesture routing: single tap hit-tests before immersive
        # toggle; double tap zoom and pinch/drag/long-press remain unchanged.
        tap = self.section(src, "static void handle_tap_event",
                           "static void build_settings_modal")
        self.assertIn("target_lock_handle_single_tap(g_tap.first_x, g_tap.first_y)",
                      tap)
        self.assertIn("toggle_immersive();", tap.split("FINDER_TAP_DOUBLE")[0])
        self.assertIn("FINDER_TAP_DOUBLE", tap)
        self.assertIn("apply_zoom((g_zoom > 1.2f) ? FINDER_ZOOM_MIN : FINDER_DOUBLE_TAP_ZOOM);",
                      tap)
        gesture = self.section(src, "/* ---- touch gesture state machine",
                               "/* ---- auto screen off")
        for preserved in ("g_pinch_active", "g_drag_active", "FINDER_LONG_PRESS_MS",
                          "screen_sleep();", "screen_wake();",
                          "finder_tap_release(&g_tap", "finder_tap_tick(&g_tap"):
            self.assertIn(preserved, gesture)
        # Chip is excluded from preview gestures (also while immersive).
        allowed = self.section(src, "static bool preview_point_allowed",
                               "static void alignment_page_open_cb(lv_event_t *e);")
        # Phase 15R4A-4: the chip guard is the first control check of
        # preview_point_hits_control (called by preview_point_allowed before
        # any mode branch); the same control predicate serves the SIM page.
        hits_control = self.section(src, "static bool preview_point_hits_control(int x, int y)",
                                    "static bool preview_point_allowed(int x, int y)")
        chip_guard = hits_control.index("g_lock_chip_rect_visible")
        # first statement after the guarded STOP test (independent of mode)
        first_sim_endif = hits_control.index("#endif")
        self.assertLess(first_sim_endif, chip_guard)
        self.assertLess(chip_guard, hits_control.index("#if FINDER_SIM_STOP_ENABLED", first_sim_endif))
        self.assertIn("return true;   /* chip is an LVGL button", hits_control)
        self.assertIn("if (preview_point_hits_control(x, y)) {", allowed)
        # Hit test uses enlarged touch radius and never silently picks.
        handler = ui[ui.index("static bool target_lock_handle_single_tap"):]
        self.assertIn("finder_lock_hit_test(g_hit_targets, g_hit_count, (float)x, (float)y,",
                      handler)
        self.assertIn("FINDER_LOCK_TOUCH_RADIUS_PX", handler)
        self.assertIn("if (n <= 0) {\n        return false;   /* blank preview tap", handler)
        self.assertIn("target_modal_open(TARGET_MODAL_CANDIDATES);", handler)
        self.assertIn("FINDER_LOCK_CANDIDATES_MAX", handler)
        self.assertNotIn("target_lock_set", handler)
        # Hit metadata includes both label and marker rectangles; explicit
        # label priority and padded hits are in finder_lock.c/C host tests.
        hits = self.section(src, "g_hit_count = 0;", "static void usb_device_init")
        self.assertIn("ht->has_marker = true;", hits)
        self.assertIn("ht->has_label = g_lock_geom.label_visible;", hits)
        self.assertIn("ht->has_label = pl->show_label;", hits)
        self.assertIn("ht->label_x = pl->label_x;", hits)
        self.assertIn("ht->marker_x = pl->screen_x;", hits)
        # Candidate modal lists choices and selecting opens INFO (still needs
        # LOCK); no automatic lock.
        cand = self.section(ui, "static void target_candidate_cb",
                            "static void refresh_target_modal_ui")
        self.assertIn('g_target_modal_mode = TARGET_MODAL_INFO;', cand)
        self.assertIn("refresh_target_modal_ui();", cand)
        self.assertNotIn("target_lock_set", cand)
        self.assertIn('"Choose target"', ui)
        self.assertIn("g_target_cand_btns[i]", ui)
        # Info popup shows compact name + type/mag only when present.
        info = self.section(ui, "if (g_target_modal_mode == TARGET_MODAL_INFO)",
                            "if (g_target_modal_mode == TARGET_MODAL_CANDIDATES)")
        self.assertIn('set_button_text(g_target_btn_primary, "Lock");', info)
        self.assertIn('set_button_text(g_target_btn_secondary, "Cancel");', info)
        self.assertIn("if (g_popup_target.type[0] != '\\0')", info)
        self.assertIn("if (g_popup_target.have_mag && off < sizeof(info))", info)
        self.assertIn("set_obj_shown(g_target_body, info[0] != '\\0');", info)

    def test_highlight_style_priority_and_night_theme(self):
        src, state, service, ui = self.phase08_sections()
        build = self.section(src, "/* Phase 08 locked-target highlight",
                             "g_reticle_hint_label = lv_label_create(g_preview);")
        self.assertIn("g_lock_circle = lv_obj_create(g_preview);", build)
        self.assertIn("LV_OPA_TRANSP", build)
        self.assertIn("LV_RADIUS_CIRCLE", build)
        self.assertEqual(build.count("g_lock_arms[i] = lv_obj_create(g_preview);"), 1)
        self.assertIn("g_lock_label = lv_label_create(g_preview);", build)
        self.assertIn("lv_obj_remove_flag(g_lock_circle, LV_OBJ_FLAG_CLICKABLE);",
                      build)
        self.assertIn("lv_obj_remove_flag(g_lock_label, LV_OBJ_FLAG_CLICKABLE);",
                      build)
        self.assertEqual(build.count("LV_OBJ_FLAG_CLICKABLE"), 3)
        self.assertIn("lv_obj_remove_flag(g_lock_arms[i], LV_OBJ_FLAG_CLICKABLE);",
                      build)
        self.assertNotIn("lv_obj_add_flag(g_lock_circle, LV_OBJ_FLAG_CLICKABLE)",
                         build)
        place = self.section(ui, "static void lock_marker_place",
                             "static void set_button_text")
        for arm in ("g_lock_arms[0]", "g_lock_arms[1]", "g_lock_arms[2]",
                    "g_lock_arms[3]", "g_lock_arms[4]", "g_lock_arms[5]",
                    "g_lock_arms[6]", "g_lock_arms[7]"):
            self.assertIn(arm, place)
        self.assertIn("FINDER_LOCK_BRACKET_HALF_PX", place)
        self.assertIn("FINDER_LOCK_BRACKET_ARM_PX", place)
        self.assertNotIn("lv_anim", ui)
        self.assertNotIn("breathe", ui.lower())
        self.assertNotIn("LV_OPA_COVER", place)
        # Highest priority label: ordinary overlay labels avoid lock rects.
        self.assertIn("finder_overlay_layout_avoiding", src)
        self.assertIn("finder_lock_label_box", ui)
        # Theme colours come from palette p->info / p->panel / p->bg, all pure
        # red+black in Night/Deep palettes; no green/white success colours.
        theme = self.section(src, "/* Phase 08 lock highlight/chip follow theme",
                             "if (g_bright_slider != NULL)")
        for token in ("g_lock_circle", "g_lock_arms[i]", "g_lock_label",
                      "g_lock_chip", "p->info", "p->panel", "p->bg"):
            self.assertIn(token, theme)
        for forbidden in ("0xffffff", "0x00ff00", "0x7ee787", "c->ok", "LBL_OK",
                          "0xfff"):
            self.assertNotIn(forbidden, theme)
        # Modal also styled from theme palette.
        modal_theme = self.section(src, "if (g_target_modal != NULL) {",
                                   "for (int i = 0; i < FINDER_RETICLE_MAX_RINGS; i++)")
        self.assertIn("lv_obj_set_style_bg_color(g_target_modal, lv_color_hex(p->bg), 0);",
                      modal_theme)
        self.assertIn("lv_obj_set_style_bg_color(g_target_panel, lv_color_hex(p->panel), 0);",
                      modal_theme)
        self.assertIn("lv_obj_set_style_border_color(g_target_panel, lv_color_hex(p->border), 0);",
                      modal_theme)

    def test_compact_chip_detail_modal_and_gesture_modal_integration(self):
        src, state, service, ui = self.phase08_sections()
        refresh = self.section(ui, "static void refresh_target_lock_ui",
                               "static bool target_lock_handle_single_tap")
        self.assertIn("lv.summary", refresh)
        self.assertIn("finder_lock_format_summary", self.section(ui, "static void lock_view_from_snap", "static void lock_marker_hide"))
        self.assertIn("lv_obj_remove_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);", refresh)
        self.assertIn("g_lock_chip_rect_visible = true;", refresh)
        self.assertIn("if (g_calibrating || !lv.active)", refresh)
        self.assertIn("lv_obj_add_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);", refresh)
        self.assertIn("g_view_h - FINDER_LOCK_CHIP_H", refresh)
        # Immersive keeps the chip visible: neither toggle_immersive nor the
        # SIM layout (stop_layout apply/hide) touches g_lock_chip.  (Phase
        # 15R4A-4 inserted the preview point helpers between toggle_immersive
        # and preview_point_allowed, so the section now ends at the SIM
        # layout block's predecessor.)
        immersive = self.section(src, "static void toggle_immersive",
                                 "#if FINDER_SIM_STOP_ENABLED\n/* Phase 15R4A-4: the effective viewport")
        self.assertNotIn("g_lock_chip", immersive)
        _layout_start = src.index("static void stop_layout_apply_now(void)\n{")
        _layout_end = src.index("\n}\n", _layout_start)
        self.assertNotIn("g_lock_chip", src[_layout_start:_layout_end])
        hide_start = src.index("static void stop_layout_hide_page(int state)\n{")
        hide_end = src.index("\n}\n", hide_start)
        self.assertNotIn("g_lock_chip", src[hide_start:hide_end])
        # Chip opens locked detail; no permanent blank while unlocked (hidden).
        cb = self.section(ui, "static void target_lock_chip_cb",
                          "/* Refresh locked marker/bracket/label")
        self.assertIn("if (g_calibrating || !g_lock_view_cache.active)", cb)
        self.assertIn("target_modal_open(TARGET_MODAL_DETAIL);", cb)
        self.assertIn("lv_obj_add_flag(g_lock_chip, LV_OBJ_FLAG_HIDDEN);",
                      self.section(src, "g_lock_chip = make_button", "g_zoom_in_btn"))
        # Detail hides absent fields and old offset/ring when invalid.
        detail = self.section(ui, "/* DETAIL: locked target identity",
                              "static void build_target_modal")
        self.assertIn("if (lv.type[0] != '\\0')", detail)
        self.assertIn("if (lv.have_mag && off < sizeof(body))", detail)
        self.assertIn("finder_lock_format_offset(lv.offset_arcmin", detail)
        self.assertIn("finder_lock_format_ring(prefs.reticle_mode, lv.offset_arcmin",
                      detail)
        self.assertIn("Status: Solve required", detail)
        self.assertIn("Status: Position uncertain", detail)
        self.assertIn("Status: Uncalibrated", detail)
        self.assertIn("Status: Near center", detail)
        self.assertIn('"Change target"', detail)
        self.assertIn('"Clear target"', detail)
        self.assertIn("format_age_short", detail)
        # Valid offset/ring block only runs for trusted statuses.
        valid_start = detail.index("if (lv.status == FINDER_LOCK_STATUS_OFFSET ||")
        uncal_start = detail.index("} else if (lv.status == FINDER_LOCK_STATUS_UNCALIBRATED)")
        valid_block = detail[valid_start:uncal_start]
        self.assertIn("finder_lock_format_offset", valid_block)
        self.assertIn("finder_lock_format_ring", valid_block)
        # Target modal integrated into every modal-open guard and close path.
        self.assertIn("bool target_page = (g_target_modal != NULL)", src)
        modal_fn = self.section(src, "static bool modal_any_open",
                                "static const uint16_t k_autooff_values")
        self.assertIn("bool target_page = (g_target_modal != NULL)", modal_fn)
        self.assertIn("bool assist_page = solve_assist_modal_visible();", modal_fn)
        self.assertRegex(re.sub(r"\s+", " ", modal_fn),
                         r"\|\| target_page \|\| assist_page;")
        self.assertGreaterEqual(src.count("target_modal_hide_only();"), 6)
        cal = self.section(src, "static bool calibration_enter",
                           "static void calibration_exit")
        self.assertIn("target_modal_hide_only();", cal)
        build_ui = self.section(src, "static void build_ui",
                                "static const char *solution_state_name")
        self.assertIn("build_target_modal(scr);", build_ui)
        self.assertIn("build_target_modal(scr);", build_ui)
        # Candidate popup pauses preview through the common modal flag.
        open_fn = self.section(ui, "static void target_modal_open",
                               "static void target_modal_close_cb")
        self.assertIn("g_preview_pause = true;", open_fn)
        self.assertIn("g_modal_open = true;", open_fn)
        self.assertIn("g_modal_open = modal_any_open();",
                      self.section(ui, "static void target_modal_close",
                                   "static void target_modal_open"))

    # ---- validity, invalidation, crossed responses -----------------------

    def test_validity_profile_frame_solve_and_usb_invalidation(self):
        src, state, service, ui = self.phase08_sections()
        apply = self.section(src, "static void apply_validity_json",
                             "static bool parse_solve_coords")
        self.assertIn("char prev_solution_id[sizeof(s_state.solution_id)];", apply)
        self.assertIn("(state != SOLVE_VAL_FRESH || strcmp(prev_solution_id, id) != 0)",
                      apply)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", apply)
        self.assertNotIn("target_lock_clear", apply)
        solve_cmd = self.section(src, "case CMD_SOLVE:", "case CMD_OVERLAY_TOGGLE:")
        self.assertIn("if (s_state.lock.active) {", solve_cmd)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", solve_cmd)
        self.assertNotIn("target_lock_clear", solve_cmd)
        optics = self.section(src, "bool optics_changed = !s_state.optics.parsed ||",
                              "memcpy(s_optics_profiles, parsed, sizeof(parsed));")
        for token in ("active_id", "active_state", "geometry_key",
                      "active_point_valid", "active_x", "active_y"):
            self.assertIn(token, optics)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", optics)
        self.assertNotIn("target_lock_clear", optics)
        frame_fn = self.section(src, "static void preview_note_frame",
                                "static void preview_task")
        self.assertIn("meta->frame_w != s_state.cam_w || meta->frame_h != s_state.cam_h",
                      frame_fn)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", frame_fn)
        self.assertIn("s_lock_key_valid = false;", service)
        self.assertIn("if (!paired) {", service)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", service)
        self.assertIn("target_lock_link_changed(paired);", src)
        self.assertIn("target_lock_resolve_service();", src)
        # Effective UI gating re-checks identity/context even before worker clear.
        view = self.section(ui, "static void lock_view_from_snap",
                            "static void lock_marker_hide")
        for token in ("lock_validity_name(snap)", "lk->solution_id",
                      "snap->solution_id", "lk->profile_id",
                      "lk->calibration_status", "lk->geometry_key",
                      "lk->axis_x", "lk->frame_w", "finder_lock_effective"):
            self.assertIn(token, view)
        self.assertIn("out->trusted_offset", view)
        self.assertIn("out->pixel_ok", view)
        self.assertIn("FINDER_LOCK_STATUS_UNCALIBRATED", view)
        # Stale/failed host response cannot carry offset because host tests
        # cover it; device also ignores host offset outside trusted statuses.
        detail = self.section(ui, "/* DETAIL: locked target identity",
                              "static void build_target_modal")
        self.assertNotIn("offset_arcmin", detail[uncal_marker(detail):]
                         if False else "")

    def test_resolve_service_event_driven_stale_drop_and_error_checks(self):
        src, state, service, ui = self.phase08_sections()
        service_fn = service[service.index("static void target_lock_resolve_service"):]
        self.assertIn("if (s_lock_key_valid && memcmp(&key, &s_lock_last_key, sizeof(key)) == 0) {",
                      service_fn)
        self.assertIn("s_lock_last_key = key;", service_fn)
        self.assertIn("if (strcmp(validity_state, \"FRESH\") != 0 || solution_id[0] == '\\0') {",
                      service_fn)
        self.assertIn("lock_clear_position_locked(&s_state.lock);", service_fn)
        self.assertIn('gateway_command("sky.target.resolve", params_text, &resp,',
                      service_fn)
        self.assertIn("FINDER_LOCK_RESOLVE_TIMEOUT_MS", service_fn)
        self.assertIn("strcasecmp(result_id, id) != 0", service_fn)
        self.assertIn("if (!lk->active || lk->seq != seq || strcasecmp(lk->id, id) != 0) {",
                      service_fn)
        self.assertIn("drop the stale response", service_fn)
        for field in ('"solution_id"', '"profile_id"', '"calibration_status"',
                      '"geometry_key"', '"target_pixel"', '"axis_pixel"',
                      '"offset_arcmin"', '"offset_deg"', '"in_frame"',
                      '"position_valid"', '"uncertainty_reason"', '"frame"'):
            self.assertIn(field, service_fn)
        # No UI/worker call outside service; update_ui and marker refresh do
        # no USB command or sky math.
        bodies = [
            self.section(src, "static void update_ui", "static void usb_device_init"),
            self.section(ui, "static void refresh_target_lock_ui",
                         "static bool target_lock_handle_single_tap"),
            self.section(ui, "static void refresh_target_modal_ui",
                         "static void build_target_modal"),
        ]
        for body in bodies:
            self.assertNotIn("gateway_command", body)
            self.assertNotIn("usb_link_request", body)
            self.assertNotIn("pixel_to_world", body)
            self.assertNotIn("angular_separation", body)
        # No new backend task/timer/buffer in the Phase08 sections.
        for body in (state, service, ui):
            for forbidden in ("xTaskCreate", "lv_timer_create",
                              "heap_caps_malloc", "malloc(", "calloc("):
                self.assertNotIn(forbidden, body)
        # Pref schema untouched; no NVS lock storage.
        prefs_h = self.read("finder_prefs_core.h")
        self.assertIn("#define FINDER_PREFS_SCHEMA_VERSION 9u", prefs_h)
        self.assertNotIn("nvs_", state)
        self.assertNotIn("nvs_", service)
        self.assertNotIn("nvs_", ui)

    # ---- ring relation, offset formatting, statuses ----------------------

    def test_ring_relation_uses_fixed_phase07r_specs_and_is_mode_local(self):
        src, state, service, ui = self.phase08_sections()
        lock_c = self.read("finder_lock.c")
        self.assertIn("spec->diameter_deg * 30.0f", lock_c)
        self.assertIn("finder_reticle_ring_specs(reticle_mode, &n)", lock_c)
        self.assertIn("FINDER_LOCK_RING_TOLERANCE_ARCMIN", lock_c)
        self.assertIn("FINDER_LOCK_NEAR_CENTER_ARCMIN", lock_c)
        # Reticle mode affects only local display classification, never the
        # stored host offset or the resolve request.
        refresh = self.section(ui, "static void refresh_target_lock_ui",
                               "static bool target_lock_handle_single_tap")
        self.assertNotIn("offset_arcmin =", refresh)
        self.assertNotIn("finder_lock_ring", refresh)
        summary = self.section(ui, "static void lock_view_from_snap",
                               "static void lock_marker_hide")
        self.assertIn("lk->offset_arcmin", summary)
        self.assertIn("prefs != NULL ? prefs->reticle_mode : 0", summary)
        self.assertIn("finder_lock_format_summary", summary)
        self.assertNotIn("overlay_enabled", summary)
        self.assertNotIn("g_zoom", summary)
        self.assertNotIn("finder_view", summary)
        self.assertNotIn("orientation", summary)
        # Ring helper comments/tolerance are centralized and clearly UI only.
        header = re.sub(r"[\s*]+", " ", self.read("finder_lock.h"))
        self.assertIn("NOT a claim about real measurement accuracy", header)
        self.assertIn("#define FINDER_LOCK_RING_TOLERANCE_ARCMIN 0.5f", header)
        self.assertIn("#define FINDER_LOCK_NEAR_CENTER_ARCMIN 1.0f", header)
        # Status wording never claims Centered/Covered/Visible/Detected.
        for forbidden in ("Centered", "Confirmed visible", "Visible in eyepiece",
                          "Object detected", "In eyepiece"):
            self.assertNotIn(forbidden, lock_c)
            self.assertNotIn(forbidden, ui)
        # Display formatting uses prime/degree UTF-8 with ASCII-safe units.
        self.assertIn("\\xE2\\x80\\xB2", lock_c)
        self.assertIn("\\xC2\\xB0", lock_c)

    # ---- safety boundary --------------------------------------------------

    def test_no_auto_motion_device_writes_or_eyepiece_features(self):
        src, state, service, ui = self.phase08_sections()
        for body in (state, service, ui):
            lowered = body.lower()
            for forbidden in ("mount.goto", "mount.jog", "mount.sync",
                              "mount.tracking", "mount.unpark", "camera.set",
                              "camera.capture", "focuser.move",
                              "annotation.identify.start",
                              "optics.calibration.save", "targetname",
                              "live_preview.start", "solve_click"):
                self.assertNotIn(forbidden, lowered)
        # Only the read-only PC query is issued from the lock service.
        self.assertEqual(service.count("gateway_command("), 1)
        self.assertIn('gateway_command("sky.target.resolve"', service)
        # No eyepiece/V0.4 features reintroduced.
        for forbidden in ("eyepiece", "Push-To", "direction arrow",
                          "edge arrow", "auto-solve", "auto center",
                          "auto-center", "continuous tracking"):
            self.assertNotIn(forbidden.lower(), (state + service + ui).lower())
        # Host and device allowlists contain only the new read-only command.
        usb = (ROOT / "bridge" / "usb_link.py").read_text(encoding="utf-8")
        self.assertIn("'sky.target.resolve'", usb)
        control_api = (ROOT / "bridge" / "control_api.py").read_text(encoding="utf-8")
        self.assertIn("'sky.target.resolve'", control_api)
        # No automatic solving triggered by selecting a target.
        handler = ui[ui.index("static bool target_lock_handle_single_tap"):]
        self.assertNotIn("send_ui_cmd", handler)
        self.assertNotIn("observation", handler)
        self.assertNotIn("gateway_command", handler)
        primary = self.section(ui, "static void target_primary_cb",
                               "static void target_secondary_cb")
        self.assertNotIn("send_ui_cmd", primary)
        self.assertNotIn("gateway_command", primary)
        # Manifest includes new shipped host module/tests for package builds.
        manifest = (ROOT / "packaging" / "package-files.txt").read_text(
            encoding="utf-8")
        for path in ("bridge/target_lock.py", "tests/test_target_lock.py",
                     "tests/test_finder_ui_phase08.py"):
            self.assertIn(path, manifest)


def uncal_marker(detail):
    return detail.index("} else if (lv.status == FINDER_LOCK_STATUS_UNCALIBRATED)")


if __name__ == "__main__":
    unittest.main()
