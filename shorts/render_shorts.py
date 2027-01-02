"""v3 High-Tempo Dynamic Kinetic 9:16 YouTube Shorts Renderer (0-Won).

Features:
- 3 distinct free Edge TTS voices (host / side_a / side_b), 1.24x crisp tempo, 0.03s jump-cut silence trim
- 128 BPM procedural dark tension beat + Impact / Whoosh / Pop SFX
- Continuous Ken Burns zoom + impact camera micro-shake
- Living floating/breathing cards, staggered bullet reveals, animated VS balance gauge
- Live audio-reactive waveform visualizer + gold-highlighted kinetic word-burst captions
- Framed tilted Keyword Insert B-Roll photo cards (uses --assets-dir or optional free Pexels API)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFont

W, H = 1080, 1920
FPS = 30
SR = 44100

# Free Microsoft Edge TTS Korean voices for 3-speaker auditory pattern interrupts
VOICE_MAP = {
    "host": ("ko-KR-InJoonNeural", "+6%", "+0Hz"),
    "side_a": ("ko-KR-SunHiNeural", "+8%", "+0Hz"),
    "side_b": ("ko-KR-HyunsuMultilingualNeural", "+6%", "-2Hz"),
}
VOICE_FALLBACK_MAP = {
    "side_b": ("ko-KR-InJoonNeural", "+8%", "-8Hz"),
}


def _wrap_two_lines(text: str, max_chars: int = 18) -> tuple[str, str]:
    """Split Korean text into up to 2 lines cleanly on word boundaries."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return "", ""
    words = cleaned.split()
    if len(words) == 1 or len(cleaned) <= max_chars:
        return cleaned, ""
    target = len(cleaned) / 2.0
    best_split = 1
    best_diff = 999.0
    for idx in range(1, len(words)):
        left = " ".join(words[:idx])
        diff = abs(len(left) - target)
        if diff < best_diff:
            best_diff = diff
            best_split = idx
    return " ".join(words[:best_split]), " ".join(words[best_split:])


def _trim_word_safe(text: str, max_len: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    acc: list[str] = []
    for w in cleaned.split():
        if len(" ".join(acc + [w])) <= max_len - 1:
            acc.append(w)
        else:
            break
    return (" ".join(acc).rstrip(",.;:") + "…") if acc else (cleaned[: max(1, max_len - 1)] + "…")


def find_ffmpeg() -> str:
    for cand in [shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"]:
        if cand and Path(cand).exists():
            return cand
    raise FileNotFoundError("ffmpeg not found")


def find_korean_font() -> tuple[str, int]:
    candidates = [
        ("/System/Library/Fonts/AppleSDGothicNeo.ttc", 6),  # Bold on macOS
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),  # KR Bold on Ubuntu
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
        ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
        ("/Library/Fonts/Arial Unicode.ttf", 0),
    ]
    for path, idx in candidates:
        if Path(path).exists():
            try:
                ImageFont.truetype(path, size=48, index=idx)
                return path, idx
            except Exception:
                continue
    raise FileNotFoundError("No Korean font found")


FONT_PATH, FONT_IDX = find_korean_font()
_FONTS: dict[int, ImageFont.FreeTypeFont] = {}


def F(size: int) -> ImageFont.FreeTypeFont:
    s = max(18, min(160, int(size)))
    if s not in _FONTS:
        _FONTS[s] = ImageFont.truetype(FONT_PATH, size=s, index=FONT_IDX)
    return _FONTS[s]


def ease_out_back(t: float) -> float:
    t = max(0.0, min(1.0, t))
    c1, c3 = 1.70158, 2.70158
    return 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


# ---------------- AUDIO & SFX ----------------
async def _edge_tts(text: str, voice: str, rate: str, pitch: str, out_mp3: Path) -> None:
    import edge_tts  # type: ignore

    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    await comm.save(str(out_mp3))


def _write_silence(dur: float, out_wav: Path) -> np.ndarray:
    arr = np.zeros(max(1, int(dur * SR)), dtype=np.float32)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(np.int16(arr * 32767).tobytes())
    return arr


def synthesize_beat_voice(
    text: str,
    speaker: str,
    tmp_dir: Path,
    idx: int,
    ffmpeg_bin: str,
    tts_engine: str = "auto",
    tempo: float = 1.24,
) -> tuple[np.ndarray, float]:
    raw_wav = tmp_dir / f"raw_{idx}.wav"
    clean_wav = tmp_dir / f"clean_{idx}.wav"
    est_dur = max(2.8, round(len(text.strip()) / 7.2, 2))
    used = False

    if tts_engine in ("auto", "edge"):
        voice_candidates = [VOICE_MAP.get(speaker, VOICE_MAP["host"])]
        if speaker in VOICE_FALLBACK_MAP:
            voice_candidates.append(VOICE_FALLBACK_MAP[speaker])
        last_edge_exc: Exception | None = None
        for voice, rate, pitch in voice_candidates:
            try:
                mp3_p = tmp_dir / f"raw_{idx}.mp3"
                asyncio.run(_edge_tts(text, voice, rate, pitch, mp3_p))
                subprocess.run(
                    [ffmpeg_bin, "-y", "-i", str(mp3_p), "-ar", str(SR), "-ac", "1", str(raw_wav)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if raw_wav.exists() and raw_wav.stat().st_size > 2000:
                    used = True
                    break
            except Exception as exc:
                last_edge_exc = exc
                continue
        if not used and tts_engine == "edge" and last_edge_exc is not None:
            raise last_edge_exc

    if not used and tts_engine in ("auto", "macos") and platform.system() == "Darwin" and shutil.which("say"):
        aiff_p = tmp_dir / f"raw_{idx}.aiff"
        res = subprocess.run(
            ["say", "-v", "Yuna", "-r", "220", "-o", str(aiff_p), text],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if res.returncode == 0 and aiff_p.exists() and aiff_p.stat().st_size > 1000:
            subprocess.run(
                [ffmpeg_bin, "-y", "-i", str(aiff_p), "-ar", str(SR), "-ac", "1", str(raw_wav)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            used = True

    if used and raw_wav.exists():
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-i", str(raw_wav),
                "-af",
                (
                    f"silenceremove=start_periods=1:start_duration=0.04:start_threshold=-38dB,"
                    f"areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-38dB,areverse,"
                    f"atempo={tempo},highpass=f=90,dynaudnorm=f=120:g=15"
                ),
                "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(clean_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with wave.open(str(clean_wav), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if len(arr) / float(SR) >= 0.8:
            return arr, len(arr) / float(SR)

    arr = _write_silence(est_dur, clean_wav)
    return arr, len(arr) / float(SR)


def sfx_impact(dur: float = 0.45) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, dur, n, endpoint=False)
    freq = 38.0 + 95.0 * np.exp(-t * 16.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / SR
    env = np.exp(-t * 7.5) * np.minimum(1.0, t / 0.006)
    click = np.random.default_rng(42).normal(0, 1, n) * np.exp(-t * 65.0) * 0.38
    return (np.sin(phase) * env * 0.72 + click).astype(np.float32)


def sfx_whoosh(dur: float = 0.19) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, dur, n, endpoint=False)
    noise = np.random.default_rng(7).normal(0, 1, n)
    filtered = np.convolve(noise, np.ones(14) / 14.0, mode="same")
    env = np.sin(np.pi * (t / dur)) ** 1.5
    return (filtered * env * 0.46).astype(np.float32)


def sfx_pop(dur: float = 0.09) -> np.ndarray:
    n = int(dur * SR)
    t = np.linspace(0, dur, n, endpoint=False)
    freq = 480.0 + 520.0 * np.exp(-t * 42.0)
    phase = 2.0 * np.pi * np.cumsum(freq) / SR
    env = np.exp(-t * 32.0) * np.minimum(1.0, t / 0.003)
    return (np.sin(phase) * env * 0.42).astype(np.float32)


def build_music_bed(total_sec: float) -> np.ndarray:
    n = int(total_sec * SR)
    t = np.linspace(0, total_sec, n, endpoint=False)
    beat_sec = 60.0 / 128.0
    bt = (t % beat_sec) / beat_sec
    kick_freq = 50.0 + 78.0 * np.exp(-bt * 26.0)
    kick_env = np.exp(-bt * 14.0) * np.minimum(1.0, bt / 0.008)
    kick = np.sin(2.0 * np.pi * kick_freq * bt * beat_sec) * kick_env * 0.48
    sub_bt = (t % (beat_sec / 2.0)) / (beat_sec / 2.0)
    hat = np.random.default_rng(99).normal(0, 1, n) * np.exp(-sub_bt * 42.0) * 0.09
    bar = (t // (beat_sec * 4)) % 2
    root = np.where(bar < 1, 55.0, 49.0)
    pad = (0.55 * np.sin(2 * np.pi * root * t) + 0.25 * np.sin(2 * np.pi * (root * 1.5) * t)) * 0.30
    bed = (kick + hat + pad).astype(np.float32)
    fade = min(int(0.35 * SR), n // 6)
    bed[:fade] *= np.linspace(0, 1, fade)
    bed[-fade:] *= np.linspace(1, 0, fade)
    return bed * 0.13


def overlay_audio(buf: np.ndarray, clip: np.ndarray, start_sec: float, gain: float = 1.0) -> None:
    s = int(start_sec * SR)
    e = min(len(buf), s + len(clip))
    if s < len(buf) and e > s:
        buf[s:e] += clip[: e - s] * gain


# ---------------- VISUAL ASSETS & FALLBACKS ----------------
def make_procedural_dark_bg(seed: int = 1) -> Image.Image:
    """Crisp dark obsidian architectural gradient when no photo asset is supplied."""
    tw, th = int(W * 1.18), int(H * 1.18)
    yy, xx = np.mgrid[0:th, 0:tw].astype(np.float32)
    cx = tw * (0.35 + 0.3 * ((seed * 37) % 10) / 10.0)
    cy = th * 0.38
    dist = np.sqrt(((xx - cx) / tw) ** 2 + ((yy - cy) / th) ** 2)
    glow = np.clip(1.0 - dist * 1.35, 0.0, 1.0) ** 2
    base = 16.0 + glow * 42.0
    # Subtle diagonal architectural beam
    diag = np.abs((xx / tw) * 0.85 - (yy / th) * 0.55 + (seed % 3 - 1) * 0.12)
    beam = np.clip(1.0 - diag * 9.0, 0.0, 1.0) * 28.0
    val = np.clip(base + beam, 10, 90).astype(np.uint8)
    rgb = np.stack([val, val, np.clip(val + 3, 10, 95).astype(np.uint8)], axis=-1)
    return Image.fromarray(rgb, mode="RGB")


def fetch_pexels_photo(query: str, dst_path: Path, orientation: str = "portrait") -> Path | None:
    api_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        url = f"https://api.pexels.com/v1/search?query={urllib.parse.quote(query)}&per_page=1&orientation={orientation}"
        req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "IssueBalanceShorts/3.0"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        photos = data.get("photos") or []
        if not photos:
            return None
        img_url = photos[0]["src"].get("large2x") or photos[0]["src"].get("large")
        req2 = urllib.request.Request(img_url, headers={"User-Agent": "IssueBalanceShorts/3.0"})
        with urllib.request.urlopen(req2, timeout=20) as r2:
            dst_path.write_bytes(r2.read())
        return dst_path
    except Exception:
        return None


def load_bg(path: Path | None, seed: int, brightness: float = 0.50) -> Image.Image:
    if path and path.exists():
        im = Image.open(path).convert("RGB")
        tw, th = int(W * 1.18), int(H * 1.18)
        scale = max(tw / im.width, th / im.height)
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.Resampling.LANCZOS)
        cx, cy = im.width // 2, im.height // 2
        im = im.crop((cx - tw // 2, cy - th // 2, cx + tw // 2, cy + th // 2))
        im = ImageEnhance.Brightness(im).enhance(brightness)
        return ImageEnhance.Contrast(im).enhance(1.14)
    return make_procedural_dark_bg(seed)


def ken_burns_crop(bg_oversized: Image.Image, prog: float, zoom_in: bool = True, shake_x: int = 0, shake_y: int = 0) -> Image.Image:
    p = max(0.0, min(1.0, prog))
    z = (1.0 + 0.14 * p) if zoom_in else (1.14 - 0.14 * p)
    cw = min(bg_oversized.width - 20, max(W, int(W / z * 1.15)))
    ch = min(bg_oversized.height - 20, max(H, int(H / z * 1.15)))
    x0 = max(0, min(bg_oversized.width - cw, (bg_oversized.width - cw) // 2 + shake_x))
    y0 = max(0, min(bg_oversized.height - ch, int((bg_oversized.height - ch) * (0.42 + 0.14 * p)) + shake_y))
    return bg_oversized.crop((x0, y0, x0 + cw, y0 + ch)).resize((W, H), Image.Resampling.BILINEAR)


def make_vignette() -> Image.Image:
    y = np.linspace(0, 1, H)[:, None]
    alpha = np.clip((0.26 - y) / 0.26, 0, 1) * 165 + np.clip((y - 0.54) / 0.46, 0, 1) * 205 + 42
    rgba = np.zeros((H, W, 4), dtype=np.uint8)
    rgba[:, :, 3] = np.clip(alpha, 0, 230).astype(np.uint8)
    return Image.fromarray(rgba, mode="RGBA")


VIGNETTE = make_vignette()


def prepare_insert_card(src_path: Path | None, tag_text: str, w: int = 550, h: int = 340, seed: int = 1) -> Image.Image:
    if src_path and src_path.exists():
        im = Image.open(src_path).convert("RGB")
        scale = max(w / im.width, h / im.height)
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.Resampling.LANCZOS)
        cx, cy = im.width // 2, im.height // 2
        im = im.crop((cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2)).convert("RGBA")
    else:
        im = make_procedural_dark_bg(seed + 5).resize((w, h)).convert("RGBA")
        d = ImageDraw.Draw(im)
        lbl = tag_text.replace("KEYWORD · ", "")
        d.text((w / 2 - d.textlength(lbl, font=F(44)) / 2, h / 2 - 36), lbl, font=F(44), fill=(244, 244, 245, 255))

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=28, fill=255)
    card = Image.new("RGBA", (w + 16, h + 16), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle((4, 4, w + 12, h + 12), radius=32, fill=(250, 204, 21, 255))
    card.paste(im, (8, 8), mask)
    tw = int(cd.textlength(tag_text, font=F(28))) + 34
    cd.rounded_rectangle((24, h - 56, 24 + tw, h - 10), radius=12, fill=(18, 18, 20, 232), outline=(250, 204, 21, 255), width=2)
    cd.text((41, h - 48), tag_text, font=F(28), fill=(250, 204, 21, 255))
    return card


def paste_animated_insert(canvas: Image.Image, card_img: Image.Image, center_xy: tuple[int, int], appear_age: float, total_show: float, tilt_deg: float = -2.4) -> None:
    if appear_age < 0 or appear_age > total_show:
        return
    in_p = ease_out_back(min(1.0, appear_age / 0.22))
    out_p = 1.0 if (total_show - appear_age) > 0.16 else ease_out_cubic(max(0.0, (total_show - appear_age) / 0.16))
    sc = max(0.05, in_p * out_p * (1.0 + 0.025 * (appear_age / max(0.1, total_show))))
    nw, nh = max(8, int(card_img.width * sc)), max(8, int(card_img.height * sc))
    rot = card_img.resize((nw, nh), Image.Resampling.BILINEAR).rotate(tilt_deg + 1.1 * math.sin(appear_age * 4.5), resample=Image.Resampling.BICUBIC, expand=True)
    px = center_xy[0] - rot.width // 2
    py = center_xy[1] - rot.height // 2 + int(8 * math.sin(appear_age * 5.0))
    canvas.alpha_composite(rot, (px, py))


def draw_stroked_text(draw: ImageDraw.ImageDraw, pos: tuple[float, float], text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int] = (255, 255, 255), stroke_w: int = 9, center_x: bool = True) -> None:
    x, y = pos
    if center_x:
        x -= draw.textlength(text, font=font) / 2.0
    draw.text((x + 4, y + 6), text, font=font, fill=(0, 0, 0), stroke_width=stroke_w, stroke_fill=(0, 0, 0))
    draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke_w, stroke_fill=(0, 0, 0))


def draw_waveform(draw: ImageDraw.ImageDraw, energy: float, t_sec: float, y_center: int = 1525) -> None:
    bars, gap = 21, 18
    x0 = (W - (bars - 1) * gap) // 2
    for i in range(bars):
        dist = 1.0 - abs(i - bars // 2) / float(bars // 2 + 1)
        wave_mod = 0.55 + 0.45 * math.sin(t_sec * 18.0 + i * 0.75)
        h = int(8 + (48 * min(1.0, energy * 3.8) * dist * wave_mod))
        bx = x0 + i * gap
        col = (250, 204, 21) if abs(i - bars // 2) <= 4 else (212, 212, 216)
        draw.rounded_rectangle((bx - 3, y_center - h // 2, bx + 3, y_center + h // 2), radius=3, fill=col)


def draw_caption_burst(draw: ImageDraw.ImageDraw, chunks: list[list[str]], local_prog: float, beat_dur: float, energy: float) -> None:
    if not chunks:
        return
    n = len(chunks)
    idx = min(n - 1, int(local_prog * n))
    chunk_age = (local_prog - idx / float(n)) * beat_dur
    pop = ease_out_back(min(1.0, chunk_age / 0.13))
    react = 1.0 + 0.05 * min(1.0, energy * 3.2)
    line_text = chunks[idx][0]
    highlight = chunks[idx][1] if len(chunks[idx]) > 1 else ""
    font = F(int(66 * (0.82 + 0.18 * pop) * react))
    y = 1365 - int(14 * (1.0 - min(1.0, pop)))

    if highlight and highlight in line_text:
        parts = line_text.split(highlight, 1)
        cx = W / 2.0 - draw.textlength(line_text, font=font) / 2.0
        for seg, col in [(parts[0], (255, 255, 255)), (highlight, (250, 204, 21)), (parts[1], (255, 255, 255))]:
            if seg:
                draw_stroked_text(draw, (cx, y), seg, font, fill=col, stroke_w=10, center_x=False)
                cx += draw.textlength(seg, font=font)
    else:
        draw_stroked_text(draw, (W / 2.0, y), line_text, font, fill=(255, 255, 255), stroke_w=10, center_x=True)


def draw_balance_gauge(draw: ImageDraw.ImageDraw, tilt: float, left_lbl: str, right_lbl: str, y: int = 285) -> None:
    bar_w = 780
    x0, x1, cx = (W - bar_w) // 2, (W + bar_w) // 2, W // 2
    draw.rounded_rectangle((x0, y, x1, y + 22), radius=11, fill=(39, 39, 42), outline=(82, 82, 91), width=2)
    draw.line((cx, y - 10, cx, y + 32), fill=(255, 255, 255), width=4)
    span = int(abs(tilt) * (bar_w // 2 - 8))
    if tilt < -0.02:
        draw.rounded_rectangle((cx - span, y + 2, cx, y + 20), radius=9, fill=(250, 204, 21))
    elif tilt > 0.02:
        draw.rounded_rectangle((cx, y + 2, cx + span, y + 20), radius=9, fill=(244, 244, 245))
    col_l = (250, 204, 21) if tilt < -0.1 else (161, 161, 170)
    col_r = (255, 255, 255) if tilt > 0.1 else (161, 161, 170)
    draw.text((x0, y - 46), left_lbl, font=F(30), fill=col_l)
    draw.text((x1 - draw.textlength(right_lbl, font=F(30)), y - 46), right_lbl, font=F(30), fill=col_r)


def render_v3_mp4(
    script_path: Path,
    output_mp4: Path,
    tts_engine: str = "auto",
    assets_dir: Path | None = None,
    tempo: float = 1.24,
) -> dict[str, Any]:
    ffmpeg_bin = find_ffmpeg()
    script = json.loads(script_path.read_text(encoding="utf-8"))
    beats: list[dict[str, Any]] = script["beats"]
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        voice_arrays, durations, starts = [], [], []
        cursor = 0.0
        gap_sec = 0.03

        for idx, b in enumerate(beats):
            arr, dur = synthesize_beat_voice(
                b["narration"], b.get("speaker", "host"), tmp, idx, ffmpeg_bin, tts_engine=tts_engine, tempo=tempo
            )
            starts.append(cursor)
            voice_arrays.append(arr)
            blen = dur + (gap_sec if idx < len(beats) - 1 else 0.28)
            durations.append(blen)
            cursor += blen

        total_sec = cursor
        master = build_music_bed(total_sec)
        voice_only = np.zeros_like(master)
        imp, whoosh, pop = sfx_impact(), sfx_whoosh(), sfx_pop()

        for idx, (arr, st, dur) in enumerate(zip(voice_arrays, starts, durations)):
            overlay_audio(master, arr, st, gain=0.96)
            overlay_audio(voice_only, arr, st, gain=1.0)
            if idx == 0:
                overlay_audio(master, imp, 0.0, gain=0.68)
                overlay_audio(master, pop, st + 1.4, gain=0.45)
            else:
                overlay_audio(master, whoosh, max(0.0, st - 0.07), gain=0.58)
            if idx == 1:
                overlay_audio(master, imp, st + 0.12, gain=0.48)
            if idx in (2, 3):
                overlay_audio(master, pop, st + 2.2, gain=0.45)
            if idx == 4:
                for off in (0.9, 1.8):
                    if off < dur:
                        overlay_audio(master, pop, st + off, gain=0.45)

        master = np.tanh(master * 1.06) * 0.96
        master_wav = tmp / "master.wav"
        with wave.open(str(master_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SR)
            wf.writeframes(np.int16(np.clip(master, -1, 1) * 32767).tobytes())

        total_frames = sum(max(1, int(round(d * FPS))) for d in durations)
        spf = SR // FPS
        energies = [
            float(np.sqrt(np.mean(voice_only[i * spf : (i + 1) * spf] ** 2))) if (i + 1) * spf <= len(voice_only) else 0.0
            for i in range(total_frames)
        ]

        # Resolve backgrounds & keyword insert images (local assets -> optional free Pexels -> dark procedural)
        def _resolve_img(name: str, query: str, orient: str) -> Path | None:
            if assets_dir:
                for ext in (".jpg", ".png", ".jpeg", ".webp"):
                    cand = assets_dir / f"{name}{ext}"
                    if cand.exists():
                        return cand
            return fetch_pexels_photo(query, tmp / f"{name}.jpg", orientation=orient)

        bgs = {
            "hook": load_bg(_resolve_img("bg_hook", "dark moody smartphone city night", "portrait"), 1, 0.52),
            "fact": load_bg(_resolve_img("bg_fact", "dark minimalist finance architecture", "portrait"), 2, 0.48),
            "versus": load_bg(_resolve_img("bg_versus", "dark geometric shadow monochrome", "portrait"), 3, 0.56),
        }
        inserts = {}
        for idx, b in enumerate(beats):
            if b.get("insert_tag"):
                p = _resolve_img(f"insert_{b['id']}", b.get("insert_query", "minimalist business"), "landscape")
                inserts[b["id"]] = prepare_insert_card(p, b["insert_tag"], seed=idx + 1)

        cmd = [
            ffmpeg_bin, "-y",
            "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
            "-i", str(master_wav),
            "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
            str(output_mp4),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert proc.stdin is not None

        left_g = script.get("left_gauge_label", "1번 · 찬성")
        right_g = script.get("right_gauge_label", "2번 · 반대")
        cat_lbl = f"VS 딜레마 · {script.get('category', '이슈')}"
        g_frame = 0

        for beat, dur in zip(beats, durations):
            n_frames = max(1, int(round(dur * FPS)))
            bg_src = bgs.get(beat.get("bg_key", "hook"), bgs["hook"])
            bid = beat["id"]

            for f in range(n_frames):
                l_prog = f / float(max(1, n_frames - 1))
                g_prog = g_frame / float(max(1, total_frames - 1))
                age, g_sec = f / float(FPS), g_frame / float(FPS)
                energy = energies[min(g_frame, len(energies) - 1)]

                sh_amp = max(0.0, 1.0 - age / 0.16) * 9.0
                frame = ken_burns_crop(
                    bg_src, l_prog, zoom_in=beat.get("zoom_in", True),
                    shake_x=int(sh_amp * math.sin(age * 95.0)),
                    shake_y=int(sh_amp * math.cos(age * 80.0)),
                ).convert("RGBA")
                frame.alpha_composite(VIGNETTE)
                draw = ImageDraw.Draw(frame)

                # Progress bar & top brand bar
                draw.rounded_rectangle((64, 96, W - 64, 106), radius=5, fill=(63, 63, 70))
                draw.rounded_rectangle((64, 96, 64 + max(12, int((W - 128) * g_prog)), 106), radius=5, fill=(250, 204, 21))
                cw = int(draw.textlength(cat_lbl, font=F(28))) + 48
                draw.rounded_rectangle((64, 132, 64 + cw, 184), radius=12, fill=(24, 24, 27, 220), outline=(82, 82, 91), width=2)
                draw.text((88, 142), cat_lbl, font=F(28), fill=(250, 204, 21))
                draw.text((W - 64 - draw.textlength("@issue.balance", font=F(26)), 144), "@issue.balance", font=F(26), fill=(212, 212, 216))

                float_y = int(7.0 * math.sin(g_sec * 3.8))
                float_x = int(4.0 * math.cos(g_sec * 2.6))

                if bid == "hook":
                    p1 = ease_out_back(min(1.0, age / 0.22))
                    tag = beat.get("badge", "HOT · 이슈")
                    bw = int(max(360, draw.textlength(tag, font=F(30)) + 70) * (0.85 + 0.15 * p1))
                    draw.rounded_rectangle((W // 2 - bw // 2, 290 + float_y, W // 2 + bw // 2, 356 + float_y), radius=16, fill=(250, 204, 21))
                    draw.text((W // 2 - draw.textlength(tag, font=F(30)) / 2, 304 + float_y), tag, font=F(30), fill=(18, 18, 20))
                    draw_stroked_text(draw, (W / 2 + float_x, 395 + float_y), beat.get("headline_top", ""), F(int(88 * (0.76 + 0.24 * p1))), (255, 255, 255), 12)
                    p2 = ease_out_back(min(1.0, max(0.0, age - 0.18) / 0.22))
                    draw_stroked_text(draw, (W / 2 - float_x, 510 + float_y), beat.get("headline_bottom", ""), F(int(88 * (0.76 + 0.24 * p2))), (250, 204, 21), 12)
                    if age >= 1.3 and "hook" in inserts:
                        paste_animated_insert(frame, inserts["hook"], (W // 2, 920), age - 1.3, dur - 1.1, tilt_deg=-2.5)
                    elif age > 0.45:
                        p3 = ease_out_back(min(1.0, (age - 0.45) / 0.22))
                        y3 = int(705 + (1.0 - p3) * 40 + float_y)
                        sub = beat.get("sub_pill", "찬성  VS  반대")
                        draw.rounded_rectangle((140, y3, W - 140, y3 + 96), radius=22, fill=(18, 18, 20, 225), outline=(250, 204, 21), width=3)
                        draw.text((W / 2 - draw.textlength(sub, font=F(42)) / 2, y3 + 22), sub, font=F(42), fill=(255, 255, 255))

                elif bid == "fact":
                    pulse_num = 1.0 + 0.035 * min(1.0, energy * 3.0)
                    draw_stroked_text(draw, (W / 2, 405 + float_y), beat.get("stat_label", "핵심 팩트"), F(46), (212, 212, 216), 8)
                    draw_stroked_text(draw, (W / 2, 490 + float_y), beat.get("stat_value", ""), F(int(114 * pulse_num)), (250, 204, 21), 14)
                    if age > 0.75:
                        p_box = ease_out_back(min(1.0, (age - 0.75) / 0.20))
                        bx = int(95 + (1.0 - p_box) * 60)
                        by = 710 + float_y
                        fq = beat.get("fact_quote", "")
                        draw.rounded_rectangle((bx, by, W - bx, by + 152), radius=26, fill=(24, 24, 27, 232), outline=(255, 255, 255), width=3)
                        draw.text((W / 2 - draw.textlength(fq, font=F(40)) / 2, by + 50), fq, font=F(40), fill=(255, 255, 255))

                elif bid in ("side_a", "side_b"):
                    is_a = bid == "side_a"
                    t_g = ease_out_back(min(1.0, age / 0.36))
                    tilt = (-0.88 * t_g) if is_a else (-0.88 + 1.76 * t_g)
                    draw_balance_gauge(draw, tilt, left_g, right_g, y=285)

                    p_card = ease_out_back(min(1.0, age / 0.22))
                    cx_off = int((1.0 - p_card) * (-140 if is_a else 140))
                    cy = 375 + float_y
                    bg_c = (18, 18, 20, 236) if is_a else (244, 244, 245, 244)
                    ol_c = (250, 204, 21) if is_a else (255, 255, 255)
                    fg_c = (255, 255, 255) if is_a else (18, 18, 20)
                    pill_bg = (250, 204, 21) if is_a else (18, 18, 20)
                    pill_fg = (18, 18, 20) if is_a else (255, 255, 255)

                    draw.rounded_rectangle((78 + cx_off, cy, W - 78 + cx_off, cy + 435), radius=30, fill=bg_c, outline=ol_c, width=5)
                    lbl = beat.get("label", left_g if is_a else right_g)
                    lw = int(draw.textlength(lbl, font=F(32))) + 56
                    draw.rounded_rectangle((120 + cx_off, cy + 36, 120 + cx_off + lw, cy + 94), radius=14, fill=pill_bg)
                    draw.text((148 + cx_off, cy + 46), lbl, font=F(32), fill=pill_fg)

                    q = beat.get("quote", "")
                    q_line1, q_line2 = _wrap_two_lines(q, max_chars=17)
                    draw.text((W / 2 - draw.textlength(q_line1, font=F(50)) / 2 + cx_off, cy + 128), q_line1, font=F(50), fill=fg_c)
                    if q_line2:
                        draw.text((W / 2 - draw.textlength(q_line2, font=F(50)) / 2 + cx_off, cy + 196), q_line2, font=F(50), fill=(250, 204, 21) if is_a else fg_c)

                    for bi, btxt in enumerate((beat.get("bullets") or [])[:2]):
                        trigger_t = 1.0 + bi * 1.0
                        if age > trigger_t:
                            bp = ease_out_cubic(min(1.0, (age - trigger_t) / 0.20))
                            bshift = int((1 - bp) * (45 if is_a else -45))
                            draw.text((130 + cx_off + bshift, cy + 298 + bi * 58), f"•  {_trim_word_safe(btxt, 24)}", font=F(34), fill=(228, 228, 231) if is_a else (39, 39, 42))

                    if age >= 2.15 and bid in inserts:
                        paste_animated_insert(frame, inserts[bid], (W // 2, 1055), age - 2.15, dur - 2.0, tilt_deg=2.2 if is_a else -2.2)

                elif bid == "cta":
                    draw_stroked_text(draw, (W / 2, 315 + float_y), beat.get("heading_top", "여러분은 어떻게"), F(74), (255, 255, 255), 10)
                    draw_stroked_text(draw, (W / 2, 408 + float_y), beat.get("heading_bottom", "생각하시나요?"), F(78), (250, 204, 21), 10)
                    for o_idx, pair in enumerate((beat.get("options") or [])[:3]):
                        appear_t = 0.75 + o_idx * 0.85
                        if age >= appear_t - 0.12:
                            op = ease_out_back(min(1.0, max(0.0, age - (appear_t - 0.12)) / 0.20))
                            sx = int((1.0 - op) * (-90 if o_idx % 2 == 0 else 90))
                            oy = 560 + o_idx * 172 + int(4 * math.sin(g_sec * 4.0 + o_idx))
                            draw.rounded_rectangle((88 + sx, oy, W - 88 + sx, oy + 132), radius=24, fill=(24, 24, 27, 238), outline=(250, 204, 21) if o_idx == 0 else (244, 244, 245), width=4)
                            draw.rounded_rectangle((116 + sx, oy + 26, 236 + sx, oy + 106), radius=16, fill=(250, 204, 21))
                            draw.text((146 + sx, oy + 42), pair[0], font=F(38), fill=(18, 18, 20))
                            draw.text((266 + sx, oy + 42), _trim_word_safe(pair[1], 18), font=F(42), fill=(255, 255, 255))

                draw_caption_burst(draw, beat.get("chunks") or [], l_prog, dur, energy)
                draw_waveform(draw, energy, g_sec, y_center=1525)
                proc.stdin.write(frame.convert("RGB").tobytes())
                g_frame += 1

        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        if proc.wait() != 0:
            raise RuntimeError(f"FFmpeg failed:\n{err[-1200:]}")

    return {
        "output_mp4": str(output_mp4),
        "duration_sec": round(total_sec, 2),
        "beat_durations": [round(d, 2) for d in durations],
        "size_mb": round(output_mp4.stat().st_size / (1024 * 1024), 2),
        "resolution": f"{W}x{H}",
        "fps": FPS,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Render v3 high-tempo YouTube Shorts MP4")
    parser.add_argument("script_json", type=Path)
    parser.add_argument("-o", "--output", type=Path, default=None)
    parser.add_argument("--tts", choices=["auto", "edge", "macos", "silent"], default="auto")
    parser.add_argument("--assets-dir", type=Path, default=None)
    parser.add_argument("--tempo", type=float, default=1.24)
    args = parser.parse_args()

    script = json.loads(args.script_json.read_text(encoding="utf-8"))
    out_mp4 = args.output or (args.script_json.parent / f"{script['draft_id']}_v3_shorts.mp4")
    info = render_v3_mp4(args.script_json, out_mp4, tts_engine=args.tts, assets_dir=args.assets_dir, tempo=args.tempo)
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
