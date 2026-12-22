#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TouchUI for SharpCap — native Tkinter control console (core MVP).

This is an optional Windows-local desktop client for the existing Control
Gateway.  It uses only the Python standard library (tkinter, urllib, json) and
talks to the loopback Gateway at ``127.0.0.1:<port>`` with the same full
credential already stored under ``%LOCALAPPDATA%\\PocketHC\\token``.  The
credential stays in memory, is never placed in URLs, and is never logged.

The native window is designed as a fully dark-first desktop surface: its
content uses a dark palette and, on Windows, the title bar is asked to use
dark mode through DWM.  Device safety is owned by the existing Gateway and
SharpCap adapter: this client only sends explicit user actions and mirrors the
guard rails of the browser console:
  * Tracking changes only after an explicit confirmation;
  * GoTo is explicit, requires Tracking, keeps the backend 30° altitude/site
    gates, refreshes dynamic solar-system targets before sending, and pending
    GoTo requests are invalidated by Stop;
  * hold-to-move jog sends start on press, heartbeats while held, and stops on
    release, pointer leave, window deactivate/close or the Stop button; Stop
    bypasses ordinary admission and never queues behind status polling;
  * stop confirmation is evidence-based — an unconfirmed stop is never shown
    as stopped;
  * Save view and Raw capture switch OutputFormat to PNG/FITS when needed;
    video recording switches to SER/AVI when needed, shows SharpCap readback,
    supports cancelling an active raw still and never claims an unconfirmed
    stop; external SharpCap recordings are shown as active and stoppable;
  * capture format controls write only explicit Binning/ColourSpace/
    OutputFormat selections and warn when Binning changes SharpCap's capture
    area;
  * the electric focuser card only reads SharpCap's selected focuser and
    sends explicit absolute Move (plus step/stop) commands; it never selects,
    connects or disconnects a focuser, refuses unsafe/unavailable devices,
    shows pending/unconfirmed moves and a slow-response warning without ever
    claiming an unconfirmed stop;
  * plate solving is explicit and never syncs or moves the mount; Solve & sync
    asks for themed confirmation, requires Tracking, sends the solved
    RA/Dec/epoch to mount.sync and never toggles Tracking;
  * SharpCap Deep Sky Annotation opens only after an explicit click and a
    fresh solve, uses nearby plate-solve mode, polls its mapping state and
    closes only through the explicit toggle.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.launcher_theme import (  # noqa: E402
    Theme, enable_dpi_awareness,
    WINDOW_WIDTH, WINDOW_HEIGHT, WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT,
)


# ---------------------------------------------------------------------------
# Themes (kept close to the /control CSS tokens)
# ---------------------------------------------------------------------------

THEMES = {
    'dark': {
        'bg': '#070b12', 'panel': '#0d1520', 'panel2': '#111c2a',
        'header': '#101c2c', 'line': '#223247', 'text': '#e6eef8',
        'muted': '#8ba1b8', 'accent': '#79d7ff', 'ok': '#7ee2a8',
        'warn': '#ffd166', 'danger': '#ff7373', 'input': '#09111b',
        'button': '#0b1521', 'button_active': '#17283b', 'track': '#1b2a3c',
        'select': '#1f3b55', 'capture_bg': '#104864', 'capture_fg': '#eaf8ff',
        'stop_bg': '#aa232d', 'stop_fg': '#ffffff', 'disabled_bg': '#111a26',
        'disabled_fg': '#536579',
    },
    'red': {
        'bg': '#030000', 'panel': '#0a0202', 'panel2': '#130404',
        'header': '#0b0202', 'line': '#3b1010', 'text': '#d98a8a',
        'muted': '#9c5656', 'accent': '#ff6b6b', 'ok': '#d98a8a',
        'warn': '#e28866', 'danger': '#ff5c5c', 'input': '#070101',
        'button': '#100303', 'button_active': '#260808', 'track': '#2a0808',
        'select': '#3a0d0d', 'capture_bg': '#6e1919', 'capture_fg': '#ffe8e8',
        'stop_bg': '#a51d1d', 'stop_fg': '#ffdada', 'disabled_bg': '#120404',
        'disabled_fg': '#612a2a',
    },
    'deep-red': {
        'bg': '#080000', 'panel': '#130303', 'panel2': '#1b0505',
        'header': '#120202', 'line': '#421010', 'text': '#d45a50',
        'muted': '#a0443d', 'accent': '#f06a58', 'ok': '#b85a50',
        'warn': '#d17058', 'danger': '#ff6258', 'input': '#0d0101',
        'button': '#1a0404', 'button_active': '#2c0807', 'track': '#330909',
        'select': '#3a0d0d', 'capture_bg': '#7e2a22', 'capture_fg': '#ffe7e2',
        'stop_bg': '#ff6258', 'stop_fg': '#180000', 'disabled_bg': '#160404',
        'disabled_fg': '#67302d',
    },
    'light': {
        'bg': '#eef4fa', 'panel': '#ffffff', 'panel2': '#f5f9fd',
        'header': '#ffffff', 'line': '#c7d6e6', 'text': '#122033',
        'muted': '#5a6c80', 'accent': '#0a6f9e', 'ok': '#137a4b',
        'warn': '#946200', 'danger': '#b4232a', 'input': '#f8fbfe',
        'button': '#f1f6fb', 'button_active': '#e2edf8', 'track': '#d4e0ec',
        'select': '#cfe4f4', 'capture_bg': '#0a6f9e', 'capture_fg': '#ffffff',
        'stop_bg': '#b4232a', 'stop_fg': '#ffffff', 'disabled_bg': '#e7eef5',
        'disabled_fg': '#8798aa',
    },
}
THEME_ORDER = ('dark', 'red', 'deep-red', 'light')

# ---------------------------------------------------------------------------
# Localization (source strings are English; zh-CN / zh-TW are complete tables)
# ---------------------------------------------------------------------------

EN = {
    'window_title': 'TouchUI for SharpCap — Native Console',
    'ui': 'UI',
    'connected': 'Connected',
    'disconnected': 'Disconnected',
    'auth_failed': 'Authentication failed; check the local credential',
    'gateway_unreachable_msg': 'Cannot reach the local Gateway',
    'request_timeout': 'Request timed out',
    'stop_mount': 'Stop mount',
    'stop_center': 'Stop',
    'save_view': 'Save view',
    'save_view_busy': 'Saving…',
    'raw_capture': 'Raw capture',
    'raw_capture_busy': 'Capturing…',
    'theme': 'Night',
    'theme_dark': 'Dark',
    'theme_red': 'Red night',
    'theme_deep_red': 'Deep-red night',
    'theme_light': 'Light',
    'camera': 'Camera',
    'select_camera': 'Camera',
    'switch_camera': 'Switch camera',
    'camera_switched': 'Camera switched: {name}',
    'camera_switch_failed': 'Camera switch failed: {message}',
    'camera_switch_confirm_title': 'Switch camera?',
    'camera_switch_confirm_msg': 'Switch SharpCap to {name}? Any active capture must be stopped first.',
    'camera_not_open': 'No camera is open in SharpCap',
    'no_cameras': 'No cameras reported by SharpCap',
    'camera_state_open': 'Open',
    'camera_state_closed': 'Not open',
    'camera_state_disconnected': 'Disconnected',
    'exposure': 'Exposure',
    'gain': 'Gain',
    'pending_value': 'Pending: {value}',
    'apply_exposure': 'Apply exposure',
    'apply_gain': 'Apply gain',
    'unavailable': 'Unavailable',
    'param_applied': '{label} set to {value}',
    'param_failed': '{label} failed: {message}',
    'mount': 'Mount',
    'no_mount': 'No mount selected in SharpCap',
    'mount_not_allowed': 'The selected mount is not a supported connected ASCOM / ASCOM Alpaca mount',
    'tracking_unavailable': 'Tracking unavailable',
    'tracking_on': 'Tracking on',
    'tracking_off': 'Tracking off',
    'tracking_enable': 'Enable Tracking',
    'tracking_disable': 'Disable Tracking',
    'tracking_confirm_enable_title': 'Enable Tracking?',
    'tracking_confirm_enable_msg': '{mount}\n\nGoTo and Sync require Tracking=true.\nThis explicitly changes mount Tracking; TouchUI never does it automatically.',
    'tracking_confirm_disable_title': 'Disable Tracking?',
    'tracking_confirm_disable_msg': '{mount}\n\nGoTo and Sync will be refused while Tracking=false.\nThis explicitly changes mount Tracking; TouchUI never does it automatically.',
    'tracking_enabled_notice': 'Tracking enabled',
    'tracking_disabled_notice': 'Tracking disabled',
    'tracking_failed': 'Tracking change failed: {message}',
    'tracking_busy_notice': 'Mount is moving; stop it before changing Tracking',
    'mount_moving_stop_first': 'Mount is moving; stop it first',
    'rate': 'Rate',
    'no_rates': 'No jog rates available',
    'jog_hint': 'Hold a direction button to move; release to stop',
    'jog_starting': 'Starting movement…',
    'jog_moving': 'Moving {arrow} · {rate} °/s',
    'jog_releasing': 'Stopping…',
    'jog_failed': 'Cannot move: {message}',
    'jog_lost': 'Movement lease ended: {message}',
    'stop_requested': 'Stop requested…',
    'stop_confirmed': 'Stop confirmed',
    'stop_unconfirmed': 'Stop unconfirmed — check the mount state',
    'stop_idle': 'Mount is not moving',
    'stop_failed': 'Stop failed: {message}',
    'catalog': 'Catalog',
    'search_placeholder': 'Name or designation (for example M42 or NGC 7000)',
    'search': 'Search',
    'kind_all': 'All',
    'kind_messier': 'Messier',
    'kind_deep_sky': 'Deep sky',
    'kind_star': 'Stars',
    'kind_solar': 'Solar',
    'catalog_empty': 'No matching targets',
    'catalog_failed': 'Catalog query failed: {message}',
    'goto_target': 'GoTo selected target',
    'goto_need_target': 'Select a target first',
    'goto_tracking_required': 'Enable Tracking before GoTo',
    'goto_in_progress': 'A GoTo is already in progress',
    'goto_mount_unavailable': 'Mount is not available for GoTo',
    'goto_confirm_title': 'GoTo target?',
    'goto_confirm_msg': '{target}\n\nRA {ra}h · Dec {dec}°\nSharpCap will slew the mount only after this explicit request.',
    'goto_starting': 'GoTo {target}: starting…',
    'goto_running': 'GoTo {target}: {state}',
    'goto_succeeded': 'GoTo complete',
    'goto_failed': 'GoTo failed: {message}',
    'goto_cancelled': 'GoTo cancelled',
    'goto_dynamic_refresh_failed': 'Could not refresh the dynamic target coordinates: {message}',
    'goto_below_horizon_hint': 'Target is below the 30° altitude limit; GoTo refused',
    'goto_site_unavailable_hint': 'Mount site or sidereal time is unavailable; GoTo refused',
    'save_viewed': 'Saved the displayed view',
    'save_view_failed': 'Save view failed: {message}',
    'raw_saved': 'Raw capture saved: {path}',
    'raw_started': 'Raw capture started',
    'raw_failed': 'Raw capture failed: {message}',
    'raw_request_failed': 'Raw capture request failed: {message}',
    'format_switched': 'Save format switched to {format}',
    'format_switch_failed': 'Could not switch save format: {message}',
    'no_still_format': 'The camera has no PNG or FITS save format available',
    'confirm_title': 'Confirm',
    'confirm_ok': 'Confirm',
    'cancel': 'Cancel',
    'status_connecting': 'Connecting to the local Gateway…',
    'status_ready': 'Local Gateway ready',
    'status_gateway_down': 'Gateway unavailable — retrying',
    'status_stopped_ok': 'Stop confirmed',
    'status_stopped_unknown': 'Stop not confirmed',
    'catalog_scan_note': 'GoTo still checks the 30° altitude limit.',
    'catalog_refresh_list': 'Refresh list',
    'catalog_altitude': 'Altitude {alt}°',
    'catalog_altitude_blocked': 'Altitude {alt}° · below {min}°',
    'catalog_altitude_unavailable': 'Altitude unavailable',
    'catalog_visibility_unavailable': 'Site data unavailable; list targets disabled',
    'catalog_visibility_below_min': 'Below {min}° cannot be selected',
    'catalog_show_more': 'Show more',
    'catalog_show_more_left': 'Show more ({n} left)',
    'mounted_identity': '{name}',
    'mount_state_line': '{tracking} · {motion} · {epoch} · RA {ra}h Dec {dec}°{park}',
    'tracking_word_on': 'Tracking',
    'tracking_word_off': 'Not tracking',
    'moving_word': 'Moving',
    'still_word': 'Still',
    'park_word': ' · Parked',
    'solve_card': 'Solve & annotation',
    'deep_sky_annotation': 'Deep-sky annotation',
    'close_annotation': 'Close annotation',
    'solve_and_sync': 'Solve & sync',
    'solve': 'Solve',
    'sharpcap_status_unknown': 'Status unknown',
    'annotation_unavailable': 'Deep-sky annotation unavailable',
    'solve_state_solved': 'Solved',
    'solve_state_unsolved': 'Not solved',
    'annotation_open': 'Annotation open',
    'annotation_closed': 'Annotation closed',
    'solving': 'Solving…',
    'solving_elapsed': 'Solving… {elapsed}s',
    'solve_stars': '{n} stars',
    'solve_describe_line': 'RA {ra}h · Dec {dec}° · {stars}',
    'solve_detail': 'Solution: {describe}',
    'solve_succeeded': 'Solve succeeded',
    'not_solved_msg': 'Not solved: {message}',
    'solve_failed': 'Solve failed: {message}',
    'solve_timeout': 'Solve timed out',
    'solve_busy': 'Wait for the active task to finish or stop capture before solving',
    'solve_camera_required': 'Open a camera in SharpCap before solving',
    'solve_mount_unavailable': 'Mount is not available for Solve & sync',
    'sync_confirm_title': 'Sync mount to these solved coordinates?',
    'sync_confirm_msg': '{label}\n\nTracking must be enabled. Sync only calibrates the mount pointing to these coordinates; it does not slew or change Tracking.',
    'syncing': 'Syncing…',
    'synced': 'Synced: {label}',
    'solve_sync_complete': 'Solve and sync complete',
    'sync_need_tracking': 'Enable Tracking before syncing',
    'sync_failed': 'Sync failed: {hint}',
    'solve_no_coords': 'Solve result has no usable coordinates',
    'annotating_opening': 'Opening annotation…',
    'annotation_opened': 'SharpCap annotation window opened',
    'annotation_requested': 'SharpCap deep-sky annotation requested',
    'annotation_failed': 'Annotation failed: {message}',
    'annotation_closing': 'Closing annotation…',
    'annotation_closed_notice': 'SharpCap deep-sky annotation closed',
    'annotation_closed_note': 'Annotation closed',
    'annotation_close_failed': 'Close annotation failed: {message}',
    'annotation_status_note': 'Annotation: {text}',
    'annotation_not_resolved': 'No solution returned yet',
    'failure_too_far': 'Pointing offset too large; solve and sync first',
    'failure_no_solve_info': 'No plate-solve information; solve first',
    'solve_next_cancelled': 'Stop requested; follow-up action cancelled',
    'solve_solver_unavailable': 'SharpCap reports plate solving is unavailable',
    'binning': 'Binning',
    'colour_space': 'Bit depth / colour space',
    'output_format': 'Save format',
    'format_title': 'Capture format',
    'format_summary': 'Current format: {value}',
    'apply': 'Apply',
    'binning_capture_area_changed': 'Binning changed; SharpCap capture area {area}',
    'colour_set': 'Bit depth set: {value}',
    'colour_set_failed': 'Bit depth change failed: {message}',
    'output_format_set': 'Save format set: {value}',
    'output_format_set_failed': 'Save format change failed: {message}',
    'no_video_format': 'This camera does not offer AVI or SER save formats',
    'capture_card': 'Capture',
    'still_section': 'Still',
    'recording_section': 'Recording',
    'capture_idle': 'Idle',
    'capture_capturing': 'Capturing still',
    'capture_cancelling': 'Cancelling',
    'capture_saved': 'Saved',
    'capture_failed': 'Failed',
    'capture_cancelled': 'Cancelled',
    'rec_idle': 'Idle',
    'rec_starting': 'Starting',
    'rec_start_unconfirmed': 'Start unconfirmed',
    'rec_recording': 'Recording',
    'rec_stopping': 'Stopping',
    'rec_stopped': 'Stopped',
    'rec_failed': 'Failed',
    'capture_summary_recording': 'Recording · {frames} frames',
    'capture_summary_rec_starting': 'Recording · Starting',
    'capture_summary_rec_unconfirmed': 'Recording · Start unconfirmed',
    'capture_summary_rec_stopping': 'Recording · Stopping',
    'capture_note_unknown': 'Format unknown',
    'capture_note_still': '{format} · Raw',
    'capture_note_video': '{format} · Video',
    'capture_note_unsupported': 'Unsupported format; use PNG, FITS, AVI or SER',
    'still_none': 'No capture yet',
    'still_capturing_text': 'Capturing raw frame…',
    'still_cancelling_text': 'Cancelling raw capture…',
    'still_saved_text': 'Raw capture saved: {path} ({size} bytes)',
    'still_failed_text': 'Raw capture failed: {message}',
    'still_cancelled_text': 'Raw capture cancelled; no file saved',
    'record_none': 'Not recording',
    'record_starting_text': 'Starting recording…',
    'record_start_unconfirmed_text': 'Recording start unconfirmed; still waiting for SharpCap readback. You can stop recording.',
    'record_stopping_text': 'Stop requested; waiting for SharpCap confirmation…',
    'record_failed_text': 'Recording failed: {message}',
    'record_stopped_external': 'Stopped SharpCap recording',
    'record_stopped_file': 'Recording stopped · File: {path}',
    'record_native_capturing': 'SharpCap is capturing (started in SharpCap)',
    'record_remaining': 'Recording · {seconds}s left · {frames} frames',
    'record_frames': 'Recording · {frames} frames',
    'record_overdue': 'Past the set duration; check SharpCap',
    'unknown_path': 'Unknown path',
    'unknown_error': 'Unknown error',
    'still_capture_action': 'Capture still',
    'record_duration': 'Max duration (s)',
    'seconds_unit': 's',
    'start_recording': 'Start recording',
    'stop_recording': 'Stop recording',
    'still_reason_format': 'Select PNG or FITS output format before raw capture',
    'record_reason_format': 'Video recording requires AVI or SER output format',
    'record_reason_duration': 'Enter a recording duration from 1 to 3600 seconds',
    'capture_busy_notice': 'A real capture or recording is active; wait for it to finish or stop it first',
    'mount_moving_record_notice': 'Mount is moving; stop it before recording',
    'mount_moving_capture_notice': 'Mount is moving; wait for it to stop before capturing',
    'still_cancel_failed': 'Raw still cancel failed: {message}',
    'recording_started': 'Recording started',
    'recording_requested': 'Recording requested; waiting for SharpCap confirmation…',
    'recording_start_failed': 'Recording start failed: {message}',
    'recording_stopped': 'Recording stopped',
    'recording_stop_failed': 'Recording stop failed: {message}',
    'focuser_card': 'Focuser',
    'focuser_not_selected': 'Not selected',
    'focuser_disconnected_state': 'Disconnected',
    'focuser_status_unknown': 'Status unknown',
    'focuser_moving_to': 'Moving → {position}',
    'focuser_position': 'Position {position}',
    'focuser_movement_unsupported': 'Movement unsupported',
    'focuser_position_value': 'Position: {value}',
    'focuser_temp_value': 'Temp: {value}',
    'focuser_range_value': 'Range: {value}',
    'focuser_reading': 'Reading focuser status…',
    'focuser_read_failed': 'Focuser status read failed: {message}',
    'focuser_unavailable_note': 'No focuser selected in SharpCap.',
    'focuser_unsafe_note': 'This focuser cannot be moved safely.',
    'focuser_reason_disconnected': 'Focuser not connected in SharpCap.',
    'focuser_reason_connection_unknown': 'The focuser connection state cannot be confirmed; movement is disabled.',
    'focuser_reason_relative_only': 'This focuser does not support absolute positioning.',
    'focuser_reason_move_unavailable': 'This focuser does not expose a usable Move method.',
    'focuser_reason_position_unavailable': 'The focuser position cannot be read.',
    'focuser_reason_range_unavailable': 'The focuser travel range cannot be read.',
    'focuser_reason_motion_unavailable': 'The focuser motion state cannot be read.',
    'focuser_no_stop_note': 'No stop method exposed by the driver.',
    'focuser_move_unconfirmed_note': 'Last move not confirmed at target.',
    'focuser_stop_unconfirmed_note': 'Focuser stop unconfirmed; check and retry.',
    'focuser_slow_note': 'Focuser move is waiting for SharpCap; stop waits if the driver is blocked.',
    'focuser_partial_errors': 'Some focuser properties could not be read.',
    'focuser_target_label': 'Target',
    'focuser_step_label': 'Step',
    'focuser_steps_unit': 'steps',
    'focuser_move': 'Move',
    'focuser_step_minus': '− Step',
    'focuser_step_plus': '＋ Step',
    'focuser_stop': 'Stop focuser',
    'focuser_no_focuser': 'No electric focuser selected',
    'focuser_disconnected_error': 'Focuser is not connected',
    'focuser_connection_unknown_error': 'Focuser connection state cannot be confirmed',
    'focuser_out_of_range': 'Target position is outside the focuser range',
    'focuser_target_invalid': 'Target position must be a whole step value',
    'focuser_step_invalid': 'Focuser step must be a positive whole number',
    'focuser_relative_error': 'This focuser does not support absolute movement',
    'focuser_unsupported_error': 'This focuser does not support that operation',
    'focuser_busy_error': 'The focuser is moving or another operation is active',
    'focuser_changed_error': 'Focuser changed; confirm its position again',
    'focuser_move_failed_device': 'device reported a move failure',
    'focuser_stop_failed_device': 'device reported a stop failure',
    'focuser_cannot_move_now': 'The focuser cannot move right now',
    'focuser_currently_moving': 'The focuser is moving; wait or stop it first',
    'focuser_position_unavailable_read': 'The focuser position cannot be read.',
    'focuser_guards_busy': 'Another operation is in progress; try again shortly',
    'focuser_move_sent': 'Focuser move sent: {position} (waiting for readback)',
    'focuser_reached': 'Focuser reached {position}',
    'focuser_already_at': 'Focuser is already at {position}',
    'focuser_move_failed': 'Focuser move failed: {message}',
    'focuser_stopped': 'Focuser stop confirmed at {position}',
    'focuser_stop_unconfirmed_notice': 'Focuser stop not confirmed; check the focuser state',
    'focuser_stop_failed': 'Focuser stop failed: {message}',
    'focuser_slow_notice': 'Focuser command is waiting for SharpCap; stop waits if the driver is blocked',
}

ZH_CN = {
    'window_title': 'TouchUI for SharpCap — 原生控制台',
    'ui': 'UI',
    'connected': '已连接',
    'disconnected': '未连接',
    'auth_failed': '认证失败，请检查本机凭证',
    'gateway_unreachable_msg': '无法连接本机 Gateway',
    'request_timeout': '请求超时',
    'stop_mount': '停底座',
    'stop_center': '停止',
    'save_view': '保存画面',
    'save_view_busy': '保存中…',
    'raw_capture': '原始拍摄',
    'raw_capture_busy': '拍摄中…',
    'theme': '夜视',
    'theme_dark': '深色',
    'theme_red': '红色夜视',
    'theme_deep_red': '深红夜视',
    'theme_light': '浅色',
    'camera': '相机',
    'select_camera': '相机',
    'switch_camera': '切换相机',
    'camera_switched': '相机已切换：{name}',
    'camera_switch_failed': '相机切换失败：{message}',
    'camera_switch_confirm_title': '切换相机？',
    'camera_switch_confirm_msg': '将 SharpCap 切换到 {name}？请先停止正在进行的拍摄。',
    'camera_not_open': 'SharpCap 中没有已打开的相机',
    'no_cameras': 'SharpCap 未报告可用相机',
    'camera_state_open': '已打开',
    'camera_state_closed': '未打开',
    'camera_state_disconnected': '未连接',
    'exposure': '曝光',
    'gain': '增益',
    'pending_value': '待应用：{value}',
    'apply_exposure': '应用曝光',
    'apply_gain': '应用增益',
    'unavailable': '不可用',
    'param_applied': '{label} 已设置为 {value}',
    'param_failed': '{label} 设置失败：{message}',
    'mount': '底座',
    'no_mount': 'SharpCap 中未选择底座',
    'mount_not_allowed': '所选底座不是受支持的已连接 ASCOM / ASCOM Alpaca 底座',
    'tracking_unavailable': 'Tracking 不可用',
    'tracking_on': 'Tracking 开启',
    'tracking_off': 'Tracking 关闭',
    'tracking_enable': '开启 Tracking',
    'tracking_disable': '关闭 Tracking',
    'tracking_confirm_enable_title': '开启 Tracking？',
    'tracking_confirm_enable_msg': '{mount}\n\nGoTo 和 Sync 需要 Tracking=true。\n将直接修改底座 Tracking；TouchUI 不会自动开启或关闭。',
    'tracking_confirm_disable_title': '关闭 Tracking？',
    'tracking_confirm_disable_msg': '{mount}\n\nTracking=false 时 GoTo 和 Sync 会被拒绝。\n将直接修改底座 Tracking；TouchUI 不会自动开启或关闭。',
    'tracking_enabled_notice': 'Tracking 已开启',
    'tracking_disabled_notice': 'Tracking 已关闭',
    'tracking_failed': 'Tracking 切换失败：{message}',
    'tracking_busy_notice': '底座正在移动；请先停止再切换 Tracking',
    'mount_moving_stop_first': '底座正在移动；请先停止',
    'rate': '速度',
    'no_rates': '当前没有可用速度',
    'jog_hint': '按住方向键移动，松开即停',
    'jog_starting': '正在开始移动…',
    'jog_moving': '移动中 {arrow} · {rate} °/s',
    'jog_releasing': '正在停止…',
    'jog_failed': '无法移动：{message}',
    'jog_lost': '移动租约已失效：{message}',
    'stop_requested': '正在请求停止…',
    'stop_confirmed': '已确认停止',
    'stop_unconfirmed': '停止未确认，请检查底座状态',
    'stop_idle': '底座未在移动',
    'stop_failed': '停止失败：{message}',
    'catalog': '星表',
    'search_placeholder': '名称或编号（例如 M42 或 NGC 7000）',
    'search': '搜索',
    'kind_all': '全部',
    'kind_messier': 'Messier',
    'kind_deep_sky': '深空',
    'kind_star': '恒星',
    'kind_solar': '太阳系',
    'catalog_empty': '没有匹配的目标',
    'catalog_failed': '星表查询失败：{message}',
    'goto_target': 'GoTo 所选目标',
    'goto_need_target': '请先选择目标',
    'goto_tracking_required': '请先开启 Tracking 再 GoTo',
    'goto_in_progress': 'GoTo 正在进行中',
    'goto_mount_unavailable': '底座不可用于 GoTo',
    'goto_confirm_title': 'GoTo 目标？',
    'goto_confirm_msg': '{target}\n\nRA {ra}h · Dec {dec}°\n仅在此显式请求后才会让 SharpCap 转动底座。',
    'goto_starting': 'GoTo {target}：正在启动…',
    'goto_running': 'GoTo {target}：{state}',
    'goto_succeeded': 'GoTo 完成',
    'goto_failed': 'GoTo 失败：{message}',
    'goto_cancelled': 'GoTo 已取消',
    'goto_dynamic_refresh_failed': '动态目标坐标刷新失败：{message}',
    'goto_below_horizon_hint': '目标高度角低于 30° 安全限位，已拒绝 GoTo',
    'goto_site_unavailable_hint': '无法读取底座站点位置或恒星时，已拒绝 GoTo',
    'save_viewed': '已保存显示画面',
    'save_view_failed': '保存画面失败：{message}',
    'raw_saved': '原始拍摄已保存：{path}',
    'raw_started': '原始拍摄已开始',
    'raw_failed': '原始拍摄失败：{message}',
    'raw_request_failed': '原始拍摄请求失败：{message}',
    'format_switched': '保存格式已切换为 {format}',
    'format_switch_failed': '保存格式切换失败：{message}',
    'no_still_format': '当前相机没有可用的 PNG 或 FITS 保存格式',
    'confirm_title': '确认',
    'confirm_ok': '确认',
    'cancel': '取消',
    'status_connecting': '正在连接本机 Gateway…',
    'status_ready': '本机 Gateway 已就绪',
    'status_gateway_down': 'Gateway 不可用，正在重试',
    'status_stopped_ok': '已确认停止',
    'status_stopped_unknown': '停止未确认',
    'catalog_scan_note': 'GoTo 仍检查 30° 高度角。',
    'catalog_refresh_list': '刷新列表',
    'catalog_altitude': '高度 {alt}°',
    'catalog_altitude_blocked': '高度 {alt}° · 低于 {min}°',
    'catalog_altitude_unavailable': '高度角不可用',
    'catalog_visibility_unavailable': '站点数据不可用，列表目标不可选',
    'catalog_visibility_below_min': '低于 {min}° 不可选',
    'catalog_show_more': '显示更多',
    'catalog_show_more_left': '显示更多（剩余 {n}）',
    'mounted_identity': '{name}',
    'mount_state_line': '{tracking} · {motion} · {epoch} · RA {ra}h Dec {dec}°{park}',
    'tracking_word_on': '跟踪中',
    'tracking_word_off': '未跟踪',
    'moving_word': '移动中',
    'still_word': '静止',
    'park_word': ' · 已 Park',
    'solve_card': '解析与标注',
    'deep_sky_annotation': '深空标注',
    'close_annotation': '关闭深空标注',
    'solve_and_sync': '解析并同步',
    'solve': '解析',
    'sharpcap_status_unknown': '状态未知',
    'annotation_unavailable': '深空标注不可用',
    'solve_state_solved': '已解析',
    'solve_state_unsolved': '待解析',
    'annotation_open': '标注已打开',
    'annotation_closed': '标注未打开',
    'solving': '解析中…',
    'solving_elapsed': '解析中… {elapsed}s',
    'solve_stars': '{n} 星',
    'solve_describe_line': 'RA {ra}h · Dec {dec}° · {stars}',
    'solve_detail': '解析：{describe}',
    'solve_succeeded': '解析成功',
    'not_solved_msg': '未解析：{message}',
    'solve_failed': '解析失败：{message}',
    'solve_timeout': '解析超时',
    'solve_busy': '请先等待当前拍摄或其他操作结束再解析',
    'solve_camera_required': '请先在 SharpCap 中打开相机再解析',
    'solve_mount_unavailable': '底座不可用于解析并同步',
    'sync_confirm_title': '用本次解析坐标同步底座？',
    'sync_confirm_msg': '同步坐标：{label}\n\n需已开启 Tracking；同步只校准底座当前指向，不会转动底座或更改 Tracking。',
    'syncing': '同步中…',
    'synced': '已同步：{label}',
    'solve_sync_complete': '解析并同步完成',
    'sync_need_tracking': '请先开启 Tracking 再同步',
    'sync_failed': '同步失败：{hint}',
    'solve_no_coords': '解析结果没有可用坐标',
    'annotating_opening': '打开深空标注…',
    'annotation_opened': '已打开 SharpCap 深空标注窗口',
    'annotation_requested': '已请求 SharpCap 深空标注',
    'annotation_failed': '深空标注失败：{message}',
    'annotation_closing': '关闭标注中…',
    'annotation_closed_notice': '已关闭 SharpCap 深空标注',
    'annotation_closed_note': '深空标注已关闭',
    'annotation_close_failed': '关闭标注失败：{message}',
    'annotation_status_note': '深空标注：{text}',
    'annotation_not_resolved': '尚未返回解析结果',
    'failure_too_far': '指向偏差过大，请先解析并同步',
    'failure_no_solve_info': '尚无解析信息，请先解析',
    'solve_next_cancelled': '已请求停止，已取消后续操作',
    'solve_solver_unavailable': 'SharpCap 报告解析不可用',
    'binning': 'Binning',
    'colour_space': '位深 / 色彩空间',
    'output_format': '保存格式',
    'format_title': '拍摄格式',
    'format_summary': '当前格式：{value}',
    'apply': '应用',
    'binning_capture_area_changed': 'Binning 已改变；SharpCap 采集区域 {area}',
    'colour_set': '位深已设置：{value}',
    'colour_set_failed': '位深设置失败：{message}',
    'output_format_set': '保存格式已设置：{value}',
    'output_format_set_failed': '保存格式设置失败：{message}',
    'no_video_format': '当前相机没有可用的 AVI 或 SER 保存格式',
    'capture_card': '拍摄',
    'still_section': '单帧',
    'recording_section': '录制',
    'capture_idle': '空闲',
    'capture_capturing': '单帧采集中',
    'capture_cancelling': '正在取消',
    'capture_saved': '已保存',
    'capture_failed': '失败',
    'capture_cancelled': '已取消',
    'rec_idle': '空闲',
    'rec_starting': '启动中',
    'rec_start_unconfirmed': '启动未确认',
    'rec_recording': '录制中',
    'rec_stopping': '停止中',
    'rec_stopped': '已停止',
    'rec_failed': '失败',
    'capture_summary_recording': '录制中 · 帧数 {frames}',
    'capture_summary_rec_starting': '录制中 · 启动中',
    'capture_summary_rec_unconfirmed': '录制中 · 启动未确认',
    'capture_summary_rec_stopping': '录制中 · 停止中',
    'capture_note_unknown': '格式未知',
    'capture_note_still': '{format} · 原始',
    'capture_note_video': '{format} · 视频',
    'capture_note_unsupported': '格式不受支持；请选择 PNG、FITS、AVI 或 SER',
    'still_none': '尚未拍摄',
    'still_capturing_text': '正在采集原始帧…',
    'still_cancelling_text': '正在取消原始拍摄…',
    'still_saved_text': '原始拍摄已保存：{path}（{size} 字节）',
    'still_failed_text': '原始拍摄失败：{message}',
    'still_cancelled_text': '原始拍摄已取消；未保存文件',
    'record_none': '未录制',
    'record_starting_text': '正在启动录制…',
    'record_start_unconfirmed_text': '录制启动未确认，仍在等待 SharpCap 读回；可先停止录制',
    'record_stopping_text': '停止请求已发送，等待 SharpCap 确认…',
    'record_failed_text': '录制失败：{message}',
    'record_stopped_external': '已停止 SharpCap 录制',
    'record_stopped_file': '录制已停止 · 文件：{path}',
    'record_native_capturing': 'SharpCap 正在采集（由 SharpCap 启动）',
    'record_remaining': '录制中 · 剩余 {seconds}s · 帧数 {frames}',
    'record_frames': '录制中 · 帧数 {frames}',
    'record_overdue': '已超过设定时长，请检查 SharpCap',
    'unknown_path': '未知路径',
    'unknown_error': '未知错误',
    'still_capture_action': '拍摄单帧',
    'record_duration': '最长时长（秒）',
    'seconds_unit': '秒',
    'start_recording': '开始录制',
    'stop_recording': '停止录制',
    'still_reason_format': '请选择 PNG 或 FITS 输出格式后再进行原始拍摄',
    'record_reason_format': '视频录制需要 AVI 或 SER 输出格式',
    'record_reason_duration': '请输入 1 到 3600 秒的录制时长',
    'capture_busy_notice': '真实拍摄或录制进行中，请先等待结束或停止',
    'mount_moving_record_notice': '底座移动中，等停止后再录制',
    'mount_moving_capture_notice': '底座移动中，等停止后再拍',
    'still_cancel_failed': '原始拍摄取消失败：{message}',
    'recording_started': '录制已开始',
    'recording_requested': '录制请求已发送，等待 SharpCap 确认…',
    'recording_start_failed': '录制启动失败：{message}',
    'recording_stopped': '录制已停止',
    'recording_stop_failed': '录制停止失败：{message}',
    'focuser_card': '调焦器',
    'focuser_not_selected': '未选择',
    'focuser_disconnected_state': '未连接',
    'focuser_status_unknown': '状态未知',
    'focuser_moving_to': '移动中 → {position}',
    'focuser_position': '位置 {position}',
    'focuser_movement_unsupported': '不支持移动',
    'focuser_position_value': '当前位置：{value}',
    'focuser_temp_value': '温度：{value}',
    'focuser_range_value': '范围：{value}',
    'focuser_reading': '正在读取调焦状态…',
    'focuser_read_failed': '读取调焦状态失败：{message}',
    'focuser_unavailable_note': '未在 SharpCap 中选择调焦器。',
    'focuser_unsafe_note': '当前调焦器无法安全移动。',
    'focuser_reason_disconnected': '调焦器未连接；请在 SharpCap 中连接。',
    'focuser_reason_connection_unknown': '无法确认调焦器连接状态；已禁用移动。',
    'focuser_reason_relative_only': '当前调焦器不支持绝对位置移动。',
    'focuser_reason_move_unavailable': '当前调焦器未提供可用的 Move 接口。',
    'focuser_reason_position_unavailable': '无法读取调焦器当前位置。',
    'focuser_reason_range_unavailable': '无法读取调焦器行程范围。',
    'focuser_reason_motion_unavailable': '无法读取调焦器运动状态。',
    'focuser_no_stop_note': '当前驱动未提供停止接口。',
    'focuser_move_unconfirmed_note': '最近一次移动尚未确认到达目标位置。',
    'focuser_stop_unconfirmed_note': '停止调焦未确认；请检查调焦器状态后重试。',
    'focuser_slow_note': '调焦移动仍在等待 SharpCap 响应；若驱动阻塞，停止需等待恢复。',
    'focuser_partial_errors': '部分调焦器属性读取失败，已跳过。',
    'focuser_target_label': '目标',
    'focuser_step_label': '步进',
    'focuser_steps_unit': '步',
    'focuser_move': '移动',
    'focuser_step_minus': '− 步进',
    'focuser_step_plus': '＋ 步进',
    'focuser_stop': '停止调焦',
    'focuser_no_focuser': '未选择电动调焦器',
    'focuser_disconnected_error': '调焦器未连接',
    'focuser_connection_unknown_error': '无法确认调焦器连接状态',
    'focuser_out_of_range': '目标位置超出调焦器范围',
    'focuser_target_invalid': '目标位置必须是整数步进值',
    'focuser_step_invalid': '调焦步进必须是正整数',
    'focuser_relative_error': '当前调焦器不支持绝对位置移动',
    'focuser_unsupported_error': '当前调焦器不支持该操作',
    'focuser_busy_error': '调焦器正在移动或当前有其他操作进行中',
    'focuser_changed_error': '调焦器已变更，请重新确认位置',
    'focuser_move_failed_device': '设备报告移动失败',
    'focuser_stop_failed_device': '设备报告停止失败',
    'focuser_cannot_move_now': '调焦器当前不可移动',
    'focuser_currently_moving': '调焦器正在移动，请等待完成或先停止',
    'focuser_position_unavailable_read': '无法读取调焦器当前位置。',
    'focuser_guards_busy': '当前有其他操作进行中，请稍后再试',
    'focuser_move_sent': '调焦移动已发送：{position}（等待读回确认）',
    'focuser_reached': '调焦器已到达：{position}',
    'focuser_already_at': '调焦器已在目标位置：{position}',
    'focuser_move_failed': '调焦移动失败：{message}',
    'focuser_stopped': '调焦已停止：{position}',
    'focuser_stop_unconfirmed_notice': '停止调焦未确认，请检查调焦器状态',
    'focuser_stop_failed': '停止调焦失败：{message}',
    'focuser_slow_notice': '调焦命令仍在等待 SharpCap 响应；若驱动阻塞，停止需等待恢复',
}

ZH_TW = {
    'window_title': 'TouchUI for SharpCap — 原生控制台',
    'ui': 'UI',
    'connected': '已連線',
    'disconnected': '未連線',
    'auth_failed': '驗證失敗，請檢查本機憑證',
    'gateway_unreachable_msg': '無法連線本機 Gateway',
    'request_timeout': '請求逾時',
    'stop_mount': '停底座',
    'stop_center': '停止',
    'save_view': '儲存畫面',
    'save_view_busy': '儲存中…',
    'raw_capture': '原始拍攝',
    'raw_capture_busy': '拍攝中…',
    'theme': '夜視',
    'theme_dark': '深色',
    'theme_red': '紅色夜視',
    'theme_deep_red': '深紅夜視',
    'theme_light': '淺色',
    'camera': '相機',
    'select_camera': '相機',
    'switch_camera': '切換相機',
    'camera_switched': '相機已切換：{name}',
    'camera_switch_failed': '相機切換失敗：{message}',
    'camera_switch_confirm_title': '切換相機？',
    'camera_switch_confirm_msg': '將 SharpCap 切換到 {name}？請先停止正在進行的拍攝。',
    'camera_not_open': 'SharpCap 中沒有已開啟的相機',
    'no_cameras': 'SharpCap 未回報可用相機',
    'camera_state_open': '已開啟',
    'camera_state_closed': '未開啟',
    'camera_state_disconnected': '未連線',
    'exposure': '曝光',
    'gain': '增益',
    'pending_value': '待套用：{value}',
    'apply_exposure': '套用曝光',
    'apply_gain': '套用增益',
    'unavailable': '不可用',
    'param_applied': '{label} 已設定為 {value}',
    'param_failed': '{label} 設定失敗：{message}',
    'mount': '底座',
    'no_mount': 'SharpCap 中未選擇底座',
    'mount_not_allowed': '所選底座不是受支援的已連線 ASCOM / ASCOM Alpaca 底座',
    'tracking_unavailable': 'Tracking 不可用',
    'tracking_on': 'Tracking 開啟',
    'tracking_off': 'Tracking 關閉',
    'tracking_enable': '開啟 Tracking',
    'tracking_disable': '關閉 Tracking',
    'tracking_confirm_enable_title': '開啟 Tracking？',
    'tracking_confirm_enable_msg': '{mount}\n\nGoTo 和 Sync 需要 Tracking=true。\n將直接變更底座 Tracking；TouchUI 不會自動開啟或關閉。',
    'tracking_confirm_disable_title': '關閉 Tracking？',
    'tracking_confirm_disable_msg': '{mount}\n\nTracking=false 時 GoTo 和 Sync 會被拒絕。\n將直接變更底座 Tracking；TouchUI 不會自動開啟或關閉。',
    'tracking_enabled_notice': 'Tracking 已開啟',
    'tracking_disabled_notice': 'Tracking 已關閉',
    'tracking_failed': 'Tracking 切換失敗：{message}',
    'tracking_busy_notice': '底座正在移動；請先停止再切換 Tracking',
    'mount_moving_stop_first': '底座正在移動；請先停止',
    'rate': '速度',
    'no_rates': '目前沒有可用速度',
    'jog_hint': '按住方向鍵移動，放開即停',
    'jog_starting': '正在開始移動…',
    'jog_moving': '移動中 {arrow} · {rate} °/s',
    'jog_releasing': '正在停止…',
    'jog_failed': '無法移動：{message}',
    'jog_lost': '移動租約已失效：{message}',
    'stop_requested': '正在要求停止…',
    'stop_confirmed': '已確認停止',
    'stop_unconfirmed': '停止未確認，請檢查底座狀態',
    'stop_idle': '底座未在移動',
    'stop_failed': '停止失敗：{message}',
    'catalog': '星表',
    'search_placeholder': '名稱或編號（例如 M42 或 NGC 7000）',
    'search': '搜尋',
    'kind_all': '全部',
    'kind_messier': 'Messier',
    'kind_deep_sky': '深空',
    'kind_star': '恆星',
    'kind_solar': '太陽系',
    'catalog_empty': '沒有符合的目標',
    'catalog_failed': '星表查詢失敗：{message}',
    'goto_target': 'GoTo 所選目標',
    'goto_need_target': '請先選擇目標',
    'goto_tracking_required': '請先開啟 Tracking 再 GoTo',
    'goto_in_progress': 'GoTo 正在進行中',
    'goto_mount_unavailable': '底座不可用於 GoTo',
    'goto_confirm_title': 'GoTo 目標？',
    'goto_confirm_msg': '{target}\n\nRA {ra}h · Dec {dec}°\n僅在此明確要求後才會讓 SharpCap 轉動底座。',
    'goto_starting': 'GoTo {target}：正在啟動…',
    'goto_running': 'GoTo {target}：{state}',
    'goto_succeeded': 'GoTo 完成',
    'goto_failed': 'GoTo 失敗：{message}',
    'goto_cancelled': 'GoTo 已取消',
    'goto_dynamic_refresh_failed': '動態目標座標重新整理失敗：{message}',
    'goto_below_horizon_hint': '目標高度角低於 30° 安全限位，已拒絕 GoTo',
    'goto_site_unavailable_hint': '無法讀取底座站點位置或恆星時，已拒絕 GoTo',
    'save_viewed': '已儲存顯示畫面',
    'save_view_failed': '儲存畫面失敗：{message}',
    'raw_saved': '原始拍攝已儲存：{path}',
    'raw_started': '原始拍攝已開始',
    'raw_failed': '原始拍攝失敗：{message}',
    'raw_request_failed': '原始拍攝要求失敗：{message}',
    'format_switched': '儲存格式已切換為 {format}',
    'format_switch_failed': '儲存格式切換失敗：{message}',
    'no_still_format': '目前相機沒有可用的 PNG 或 FITS 儲存格式',
    'confirm_title': '確認',
    'confirm_ok': '確認',
    'cancel': '取消',
    'status_connecting': '正在連線本機 Gateway…',
    'status_ready': '本機 Gateway 已就緒',
    'status_gateway_down': 'Gateway 不可用，正在重試',
    'status_stopped_ok': '已確認停止',
    'status_stopped_unknown': '停止未確認',
    'catalog_scan_note': 'GoTo 仍檢查 30° 高度角。',
    'catalog_refresh_list': '重新整理列表',
    'catalog_altitude': '高度 {alt}°',
    'catalog_altitude_blocked': '高度 {alt}° · 低於 {min}°',
    'catalog_altitude_unavailable': '高度角不可用',
    'catalog_visibility_unavailable': '站點資料不可用，列表目標不可選',
    'catalog_visibility_below_min': '低於 {min}° 不可選',
    'catalog_show_more': '顯示更多',
    'catalog_show_more_left': '顯示更多（剩餘 {n}）',
    'mounted_identity': '{name}',
    'mount_state_line': '{tracking} · {motion} · {epoch} · RA {ra}h Dec {dec}°{park}',
    'tracking_word_on': '追蹤中',
    'tracking_word_off': '未追蹤',
    'moving_word': '移動中',
    'still_word': '靜止',
    'park_word': ' · 已 Park',
    'solve_card': '解析與標註',
    'deep_sky_annotation': '深空標註',
    'close_annotation': '關閉深空標註',
    'solve_and_sync': '解析並同步',
    'solve': '解析',
    'sharpcap_status_unknown': '狀態未知',
    'annotation_unavailable': '深空標註不可用',
    'solve_state_solved': '已解析',
    'solve_state_unsolved': '待解析',
    'annotation_open': '標註已開啟',
    'annotation_closed': '標註未開啟',
    'solving': '解析中…',
    'solving_elapsed': '解析中… {elapsed}s',
    'solve_stars': '{n} 顆星',
    'solve_describe_line': 'RA {ra}h · Dec {dec}° · {stars}',
    'solve_detail': '解析：{describe}',
    'solve_succeeded': '解析成功',
    'not_solved_msg': '未解析：{message}',
    'solve_failed': '解析失敗：{message}',
    'solve_timeout': '解析逾時',
    'solve_busy': '請先等待目前拍攝或其他操作結束再解析',
    'solve_camera_required': '請先在 SharpCap 中開啟相機再解析',
    'solve_mount_unavailable': '底座不可用於解析並同步',
    'sync_confirm_title': '用本次解析座標同步底座？',
    'sync_confirm_msg': '同步座標：{label}\n\n需已開啟 Tracking；同步只校準底座目前指向，不會轉動底座或變更 Tracking。',
    'syncing': '同步中…',
    'synced': '已同步：{label}',
    'solve_sync_complete': '解析並同步完成',
    'sync_need_tracking': '請先開啟 Tracking 再同步',
    'sync_failed': '同步失敗：{hint}',
    'solve_no_coords': '解析結果沒有可用座標',
    'annotating_opening': '開啟深空標註…',
    'annotation_opened': '已開啟 SharpCap 深空標註視窗',
    'annotation_requested': '已請求 SharpCap 深空標註',
    'annotation_failed': '深空標註失敗：{message}',
    'annotation_closing': '關閉標註中…',
    'annotation_closed_notice': '已關閉 SharpCap 深空標註',
    'annotation_closed_note': '深空標註已關閉',
    'annotation_close_failed': '關閉標註失敗：{message}',
    'annotation_status_note': '深空標註：{text}',
    'annotation_not_resolved': '尚未傳回解析結果',
    'failure_too_far': '指向偏差過大，請先解析並同步',
    'failure_no_solve_info': '尚無解析資訊，請先解析',
    'solve_next_cancelled': '已請求停止，已取消後續操作',
    'solve_solver_unavailable': 'SharpCap 回報解析不可用',
    'binning': 'Binning',
    'colour_space': '位深 / 色彩空間',
    'output_format': '儲存格式',
    'format_title': '拍攝格式',
    'format_summary': '目前格式：{value}',
    'apply': '套用',
    'binning_capture_area_changed': 'Binning 已變更；SharpCap 擷取區域 {area}',
    'colour_set': '位深已設定：{value}',
    'colour_set_failed': '位深設定失敗：{message}',
    'output_format_set': '儲存格式已設定：{value}',
    'output_format_set_failed': '儲存格式設定失敗：{message}',
    'no_video_format': '目前相機沒有可用的 AVI 或 SER 儲存格式',
    'capture_card': '拍攝',
    'still_section': '單幀',
    'recording_section': '錄製',
    'capture_idle': '空閒',
    'capture_capturing': '單幀擷取中',
    'capture_cancelling': '正在取消',
    'capture_saved': '已儲存',
    'capture_failed': '失敗',
    'capture_cancelled': '已取消',
    'rec_idle': '空閒',
    'rec_starting': '啟動中',
    'rec_start_unconfirmed': '啟動未確認',
    'rec_recording': '錄製中',
    'rec_stopping': '停止中',
    'rec_stopped': '已停止',
    'rec_failed': '失敗',
    'capture_summary_recording': '錄製中 · 幀數 {frames}',
    'capture_summary_rec_starting': '錄製中 · 啟動中',
    'capture_summary_rec_unconfirmed': '錄製中 · 啟動未確認',
    'capture_summary_rec_stopping': '錄製中 · 停止中',
    'capture_note_unknown': '格式未知',
    'capture_note_still': '{format} · 原始',
    'capture_note_video': '{format} · 影片',
    'capture_note_unsupported': '格式不受支援；請選擇 PNG、FITS、AVI 或 SER',
    'still_none': '尚未拍攝',
    'still_capturing_text': '正在擷取原始幀…',
    'still_cancelling_text': '正在取消原始拍攝…',
    'still_saved_text': '原始拍攝已儲存：{path}（{size} 位元組）',
    'still_failed_text': '原始拍攝失敗：{message}',
    'still_cancelled_text': '原始拍攝已取消；未儲存檔案',
    'record_none': '未錄製',
    'record_starting_text': '正在啟動錄製…',
    'record_start_unconfirmed_text': '錄製啟動未確認，仍在等待 SharpCap 讀回；可先停止錄製',
    'record_stopping_text': '停止請求已傳送，等待 SharpCap 確認…',
    'record_failed_text': '錄製失敗：{message}',
    'record_stopped_external': '已停止 SharpCap 錄製',
    'record_stopped_file': '錄製已停止 · 檔案：{path}',
    'record_native_capturing': 'SharpCap 正在擷取（由 SharpCap 啟動）',
    'record_remaining': '錄製中 · 剩餘 {seconds}s · 幀數 {frames}',
    'record_frames': '錄製中 · 幀數 {frames}',
    'record_overdue': '已超過設定時長，請檢查 SharpCap',
    'unknown_path': '未知路徑',
    'unknown_error': '未知錯誤',
    'still_capture_action': '拍攝單幀',
    'record_duration': '最長時長（秒）',
    'seconds_unit': '秒',
    'start_recording': '開始錄製',
    'stop_recording': '停止錄製',
    'still_reason_format': '請選擇 PNG 或 FITS 輸出格式後再進行原始拍攝',
    'record_reason_format': '影片錄製需要 AVI 或 SER 輸出格式',
    'record_reason_duration': '請輸入 1 到 3600 秒的錄製時長',
    'capture_busy_notice': '真實拍攝或錄製進行中，請先等待結束或停止',
    'mount_moving_record_notice': '底座移動中，等停止後再錄製',
    'mount_moving_capture_notice': '底座移動中，等停止後再拍',
    'still_cancel_failed': '原始拍攝取消失敗：{message}',
    'recording_started': '錄製已開始',
    'recording_requested': '錄製請求已傳送，等待 SharpCap 確認…',
    'recording_start_failed': '錄製啟動失敗：{message}',
    'recording_stopped': '錄製已停止',
    'recording_stop_failed': '錄製停止失敗：{message}',
    'focuser_card': '調焦器',
    'focuser_not_selected': '未選擇',
    'focuser_disconnected_state': '未連線',
    'focuser_status_unknown': '狀態未知',
    'focuser_moving_to': '移動中 → {position}',
    'focuser_position': '位置 {position}',
    'focuser_movement_unsupported': '不支援移動',
    'focuser_position_value': '目前位置：{value}',
    'focuser_temp_value': '溫度：{value}',
    'focuser_range_value': '範圍：{value}',
    'focuser_reading': '正在讀取調焦狀態…',
    'focuser_read_failed': '讀取調焦狀態失敗：{message}',
    'focuser_unavailable_note': '未在 SharpCap 中選擇調焦器。',
    'focuser_unsafe_note': '目前調焦器無法安全移動。',
    'focuser_reason_disconnected': '調焦器未連線；請在 SharpCap 中連線。',
    'focuser_reason_connection_unknown': '無法確認調焦器連線狀態；已停用移動。',
    'focuser_reason_relative_only': '目前調焦器不支援絕對位置移動。',
    'focuser_reason_move_unavailable': '目前調焦器未提供可用的 Move 介面。',
    'focuser_reason_position_unavailable': '無法讀取調焦器目前位置。',
    'focuser_reason_range_unavailable': '無法讀取調焦器行程範圍。',
    'focuser_reason_motion_unavailable': '無法讀取調焦器運動狀態。',
    'focuser_no_stop_note': '目前驅動未提供停止介面。',
    'focuser_move_unconfirmed_note': '最近一次移動尚未確認到達目標位置。',
    'focuser_stop_unconfirmed_note': '停止調焦未確認；請檢查調焦器狀態後重試。',
    'focuser_slow_note': '調焦移動仍在等待 SharpCap 回應；若驅動阻塞，停止需等待恢復。',
    'focuser_partial_errors': '部分調焦器屬性讀取失敗，已略過。',
    'focuser_target_label': '目標',
    'focuser_step_label': '步進',
    'focuser_steps_unit': '步',
    'focuser_move': '移動',
    'focuser_step_minus': '− 步進',
    'focuser_step_plus': '＋ 步進',
    'focuser_stop': '停止調焦',
    'focuser_no_focuser': '未選擇電動調焦器',
    'focuser_disconnected_error': '調焦器未連線',
    'focuser_connection_unknown_error': '無法確認調焦器連線狀態',
    'focuser_out_of_range': '目標位置超出調焦器範圍',
    'focuser_target_invalid': '目標位置必須是整數步進值',
    'focuser_step_invalid': '調焦步進必須是正整數',
    'focuser_relative_error': '目前調焦器不支援絕對位置移動',
    'focuser_unsupported_error': '目前調焦器不支援該操作',
    'focuser_busy_error': '調焦器正在移動或目前有其他操作進行中',
    'focuser_changed_error': '調焦器已變更，請重新確認位置',
    'focuser_move_failed_device': '裝置回報移動失敗',
    'focuser_stop_failed_device': '裝置回報停止失敗',
    'focuser_cannot_move_now': '調焦器目前不可移動',
    'focuser_currently_moving': '調焦器正在移動，請等待完成或先停止',
    'focuser_position_unavailable_read': '無法讀取調焦器目前位置。',
    'focuser_guards_busy': '目前有其他操作進行中，請稍後再試',
    'focuser_move_sent': '調焦移動已傳送：{position}（等待讀回確認）',
    'focuser_reached': '調焦器已到達：{position}',
    'focuser_already_at': '調焦器已在目標位置：{position}',
    'focuser_move_failed': '調焦移動失敗：{message}',
    'focuser_stopped': '調焦已停止：{position}',
    'focuser_stop_unconfirmed_notice': '停止調焦未確認，請檢查調焦器狀態',
    'focuser_stop_failed': '停止調焦失敗：{message}',
    'focuser_slow_notice': '調焦命令仍在等待 SharpCap 回應；若驅動阻塞，停止需等待恢復',
}

NATIVE_I18N = {'en': EN, 'zh-CN': ZH_CN, 'zh-TW': ZH_TW}
KIND_OPTIONS = (
    ('', 'kind_all'),
    ('messier', 'kind_messier'),
    ('deep-sky', 'kind_deep_sky'),
    ('star', 'kind_star'),
    ('solar-system', 'kind_solar'),
)
DIRECT_CATALOG_KINDS = ('messier', 'deep-sky', 'star', 'solar-system')
DIRECT_CATALOG_LIMITS = {'messier': 200, 'deep-sky': 20000,
                         'star': 20000, 'solar-system': 100}
# Touch on Windows arrives in Tk as ordinary ButtonPress/B1-Motion/Release
# events.  Every non-interactive widget (and ordinary buttons) gets this
# bindtag before its class bindings so a finger drag pans the page and a drag
# that starts on a button never fires that button's command.
PAN_SCROLL_TAG = 'TouchUIPanScroll'
LIST_PAN_TAG = 'TouchUIListPan'
PAN_FLUSH_INTERVAL_MS = 8
PARAM_PRESETS = {
    'Exposure': (10.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0, 10000.0),
    'Gain': (0.0, 25.0, 50.0, 100.0, 150.0, 200.0, 300.0, 400.0, 600.0),
}
PAN_EXCLUDED_CLASSES = frozenset((
    'Entry', 'TEntry', 'Text', 'Spinbox', 'TSpinbox',
    'Scale', 'TScale', 'Scrollbar', 'TScrollbar',
    'Listbox', 'Menubutton', 'TMenubutton', 'Menu', 'Combobox', 'TCombobox',
))


class GatewayError(Exception):
    """Sanitized Gateway/client error; message never contains the token."""

    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _finite(value):
    try:
        if isinstance(value, bool):
            return False
        number = float(value)
        return math.isfinite(number)
    except (TypeError, ValueError):
        return False


def format_exposure(value):
    if not _finite(value):
        return '—'
    value = float(value)
    if value >= 1000.0:
        seconds = value / 1000.0
        return (('%.1f' if seconds >= 10 else '%.2f') % seconds) + ' s'
    if value < 10:
        return '%.2f ms' % value
    if value < 100:
        return '%.1f ms' % value
    return '%d ms' % int(round(value))


def ellipsis_text(text, limit):
    value = str(text if text is not None else '')
    if limit <= 0 or len(value) <= limit:
        return value
    return value[:max(0, limit - 1)] + '…'


def short_camera_name(name):
    value = str(name if name is not None else '').strip()
    if '::' in value:
        tail = value.rsplit('::', 1)[-1].strip()
        if tail:
            return tail
    return value


def format_number(value, digits=2):
    if not _finite(value):
        return '—'
    return ('%.' + str(digits) + 'f') % float(value)


def still_format_kind(value):
    raw = str(value or '').strip().lower()
    if '.png' in raw or '(png' in raw or raw == 'png':
        return 'PNG'
    if '.fits' in raw or '.fit' in raw or '(fits' in raw or raw == 'fits':
        return 'FITS'
    return ''


def capture_format_info(value):
    raw = str(value if value is not None else '').strip()
    still = still_format_kind(raw)
    if still:
        return {'raw': raw, 'kind': 'still', 'format': still}
    lower = raw.lower()
    if '.avi' in lower or '(avi' in lower or lower == 'avi':
        return {'raw': raw, 'kind': 'video', 'format': 'AVI'}
    if '.ser' in lower or '(ser' in lower or lower == 'ser':
        return {'raw': raw, 'kind': 'video', 'format': 'SER'}
    return {'raw': raw, 'kind': '', 'format': ''}


def short_format_label(value):
    info = capture_format_info(value)
    if info['kind']:
        return info['format']
    return str(value if value is not None else '')


def format_option_label(value):
    info = capture_format_info(value)
    if info['kind'] == 'still':
        return info['format'] + (' (*.png)' if info['format'] == 'PNG' else ' (*.fits)')
    if info['kind'] == 'video':
        return info['format'] + (' (*.avi)' if info['format'] == 'AVI' else ' (*.ser)')
    return str(value if value is not None else '')


def format_celsius(value):
    if not _finite(value):
        return '—'
    return '%.1f °C' % float(value)


def solve_coordinates(result):
    """Extract finite RA/Dec and epoch from a successful identify result."""
    if not isinstance(result, dict) or result.get('success') is not True:
        return None
    position = result.get('position')
    if not isinstance(position, dict):
        return None
    ra = position.get('right_ascension_raw')
    dec = position.get('declination_raw')
    if not _finite(ra) or not _finite(dec):
        return None
    epoch = str(position.get('epoch') or 'J2000').upper()
    return {
        'ra_hours': float(ra),
        'dec_deg': float(dec),
        'epoch': 'JNOW' if 'JNOW' in epoch else 'J2000',
    }


def mount_identity_key(identity):
    if not isinstance(identity, dict):
        return ''
    parts = []
    for name in ('mount_name', 'driver_name', 'driver_key', 'ascom_type', 'mount_type'):
        value = identity.get(name)
        parts.append('' if value is None or value == '' else str(value))
    return '|'.join(parts) if any(parts) else ''


def evaluate_mount_stop_result(result, expected_identity):
    if not isinstance(result, dict):
        return False, None
    if result.get('stopped') is not True:
        return False, None
    if result.get('state') is not None and str(result.get('state')) not in (
            'cancelled', 'idle', 'succeeded', 'failed'):
        return False, None
    snapshot = result.get('mount') if isinstance(result.get('mount'), dict) else None
    identity = result.get('identity') or (snapshot or {}).get('identity')
    identity_key = mount_identity_key(identity)
    if not expected_identity or not identity_key or identity_key != expected_identity:
        return False, None
    if snapshot and snapshot.get('selected') is False:
        return False, None
    state = snapshot.get('state') if snapshot and isinstance(snapshot.get('state'), dict) else {}
    if state.get('slewing') is True:
        return False, None
    return True, snapshot


def evaluate_jog_stop_result(result, expected_identity):
    if not isinstance(result, dict) or result.get('stopped') is not True:
        return False
    if result.get('state') is not None and str(result.get('state')) not in ('idle', 'cancelled'):
        return False
    identity_key = mount_identity_key(result.get('identity'))
    if not expected_identity or not identity_key or identity_key != expected_identity:
        return False
    return True


def evaluate_stop_status(status, expected_identity):
    if not isinstance(status, dict):
        return False, None, None
    snapshot = status.get('mount') if isinstance(status.get('mount'), dict) else None
    jog = status.get('jog') if isinstance(status.get('jog'), dict) else None
    if not snapshot or not isinstance(snapshot.get('identity'), dict):
        return False, None, None
    identity_key = mount_identity_key(snapshot.get('identity'))
    if not expected_identity or not identity_key or identity_key != expected_identity:
        return False, None, None
    if snapshot.get('selected') is False:
        return False, None, None
    state = snapshot.get('state') if isinstance(snapshot.get('state'), dict) else {}
    if state.get('slewing') is not False:
        return False, None, None
    if not jog or jog.get('stop_pending') is True or jog.get('state') != 'idle':
        return False, None, None
    if status.get('state') is not None and str(status.get('state')) not in (
            'idle', 'succeeded', 'failed', 'cancelled'):
        return False, None, None
    return True, snapshot, jog


def load_gateway_token():
    try:
        from bridge.config import load_token
        token = load_token()
    except Exception:
        raise GatewayError('credentials_unavailable', 'Local credential is unavailable')
    if not isinstance(token, str) or len(token) < 16:
        raise GatewayError('credentials_unavailable', 'Local credential is unavailable')
    return token


class GatewayClient(object):
    """Small loopback-only JSON client for the existing Control Gateway."""

    def __init__(self, port=8080, token=None, timeout=12.0):
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise ValueError('port must be an integer between 1 and 65535')
        self._port = port
        self._timeout = float(timeout)
        self._token = token if token is not None else load_gateway_token()
        self.base_url = 'http://127.0.0.1:%d' % port

    def __repr__(self):
        return '<GatewayClient base_url=%r>' % self.base_url

    def call(self, command, params=None, timeout=None):
        if not isinstance(command, str) or not command:
            raise GatewayError('invalid_request', 'command must be a non-empty string')
        payload = json.dumps({
            'id': uuid.uuid4().hex,
            'token': self._token,
            'command': command,
            'params': params if isinstance(params, dict) else {},
        }).encode('utf-8')
        request = urllib.request.Request(
            self.base_url + '/api/command', data=payload, method='POST',
            headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=timeout or self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise GatewayError('unauthorized', 'Authentication failed', 401) from None
            detail = None
            try:
                body = json.loads(error.read().decode('utf-8'))
                if isinstance(body, dict):
                    detail = body.get('error') or body.get('message')
                    if isinstance(detail, dict):
                        detail = detail.get('message') or detail.get('code')
            except Exception:
                detail = None
            message = str(detail) if detail else ('HTTP %d' % error.code)
            code = 'http_%d' % error.code
            if error.code == 502:
                code = 'gateway_unavailable'
            raise GatewayError(code, message, error.code) from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise GatewayError('gateway_unreachable', 'Cannot reach the local Gateway') from None
        try:
            data = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise GatewayError('invalid_response', 'Gateway returned invalid JSON') from None
        if not isinstance(data, dict):
            raise GatewayError('invalid_response', 'Gateway returned an invalid response')
        if not data.get('ok'):
            error = data.get('error') if isinstance(data.get('error'), dict) else {}
            code = str(error.get('code') or 'backend_error')
            message = str(error.get('message') or 'Gateway command failed')
            raise GatewayError(code, message)
        return data.get('result')


class NativeConsoleApp(object):
    """Tkinter core-control console for the local Control Gateway."""

    POLL_INTERVAL = 1.0
    UI_PUMP_INTERVAL_MS = 10
    SOLVE_POLL_INTERVAL = 0.7
    SOLVE_TIMEOUT_SECONDS = 90.0
    ANNOTATION_WAIT_SECONDS = 30.0
    ANNOTATION_POLL_INTERVAL = 1.0
    ANNOTATION_FAILURE_HINT_DELAY = 10.0
    FOCUSER_SLOW_WARNING_MS = 5000
    # Below this logical width the console reflows into the same narrow
    # portrait layout as the launcher (compact header, 3-column presets,
    # stacked rows), so the window can shrink to the launcher minimum.
    COMPACT_BREAKPOINT = 620
    CATALOG_PAGE_SIZE = 100

    def __init__(self, root, client, language='en', theme='dark'):
        self.root = root
        self.client = client
        self.language = language if language in NATIVE_I18N else 'en'
        self.theme_name = theme if theme in THEMES else 'dark'
        self.colors = dict(THEMES[self.theme_name])
        self.font_theme = Theme(root)
        self.fonts = self.font_theme.fonts
        self.px = self.font_theme.px

        self.camera = None
        self.cameras = []
        self.mount = None
        self.server_jog = None
        self.capture = None
        self.focuser = None
        self._focuser_error = ''
        self._focuser_busy = False
        self._focuser_stop_busy = False
        self._focuser_target_dirty = False
        self._focuser_stop_unconfirmed = False
        self._focuser_slow_warning = False
        self._focuser_slow_after_id = None
        self._focuser_slow_token = 0
        self._focuser_target_text = ''
        self._focuser_step_text = '50'
        self._syncing_focuser_vars = False
        self._record_duration_text = '60'
        self._syncing_capture_vars = False
        self._binning_sync_key = None
        self._colour_sync_key = None
        self._output_sync_key = None
        self._output_display_map = {}
        self.connected = False
        self.gateway_error = None
        self.catalog_targets = []
        self.catalog_visible = []
        self.catalog_visibility = None
        self.catalog_shown = 0
        self._catalog_seq = 0
        self._catalog_has_more = False
        self.sharpcap = None
        self.solve_job = None
        self.solve_result = None
        self._solve_mode = None
        self._solve_token = 0
        self._annotation_epoch = 0
        self._solve_note = ''
        self._catalog_kind_index = 0

        self._sync = {'scales': False}
        self._scale_targets = {'Exposure': None, 'Gain': None}
        self._pending = {'Exposure': None, 'Gain': None}
        self._dirty = {'Exposure': False, 'Gain': False}
        self._busy = {'save': False, 'raw': False, 'tracking': False,
                      'camera': False, 'catalog': False, 'sync': False,
                      'annotation': False, 'format': False, 'recording': False}
        self._goto_epoch = 0
        self._goto_job_id = None
        self._goto_target_label = None
        self._goto_starting = False
        self._stop_seq = 0
        self._last_stop_notice = None
        self._last_notice = None
        self._preset_key = None
        self._pan_state = None
        self._list_pan_state = None
        self._pan_flush_after = None
        self._last_poll_signature = None

        self._ui_queue = queue.Queue()
        self._stop_event = threading.Event()
        self._closed = False
        self._after_id = None
        self._titlebar_after = None
        self._poll_thread = None
        self._task_threads = []
        self._widgets = {}
        self._compact = None
        self._widgets_ready = False
        self._cards = []
        self._wrap_labels = []
        self._wrap_always_labels = []
        self._preset_columns = 5

        self.root.configure(bg=self.colors['bg'])
        initial_width = self.px(WINDOW_WIDTH)
        initial_height = self.px(WINDOW_HEIGHT)
        try:
            self.root.title(self.t('window_title'))
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            avail_w = max(self.px(320), screen_w - self.px(40))
            avail_h = max(self.px(360), screen_h - self.px(110))
            initial_width = min(initial_width, avail_w)
            initial_height = min(initial_height, avail_h)
            self.root.geometry('%dx%d' % (initial_width, initial_height))
            self.root.minsize(min(self.px(WINDOW_MIN_WIDTH), avail_w),
                              min(self.px(WINDOW_MIN_HEIGHT), avail_h))
            self.root.resizable(True, True)
        except Exception:
            pass
        self._initial_width = initial_width
        self._initial_height = initial_height
        self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.root.bind('<Unmap>', self._on_root_unmap, add='+')
        # Bind wheel on the toplevel so it works over cards/buttons too (on
        # Windows Tk delivers MouseWheel to the focused widget, not the canvas).
        self.root.bind('<MouseWheel>', self._on_mousewheel)
        self.root.bind('<Button-4>', self._on_mousewheel_up)
        self.root.bind('<Button-5>', self._on_mousewheel_down)
        self._bind_pan_scroll_classes()
        # Start the UI pump and the loopback polling thread before building
        # the widget tree so the first snapshot can arrive while Tk creates
        # widgets; results are delivered on the main thread by _pump.
        self._pump()
        self._start_polling()
        self._build_ui(initial_width)
        try:
            self.root.bind('<Configure>', self._on_root_configure, add='+')
        except Exception:
            pass
        # Some Windows launch paths (shortcut / wrapper / session startup)
        # apply a maximized show state after Tk maps the window.  Re-check on
        # idle and shortly afterwards so the compact launcher-sized startup
        # window wins, matching scripts/launcher_ui.py.
        self._startup_guard_after_ids = []
        try:
            self._startup_guard_after_ids.append(
                self.root.after_idle(self._apply_compact_startup_window))
            self._startup_guard_after_ids.append(
                self.root.after(80, self._apply_compact_startup_window))
            self._startup_guard_after_ids.append(
                self.root.after(400, self._apply_compact_startup_window))
        except Exception:
            pass
        self._apply_dark_titlebar()
        try:
            self._titlebar_after = self.root.after(120, self._apply_dark_titlebar)
        except Exception:
            self._titlebar_after = None

    # -- localization -----------------------------------------------------
    def t(self, key, **variables):
        table = NATIVE_I18N.get(self.language, EN)
        text = table.get(key, EN.get(key, key))
        if variables:
            try:
                return text.format(**variables)
            except Exception:
                return text
        return text

    def error_text(self, error):
        code = getattr(error, 'code', '') or ''
        mapping = {
            'unauthorized': 'auth_failed',
            'credentials_unavailable': 'auth_failed',
            'gateway_unreachable': 'gateway_unreachable_msg',
            'gateway_unavailable': 'gateway_unreachable_msg',
            'timeout': 'request_timeout',
            'camera_not_open': 'camera_not_open',
            'no_camera': 'camera_not_open',
            'solver_unavailable': 'solve_solver_unavailable',
            'annotation_unavailable': 'annotation_unavailable',
            'tracking_required': 'goto_tracking_required',
            'below_horizon': 'goto_below_horizon_hint',
            'site_unavailable': 'goto_site_unavailable_hint',
            'no_still_format': 'no_still_format',
            'no_video_format': 'no_video_format',
        }
        if code in mapping:
            return self.t(mapping[code])
        message = getattr(error, 'message', None) or str(error) or code or 'error'
        if code in ('camera_switch_failed', 'camera_switched'):
            return str(message)
        return str(message)

    # -- thread-safe UI updates ------------------------------------------
    def _post(self, function, *args, **kwargs):
        if self._closed:
            return
        self._ui_queue.put((function, args, kwargs))

    def _pump(self):
        if self._closed:
            return
        try:
            for _ in range(120):
                function, args, kwargs = self._ui_queue.get_nowait()
                try:
                    function(*args, **kwargs)
                except Exception:
                    pass
        except queue.Empty:
            pass
        try:
            if not self._closed:
                self._after_id = self.root.after(self.UI_PUMP_INTERVAL_MS, self._pump)
        except Exception:
            pass

    def _run_background(self, function, on_success=None, on_error=None):
        def runner():
            try:
                result = function()
            except GatewayError as error:
                if on_error is not None:
                    self._post(on_error, error)
                return
            except Exception as error:
                wrapped = GatewayError('operation_failed', type(error).__name__ + ': ' + str(error))
                if on_error is not None:
                    self._post(on_error, wrapped)
                return
            if on_success is not None:
                self._post(on_success, result)
        thread = threading.Thread(target=runner, daemon=True)
        self._task_threads.append(thread)
        thread.start()
        return thread

    # -- Windows compact startup size ------------------------------------
    def _win32_window_frame(self):
        if os.name != 'nt':
            return 0
        try:
            frame = self.root.wm_frame()
            if not frame:
                return 0
            return int(str(frame), 16)
        except Exception:
            return 0

    def _apply_compact_startup_window(self):
        if self._closed:
            return
        try:
            state = str(self.root.state())
            user32 = None
            hwnd = 0
            if os.name == 'nt':
                try:
                    import ctypes
                    user32 = ctypes.windll.user32
                    hwnd = self._win32_window_frame()
                except Exception:
                    user32 = None
                    hwnd = 0
            zoomed_os = bool(user32 and hwnd and user32.IsZoomed(hwnd))
            if state in ('iconic', 'withdrawn') and not zoomed_os:
                return
            restored = False
            if state in ('zoomed', 'maximized'):
                self.root.state('normal')
                restored = True
            if zoomed_os:
                try:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    restored = True
                except Exception:
                    pass
            width = self.root.winfo_width()
            height = self.root.winfo_height()
            if (restored or width > self._initial_width or
                    height > self._initial_height):
                self.root.geometry('%dx%d' % (self._initial_width,
                                              self._initial_height))
        except Exception:
            pass

    # -- Windows dark title bar ------------------------------------------
    def _apply_dark_titlebar(self):
        if os.name != 'nt' or self._closed:
            return False
        try:
            import ctypes
            self.root.update_idletasks()
            hwnd = 0
            try:
                frame = self.root.wm_frame()
                if frame:
                    hwnd = int(str(frame), 16)
            except Exception:
                hwnd = 0
            if not hwnd:
                try:
                    hwnd = int(ctypes.windll.user32.GetParent(self.root.winfo_id()))
                except Exception:
                    hwnd = 0
            if not hwnd:
                return False
            dwm = ctypes.windll.dwmapi
            try:
                dwm.DwmSetWindowAttribute.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
                dwm.DwmSetWindowAttribute.restype = ctypes.c_long
            except Exception:
                pass
            value = ctypes.c_int(1)
            # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 10/11);
            # 19 = older builds; 35 = DWMWA_CAPTION_COLOR on Windows 11.
            for attribute in (20, 19):
                try:
                    dwm.DwmSetWindowAttribute(
                        ctypes.c_void_p(hwnd), ctypes.c_uint(attribute),
                        ctypes.byref(value), ctypes.sizeof(value))
                except Exception:
                    pass
            color = self.colors.get('header', '#101c2c').lstrip('#')
            if len(color) == 6:
                r, g, b = int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)
                colorref = ctypes.c_uint(r | (g << 8) | (b << 16))
                try:
                    dwm.DwmSetWindowAttribute(
                        ctypes.c_void_p(hwnd), ctypes.c_uint(35),
                        ctypes.byref(colorref), ctypes.sizeof(colorref))
                except Exception:
                    pass
            return True
        except Exception:
            return False

    # -- widget helpers ---------------------------------------------------
    def _font(self, key):
        if key == 'button_big':
            key = 'button_primary'
        return self.fonts.get(key) or self.fonts.get('body')

    def _label(self, parent, text='', style='body', color=None, **kwargs):
        options = {'text': text, 'bg': parent.cget('bg'),
                   'fg': color or self.colors['text'],
                   'font': self._font(style), 'anchor': 'w'}
        options.update(kwargs)
        return __import__('tkinter').Label(parent, **options)

    def _pill_text(self, label, ok):
        return '%s %s' % (label, '✓' if ok else '×')

    def _button(self, parent, text, command, kind='button', **kwargs):
        import tkinter as tk
        c = self.colors
        if kind == 'capture':
            bg, fg, hover = c['capture_bg'], c['capture_fg'], c['button_active']
        elif kind == 'stop':
            bg, fg, hover = c['stop_bg'], c['stop_fg'], c['danger']
        elif kind == 'primary':
            bg, fg, hover = c['accent'], c['bg'], c['text']
        else:
            bg, fg, hover = c['button'], c['text'], c['button_active']
        options = {
            'text': text, 'command': command, 'font': self._font('button'),
            'bg': bg, 'fg': fg, 'activebackground': hover, 'activeforeground': fg,
            'disabledforeground': c['disabled_fg'], 'relief': 'flat', 'bd': 0,
            'highlightthickness': 1, 'highlightbackground': c['line'],
            'highlightcolor': c['accent'], 'padx': self.px(12), 'pady': self.px(8),
            'cursor': 'hand2', 'takefocus': 0,
        }
        options.update(kwargs)
        button = tk.Button(parent, **options)
        try:
            button._normal_bg = bg
            button._normal_active_bg = hover
        except Exception:
            pass
        return button

    def _set_enabled(self, widget, enabled, disabled_bg=None):
        if widget is None:
            return
        try:
            if enabled:
                options = {'state': 'normal'}
                normal_bg = getattr(widget, '_normal_bg', None)
                if normal_bg:
                    options['bg'] = normal_bg
                    active_bg = getattr(widget, '_normal_active_bg', None)
                    if active_bg:
                        options['activebackground'] = active_bg
                widget.configure(**options)
            else:
                options = {'state': 'disabled'}
                if disabled_bg:
                    options['bg'] = disabled_bg
                widget.configure(**options)
        except Exception:
            pass

    def _option_menu(self, parent, var, values, command=None):
        import tkinter as tk
        c = self.colors
        opt = tk.OptionMenu(parent, var, *values)
        if command is not None:
            var.trace_add('write', lambda *_args, cb=command, v=var: cb(v.get()))
        opt.configure(bg=c['button'], fg=c['text'], activebackground=c['button_active'],
                      activeforeground=c['text'], disabledforeground=c['disabled_fg'],
                      font=self._font('body'),
                      highlightthickness=1, highlightbackground=c['line'],
                      relief='flat', bd=0, padx=self.px(10), pady=self.px(6),
                      cursor='hand2', takefocus=0)
        try:
            opt._normal_bg = c['button']
            opt._normal_active_bg = c['button_active']
        except Exception:
            pass
        try:
            menu = opt['menu']
            menu.configure(bg=c['panel'], fg=c['text'], activebackground=c['button_active'],
                           activeforeground=c['text'], font=self._font('body'))
        except Exception:
            pass
        return opt

    def _entry(self, parent, var=None, **kwargs):
        import tkinter as tk
        c = self.colors
        options = {
            'bg': c['input'], 'fg': c['text'], 'insertbackground': c['text'],
            'relief': 'flat', 'highlightthickness': 1, 'highlightbackground': c['line'],
            'highlightcolor': c['accent'], 'font': self._font('body'),
            'bd': self.px(6),
        }
        if var is not None:
            options['textvariable'] = var
        options.update(kwargs)
        return tk.Entry(parent, **options)

    def _card(self, title):
        import tkinter as tk
        c = self.colors
        card = tk.Frame(self.body, bg=c['panel'], highlightbackground=c['line'],
                        highlightthickness=1, padx=self.px(14), pady=self.px(12), bd=0)
        card.pack(fill='x', padx=self.px(14), pady=self.px(6))
        self._cards.append(card)
        head = tk.Frame(card, bg=c['panel'])
        head.pack(fill='x', pady=(0, self.px(6)))
        self._label(head, title, 'heading').pack(side='left')
        return card, head

    # -- UI construction --------------------------------------------------
    def _build_ui(self, width=None):
        import tkinter as tk
        c = self.colors
        self.root.configure(bg=c['bg'])
        self._widgets = {}
        self._compact = None
        self._widgets_ready = False
        self._cards = []
        self._wrap_labels = []
        self._wrap_always_labels = []
        self._preset_columns = 5
        self._preset_key = None
        self._gain_preset_key = None
        self._body_configure_size = None
        self._last_poll_signature = None
        self.format_rows = []
        self._binning_sync_key = None
        self._colour_sync_key = None
        self._output_sync_key = None
        self._output_display_map = {}
        self.catalog_shown = 0
        self._catalog_has_more = False

        header = tk.Frame(self.root, bg=c['header'])
        header.pack(fill='x', side='top')
        self.header = header
        row1 = tk.Frame(header, bg=c['header'], padx=self.px(14), pady=self.px(8))
        row1.pack(fill='x')
        self.title_row = row1

        theme_choices = [self.t('theme_' + name.replace('-', '_')) for name in THEME_ORDER]
        self.theme_var = tk.StringVar(value=theme_choices[THEME_ORDER.index(self.theme_name)])
        self.theme_menu = self._option_menu(row1, self.theme_var, theme_choices, self._on_theme_menu)
        self.theme_menu.pack(side='right', padx=(0, self.px(8)))
        self.stop_btn = self._button(row1, self.t('stop_mount'), self.stop_motion,
                                     kind='stop', font=self._font('button_big'),
                                     padx=self.px(16), pady=self.px(11))
        self.stop_btn.pack(side='right')

        pills = tk.Frame(header, bg=c['header'], padx=self.px(14), pady=0)
        pills.pack(fill='x', pady=(0, self.px(7)))
        self._pills_frame = pills
        self.conn_pill = self._label(
            pills, self._pill_text(self.t('ui'), False), 'small_bold',
            color=c['muted'], padx=self.px(7), pady=self.px(2),
            highlightbackground=c['line'], highlightthickness=1)
        self.conn_pill.pack(side='left', padx=(0, self.px(5)))
        self.camera_pill = self._label(
            pills, self._pill_text(self.t('camera'), False), 'small_bold',
            color=c['muted'], padx=self.px(7), pady=self.px(2),
            highlightbackground=c['line'], highlightthickness=1)
        self.camera_pill.pack(side='left', padx=(0, self.px(5)))
        self.mount_pill = self._label(
            pills, self._pill_text(self.t('mount'), False), 'small_bold',
            color=c['muted'], padx=self.px(7), pady=self.px(2),
            highlightbackground=c['line'], highlightthickness=1)
        self.mount_pill.pack(side='left')

        row2 = tk.Frame(header, bg=c['header'], padx=self.px(14), pady=0)
        row2.pack(fill='x', pady=(0, self.px(9)))
        self.action_row = row2
        self.action_buttons = tk.Frame(row2, bg=c['header'])
        self.action_buttons.pack(side='left')
        self.save_btn = self._button(self.action_buttons, self.t('save_view'), self.save_view,
                                     kind='capture', padx=self.px(10), pady=self.px(7))
        self.save_btn.pack(side='left', padx=(0, self.px(8)))
        self.raw_btn = self._button(self.action_buttons, self.t('raw_capture'), self.start_raw_capture,
                                    kind='capture', padx=self.px(10), pady=self.px(7))
        self.raw_btn.pack(side='left', padx=(0, self.px(12)))
        self.notice_label = self._label(row2, '', 'body', color=c['muted'], anchor='w')
        self.notice_label.pack(side='left', fill='x', expand=True)

        # Scrollable main body
        body_host = tk.Frame(self.root, bg=c['bg'])
        body_host.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(body_host, bg=c['bg'], highlightthickness=0, bd=0)
        self.scrollbar = tk.Scrollbar(body_host, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.scrollbar.pack(side='right', fill='y')
        self.body = tk.Frame(self.canvas, bg=c['bg'])
        self._body_window = self.canvas.create_window((0, 0), window=self.body, anchor='nw')
        self.body.bind('<Configure>', self._on_body_configure)
        self.canvas.bind('<Configure>', self._on_canvas_configure)

        self._build_camera_card()
        self._build_mount_card()
        self._build_solve_card()
        self._build_catalog_card()
        self._build_capture_card()
        self._build_focuser_card()
        self._populate_camera_menu()
        self._render_catalog_rows()
        if self._last_notice is not None:
            self.notice(*self._last_notice)
        self._render()
        self._widgets_ready = True
        self._apply_responsive_layout(width if width and width > 1 else self.px(WINDOW_WIDTH))
        self._install_pan_bindtags()
        self._apply_dark_titlebar()

    # -- responsive narrow layout ----------------------------------------
    def _on_root_configure(self, event=None):
        if self._closed or not self._widgets_ready:
            return
        try:
            if event is not None and getattr(event, 'widget', None) is not self.root:
                return
            width = int(self.root.winfo_width())
        except Exception:
            return
        if width > 1:
            self._apply_responsive_layout(width)

    def _apply_responsive_layout(self, width=None):
        if not self._widgets_ready:
            return
        try:
            width = int(width or 0)
        except (TypeError, ValueError):
            width = 0
        if width <= 1:
            try:
                width = int(self.root.winfo_width())
            except Exception:
                width = 0
        if width <= 1:
            width = self.px(WINDOW_WIDTH)
        compact = width < self.px(self.COMPACT_BREAKPOINT)
        changed = compact != self._compact
        self._compact = compact
        if changed:
            self._set_compact_structure(compact)
        self._update_responsive_text(width, compact)

    def _set_compact_structure(self, compact):
        pad = self.px(10 if compact else 14)
        for frame in (self.title_row, self._pills_frame, self.action_row):
            try:
                frame.configure(padx=pad)
            except Exception:
                pass
        try:
            self.title_row.configure(pady=self.px(6 if compact else 8))
            self.action_row.pack_configure(pady=(0, self.px(6 if compact else 9)))
            self._pills_frame.pack_configure(pady=(0, self.px(4 if compact else 7)))
            self.stop_btn.configure(pady=self.px(9 if compact else 11))
        except Exception:
            pass

        # Header row 1: no title text; wide aligns theme + stop right, compact
        # keeps theme small on the right and the red Stop mount button filling
        # the remaining width.
        for widget in (self.theme_menu, self.stop_btn):
            widget.pack_forget()
        if compact:
            self.theme_menu.pack(side='right', padx=(self.px(6), 0))
            self.stop_btn.pack(side='left', fill='x', expand=True)
        else:
            self.stop_btn.pack(side='right')
            self.theme_menu.pack(side='right', padx=(0, self.px(8)))

        # Status pills stay in a single compact row: label + check/cross only,
        # with a smaller font, so no driver names or verbose state text widen
        # the header at either width.
        pills_widgets = (self.conn_pill, self.camera_pill, self.mount_pill)
        for index, widget in enumerate(pills_widgets):
            try:
                manager = widget.winfo_manager()
            except Exception:
                manager = ''
            if manager == 'grid':
                widget.grid_forget()
                manager = ''
            last = index == len(pills_widgets) - 1
            options = {'side': 'left', 'padx': (0, 0 if last else self.px(5)),
                       'pady': 0}
            if manager == 'pack':
                widget.pack_configure(**options)
            else:
                widget.pack(**options)
            widget.configure(pady=self.px(2))

        # Header action row: Save view + Raw capture share a full row, notice
        # wraps below in compact mode.  Keep an empty notice row hidden in
        # compact mode so more of the scrollable cards fits at launcher size.
        for widget in (self.action_buttons, self.notice_label):
            widget.pack_forget()
        if compact:
            self.action_buttons.pack(side='top', fill='x')
            if self._notice_text():
                self.notice_label.pack(side='top', fill='x', pady=(self.px(4), 0))
        else:
            self.action_buttons.pack(side='left')
            self.notice_label.pack(side='left', fill='x', expand=True)
        self.save_btn.pack_forget()
        self.raw_btn.pack_forget()
        if compact:
            self.save_btn.pack(side='left', fill='x', expand=True,
                               padx=(0, self.px(8)))
            self.raw_btn.pack(side='left', fill='x', expand=True)
        else:
            self.save_btn.pack(side='left', padx=(0, self.px(8)))
            self.raw_btn.pack(side='left', padx=(0, self.px(12)))

        margin = self.px(10 if compact else 14)
        card_pad = self.px(12 if compact else 14)
        for card in self._cards:
            try:
                card.configure(padx=card_pad)
                card.pack_configure(padx=margin)
            except Exception:
                pass

        # Camera selector and exposure apply/presets reflow for narrow width.
        for widget in (self.camera_menu, self.camera_switch_btn):
            widget.pack_forget()
        if compact:
            self.camera_menu.pack(side='top', fill='x')
            self.camera_switch_btn.pack(side='top', fill='x', pady=(self.px(6), 0))
        else:
            self.camera_menu.pack(side='left', fill='x', expand=True)
            self.camera_switch_btn.pack(side='left', padx=(self.px(8), 0))
        try:
            self.camera_menu.configure(width=16 if compact else 0)
        except Exception:
            pass

        for apply_btn, presets in (
                (self.exposure_apply_btn, self.exposure_presets),
                (self.gain_apply_btn, self.gain_presets)):
            apply_btn.pack_forget()
            presets.pack_forget()
            if compact:
                apply_btn.pack(side='top', fill='x', pady=(0, self.px(6)))
                presets.pack(side='top', fill='x')
            else:
                apply_btn.pack(side='left')
                presets.pack(side='left', padx=(self.px(8), 0),
                               fill='x', expand=True)

        for row, label, menu, button in getattr(self, 'format_rows', []):
            for widget in (label, menu, button):
                widget.pack_forget()
            if compact:
                label.pack(side='top', anchor='w')
                menu.pack(side='left', fill='x', expand=True)
                button.pack(side='left', padx=(self.px(6), 0), pady=(self.px(3), 0))
            else:
                label.pack(side='left', padx=(0, self.px(6)))
                menu.pack(side='left', fill='x', expand=True)
                button.pack(side='left', padx=(self.px(6), 0))
            try:
                menu.configure(width=14 if compact else 0)
            except Exception:
                pass

        for actions, buttons in (
                (getattr(self, 'still_actions', None),
                 (getattr(self, 'still_capture_btn', None),
                  getattr(self, 'still_cancel_btn', None))),
                (getattr(self, 'record_actions', None),
                 (getattr(self, 'record_start_btn', None),
                  getattr(self, 'record_stop_btn', None)))):
            if actions is None or any(button is None for button in buttons):
                continue
            for button in buttons:
                button.pack_forget()
            if compact:
                buttons[0].pack(side='left', fill='x', expand=True,
                                padx=(0, self.px(6)))
                buttons[1].pack(side='left', fill='x', expand=True)
            else:
                buttons[0].pack(side='left', padx=(0, self.px(8)))
                buttons[1].pack(side='left')

        if hasattr(self, 'focuser_step_input'):
            self.focuser_step_input.pack_forget()
            self.focuser_step_buttons.pack_forget()
            self.focuser_minus_btn.pack_forget()
            self.focuser_plus_btn.pack_forget()
            if compact:
                self.focuser_step_input.pack(side='top', fill='x')
                self.focuser_step_buttons.pack(side='top', fill='x', pady=(self.px(4), 0))
                self.focuser_minus_btn.pack(side='left', fill='x', expand=True,
                                            padx=(0, self.px(4)))
                self.focuser_plus_btn.pack(side='left', fill='x', expand=True)
            else:
                self.focuser_step_input.pack(side='left')
                self.focuser_step_buttons.pack(side='left')
                self.focuser_minus_btn.pack(side='left', padx=(0, self.px(4)))
                self.focuser_plus_btn.pack(side='left')

        if hasattr(self, 'focuser_stop_btn'):
            self.focuser_stop_btn.pack_forget()
            if compact:
                self.focuser_stop_btn.pack(side='top', fill='x')
            else:
                self.focuser_stop_btn.pack(side='left')

        # Mount Tracking row and catalog search/actions stack cleanly.
        self.tracking_btn.pack_forget()
        if compact:
            self.tracking_btn.pack(side='top', fill='x', pady=(0, self.px(6)))
        else:
            self.tracking_btn.pack(side='left')

        for widget in (self.annotate_btn, self.solve_sync_btn, self.solve_btn):
            widget.pack_forget()
        if compact:
            self.annotate_btn.pack(side='top', fill='x')
            self.solve_sync_btn.pack(side='left', fill='x', expand=True,
                                     pady=(self.px(6), 0), padx=(0, self.px(6)))
            self.solve_btn.pack(side='left', fill='x', expand=True,
                                pady=(self.px(6), 0))
        else:
            self.annotate_btn.pack(side='left')
            self.solve_sync_btn.pack(side='left', padx=(self.px(8), 0))
            self.solve_btn.pack(side='left', padx=(self.px(8), 0))

        if hasattr(self, 'kind_bar'):
            if compact:
                for col in range(6):
                    self.kind_bar.grid_columnconfigure(
                        col, weight=1, uniform='catalog_kind')
                layout = ((0, 0, 2), (0, 2, 2), (0, 4, 2),
                          (1, 0, 3), (1, 3, 3))
            else:
                for col in range(6):
                    self.kind_bar.grid_columnconfigure(
                        col, weight=(1 if col < 5 else 0),
                        uniform=('catalog_kind' if col < 5 else ''))
                layout = ((0, 0, 1), (0, 1, 1), (0, 2, 1),
                          (0, 3, 1), (0, 4, 1))
            for button, (row, col, span) in zip(self.kind_buttons, layout):
                button.grid_configure(
                    row=row, column=col, columnspan=span, sticky='ew',
                    padx=self.px(1),
                    pady=(self.px(3) if row else 0, 0))

        for widget in (self.goto_btn, self.catalog_more_btn,
                       self.catalog_visibility_label):
            widget.pack_forget()
        if compact:
            self.goto_btn.pack(side='top', fill='x')
            if self._catalog_has_more:
                self.catalog_more_btn.pack(side='top', fill='x', pady=(self.px(4), 0))
            self.catalog_visibility_label.pack(side='top', fill='x', pady=(self.px(4), 0))
        else:
            self.goto_btn.pack(side='left')
            if self._catalog_has_more:
                self.catalog_more_btn.pack(side='left', padx=(self.px(8), 0))
            self.catalog_visibility_label.pack(
                side='left', padx=(self.px(10), 0), fill='x', expand=True)

        # Preset grid columns change between 5 (wide) and 3 (compact); refresh
        # rendered labels/pills so compact truncation limits are applied.
        self._preset_key = None
        self._gain_preset_key = None
        self._render()

    def _update_responsive_text(self, width, compact):
        margin = 10 if compact else 14
        card_pad = 12 if compact else 14
        # Canvas is narrower than the window by the vertical scrollbar;
        # keep a little slack so wrapped labels never widen the content.
        content_width = max(
            self.px(120),
            width - self.px(26) - 2 * self.px(margin) - 2 * self.px(card_pad))
        for label in getattr(self, '_wrap_always_labels', []):
            try:
                label.configure(wraplength=content_width, justify='left')
            except Exception:
                pass
        if compact:
            notice_width = max(self.px(120), width - self.px(28))
            for label in getattr(self, '_wrap_labels', []):
                try:
                    label.configure(wraplength=content_width, justify='left')
                except Exception:
                    pass
            try:
                self.notice_label.configure(wraplength=notice_width, justify='left')
            except Exception:
                pass
        else:
            for label in getattr(self, '_wrap_labels', []):
                try:
                    label.configure(wraplength=0, justify='left')
                except Exception:
                    pass
            try:
                self.notice_label.configure(wraplength=0, justify='left')
            except Exception:
                pass

    def _on_body_configure(self, event=None):
        size = None
        if event is not None:
            try:
                size = (int(event.width), int(event.height))
            except (TypeError, ValueError, AttributeError):
                size = None
        if size is not None and size == getattr(
                self, '_body_configure_size', None):
            return
        if size is not None:
            self._body_configure_size = size
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        except Exception:
            pass

    def _on_canvas_configure(self, event=None):
        try:
            width = event.width if event is not None else self.canvas.winfo_width()
            self.canvas.itemconfigure(self._body_window, width=max(1, width))
        except Exception:
            pass

    def _on_mousewheel(self, event):
        if self._closed:
            return 'break'
        try:
            if event.delta:
                steps = -1 * int(event.delta / 120) if abs(event.delta) >= 120 else (
                    -1 if event.delta > 0 else 1)
                self.canvas.yview_scroll(steps, 'units')
        except Exception:
            pass
        return 'break'

    def _on_mousewheel_up(self, event=None):
        if self._closed:
            return 'break'
        try:
            self.canvas.yview_scroll(-3, 'units')
        except Exception:
            pass
        return 'break'

    def _on_mousewheel_down(self, event=None):
        if self._closed:
            return 'break'
        try:
            self.canvas.yview_scroll(3, 'units')
        except Exception:
            pass
        return 'break'

    # -- finger touch / mouse drag scrolling ------------------------------
    def _bind_pan_scroll_classes(self):
        try:
            self.root.bind_class(PAN_SCROLL_TAG, '<ButtonPress-1>', self._on_pan_press)
            self.root.bind_class(PAN_SCROLL_TAG, '<B1-Motion>', self._on_pan_motion)
            self.root.bind_class(PAN_SCROLL_TAG, '<ButtonRelease-1>', self._on_pan_release)
            self.root.bind_class(LIST_PAN_TAG, '<ButtonPress-1>', self._on_list_pan_press)
            self.root.bind_class(LIST_PAN_TAG, '<B1-Motion>', self._on_list_pan_motion)
            self.root.bind_class(LIST_PAN_TAG, '<ButtonRelease-1>', self._on_list_pan_release)
            self.root.bind('<ButtonRelease-1>', self._on_global_pointer_release, add='+')
        except Exception:
            pass

    def _pan_threshold(self):
        return max(6, self.px(6))

    def _tag_pan_widget(self, widget, tag=PAN_SCROLL_TAG):
        try:
            if getattr(widget, '_no_pan_scroll', False):
                return
            if widget.winfo_class() in PAN_EXCLUDED_CLASSES:
                return
            tags = list(widget.bindtags())
            if tag not in tags:
                tags.insert(1, tag)
                widget.bindtags(tuple(tags))
        except Exception:
            pass

    def _tag_pan_tree(self, widget):
        try:
            cls = widget.winfo_class()
        except Exception:
            return
        if getattr(widget, '_no_pan_scroll', False):
            return
        if cls in PAN_EXCLUDED_CLASSES:
            return
        self._tag_pan_widget(widget)
        try:
            children = list(widget.winfo_children())
        except Exception:
            return
        for child in children:
            self._tag_pan_tree(child)

    def _install_pan_bindtags(self):
        self._tag_pan_tree(self.root)
        try:
            listbox = self.catalog_list
            tags = list(listbox.bindtags())
            if LIST_PAN_TAG not in tags:
                tags.insert(1, LIST_PAN_TAG)
                listbox.bindtags(tuple(tags))
        except Exception:
            pass

    def _canvas_scroll_metrics(self):
        try:
            bbox = self.canvas.bbox('all')
        except Exception:
            bbox = None
        if bbox:
            region_h = max(1.0, float(bbox[3] - bbox[1]))
        else:
            try:
                region_h = max(1.0, float(self.body.winfo_reqheight()))
            except Exception:
                region_h = 1.0
        try:
            view_h = max(1.0, float(self.canvas.winfo_height()))
        except Exception:
            view_h = 1.0
        return region_h, view_h

    def _canvas_top_px(self):
        try:
            return float(self.canvas.canvasy(0))
        except Exception:
            return 0.0

    def _scroll_canvas_to_px(self, top_px, metrics=None):
        if metrics is not None:
            region_h, view_h = metrics
        else:
            region_h, view_h = self._canvas_scroll_metrics()
        max_top = max(0.0, region_h - view_h)
        clamped = min(max(0.0, float(top_px)), max_top)
        try:
            self.canvas.yview_moveto(clamped / region_h)
        except Exception:
            pass

    def _cancel_pan_flush(self):
        job = getattr(self, '_pan_flush_after', None)
        self._pan_flush_after = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        for state in (getattr(self, '_pan_state', None),
                      getattr(self, '_list_pan_state', None)):
            if isinstance(state, dict):
                state.pop('pending_top', None)

    def _queue_pan_scroll(self, state, target_top, immediate=False):
        state['pending_top'] = float(target_top)
        if immediate:
            self._flush_pan_scroll()
            return
        if getattr(self, '_pan_flush_after', None) is not None:
            return
        try:
            self._pan_flush_after = self.root.after(
                PAN_FLUSH_INTERVAL_MS, self._flush_pan_scroll)
        except Exception:
            self._pan_flush_after = None
            self._flush_pan_scroll()

    def _flush_pan_scroll(self):
        job = getattr(self, '_pan_flush_after', None)
        self._pan_flush_after = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        if self._closed:
            return
        state = self._pan_state
        if state is None:
            state = self._list_pan_state
        if not isinstance(state, dict):
            return
        top = state.pop('pending_top', None)
        if top is None:
            return
        self._scroll_canvas_to_px(top, state.get('metrics'))

    def _cancel_pressed_pan_widget(self, state):
        if not state or state.get('cancelled'):
            return
        state['cancelled'] = True
        widget = state.get('widget')
        if widget is None:
            return
        try:
            if widget.winfo_class() != 'Button':
                return
            state_name = state.get('orig_state') or 'normal'
            widget.configure(state=state_name)
            try:
                current = self.root.tk.call('set', '::tk::Priv(buttonWindow)')
            except Exception:
                current = None
            if current is not None and str(current) == str(widget):
                self.root.tk.call('set', '::tk::Priv(buttonWindow)', '')
        except Exception:
            pass

    def _on_pan_press(self, event):
        if self._closed:
            return None
        self._cancel_pan_flush()
        widget = getattr(event, 'widget', None)
        if widget is None:
            return None
        state = {
            'widget': widget,
            'start_x': event.x_root,
            'start_y': event.y_root,
            'start_top': self._canvas_top_px(),
            'metrics': self._canvas_scroll_metrics(),
            'dragging': False,
            'cancelled': False,
            'orig_state': None,
            'pending_top': None,
            'scroll_started': False,
        }
        try:
            if widget.winfo_class() == 'Button':
                state['orig_state'] = str(widget.cget('state'))
        except Exception:
            pass
        self._pan_state = state
        self._list_pan_state = None
        return None

    def _on_pan_motion(self, event):
        state = self._pan_state
        if state is None or self._closed:
            return None
        try:
            dx = event.x_root - state['start_x']
            dy = event.y_root - state['start_y']
        except Exception:
            return None
        if not state.get('dragging'):
            threshold = self._pan_threshold()
            if abs(dy) < threshold:
                return None
            state['dragging'] = True
            self._cancel_pressed_pan_widget(state)
        self._queue_pan_scroll(
            state, state['start_top'] - dy,
            immediate=not state.get('scroll_started'))
        state['scroll_started'] = True
        return 'break'

    def _on_pan_release(self, event):
        state = self._pan_state
        if state is None or self._closed:
            self._pan_state = None
            return None
        if state.get('dragging'):
            self._flush_pan_scroll()
            self._pan_state = None
            self._cancel_pressed_pan_widget(state)
            return 'break'
        self._pan_state = None
        self._cancel_pan_flush()
        return None

    def _on_global_pointer_release(self, event=None):
        if self._closed:
            return None
        state = self._pan_state
        if state is not None:
            if state.get('dragging'):
                self._flush_pan_scroll()
            self._pan_state = None
            self._cancel_pan_flush()
            if state.get('dragging'):
                self._cancel_pressed_pan_widget(state)
        list_state = self._list_pan_state
        if list_state is not None:
            if (list_state.get('dragging') and
                    list_state.get('page_mode')):
                self._flush_pan_scroll()
            self._list_pan_state = None
            self._cancel_pan_flush()
        return None

    def _list_row_height(self):
        try:
            height = float(self._font('body').metrics('linespace'))
            if height > 2:
                return height + self.px(2)
        except Exception:
            pass
        return max(1.0, float(self.px(20)))

    def _on_list_pan_press(self, event):
        if self._closed:
            return 'break'
        if getattr(event, 'widget', None) is not self.catalog_list:
            return None
        self._cancel_pan_flush()
        self._pan_state = None
        page_mode = True
        try:
            first, last = self.catalog_list.yview()
            page_mode = (float(last) - float(first)) >= 0.9999
        except Exception:
            page_mode = True
        self._list_pan_state = {
            'start_x': event.x_root,
            'start_y': event.y_root,
            'last_y': event.y_root,
            'accum': 0.0,
            'dragging': False,
            'page_mode': page_mode,
            'page_top': self._canvas_top_px(),
            'metrics': self._canvas_scroll_metrics(),
            'pending_top': None,
            'scroll_started': False,
        }
        return 'break'

    def _on_list_pan_motion(self, event):
        state = self._list_pan_state
        if state is None or self._closed:
            return 'break'
        try:
            dx = event.x_root - state['start_x']
            total_dy = event.y_root - state['start_y']
            step_dy = event.y_root - state['last_y']
            state['last_y'] = event.y_root
        except Exception:
            return 'break'
        if not state.get('dragging'):
            threshold = self._pan_threshold()
            if abs(total_dy) < threshold or abs(total_dy) < abs(dx):
                return 'break'
            state['dragging'] = True
        if state.get('page_mode'):
            self._queue_pan_scroll(
                state, state.get('page_top', 0.0) - total_dy,
                immediate=not state.get('scroll_started'))
            state['scroll_started'] = True
            return 'break'
        row_h = self._list_row_height()
        state['accum'] = float(state.get('accum', 0.0)) + step_dy
        try:
            while state['accum'] <= -row_h:
                self.catalog_list.yview_scroll(1, 'units')
                state['accum'] += row_h
            while state['accum'] >= row_h:
                self.catalog_list.yview_scroll(-1, 'units')
                state['accum'] -= row_h
        except Exception:
            pass
        return 'break'

    def _on_list_pan_release(self, event):
        state = self._list_pan_state
        if state is None or self._closed:
            self._list_pan_state = None
            return 'break'
        if state.get('dragging'):
            if state.get('page_mode'):
                self._flush_pan_scroll()
            self._list_pan_state = None
            self._cancel_pan_flush()
            return 'break'
        self._list_pan_state = None
        self._cancel_pan_flush()
        try:
            index = self.catalog_list.nearest(event.y)
            if 0 <= index < int(self.catalog_list.size()):
                self.catalog_list.selection_clear(0, 'end')
                self.catalog_list.selection_set(index)
                self.catalog_list.activate(index)
                self.catalog_list.focus_set()
        except Exception:
            pass
        return 'break'

    def _reset_pointer_scroll(self):
        self._cancel_pan_flush()
        state = self._pan_state
        self._pan_state = None
        if state is not None and state.get('dragging'):
            self._cancel_pressed_pan_widget(state)
        self._list_pan_state = None

    def _build_camera_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('camera'))
        self.camera_state_label = self._label(head, '', 'small_bold', color=c['muted'])
        self.camera_state_label.pack(side='right')

        self.camera_card = card
        sel_row = tk.Frame(card, bg=c['panel'])
        sel_row.pack(fill='x', pady=(0, self.px(6)))
        self.camera_select_row = sel_row
        self.camera_choice_var = tk.StringVar(value='')
        self.camera_menu = self._option_menu(sel_row, self.camera_choice_var, ['—'])
        self.camera_choice_var.trace_add('write', self._on_camera_choice_changed)
        self.camera_menu.pack(side='left', fill='x', expand=True)
        self.camera_switch_btn = self._button(sel_row, self.t('switch_camera'), self.switch_camera)
        self.camera_switch_btn.pack(side='left', padx=(self.px(8), 0))

        self.exposure_value = self._label(card, '—', 'body_bold')
        self.exposure_value.pack(anchor='w')
        self.exposure_scale = tk.Scale(
            card, orient='horizontal', from_=0, to=1000, showvalue=False,
            bg=c['muted'], troughcolor=c['track'], activebackground=c['accent'],
            highlightthickness=0, bd=0, sliderrelief='flat', width=self.px(18),
            sliderlength=self.px(36), command=self._on_exposure_scale)
        self.exposure_scale.pack(fill='x', pady=(0, self.px(4)))
        exp_row = tk.Frame(card, bg=c['panel'])
        exp_row.pack(fill='x', pady=(0, self.px(8)))
        self.exposure_row = exp_row
        self.exposure_apply_btn = self._button(
            exp_row, self.t('apply_exposure'), lambda: self.apply_pending('Exposure'),
            kind='primary')
        self.exposure_apply_btn.pack(side='left')
        self.exposure_presets = tk.Frame(exp_row, bg=c['panel'])
        self.exposure_presets.pack(side='left', padx=(self.px(8), 0), fill='x', expand=True)
        self._exposure_preset_buttons = {}

        self.gain_value = self._label(card, '—', 'body_bold')
        self.gain_value.pack(anchor='w')
        self.gain_scale = tk.Scale(
            card, orient='horizontal', from_=0, to=1000, showvalue=False,
            bg=c['muted'], troughcolor=c['track'], activebackground=c['accent'],
            highlightthickness=0, bd=0, sliderrelief='flat', width=self.px(18),
            sliderlength=self.px(36), command=self._on_gain_scale)
        self.gain_scale.pack(fill='x', pady=(0, self.px(4)))
        gain_row = tk.Frame(card, bg=c['panel'])
        gain_row.pack(fill='x')
        self.gain_row = gain_row
        self.gain_apply_btn = self._button(
            gain_row, self.t('apply_gain'), lambda: self.apply_pending('Gain'), kind='primary')
        self.gain_apply_btn.pack(side='left')
        self.gain_presets = tk.Frame(gain_row, bg=c['panel'])
        self.gain_presets.pack(side='left', padx=(self.px(8), 0), fill='x', expand=True)
        self._gain_preset_buttons = {}

        separator = tk.Frame(card, bg=c['line'], height=1)
        separator.pack(fill='x', pady=(self.px(8), self.px(6)))
        self.format_title_label = self._label(card, self.t('format_title'), 'body_bold')
        self.format_title_label.pack(anchor='w')
        self.format_summary_label = self._label(
            card, self.t('format_summary', value=self.t('unavailable')), 'small',
            color=c['muted'])
        self.format_summary_label.pack(anchor='w', pady=(0, self.px(6)))
        self._wrap_labels.append(self.format_summary_label)

        def format_row(label_text, var, command):
            row = tk.Frame(card, bg=c['panel'])
            row.pack(fill='x', pady=(0, self.px(4)))
            label = self._label(row, label_text, 'small', color=c['muted'])
            menu = self._option_menu(row, var, ['—'])
            button = self._button(row, self.t('apply'), command, padx=self.px(8),
                                  pady=self.px(4), font=self._font('small_bold'))
            label.pack(side='left', padx=(0, self.px(6)))
            menu.pack(side='left', fill='x', expand=True)
            button.pack(side='left', padx=(self.px(6), 0))
            self.format_rows.append((row, label, menu, button))
            return label, menu, button

        self.binning_var = tk.StringVar(value='—')
        self.colour_space_var = tk.StringVar(value='—')
        self.output_format_var = tk.StringVar(value='—')
        self.binning_label, self.binning_menu, self.binning_apply_btn = format_row(
            self.t('binning') + ': —', self.binning_var, self._apply_binning)
        self.colour_label, self.colour_menu, self.colour_apply_btn = format_row(
            self.t('colour_space') + ': —', self.colour_space_var, self._apply_colour_space)
        self.output_label, self.output_menu, self.output_apply_btn = format_row(
            self.t('output_format') + ': —', self.output_format_var, self._apply_output_format)

    def _build_capture_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('capture_card'))
        self.capture_card = card
        self.capture_summary_label = self._label(head, '—', 'small_bold', color=c['muted'])
        self.capture_summary_label.pack(side='right')
        self.capture_format_note_label = self._label(
            card, self.t('capture_note_unknown'), 'small', color=c['muted'])
        self.capture_format_note_label.pack(anchor='w', pady=(0, self.px(6)))

        still_sec = tk.Frame(card, bg=c['panel'])
        still_sec.pack(fill='x', pady=(0, self.px(6)))
        self.still_section = still_sec
        still_head = tk.Frame(still_sec, bg=c['panel'])
        still_head.pack(fill='x')
        self._label(still_head, self.t('still_section'), 'body_bold').pack(side='left')
        self.still_state_label = self._label(
            still_head, self.t('capture_idle'), 'small_bold', color=c['muted'])
        self.still_state_label.pack(side='right')
        self.still_info_label = self._label(
            still_sec, self.t('still_none'), 'small', color=c['muted'])
        self.still_info_label.pack(anchor='w', pady=(self.px(2), self.px(4)))
        still_actions = tk.Frame(still_sec, bg=c['panel'])
        still_actions.pack(fill='x')
        self.still_actions = still_actions
        self.still_capture_btn = self._button(
            still_actions, self.t('still_capture_action'), self.start_raw_capture,
            kind='capture', padx=self.px(8), pady=self.px(7))
        self.still_capture_btn.pack(side='left', padx=(0, self.px(8)))
        self.still_cancel_btn = self._button(
            still_actions, self.t('cancel'), self.cancel_raw_still,
            padx=self.px(8), pady=self.px(7))
        self.still_cancel_btn.pack(side='left')
        self.still_reason_label = self._label(still_sec, '', 'small', color=c['warn'])

        separator = tk.Frame(card, bg=c['line'], height=1)
        separator.pack(fill='x', pady=self.px(6))

        rec_sec = tk.Frame(card, bg=c['panel'])
        rec_sec.pack(fill='x')
        self.recording_section = rec_sec
        rec_head = tk.Frame(rec_sec, bg=c['panel'])
        rec_head.pack(fill='x')
        self._label(rec_head, self.t('recording_section'), 'body_bold').pack(side='left')
        self.record_state_label = self._label(
            rec_head, self.t('rec_idle'), 'small_bold', color=c['muted'])
        self.record_state_label.pack(side='right')
        self.record_info_label = self._label(
            rec_sec, self.t('record_none'), 'small', color=c['muted'])
        self.record_info_label.pack(anchor='w', pady=(self.px(2), self.px(4)))
        duration_row = tk.Frame(rec_sec, bg=c['panel'])
        duration_row.pack(fill='x', pady=(0, self.px(4)))
        self._label(duration_row, self.t('record_duration'), 'small',
                    color=c['muted']).pack(side='left', padx=(0, self.px(6)))
        self._syncing_capture_vars = True
        self.record_duration_var = tk.StringVar(value=self._record_duration_text)
        self._syncing_capture_vars = False
        self.record_duration_entry = self._entry(
            duration_row, self.record_duration_var, width=6, font=self._font('body'))
        self.record_duration_entry.pack(side='left')
        self._label(duration_row, self.t('seconds_unit'), 'small',
                    color=c['muted']).pack(side='left', padx=(self.px(4), 0))
        self.record_duration_var.trace_add('write', self._on_record_duration_changed)
        rec_actions = tk.Frame(rec_sec, bg=c['panel'])
        rec_actions.pack(fill='x')
        self.record_actions = rec_actions
        self.record_start_btn = self._button(
            rec_actions, self.t('start_recording'), self.start_recording,
            kind='capture', padx=self.px(8), pady=self.px(7))
        self.record_start_btn.pack(side='left', padx=(0, self.px(8)))
        self.record_stop_btn = self._button(
            rec_actions, self.t('stop_recording'), self.stop_recording,
            kind='stop', padx=self.px(8), pady=self.px(7))
        self.record_stop_btn.pack(side='left')
        self.record_reason_label = self._label(rec_sec, '', 'small', color=c['warn'])
        self._wrap_labels.extend([
            self.still_reason_label, self.record_reason_label])
        self._wrap_always_labels.extend([
            self.capture_format_note_label, self.still_info_label,
            self.record_info_label])

    def _build_focuser_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('focuser_card'))
        self.focuser_card = card
        self.focuser_state_label = self._label(head, '—', 'small_bold', color=c['muted'])
        self.focuser_state_label.pack(side='right')
        self.focuser_name_label = self._label(
            card, self.t('focuser_not_selected'), 'body_bold')
        self.focuser_name_label.pack(anchor='w')
        self.focuser_info_label = self._label(card, '—', 'small', color=c['muted'])
        self.focuser_info_label.pack(anchor='w', pady=(0, self.px(6)))

        target_row = tk.Frame(card, bg=c['panel'])
        target_row.pack(fill='x', pady=(0, self.px(4)))
        self.focuser_target_row = target_row
        self._label(target_row, self.t('focuser_target_label'), 'small',
                    color=c['muted']).pack(side='left', padx=(0, self.px(6)))
        self._syncing_focuser_vars = True
        self.focuser_target_var = tk.StringVar(value=self._focuser_target_text)
        self.focuser_step_var = tk.StringVar(value=self._focuser_step_text)
        self._syncing_focuser_vars = False
        self.focuser_target_entry = self._entry(
            target_row, self.focuser_target_var, width=9, font=self._font('body'))
        self.focuser_target_entry.pack(side='left')
        self.focuser_move_btn = self._button(
            target_row, self.t('focuser_move'), self.move_focuser_from_entry,
            kind='primary', padx=self.px(12), pady=self.px(7),
            font=self._font('button'))
        self.focuser_move_btn.pack(side='left', padx=(self.px(6), 0))
        self.focuser_target_var.trace_add('write', self._on_focuser_target_changed)

        step_row = tk.Frame(card, bg=c['panel'])
        step_row.pack(fill='x', pady=(0, self.px(4)))
        self.focuser_step_row = step_row
        self.focuser_step_input = tk.Frame(step_row, bg=c['panel'])
        self.focuser_step_input.pack(side='left')
        self._label(self.focuser_step_input, self.t('focuser_step_label'), 'small',
                    color=c['muted']).pack(side='left', padx=(0, self.px(6)))
        self.focuser_step_entry = self._entry(
            self.focuser_step_input, self.focuser_step_var, width=6,
            font=self._font('body'))
        self.focuser_step_entry.pack(side='left')
        self._label(self.focuser_step_input, self.t('focuser_steps_unit'), 'small',
                    color=c['muted']).pack(side='left', padx=(self.px(4), self.px(6)))
        self.focuser_step_buttons = tk.Frame(step_row, bg=c['panel'])
        self.focuser_step_buttons.pack(side='left')
        self.focuser_minus_btn = self._button(
            self.focuser_step_buttons, self.t('focuser_step_minus'),
            lambda: self.step_focuser(-1), padx=self.px(12), pady=self.px(10),
            font=self._font('button'))
        self.focuser_minus_btn.pack(side='left', padx=(0, self.px(4)))
        self.focuser_plus_btn = self._button(
            self.focuser_step_buttons, self.t('focuser_step_plus'),
            lambda: self.step_focuser(1), padx=self.px(12), pady=self.px(10),
            font=self._font('button'))
        self.focuser_plus_btn.pack(side='left')
        self.focuser_step_var.trace_add('write', self._on_focuser_step_changed)

        stop_row = tk.Frame(card, bg=c['panel'])
        stop_row.pack(fill='x', pady=(0, self.px(4)))
        self.focuser_stop_row = stop_row
        self.focuser_stop_btn = self._button(
            stop_row, self.t('focuser_stop'), self.stop_focuser,
            padx=self.px(14), pady=self.px(9))
        self.focuser_stop_btn.pack(side='left')
        self.focuser_note_label = self._label(card, '', 'small', color=c['muted'])
        self.focuser_note_label.pack(anchor='w')
        self._wrap_labels.append(self.focuser_info_label)
        self._wrap_always_labels.append(self.focuser_note_label)

    def _build_mount_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('mount'))
        self.mount_card = card
        self.mount_state_label = self._label(head, '', 'small_bold', color=c['muted'])
        self.mount_state_label.pack(side='right')
        self.mount_name_label = self._label(card, '', 'body_bold')
        self.mount_name_label.pack(anchor='w')
        self.mount_info_label = self._label(card, '', 'small', color=c['muted'])
        self.mount_info_label.pack(anchor='w', pady=(0, self.px(6)))

        self.tracking_btn = self._button(card, self.t('tracking_unavailable'), self.toggle_tracking)
        self.tracking_btn.pack(side='left')

    def _build_solve_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('solve_card'))
        self.solve_card = card
        self.sharpcap_state_label = self._label(head, '—', 'small_bold', color=c['muted'])
        self.sharpcap_state_label.pack(side='right')
        self.sharpcap_status_label = self._label(
            card, self.t('sharpcap_status_unknown'), 'small', color=c['muted'])
        self.sharpcap_status_label.pack(anchor='w', pady=(0, self.px(6)))
        buttons = tk.Frame(card, bg=c['panel'])
        buttons.pack(fill='x')
        self.solve_buttons = buttons
        self.annotate_btn = self._button(
            buttons, self.t('deep_sky_annotation'), self.toggle_annotation, kind='primary')
        self.annotate_btn.pack(side='left')
        self.solve_sync_btn = self._button(
            buttons, self.t('solve_and_sync'), self.solve_and_sync)
        self.solve_sync_btn.pack(side='left', padx=(self.px(8), 0))
        self.solve_btn = self._button(buttons, self.t('solve'), self.run_solve)
        self.solve_btn.pack(side='left', padx=(self.px(8), 0))
        note = getattr(self, '_solve_note', '')
        self.solve_note_label = self._label(card, note, 'small', color=c['muted'])
        if note:
            self.solve_note_label.pack(anchor='w', pady=(self.px(6), 0))

    def _build_catalog_card(self):
        import tkinter as tk
        c = self.colors
        card, head = self._card(self.t('catalog'))
        self.catalog_card = card
        search_row = tk.Frame(card, bg=c['panel'])
        search_row.pack(fill='x', pady=(0, self.px(6)))
        self.catalog_search_row = search_row
        self.search_var = tk.StringVar(value='')
        self.search_entry = self._entry(
            search_row, self.search_var, width=16, font=self._font('body'))
        self.search_entry.pack(side='left', fill='x', expand=True)
        self.search_entry.bind('<Return>', lambda e: self.catalog_search())
        self.search_btn = self._button(search_row, self.t('search'), self.catalog_search, kind='primary')
        self.search_btn.pack(side='left', padx=(self.px(8), 0))
        self.kind_display = [self.t(key) for _, key in KIND_OPTIONS]
        self.kind_var = tk.StringVar(value=self.kind_display[0])
        self.kind_bar = tk.Frame(card, bg=c['panel'])
        self.kind_buttons = []
        for col, display in enumerate(self.kind_display):
            self.kind_bar.grid_columnconfigure(col, weight=1, uniform='catalog_kind')
            button = self._button(
                self.kind_bar, display,
                lambda value=display: self.kind_var.set(value),
                font=self._font('small_bold'),
                padx=self.px(4), pady=self.px(8))
            button.grid(row=0, column=col, sticky='ew', padx=self.px(1))
            self.kind_buttons.append(button)
        self.kind_var.trace_add('write', self._on_catalog_kind_changed)
        self._update_catalog_kind_buttons()
        self.kind_bar.pack(fill='x', pady=(0, self.px(6)))

        list_host = tk.Frame(card, bg=c['panel'])
        list_host.pack(fill='x', pady=(0, self.px(6)))
        self.catalog_list = tk.Listbox(
            list_host, height=6, bg=c['input'], fg=c['text'],
            selectbackground=c['select'], selectforeground=c['text'],
            highlightthickness=1, highlightbackground=c['line'],
            highlightcolor=c['accent'], relief='flat', bd=0,
            font=self._font('body'), activestyle='none', exportselection=False)
        self.catalog_list.pack(side='left', fill='both', expand=True)
        cat_scroll = tk.Scrollbar(list_host, orient='vertical', command=self.catalog_list.yview)
        cat_scroll.pack(side='right', fill='y')
        self.catalog_list.configure(yscrollcommand=cat_scroll.set)
        # GoTo is only sent from the explicit GoTo target button: a Double-1
        # shortcut here would fire during a quick touch drag that follows a
        # tap on the same catalog row.
        self.catalog_list.bind('<MouseWheel>', self._on_list_mousewheel)
        self.catalog_list.bind('<Button-4>', lambda e: self._on_list_wheel_legacy(-1))
        self.catalog_list.bind('<Button-5>', lambda e: self._on_list_wheel_legacy(1))

        action_row = tk.Frame(card, bg=c['panel'])
        action_row.pack(fill='x')
        self.catalog_action_row = action_row
        self.goto_btn = self._button(
            action_row, self.t('goto_target'), self.goto_selected, kind='primary')
        self.goto_btn.pack(side='left')
        self.catalog_more_btn = self._button(
            action_row, self.t('catalog_show_more'), self._catalog_show_more)
        self.catalog_visibility_label = self._label(
            action_row, self.t('catalog_scan_note'), 'small', color=c['muted'])
        self.catalog_visibility_label.pack(side='left', padx=(self.px(10), 0), fill='x', expand=True)
        self.search_entry.bind('<Up>', lambda e: self._focus_list())
        self.search_entry.bind('<Down>', lambda e: self._focus_list())
        self._wrap_labels.extend([
            self.exposure_value, self.gain_value,
            self.mount_name_label, self.mount_info_label,
            self.sharpcap_status_label,
            self.solve_note_label, self.catalog_visibility_label])
        self._sync_catalog_kind_ui()
        self._render_catalog_visibility()

    def _on_list_mousewheel(self, event):
        try:
            if event.delta:
                self.catalog_list.yview_scroll(int(-event.delta / 120), 'units')
        except Exception:
            pass
        return 'break'

    def _on_list_wheel_legacy(self, steps):
        try:
            self.catalog_list.yview_scroll(steps, 'units')
        except Exception:
            pass
        return 'break'

    def _focus_list(self):
        try:
            if self.catalog_visible:
                self.catalog_list.focus_set()
                self.catalog_list.selection_set(0)
                self.catalog_list.activate(0)
        except Exception:
            pass

    # -- notification / theme --------------------------------------------
    def _notice_text(self):
        try:
            return str(self.notice_label.cget('text') or '')
        except Exception:
            return ''

    def _sync_notice_visibility(self):
        if not self._widgets_ready:
            return
        try:
            mapped = bool(self.notice_label.winfo_manager())
            if self._compact:
                if self._notice_text():
                    if not mapped:
                        self.notice_label.pack(side='top', fill='x',
                                               pady=(self.px(4), 0))
                elif mapped:
                    self.notice_label.pack_forget()
            elif not mapped:
                self.notice_label.pack(side='left', fill='x', expand=True)
        except Exception:
            pass

    def notice(self, text, kind='muted'):
        self._last_notice = (text, kind)
        try:
            palette = {'ok': self.colors['ok'], 'bad': self.colors['danger'],
                       'warn': self.colors['warn'], 'muted': self.colors['muted']}
            self.notice_label.configure(text=text, fg=palette.get(kind, self.colors['muted']))
        except Exception:
            pass
        self._sync_notice_visibility()

    def _on_theme_menu(self, selected):
        names = [self.t('theme_' + name.replace('-', '_')) for name in THEME_ORDER]
        if selected in names:
            self.set_theme(THEME_ORDER[names.index(selected)])

    def set_theme(self, name):
        if name not in THEMES or name == self.theme_name:
            return
        try:
            current_width = int(self.root.winfo_width())
        except Exception:
            current_width = 0
        self.theme_name = name
        self.colors = dict(THEMES[name])
        for child in list(self.root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._build_ui(current_width if current_width > 1 else None)

    # -- confirmation dialog ---------------------------------------------
    def confirm(self, title, message, ok_text=None, cancel_text=None, danger=False):
        import tkinter as tk
        c = self.colors
        result = {'ok': False}
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.configure(bg=c['panel'])
        dialog.transient(self.root)
        try:
            dialog.resizable(False, False)
        except Exception:
            pass
        host = tk.Frame(dialog, bg=c['panel'], padx=self.px(18), pady=self.px(16))
        host.pack(fill='both', expand=True)
        self._label(host, title, 'heading').pack(anchor='w', pady=(0, self.px(8)))
        try:
            current_width = int(self.root.winfo_width())
        except Exception:
            current_width = 0
        if current_width <= 1:
            current_width = self.px(WINDOW_WIDTH)
        dialog_wrap = min(self.px(460), max(self.px(220), current_width - self.px(80)))
        msg = tk.Label(host, text=message, bg=c['panel'], fg=c['text'],
                       font=self._font('body'), justify='left', wraplength=dialog_wrap)
        msg.pack(anchor='w', pady=(0, self.px(14)))
        row = tk.Frame(host, bg=c['panel'])
        row.pack(fill='x')
        cancel_btn = self._button(row, cancel_text or self.t('cancel'), lambda: close(False))
        cancel_btn.pack(side='right', padx=(self.px(8), 0))
        ok_btn = self._button(row, ok_text or self.t('confirm_ok'), lambda: close(True),
                              kind='stop' if danger else 'primary')
        ok_btn.pack(side='right')

        def close(value):
            result['ok'] = bool(value)
            try:
                dialog.grab_release()
            except Exception:
                pass
            try:
                dialog.destroy()
            except Exception:
                pass
        dialog.protocol('WM_DELETE_WINDOW', lambda: close(False))
        dialog.bind('<Escape>', lambda e: close(False))
        dialog.bind('<Return>', lambda e: close(True))
        try:
            dialog.update_idletasks()
            root_x, root_y = self.root.winfo_rootx(), self.root.winfo_rooty()
            width, height = dialog.winfo_width(), dialog.winfo_height()
            dialog.geometry('+%d+%d' % (
                max(0, root_x + (self.root.winfo_width() - width) // 2),
                max(0, root_y + (self.root.winfo_height() - height) // 2)))
            dialog.grab_set()
            cancel_btn.focus_set()
        except Exception:
            pass
        try:
            self.root.wait_window(dialog)
        except Exception:
            pass
        return result['ok']

    # -- polling ----------------------------------------------------------
    def _start_polling(self):
        if self.client is None:
            return
        self._stop_event.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _poll_loop(self):
        tick = 0
        while not self._stop_event.is_set():
            if tick % 3 == 0:
                results = {}
                for key, command, timeout in (
                        ('camera', 'camera.get', 8),
                        ('cameras', 'camera.list', 5),
                        ('mount', 'mount.status', 5),
                        ('capture', 'camera.capture.status', 5),
                        ('focuser', 'focuser.status', 5),
                        ('sharpcap', 'sharpcap.annotation.status', 5)):
                    try:
                        results[key] = self.client.call(command, {}, timeout=timeout)
                    except GatewayError as error:
                        results[key] = error
                self._post(self._apply_full_snapshot, results)
            else:
                results = {}
                for key, command, timeout in (
                        ('mount', 'mount.status', 5),
                        ('capture', 'camera.capture.status', 5)):
                    try:
                        results[key] = self.client.call(command, {}, timeout=timeout)
                    except GatewayError as error:
                        results[key] = error
                self._post(self._apply_live_snapshot, results)
            tick += 1
            self._stop_event.wait(self.POLL_INTERVAL)

    def _handle_poll_errors(self, results):
        errors = [value for value in results.values() if isinstance(value, GatewayError)]
        if not errors:
            return False
        unauthorized = [e for e in errors if e.code in ('unauthorized', 'credentials_unavailable')]
        if unauthorized:
            self.connected = False
            self.gateway_error = unauthorized[0]
            self.notice(self.error_text(unauthorized[0]), 'bad')
            self._render()
            return True
        if all(isinstance(value, GatewayError) for value in results.values()):
            self.gateway_error = errors[0]
            if errors[0].code == 'gateway_unreachable':
                self.connected = False
                self.notice(self.t('status_gateway_down'), 'bad')
                self._render()
            return True
        return False

    def _poll_state_signature(self):
        try:
            return json.dumps({
                'connected': self.connected,
                'gateway_error': (
                    (getattr(self.gateway_error, 'code', None),
                     getattr(self.gateway_error, 'message', None))
                    if isinstance(self.gateway_error, GatewayError)
                    else self.gateway_error),
                'camera': self.camera,
                'cameras': self.cameras,
                'mount': self.mount,
                'server_jog': self.server_jog,
                'capture': self.capture,
                'focuser': self.focuser,
                'focuser_error': self._focuser_error,
                'focuser_flags': (
                    self._focuser_busy, self._focuser_stop_busy,
                    self._focuser_stop_unconfirmed,
                    self._focuser_slow_warning),
                'sharpcap': self.sharpcap,
                'solve_job': self.solve_job,
                'solve_note': self._solve_note,
                'busy': self._busy,
                'goto': (self._goto_starting, self._goto_job_id,
                         self._goto_target_label),
                'dirty': self._dirty,
                'pending': self._pending,
                'language': self.language,
                'theme': self.theme_name,
                'compact': self._compact,
            }, sort_keys=True, default=str)
        except Exception:
            return None

    def _render_after_poll(self):
        signature = self._poll_state_signature()
        if signature is not None and signature == getattr(
                self, '_last_poll_signature', None):
            return
        self._last_poll_signature = signature
        self._render()

    def _apply_full_snapshot(self, results):
        if self._closed:
            return
        fatal = self._handle_poll_errors(results)
        camera = results.get('camera')
        if isinstance(camera, dict):
            old_name = self._camera_name(self.camera)
            self.camera = camera
            if old_name != self._camera_name(camera):
                self._reset_camera_edits()
            self.connected = True
            if self.gateway_error is not None:
                self.gateway_error = None
                if self.notice_label.cget('text') in (
                        self.t('status_connecting'), self.t('status_gateway_down'),
                        self.t('auth_failed'), self.t('gateway_unreachable_msg')):
                    self.notice(self.t('status_ready'), 'ok')
        cameras = results.get('cameras')
        if isinstance(cameras, dict):
            self._apply_camera_list(cameras)
        mount = results.get('mount')
        if isinstance(mount, dict):
            self._apply_mount_payload(mount)
        capture = results.get('capture')
        if isinstance(capture, dict):
            self._apply_capture_status(capture)
        focuser = results.get('focuser')
        if isinstance(focuser, dict):
            self.focuser = focuser
            self._focuser_error = ''
        elif isinstance(focuser, GatewayError):
            self.focuser = None
            self._focuser_error = self.error_text(focuser)
        sharpcap = results.get('sharpcap')
        if isinstance(sharpcap, dict):
            self.sharpcap = sharpcap
        self._render_after_poll()

    def _apply_live_snapshot(self, results):
        if self._closed:
            return
        self._handle_poll_errors(results)
        mount = results.get('mount')
        if isinstance(mount, dict):
            self._apply_mount_payload(mount)
        capture = results.get('capture')
        if isinstance(capture, dict):
            self._apply_capture_status(capture)
        self._render_after_poll()

    def _apply_capture_status(self, capture):
        previous = self.capture if isinstance(self.capture, dict) else {}
        prev_still = previous.get('still') if isinstance(previous.get('still'), dict) else {}
        self.capture = capture
        native = capture.get('native') if isinstance(capture.get('native'), dict) else {}
        if isinstance(self.camera, dict) and isinstance(native.get('capturing'), bool):
            self.camera['capturing'] = native['capturing']
        still = capture.get('still') if isinstance(capture.get('still'), dict) else {}
        prev_state, state = prev_still.get('state'), still.get('state')
        if prev_state in ('capturing', 'cancelling') and prev_state != state:
            if state == 'saved':
                path = still.get('path') or still.get('output_path') or ''
                self.notice(self.t('raw_saved', path=path or '—'), 'ok')
            elif state == 'failed':
                self.notice(self.t('raw_failed', message=still.get('error') or '—'), 'bad')

    def _capture_parts(self):
        capture = self.capture if isinstance(self.capture, dict) else {}
        still = capture.get('still') if isinstance(capture.get('still'), dict) else {}
        recording = capture.get('recording') if isinstance(capture.get('recording'), dict) else {}
        native = capture.get('native') if isinstance(capture.get('native'), dict) else {}
        still_active = still.get('state') in ('capturing', 'cancelling')
        rec_state = recording.get('state')
        recording_active = bool(recording.get('active')) or rec_state in (
            'starting', 'start_unconfirmed', 'recording', 'stopping')
        camera = self.camera if isinstance(self.camera, dict) else {}
        native_capturing = bool(camera.get('capturing')) or native.get('capturing') is True or \
            recording.get('capturing') is True
        return {'still': still, 'recording': recording, 'native': native,
                'still_active': still_active, 'recording_active': recording_active,
                'native_capturing': native_capturing}

    def _capture_job_active(self):
        parts = self._capture_parts()
        return bool(self._busy.get('raw') or self._busy.get('recording') or
                    parts['still_active'] or parts['recording_active'] or
                    parts['native_capturing'])

    def _mount_motion_active(self):
        if self._goto_starting or self._goto_job_id:
            return True
        mount = self.mount if isinstance(self.mount, dict) else {}
        state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
        return state.get('slewing') is True

    def _server_jog_live(self):
        jog = self.server_jog if isinstance(self.server_jog, dict) else {}
        return bool(jog.get('state') not in (None, 'idle') or
                    jog.get('stop_pending') is True)

    def _apply_camera_list(self, payload):
        cameras = payload.get('cameras') if isinstance(payload, dict) else None
        entries = []
        if isinstance(cameras, list):
            for item in cameras:
                if not isinstance(item, dict):
                    continue
                name = item.get('device_name') or item.get('name')
                if not isinstance(name, str) or not name:
                    continue
                entries.append({'index': item.get('index'), 'name': name,
                                'selected': bool(item.get('selected'))})
        self.cameras = entries
        try:
            self.camera_menu['menu'].delete(0, 'end')
        except Exception:
            return
        self._populate_camera_menu(payload.get('selected') if isinstance(payload, dict) else None)

    def _populate_camera_menu(self, selected=None):
        try:
            menu = self.camera_menu['menu']
            menu.delete(0, 'end')
            names = [entry['name'] for entry in self.cameras]
            try:
                current = self.camera_choice_var.get()
            except Exception:
                current = ''
            if not names:
                menu.add_command(label='—', command=lambda: self.camera_choice_var.set('—'))
                self.camera_choice_var.set('—')
            else:
                for name in names:
                    menu.add_command(label=name, command=lambda n=name: self.camera_choice_var.set(n))
                if current not in names:
                    if selected is None:
                        selected_entry = next((entry['name'] for entry in self.cameras
                                               if entry.get('selected')), None)
                        selected = selected_entry
                    self.camera_choice_var.set(selected if selected in names else names[0])
        except Exception:
            pass
        if self._widgets_ready:
            self._update_camera_switch_state()

    def _selected_camera_entry(self):
        try:
            choice = self.camera_choice_var.get()
        except Exception:
            return None
        for item in self.cameras:
            if item.get('name') == choice:
                return item
        return None

    def _update_camera_switch_state(self):
        if not hasattr(self, 'camera_switch_btn'):
            return
        entry = self._selected_camera_entry()
        busy = bool(self._busy.get('camera'))
        can_choose = bool(self.connected and not busy and self.cameras)
        self._set_enabled(self.camera_menu, can_choose,
                          disabled_bg=self.colors['disabled_bg'])
        can_switch = bool(can_choose and entry is not None and not entry.get('selected'))
        self._set_enabled(self.camera_switch_btn, can_switch,
                          disabled_bg=self.colors['disabled_bg'])

    def _on_camera_choice_changed(self, *_args):
        if self._closed or not self._widgets_ready:
            return
        self._update_camera_switch_state()

    def _apply_mount_payload(self, payload):
        if not isinstance(payload, dict):
            return
        mount = payload.get('mount') if isinstance(payload.get('mount'), dict) else payload
        if isinstance(mount, dict):
            self.mount = mount
        if isinstance(payload.get('jog'), dict):
            self.server_jog = payload.get('jog')

    def _reset_camera_edits(self):
        self._dirty['Exposure'] = False
        self._dirty['Gain'] = False
        self._pending['Exposure'] = None
        self._pending['Gain'] = None

    def _camera_name(self, camera):
        if isinstance(camera, dict):
            return str(camera.get('camera') or '')
        return ''

    def _apply_camera_response(self, camera):
        if isinstance(camera, dict):
            old_name = self._camera_name(self.camera)
            self.camera = camera
            if old_name != self._camera_name(camera):
                self._reset_camera_edits()
        self._render()

    # -- camera controls -------------------------------------------------
    def _camera_control(self, name):
        controls = (self.camera or {}).get('controls') if isinstance(self.camera, dict) else None
        if not isinstance(controls, dict):
            return None
        control = controls.get(name)
        return control if isinstance(control, dict) else None

    def _param_bounds(self, name, control):
        if not isinstance(control, dict) or control.get('available') is False:
            return None
        if control.get('value') is None:
            return None
        fallback_lo, fallback_hi = (0.1, 1000000.0) if name == 'Exposure' else (1.0, 10000.0)
        lo, hi = control.get('min'), control.get('max')
        if not _finite(lo) or float(lo) < 0:
            lo = fallback_lo
        if not _finite(hi) or float(hi) <= float(lo):
            hi = fallback_hi
        if name == 'Exposure':
            lo = max(0.000001, float(lo))
            hi = max(float(lo) * 2.0, float(hi))
            if lo <= 0:
                lo = 0.1
        else:
            lo = max(0.0, float(lo))
            hi = max(lo + 1.0, float(hi))
        if hi <= lo:
            return None
        return lo, hi

    def _param_from_slider(self, name, slider_value):
        control = self._camera_control(name)
        bounds = self._param_bounds(name, control)
        if bounds is None:
            return None
        lo, hi = bounds
        t = max(0.0, min(1000.0, float(slider_value))) / 1000.0
        if name == 'Exposure':
            value = math.exp(math.log(lo) + (math.log(hi) - math.log(lo)) * t)
            step = control.get('resolution')
            step = float(step) if _finite(step) and float(step) > 0 else 0.1
            value = round(value / step) * step
        else:
            value = lo + (hi - lo) * t
            step = control.get('step')
            step = float(step) if _finite(step) and float(step) > 0 else 1.0
            value = round(value / step) * step
        return max(lo, min(hi, value))

    def _slider_from_param(self, name, value):
        control = self._camera_control(name)
        bounds = self._param_bounds(name, control)
        if bounds is None or not _finite(value):
            return 0
        lo, hi = bounds
        value = max(lo, min(hi, float(value)))
        if name == 'Exposure':
            span = math.log(hi) - math.log(lo)
            if span <= 0:
                return 0
            return 1000.0 * (math.log(value) - math.log(lo)) / span
        return 1000.0 * (value - lo) / (hi - lo)

    def _scale_is_sync_echo(self, name, raw):
        target = self._scale_targets.get(name)
        if self._dirty[name] or target is None:
            return False
        try:
            return abs(float(raw) - float(target)) < 0.51
        except (TypeError, ValueError):
            return False

    def _on_exposure_scale(self, raw):
        if self._sync.get('scales') or self._scale_is_sync_echo('Exposure', raw):
            return
        self._dirty['Exposure'] = True
        value = self._param_from_slider('Exposure', raw)
        self._pending['Exposure'] = value
        self._render_param_labels()

    def _on_gain_scale(self, raw):
        if self._sync.get('scales') or self._scale_is_sync_echo('Gain', raw):
            return
        self._dirty['Gain'] = True
        value = self._param_from_slider('Gain', raw)
        self._pending['Gain'] = value
        self._render_param_labels()

    def _render_param_labels(self):
        control = self._camera_control('Exposure')
        bounds = self._param_bounds('Exposure', control)
        if bounds is None:
            self.exposure_value.configure(text=self.t('exposure') + ': ' + self.t('unavailable'))
        else:
            value = self._pending['Exposure'] if self._dirty['Exposure'] else control.get('value')
            if self._dirty['Exposure'] and value is not None:
                self.exposure_value.configure(
                    text=self.t('exposure') + ': ' + format_exposure(control.get('value')) +
                    '  ·  ' + self.t('pending_value', value=format_exposure(value)))
            else:
                self.exposure_value.configure(
                    text=self.t('exposure') + ': ' + format_exposure(value))
        control = self._camera_control('Gain')
        bounds = self._param_bounds('Gain', control)
        if bounds is None:
            self.gain_value.configure(text=self.t('gain') + ': ' + self.t('unavailable'))
        else:
            value = self._pending['Gain'] if self._dirty['Gain'] else control.get('value')
            if self._dirty['Gain'] and value is not None:
                self.gain_value.configure(
                    text=self.t('gain') + ': ' + format_number(control.get('value')) +
                    '  ·  ' + self.t('pending_value', value=format_number(value)))
            else:
                self.gain_value.configure(text=self.t('gain') + ': ' + format_number(value))
        camera = self.camera if isinstance(self.camera, dict) else None
        camera_ok = bool(camera and camera.get('connected') and camera.get('device_open'))
        for name, button in (('Exposure', self.exposure_apply_btn),
                             ('Gain', self.gain_apply_btn)):
            usable = bool(camera_ok and self._param_bounds(name, self._camera_control(name)))
            self._set_enabled(button, usable and self._dirty[name],
                              disabled_bg=self.colors['disabled_bg'])

    def _render_presets(self, name, control, bounds):
        if name == 'Exposure':
            frame = self.exposure_presets
            values = PARAM_PRESETS['Exposure']
            buttons_attr = '_exposure_preset_buttons'
            key_attr = '_preset_key'
        else:
            frame = self.gain_presets
            values = PARAM_PRESETS['Gain']
            buttons_attr = '_gain_preset_buttons'
            key_attr = '_gain_preset_key'
        usable = [v for v in values
                  if bounds is not None and bounds[0] - 1e-9 <= v <= bounds[1] + 1e-9]
        columns = 3 if self._compact else 5
        existing = (name, tuple(usable), columns)
        if getattr(self, key_attr, None) != existing:
            setattr(self, key_attr, existing)
            self._preset_columns = columns
            for child in list(frame.winfo_children()):
                child.destroy()
            for col in range(5):
                try:
                    if col < columns:
                        frame.grid_columnconfigure(
                            col, weight=1, uniform='preset_cols')
                    else:
                        frame.grid_columnconfigure(
                            col, weight=0, uniform='')
                except Exception:
                    pass
            buttons = {}
            for index, value in enumerate(usable):
                label = (format_exposure(value) if name == 'Exposure'
                         else ('%d' % int(value) if float(value).is_integer()
                               else format_number(value)))
                btn = self._button(
                    frame, label,
                    lambda v=value, n=name: self.apply_parameter(n, v),
                    padx=self.px(6), pady=self.px(6), font=self._font('small_bold'))
                btn.grid(row=index // columns, column=index % columns,
                         padx=(0, self.px(4)), pady=self.px(3), sticky='ew')
                buttons[value] = btn
            setattr(self, buttons_attr, buttons)
            self._tag_pan_tree(frame)
        buttons = getattr(self, buttons_attr)
        enabled = bool(bounds is not None and self.connected and self._camera_open())
        current = None
        if self._dirty[name] and self._pending.get(name) is not None:
            current = self._pending.get(name)
        elif isinstance(control, dict):
            current = control.get('value')
        for value, btn in buttons.items():
            self._set_enabled(btn, enabled, disabled_bg=self.colors['disabled_bg'])
            tolerance = (0.5 if name == 'Gain'
                         else max(1e-3, abs(value) * 1e-6))
            selected = bool(enabled and _finite(current) and
                            abs(float(current) - value) <= tolerance)
            try:
                if selected:
                    btn.configure(bg=self.colors['select'],
                                  activebackground=self.colors['button_active'],
                                  highlightbackground=self.colors['accent'],
                                  fg=self.colors['text'])
                else:
                    btn.configure(highlightbackground=self.colors['line'],
                                  fg=self.colors['text'])
            except Exception:
                pass

    def _render_camera(self):
        camera = self.camera if isinstance(self.camera, dict) else None
        name = (camera or {}).get('camera') if camera else None
        connected = bool(camera and camera.get('connected'))
        opened = bool(camera and camera.get('device_open'))
        state_color = self.colors['ok'] if (connected and opened) else self.colors['muted']
        if not camera:
            state_text = '—'
        elif not connected:
            state_text = self.t('camera_state_disconnected')
        elif not opened:
            state_text = self.t('camera_state_closed')
        else:
            state_text = self.t('camera_state_open')
        self.camera_state_label.configure(text=state_text, fg=state_color)
        if not camera:
            camera_pill_color = self.colors['muted']
        elif not connected or not opened:
            camera_pill_color = self.colors['warn']
        else:
            camera_pill_color = self.colors['ok']
        self.camera_pill.configure(
            text=self._pill_text(self.t('camera'), bool(connected and opened)),
            fg=camera_pill_color)
        self.camera_switch_btn.configure(text=self.t('switch_camera'))
        self._update_camera_switch_state()
        camera_ok = bool(camera and connected and opened)

        exp_control = self._camera_control('Exposure')
        exp_bounds = self._param_bounds('Exposure', exp_control)
        exp_usable = bool(camera_ok and exp_bounds is not None)
        self._set_enabled(self.exposure_scale, exp_usable)
        self._set_enabled(self.exposure_apply_btn, exp_usable and self._dirty['Exposure'])
        if exp_usable and not self._dirty['Exposure']:
            target = self._slider_from_param('Exposure', exp_control.get('value'))
            self._scale_targets['Exposure'] = target
            self._sync['scales'] = True
            try:
                self.exposure_scale.set(target)
            except Exception:
                pass
            self._sync['scales'] = False
        gain_control = self._camera_control('Gain')
        gain_bounds = self._param_bounds('Gain', gain_control)
        gain_usable = bool(camera_ok and gain_bounds is not None)
        self._set_enabled(self.gain_scale, gain_usable)
        self._set_enabled(self.gain_apply_btn, gain_usable and self._dirty['Gain'])
        if gain_usable and not self._dirty['Gain']:
            target = self._slider_from_param('Gain', gain_control.get('value'))
            self._scale_targets['Gain'] = target
            self._sync['scales'] = True
            try:
                self.gain_scale.set(target)
            except Exception:
                pass
            self._sync['scales'] = False
        self._render_param_labels()
        self._render_presets('Exposure', exp_control, exp_bounds)
        gain_control = self._camera_control('Gain')
        gain_bounds = self._param_bounds('Gain', gain_control)
        self._render_presets('Gain', gain_control, gain_bounds)
        self._render_format_controls()

    def _camera_open(self):
        camera = self.camera if isinstance(self.camera, dict) else None
        return bool(camera and camera.get('connected') and camera.get('device_open'))

    def _current_output_format_value(self, camera=None):
        camera = camera if isinstance(camera, dict) else self.camera
        controls = camera.get('controls') if isinstance(camera, dict) else None
        output = controls.get('OutputFormat') if isinstance(controls, dict) else None
        if isinstance(output, dict) and output.get('value') is not None:
            return str(output.get('value'))
        return ''

    def _camera_has_format_kind(self, kind):
        output = self._camera_control('OutputFormat')
        if not isinstance(output, dict) or not output.get('available'):
            return False
        values = output.get('available_values')
        if not isinstance(values, list):
            return False
        return any(capture_format_info(value)['kind'] == kind for value in values)

    def _rebuild_format_menu(self, menu, var, options):
        try:
            sub = menu['menu']
            sub.delete(0, 'end')
            for label, value in options:
                sub.add_command(
                    label=label,
                    command=lambda v=value: self._on_format_menu_choice(var, v))
        except Exception:
            pass

    def _on_format_menu_choice(self, var, value):
        if self._closed:
            return
        try:
            var.set(value)
        except Exception:
            return
        if self._widgets_ready and hasattr(self, 'binning_menu'):
            self._render_format_controls()

    def _render_format_controls(self):
        if not hasattr(self, 'binning_menu'):
            return
        c = self.colors
        camera = self.camera if isinstance(self.camera, dict) else None
        opened = bool(camera and camera.get('connected') and camera.get('device_open'))
        format_busy = bool(self._busy.get('format'))
        camera_ok = bool(opened and not format_busy)

        binning = self._camera_control('Binning')
        b_values = []
        if isinstance(binning, dict) and isinstance(binning.get('numeric_values'), list):
            for value in binning.get('numeric_values'):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    b_values.append(str(value))
        b_available = bool(isinstance(binning, dict) and binning.get('available') and b_values)
        b_read_only = bool(isinstance(binning, dict) and binning.get('read_only'))
        b_current = (str(binning.get('value'))
                     if isinstance(binning, dict) and binning.get('value') is not None else None)
        b_key = (tuple(b_values), b_current, b_available, b_read_only)
        if b_key != self._binning_sync_key:
            self._binning_sync_key = b_key
            self._rebuild_format_menu(
                self.binning_menu, self.binning_var,
                [(v, v) for v in b_values] or [('—', '—')])
            if b_available and b_current in b_values:
                self.binning_var.set(b_current)
            elif not b_values:
                self.binning_var.set('—')
            elif self.binning_var.get() not in b_values:
                self.binning_var.set(b_values[0])
        b_usable = bool(camera_ok and b_available and not b_read_only)
        b_selected = self.binning_var.get()
        self._set_enabled(self.binning_menu, bool(b_usable and b_values))
        self._set_enabled(self.binning_apply_btn,
                          bool(b_usable and b_selected in b_values),
                          disabled_bg=c['disabled_bg'])
        self.binning_label.configure(
            text=self.t('binning') + ': ' +
            (b_current if b_available and b_current else self.t('unavailable')))

        colour = self._camera_control('ColourSpace')
        c_known = bool(isinstance(colour, dict) and colour.get('available'))
        c_read_only = bool(isinstance(colour, dict) and colour.get('read_only'))
        c_values = []
        if c_known and isinstance(colour.get('available_values'), list):
            c_values = [str(value) for value in colour.get('available_values')]
        c_current = (str(colour.get('value'))
                     if c_known and colour.get('value') is not None else None)
        c_key = (tuple(c_values), c_current, c_known, c_read_only)
        if c_key != self._colour_sync_key:
            self._colour_sync_key = c_key
            self._rebuild_format_menu(
                self.colour_menu, self.colour_space_var,
                [(v, v) for v in c_values] or [('—', '—')])
            if c_known and c_current in c_values:
                self.colour_space_var.set(c_current)
            elif c_values:
                self.colour_space_var.set(c_values[0])
            else:
                self.colour_space_var.set('—')
        c_usable = bool(camera_ok and c_known and not c_read_only and c_values)
        c_selected = self.colour_space_var.get()
        self._set_enabled(self.colour_menu, c_usable)
        self._set_enabled(self.colour_apply_btn,
                          bool(c_usable and c_selected in c_values),
                          disabled_bg=c['disabled_bg'])
        self.colour_label.configure(
            text=self.t('colour_space') + ': ' +
            (c_current if c_known and c_current else self.t('unavailable')))

        output = self._camera_control('OutputFormat')
        o_known = bool(isinstance(output, dict) and output.get('available'))
        o_read_only = bool(isinstance(output, dict) and output.get('read_only'))
        advertised = []
        if o_known and isinstance(output.get('available_values'), list):
            advertised = [str(value) for value in output.get('available_values')]
        o_choices = [raw for raw in advertised if capture_format_info(raw)['kind']]
        display_map = {}
        counts = {}
        base_labels = {}
        for raw in o_choices:
            base = format_option_label(raw)
            base_labels[raw] = base
            counts[base] = counts.get(base, 0) + 1
        options = []
        for raw in o_choices:
            base = base_labels[raw]
            label = base if counts[base] == 1 else base + ' — ' + raw
            display_map[label] = raw
            options.append((label, label))
        o_current = (str(output.get('value'))
                     if o_known and output.get('value') is not None else '')
        o_key = (tuple(o_choices), o_current, o_known, o_read_only)
        if o_key != self._output_sync_key:
            self._output_sync_key = o_key
            self._output_display_map = display_map
            self._rebuild_format_menu(
                self.output_menu, self.output_format_var,
                options or [('—', '—')])
            if not o_choices:
                self.output_format_var.set('—')
            elif o_current:
                match = next((label for label, raw in display_map.items()
                              if raw == o_current), None)
                if match:
                    self.output_format_var.set(match)
                else:
                    self.output_format_var.set(
                        format_option_label(o_current) or self.t('unavailable'))
            else:
                self.output_format_var.set(options[0][0] if options else '—')
        o_usable = bool(camera_ok and o_known and not o_read_only and o_choices)
        o_selected = display_map.get(self.output_format_var.get())
        self._set_enabled(self.output_menu, o_usable)
        self._set_enabled(self.output_apply_btn,
                          bool(o_usable and o_selected in o_choices),
                          disabled_bg=c['disabled_bg'])
        self.output_label.configure(
            text=self.t('output_format') + ': ' +
            (short_format_label(o_current) if o_known and o_current
             else self.t('unavailable')))
        parts = []
        if c_known and c_current:
            parts.append(c_current)
        if o_known and o_current:
            parts.append(short_format_label(o_current))
        summary = ' · '.join(parts) if parts else self.t('unavailable')
        self.format_summary_label.configure(
            text=self.t('format_summary', value=summary))

    def _apply_binning(self):
        if self._busy.get('format') or not self.connected or not self._camera_open():
            return
        control = self._camera_control('Binning')
        values = []
        if isinstance(control, dict) and isinstance(control.get('numeric_values'), list):
            values = [str(value) for value in control.get('numeric_values')]
        selected = self.binning_var.get()
        if not isinstance(control, dict) or not control.get('available') or selected not in values:
            self.notice(self.t('param_failed', label=self.t('binning'),
                               message=self.t('unavailable')), 'bad')
            return
        try:
            value = int(selected)
        except (TypeError, ValueError):
            return
        self._busy['format'] = True
        self._render()

        def work():
            return self.client.call('camera.set', {'name': 'Binning', 'value': value},
                                    timeout=15)

        def done(camera):
            self._busy['format'] = False
            self._apply_camera_response(camera)
            area = None
            if isinstance(camera, dict):
                capture_area = camera.get('capture_area')
                if isinstance(capture_area, dict) and capture_area.get('value'):
                    area = str(capture_area.get('value'))
            if area:
                self.notice(self.t('binning_capture_area_changed', area=area), 'warn')
            else:
                self.notice(self.t('param_applied', label=self.t('binning'),
                                   value=value), 'ok')
            self._render()

        def failed(error):
            self._busy['format'] = False
            self.notice(self.t('param_failed', label=self.t('binning'),
                               message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _apply_colour_space(self):
        if self._busy.get('format') or not self.connected:
            return
        if not self._camera_open():
            self.notice(self.t('camera_not_open'), 'bad')
            return
        control = self._camera_control('ColourSpace')
        value = self.colour_space_var.get()
        choices = []
        if isinstance(control, dict) and isinstance(control.get('available_values'), list):
            choices = [str(item) for item in control.get('available_values')]
        if not isinstance(control, dict) or not control.get('available') or value not in choices:
            self.notice(self.t('colour_set_failed', message=self.t('unavailable')), 'bad')
            return
        self._busy['format'] = True
        self._render()

        def work():
            return self.client.call('camera.format.set', {'value': value}, timeout=15)

        def done(camera):
            self._busy['format'] = False
            self._apply_camera_response(camera)
            self.notice(self.t('colour_set', value=value), 'ok')
            self._render()

        def failed(error):
            self._busy['format'] = False
            self.notice(self.t('colour_set_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _apply_output_format(self):
        if self._busy.get('format') or not self.connected:
            return
        if not self._camera_open():
            self.notice(self.t('camera_not_open'), 'bad')
            return
        display = self.output_format_var.get()
        raw = self._output_display_map.get(display)
        if not raw:
            self.notice(self.t('output_format_set_failed', message=self.t('unavailable')), 'bad')
            return
        self._busy['format'] = True
        self._render()

        def work():
            return self.client.call('camera.output_format.set', {'value': raw}, timeout=15)

        def done(camera):
            self._busy['format'] = False
            self._apply_camera_response(camera)
            self.notice(self.t('output_format_set', value=short_format_label(raw) or raw), 'ok')
            self._render()

        def failed(error):
            self._busy['format'] = False
            self.notice(self.t('output_format_set_failed',
                               message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def apply_pending(self, name):
        if name not in ('Exposure', 'Gain'):
            return
        control = self._camera_control(name)
        bounds = self._param_bounds(name, control)
        if bounds is None or not self.camera:
            self.notice(self.t('param_failed', label=self.t(name.lower()), message=self.t('unavailable')), 'bad')
            return
        if self._dirty[name] and self._pending[name] is not None:
            value = self._pending[name]
        else:
            value = control.get('value')
            if not _finite(value):
                self.notice(self.t('param_failed', label=self.t(name.lower()), message=self.t('unavailable')), 'bad')
                return
            value = float(value)
        self.apply_parameter(name, value)

    def apply_parameter(self, name, value):
        if name not in ('Exposure', 'Gain'):
            return
        control = self._camera_control(name)
        bounds = self._param_bounds(name, control)
        if bounds is None or not self.camera or not _finite(value):
            self.notice(self.t('param_failed', label=self.t(name.lower()), message=self.t('unavailable')), 'bad')
            return
        value = max(bounds[0], min(bounds[1], float(value)))
        label_key = 'exposure' if name == 'Exposure' else 'gain'
        display = format_exposure(value) if name == 'Exposure' else format_number(value)

        def work():
            return self.client.call('camera.set', {'name': name, 'value': value}, timeout=15)

        def done(camera):
            self._dirty[name] = False
            self._pending[name] = None
            self._apply_camera_response(camera)
            self.notice(self.t('param_applied', label=self.t(label_key), value=display), 'ok')

        def failed(error):
            self.notice(self.t('param_failed', label=self.t(label_key),
                               message=self.error_text(error)), 'bad')

        self._run_background(work, done, failed)

    def switch_camera(self):
        if self._busy['camera'] or not self.connected:
            return
        entry = None
        choice = self.camera_choice_var.get()
        for item in self.cameras:
            if item['name'] == choice:
                entry = item
                break
        if entry is None:
            return
        if entry.get('selected'):
            return
        if not self.confirm(self.t('camera_switch_confirm_title'),
                            self.t('camera_switch_confirm_msg', name=entry['name']),
                            danger=True):
            return
        self._busy['camera'] = True
        self._render()
        params = {'index': entry['index'], 'device_name': entry['name']}

        def work():
            return self.client.call('camera.select', params, timeout=45)

        def done(camera):
            self._busy['camera'] = False
            self._apply_camera_response(camera)
            name = camera.get('camera') if isinstance(camera, dict) else entry['name']
            for item in self.cameras:
                item['selected'] = (item.get('name') == name)
            self._populate_camera_menu(name)
            self.notice(self.t('camera_switched', name=name), 'ok')
            if self.connected:
                self._run_background(
                    lambda: self.client.call('camera.list', {}, timeout=8),
                    self._apply_camera_list,
                    lambda error: None)

        def failed(error):
            self._busy['camera'] = False
            self.notice(self.t('camera_switch_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _ensure_format_sync(self, kind):
        camera = self.camera if isinstance(self.camera, dict) else None
        if not camera:
            raise GatewayError('camera_not_open', self.t('camera_not_open'))
        if not camera.get('connected'):
            raise GatewayError('camera_not_open', self.t('camera_state_disconnected'))
        if not camera.get('device_open'):
            raise GatewayError('camera_not_open', self.t('camera_not_open'))
        controls = camera.get('controls') if isinstance(camera.get('controls'), dict) else {}
        output = controls.get('OutputFormat') if isinstance(controls.get('OutputFormat'), dict) else None
        current = str((output or {}).get('value') or '')
        info = capture_format_info(current)
        if info['kind'] == kind:
            return camera, ''
        values = (output or {}).get('available_values') if output and output.get('available') else []
        values = [str(item) for item in values] if isinstance(values, list) else []
        order = ('PNG', 'FITS') if kind == 'still' else ('SER', 'AVI')
        chosen = ''
        for wanted in order:
            for value in values:
                if capture_format_info(value)['format'] == wanted:
                    chosen = value
                    break
            if chosen:
                break
        if not chosen:
            key = 'no_still_format' if kind == 'still' else 'no_video_format'
            raise GatewayError(key, self.t(key))
        updated = self.client.call('camera.output_format.set', {'value': chosen}, timeout=20)
        if not isinstance(updated, dict):
            updated = self.client.call('camera.get', {}, timeout=8)
        new_controls = updated.get('controls') if isinstance(updated.get('controls'), dict) else {}
        new_output = new_controls.get('OutputFormat') if isinstance(new_controls.get('OutputFormat'), dict) else {}
        actual = str(new_output.get('value') or chosen)
        label = (capture_format_info(actual)['format'] or
                 capture_format_info(chosen)['format'] or chosen)
        self._post(self._format_switched, label, updated)
        return updated, label

    def _ensure_still_format_sync(self):
        return self._ensure_format_sync('still')

    def _format_switched(self, label, camera):
        self.camera = camera
        self.notice(self.t('format_switched', format=label), 'ok')
        self._render_camera()

    def _still_format_error(self, error):
        self.notice(self.t('format_switch_failed', message=self.error_text(error)), 'bad')

    def _mount_motion_for_capture(self):
        return bool(self._mount_motion_active() or self._server_jog_live())

    def save_view(self):
        if self._busy['save'] or not self.connected:
            return
        if not self._camera_open():
            self.notice(self.t('camera_not_open'), 'bad')
            return
        if self._busy.get('format'):
            return
        if self._capture_job_active():
            self.notice(self.t('capture_busy_notice'), 'warn')
            return
        if self._mount_motion_for_capture():
            self.notice(self.t('mount_moving_capture_notice'), 'warn')
            return
        self._busy['save'] = True
        self.save_btn.configure(text=self.t('save_view_busy'), state='disabled')
        self._render()

        def work():
            camera, switched = self._ensure_format_sync('still')
            try:
                result = self.client.call('camera.save_viewed', {}, timeout=20)
            finally:
                if switched:
                    self._post(self._apply_camera_response, camera)
            return result

        def done(result):
            self._busy['save'] = False
            self.save_btn.configure(text=self.t('save_view'))
            self.notice(self.t('save_viewed'), 'ok')
            self._render()

        def failed(error):
            self._busy['save'] = False
            self.save_btn.configure(text=self.t('save_view'))
            message = self.error_text(error)
            self.notice(self.t('save_view_failed', message=message), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def start_raw_capture(self):
        if self._busy['raw'] or self._busy.get('format') or self._busy.get('recording') or not self.connected:
            return
        if not self._camera_open():
            self.notice(self.t('camera_not_open'), 'bad')
            return
        if self._capture_job_active() or self._busy.get('format'):
            self.notice(self.t('capture_busy_notice'), 'warn')
            return
        if self._mount_motion_for_capture():
            self.notice(self.t('mount_moving_capture_notice'), 'warn')
            return
        self._busy['raw'] = True
        self.raw_btn.configure(text=self.t('raw_capture_busy'), state='disabled')
        self._render()

        def work():
            camera, switched = self._ensure_format_sync('still')
            try:
                status = self.client.call('camera.capture.still', {}, timeout=45)
            finally:
                if switched:
                    self._post(self._apply_camera_response, camera)
            return status

        def done(status):
            self._busy['raw'] = False
            self.raw_btn.configure(text=self.t('raw_capture'))
            if isinstance(status, dict):
                self._apply_capture_status(status)
            still = (status or {}).get('still') if isinstance(status, dict) else {}
            state = still.get('state') if isinstance(still, dict) else ''
            if state == 'saved':
                path = still.get('path') or still.get('output_path') or ''
                self.notice(self.t('raw_saved', path=path) if path else self.t('raw_saved', path='—'), 'ok')
            elif state == 'failed':
                self.notice(self.t('raw_failed', message=still.get('error') or '—'), 'bad')
            else:
                self.notice(self.t('raw_started'), 'ok')
            self._render()

        def failed(error):
            self._busy['raw'] = False
            self.raw_btn.configure(text=self.t('raw_capture'))
            self.notice(self.t('raw_request_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def cancel_raw_still(self):
        if self._busy['raw'] or not self.connected:
            return
        parts = self._capture_parts()
        still = parts['still']
        capture_id = still.get('capture_id')
        if still.get('state') != 'capturing' or not capture_id:
            return
        self._busy['raw'] = True
        self._render()

        def work():
            return self.client.call('camera.capture.cancel', {'capture_id': capture_id},
                                    timeout=20)

        def done(status):
            self._busy['raw'] = False
            if isinstance(status, dict):
                self._apply_capture_status(status)
            self.notice(self.t('still_cancelling_text'), 'ok')
            self._render()

        def failed(error):
            self._busy['raw'] = False
            self.notice(self.t('still_cancel_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _record_duration_value(self):
        raw = str(self._record_duration_text if self._record_duration_text is not None else '').strip()
        if not raw:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value) or value < 1 or value > 3600:
            return None
        if value.is_integer():
            return int(value)
        return value

    def start_recording(self):
        if self._busy.get('recording') or self._busy.get('format') or self._busy.get('raw') or not self.connected:
            return
        if not self._camera_open():
            self.notice(self.t('camera_not_open'), 'bad')
            return
        if self._capture_job_active():
            self.notice(self.t('capture_busy_notice'), 'warn')
            return
        if self._mount_motion_for_capture():
            self.notice(self.t('mount_moving_record_notice'), 'warn')
            return
        seconds = self._record_duration_value()
        if seconds is None:
            self.notice(self.t('record_reason_duration'), 'bad')
            return
        self._busy['recording'] = True
        self._render()

        def work():
            camera, switched = self._ensure_format_sync('video')
            try:
                status = self.client.call('camera.recording.start',
                                          {'duration_seconds': seconds}, timeout=45)
            finally:
                if switched:
                    self._post(self._apply_camera_response, camera)
            return status

        def done(status):
            self._busy['recording'] = False
            if isinstance(status, dict):
                self._apply_capture_status(status)
            recording = (status or {}).get('recording') if isinstance(status, dict) else {}
            state = recording.get('state') if isinstance(recording, dict) else ''
            if state == 'failed':
                self.notice(self.t('recording_start_failed',
                                   message=recording.get('error') or self.t('unknown_error')), 'bad')
            elif state in ('starting', 'start_unconfirmed'):
                self.notice(self.t('recording_requested'), 'warn')
            else:
                self.notice(self.t('recording_started'), 'ok')
            self._render()

        def failed(error):
            self._busy['recording'] = False
            self.notice(self.t('recording_start_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def stop_recording(self):
        if self._busy.get('recording') or not self.connected:
            return
        parts = self._capture_parts()
        if not (parts['recording_active'] or parts['native_capturing']):
            return
        self._busy['recording'] = True
        self._render()

        def work():
            return self.client.call('camera.recording.stop', {}, timeout=45)

        def done(status):
            self._busy['recording'] = False
            if isinstance(status, dict):
                self._apply_capture_status(status)
            recording = (status or {}).get('recording') if isinstance(status, dict) else {}
            state = recording.get('state') if isinstance(recording, dict) else ''
            if state == 'stopped' and recording.get('stop_confirmed') is True:
                self.notice(self.t('recording_stopped'), 'ok')
            elif state == 'failed':
                self.notice(self.t('record_failed_text',
                                   message=recording.get('error') or self.t('unknown_error')), 'bad')
            else:
                self.notice(self.t('record_stopping_text'), 'warn')
            self._render()

        def failed(error):
            self._busy['recording'] = False
            self.notice(self.t('recording_stop_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    # -- capture rendering -----------------------------------------------
    def _set_label_visible(self, label, text):
        try:
            label.configure(text=text)
            if text:
                if not label.winfo_manager():
                    label.pack(anchor='w', pady=(self.px(4), 0))
            else:
                if label.winfo_manager():
                    label.pack_forget()
        except Exception:
            pass

    def _on_record_duration_changed(self, *_args):
        if self._syncing_capture_vars or self._closed:
            return
        try:
            self._record_duration_text = self.record_duration_var.get()
        except Exception:
            return
        if self._widgets_ready and hasattr(self, 'capture_summary_label'):
            self._render_capture_controls()

    def _render_capture(self):
        if not hasattr(self, 'capture_summary_label'):
            return
        self._render_capture_controls()

    def _render_capture_controls(self):
        if not hasattr(self, 'capture_summary_label'):
            return
        c = self.colors
        parts = self._capture_parts()
        still = parts['still']
        recording = parts['recording']
        still_state = still.get('state') or 'idle'
        rec_state = recording.get('state') or 'idle'
        rec_active = parts['recording_active']
        native_cap = parts['native_capturing']
        still_active = parts['still_active']
        opened = self._camera_open()
        connected = self.connected
        mount_moving = self._mount_motion_for_capture()
        format_busy = bool(self._busy.get('format'))
        raw_busy = bool(self._busy.get('raw'))
        recording_busy = bool(self._busy.get('recording'))

        if rec_active or native_cap:
            if rec_state == 'starting':
                summary, summary_color = self.t('capture_summary_rec_starting'), c['warn']
            elif rec_state == 'start_unconfirmed':
                summary, summary_color = self.t('capture_summary_rec_unconfirmed'), c['warn']
            elif rec_state == 'stopping':
                summary, summary_color = self.t('capture_summary_rec_stopping'), c['warn']
            else:
                frames = recording.get('frame_count')
                frames = frames if frames is not None else '—'
                summary = self.t('capture_summary_recording', frames=frames)
                summary_color = c['warn']
        elif still_active:
            summary = (self.t('capture_cancelling') if still_state == 'cancelling'
                       else self.t('capture_capturing'))
            summary_color = c['warn']
        elif still_state == 'saved':
            summary, summary_color = self.t('capture_saved'), c['ok']
        elif still_state == 'failed' or rec_state == 'failed':
            summary, summary_color = self.t('capture_failed'), c['danger']
        elif rec_state == 'stopped':
            summary, summary_color = self.t('rec_stopped'), c['ok']
        else:
            summary, summary_color = self.t('capture_idle'), c['muted']
        self.capture_summary_label.configure(text=summary, fg=summary_color)

        fmt = capture_format_info(self._current_output_format_value())
        if fmt['kind'] == 'still':
            note = self.t('capture_note_still', format=fmt['format'])
        elif fmt['kind'] == 'video':
            note = self.t('capture_note_video', format=fmt['format'])
        elif fmt['raw']:
            note = self.t('capture_note_unsupported')
        else:
            note = self.t('capture_note_unknown')
        self.capture_format_note_label.configure(
            text=note, fg=c['warn'] if not fmt['kind'] else c['muted'])

        still_keys = {
            'idle': 'capture_idle', 'capturing': 'capture_capturing',
            'cancelling': 'capture_cancelling', 'saved': 'capture_saved',
            'failed': 'capture_failed', 'cancelled': 'capture_cancelled',
        }
        still_color = (c['danger'] if still_state == 'failed'
                       else c['ok'] if still_state == 'saved'
                       else c['warn'] if still_active else c['muted'])
        self.still_state_label.configure(
            text=self.t(still_keys.get(still_state, 'capture_idle')), fg=still_color)
        if still_state == 'capturing':
            still_text = self.t('still_capturing_text')
            if still.get('path'):
                still_text += ' · ' + str(still.get('path'))
        elif still_state == 'cancelling':
            still_text = self.t('still_cancelling_text')
            if still.get('path'):
                still_text += ' · ' + str(still.get('path'))
        elif still_state == 'saved':
            path = still.get('path') or still.get('output_path') or self.t('unknown_path')
            size = still.get('file_size') if still.get('file_size') is not None else '—'
            still_text = self.t('still_saved_text', path=path, size=size)
        elif still_state == 'failed':
            still_text = self.t('still_failed_text',
                                message=still.get('error') or self.t('unknown_error'))
        elif still_state == 'cancelled':
            still_text = self.t('still_cancelled_text')
        else:
            still_text = self.t('still_none')
        self.still_info_label.configure(text=still_text)

        has_still = self._camera_has_format_kind('still')
        still_start_enabled = bool(
            connected and opened and has_still and not format_busy and not raw_busy and
            not still_active and not rec_active and not native_cap and not mount_moving)
        self._set_enabled(self.still_capture_btn, still_start_enabled,
                          disabled_bg=c['disabled_bg'])
        cancel_enabled = bool(
            connected and not raw_busy and still_state == 'capturing' and
            still.get('capture_id'))
        self._set_enabled(self.still_cancel_btn, cancel_enabled,
                          disabled_bg=c['disabled_bg'])
        still_reason = ''
        if connected and opened and not still_active and not rec_active and not native_cap:
            if not has_still:
                still_reason = self.t('still_reason_format')
            elif mount_moving:
                still_reason = self.t('mount_moving_stop_first')
        self._set_label_visible(self.still_reason_label, still_reason)

        rec_keys = {
            'idle': 'rec_idle', 'starting': 'rec_starting',
            'start_unconfirmed': 'rec_start_unconfirmed', 'recording': 'rec_recording',
            'stopping': 'rec_stopping', 'stopped': 'rec_stopped', 'failed': 'rec_failed',
        }
        rec_key = rec_state if rec_state in rec_keys else 'idle'
        if not rec_active and rec_key != 'starting' and native_cap:
            rec_key = 'recording'
        rec_color = (c['danger'] if rec_key == 'failed'
                     else c['ok'] if rec_key == 'stopped'
                     else c['warn'] if (rec_active or native_cap) else c['muted'])
        self.record_state_label.configure(text=self.t(rec_keys[rec_key]), fg=rec_color)

        if rec_state == 'starting':
            rec_text = self.t('record_starting_text')
        elif rec_state == 'start_unconfirmed':
            rec_text = self.t('record_start_unconfirmed_text')
        elif rec_state == 'stopping':
            rec_text = self.t('record_stopping_text')
        elif rec_state == 'failed':
            rec_text = self.t('record_failed_text',
                              message=recording.get('error') or self.t('unknown_error'))
        elif rec_state == 'stopped':
            if recording.get('external'):
                rec_text = self.t('record_stopped_external')
            else:
                rec_text = self.t('record_stopped_file', path=(
                    recording.get('last_filename') or self.t('unknown_path')))
        elif rec_active or native_cap:
            frames = recording.get('frame_count')
            frames = frames if frames is not None else '—'
            remaining = recording.get('remaining_seconds')
            duration = recording.get('duration_seconds')
            if native_cap and not rec_active and rec_state == 'idle':
                rec_text = self.t('record_native_capturing')
                if recording.get('frame_count') is not None:
                    rec_text += ' · ' + self.t('record_frames', frames=frames)
            elif duration is not None and _finite(remaining) and float(remaining) > 0:
                rec_text = self.t('record_remaining', seconds=int(math.ceil(float(remaining))),
                                  frames=frames)
            else:
                rec_text = self.t('record_frames', frames=frames)
            if recording.get('overdue') or (
                    duration is not None and _finite(remaining) and float(remaining) <= 0):
                rec_text += ' · ' + self.t('record_overdue')
            if recording.get('last_filename'):
                rec_text += ' · ' + str(recording.get('last_filename'))
        else:
            rec_text = self.t('record_none')
        self.record_info_label.configure(text=rec_text)

        self._set_enabled(
            self.record_duration_entry,
            bool(connected and not recording_busy and not rec_active and not native_cap))
        has_video = self._camera_has_format_kind('video')
        duration_value = self._record_duration_value()
        recordable = bool(has_video and duration_value is not None)
        record_start_enabled = bool(
            connected and opened and recordable and not format_busy and
            not recording_busy and not raw_busy and not still_active and
            not rec_active and not native_cap and not mount_moving)
        self._set_enabled(self.record_start_btn, record_start_enabled,
                          disabled_bg=c['disabled_bg'])
        record_stop_enabled = bool(
            connected and not recording_busy and (rec_active or native_cap))
        self._set_enabled(self.record_stop_btn, record_stop_enabled,
                          disabled_bg=c['disabled_bg'])
        record_reason = ''
        if connected and opened and not still_active and not rec_active and not native_cap:
            if not has_video:
                record_reason = self.t('record_reason_format')
            elif duration_value is None:
                record_reason = self.t('record_reason_duration')
            elif mount_moving:
                record_reason = self.t('mount_moving_stop_first')
        self._set_label_visible(self.record_reason_label, record_reason)

    # -- electric focuser -------------------------------------------------
    def _focuser_error_text(self, error):
        code = getattr(error, 'code', '') or ''
        mapping = {
            'no_focuser': 'focuser_no_focuser',
            'focuser_disconnected': 'focuser_disconnected_error',
            'focuser_connection_unknown': 'focuser_connection_unknown_error',
            'out_of_range': 'focuser_out_of_range',
            'invalid_params': 'focuser_target_invalid',
            'unsupported': 'focuser_unsupported_error',
            'busy': 'focuser_busy_error',
            'focuser_changed': 'focuser_changed_error',
            'focuser_move_failed': 'focuser_move_failed_device',
            'focuser_stop_failed': 'focuser_stop_failed_device',
        }
        if code in mapping:
            return self.t(mapping[code])
        return self.error_text(error) or self.t('unknown_error')

    def _focuser_reason_text(self, reason):
        mapping = {
            'disconnected': 'focuser_reason_disconnected',
            'connection_unknown': 'focuser_reason_connection_unknown',
            'relative_only': 'focuser_reason_relative_only',
            'move_unavailable': 'focuser_reason_move_unavailable',
            'position_unavailable': 'focuser_reason_position_unavailable',
            'range_unavailable': 'focuser_reason_range_unavailable',
            'motion_state_unavailable': 'focuser_reason_motion_unavailable',
        }
        return self.t(mapping.get(reason, 'focuser_unsafe_note'))

    @staticmethod
    def _focuser_target_requested(status):
        if not isinstance(status, dict):
            return None
        if _finite(status.get('target_position')):
            return float(status.get('target_position'))
        if _finite(status.get('last_requested_position')):
            return float(status.get('last_requested_position'))
        return None

    @staticmethod
    def _focuser_int(text):
        raw = str(text if text is not None else '').strip()
        if not raw:
            return None
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or not number.is_integer():
            return None
        return int(number)

    def _focuser_guards_busy(self):
        return bool(
            self._focuser_busy or self._focuser_stop_busy or
            self._capture_job_active() or self.solve_job is not None or
            self._busy.get('annotation') or self._busy.get('sync') or
            self._mount_motion_active() or self._server_jog_live())

    def _apply_focuser_payload(self, payload):
        if isinstance(payload, dict) and isinstance(payload.get('focuser'), dict):
            payload = payload['focuser']
        if isinstance(payload, dict):
            self.focuser = payload
            self._focuser_error = ''

    def _set_focuser_target_var(self, value):
        self._focuser_target_text = value
        self._syncing_focuser_vars = True
        try:
            self.focuser_target_var.set(value)
        finally:
            self._syncing_focuser_vars = False

    def _on_focuser_target_changed(self, *_args):
        if (self._syncing_focuser_vars or self._closed or
                not hasattr(self, 'focuser_target_var')):
            return
        self._focuser_target_text = self.focuser_target_var.get()
        self._focuser_target_dirty = True
        if self._widgets_ready and hasattr(self, 'focuser_move_btn'):
            self._render_focuser()

    def _on_focuser_step_changed(self, *_args):
        if (self._syncing_focuser_vars or self._closed or
                not hasattr(self, 'focuser_step_var')):
            return
        self._focuser_step_text = self.focuser_step_var.get()
        if self._widgets_ready and hasattr(self, 'focuser_move_btn'):
            self._render_focuser()

    def _cancel_focuser_slow_warning(self):
        after_id = self._focuser_slow_after_id
        self._focuser_slow_after_id = None
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass

    def _schedule_focuser_slow_warning(self, token):
        self._cancel_focuser_slow_warning()
        try:
            self._focuser_slow_after_id = self.root.after(
                int(self.FOCUSER_SLOW_WARNING_MS),
                self._focuser_slow_warning_fired, token)
        except Exception:
            self._focuser_slow_after_id = None

    def _focuser_slow_warning_fired(self, token):
        self._focuser_slow_after_id = None
        if (self._closed or token != self._focuser_slow_token or
                not self._focuser_busy):
            return
        self._focuser_slow_warning = True
        self._render_focuser()
        self.notice(self.t('focuser_slow_notice'), 'warn')

    def _render_focuser(self):
        if not hasattr(self, 'focuser_state_label'):
            return
        c = self.colors
        connected = self.connected
        status = self.focuser if isinstance(self.focuser, dict) else None
        if status is None:
            self.focuser_state_label.configure(text='—', fg=c['muted'])
            self.focuser_name_label.configure(text='—')
            self.focuser_info_label.configure(text='—')
            if self._focuser_error:
                note = self.t('focuser_read_failed', message=self._focuser_error)
                self.focuser_note_label.configure(text=note, fg=c['warn'])
            elif connected:
                self.focuser_note_label.configure(
                    text=self.t('focuser_reading'), fg=c['muted'])
            else:
                self.focuser_note_label.configure(text='', fg=c['muted'])
            if not self._focuser_target_dirty:
                focused = False
                try:
                    focused = self.root.focus_get() is self.focuser_target_entry
                except Exception:
                    focused = False
                if not focused and self.focuser_target_var.get() != '':
                    self._set_focuser_target_var('')
            self._set_enabled(self.focuser_target_entry, False)
            self._set_enabled(self.focuser_step_entry, False)
            self._set_enabled(self.focuser_move_btn, False,
                              disabled_bg=c['disabled_bg'])
            self._set_enabled(self.focuser_minus_btn, False,
                              disabled_bg=c['disabled_bg'])
            self._set_enabled(self.focuser_plus_btn, False,
                              disabled_bg=c['disabled_bg'])
            self._set_enabled(self.focuser_stop_btn, False,
                              disabled_bg=c['disabled_bg'])
            return

        available = bool(status.get('available'))
        is_connected = status.get('connected') is True
        moving = bool(status.get('is_moving') is True or
                      status.get('move_pending') is True)
        can_move = bool(available and is_connected and status.get('can_move'))
        can_stop = bool(available and is_connected and status.get('can_stop'))
        guards_busy = self._focuser_guards_busy()
        max_step = status.get('max_step')

        if not available:
            label = (self.t('focuser_not_selected')
                     if status.get('reason') == 'no_focuser' else self.t('unavailable'))
            name_text = label
            state_text = label
            state_color = c['muted'] if status.get('reason') == 'no_focuser' else c['danger']
            pos_text = label
            temp_text = '—'
            range_text = '—'
        else:
            name_text = str(status.get('name') or '—')
            temp_ready = bool(status.get('temperature_available')) and _finite(status.get('temperature_c'))
            temp_text = format_celsius(status.get('temperature_c')) if temp_ready else '—'
            min_pos = status.get('min_position')
            if _finite(min_pos) and _finite(max_step):
                range_text = '%d ~ %d' % (int(float(min_pos)), int(float(max_step)))
            elif _finite(max_step):
                range_text = '0 ~ %d' % int(float(max_step))
            else:
                range_text = '—'
            if status.get('connected') is False:
                pos_text = self.t('focuser_disconnected_state')
                state_text, state_color = pos_text, c['danger']
            elif status.get('connected') is not True:
                pos_text = self.t('focuser_status_unknown')
                state_text, state_color = pos_text, c['warn']
            elif moving:
                requested = self._focuser_target_requested(status)
                if requested is not None:
                    target_display = int(round(requested))
                elif _finite(status.get('position')):
                    target_display = int(round(float(status.get('position'))))
                else:
                    target_display = '—'
                pos_text = self.t('focuser_moving_to', position=target_display)
                state_text, state_color = pos_text, c['accent']
            elif _finite(status.get('position')):
                pos_text = str(int(round(float(status.get('position')))))
                if can_move:
                    state_text = self.t('focuser_position', position=pos_text)
                    state_color = c['ok']
                else:
                    state_text, state_color = self.t('focuser_movement_unsupported'), c['warn']
            else:
                pos_text = self.t('unavailable')
                state_text, state_color = self.t('focuser_movement_unsupported'), c['warn']

        self.focuser_name_label.configure(text=name_text)
        self.focuser_state_label.configure(text=state_text, fg=state_color)
        info_text = ' · '.join([
            self.t('focuser_position_value', value=pos_text),
            self.t('focuser_temp_value', value=temp_text),
            self.t('focuser_range_value', value=range_text),
        ])
        self.focuser_info_label.configure(text=info_text)

        if not can_move:
            self._focuser_target_dirty = False
        focused = False
        try:
            focused = self.root.focus_get() is self.focuser_target_entry
        except Exception:
            focused = False
        if not self._focuser_target_dirty and not focused:
            if can_move and _finite(status.get('position')):
                new_target = str(int(round(float(status.get('position')))))
            else:
                new_target = ''
            if self.focuser_target_var.get() != new_target:
                self._set_focuser_target_var(new_target)

        target_disabled = bool(
            not (connected and can_move) or moving or self._focuser_busy or
            self._focuser_stop_busy or guards_busy)
        step_disabled = bool(not (connected and can_move) or self._focuser_busy)
        self._set_enabled(self.focuser_target_entry, not target_disabled)
        self._set_enabled(self.focuser_step_entry, not step_disabled)

        raw_target = str(self.focuser_target_var.get() or '').strip()
        target_int = self._focuser_int(raw_target)
        target_valid = bool(
            target_int is not None and target_int >= 0 and
            (not _finite(max_step) or target_int <= float(max_step)))
        can_issue_move = bool(connected and can_move and not moving and not guards_busy)
        self._set_enabled(self.focuser_move_btn,
                          can_issue_move and not target_disabled and target_valid,
                          disabled_bg=c['disabled_bg'])
        self._set_enabled(self.focuser_minus_btn, can_issue_move,
                          disabled_bg=c['disabled_bg'])
        self._set_enabled(self.focuser_plus_btn, can_issue_move,
                          disabled_bg=c['disabled_bg'])
        self._set_enabled(self.focuser_stop_btn,
                          bool(connected and can_stop and not self._focuser_stop_busy),
                          disabled_bg=c['disabled_bg'])

        errors = status.get('errors') if isinstance(status.get('errors'), dict) else {}
        pieces = []
        if self._focuser_error:
            pieces.append(self.t('focuser_read_failed', message=self._focuser_error))
        elif not available:
            pieces.append(self.t('focuser_unavailable_note')
                          if status.get('reason') == 'no_focuser'
                          else self.t('focuser_unsafe_note'))
        elif not can_move:
            pieces.append(self._focuser_reason_text(
                status.get('move_reason') or status.get('reason')))
        elif not can_stop:
            pieces.append(self.t('focuser_no_stop_note'))
        if status.get('move_unconfirmed'):
            pieces.append(self.t('focuser_move_unconfirmed_note'))
        if self._focuser_stop_unconfirmed:
            pieces.append(self.t('focuser_stop_unconfirmed_note'))
        if self._focuser_slow_warning:
            pieces.append(self.t('focuser_slow_note'))
        if available and errors:
            pieces.append(self.t('focuser_partial_errors'))
        note = ' '.join(piece for piece in pieces if piece)
        warn_note = bool(self._focuser_error or not available or not can_move or
                         self._focuser_stop_unconfirmed or self._focuser_slow_warning)
        self.focuser_note_label.configure(
            text=note, fg=c['warn'] if warn_note else c['muted'])

    def move_focuser_from_entry(self):
        if not hasattr(self, 'focuser_target_var'):
            return
        target = self._focuser_int(self.focuser_target_var.get())
        if target is None:
            self.notice(self.t('focuser_target_invalid'), 'bad')
            return
        self.move_focuser_to(target)

    def move_focuser_to(self, target):
        if self._focuser_busy or not self.connected:
            return
        status = self.focuser if isinstance(self.focuser, dict) else None
        if not status or not status.get('available'):
            self.notice(self.t('focuser_no_focuser'), 'bad')
            return
        if status.get('connected') is False:
            self.notice(self.t('focuser_disconnected_error'), 'bad')
            return
        if status.get('connected') is not True:
            self.notice(self.t('focuser_connection_unknown_error'), 'bad')
            return
        if not status.get('can_move'):
            self.notice(self.t('focuser_relative_error')
                        if status.get('move_reason') == 'relative_only'
                        else self.t('focuser_unsupported_error'), 'bad')
            return
        if status.get('is_moving') is True or status.get('move_pending') is True:
            self.notice(self.t('focuser_currently_moving'), 'warn')
            return
        if not isinstance(target, int) or isinstance(target, bool):
            self.notice(self.t('focuser_target_invalid'), 'bad')
            return
        max_step = status.get('max_step')
        if target < 0 or (_finite(max_step) and target > float(max_step)):
            self.notice(self.t('focuser_out_of_range'), 'bad')
            return
        if self._focuser_guards_busy():
            self.notice(self.t('focuser_guards_busy'), 'warn')
            return
        self._focuser_busy = True
        self._focuser_slow_warning = False
        self._focuser_slow_token += 1
        token = self._focuser_slow_token
        self._render()
        self._schedule_focuser_slow_warning(token)

        def work():
            return self.client.call('focuser.move', {'position': target}, timeout=45)

        def done(result):
            self._cancel_focuser_slow_warning()
            self._focuser_busy = False
            self._focuser_slow_warning = False
            self._apply_focuser_payload(result)
            self._focuser_target_dirty = False
            result = result if isinstance(result, dict) else {}
            if result.get('arrived') is True:
                readback = result.get('readback_position')
                shown = (int(round(float(readback))) if _finite(readback) else target)
                if result.get('changed') is False:
                    self.notice(self.t('focuser_already_at', position=shown), 'ok')
                else:
                    self.notice(self.t('focuser_reached', position=shown), 'ok')
            else:
                requested = result.get('requested_position')
                shown = (int(round(float(requested))) if _finite(requested) else target)
                self.notice(self.t('focuser_move_sent', position=shown), 'warn')
            self._render()

        def failed(error):
            self._cancel_focuser_slow_warning()
            self._focuser_busy = False
            self._focuser_slow_warning = False
            self.notice(self.t('focuser_move_failed',
                               message=self._focuser_error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def step_focuser(self, direction):
        if not self.connected or self._focuser_busy or self._focuser_stop_busy:
            return
        status = self.focuser if isinstance(self.focuser, dict) else None
        if not status or not status.get('available'):
            self.notice(self.t('focuser_no_focuser'), 'bad')
            return
        if status.get('connected') is False:
            self.notice(self.t('focuser_disconnected_error'), 'bad')
            return
        if status.get('connected') is not True:
            self.notice(self.t('focuser_connection_unknown_error'), 'bad')
            return
        if not status.get('can_move'):
            self.notice(self.t('focuser_relative_error')
                        if status.get('move_reason') == 'relative_only'
                        else self.t('focuser_unsupported_error'), 'bad')
            return
        if status.get('is_moving') is True or status.get('move_pending') is True:
            self.notice(self.t('focuser_currently_moving'), 'warn')
            return
        if not _finite(status.get('position')):
            self.notice(self.t('focuser_position_unavailable_read'), 'bad')
            return
        step = self._focuser_int(self.focuser_step_var.get()
                                 if hasattr(self, 'focuser_step_var')
                                 else self._focuser_step_text)
        if step is None or step <= 0:
            self.notice(self.t('focuser_step_invalid'), 'bad')
            return
        if self._focuser_guards_busy():
            self.notice(self.t('focuser_guards_busy'), 'warn')
            return
        target = int(round(float(status.get('position')))) + int(direction) * step
        self.move_focuser_to(target)

    def stop_focuser(self):
        if self._focuser_stop_busy or not self.connected:
            return
        status = self.focuser if isinstance(self.focuser, dict) else None
        if not status or not status.get('available'):
            self.notice(self.t('focuser_no_focuser'), 'bad')
            return
        if status.get('connected') is False:
            self.notice(self.t('focuser_disconnected_error'), 'bad')
            return
        if status.get('connected') is not True:
            self.notice(self.t('focuser_connection_unknown_error'), 'bad')
            return
        if not status.get('can_stop'):
            self.notice(self.t('focuser_unsupported_error'), 'bad')
            return
        self._focuser_stop_busy = True
        self._render()

        def work():
            return self.client.call('focuser.stop', {}, timeout=20)

        def done(result):
            self._focuser_stop_busy = False
            self._apply_focuser_payload(result)
            result = result if isinstance(result, dict) else {}
            if result.get('confirmed') is True:
                self._focuser_stop_unconfirmed = False
                readback = result.get('readback_position')
                shown = (int(round(float(readback))) if _finite(readback) else '—')
                self.notice(self.t('focuser_stopped', position=shown), 'ok')
            else:
                self._focuser_stop_unconfirmed = True
                self.notice(self.t('focuser_stop_unconfirmed_notice'), 'warn')
            self._render()

        def failed(error):
            self._focuser_stop_busy = False
            self._focuser_stop_unconfirmed = True
            self.notice(self.t('focuser_stop_failed',
                               message=self._focuser_error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    # -- mount / jog / stop ----------------------------------------------
    def _mount_selected(self):
        mount = self.mount if isinstance(self.mount, dict) else None
        if not mount or not mount.get('selected'):
            return None
        identity = mount.get('identity') if isinstance(mount.get('identity'), dict) else {}
        if identity.get('allowed') is not True:
            return None
        return mount

    def _mount_identity_name(self):
        mount = self._mount_selected()
        if not mount:
            return ''
        identity = mount.get('identity') if isinstance(mount.get('identity'), dict) else {}
        return str(identity.get('mount_name') or identity.get('driver_name') or 'Mount')

    def _render_mount(self):
        c = self.colors
        mount = self._mount_selected()
        selected_any = bool(isinstance(self.mount, dict) and self.mount.get('selected'))
        if not self.mount:
            pill_ok = False
            pill_color = c['muted']
        elif mount:
            pill_ok = True
            pill_color = c['ok']
        else:
            pill_ok = False
            pill_color = c['warn'] if selected_any else c['muted']
        self.mount_pill.configure(
            text=self._pill_text(self.t('mount'), pill_ok), fg=pill_color)

        if not self.mount:
            self.mount_name_label.configure(text=self.t('no_mount'))
            self.mount_info_label.configure(text='')
            state = {}
            allowed = False
        elif not mount:
            identity = self.mount.get('identity') if isinstance(self.mount.get('identity'), dict) else {}
            reason = identity.get('reason') or self.t('mount_not_allowed')
            self.mount_name_label.configure(text=str(identity.get('mount_name') or identity.get('driver_name') or self.t('mount')))
            self.mount_info_label.configure(text=str(reason))
            state = self.mount.get('state') if isinstance(self.mount.get('state'), dict) else {}
            allowed = False
        else:
            state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
            allowed = True
            self.mount_name_label.configure(text=self._mount_identity_name())
            epoch = state.get('epoch') or '—'
            ra = format_number(state.get('ra_hours'), 4)
            dec = format_number(state.get('dec_deg'), 3)
            line = self.t(
                'mount_state_line',
                tracking=self.t('tracking_word_on') if state.get('tracking') else self.t('tracking_word_off'),
                motion=self.t('moving_word') if state.get('slewing') else self.t('still_word'),
                epoch=epoch, ra=ra, dec=dec,
                park=(self.t('park_word') if state.get('at_park') else ''))
            self.mount_info_label.configure(text=line)
            self.mount_state_label.configure(
                text=self.t('tracking_on') if state.get('tracking') else self.t('tracking_off'),
                fg=c['ok'] if state.get('tracking') else c['muted'])

        jog_live = bool(self.server_jog and isinstance(self.server_jog, dict) and
                        (self.server_jog.get('state') not in (None, 'idle') or
                         self.server_jog.get('stop_pending') is True))
        can_track = bool(allowed and state.get('can_set_tracking') and
                         not self._busy['tracking'] and not state.get('slewing') and
                         not jog_live and not self._goto_starting and not self._goto_job_id)
        if not allowed or not state.get('can_set_tracking'):
            self.tracking_btn.configure(text=self.t('tracking_unavailable'))
            self._set_enabled(self.tracking_btn, False, disabled_bg=c['disabled_bg'])
        else:
            self.tracking_btn.configure(
                text=self.t('tracking_disable') if state.get('tracking') else self.t('tracking_enable'))
            self._set_enabled(self.tracking_btn, can_track, disabled_bg=c['disabled_bg'])

    def toggle_tracking(self):
        mount = self._mount_selected()
        if not mount or self._busy['tracking']:
            return
        state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
        if not state.get('can_set_tracking'):
            self.notice(self.t('tracking_unavailable'), 'warn')
            return
        if (state.get('slewing') or self._server_jog_live() or
                self._goto_starting or self._goto_job_id):
            self.notice(self.t('tracking_busy_notice'), 'warn')
            return
        desired = not bool(state.get('tracking'))
        title = self.t('tracking_confirm_enable_title' if desired else 'tracking_confirm_disable_title')
        message = self.t('tracking_confirm_enable_msg' if desired else 'tracking_confirm_disable_msg',
                         mount=self._mount_identity_name())
        if not self.confirm(title, message, danger=True):
            return
        self._busy['tracking'] = True
        self._render_mount()

        def work():
            return self.client.call('mount.tracking.set', {'tracking': desired}, timeout=20)

        def done(result):
            self._busy['tracking'] = False
            if isinstance(result, dict) and isinstance(result.get('mount'), dict):
                self.mount = result['mount']
            self.notice(self.t('tracking_enabled_notice' if desired else 'tracking_disabled_notice'), 'ok')
            self._render()

        def failed(error):
            self._busy['tracking'] = False
            self.notice(self.t('tracking_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(work, done, failed)

    def stop_motion(self):
        self._goto_epoch += 1
        self._goto_starting = False
        self._goto_job_id = None
        self._goto_target_label = None
        self._stop_seq += 1
        stop_token = self._stop_seq
        self.notice(self.t('stop_requested'), 'warn')
        if not self.connected or self.client is None:
            self.notice(self.t('stop_unconfirmed'), 'bad')
            self._render()
            return
        active_mount = self.mount if isinstance(self.mount, dict) else {}
        expected_identity = mount_identity_key(active_mount.get('identity'))
        self._render()

        def worker():
            mount_result = None
            mount_error = None
            if expected_identity:
                try:
                    mount_result = self.client.call('mount.stop', {}, timeout=12)
                except GatewayError as error:
                    mount_error = error
            else:
                mount_error = GatewayError('identity_missing', self.t('stop_unconfirmed'))
            mount_confirmed, snapshot = evaluate_mount_stop_result(mount_result, expected_identity)
            confirmed = bool(mount_confirmed)
            status_snapshot = None
            status_jog = None
            if not confirmed:
                for attempt in range(4):
                    if stop_token != self._stop_seq:
                        return {'superseded': True}
                    try:
                        status = self.client.call('mount.status', {}, timeout=5)
                    except GatewayError as error:
                        status = None
                        if not mount_error:
                            mount_error = error
                    if status is not None:
                        ok, status_snapshot, status_jog = evaluate_stop_status(status, expected_identity)
                        if ok:
                            confirmed = True
                            break
                    if attempt < 3:
                        time.sleep(0.25)
            return {
                'superseded': False, 'confirmed': confirmed,
                'mount_error': mount_error,
                'snapshot': snapshot or status_snapshot,
                'jog': status_jog,
            }

        def done(result):
            if stop_token != self._stop_seq or self._closed or not isinstance(result, dict):
                return
            if result.get('superseded'):
                return
            if result.get('confirmed'):
                snapshot = result.get('snapshot')
                if isinstance(snapshot, dict):
                    self.mount = snapshot
                self.server_jog = result.get('jog') if isinstance(result.get('jog'), dict) else {
                    'state': 'idle'}
                self.notice(self.t('stop_confirmed'), 'ok')
                self._render()
                return
            self.notice(self.t('stop_unconfirmed'), 'bad')
            self._render()

        def failed(error):
            if stop_token != self._stop_seq or self._closed:
                return
            self.notice(self.t('stop_failed', message=self.error_text(error)), 'bad')
            self._render()

        self._run_background(worker, done, failed)

    # -- catalog / GoTo ---------------------------------------------------
    def _catalog_kind_value(self):
        try:
            index = self.kind_display.index(self.kind_var.get())
            return KIND_OPTIONS[index][0]
        except Exception:
            return ''

    def _catalog_is_direct(self, kind=None):
        if kind is None:
            kind = self._catalog_kind_value()
        return kind in DIRECT_CATALOG_KINDS

    def _update_catalog_kind_buttons(self):
        if not hasattr(self, 'kind_buttons') or not hasattr(self, 'kind_var'):
            return
        c = self.colors
        selected = self.kind_var.get()
        for display, button in zip(self.kind_display, self.kind_buttons):
            active = display == selected
            bg = c['accent'] if active else c['button']
            fg = c['bg'] if active else c['text']
            hover = c['accent'] if active else c['button_active']
            try:
                button.configure(bg=bg, fg=fg, activebackground=hover,
                                 activeforeground=fg)
                button._normal_bg = bg
                button._normal_active_bg = hover
            except Exception:
                pass

    def _sync_catalog_kind_ui(self):
        if not hasattr(self, 'search_entry') or not hasattr(self, 'search_btn'):
            return
        c = self.colors
        direct = self._catalog_is_direct()
        try:
            if direct:
                self.search_entry.configure(state='normal')
                self.search_var.set('')
                self.search_entry.configure(
                    state='disabled', disabledbackground=c['disabled_bg'],
                    disabledforeground=c['disabled_fg'])
            else:
                self.search_entry.configure(state='normal')
            self.search_btn.configure(
                text=self.t('catalog_refresh_list') if direct else self.t('search'))
        except Exception:
            pass

    def _on_catalog_kind_changed(self, *_args):
        self._update_catalog_kind_buttons()
        if self._closed or not self._widgets_ready:
            return
        self._catalog_seq += 1
        self._busy['catalog'] = False
        self._sync_catalog_kind_ui()
        self._clear_catalog_results()
        if self._catalog_is_direct():
            self.catalog_search()

    def _clear_catalog_results(self):
        self.catalog_visible = []
        self.catalog_targets = []
        self.catalog_visibility = None
        self.catalog_shown = 0
        self._catalog_has_more = False
        self._render_catalog_rows()
        self._render_catalog_visibility()

    def catalog_search(self):
        if self._closed:
            return
        kind = self._catalog_kind_value()
        direct = self._catalog_is_direct(kind)
        q = '' if direct else self.search_var.get().strip()
        if not direct and not q:
            self._catalog_seq += 1
            self._busy['catalog'] = False
            self._clear_catalog_results()
            return
        if direct:
            limit = DIRECT_CATALOG_LIMITS.get(kind, 200)
            params = {'limit': limit, 'kinds': [kind], 'with_altitude': True}
            if kind != 'messier':
                params['q'] = ''
        else:
            # Match the browser console: free-text searches stay fast and do
            # not request per-target mount altitude predictions.
            params = {'q': q, 'limit': 40}
            if kind:
                params['kinds'] = [kind]
        self._catalog_seq += 1
        seq = self._catalog_seq
        self._busy['catalog'] = True
        self.notice(self.t('search') + '…', 'muted')

        def work():
            return self.client.call('catalog.query', params, timeout=60)

        def done(result):
            if self._closed or seq != self._catalog_seq:
                return
            self._busy['catalog'] = False
            targets = result.get('targets') if isinstance(result, dict) else None
            self.catalog_visible = [item for item in (targets or []) if isinstance(item, dict)]
            self.catalog_visibility = (
                result.get('visibility') if isinstance(result, dict) else None)
            self.catalog_shown = 0
            self._render_catalog_rows()
            self._render_catalog_visibility()
            self.notice(self.t('status_ready'), 'ok')

        def failed(error):
            if self._closed or seq != self._catalog_seq:
                return
            self._busy['catalog'] = False
            self._clear_catalog_results()
            self.notice(self.t('catalog_failed', message=self.error_text(error)), 'bad')

        self._run_background(work, done, failed)

    def _catalog_target_name(self, target):
        name = str(target.get('name') or target.get('id') or '')
        designation = str(target.get('designation') or '')
        if not designation:
            return name
        compact_designation = ''.join(designation.split()).lower()
        compact_name = ''.join(name.split()).lower()
        if compact_designation and compact_designation in compact_name:
            return name
        return designation + ' · ' + name

    def _catalog_altitude_text(self, target):
        if 'above_min_altitude' not in target:
            return ''
        altitude = target.get('altitude_deg')
        minimum = target.get('minimum_altitude_deg')
        if not _finite(minimum):
            minimum = 30.0
        if not _finite(altitude):
            return self.t('catalog_altitude_unavailable')
        altitude_text = format_number(altitude, 1)
        if target.get('above_min_altitude') is True:
            return self.t('catalog_altitude', alt=altitude_text)
        return self.t('catalog_altitude_blocked', alt=altitude_text,
                      min=format_number(minimum, 0))

    def _render_catalog_visibility(self):
        if not hasattr(self, 'catalog_visibility_label'):
            return
        c = self.colors
        direct = self._catalog_is_direct()
        visibility = (self.catalog_visibility
                      if isinstance(self.catalog_visibility, dict) else None)
        if not direct or visibility is None:
            text, color = self.t('catalog_scan_note'), c['muted']
        elif visibility.get('available') is not True:
            text, color = self.t('catalog_visibility_unavailable'), c['warn']
        else:
            minimum = visibility.get('minimum_altitude_deg')
            if not _finite(minimum):
                minimum = 30.0
            text = self.t('catalog_visibility_below_min',
                          min=format_number(minimum, 0))
            color = c['muted']
        try:
            self.catalog_visibility_label.configure(text=text, fg=color)
        except Exception:
            pass

    def _render_catalog_rows(self):
        try:
            self.catalog_list.delete(0, 'end')
            self.catalog_shown = 0
            self._catalog_has_more = False
            if not self.catalog_visible:
                self.catalog_list.insert('end', self.t('catalog_empty'))
                self._update_catalog_more_button()
                return
            self._append_catalog_rows()
        except Exception:
            pass

    def _append_catalog_rows(self):
        try:
            total = len(self.catalog_visible)
            end = min(total, self.catalog_shown + max(1, int(self.CATALOG_PAGE_SIZE)))
            rows = []
            for target in self.catalog_visible[self.catalog_shown:end]:
                name = self._catalog_target_name(target)
                kind_value = target.get('type') or target.get('kind') or ''
                line = '%s · %s' % (name, kind_value) if kind_value else name
                altitude = self._catalog_altitude_text(target)
                if altitude:
                    line += ' · ' + altitude
                rows.append(line)
            if rows:
                self.catalog_list.insert('end', *rows)
            self.catalog_shown = end
        except Exception:
            pass
        self._update_catalog_more_button()

    def _update_catalog_more_button(self):
        if not hasattr(self, 'catalog_more_btn'):
            return
        remaining = max(0, len(self.catalog_visible) - int(self.catalog_shown))
        self._catalog_has_more = remaining > 0
        try:
            self.catalog_more_btn.configure(
                text=(self.t('catalog_show_more_left', n=remaining)
                      if remaining > 0 else self.t('catalog_show_more')))
        except Exception:
            pass
        self._sync_catalog_more_visibility()

    def _sync_catalog_more_visibility(self):
        if not getattr(self, '_widgets_ready', False) or not hasattr(self, 'catalog_more_btn'):
            return
        try:
            mapped = bool(self.catalog_more_btn.winfo_manager())
            if self._catalog_has_more:
                if not mapped:
                    if self._compact:
                        self.catalog_more_btn.pack(side='top', fill='x',
                                                   pady=(self.px(4), 0))
                    else:
                        self.catalog_more_btn.pack(side='left', padx=(self.px(8), 0))
            elif mapped:
                self.catalog_more_btn.pack_forget()
        except Exception:
            pass

    def _catalog_show_more(self):
        if self._closed:
            return
        self._append_catalog_rows()

    def goto_selected(self):
        if self._goto_starting or self._goto_job_id:
            self.notice(self.t('goto_in_progress'), 'warn')
            return
        try:
            selection = self.catalog_list.curselection()
        except Exception:
            selection = ()
        if not selection or selection[0] >= len(self.catalog_visible):
            self.notice(self.t('goto_need_target'), 'warn')
            return
        target = dict(self.catalog_visible[selection[0]])
        mount = self._mount_selected()
        if not mount:
            self.notice(self.t('goto_mount_unavailable'), 'warn')
            return
        state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
        if not state.get('tracking'):
            self.notice(self.t('goto_tracking_required'), 'warn')
            return
        if target.get('above_min_altitude') is False:
            self.notice(self.t('goto_below_horizon_hint'), 'warn')
            return
        if not _finite(target.get('ra_deg')) or not _finite(target.get('dec_deg')):
            self.notice(self.t('goto_failed', message='coordinates unavailable'), 'bad')
            return
        label = str(target.get('name') or target.get('id') or '—')
        ra_hours = float(target['ra_deg']) / 15.0
        dec = float(target['dec_deg'])
        if not self.confirm(self.t('goto_confirm_title'),
                            self.t('goto_confirm_msg', target=label,
                                   ra=format_number(ra_hours, 4), dec=format_number(dec, 3)),
                            danger=True):
            return
        self._goto_epoch += 1
        epoch = self._goto_epoch
        self._goto_starting = True
        self._goto_job_id = None
        self._goto_target_label = label
        self.notice(self.t('goto_starting', target=label), 'muted')
        self._render_mount()

        def is_current():
            return epoch == self._goto_epoch and not self._closed

        def work():
            current = target
            if target.get('dynamic') or target.get('kind') == 'solar-system':
                fresh = self.client.call('catalog.query', {
                    'id': target.get('id'), 'kinds': ['solar-system'], 'limit': 1}, timeout=20)
                if not is_current():
                    return {'cancelled': True}
                items = fresh.get('targets') if isinstance(fresh, dict) else None
                match = None
                for item in (items or []):
                    if isinstance(item, dict) and item.get('id') == target.get('id'):
                        match = item
                        break
                if not match or not _finite(match.get('ra_deg')) or not _finite(match.get('dec_deg')):
                    raise GatewayError('dynamic_refresh_failed',
                                       self.t('goto_dynamic_refresh_failed', message='target unavailable'))
                current = dict(target)
                current.update({'ra_deg': match.get('ra_deg'), 'dec_deg': match.get('dec_deg')})
            if not is_current():
                return {'cancelled': True}
            ra = float(current['ra_deg']) / 15.0
            dec_value = float(current['dec_deg'])
            job = None
            last_busy = None
            for attempt in range(3):
                if not is_current():
                    return {'cancelled': True}
                try:
                    job = self.client.call('mount.goto', {
                        'ra_hours': ra, 'dec_deg': dec_value,
                        'epoch': 'J2000', 'timeout_seconds': 120}, timeout=30)
                    last_busy = None
                    break
                except GatewayError as error:
                    if error.code == 'busy' and attempt < 2:
                        last_busy = error
                        time.sleep(0.8 + attempt * 0.6)
                        continue
                    raise
            if job is None:
                raise last_busy or GatewayError('busy', 'mount busy')
            if not is_current():
                job_id = job.get('job_id') if isinstance(job, dict) else None
                if job_id:
                    try:
                        self.client.call('mount.stop', {}, timeout=12)
                    except GatewayError:
                        pass
                return {'cancelled': True}
            return {'job': job, 'ra_hours': ra, 'dec_deg': dec_value}

        def done(result):
            self._goto_starting = False
            if epoch != self._goto_epoch or self._closed:
                self._render_mount()
                return
            if isinstance(result, dict) and result.get('cancelled'):
                self._render_mount()
                return
            job = result.get('job') if isinstance(result, dict) else None
            job_id = job.get('job_id') if isinstance(job, dict) else None
            if not job_id:
                self.notice(self.t('goto_failed', message='mount job did not start'), 'bad')
                self._render_mount()
                return
            self._goto_job_id = job_id
            self.notice(self.t('goto_running', target=label, state=job.get('state') or 'running'), 'muted')
            self._render_mount()
            self._poll_goto_job(epoch, job_id, label)

        def failed(error):
            self._goto_starting = False
            if epoch != self._goto_epoch or self._closed:
                self._render_mount()
                return
            message = self.error_text(error)
            if error.code == 'dynamic_refresh_failed':
                message = error.message or message
            self.notice(self.t('goto_failed', message=message), 'bad')
            self._render_mount()

        self._run_background(work, done, failed)

    def _poll_goto_job(self, epoch, job_id, label):
        def worker():
            while not self._closed and epoch == self._goto_epoch and job_id == self._goto_job_id:
                try:
                    status = self.client.call('mount.status', {'job_id': job_id}, timeout=15)
                except GatewayError as error:
                    self._post(self._goto_poll_failed, epoch, job_id, error)
                    return
                if self._closed or epoch != self._goto_epoch or job_id != self._goto_job_id:
                    return
                state = status.get('state') if isinstance(status, dict) else None
                if state in ('succeeded', 'failed', 'cancelled'):
                    self._post(self._goto_finished, epoch, job_id, label, status)
                    return
                self._post(self._goto_progress, epoch, job_id, label, state or 'running')
                if self._stop_event.wait(1.0):
                    return

        thread = threading.Thread(target=worker, daemon=True)
        self._task_threads.append(thread)
        thread.start()

    def _goto_progress(self, epoch, job_id, label, state):
        if epoch != self._goto_epoch or job_id != self._goto_job_id or self._closed:
            return
        self.notice(self.t('goto_running', target=label, state=state), 'muted')

    def _goto_finished(self, epoch, job_id, label, status):
        if epoch != self._goto_epoch or job_id != self._goto_job_id or self._closed:
            return
        self._goto_job_id = None
        self._goto_target_label = None
        state = status.get('state') if isinstance(status, dict) else 'failed'
        if state == 'succeeded':
            self.notice(self.t('goto_succeeded'), 'ok')
        elif state == 'cancelled':
            self.notice(self.t('goto_cancelled'), 'warn')
        else:
            detail = status.get('error') if isinstance(status, dict) else ''
            self.notice(self.t('goto_failed', message=detail or state), 'bad')
        self._render_mount()

    def _goto_poll_failed(self, epoch, job_id, error):
        if epoch != self._goto_epoch or job_id != self._goto_job_id or self._closed:
            return
        self._goto_job_id = None
        self._goto_target_label = None
        self.notice(self.t('goto_failed', message=self.error_text(error)), 'bad')
        self._render_mount()

    # -- plate solve / mount sync / SharpCap annotation -------------------
    def _sharpcap_available(self):
        return bool(isinstance(self.sharpcap, dict) and self.sharpcap.get('available') is True)

    def _sharpcap_failure_text(self, status=None):
        status = status if isinstance(status, dict) else self.sharpcap
        failure = str((status or {}).get('failure') or '')
        lower = failure.lower()
        if 'too far from mount position' in lower:
            return self.t('failure_too_far')
        if 'no plate solving information' in lower:
            return self.t('failure_no_solve_info')
        return failure

    def _describe_solve(self, result):
        if not isinstance(result, dict):
            return ''
        position = result.get('position') if isinstance(result.get('position'), dict) else {}
        stars = result.get('stars_found')
        try:
            star_count = str(int(stars))
        except (TypeError, ValueError):
            star_count = '—'
        return self.t(
            'solve_describe_line',
            ra=format_number(position.get('right_ascension_raw'), 4),
            dec=format_number(position.get('declination_raw'), 3),
            stars=self.t('solve_stars', n=star_count))

    def _coordinate_label(self, coords):
        return 'RA %sh · Dec %s° · %s' % (
            format_number(coords.get('ra_hours'), 4),
            format_number(coords.get('dec_deg'), 3),
            coords.get('epoch') or 'J2000')

    def _set_solve_note(self, text):
        self._solve_note = str(text or '')
        try:
            self.solve_note_label.configure(text=self._solve_note)
            mapped = bool(self.solve_note_label.winfo_manager())
            if self._solve_note:
                if not mapped:
                    self.solve_note_label.pack(anchor='w', pady=(self.px(6), 0))
            elif mapped:
                self.solve_note_label.pack_forget()
        except Exception:
            pass

    def _apply_sharpcap_status(self, status):
        if not isinstance(status, dict):
            return
        self.sharpcap = status
        if getattr(self, '_widgets_ready', False) and hasattr(self, 'sharpcap_state_label'):
            self._render_sharpcap()

    def _render_sharpcap(self):
        if not hasattr(self, 'sharpcap_state_label'):
            return
        c = self.colors
        status = self.sharpcap if isinstance(self.sharpcap, dict) else None
        if status is None:
            state_text, state_color = '—', c['muted']
            body = self.t('sharpcap_status_unknown')
            body_color = c['muted']
        elif status.get('available') is not True:
            state_text, state_color = self.t('unavailable'), c['warn']
            body = self.t('annotation_unavailable')
            body_color = c['warn']
        else:
            solved = status.get('has_plate_solve_info') is True
            state_text = self.t('solve_state_solved') if solved else self.t('solve_state_unsolved')
            state_color = c['ok'] if solved else c['muted']
            text = state_text
            active = status.get('active')
            if active is True:
                text += ' · ' + self.t('annotation_open')
            elif active is False:
                text += ' · ' + self.t('annotation_closed')
            describe = status.get('describe')
            failure = self._sharpcap_failure_text(status)
            if describe:
                text += ' · ' + str(describe)
            elif failure:
                text += ' · ' + failure
            body = text
            if failure:
                body_color = c['warn']
            elif solved:
                body_color = c['ok']
            else:
                body_color = c['muted']
        self.sharpcap_state_label.configure(text=state_text, fg=state_color)
        self.sharpcap_status_label.configure(text=body, fg=body_color)

        camera = self.camera if isinstance(self.camera, dict) else {}
        camera_ok = bool(camera.get('connected') and camera.get('device_open'))
        mount_ok = self._mount_selected() is not None
        server_jog = self.server_jog if isinstance(self.server_jog, dict) else {}
        jog_live = (server_jog.get('state') not in (None, 'idle') or
                    server_jog.get('stop_pending') is True)
        motion_active = self._mount_motion_active() or jog_live
        capture_active = (self._capture_job_active() or bool(self._busy.get('save')) or
                          bool(self._busy.get('raw')))
        solve_active = self.solve_job is not None
        annotation_busy = bool(self._busy.get('annotation'))
        sync_busy = bool(self._busy.get('sync'))
        available = bool(status and status.get('available') is True)
        annotation_active = bool(status and status.get('active') is True)
        solve_ready = bool(self.connected and camera_ok and not solve_active and
                           not annotation_busy and not sync_busy and
                           not self._busy.get('camera') and
                           not self._busy.get('tracking') and not capture_active)
        solve_sync_ready = bool(solve_ready and mount_ok and not motion_active)
        if annotation_active:
            annotate_ready = bool(self.connected and available and
                                  not annotation_busy and not sync_busy)
            annotate_text = self.t('close_annotation')
        else:
            annotate_ready = bool(solve_ready and available)
            annotate_text = self.t('deep_sky_annotation')
        self._set_enabled(self.solve_btn, solve_ready, disabled_bg=c['disabled_bg'])
        self._set_enabled(self.solve_sync_btn, solve_sync_ready, disabled_bg=c['disabled_bg'])
        try:
            self.annotate_btn.configure(text=annotate_text)
        except Exception:
            pass
        self._set_enabled(self.annotate_btn, annotate_ready, disabled_bg=c['disabled_bg'])

    def run_solve(self):
        self.start_solve('solve')

    def solve_and_sync(self):
        self.start_solve('sync')

    def start_solve(self, mode='solve'):
        if self._closed or self.solve_job is not None:
            return
        if mode not in ('solve', 'sync', 'annotation'):
            mode = 'solve'
        if not self.connected or self.client is None:
            self.notice(self.t('status_gateway_down'), 'bad')
            return
        camera = self.camera if isinstance(self.camera, dict) else {}
        if not (camera.get('connected') and camera.get('device_open')):
            self.notice(self.t('solve_camera_required'), 'warn')
            return
        if (self._busy.get('camera') or self._busy.get('save') or self._busy.get('raw') or
                self._busy.get('tracking') or self._capture_job_active() or
                self._busy.get('sync') or self._busy.get('annotation')):
            self.notice(self.t('solve_busy'), 'warn')
            return
        server_jog = self.server_jog if isinstance(self.server_jog, dict) else {}
        jog_live = (server_jog.get('state') not in (None, 'idle') or
                    server_jog.get('stop_pending') is True)
        if mode == 'sync':
            mount = self._mount_selected()
            if not mount:
                self.notice(self.t('solve_mount_unavailable'), 'warn')
                return
            state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
            if not state.get('tracking'):
                self.notice(self.t('sync_need_tracking'), 'warn')
                return
            if self._mount_motion_active() or jog_live:
                self.notice(self.t('tracking_busy_notice'), 'warn')
                return
        if mode == 'annotation' and not self._sharpcap_available():
            self.notice(self.t('annotation_unavailable'), 'bad')
            return
        self._solve_token += 1
        token = self._solve_token
        stop_seq = self._stop_seq
        self.solve_job = {'state': 'starting'}
        self.solve_result = None
        self._solve_mode = mode
        self._set_solve_note(self.t('solving'))
        self.notice(self.t('solving'), 'muted')
        self._render()
        poll_interval = max(0.001, float(self.SOLVE_POLL_INTERVAL))
        timeout_seconds = max(0.01, float(self.SOLVE_TIMEOUT_SECONDS))

        def worker():
            try:
                job = self.client.call('annotation.identify.start', {}, timeout=20)
            except GatewayError as error:
                self._post(self._solve_failed, token, error)
                return
            except Exception as error:
                self._post(self._solve_failed, token,
                           GatewayError('operation_failed', str(error)))
                return
            if not isinstance(job, dict) or not job.get('job_id'):
                self._post(self._solve_failed, token,
                           GatewayError('invalid_response', 'invalid solve job'))
                return
            job_id = job.get('job_id')
            self._post(self._solve_progress, token, job, 0.0)
            started = time.monotonic()
            consecutive_errors = 0
            while not self._closed and token == self._solve_token:
                if time.monotonic() - started > timeout_seconds:
                    self._post(self._solve_timeout, token)
                    return
                time.sleep(poll_interval)
                if self._closed or token != self._solve_token:
                    return
                try:
                    status = self.client.call(
                        'annotation.identify.status', {'job_id': job_id}, timeout=20)
                    consecutive_errors = 0
                except GatewayError as error:
                    consecutive_errors += 1
                    if consecutive_errors >= 3:
                        self._post(self._solve_failed, token, error)
                        return
                    continue
                except Exception as error:
                    consecutive_errors += 1
                    if consecutive_errors >= 3:
                        self._post(self._solve_failed, token,
                                   GatewayError('operation_failed', str(error)))
                        return
                    continue
                if not isinstance(status, dict):
                    consecutive_errors += 1
                    if consecutive_errors >= 3:
                        self._post(self._solve_failed, token,
                                   GatewayError('invalid_response', 'invalid solve status'))
                        return
                    continue
                elapsed = time.monotonic() - started
                state = str(status.get('state') or '').lower()
                if state in ('succeeded', 'failed', 'cancelled'):
                    self._post(self._solve_finished, token, status, stop_seq)
                    return
                self._post(self._solve_progress, token, status, elapsed)

        thread = threading.Thread(target=worker, daemon=True)
        self._task_threads.append(thread)
        thread.start()

    def _solve_progress(self, token, job, elapsed=None):
        if self._closed or token != self._solve_token or self.solve_job is None:
            return
        if isinstance(job, dict):
            self.solve_job = job
        if elapsed is None:
            elapsed = job.get('elapsed_seconds') if isinstance(job, dict) else 0.0
        if not _finite(elapsed):
            elapsed = 0.0
        text = self.t('solving_elapsed', elapsed=format_number(elapsed, 1))
        self._set_solve_note(text)
        self.notice(text, 'muted')
        self._render_sharpcap()

    def _solve_finished(self, token, status, stop_seq):
        if self._closed or token != self._solve_token:
            return
        mode = self._solve_mode
        self.solve_job = None
        self._solve_mode = None
        state = str(status.get('state') or '').lower()
        result = status.get('result') if isinstance(status, dict) else None
        success = bool(state == 'succeeded' and isinstance(result, dict) and
                       result.get('success') is True)
        if success:
            self.solve_result = result
            describe = self._describe_solve(result)
            self._set_solve_note(self.t('solve_detail', describe=describe))
            self.notice(self.t('solve_succeeded'), 'ok')
            self._render()
            if mode in ('sync', 'annotation') and stop_seq != self._stop_seq:
                self.notice(self.t('solve_next_cancelled'), 'warn')
                return
            if mode == 'sync':
                self._confirm_sync(result)
            elif mode == 'annotation':
                self._open_annotation()
            return
        message = ''
        if isinstance(result, dict):
            message = result.get('error_message') or ''
        if not message:
            message = status.get('error') or state or 'failed'
        text = self.t('not_solved_msg', message=message)
        self._set_solve_note(text)
        self.notice(text, 'bad')
        self._render()

    def _solve_failed(self, token, error):
        if self._closed or token != self._solve_token:
            return
        self.solve_job = None
        self._solve_mode = None
        text = self.t('solve_failed', message=self.error_text(error))
        self._set_solve_note(text)
        self.notice(text, 'bad')
        self._render()

    def _solve_timeout(self, token):
        if self._closed or token != self._solve_token:
            return
        self.solve_job = None
        self._solve_mode = None
        text = self.t('solve_timeout')
        self._set_solve_note(text)
        self.notice(text, 'bad')
        self._render()

    def _confirm_sync(self, result):
        coords = solve_coordinates(result)
        if coords is None:
            text = self.t('solve_no_coords')
            self._set_solve_note(text)
            self.notice(text, 'bad')
            self._render()
            return
        label = self._coordinate_label(coords)
        if not self.confirm(self.t('sync_confirm_title'),
                            self.t('sync_confirm_msg', label=label),
                            ok_text=self.t('solve_and_sync')):
            return
        if not self.connected or self.client is None:
            self.notice(self.t('status_gateway_down'), 'bad')
            return
        mount = self._mount_selected()
        action_state = (mount.get('state') if isinstance(mount, dict) and
                        isinstance(mount.get('state'), dict) else {})
        if not mount:
            self.notice(self.t('solve_mount_unavailable'), 'warn')
            return
        if not action_state.get('tracking'):
            self.notice(self.t('sync_need_tracking'), 'warn')
            return
        server_jog = self.server_jog if isinstance(self.server_jog, dict) else {}
        jog_live = (server_jog.get('state') not in (None, 'idle') or
                    server_jog.get('stop_pending') is True)
        if self._mount_motion_active() or jog_live:
            self.notice(self.t('tracking_busy_notice'), 'warn')
            return
        self._issue_sync(coords, label)

    def _issue_sync(self, coords, label):
        if self._closed or self._busy.get('sync'):
            return
        self._busy['sync'] = True
        self._set_solve_note(self.t('syncing'))
        self.notice(self.t('syncing'), 'muted')
        self._render()

        def work():
            return self.client.call(
                'mount.sync',
                {'ra_hours': coords['ra_hours'], 'dec_deg': coords['dec_deg'],
                 'epoch': coords['epoch']},
                timeout=20)

        def done(result):
            self._busy['sync'] = False
            if self._closed:
                return
            self._set_solve_note(self.t('synced', label=label))
            self.notice(self.t('solve_sync_complete'), 'ok')
            self._render()
            self._refresh_mount_after_sync()

        def failed(error):
            self._busy['sync'] = False
            if self._closed:
                return
            if getattr(error, 'code', '') == 'tracking_required':
                hint = self.t('sync_need_tracking')
            else:
                hint = self.error_text(error)
            text = self.t('sync_failed', hint=hint)
            self._set_solve_note(text)
            self.notice(text, 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _refresh_mount_after_sync(self):
        if self._closed or self.client is None:
            return

        def work():
            return self.client.call('mount.status', {}, timeout=5)

        def done(payload):
            if self._closed:
                return
            if isinstance(payload, dict):
                self._apply_mount_payload(payload)
                self._render()

        self._run_background(work, done, None)

    def toggle_annotation(self):
        if self._closed or self._busy.get('annotation') or self.solve_job is not None:
            return
        if not self.connected or self.client is None:
            self.notice(self.t('status_gateway_down'), 'bad')
            return
        if not self._sharpcap_available():
            self.notice(self.t('annotation_unavailable'), 'bad')
            return
        status = self.sharpcap if isinstance(self.sharpcap, dict) else {}
        if status.get('active') is True:
            self._stop_annotation()
            return
        self.start_solve('annotation')

    def _open_annotation(self):
        if self._closed or not self.connected or self._busy.get('annotation'):
            return
        self._busy['annotation'] = True
        self._set_solve_note(self.t('annotating_opening'))
        self.notice(self.t('annotating_opening'), 'muted')
        self._render()

        def work():
            return self.client.call(
                'sharpcap.annotation.start', {'mode': 'nearby'}, timeout=45)

        def done(result):
            self._busy['annotation'] = False
            if self._closed:
                return
            status = None
            if isinstance(result, dict) and isinstance(result.get('status'), dict):
                status = result.get('status')
            if isinstance(status, dict):
                self.sharpcap = status
            active = bool(isinstance(status, dict) and status.get('active') is True)
            text = self.t('annotation_opened') if active else self.t('annotation_requested')
            self._set_solve_note(text)
            self.notice(text, 'ok')
            self._render()
            self._annotation_epoch += 1
            self._wait_for_annotation(self._annotation_epoch)

        def failed(error):
            self._busy['annotation'] = False
            if self._closed:
                return
            text = self.t('annotation_failed', message=self.error_text(error))
            self._set_solve_note(text)
            self.notice(text, 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _stop_annotation(self):
        if self._closed or self._busy.get('annotation'):
            return
        self._annotation_epoch += 1
        self._busy['annotation'] = True
        self._set_solve_note(self.t('annotation_closing'))
        self.notice(self.t('annotation_closing'), 'muted')
        self._render()

        def work():
            return self.client.call('sharpcap.annotation.stop', {}, timeout=15)

        def done(result):
            self._busy['annotation'] = False
            if self._closed:
                return
            closed = bool(isinstance(result, dict) and result.get('closed') is True)
            if not closed:
                text = self.t('annotation_close_failed', message='close not confirmed')
                self._set_solve_note(text)
                self.notice(text, 'bad')
                self._render()
                return
            status = result.get('status') if isinstance(result.get('status'), dict) else None
            if isinstance(status, dict):
                self.sharpcap = status
            self._set_solve_note(self.t('annotation_closed_note'))
            self.notice(self.t('annotation_closed_notice'), 'ok')
            self._render()

        def failed(error):
            self._busy['annotation'] = False
            if self._closed:
                return
            text = self.t('annotation_close_failed', message=self.error_text(error))
            self._set_solve_note(text)
            self.notice(text, 'bad')
            self._render()

        self._run_background(work, done, failed)

    def _wait_for_annotation(self, epoch):
        if self._closed or self.client is None:
            return
        poll_interval = max(0.001, float(self.ANNOTATION_POLL_INTERVAL))
        wait_seconds = max(0.01, float(self.ANNOTATION_WAIT_SECONDS))
        hint_delay = max(0.0, float(self.ANNOTATION_FAILURE_HINT_DELAY))

        def worker():
            started = time.monotonic()
            hint_sent = False
            while not self._closed and epoch == self._annotation_epoch:
                try:
                    status = self.client.call('sharpcap.annotation.status', {}, timeout=10)
                except Exception:
                    status = None
                if self._closed or epoch != self._annotation_epoch:
                    return
                if isinstance(status, dict):
                    self._post(self._annotation_status_update, epoch, status)
                    if status.get('has_plate_solve_info') is True:
                        self._post(self._annotation_ready, epoch, status)
                        return
                    failure = str(status.get('failure') or '').lower()
                    elapsed = time.monotonic() - started
                    if not hint_sent and elapsed >= hint_delay and (
                            'too far from mount position' in failure or
                            'no plate solving information' in failure):
                        hint_sent = True
                        self._post(self._annotation_failure_hint, epoch, status)
                if time.monotonic() - started >= wait_seconds:
                    self._post(self._annotation_wait_timeout, epoch)
                    return
                time.sleep(poll_interval)

        thread = threading.Thread(target=worker, daemon=True)
        self._task_threads.append(thread)
        thread.start()

    def _annotation_status_update(self, epoch, status):
        if self._closed or epoch != self._annotation_epoch:
            return
        self.sharpcap = status
        self._render_sharpcap()

    def _annotation_ready(self, epoch, status):
        if self._closed or epoch != self._annotation_epoch:
            return
        self.sharpcap = status
        self._render_sharpcap()
        parts = [self.t('solve_state_solved')]
        if status.get('active') is True:
            parts.append(self.t('annotation_open'))
        elif status.get('active') is False:
            parts.append(self.t('annotation_closed'))
        if status.get('describe'):
            parts.append(str(status.get('describe')))
        self._set_solve_note(self.t('annotation_status_note', text=' · '.join(parts)))

    def _annotation_failure_hint(self, epoch, status):
        if self._closed or epoch != self._annotation_epoch:
            return
        self.sharpcap = status
        self._render_sharpcap()
        failure = self._sharpcap_failure_text(status)
        if failure:
            self._set_solve_note(self.t('annotation_status_note', text=failure))

    def _annotation_wait_timeout(self, epoch):
        if self._closed or epoch != self._annotation_epoch:
            return
        self._set_solve_note(self.t('annotation_status_note', text=self.t('annotation_not_resolved')))

    # -- render -----------------------------------------------------------
    def _render(self):
        if self._closed:
            return
        try:
            if not self.conn_pill.winfo_exists():
                return
        except Exception:
            return
        c = self.colors
        self.conn_pill.configure(
            text=self._pill_text(self.t('ui'), self.connected),
            fg=c['ok'] if self.connected else c['danger'])
        self._render_camera()
        self._render_capture()
        self._render_mount()
        self._render_focuser()
        self._render_sharpcap()

        camera = self.camera if isinstance(self.camera, dict) else None
        camera_ok = bool(camera and camera.get('connected') and camera.get('device_open'))
        motion_active = self._mount_motion_active()
        capture_active = self._capture_job_active()
        format_busy = bool(self._busy.get('format'))
        has_still_format = self._camera_has_format_kind('still')
        save_enabled = bool(self.connected and camera_ok and has_still_format and
                            not self._busy['save'] and not format_busy and
                            not motion_active and not capture_active)
        raw_enabled = bool(self.connected and camera_ok and has_still_format and
                           not self._busy['raw'] and not format_busy and
                           not motion_active and not capture_active)
        self._set_enabled(self.save_btn, save_enabled, disabled_bg=c['disabled_bg'])
        if not self._busy['save']:
            self.save_btn.configure(text=self.t('save_view'))
        self._set_enabled(self.raw_btn, raw_enabled, disabled_bg=c['disabled_bg'])
        if not self._busy['raw']:
            self.raw_btn.configure(text=self.t('raw_capture'))
        self.stop_btn.configure(state='normal')
        self._set_enabled(
            self.goto_btn,
            bool(self.connected and not self._goto_starting and not self._goto_job_id),
            disabled_bg=c['disabled_bg'])

    # -- focus loss / close ----------------------------------------------
    def _on_root_unmap(self, event=None):
        if event is not None and getattr(event, 'widget', None) is not self.root:
            return
        self._reset_pointer_scroll()

    def on_close(self, destroy_root=True):
        if self._closed:
            return
        # Best-effort safety stop before closing the window.  Only contact the
        # mount when a GoTo is active or the mount is already slewing, so
        # closing an idle console never sends device commands.
        mount = self.mount if isinstance(self.mount, dict) else {}
        mount_state = mount.get('state') if isinstance(mount.get('state'), dict) else {}
        server_jog = self.server_jog if isinstance(self.server_jog, dict) else {}
        needs_stop = bool(
            self._goto_starting or self._goto_job_id or
            mount_state.get('slewing') is True or
            server_jog.get('state') not in (None, 'idle') or
            server_jog.get('stop_pending') is True)
        self._goto_epoch += 1
        self._solve_token += 1
        self._annotation_epoch += 1
        self._focuser_slow_token += 1
        self._cancel_focuser_slow_warning()
        self._focuser_busy = False
        self._focuser_stop_busy = False
        self.solve_job = None
        self._solve_mode = None
        self._stop_event.set()
        self._cancel_pan_flush()
        self._closed = True
        cancel_ids = [self._after_id, self._titlebar_after]
        cancel_ids.extend(getattr(self, '_startup_guard_after_ids', []) or [])
        for after_id in cancel_ids:
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except Exception:
                    pass
        self._after_id = None
        self._titlebar_after = None
        self._startup_guard_after_ids = []
        try:
            if self.connected and needs_stop:
                stopping = threading.Event()

                def stop_all():
                    try:
                        self.client.call('mount.stop', {}, timeout=3)
                    except GatewayError:
                        pass
                    stopping.set()
                thread = threading.Thread(target=stop_all, daemon=True)
                thread.start()
                stopping.wait(3.0)
        except Exception:
            pass
        if destroy_root:
            try:
                self.root.destroy()
            except Exception:
                pass


def main(argv=None):
    parser = argparse.ArgumentParser(description='TouchUI for SharpCap native Tkinter console')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--theme', default='dark', choices=THEME_ORDER)
    parser.add_argument('--language', default=None)
    args = parser.parse_args(argv)
    enable_dpi_awareness()
    import tkinter as tk
    from bridge.config import load_ui_language, normalize_ui_language
    language = normalize_ui_language(args.language) if args.language else None
    if language is None:
        try:
            language = load_ui_language()
        except Exception:
            language = 'en'
    root = tk.Tk()
    try:
        client = GatewayClient(port=args.port)
    except GatewayError as error:
        app = NativeConsoleApp(root, client=None, language=language, theme=args.theme)
        app._apply_dark_titlebar()
        app.notice(app.error_text(error), 'bad')
        root.mainloop()
        return 1
    NativeConsoleApp(root, client, language=language, theme=args.theme)
    root.mainloop()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
