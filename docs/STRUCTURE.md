# 项目结构

> 面向要改这个项目的人（包括将来的我）。**接手先读 `docs/HANDOFF.md`**（当前状态/实测结论/待办都在那里），
> **改代码前读 `docs/LOGIC.md`**（程序逻辑与可疑点清单的唯一锚点），功能说明看 `README.md`，踩过的坑见提交信息。

## 一、分层与依赖方向

```
bms2iidx.py / run_gui.py / gui/  ──►  core/  ──►  （标准库 + numpy + ffmpeg 等外部工具）
   命令行 / 界面、线程                     纯逻辑
```

**硬规则：`core/` 不许 import `gui/`**。core 里全是"给定输入 → 产出文件/数据"的纯函数，
这样能被 `tools/` 下的脚本单独调用、单独测。

## 二、模块清单

| 模块 | 干什么 | 关键点 |
|---|---|---|
| `core/bms.py` | 解析 `.bms/.bme/.bml/.pms` | 编码探测（utf-8 / cp932）、BPM/STOP、长按解析 |
| `core/timeline.py` | 谱面 → 带毫秒的时间轴 | 用 `Fraction` 精确算 measure，避免浮点累计误差 |
| `core/level.py` | 物量密度 → IIDX 1–12 级建议 | 均值 + 4 秒窗峰值加权，来自 7459 个真实谱面回测 |
| `core/plan.py` | 扫描一个 BMS 文件夹，给出"哪些谱能转" | 转换页左栏的数据来源 |
| `core/convert.py` | **主转换**：BMS → 暂存区 | 阶段进度用 `[PROGRESS n]` 前缀；只写暂存区 |
| `core/audio.py` | 采样转 2DX（keysound / 单流 / 混合） | ffmpeg `-ar 44100 -ac 2 adpcm_ms`；默认不改音量 |
| `core/bga.py` | BGA 合成（图片层/影片层/坏判层） | 纯黑=透明；不裁切不插值 |
| `core/musicdb.py` | 读写 `music_data.bin` / `music_omni.bin` | 布局按代分段（`SUPPORTED_VER = set(range(20,35))`），v32+ 记录 2040 字节；偏移见 FORMAT §8.3 |
| `core/chart1.py` | 写谱面 `.1`（12 槽目录 + 8 字节事件） | 目录在文件开头 0x00，数据从 0x60 起，终止符 0x7FFFFFFF |
| `core/audio.py` | 写 `.2dx`（2DX9 音频容器）、试听、混音 | 条目 = 2DX9 头 + RIFF；`.ifs` 与本模块无关 |
| `core/reapply.py` | 把本机库的记录写回游戏曲库 | 增删记录（物理删、重排槽位）、`drop_orphans`、合并 XML |
| `core/reapply.py`（merged XML） | 生成曲名/读音、影片表等合并 XML | 由 `convert.py` 调 `build_merged_video` / `build_merged_yomi` 写盘 |
| `core/bmslib.py` | BMS 索引（SQLite） | 表 `charts`（一谱一行）+ `dirs` + `meta`；**界面按文件夹聚合成"歌曲"** |
| `core/stats.py` | 「统计 NPS」：整谱解析 → 时长/均值/峰值/推荐等级 | 按需触发，不进索引主流程 |
| `core/par.py` | 多进程 map | 按 300/块分块，失败自动退回串行 |
| `core/romanize.py` | 汉字/韩文 → 罗马音 | 判定 IIDX 字体缺字 |
| `core/poor.py` | 坏判层（借模板生成 `graphic/<id>.ifs`） | 从原曲 miss 图复制 |
| `gui/services.py` | 界面与 core 之间的"应用服务层" | 探测游戏、部署、备份、回收区、本机库、成绩库、模式判定 |
| `gui/ui.py` | 主窗口组装层：8 个标签页 | `Main` 只留 Signal/类常量/`__init__`；各页在 `gui/page_*.py`，见文末"界面层的分区" |
| `gui/page_convert.py` / `page_queue.py` / `page_lib.py` / `shell.py` | 转换页 / 队列页 / 曲库与备份页 / 外壳（日志·设置·关于·帮助） | 都是 `Main` 的 mixin（不继承 QWidget） |
| `gui/widgets.py` / `theme.py` / `consts.py` | 控件 / 主题 / 常量 | 不依赖 `services` |
| `gui/bmslib_view.py` | BMS 谱面库页 | 左歌曲列表 / 右预览（谱面清单 + 统计 NPS） |
| `gui/help_text.py` | 帮助页 / 关于页的 HTML | 用户可见的文案都在这里 |
| `assets/icon/` | 图标（手绘藕片插画 + 各尺寸 PNG + ICO，`tools/make_icons.py` 生成；16/24px 用矢量简化版） |
| `tools/` | 开发脚本 | `check_self_calls.py`（结构自查）、`diag_layeredfs.py`（layeredfs 日志诊断） |

## 三、一次转换的数据流

```
BMS 文件夹
  → core/plan.py 扫描（列出谱面、难度、物量、推荐等级）
  → 用户在转换页选谱面 / 填曲名 / 选难度槽
  → core/convert.py
       ├─ core/bms.py + timeline.py   解析谱面，写 12 槽 .1
       ├─ core/audio.py               采样 → .2dx
       ├─ core/bga.py                 图片/影片 → mp4（25/26 代 → wmv）
       ├─ core/musicdb.py             往曲库追加一条记录
       └─ 写 data_mods/<mod>/…        只写暂存区 out/staging
  → 用户点「部署到游戏」
       ├─ 校验曲库哈希没变（omni 包更新过会拦下来）
       ├─ 自动备份将被改动的文件
       └─ 复制到 <contents>/data_mods/<mod>/…
```

## 四、落盘位置

| 位置 | 内容 | 谁负责 |
|---|---|---|
| `out/staging/` | 转换产物（`data_mods/...` 结构） | convert |
| `library/bms_index.sqlite` | BMS 索引（**全局一份**，不分安装） | bmslib |
| `library/queue.json` | 转换队列（**全局一份**，32/34 共用——已知待改） | ui |
| `library/logs/app.log` | 运行日志（出问题先看这个） | ui |
| `<game>/bms2iidx_trash/` | 回收区 | services |
| `library/backups/` | 曲库/XML 备份 | services |

## 五、要改哪里（对照表）

| 想改的东西 | 改哪个文件 |
|---|---|
| 转换出来的文件名、扩展名 | `core/convert.py` 末尾的写盘段 |
| 音源编码参数 | `core/audio.py` 顶部常量 |
| BGA 合成规则（黑边/叠加/坏判） | `core/bga.py` |
| 曲库字段含义 | `core/musicdb.py` 的布局表 |
| 部署/备份/回收区/模式判定 | `gui/services.py` |
| 界面文案 / 按钮 / 布局 | `gui/page_*.py` + `gui/shell.py`（帮助、关于在 `help_text.py`） |
| BMS 列表的列 / 筛选 / 预览 | `gui/bmslib_view.py` |
| 索引表结构 | `core/bmslib.py`（**必须写迁移**） |

## 六、硬规则（违反会出事）

1. **转换只写暂存区**，绝不直接写游戏目录；只有「部署」才动 `data_mods/`。
2. **ID 一律 5 位补零**（`01999`），早期不补零的部署要兼容读。
3. **部署前必须备份**；删歌默认进回收区，可还原。
4. **进度消息统一 `[PROGRESS n]` 前缀**，界面靠它算进度条。
5. **`core` 不许 import `gui`**。
6. **大块替换后跑结构自查**：`python tools\check_self_calls.py`。
7. **索引加列必须写迁移**，且不许做"全量重扫 10 万文件"式的迁移（见 LESSONS R5）。
8. **日志要落盘**：新页面的报错走 `self.info()` / `on_failed()`，才会进
   `library/logs/app.log`（单文件；旧的 `app-*.log` 启动时会被清理）。

## 七、提交前自查（30 秒）

```powershell
python -m compileall -q core gui tools
python tools\check_self_calls.py
python -c "import gui.ui; import gui.services; import core.convert"
```

## 八、界面层的分区（2026-11-29 `a244dcf` 拆分后；行号会漂，用符号名/`grep -n` 定位更稳）

| 模块 | 行数 | 内容 |
|---|---|---|
| `gui/ui.py` | 191 | `class Main(ConvertPageMixin, QueuePageMixin, LibPageMixin, ShellMixin, QMainWindow)`：Signal、`W_THUMB`、`BL_SLOTS`、`__init__`、`main()` |
| `gui/page_convert.py` | 1438 | 转换页：槽位/分P、谱面表、缩略图、探测与回填 |
| `gui/page_queue.py` | 1056 | 队列页：入队/转换/部署、一键「转换并部署这一首」 |
| `gui/page_lib.py` | 768 | 曲库页、歌曲右键菜单、备份页 |
| `gui/shell.py` | 672 | 日志/状态栏/后台任务/设置/关于/帮助/拖放 |
| `gui/widgets.py` | 346 | `StreamCatcher`、`Worker`、`ThumbLabel`、`NumItem`、`ChartTable`、`SlotBox`、`PartButton` |
| `gui/theme.py` | 153 | 调色板、`apply_theme`、`check_stylesheet`、`icon_path` |
| `gui/consts.py` | 60 | `ROOT`、槽位表、`COLUMNS`、`Q_*` 队列状态 |

> 拆分前是单文件 4603 行 / 231 个 def（2026-11-29 `a244dcf` 拆成上面的模块，详见 HANDOFF §9.30）。
> mixin 不继承 QWidget、不定义 `__init__`/`closeEvent`，`super()` 沿 MRO 落到 `QMainWindow`；
> 搬页时一次只搬一页 + 每搬完跑一次冒烟（LESSONS R2/R6）。

