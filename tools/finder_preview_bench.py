#!/usr/bin/env python3
"""Dev-only offline preview JPEG quality / latency benchmark (Phase 14).

Generates a deterministic synthetic star field (bright/dim stars, dense
cluster, low-contrast nebula, defocused stars), applies the preview matrix
(A..G x exposures x Day/Night/Deep Night) on the SAME source frame per
exposure, and writes JSON/Markdown tables.  It also clearly marks hardware
columns as HARDWARE_BENCHMARK_PENDING: host PIL/numpy measurements are not
ESP32 or USB measurements and never select a new firmware default by
themselves.

This tool is NOT part of the public package or runtime.  Pillow and numpy
are used only in this development tool; the production runtime keeps its
standard-library-first, no-new-dependency policy.
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import statistics
import sys
import time

DEFAULT_CONFIGS = {
    'A': (960, 72),
    'B': (720, 72),
    'C': (720, 65),
    'D': (720, 55),
    'E': (960, 60),
    'F': (800, 65),
    'G': (640, 65),
}
DEFAULT_EXPOSURES = (50, 100, 200, 500, 1000)
DEFAULT_THEMES = ('day', 'night', 'deep-night')
HARDWARE_PENDING = 'HARDWARE_BENCHMARK_PENDING'


def _require_deps():
    try:
        import numpy as np
        from PIL import Image
    except Exception as error:  # pragma: no cover - environment dependent
        raise RuntimeError('finder_preview_bench requires Pillow and numpy '
                           'in the development environment: %s' % error)
    return np, Image


def parse_configs(spec):
    if not spec:
        return dict(DEFAULT_CONFIGS)
    chosen = {}
    for item in spec.split(','):
        name = item.strip().upper()
        if name not in DEFAULT_CONFIGS:
            raise ValueError('unknown config %r (available: %s)' %
                             (item, ','.join(sorted(DEFAULT_CONFIGS))))
        chosen[name] = DEFAULT_CONFIGS[name]
    return chosen


def parse_list(text, cast, name):
    if not text:
        return []
    result = []
    for item in text.split(','):
        item = item.strip()
        if not item:
            continue
        try:
            result.append(cast(item))
        except ValueError:
            raise ValueError('invalid %s value %r' % (name, item))
    return result


def make_synthetic_scene(width=1280, height=960, seed=1400):
    """Deterministic RGB star field; returns (uint8 RGB array, metadata)."""
    np, _Image = _require_deps()
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    # Low-contrast nebula background with smooth structures and a dark lane.
    base = 26.0 + 5.0 * (xx / max(1, width - 1)) - 3.0 * (yy / max(1, height - 1))
    nebula = np.zeros((height, width), dtype=np.float32)
    for _ in range(7):
        cx = rng.uniform(width * 0.15, width * 0.85)
        cy = rng.uniform(height * 0.15, height * 0.85)
        sx = rng.uniform(width * 0.08, width * 0.24)
        sy = rng.uniform(height * 0.08, height * 0.22)
        amp = rng.uniform(4.0, 11.0)
        nebula += amp * np.exp(-(((xx - cx) / sx) ** 2 +
                                 ((yy - cy) / sy) ** 2) * 0.5)
    lane = 8.0 * np.exp(-(((yy - height * 0.52) / (height * 0.045)) ** 2))
    gray = np.clip(base + nebula - lane, 6.0, 90.0)
    rgb = np.stack([gray * 0.96, gray * 0.99, gray * 1.06], axis=2)

    stars = []

    def add_star(x, y, amp, sigma, kind):
        nonlocal rgb
        if not (2 <= x < width - 2 and 2 <= y < height - 2):
            return
        # Bounded local window keeps generation fast and deterministic.
        r = int(max(3, math.ceil(sigma * 4)))
        x0, x1 = max(0, int(x) - r), min(width, int(x) + r + 1)
        y0, y1 = max(0, int(y) - r), min(height, int(y) + r + 1)
        gy, gx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        profile = amp * np.exp(-(((gx - x) ** 2 + (gy - y) ** 2) /
                                 (2.0 * sigma * sigma)))
        color = np.array([1.0, 0.98, 0.93], dtype=np.float32)
        if kind == 'nebula_star':
            color = np.array([0.90, 0.96, 1.0], dtype=np.float32)
        rgb[y0:y1, x0:x1] += profile[:, :, None] * color[None, None, :]
        stars.append({'x': float(x), 'y': float(y), 'amp': float(amp),
                      'sigma': float(sigma), 'kind': kind})
        return

    # Bright stars (including one slightly defocused star).
    add_star(width * 0.36, height * 0.42, 235.0, 1.6, 'bright')
    add_star(width * 0.62, height * 0.31, 190.0, 2.0, 'bright')
    add_star(width * 0.56, height * 0.68, 150.0, 5.5, 'defocused')
    add_star(width * 0.22, height * 0.72, 120.0, 1.8, 'bright')
    # Dense cluster.
    cluster_cx, cluster_cy = width * 0.68, height * 0.58
    for _ in range(28):
        x = rng.normal(cluster_cx, width * 0.055)
        y = rng.normal(cluster_cy, height * 0.065)
        add_star(x, y, float(rng.uniform(14.0, 48.0)),
                 float(rng.uniform(1.1, 2.2)), 'cluster')
    # Faint field stars.
    for _ in range(46):
        x = rng.uniform(8, width - 8)
        y = rng.uniform(8, height - 8)
        add_star(x, y, float(rng.uniform(6.0, 22.0)),
                 float(rng.uniform(1.0, 1.9)), 'faint')
    # A few nebula-embedded stars for low-contrast detail.
    for _ in range(10):
        x = rng.uniform(width * 0.12, width * 0.54)
        y = rng.uniform(height * 0.12, height * 0.50)
        add_star(x, y, float(rng.uniform(9.0, 20.0)),
                 float(rng.uniform(1.2, 2.4)), 'nebula_star')
    rgb = np.clip(rgb, 0.0, 255.0)
    # Very small deterministic sensor noise; same seed for all configs.
    dir_noise = rng.normal(0.0, 0.6, size=(height, width, 1)).astype(np.float32)
    rgb = np.clip(rgb + dir_noise, 0.0, 255.0).astype(np.uint8)
    return rgb, {'stars': stars, 'width': width, 'height': height,
                 'seed': int(seed)}


def synthesize_exposure(source_meta, source_rgb, exposure_ms, seed=1400):
    """Exposure-scaled, deterministic-noisy source (identical for all configs)."""
    np, _Image = _require_deps()
    scale = max(0.05, float(exposure_ms) / 50.0)
    arr = source_rgb.astype(np.float32) * scale
    # Cap very bright stars like a sensor while preserving dark structure.
    arr = np.clip(arr, 0.0, 255.0)
    rng = np.random.default_rng(int(seed) + int(exposure_ms) * 131)
    # Read noise dominates short exposures; deterministic and same per config.
    sigma = 1.2 + 16.0 / math.sqrt(max(10.0, float(exposure_ms)))
    noise = rng.normal(0.0, sigma, size=arr.shape[:2]).astype(np.float32)
    arr = np.clip(arr + noise[:, :, None], 0.0, 255.0).astype(np.uint8)
    return arr


def rgb_to_red_lum(rgb, gain_percent):
    """Same RGB565 + red-channel luminance math as firmware fin. red preview."""
    np, _Image = _require_deps()
    arr = rgb.astype(np.uint32)
    r5 = arr[:, :, 0] >> 3
    g6 = arr[:, :, 1] >> 2
    b5 = arr[:, :, 2] >> 3
    lum = (r5 * 629 + g6 * 608 + b5 * 240) >> 8
    gain = min(100, max(0, int(gain_percent)))
    if gain < 100:
        gain8 = (gain * 255 + 50) // 100
        lum = (lum * gain8 + 127) >> 8
    lum = (lum >> 3) << 3  # displayed 5-bit red channel
    return lum.astype(np.float32)


def _to_gray(rgb):
    np, _Image = _require_deps()
    arr = rgb.astype(np.float32)
    return arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114


def _psnr(a, b):
    np, _Image = _require_deps()
    mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    if mse <= 1e-9:
        return 99.0
    return round(10.0 * math.log10((255.0 * 255.0) / mse), 2)


def _resize_rgb(image_or_array, size):
    np, Image = _require_deps()
    if not hasattr(image_or_array, 'size'):
        image_or_array = Image.fromarray(image_or_array, mode='RGB')
    return np.asarray(image_or_array.resize(size, Image.Resampling.LANCZOS),
                      dtype=np.uint8)


def _star_contrast(gray, x, y, radius=2, ann_inner=4, ann_outer=7):
    np, _Image = _require_deps()
    h, w = gray.shape
    ix, iy = int(round(x)), int(round(y))
    if ix - ann_outer < 0 or iy - ann_outer < 0 or \
            ix + ann_outer >= w or iy + ann_outer >= h:
        return None
    patch = gray[iy - ann_outer:iy + ann_outer + 1,
                 ix - ann_outer:ix + ann_outer + 1]
    yy, xx = np.mgrid[-ann_outer:ann_outer + 1,
                      -ann_outer:ann_outer + 1]
    dist = np.sqrt(xx * xx + yy * yy)
    peak = float(np.max(patch[dist <= radius]))
    annulus = patch[(dist >= ann_inner) & (dist <= ann_outer)]
    background = float(np.median(annulus))
    return max(0.0, peak - background), background


def evaluate_decoded(reference_rgb, decoded_rgb, stars_out, theme='day',
                     gain_percent=100):
    """Image-quality metrics on one decoded frame vs same-source reference."""
    np, _Image = _require_deps()
    if theme == 'night':
        ref_gray = rgb_to_red_lum(reference_rgb, 100)
        dec_gray = rgb_to_red_lum(decoded_rgb, 100)
    elif theme == 'deep-night':
        ref_gray = rgb_to_red_lum(reference_rgb, 70)
        dec_gray = rgb_to_red_lum(decoded_rgb, 70)
    else:
        ref_gray = _to_gray(reference_rgb)
        dec_gray = _to_gray(decoded_rgb)

    ref_contrasts = []
    dec_contrasts = []
    detections = 0
    retained = 0
    for star in stars_out:
        if star['kind'] not in ('faint', 'cluster', 'nebula_star', 'defocused'):
            continue
        x, y = star['x'], star['y']
        ref_c = _star_contrast(ref_gray, x, y)
        dec_c = _star_contrast(dec_gray, x, y)
        if ref_c is None or dec_c is None:
            continue
        rc, _ = ref_c
        dc, _ = dec_c
        if rc < 1.5:
            continue
        detections += 1
        ref_contrasts.append(rc)
        dec_contrasts.append(dc)
        threshold = max(0.75, 0.35 * rc)
        if dc >= threshold:
            retained += 1
    retention = round(retained / float(detections), 4) if detections else None
    contrast_ratio = None
    if ref_contrasts:
        ratios = [d / r for d, r in zip(dec_contrasts, ref_contrasts) if r > 0]
        contrast_ratio = round(float(statistics.median(ratios)), 4) if ratios else None

    # Centroid offsets and halo RMS around bright (non-defocused) stars.
    offsets = []
    halo = []
    for star in stars_out:
        if star['kind'] != 'bright':
            continue
        x, y = star['x'], star['y']
        ix, iy = int(round(x)), int(round(y))
        r = 10
        if ix - r < 0 or iy - r < 0 or ix + r >= ref_gray.shape[1] or \
                iy + r >= ref_gray.shape[0]:
            continue
        win_r = ref_gray[iy - r:iy + r + 1, ix - r:ix + r + 1]
        win_d = dec_gray[iy - r:iy + r + 1, ix - r:ix + r + 1]
        halo.append(float(np.sqrt(np.mean((win_d - win_r) ** 2))))
        cr = 6
        sub_r = ref_gray[iy - cr:iy + cr + 1, ix - cr:ix + cr + 1]
        sub_d = dec_gray[iy - cr:iy + cr + 1, ix - cr:ix + cr + 1]
        gy, gx = np.mgrid[-cr:cr + 1, -cr:cr + 1].astype(np.float32)

        def centroid(sub):
            bg = float(np.median(sub))
            w = np.clip(sub - bg, 0.0, None)
            total = float(np.sum(w))
            if total <= 0:
                return None
            return (float(np.sum(w * gx) / total),
                    float(np.sum(w * gy) / total))

        cr_pos = centroid(sub_r)
        cd_pos = centroid(sub_d)
        if cr_pos and cd_pos:
            offsets.append(math.hypot(cd_pos[0] - cr_pos[0],
                                      cd_pos[1] - cr_pos[1]))

    # Background blockiness ratio: gradient at 8px JPEG boundaries vs interior.
    gray = _to_gray(decoded_rgb)
    if gray.shape[1] > 32 and gray.shape[0] > 32:
        dx = np.abs(np.diff(gray, axis=1))
        dy = np.abs(np.diff(gray, axis=0))
        bx = dx[:, 7::8]
        ix = np.delete(dx, np.s_[7::8], axis=1) if dx.shape[1] > 8 else dx
        by = dy[7::8, :]
        iy = np.delete(dy, np.s_[7::8], axis=0) if dy.shape[0] > 8 else dy
        bmean = float(np.mean(bx)) + float(np.mean(by))
        imean = (float(np.mean(ix)) if ix.size else 0.0) + \
                (float(np.mean(iy)) if iy.size else 0.0)
        blockiness = round(bmean / imean, 4) if imean > 1e-6 else None
    else:
        blockiness = None

    # 2x/4x crop zoom PSNR around a rich region (central 28% x 26%).
    h, w = ref_gray.shape
    x0, x1 = int(w * 0.34), int(w * 0.62)
    y0, y1 = int(h * 0.36), int(h * 0.68)
    zoom = {}
    for factor in (2, 4):
        patch_ref = np.clip(ref_gray[y0:y1, x0:x1], 0, 255)
        patch_dec = np.clip(dec_gray[y0:y1, x0:x1], 0, 255)
        # Nearest-neighbour zoom keeps per-pixel compression artifacts visible.
        up_ref = np.repeat(np.repeat(patch_ref, factor, axis=0), factor, axis=1)
        up_dec = np.repeat(np.repeat(patch_dec, factor, axis=0), factor, axis=1)
        zoom['zoom%dx_psnr_db' % factor] = _psnr(up_ref, up_dec)

    return {
        'dark_stars_evaluated': detections,
        'dark_star_retention': retention,
        'faint_contrast_ratio': contrast_ratio,
        'bright_halo_rms': round(float(np.mean(halo)), 3) if halo else None,
        'background_blockiness': blockiness,
        'centroid_offset_mean_px': (round(float(np.mean(offsets)), 4)
                                    if offsets else None),
        'centroid_offset_max_px': (round(float(np.max(offsets)), 4)
                                   if offsets else None),
        'zoom2x_psnr_db': zoom.get('zoom2x_psnr_db'),
        'zoom4x_psnr_db': zoom.get('zoom4x_psnr_db'),
    }


def run_matrix(configs=None, exposures=None, themes=None, width=1280,
               height=960, seed=1400):
    """Run the offline matrix; returns a JSON-serializable result dict."""
    np, Image = _require_deps()
    configs = configs or dict(DEFAULT_CONFIGS)
    exposures = list(exposures or DEFAULT_EXPOSURES)
    themes = list(themes or DEFAULT_THEMES)
    base_rgb, meta = make_synthetic_scene(width, height, seed)
    rows = []
    host_decode_ms = []
    host_night_ms = []
    for exposure_ms in exposures:
        source = synthesize_exposure(meta, base_rgb, exposure_ms, seed)
        source_img = Image.fromarray(source, mode='RGB')
        for name in sorted(configs):
            edge, quality = configs[name]
            ratio = min(1.0, float(edge) / float(max(width, height)))
            out_w = max(1, int(round(width * ratio)))
            out_h = max(1, int(round(height * ratio)))
            reference = _resize_rgb(source_img, (out_w, out_h))
            scaled_img = Image.fromarray(reference, mode='RGB')
            from io import BytesIO
            buf = BytesIO()
            encode_start = time.perf_counter()
            scaled_img.save(buf, format='JPEG', quality=int(quality),
                            optimize=False, subsampling=2)
            encode_ms = (time.perf_counter() - encode_start) * 1000.0
            jpeg = buf.getvalue()
            decode_start = time.perf_counter()
            decoded = np.asarray(Image.open(BytesIO(jpeg)).convert('RGB'),
                                 dtype=np.uint8)
            decode_ms = (time.perf_counter() - decode_start) * 1000.0
            host_decode_ms.append(decode_ms)
            scale_x = out_w / float(width)
            scale_y = out_h / float(height)
            stars_out = [dict(s, x=s['x'] * scale_x, y=s['y'] * scale_y)
                         for s in meta['stars']]
            for theme in themes:
                night_start = time.perf_counter()
                metrics = evaluate_decoded(reference, decoded, stars_out,
                                           theme=theme)
                night_ms = (time.perf_counter() - night_start) * 1000.0
                if theme != 'day':
                    host_night_ms.append(night_ms)
                rows.append({
                    'configuration': '%s %dpx/q%d' % (name, edge, quality),
                    'config': name, 'edge': edge, 'quality': quality,
                    'exposure_ms': exposure_ms, 'theme': theme,
                    'output_size': [out_w, out_h],
                    'jpeg_bytes': len(jpeg),
                    'offline_encode_ms': round(encode_ms, 3),
                    'offline_decode_ms': round(decode_ms, 3),
                    'offline_theme_metrics_ms': round(night_ms, 3),
                    'metrics': metrics,
                    'hardware': {
                        'unique_fps': HARDWARE_PENDING,
                        'usb_throughput': HARDWARE_PENDING,
                        'jpeg_decode_time': HARDWARE_PENDING,
                        'night_conversion_time': HARDWARE_PENDING,
                        'preview_p50': HARDWARE_PENDING,
                        'preview_p95': HARDWARE_PENDING,
                        'command_p95': HARDWARE_PENDING,
                        'memory': HARDWARE_PENDING,
                        'errors': HARDWARE_PENDING,
                    },
                })
    return {
        'schema_version': 1,
        'tool': 'finder_preview_bench (offline development benchmark)',
        'generated_utc': datetime.datetime.now(datetime.timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ'),
        'scope': ('Offline host image-quality measurements on a deterministic '
                  'synthetic star field; NOT device/USB performance. Hardware '
                  'matrix columns are HARDWARE_BENCHMARK_PENDING.'),
        'seed': int(seed),
        'source_size': [width, height],
        'configs': {k: {'max_edge': v[0], 'jpeg_quality': v[1]}
                    for k, v in sorted(configs.items())},
        'exposures_ms': exposures,
        'themes': themes,
        'synthetic_scene': {
            'stars': len(meta['stars']),
            'kinds': {k: sum(1 for s in meta['stars'] if s['kind'] == k)
                      for k in sorted(set(s['kind'] for s in meta['stars']))},
        },
        'host_reference': {
            'offline_decode_ms_median': round(statistics.median(host_decode_ms), 3)
            if host_decode_ms else None,
            'offline_theme_metrics_ms_median': round(
                statistics.median(host_night_ms), 3) if host_night_ms else None,
            'note': ('Pillow decode and numpy metric time on the host; not '
                     'the ESP32 JPEG hardware decoder or red conversion'),
        },
        'rows': rows,
    }


def render_markdown(result):
    lines = []
    add = lines.append
    add('# Phase 14 离线预览质量基准（合成星场，开发工具）')
    add('')
    add('- 生成时间（UTC）：%s' % result.get('generated_utc'))
    add('- 范围：%s' % result.get('scope'))
    add('- 合成星场：%dx%d，seed=%s，恒星=%s（%s）' % (
        result['source_size'][0], result['source_size'][1], result['seed'],
        result['synthetic_scene']['stars'], result['synthetic_scene']['kinds']))
    add('- 主机参考耗时（Pillow/numpy，不是 ESP32/USB）：decode 中位=%s ms；主题指标中位=%s ms' % (
        result['host_reference']['offline_decode_ms_median'],
        result['host_reference']['offline_theme_metrics_ms_median']))
    add('')
    add('> **实际测量 vs 模拟/离线 vs 理论 vs 未验证**：本表 JPEG 大小、离线解码后的暗星保留/对比度/块状/星点偏移/2x/4x 指标为**离线实际测量**（合成星场，主机 Pillow）；'
        '`HARDWARE_BENCHMARK_PENDING` 表示未在真实 ESP32/USB/SharpCap 上测量，禁止把离线值当作设备性能。')
    add('')
    add('## 表格 A — 离线图像质量（Day，全部曝光）')
    add('')
    add('| Configuration | Exposure (ms) | JPEG size (B) | Dark star retention | Faint contrast ratio | Bright halo RMS (DN) | Background blockiness | Centroid max offset (px) | Zoom 2x PSNR (dB) | Zoom 4x PSNR (dB) |')
    add('|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|')
    for row in result['rows']:
        if row['theme'] != 'day':
            continue
        m = row['metrics']
        add('| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |' % (
            row['configuration'], row['exposure_ms'], row['jpeg_bytes'],
            m['dark_star_retention'], m['faint_contrast_ratio'],
            m['bright_halo_rms'], m['background_blockiness'],
            m['centroid_offset_max_px'], m['zoom2x_psnr_db'],
            m['zoom4x_psnr_db']))
    add('')
    add('## 表格 B — Night / Deep Night 暗星辨识与主题对比（50 ms 示例）')
    add('')
    add('| Configuration | Exposure (ms) | Theme | JPEG size (B) | Dark star retention | Faint contrast ratio |')
    add('|---|---:|---|---:|---:|---:|')
    for row in result['rows']:
        if row['theme'] == 'day' or row['exposure_ms'] != 50:
            continue
        m = row['metrics']
        add('| %s | %s | %s | %s | %s | %s |' % (
            row['configuration'], row['exposure_ms'], row['theme'],
            row['jpeg_bytes'], m['dark_star_retention'],
            m['faint_contrast_ratio']))
    add('')
    add('## 表格 C — 硬件性能矩阵（待真实 Windows/SharpCap/ESP32 测量）')
    add('')
    add('| Configuration | Exposure | JPEG size | Unique FPS | USB throughput | JPEG decode time | Night conversion time | Preview P50 | Preview P95 | Command P95 | Memory | Image quality | Errors |')
    add('|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    seen = set()
    for row in result['rows']:
        if row['theme'] != 'day':
            continue
        key = (row['configuration'], row['exposure_ms'])
        if key in seen:
            continue
        seen.add(key)
        add('| %s | %s ms | %s B (offline) | %s | %s | %s | %s | %s | %s | %s | %s | 见表格 A（离线+待真机） | %s |' % (
            row['configuration'], row['exposure_ms'], row['jpeg_bytes'],
            HARDWARE_PENDING, HARDWARE_PENDING, HARDWARE_PENDING,
            HARDWARE_PENDING, HARDWARE_PENDING, HARDWARE_PENDING,
            HARDWARE_PENDING, HARDWARE_PENDING, HARDWARE_PENDING))
    add('')
    add('## 使用限制')
    add('')
    add('- 合成星场用于同源、可重复的压缩质量比较；不能替代真实天空/真实相机。')
    add('- 每项真实硬件矩阵需不少于 60 秒或 60 个有效新帧；当前环境无法连接真实 ESP32/Windows，因此标记 `HARDWARE_BENCHMARK_PENDING`。')
    add('- 选择 FINDER/DETAIL 双模式或变更默认 720/72 之前，必须结合真实设备数据与暗星人工目视确认。')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--configs', default='', help='e.g. A,B,C,D,E,F,G')
    parser.add_argument('--exposures', default='50,100,200,500,1000')
    parser.add_argument('--themes', default='day,night,deep-night')
    parser.add_argument('--width', type=int, default=1280)
    parser.add_argument('--height', type=int, default=960)
    parser.add_argument('--seed', type=int, default=1400)
    parser.add_argument('--out', default=None,
                        help='directory for benchmark.json and benchmark.md')
    parser.add_argument('--json-out')
    parser.add_argument('--report-out')
    args = parser.parse_args(argv)
    try:
        configs = parse_configs(args.configs)
        exposures = parse_list(args.exposures, int, 'exposure')
        themes = parse_list(args.themes, str, 'theme')
        if not exposures or any(e <= 0 for e in exposures):
            raise ValueError('exposures must be positive integers')
        for theme in themes:
            if theme not in DEFAULT_THEMES:
                raise ValueError('unknown theme %r' % theme)
        if args.width < 64 or args.height < 64:
            raise ValueError('dimensions must be >= 64')
        result = run_matrix(configs, exposures, themes, args.width,
                            args.height, args.seed)
    except RuntimeError as error:
        print('error: %s' % error, file=sys.stderr)
        return 2
    except ValueError as error:
        print('error: %s' % error, file=sys.stderr)
        return 2
    markdown = render_markdown(result)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        json_path = args.json_out or os.path.join(args.out, 'benchmark.json')
        report_path = args.report_out or os.path.join(args.out, 'benchmark.md')
    else:
        json_path = args.json_out
        report_path = args.report_out
    if json_path:
        directory = os.path.dirname(os.path.abspath(json_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(json_path, 'w', encoding='utf-8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2,
                      sort_keys=True)
            stream.write('\n')
    if report_path:
        directory = os.path.dirname(os.path.abspath(report_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(report_path, 'w', encoding='utf-8') as stream:
            stream.write(markdown)
    if not json_path and not report_path:
        print(markdown)
    else:
        print('rows=%d json=%s report=%s' % (
            len(result['rows']), json_path, report_path))
    return 0


if __name__ == '__main__':
    sys.exit(main())
