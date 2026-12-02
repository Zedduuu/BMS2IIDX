"""按「目标游戏代次」决定资源格式（影片容器、缩略图目录与尺寸）

依据实测（见 docs/STATUS.md）：

| 版本 | 歌曲影片 | 选曲缩略图 |
|---|---|---|
| 20–26 | `.wmv`（wmv3/VC-1，640×480 或 1024×768，30fps） | **没有缩略图** |
| 27–31 | `.mp4`（按 27 起同一套容器；27–31 无真机条件，未确认） | 未知（有 `graphic/thumbnail` 才写） |
| 32–34 | `.mp4`（h264） | `graphic/movie_thumbnail` 228×130（32 起） |

ffmpeg 没有 VC-1 编码器，所以旧代只能输出 **wmv2（WMV8）**；能不能被引擎接受需真机验证。
"""
from __future__ import annotations

import pathlib

# 影片编码参数
MP4_ARGS = ["-c:v", "libx264", "-profile:v", "main", "-level", "4.0",
            "-pix_fmt", "yuv420p", "-b:v", "4500k", "-maxrate", "6000k",
            "-bufsize", "12000k", "-movflags", "+faststart"]
WMV_ARGS = ["-c:v", "wmv2", "-pix_fmt", "yuv420p", "-b:v", "4000k",
            "-maxrate", "5000k", "-bufsize", "10000k"]

# GPU（NVIDIA NVENC）编码参数：同码率画质略低于 x264，但 BGA 这种画面基本看不出，
# 换来 5–10 倍速度。只在输出 mp4（32 代以上）时可用 —— N 卡没有 WMV 编码器。
NVENC_ARGS = ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr",
              "-b:v", "4500k", "-maxrate", "6000k", "-bufsize", "12000k",
              "-pix_fmt", "yuv420p", "-movflags", "+faststart"]

THUMB_NEW = ("movie_thumbnail", (228, 130))     # 32+
THUMB_OLD = ("thumbnail", (278, 186))           # 27–31（若目标机有）

# 影片容器分界：26 及以前是 wmv（25/26 实测都是 wmv，26 的 omni 包里 957 个影片零 mp4），
# 27 起按同一套 mp4 处理（27–31 无真机条件，先按 27–34 一致假定，用户 2026-12-02 定）
WMV_MAX = 26


def video_format(ver: int, contents: pathlib.Path | None = None) -> str:
    """返回 "mp4" 或 "wmv"（只按代次，不看目标机现有文件）。

    ★ 不能数 movie/ 里 mp4 与 wmv 谁多：34 的本体 movie 里带着大量旧代影片，
      数出来会把中间代判成 wmv（用户 2026-12-02 指出的误判）。26 代就按 25 代
      的实测（wmv）处理，27 起按同一套 mp4 处理。
      contents 参数只为兼容旧调用点保留。
    """
    return "wmv" if ver <= WMV_MAX else "mp4"


_HAS_NVENC: bool | None = None


def has_nvenc() -> bool:
    """本机 ffmpeg 是否带 NVENC（检测一次后记住）"""
    global _HAS_NVENC
    if _HAS_NVENC is None:
        try:
            from . import cli_log
            r = cli_log.run(["ffmpeg", "-hide_banner", "-h", "encoder=h264_nvenc"],
                            capture_output=True)
            txt = ((getattr(r, "stdout", None) or b"") + (getattr(r, "stderr", None) or b""))
            if isinstance(txt, bytes):
                txt = txt.decode("utf-8", "ignore")
            _HAS_NVENC = "nvenc" in txt.lower() and "unknown encoder" not in txt.lower()
        except Exception:                                      # noqa: BLE001
            _HAS_NVENC = False
    return bool(_HAS_NVENC)


def video_args(fmt: str, force_cpu: bool = False) -> list[str]:
    """mp4 → 有 N 卡就 NVENC，否则/失败时回退 libx264；wmv 只能软件编码"""
    if fmt == "wmv":
        return list(WMV_ARGS)
    if not force_cpu and has_nvenc():
        return list(NVENC_ARGS)
    return list(MP4_ARGS)


def video_ext(fmt: str) -> str:
    return ".wmv" if fmt == "wmv" else ".mp4"


def thumbnail_spec(ver: int, contents: pathlib.Path | None = None):
    """返回 (目录名, 尺寸) 或 None（这一代没有选曲缩略图）。

    优先看目标安装里真实存在哪个目录（2026-11-20 实测）：
      32 只有 data/graphic/thumbnail/278×186
      34 有 data/graphic/movie_thumbnail/228×130
    所以不能按"32 以上都新"来判——32 用旧目录，33 代起才是新目录。
    """
    if ver <= 26:
        return None
    if contents:
        # 先看本体 data/graphic，再看 data_mods/*/graphic：
        # omni 包有时把 graphic 整个放进 mod 目录，本体 data/ 下反而没有。
        bases = [pathlib.Path(contents) / "data" / "graphic"]
        dm = pathlib.Path(contents) / "data_mods"
        if dm.is_dir():
            bases += [d / "graphic" for d in sorted(dm.iterdir()) if (d / "graphic").is_dir()]
        if any((b / "movie_thumbnail").is_dir() for b in bases):
            return THUMB_NEW
        if any((b / "thumbnail").is_dir() for b in bases):
            return THUMB_OLD
        return None
    return THUMB_NEW if ver >= 33 else THUMB_OLD
