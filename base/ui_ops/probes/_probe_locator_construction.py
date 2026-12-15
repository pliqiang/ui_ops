"""调试脚本：`login_btn = L.css("button.login-btn").desc("登录按钮")` 的完整构造过程。

**不启动浏览器**：这一行只造纯数据对象，与页面无关。因此脚本可以脱离 Scope 运行，
把注意力全放在「描述符 → TargetSpec → Element」这条链上。

用法（二选一）：

1. **直接跑**（看打印，每一站都带 `★` 标记）：

       cd base/ui_ops
       python probes/_probe_locator_construction.py

2. **断点调试**（推荐）：在 VS Code / PyCharm 里打开本文件，
   在下面的 `★ BREAKPOINT 1..7` 注释处下断点，用「调试 Python 文件」启动。
   每一站都可以在调试器的变量面板里展开 `spec` / `__dict__` 看真实字段。

也可以在本文件里直接 `pdb.set_trace()`（把 `DEBUG = True` 打开）。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 让 `import ui_ops` 可用（无论从哪里运行本脚本）
_PKG_ROOT = Path(__file__).resolve().parents[1]  # base/ui_ops
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from ui_ops.adapter.locator import FilterStep, FindStep, IndexStep, SelectorSpec, TargetSpec  # noqa: E402
from ui_ops.ui import Frame, L, Locator, View  # noqa: E402
from ui_ops.ui.element import Element  # noqa: E402

#: 设为 True 则在每一站自动进入 pdb 交互（适合想逐行敲命令的人）
DEBUG = False


def _pause(tag: str) -> None:
    """DEBUG 模式下暂停，让你可以敲 `p spec` / `p spec.__dict__` 等。"""
    if not DEBUG:
        return
    import pdb

    print(f"\n>>> 进入 pdb @ {tag}（敲 c 继续，q 退出）")
    pdb.set_trace()


def _rule(title: str) -> None:
    print(f"\n{'═' * 78}\n{title}\n{'═' * 78}")


# ══════════════════════════════════════════════════════════════════════════════
# 第 0 站：这一行代码在**模块导入时**就执行了
# ══════════════════════════════════════════════════════════════════════════════
class LoginView(View):
    """演示 View：只声明一个定位器，不放意图方法。"""

    route = "/login"

    # ↓↓↓ 就是这一行。类体执行时它已经被求值完了 ↓↓↓
    login_btn = L.css("button.login-btn").desc("登录按钮")
    # ★ BREAKPOINT 1
    #   把断点下在上面这行（或它后面），运行时在这里停住，
    #   此时 login_btn 这个类属性**还没**进入 __set_name__，attr 仍是 None。


class LoginViewWithIndex(View):
    """对照：演示 `nth` / `frame` 修饰器如何往 spec.steps / spec.frames 追加。"""

    route = "/login2"
    first_row = L.css("tr.row").nth(2).desc("第三行")
    in_iframe = Frame("#editorFrame").css("#save").desc("保存按钮")
    seq = L.css(".item").first().nth(1)


class _FakeScope:
    """最小可用的 Scope 替身：Element 只用到 `page` 与 `timeouts.action`。

    用它可以在**不启动浏览器**的前提下走完 `Locator.__get__` → `Element.__init__`
    这条路（但 `click()` 之类会真的碰浏览器，本脚本不调它们）。
    """

    class _Timeouts:
        action = 12.5

    timeouts = _Timeouts()

    @property
    def page(self):  # 只有真正 resolve 时才需要，这里故意留一个占位
        raise RuntimeError("本脚本不走 resolve：它需要真实浏览器")


def main() -> None:
    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 1 站：类属性上现在挂着什么？（模块导入后，__set_name__ 已跑完）")
    # ══════════════════════════════════════════════════════════════════════════
    raw_attr = vars(LoginView)["login_btn"]  # 绕过描述符协议，直接拿原始对象
    print(f"vars(LoginView)['login_btn'] 的类型 : {type(raw_attr).__name__}")
    print(f"原始对象 repr                      : {raw_attr!r}")
    print(f"它是不是 Locator 实例?             : {isinstance(raw_attr, Locator)}")
    print(f"它的 _attr                         : {raw_attr.attr!r}")
    # ★ BREAKPOINT 2
    #   在这里看 raw_attr.__dict__ —— 里面只有 _spec 和 _attr 两个键。

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 2 站：_spec 的完整字段（TargetSpec 内部长什么样）")
    # ══════════════════════════════════════════════════════════════════════════
    spec: TargetSpec = raw_attr.spec
    print(f"类型     : {type(spec).__name__}（frozen dataclass）")
    print(f"selector : {spec.selector!r}")
    print(f"  ├ kind        = {spec.selector.kind!r}")
    print(f"  ├ value       = {spec.selector.value!r}")
    print(f"  ├ name        = {spec.selector.name!r}")
    print(f"  └ alternatives= {spec.selector.alternatives!r}")
    print(f"frames   : {spec.frames!r}")
    print(f"steps    : {spec.steps!r}")
    print(f"many     : {spec.many!r}")
    print(f"desc     : {spec.desc!r}")
    print(f"source   : {spec.source!r}")
    print(f"attr     : {spec.attr!r}")
    # ★ BREAKPOINT 3
    #   这一站能看到「类体那次 L.css()」+「.desc()」+「__set_name__」三次构造的最终结果。

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 3 站：spec 的三个「文本化」方法分别产出什么")
    # ══════════════════════════════════════════════════════════════════════════
    print(f"selector_text()  : {spec.selector_text()!r}   ← 给排查用，含整条步骤链")
    print(f"frame_chain_text(): {spec.frame_chain_text()!r}  ← 帧链（本例如空）")
    print(f"describe()       : {spec.describe()!r}   ← 给人看：desc 优先于 attr 优先于 selector_text")
    # ★ BREAKPOINT 4

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 4 站：frozen 的证据 —— 试着改一个字段会怎样")
    # ══════════════════════════════════════════════════════════════════════════
    try:
        spec.desc = "偷偷改掉"  # type: ignore[misc]
    except Exception as exc:  # noqa: BLE001
        print(f"直接赋值 → {type(exc).__name__}: {exc}")
    print("→ 所以只能走 with_()（= dataclasses.replace），它返回**新对象**：")
    derived = spec.with_(desc="换个描述")
    print(f"  原对象 desc       : {spec.desc!r}      （没被改）")
    print(f"  新对象 desc       : {derived.desc!r}")
    print(f"  两者是同一对象吗? : {derived is spec}")
    print(f"  selector 是同一对象吗? : {derived.selector is spec.selector}  ← 未覆盖的字段原样复用")
    # ★ BREAKPOINT 5

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 5 站：__set_name__ 真的被调用过吗？（对比手工构造的定位器）")
    # ══════════════════════════════════════════════════════════════════════════
    loose = L.css("#standalone")  # 不在任何类体里 → __set_name__ 永远不会被调
    print(f"类属性 login_btn 的 attr : {raw_attr.attr!r}   ← Python 自动填的（属性名）")
    print(f"散装 loose       的 attr : {loose.attr!r}   ← 没有类体，永远是 None")
    print(f"散装 loose 的 spec.attr  : {loose.spec.attr!r}")
    # ★ BREAKPOINT 6

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 6 站：类访问 vs 实例访问 —— 描述符协议的分叉点")
    # ══════════════════════════════════════════════════════════════════════════
    via_class = LoginView.login_btn  # __get__(None, LoginView) → 返回 Locator 自己
    print(f"LoginView.login_btn（类访问）  : {type(via_class).__name__}  {via_class!r}")
    print(f"  是 Locator 吗?              : {isinstance(via_class, Locator)}")
    print(f"  和 vars() 里那个是同一个吗? : {via_class is raw_attr}")

    view = LoginView(scope=_FakeScope())  # 真的 View 需要 Scope；这里用替身
    via_instance = view.login_btn  # __get__(view, LoginView) → 返回**新建的 Element**
    print(f"\nview.login_btn（实例访问）     : {type(via_instance).__name__}")
    print(f"  是 Element 吗?              : {isinstance(via_instance, Element)}")
    print(f"  它的 spec 是同一个对象吗?   : {via_instance.spec is spec}")
    print(f"  它的 scope 是注入的那个吗?  : {via_instance.scope is view.scope}")
    print("\n→ 再访问一次，验证「每次访问都新建 Element」：")
    again = view.login_btn
    print(f"  两次是同一 Element 吗?      : {again is via_instance}   ← False 就对了")
    print(f"  两次的 spec 是同一对象吗?   : {again.spec is via_instance.spec}   ← True")
    # ★ BREAKPOINT 7

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 7 站：修饰器如何累积 steps / frames（对照）")
    # ══════════════════════════════════════════════════════════════════════════
    for name in ("first_row", "in_iframe", "seq"):
        loc = vars(LoginViewWithIndex)[name]
        s = loc.spec
        print(f"\n{name}:")
        print(f"  selector      = {s.selector!r}")
        print(f"  steps         = {s.steps!r}")
        print(f"  frames        = {s.frames!r}")
        print(f"  selector_text = {s.selector_text()!r}")
        print(f"  frame_chain   = {s.frame_chain_text()!r}")

    # ══════════════════════════════════════════════════════════════════════════
    _rule("第 8 站：__locators__ 索引（View.__init_subclass__ 收集的）")
    # ══════════════════════════════════════════════════════════════════════════
    print(f"LoginView.__locators__            : {list(LoginView.__locators__)}")
    print(f"LoginViewWithIndex.__locators__   : {list(LoginViewWithIndex.__locators__)}")
    print(f"LoginView.locator_names()         : {LoginView.locator_names()}")
    print(f"LoginView.contract_problems()     : {LoginView.contract_problems()}")

    # ══════════════════════════════════════════════════════════════════════════
    _rule("小结：三种「找元素」的写法，最终都收敛到同一个 TargetSpec")
    # ══════════════════════════════════════════════════════════════════════════
    demo = [
        ("L.css(sel)", L.css("button.login-btn")),
        ("L.xpath(expr)", L.xpath("//button[@class='login-btn']")),
        ("L.role(role, name=)", L.role("button", name="登录")),
        ("L.text(val)", L.text("登录")),
        ("L.test_id(val)", L.test_id("login-btn")),
    ]
    for label, loc in demo:
        s = loc.spec
        print(f"{label:24} → kind={s.selector.kind!r:12} value={s.selector.value!r:34} name={s.selector.name!r}")

    print(
        "\n这些 kind 最终由 adapter/locator.py 的 build() 翻译成引擎调用：\n"
        "  css → node.locator(v)      xpath → node.locator('xpath=' + v)\n"
        "  text → node.get_by_text(v) role  → node.get_by_role(v, name=...)\n"
        "  placeholder/label/test_id → 对应的 get_by_* 语义定位\n"
        "而 resolve(root, spec) 才是唯一「碰浏览器」的一步（本脚本刻意不调）。\n"
    )


if __name__ == "__main__":
    main()