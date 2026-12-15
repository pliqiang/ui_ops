"""``Scope`` 公共 API 的**逐字钉死**（P1 拆分的回归网）。

**为什么需要这个文件**：``Scope`` 在 P1 里被拆成四个 mixin
（:mod:`ui_ops.scope.nav` / ``waits`` / ``storage`` / ``evidence``），
拆分的**唯一合法结果是「行为与公共 API 完全不变」**。mixin 拆分最容易犯的错不是逻辑错，
而是**某个方法在搬运时丢了、或签名被悄悄改了**——而这类错误的典型表现不是测试失败，
是「业务代码迁移到一半才发现 ``scope.xxx`` 不存在」。

因此本文件把 54 个公共成员**逐个列出来**，并要求集合完全相等：

* 少一个 → 拆分丢东西了；
* 多一个 → 有人未经思考往 ``Scope`` 上加方法（这正是 P1 要遏制的趋势）。

**它同时是一份「Scope 到底有多大」的可读清单**——读这 54 个名字，
比读 912 行代码更容易判断「这是不是已经开始什么都往里放」。
"""

from __future__ import annotations

import inspect

import ui_ops

#: ``Scope`` 的全部公共成员（P1 拆分前后逐字一致）。
#:
#: 分组只是为了让人读得下去；断言用的是**整个集合**，分组不影响严格性。
EXPECTED_SURFACE: frozenset[str] = frozenset(
    {
        # ── 类常量与作用域元信息 ──
        "LAYER",
        "context",
        "engine",
        "owner",
        "identity",
        "base_url",
        "timeouts",
        "closed",
        "activate_new_pages",
        # ── 构造入口（类方法） ──
        # ``open`` 是**新增**能力（原 ``Engine.new_scope`` 迁移而来，非拆分前就有）：
        # 工厂放在 Scope 上，engine 才不必认识 scope，``engine ↔ scope`` 的循环随之消失
        # （原先只能靠「把 import 写进函数体」藏起来）。本轮唯一新增的公共成员。
        "open",
        # ── 当前页权威与页面生命周期 ──
        "page",
        "alive_pages",
        "ensure_page",
        "new_page",
        "new_scope",
        "activate",
        "activate_last",
        "activate_by_url",
        "activate_by_title",
        "close_current",
        "close_others",
        # ── 导航（nav mixin） ──
        "absolute",
        "goto",
        "goto_url",
        "reload",
        "go_back",
        "go_forward",
        # ── View 解析与页面等待 ──
        "view",
        "view_registry",
        "resolve_view",
        "expect_view",
        # ── 身份 ──
        "login",
        # ── 等待出口（waits mixin） ──
        "on",
        "track",
        "settle",
        "idle",
        "pause",
        "retry",
        "expect_download",
        "expect_dialog",
        "clock",
        "pauses",
        "retry_records",
        # ── 浏览器存储（storage mixin） ──
        "local_storage",
        "session_storage",
        "clear_storage",
        # ── 全局键盘（keyboard mixin，E4） ──
        "press",
        "press_keys",
        "hold",
        "release",
        # ── 验证码（captcha mixin） ──
        "read_captcha",
        "solve_captcha",
        # ── 报告、步骤、软断言、取证（evidence mixin） ──
        "reporter",
        "set_reporter",
        "begin_step",
        "step_stack",
        "soft",
        "flush_soft",
        "record_network",
        "network_log",
        "console_messages",
        "page_errors",
        "capture",
        # ── 释放 ──
        "close",
        "close_own",
    }
)


def test_scope_public_surface_is_exactly_pinned():
    """★ 公共成员集合必须与拆分前**完全相等**（少一个 = 丢了，多一个 = 没想清楚）。"""
    actual = frozenset(name for name in dir(ui_ops.Scope) if not name.startswith("_"))

    missing = sorted(EXPECTED_SURFACE - actual)
    added = sorted(actual - EXPECTED_SURFACE)

    assert not missing, f"拆分后丢失了这些公共成员：{missing}"
    assert not added, (
        f"Scope 上新增了未登记的公共成员：{added}；"
        f"新增能力应当是深思熟虑的决定，请同时更新本文件的清单与理由"
    )


def test_scope_surface_count_is_65():
    """数量也钉住：54 → **55**（``open``）→ **56**（``expect_dialog``）→ **57**（``clock``）
    → **59**（``console_messages`` / ``page_errors``）→ **63**（全局键盘四个，E4）
    → **65**（验证码两个）。

    数字变化本身就是要被看见的：

    * ``open``（作用域工厂，原 ``Engine.new_scope``）是为了消除 ``engine ↔ scope``
      循环而搬过来的；
    * ``expect_dialog``（2026-09-14）补的是**正确性缺口**而不是对称性：
      对话框会阻塞页面，「做动作」与「接住它」必须成对出现，而请求失败只是观察、
      用 ``on`` 订阅即可——所以只给对话框加了包装。理由写在方法 docstring 里；
    * ``clock``（2026-09-14，同一批）补的是**纪律缺口**：``pause(seconds, reason=)``
      是「最后手段」，而倒计时 / 令牌过期 / 定时刷新这类依赖页面时钟的行为
      用 ``fast_forward`` 是确定性的。**只加一个成员**（返回一个能力对象）
      而不是六个方法——它没有「取消安装」的语义，做成 ``with`` 会**假装有清理**；
    * ``console_messages`` / ``page_errors``（2026-09-14，N1）补的是**验收缺口**：
      在此之前「页面没有 JS 报错」这条只能靠 ``on(...)`` 自己订阅、自己管生命周期，
      而订阅只覆盖订阅之后的事。这两个是**读取式**的（``playwright >= 1.56``），
      因此一次读整场、无需装配。**两个都要**是因为它们不是一回事 ——
      ``console.error`` 是主动打印（第三方噪声多），``page_errors`` 才是没人接住的异常；
    * **``press`` / ``press_keys`` / ``hold`` / ``release``（2026-09-19，E4）**
      补的是**表达力缺口**：``Element.press`` 是元素级的（先把焦点给某个元素再发键），
      而快捷键（``Ctrl+S``）、Tab 顺序、按住 ``Shift`` 做范围选择**没有目标元素**。
      此前只能 ``scope.page.raw.keyboard.press(...)``，而 ``raw`` 是文档写明
      「仅供适配层」的毛细管——碰它就破坏了分层（与 ``storage`` 族当初的处境同型）。
      **为什么是四个而不是一个**：``press`` 与 ``press_keys`` 的差别是
      「焦点是否随按键移动」（Tab 顺序必须连发），``hold``/``release`` 是
      「按住不放」的成对语义——引擎没有自动松开，合成一个方法会让
      「忘记松开」变成静默失效；
    * **``read_captcha`` / ``solve_captcha``（2026-09-19）** 补的是**接缝缺口**：
      项目里早就有 `shared_utils.CaptchaOCR`，但它**全仓零调用点**（只有自己的
      docstring 在引用自己），而且按分层规则 `ui_ops` **不得依赖 `shared_utils`**
      （base 层各包互不依赖）。于是「读验证码」这件事在新框架里**没有出口**——
      使用方只能自己 `import ddddocr` 并自己处理 Pillow 兼容补丁。
      **两个方法的分工**：``read_captcha`` 只读（截图 → 识别）；
      ``solve_captcha`` 读+填（+可选提交）。不合并是因为前者在「先读出来看看」
      的场景下有用（如断言验证码长度固定 4 位）。
      **识别算法不在这一层**（在中立叶子 `ui_ops.ocr`）——scope 只做粘合。
    """
    assert len(EXPECTED_SURFACE) == 65
    assert len([n for n in dir(ui_ops.Scope) if not n.startswith("_")]) == 65


def test_mixins_are_all_present():
    """六个 mixin 都真的被组合进来了（防止某个 mixin 被误删后测试仍「碰巧」通过）。"""
    from ui_ops.scope.captcha import CaptchaMixin
    from ui_ops.scope.evidence import EvidenceMixin
    from ui_ops.scope.keyboard import KeyboardMixin
    from ui_ops.scope.nav import NavMixin
    from ui_ops.scope.storage import StorageMixin
    from ui_ops.scope.waits import WaitsMixin

    for mixin in (NavMixin, WaitsMixin, StorageMixin, KeyboardMixin, CaptchaMixin, EvidenceMixin):
        assert issubclass(ui_ops.Scope, mixin), f"{mixin.__name__} 没有被组合进 Scope"


def test_scope_core_still_defines_lifecycle():
    """核心职责**必须留在** ``Scope`` 自己身上，不能被搬进 mixin。

    「谁是当前页」是 scope 层的存在理由。若它被搬到某个 mixin，
    ``Scope`` 就退化成一个空壳组合器，本层也就失去了清晰的归属。
    """
    for name in ("page", "alive_pages", "activate", "new_page", "close_own", "__exit__"):
        defining_class = None
        for klass in ui_ops.Scope.__mro__:
            if name in vars(klass):
                defining_class = klass
                break
        assert defining_class is ui_ops.Scope, (
            f"{name} 不在 Scope 上定义（实际来自 {defining_class.__name__}）；"
            f"页面生命周期与释放必须留在核心类"
        )


def test_mixins_do_not_define_init_or_state():
    """mixin **不定义** ``__init__``，也不持有实例状态。

    状态全在 ``Scope.__init__`` 里初始化。若某个 mixin 自己定义 ``__init__``，
    多继承下它能否被调用取决于 MRO 与合作式 ``super()``——那是极难排查的一类 bug。
    本包的选择是：**mixin 只提供方法，不提供状态**。
    """
    from ui_ops.scope.captcha import CaptchaMixin
    from ui_ops.scope.evidence import EvidenceMixin
    from ui_ops.scope.keyboard import KeyboardMixin
    from ui_ops.scope.nav import NavMixin
    from ui_ops.scope.storage import StorageMixin
    from ui_ops.scope.waits import WaitsMixin

    for mixin in (NavMixin, WaitsMixin, StorageMixin, KeyboardMixin, CaptchaMixin, EvidenceMixin):
        assert "__init__" not in vars(mixin), f"{mixin.__name__} 不该定义 __init__"


def test_mixin_methods_are_not_shadowed_by_scope():
    """``Scope`` 自己**不重定义** mixin 已提供的方法（否则两处实现会漂移）。"""
    from ui_ops.scope.captcha import CaptchaMixin
    from ui_ops.scope.evidence import EvidenceMixin
    from ui_ops.scope.keyboard import KeyboardMixin
    from ui_ops.scope.nav import NavMixin
    from ui_ops.scope.storage import StorageMixin
    from ui_ops.scope.waits import WaitsMixin

    own = set(vars(ui_ops.Scope))
    for mixin in (NavMixin, WaitsMixin, StorageMixin, KeyboardMixin, CaptchaMixin, EvidenceMixin):
        overlap = own & set(vars(mixin))
        # __doc__ / __module__ 这类 dunder 不算
        overlap = {name for name in overlap if not name.startswith("__")}
        assert not overlap, f"{mixin.__name__} 的方法被 Scope 重定义了：{sorted(overlap)}"


def test_signatures_of_moved_methods_are_unchanged():
    """**搬运不得改签名**：抽查各 mixin 的代表方法，逐一核对参数表。

    这是拆分里最容易悄悄出错的地方——例如 ``goto_url(url, *, wait_until=None)``
    被写成 ``goto_url(url, wait_until=None)``（位置参数化），
    调用点 ``schedule(url, False)`` 之类的写法就会静默改变含义。
    """
    expected = {
        "goto": ["self", "view_cls", "params"],
        "goto_url": ["self", "url", "wait_until"],
        "reload": ["self", "wait_until"],
        "go_back": ["self", "wait_until"],
        "go_forward": ["self", "wait_until"],
        "absolute": ["self", "url"],
        "settle": ["self", "predicate", "desc", "timeout"],
        "pause": ["self", "seconds", "reason"],
        "idle": ["self", "timeout"],
        "track": ["self", "method", "url_fragment", "timeout"],
        "local_storage": ["self", "key", "value"],
        "session_storage": ["self", "key", "value"],
        "clear_storage": ["self", "kind"],
        "flush_soft": ["self"],
        "record_network": ["self", "limit"],
    }
    for name, params in expected.items():
        signature = inspect.signature(getattr(ui_ops.Scope, name))
        assert list(signature.parameters) == params, (
            f"{name} 的参数表变了：期望 {params}，实际 {list(signature.parameters)}"
        )


def test_keyword_only_parameters_stay_keyword_only():
    """★ 关键字专用参数**必须仍是 keyword-only**。

    ``wait_until`` / ``desc`` / ``timeout`` 这些是 keyword-only 的：
    一旦变成位置参数，``reload(False)`` 这种笔误就会静默通过（把 ``False`` 当加载态）。
    本包对「参数误绑」有明确纪律（``retry`` 曾因此否决 ``*args`` 透传），
    这里把同一纪律钉在拆分后的方法上。
    """
    for name, kwonly in (
        ("goto_url", "wait_until"),
        ("reload", "wait_until"),
        ("go_back", "wait_until"),
        ("go_forward", "wait_until"),
        ("settle", "desc"),
        ("settle", "timeout"),
        ("pause", "reason"),
        ("track", "timeout"),
        ("record_network", "limit"),
    ):
        parameter = inspect.signature(getattr(ui_ops.Scope, name)).parameters[kwonly]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, (
            f"{name} 的 {kwonly} 不再是关键字专用参数——参数误绑会静默通过"
        )
