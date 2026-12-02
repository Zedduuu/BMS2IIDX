"""自查：找出 `self.xxx` 被使用、但类上根本拿不到这个名字的情况。

起因（2026-11-06）：一次大块替换把相邻的方法整段删掉，`ast.parse` 只查语法——
语法是对的，一运行就
    AttributeError: 'BmsLibraryPage' object has no attribute '_reselect_folder'
白白排查了半小时。

做法：导入模块 → 拿到真实类 → 对源码里每个 `self.X` 用法，
用 hasattr(cls, X) 判断（这样 Qt 基类的方法不会被误报），
再用 AST 扫 `self.X = ...` 收集实例属性。

拆 Main（2026-11-29）之后，属性赋值散在几个 mixin 里：Main 由
ConvertPageMixin / QueuePageMixin / LibPageMixin / ShellMixin 组装，
所以凡是出现在 gui.ui.Main 的 MRO 里的类，共用同一份「实例属性池」，
否则在 A 里赋值、B 里使用会被误报。

用法：
    python tools/check_self_calls.py            # 默认查 gui/ 下的界面文件
    python tools/check_self_calls.py gui/ui.py
返回码 0 = 干净；1 = 有问题。
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT = ["gui/ui.py", "gui/page_convert.py", "gui/page_queue.py", "gui/page_lib.py",
           "gui/shell.py", "gui/widgets.py", "gui/bmslib_view.py", "gui/services.py"]


def load_module(path: pathlib.Path):
    """按包名导入（gui.ui 之类），这样模块里的相对 import 才正常"""
    import importlib
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    rel = path.resolve().relative_to(ROOT.resolve())
    dotted = ".".join(rel.with_suffix("").parts)
    return importlib.import_module(dotted)


def self_assignments(cls: ast.ClassDef) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(cls):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for tgt in targets:
            for n in ast.walk(tgt):
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)                         and n.value.id == "self":
                    out.add(n.attr)
        # setattr(self, "edTitle", ...) 这种动态创建也要算上
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)                 and node.func.id == "setattr" and len(node.args) >= 2:
            a0, a1 = node.args[0], node.args[1]
            if isinstance(a0, ast.Name) and a0.id == "self"                     and isinstance(a1, ast.Constant) and isinstance(a1.value, str):
                out.add(a1.value)
    # setattr(self, 循环变量, ...)：属性名来自 for 里那张 (标签, 属性名, 提示) 表，
    # 把表里的字符串常量算作实例属性（edTitle/edGenre/edArtist/edSongId 就是这样建的）
    for node in ast.walk(cls):
        if not isinstance(node, ast.For):
            continue
        loop_vars = {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)}
        dynamic = False
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) \
                    and call.func.id == "setattr" and len(call.args) >= 2:
                a1 = call.args[1]
                if isinstance(a1, ast.Name) and a1.id in loop_vars:
                    dynamic = True
        if dynamic:
            for c in ast.walk(node.iter):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) \
                        and c.value.isidentifier():
                    out.add(c.value)
    return out


def self_uses(cls: ast.ClassDef) -> dict[str, int]:
    uses: dict[str, int] = {}
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)                 and node.value.id == "self":
            uses[node.attr] = uses.get(node.attr, 0) + 1
    return uses


def main_mro() -> set[type]:
    """gui.ui.Main 的 MRO（去掉 object）：这些类共用属性池"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from gui.ui import Main
    except Exception as exc:                                   # noqa: BLE001
        print(f"（没导入 gui.ui.Main，按单类检查：{exc}）")
        return set()
    return {c for c in Main.__mro__ if c is not object}


def main() -> int:
    args = sys.argv[1:] or DEFAULT
    pool_of = main_mro()
    entries = []                       # (path, cls_node, real, assigned, literals)
    for a in args:
        p = pathlib.Path(a)
        p = p if p.is_absolute() else ROOT / p
        if not p.exists():
            print(f"跳过（不存在）：{p}")
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        mod = load_module(p)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            real = getattr(mod, node.name, None)
            if real is None:             # 条件定义的类，跳过
                continue
            literals = {n.value for n in ast.walk(node)
                        if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            entries.append((p, node, real, self_assignments(node), literals))
    shared: set[str] = set()
    for _p, _node, real, assigned, _lit in entries:
        if real in pool_of:
            shared |= assigned
    bad = []
    for p, node, real, assigned, literals in entries:
        allowed = assigned | literals | (shared if real in pool_of else set())
        if real in pool_of:
            from gui.ui import Main
            allowed |= set(dir(Main))       # mixin 之间互调：名字在 Main 的 MRO 里就算拿得到
        for name, hits in sorted(self_uses(node).items()):
            if name in allowed or hasattr(real, name):
                continue
            bad.append((p.name, node.name, f"{name}（引用 {hits} 次）"))
    if not bad:
        print("OK：没有发现“用了但拿不到”的 self.xxx")
        return 0
    print("可疑（类上没有这个名字，可能是被误删/拼错）：")
    for fn, cls, name in bad:
        print(f"  {fn} :: {cls} :: {name}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())