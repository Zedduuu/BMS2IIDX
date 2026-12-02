"""一首歌在磁盘上占用哪些文件 —— 全仓唯一规则（§9.3 第 6 项）。

两个场景必须给出**同一批**文件：

  · 部署 / 队列合并（gui/services.py 的 deploy_one、merge_staging）：在暂存区里
    挑出某首歌的产物，复制进游戏目录；
  · 回收 / 还原（gui/services.py 的 trash_song / trash_restore）：在游戏目录里
    挑出同一批文件，搬进/搬出 bms2iidx_trash。

以前这两处各写一套（`_song_rel_files` 与 `song_file_paths`），后果是 32 代及
以前的 `graphic/thumbnail/<id>.png` 只有回收一侧认得 —— 转换写了、部署时漏了。

目录层级（相对 asset root，即 `<contents>/data` 或 `<contents>/data_mods/<mod>`）：

    sound/<5位ID>/…                     音源 .1/.2dx/_pre.2dx
    sound/<5位ID>.ifs                   旧代的打包音源（可能存在）
    graphic/<5位ID>.ifs                 坏判层 / 图片 BGA 合成
    graphic/movie_thumbnail/<5位ID>_*   新代封面（228×130）
    graphic/thumbnail/<5位ID>.png       旧代封面（278×186）
    movie/<名字>.<mp4|wmv|m4v>          影片，名字是 5 位 ID 或曲库里的 bga 名
"""
from __future__ import annotations

import pathlib

MOVIE_EXTS = (".mp4", ".wmv", ".m4v")


def asset_roots(root: pathlib.Path) -> list[pathlib.Path]:
    """把 root 展开成"资源根"列表。

    root 可以是：
      · 游戏 contents（含 data/ 与/或 data_mods/*）→ [<contents>/data, <contents>/data_mods/<mod>…]
      · 暂存区根（只含 data_mods/*）→ 同上（data 不存在就跳过）
      · 单个资源根（已含 sound/ graphic/ movie/）→ [root]
    """
    root = pathlib.Path(root)
    out: list[pathlib.Path] = []
    data = root / "data"
    if data.is_dir():
        out.append(data)
    mods = root / "data_mods"
    if mods.is_dir():
        out += [d for d in sorted(mods.iterdir()) if d.is_dir()]
    if not out:
        out.append(root)
    return out


def _movie_names(song_id: int, bga: str = "") -> set[str]:
    sid5 = f"{int(song_id):05d}"
    names = {sid5, str(int(song_id))}
    bga = str(bga or "").strip()
    if bga:
        names.add(bga)
    return names


def entries_for(root: pathlib.Path, song_id: int, bga: str = "") -> list[pathlib.Path]:
    """列出属于这首歌的**条目**（存在的才返回、已去重）。

    条目可以是目录（`sound/<id>/` 整体）也可以是文件。
    回收/还原按条目搬，一次搬走整个音源目录；部署/合并要按文件复制 → 用 files_for。
    """
    sid5 = f"{int(song_id):05d}"
    movies = _movie_names(song_id, bga)
    out: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()

    def add(p: pathlib.Path):
        if p not in seen and p.exists():
            seen.add(p)
            out.append(p)

    for base in asset_roots(root):
        snd = base / "sound"
        add(snd / sid5)
        add(snd / f"{sid5}.ifs")
        gfx = base / "graphic"
        add(gfx / f"{sid5}.ifs")
        mt = gfx / "movie_thumbnail"
        if mt.is_dir():
            for p in sorted(mt.glob(f"{sid5}_*")):
                add(p)
        add(gfx / "thumbnail" / f"{sid5}.png")
        mv = base / "movie"
        if mv.is_dir():
            for name in sorted(movies):
                for ext in MOVIE_EXTS:
                    add(mv / f"{name}{ext}")
    return out


def files_for(root: pathlib.Path, song_id: int, bga: str = "") -> list[pathlib.Path]:
    """只列**文件**（目录展开成里面的文件），去重。

    部署要逐个 `shutil.copy2`，所以目录必须先展开；回收想整目录搬 → 用 entries_for。
    """
    out: list[pathlib.Path] = []
    for p in entries_for(root, song_id, bga):
        if p.is_dir():
            out += [q for q in sorted(p.rglob("*")) if q.is_file()]
        else:
            out.append(p)
    return out


def rel_files(root: pathlib.Path, song_id: int, bga: str = "") -> list[pathlib.Path]:
    """同 files_for，但返回相对 root 的路径（部署/合并时要用相对路径拼目标）。"""
    root = pathlib.Path(root)
    return [p.relative_to(root) for p in files_for(root, song_id, bga)]
