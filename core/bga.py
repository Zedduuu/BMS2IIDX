"""BMS 的 BGA → IIDX 能播的 mp4（支持视频底、图片翻转底、以及叠加层合成）

实测结论（2026-10-23 全库普查 3272 个谱面）：
  · 04 基础层：**2192 个谱面是视频**（.mpg/.wmv/.mp4…）、1065 个是图片、43 个没有 04
  · 06/07 是叠加层（透明叠加）：509 个用 06、525 个用 07、13 个三层全有
  · **382 个谱面是「视频底 + 叠加层」**
  · 06 通道里还混着"坏判定层"（只在 POOR 时出现）→ **绝不能烧进影片**，
    判据看**图像名字**（过半事件是带 miss 的图），不看通道号也不看事件数（§8-L8 已修）
  · 透明约定 = **黑色即透明**（叠加图常带大片纯黑边框）；PNG 自带 alpha 时优先用 alpha

三种渲染模式：
  A. 视频底、无叠加 → 直接转码（保留原分辨率，不裁不缩放 = 最"原汁原味"）
  B. 视频底、有叠加 → 视频按比例放进 1024×768（补边不裁），叠加层缩放后合成
  C. 图片底 → 逐帧翻转渲染（素材按铺满缩放），叠加层合成

基础层同时有视频和图片（mixed）时按时长多数派选主路径：视频占得多就按 A/B 播视频、
图片事件被覆盖；图片占得多就按 C，视频事件用**首帧静帧**顶替（以前一律按图片渲染、
视频段全黑，§8-L9）。两条路径都在进度里写明丢了多少。
"""
from __future__ import annotations

from . import assets, cli_log

import hashlib
import pathlib
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image

SIZE = (1024, 768)
FPS = 30
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
VIDEO_EXT = (".mpg", ".mpeg", ".wmv", ".avi", ".mp4", ".mkv", ".webm", ".mov")

# 混合基础层的视频首帧缓存：同一首歌重复转不必再抽
POSTER_DIR = pathlib.Path(__file__).resolve().parent.parent / "work" / "bga_poster"


# ----------------------------------------------------------------- 素材工具
def is_video(name: str | None) -> bool:
    return bool(name) and name.lower().endswith(VIDEO_EXT)


_FORCE_CPU = False          # NVENC 在部分驱动/显卡上会失败，失败一次就全程用 CPU


def _enc_args(fmt: str) -> list[str]:
    return assets.video_args(fmt, force_cpu=_FORCE_CPU)


def _passthrough_cmd(video: pathlib.Path, out_path: pathlib.Path, fmt: str) -> list[str]:
    return ([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video)]
            + _enc_args(fmt) + ["-r", str(FPS), "-an", str(out_path)])


def _encode_passthrough(video: pathlib.Path, out_path: pathlib.Path, fmt: str,
                        progress=None, *, check: bool = True) -> None:
    """不带叠加层的直接转码。GPU 编码失败一次就把本进程切到 CPU 再试。

    命令拼装与「要不要回退」的判断原先在模式 A、合成失败兜底两处各抄一份，
    改一处容易漏另一处；统一在这里（check=False 时连 CPU 失败也不抛）。
    """
    global _FORCE_CPU
    try:
        cli_log.run(_passthrough_cmd(video, out_path, fmt), check=check)
        return
    except Exception:                                      # noqa: BLE001
        if _FORCE_CPU or _enc_args(fmt) == assets.video_args(fmt, force_cpu=True):
            if check:
                raise
            return
        _FORCE_CPU = True
        if progress:
            progress("  GPU 编码失败，改用 CPU（libx264）重试")
        cli_log.run(_passthrough_cmd(video, out_path, fmt), check=check)


def _canvas_for(wh: tuple[int, int]) -> tuple[int, int]:
    """画布 = 素材原始分辨率（不放大、不缩小、不裁切）。

    原汁原味：素材是 256×256 就输出 256×256。游戏自己会把它放进 BGA 框，
    那是游戏的缩放，不是我们改写素材。
    """
    w, h = wh
    if not w or not h:
        return SIZE
    return (w - (w % 2), h - (h % 2))       # 只保证偶数，编码器友好


def _resize(img: Image.Image, size) -> Image.Image:
    """直接缩放到画布（比例已对齐，等于不裁不补边）"""
    return img.resize(size, Image.LANCZOS)


class LayerImage:
    """已缩放好的图层：rgb(uint8) + alpha(float32 0..1)"""

    def __init__(self, path: pathlib.Path, size, overlay: bool):
        im = Image.open(path)
        has_alpha = im.mode in ("RGBA", "LA") or "transparency" in im.info
        im = _resize(im.convert("RGBA"), size)
        self.rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        if has_alpha:
            self.alpha = np.asarray(im.getchannel("A"), dtype=np.float32) / 255.0
        elif overlay:
            # BMS 规范：**纯黑 #000000 = 透明**（angolmois / BMS制作wiki / bmson 规范互证）
            # 严格键控，不做任何羽化/容差：非纯黑一律不透明。
            mx = self.rgb.max(axis=2)
            self.alpha = (mx != 0).astype(np.float32)
        else:
            self.alpha = np.ones(self.rgb.shape[:2], dtype=np.float32)


def _over(base: np.ndarray, li: LayerImage | None) -> np.ndarray:
    if li is None:
        return base
    a = li.alpha[:, :, None]
    return np.clip(base.astype(np.float32) * (1.0 - a)
                   + li.rgb.astype(np.float32) * a, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------- 规划
def plan(tick_chart, chart) -> dict:
    """判断渲染模式、分出叠加层与坏判定层"""
    per: dict[int, list] = {0: [], 1: [], 2: [], 3: []}
    for t, v, l in tick_chart.bga:
        per.setdefault(l, []).append((t, v))
    for k in per:
        per[k].sort()

    total = max(1, tick_chart.total_ms)
    poor = []
    overlays = []

    def _layer_stats(l: int) -> tuple[int, int]:
        """这一层里 (#BMP 真定义了的) 事件数、以及其中图名带 miss 的事件数"""
        valid = miss = 0
        for _t, v in per.get(l) or []:
            name = chart.bmp.get(v) or ""
            if not name:                 # 引用了没定义的 #BMP 号：渲染时也是空，直接不算
                continue
            valid += 1
            if "miss" in name.lower():
                miss += 1
        return valid, miss

    if per.get(0):
        base_layer = 0
        for l in (1, 2, 3):
            if not per.get(l):
                continue
            valid, miss = _layer_stats(l)
            if not valid:
                continue                 # 整层都指着没定义的 #BMP：跳过
            # 坏判定层靠**图像名字**认（BMS 作者的惯例：miss_000.bmp 这类），不靠通
            # 道号、也不靠事件数——通道 06 在野外大量被当普通动画层用（7673 个事件的
            # Jack-the-Ripper 就是一整段 miss 动画，而只出现一次的 logo 是真叠加层）。
            # 以前按「事件 <2 个或跨度 < 全曲一半」猜坏判定层，会把中段才出现的稀疏
            # 叠加层（07/0A 的 logo、歌词）误丢（§8-L8）。
            if miss * 2 >= valid:
                poor.append(l)           # 过半是 miss 图 → 坏判定层，不烧进影片
            else:
                overlays.append(l)
    else:
        base_layer = 1 if per.get(1) else (2 if per.get(2) else
                                           (3 if per.get(3) else None))
        if base_layer is None:
            raise RuntimeError("这个谱面没有任何 BGA 事件")
        overlays = [l for l in (1, 2, 3) if l != base_layer and per.get(l)]

    base_ev = per[base_layer]
    base_names = [(t, chart.bmp.get(v), v) for t, v in base_ev]
    videos = {n for _t, n, _v in base_names if is_video(n)}
    images = {n for _t, n, _v in base_names if n and not is_video(n)}

    # 每种事件持续到下一个事件（末尾补到曲末）：混合层靠它判断谁该当主路径
    video_ms = image_ms = 0.0
    for i, (t, n, _v) in enumerate(base_names):
        nxt = base_names[i + 1][0] if i + 1 < len(base_names) else total
        dur = max(0.0, float(nxt) - float(t))
        if not n:
            continue
        if is_video(n):
            video_ms += dur
        else:
            image_ms += dur

    if videos and images:
        mode = "mixed"
    elif videos:
        mode = "video"
    elif images:
        mode = "image"
    else:
        # 基础层有事件、但 #BMP 号全都没定义：真机上也什么都看不到，
        # 跟「没有任何 BGA」一样处理，别假装能渲染出画面。
        mode = "none"

    return {"mode": mode, "per": per, "base_layer": base_layer,
            "overlays": overlays, "poor": poor,
            "videos": sorted(videos), "images": sorted(images),
            "video_ms": round(video_ms, 1), "image_ms": round(image_ms, 1),
            "total_ms": total}


# ----------------------------------------------------------------- A/B：视频底
def _ffprobe_path() -> str:
    """ffmpeg 同目录的 ffprobe；找不到再退回 PATH（两边扩展名都试）"""
    exe = pathlib.Path(FFMPEG)
    for name in ("ffprobe.exe", "ffprobe"):
        cand = exe.with_name(name)
        if cand.exists():
            return str(cand)
    return shutil.which("ffprobe") or "ffprobe"


def _video_meta(path: pathlib.Path):
    """取视频宽高；stderr/stdout 都可能为空，任何异常都当作"未知"处理。"""
    try:
        r = cli_log.run([FFMPEG, "-hide_banner", "-i", str(path)],
                        capture_output=True, text=True)
    except OSError:
        return None, None
    out = (getattr(r, "stderr", None) or "") + "\n" + (getattr(r, "stdout", None) or "")
    import re
    w = h = None
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", out)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    if not w or not h:
        # ffmpeg 的输出格式因版本/容器而异，失败就用 ffprobe 再问一次
        try:
            r2 = cli_log.run([_ffprobe_path(), "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=width,height",
                              "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True)
            txt = (getattr(r2, "stdout", None) or "").strip().splitlines()
            if txt and "," in txt[0]:
                a, b = txt[0].split(",")[:2]
                w, h = int(float(a)), int(float(b))
        except Exception:                                      # noqa: BLE001
            pass
    return w, h


_POSTER_MEM: dict[tuple, pathlib.Path | None] = {}


def _poster_of(video: pathlib.Path, canvas) -> pathlib.Path | None:
    """把视频首帧抽成 PNG 缓存起来，给「混合基础层」当静帧用。

    缓存键带文件大小与 mtime，视频换了会重抽；进程内再按 canvas 记一层，
    同一首歌里出现多次同一段视频只抽一次。抽不出来（坏文件/缺编码器）返回 None，
    调用方会把它记进 missing。
    """
    try:
        st = video.stat()
    except OSError:
        return None
    key = (str(video.resolve()), st.st_size, st.st_mtime, tuple(canvas))
    if key in _POSTER_MEM:
        return _POSTER_MEM[key]
    digest = hashlib.sha1(
        f"{video.resolve()}|{st.st_size}|{st.st_mtime}|{canvas}".encode(
            "utf-8", "replace")).hexdigest()[:16]
    out = POSTER_DIR / f"{digest}.png"
    if out.exists() and out.stat().st_size > 0:
        _POSTER_MEM[key] = out
        return out
    try:
        POSTER_DIR.mkdir(parents=True, exist_ok=True)
        cli_log.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                     "-i", str(video), "-frames:v", "1", str(out)],
                    check=True, capture_output=True)
    except Exception:                                      # noqa: BLE001
        _POSTER_MEM[key] = None
        return None
    if not out.exists() or out.stat().st_size == 0:
        _POSTER_MEM[key] = None
        return None
    _POSTER_MEM[key] = out
    return out


def render_video(pl: dict, chart, out_path: pathlib.Path, progress=None,
                 video_fmt: str = "mp4", on_progress=None) -> dict:
    global _FORCE_CPU
    folder = pathlib.Path(chart.path).parent
    video = folder / pl["videos"][0].replace("\\", "/")
    if len(pl["videos"]) > 1 and progress:
        progress(f"  注意：基础层有 {len(pl['videos'])} 个视频，只用第一个"
                 f"（{pl['videos'][0]}）")

    overlays = pl["overlays"]
    total_ms = pl["total_ms"]
    vw, vh = _video_meta(video)
    canvas = _canvas_for((vw, vh))

    # 预先缩放叠加层素材
    cache: dict[tuple[int, int], LayerImage | None] = {}
    missing = []
    for l in overlays:
        for _t, v in pl["per"][l]:
            key = (l, v)
            if key in cache:
                continue
            name = chart.bmp.get(v)
            src = folder / name.replace("\\", "/") if name else None
            if not src or not src.exists() or is_video(name):
                cache[key] = None
                missing.append((l, v, name))
                continue
            try:
                cache[key] = LayerImage(src, canvas, True)
            except Exception:                                  # noqa: BLE001
                cache[key] = None
                missing.append((l, v, name))

    if not overlays:
        # ---- 模式 A：直接转码，保留原分辨率 ----
        if progress:
            progress(f"  模式 A：纯视频底，直接转码 {video.name}（{vw}x{vh}）")
        _encode_passthrough(video, out_path, video_fmt, progress)
        if on_progress:
            try:
                on_progress(1.0)      # 直转是一整条 ffmpeg，中间没有帧级进度
            except Exception:                                  # noqa: BLE001
                pass
        return {"mode": "video-passthrough", "video": video.name, "canvas": (vw, vh),
                "overlays": [], "poor_layers": pl["poor"]}

    # ---- 模式 B：视频 + 叠加层合成 ----
    if progress:
        progress(f"  模式 B：视频底 {video.name}（{vw}x{vh}）+ 叠加层 {overlays}"
                 f" 合成到 {canvas[0]}x{canvas[1]}")
    vf = f"scale={canvas[0]}:{canvas[1]},fps={FPS}"
    dec = cli_log.popen(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-i", str(video),
         "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE)
    enc = cli_log.popen(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{canvas[0]}x{canvas[1]}",
         "-r", str(FPS), "-i", "-",
         *_enc_args(video_fmt), "-an", str(out_path)],
        stdin=subprocess.PIPE)

    frame_bytes = canvas[0] * canvas[1] * 3
    # 进度分母：按曲长换算总帧数（以前调了不存在的 _vf_total_frames，进度卡在 64%）
    total_frames = max(1, int(round(total_ms * FPS / 1000.0)))
    idx = {l: -1 for l in overlays}
    cur = {l: None for l in overlays}
    n = 0
    cpu_at_entry = _FORCE_CPU          # 进这段时是不是已经在用 CPU 编码
    broken = False
    try:
        while True:
            buf = dec.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            t = n * 1000.0 / FPS
            for l in overlays:
                ev = pl["per"][l]
                while idx[l] + 1 < len(ev) and ev[idx[l] + 1][0] <= t:
                    idx[l] += 1
                    cur[l] = ev[idx[l]][1]
            # 这一帧盖在画面上的层。没有可见叠加层时直接写解码出来的原始帧，不做合成。
            visible = [li for li in (cache.get((l, cur[l])) for l in overlays)
                       if li is not None]
            if visible:
                # ★ 视频每帧都在变：只要还盖着叠加层就必须逐帧合成。以前「叠加层
                # 没换事件就复用上一帧」等于把模式 B 的视频冻成幻灯片——只有叠加层
                # 换图的那一帧才是新画面。
                frame = np.frombuffer(buf, dtype=np.uint8).reshape(
                    canvas[1], canvas[0], 3)
                for li in visible:
                    frame = _over(frame, li)
                ready = frame.tobytes()
            else:
                ready = buf
            try:
                enc.stdin.write(ready)
            except (BrokenPipeError, OSError):
                broken = True          # 编码器中途退出（多半是 GPU 不支持当前参数/尺寸）
                break
            n += 1
            if progress and n % (FPS * 20) == 0:
                progress(f"  合成 {n} 帧")
            if on_progress and n % 20 == 0:
                try:
                    on_progress(min(1.0, n / total_frames))
                except Exception:                              # noqa: BLE001
                    pass
    finally:
        dec.stdout.close()
        dec.wait()
        try:
            enc.stdin.close()
        except OSError:
            pass
        enc.wait()

    if broken and not cpu_at_entry:
        # 整段重来一次，这次强制 CPU 编码：GPU 中途退出往往就是参数/尺寸不支持。
        _FORCE_CPU = True
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        if progress:
            progress("  ⚠ 编码器中途退出，改用 CPU 重新合成整段")
        return render_video(pl, chart, out_path, progress, video_fmt=video_fmt,
                            on_progress=on_progress)
    if on_progress and not broken:
        try:
            on_progress(1.0)
        except Exception:                                  # noqa: BLE001
            pass

    # 输出体检：合成/编码失败时会留下 0 字节或几 KB 的残片，游戏里就是黑屏。
    # 这时退回"纯视频转码"（丢掉叠加层），至少画面能出。
    try:
        size = out_path.stat().st_size if out_path.exists() else 0
    except OSError:
        size = 0
    if broken or size < 4096:
        _FORCE_CPU = True                  # 大概率是 GPU 编码失败，后面改用 CPU
        if progress:
            progress(f"  ⚠ 合成输出不可用（{size} 字节），退回纯视频转码（叠加层丢弃）")
        try:
            if out_path.exists():
                out_path.unlink()
        except OSError:
            pass
        _encode_passthrough(video, out_path, video_fmt, progress, check=False)
        try:
            size = out_path.stat().st_size if out_path.exists() else 0
        except OSError:
            size = 0
        if size < 4096:
            return {"mode": "failed", "frames": n, "video": video.name,
                    "src_size": (vw, vh), "canvas": canvas, "overlays": overlays,
                    "poor_layers": pl["poor"], "missing": missing[:5],
                    "warning": "BGA 生成失败（编码输出为空）"}
        return {"mode": "video-passthrough(fallback)", "frames": n,
                "video": video.name, "src_size": (vw, vh), "canvas": canvas,
                "overlays": [], "poor_layers": pl["poor"], "missing": missing[:5],
                "warning": "叠加层合成失败，已退回纯视频"}

    return {"mode": "video+overlay", "frames": n, "video": video.name,
            "src_size": (vw, vh), "canvas": canvas,
            "overlays": overlays, "poor_layers": pl["poor"],
            "missing": missing[:5], "bytes": size}


# ----------------------------------------------------------------- C：图片底
def render_images(pl: dict, chart, out_path: pathlib.Path, progress=None,
                  video_fmt: str = "mp4", on_progress=None) -> dict:
    global _FORCE_CPU
    folder = pathlib.Path(chart.path).parent
    base_layer = pl["base_layer"]
    used = [base_layer] + pl["overlays"]
    overlay_flag = {l: (l != base_layer) for l in used}

    # 画布按基础层第一张图的比例定
    canvas = SIZE
    for _t, v in pl["per"][base_layer]:
        name = chart.bmp.get(v)
        src = folder / name.replace("\\", "/") if name else None
        if src and src.exists() and not is_video(name):
            try:
                with Image.open(src) as im:
                    canvas = _canvas_for(im.size)
                break
            except Exception:                                  # noqa: BLE001
                continue

    cache: dict[tuple[int, int], LayerImage | None] = {}
    missing = []
    posters = 0
    for l in used:
        for _t, v in pl["per"][l]:
            key = (l, v)
            if key in cache:
                continue
            name = chart.bmp.get(v)
            src = folder / name.replace("\\", "/") if name else None
            if not src or not src.exists():
                cache[key] = None
                missing.append((l, v, name))
                continue
            if is_video(name):
                # 基础层的视频事件（混合层才会走到这里）：抽首帧当静帧，
                # 以前按缺失处理 → 这些时段整段黑屏（§8-L9）
                li = None
                if l == base_layer:
                    png = _poster_of(src, canvas)
                    if png:
                        try:
                            li = LayerImage(png, canvas, overlay_flag[l])
                            posters += 1
                        except Exception:                  # noqa: BLE001
                            li = None
                cache[key] = li
                if li is None:
                    missing.append((l, v, name))
                continue
            try:
                cache[key] = LayerImage(src, canvas, overlay_flag[l])
            except Exception:                                  # noqa: BLE001
                cache[key] = None
                missing.append((l, v, name))
    if progress:
        progress(f"  模式 C：图片底 + 层 {used}，画布 {canvas[0]}x{canvas[1]}，"
                 f"{len(cache)} 张图"
                 + (f"，缺/坏 {len(missing)} 张" if missing else ""))

    total_ms = max(pl["total_ms"], 1)
    for l in used:
        if pl["per"][l]:
            total_ms = max(total_ms, pl["per"][l][-1][0] + 1000)
    frames = int(total_ms * FPS / 1000) + 1
    frame_ms = 1000.0 / FPS

    idx = {l: -1 for l in used}
    cur = {l: None for l in used}
    enc = cli_log.popen(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{canvas[0]}x{canvas[1]}",
         "-r", str(FPS), "-i", "-",
         *_enc_args(video_fmt), "-an", str(out_path)],
        stdin=subprocess.PIPE)

    last = None
    wrote = 0
    cpu_at_entry = _FORCE_CPU          # 进这段时是不是已经在用 CPU 编码
    broken = False
    try:
        for f in range(frames):
            t = f * frame_ms
            changed = False
            for l in used:
                ev = pl["per"][l]
                while idx[l] + 1 < len(ev) and ev[idx[l] + 1][0] <= t:
                    idx[l] += 1
                    cur[l] = ev[idx[l]][1]
                    changed = True
            if changed or last is None:
                # 图片底是静态的：这一帧没换图就复用上一帧的字节（省合成开销）
                frame = np.zeros((canvas[1], canvas[0], 3), dtype=np.uint8)
                for l in used:
                    frame = _over(frame, cache.get((l, cur[l])))
                last = frame.tobytes()
            try:
                enc.stdin.write(last)
            except (BrokenPipeError, OSError):
                broken = True          # 编码器中途退出（多半是 GPU 不支持当前参数/尺寸）
                break
            wrote += 1
            if on_progress and wrote % 20 == 0:
                try:
                    on_progress(min(1.0, wrote / max(1, frames)))
                except Exception:                              # noqa: BLE001
                    pass
            if progress and f and f % (FPS * 20) == 0:
                progress(f"  BGA 渲染 {f}/{frames} 帧")
    finally:
        try:
            enc.stdin.close()
        except OSError:
            pass
        enc.wait()

    if broken and not cpu_at_entry:
        # 整段改用 CPU 重来一次（GPU 中途退出往往就是参数/尺寸不支持）。
        _FORCE_CPU = True
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
        if progress:
            progress("  ⚠ 编码器中途退出，改用 CPU 重新渲染")
        return render_images(pl, chart, out_path, progress, video_fmt=video_fmt,
                             on_progress=on_progress)
    if broken:
        raise RuntimeError("BGA 编码失败（编码器中途退出，已切到 CPU 编码；重试转换即可）")
    if on_progress:
        try:
            on_progress(1.0)
        except Exception:                                  # noqa: BLE001
            pass

    out = {"mode": "image", "frames": wrote, "images": len(cache),
           "layers": used, "canvas": canvas, "poor_layers": pl["poor"],
           "missing": missing[:5], "seconds": round(total_ms / 1000, 1)}
    if posters:
        out["posters"] = posters          # 用首帧静帧顶替的视频段数
    return out


def bake(chart, tick_chart, out_path: pathlib.Path, progress=None,
         video_fmt: str = "mp4", on_progress=None) -> dict:
    pl = plan(tick_chart, chart)
    if progress:
        progress(f"  BGA 模式={pl['mode']} 叠加层={pl['overlays']} "
                 f"坏判定层={pl['poor']}  黑键=严格纯黑")
    if pl["mode"] == "video":
        return render_video(pl, chart, out_path, progress, video_fmt=video_fmt,
                            on_progress=on_progress)
    if pl["mode"] == "image":
        return render_images(pl, chart, out_path, progress, video_fmt=video_fmt,
                             on_progress=on_progress)
    if pl["mode"] == "mixed":
        return _bake_mixed(pl, chart, out_path, progress, video_fmt=video_fmt,
                           on_progress=on_progress)
    if pl["mode"] == "none":
        raise RuntimeError("基础层引用的 #BMP 都没有定义，没有可渲染的 BGA 素材")
    raise RuntimeError(f"未知模式 {pl['mode']}")


def _bake_mixed(pl: dict, chart, out_path: pathlib.Path, progress=None,
                video_fmt: str = "mp4", on_progress=None) -> dict:
    """基础层视频与图片混用：按时长多数派选主路径，另一类降级处理。

    以前两种都直接走 render_images，视频事件按缺失处理 → 视频段整段黑屏（§8-L9）。
    现在：视频占得多就播视频（图片事件被覆盖）、图片占得多就用图片并以视频首帧
    静帧顶替。两条路径都会在进度里说清楚丢掉了什么。
    """
    v_ms = float(pl.get("video_ms") or 0.0)
    i_ms = float(pl.get("image_ms") or 0.0)
    if v_ms >= i_ms and pl.get("videos"):
        if progress:
            progress(f"  混合基础层：视频 {v_ms / 1000:.1f}s / 图片 {i_ms / 1000:.1f}s → 播视频；"
                     f"{len(pl.get('images') or [])} 张图片事件会被视频画面盖住")
        out = render_video(pl, chart, out_path, progress, video_fmt=video_fmt,
                           on_progress=on_progress)
        out["mixed"] = "video"
        return out
    if progress:
        progress(f"  混合基础层：图片 {i_ms / 1000:.1f}s / 视频 {v_ms / 1000:.1f}s → 走图片；"
                 f"{len(pl.get('videos') or [])} 段视频用首帧静帧")
    out = render_images(pl, chart, out_path, progress, video_fmt=video_fmt,
                        on_progress=on_progress)
    out["mixed"] = "image"
    return out


# 兼容旧接口
def main():
    import argparse

    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
    from core import bms, timeline

    ap = argparse.ArgumentParser()
    ap.add_argument("chart")
    ap.add_argument("out")
    a = ap.parse_args()

    chart = bms.parse(pathlib.Path(a.chart))
    tc = timeline.build(chart)
    print(bake(chart, tc, pathlib.Path(a.out), progress=print))


if __name__ == "__main__":
    main()
