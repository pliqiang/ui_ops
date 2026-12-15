"""Phase 3 回归：``Scope`` 作为页面与身份的唯一权威。

对应 ``doc/tasks/phase-3-adapter-scope.md`` 第三节的清单（12 ~ 30），
外加**派发窗口三条约束的守护测试**（Phase 2 实测，见 ``PHASE2_FINDINGS.md`` 第零节）：

* :func:`test_alive_pages_pumps_world_before_reading` —— 选定的路线是「读之前补一次廉价引擎往返」；
* :func:`test_pure_sleep_polling_never_sees_the_new_page` —— 对照组：纯 sleep 永远看不到新页；
* :func:`test_settle_pumps_before_evaluating_predicate` —— 只读本地缓存的谓词在 ``settle`` 里能收敛；
* :func:`test_expect_view_is_the_primitive_for_new_pages` —— 等新页的正确原语是 ``expect_view``。

替身里那条 ``FakePage.title() → FakeContext.pump()`` 是这组测试的地基：
它复刻「**只有真实协议调用**才会派发事件」这一事实（``is_closed()`` 与 ``url`` 是本地属性读，
不派发——真实浏览器实测见 ``PHASE3_FINDINGS.md`` 第 1 条）。没有这条保真，
这组断言会在替身上全绿、在真实浏览器上全红。
"""

from __future__ import annotations

import ast
import logging
import time
import weakref
from pathlib import Path
from typing import Any

import pytest

from ui_ops import L, View, check
from ui_ops.engine.events import PageOpened
from ui_ops.errors import ConfigError, ScopeError, TimeoutExceeded
from ui_ops.scope.registry import scope_for, to_scope

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent / "ui_ops"


# ══════════════════════════════════════════════════════════════════════════
# 契约
# ══════════════════════════════════════════════════════════════════════════
class BtnView(View):
    """通用替身 View。"""

    btn = L.css("#btn").desc("按钮")
    marker = L.css("#marker").desc("标记")


class ListView(View):
    """带参数路由的 View（``goto`` 的格式化用例）。"""

    route = "/v/list/{space}"

    title = L.css("#title").desc("标题")


class OtherView(View):
    """新标签的目标 View。"""

    route = "/other.html"

    marker = L.css("#marker").desc("标记")


class Slice2View(View):
    """真实夹具 ``slice2.html`` 的目标 View。"""

    route = "/slice2.html"

    marker = L.css("#marker").desc("标记")


class SliceView(View):
    """真实夹具 ``slice.html``：多标签场景。"""

    route = "/slice.html"

    title = L.css("#title").desc("标题")
    newtab = L.css("#newtab").desc("新标签链接")


class DownloadView(View):
    """真实夹具 ``phase3.html``：只用到下载链接。"""

    route = "/phase3.html"

    link = L.css("#dl").desc("下载链接")


class LoginView(View):
    """真实夹具 ``login.html``：登录契约（username / password / submit）。"""

    route = "/login.html"

    username = L.css("#username").desc("用户名")
    password = L.css("#password").desc("密码")
    submit = L.css("#submit").desc("登录按钮")


class HomeView(View):
    """真实夹具 ``home.html``。"""

    route = "/home.html"

    who = L.css("#who").desc("当前身份")


# ══════════════════════════════════════════════════════════════════════════
# 12 / 13 · 页面权威
# ══════════════════════════════════════════════════════════════════════════
def test_page_raises_when_no_alive_page(make_scope):
    """12：没有任何存活页时 ``scope.page`` 抛 ``ScopeError``（不返回一个死页面）。"""
    bundle = make_scope()
    bundle.raw.pages[0].close()
    assert bundle.scope.alive_pages == []
    with pytest.raises(ScopeError):
        _ = bundle.scope.page


def test_page_falls_back_and_warns(make_scope, caplog):
    """13：活动页被关掉后回退到最后一个存活页，**并且 warning**（静默回退查不出是谁关的）。"""
    bundle = make_scope()
    bundle.raw.open_page(url="http://127.0.0.1/second.html", name="page2")
    bundle.scope.activate(0)
    first = bundle.scope.alive_pages[0]
    first.close()

    with caplog.at_level(logging.WARNING, logger="ui_ops.scope.registry"):
        current = bundle.scope.page
    assert current.raw is bundle.raw.pages[1]
    assert any("回退" in record.message for record in caplog.records), caplog.records


# ══════════════════════════════════════════════════════════════════════════
# 14 / 15 · 新页激活策略
# ══════════════════════════════════════════════════════════════════════════
def test_new_page_auto_activates_by_default(make_scope):
    """14：默认 ``activate_new_pages=True``——新标签自动成为当前页（多标签不分叉）。"""
    bundle = make_scope()
    assert bundle.scope.activate_new_pages is True
    bundle.scope.new_page()
    assert bundle.scope.page.raw is bundle.raw.pages[1]

    # 浏览器自己开的标签也一样（``_refresh`` 发现 → 按策略激活）
    third = bundle.raw.open_page(url="http://127.0.0.1/third.html", name="page3")
    assert bundle.scope.page.raw is third


def test_new_page_no_activate_when_disabled(make_scope):
    """15：关掉策略后新标签**不**抢焦点（后台批量开标签时当前页不许漂移）。"""
    bundle = make_scope(activate_new_pages=False)
    first = bundle.raw.pages[0]
    bundle.scope.new_page()
    assert bundle.scope.page.raw is first
    assert len(bundle.scope.alive_pages) == 2

    bundle.raw.open_page(url="http://127.0.0.1/third.html", name="page3")
    assert bundle.scope.page.raw is first

    # 显式传 activate=True 时策略不生效（参数优先级高于策略）
    bundle.scope.new_page(activate=True)
    assert bundle.scope.page.raw is bundle.raw.pages[-1]


# ══════════════════════════════════════════════════════════════════════════
# 16 / 17 / 18 / 19 · 激活与关闭
# ══════════════════════════════════════════════════════════════════════════
def test_activate_by_index_and_object_and_url(make_scope):
    """16：下标 / 对象 / URL / 标题 / 最后一个，五种切换方式都落到预期页面。"""
    bundle = make_scope()
    bundle.raw.open_page(url="http://127.0.0.1/two.html", name="page2")
    bundle.raw.open_page(url="http://127.0.0.1/three.html", name="page3")
    pages = bundle.scope.alive_pages
    assert len(pages) == 3
    first, second, third = pages

    bundle.scope.activate(0)
    assert bundle.scope.page.raw is first.raw
    bundle.scope.activate(second)  # 对象（框架的 PageHandle，不是原生页面）
    assert bundle.scope.page.raw is second.raw
    bundle.scope.activate_by_url("three.html")
    assert bundle.scope.page.raw is third.raw
    bundle.scope.activate_by_title("page2")  # 替身标题是「标题-pageN」
    assert bundle.scope.page.raw is second.raw
    bundle.scope.activate_last()
    assert bundle.scope.page.raw is third.raw
    bundle.scope.activate(-1)
    assert bundle.scope.page.raw is third.raw
    assert bundle.log.count("bring_to_front") >= 6, "激活必须真的带到前台"

    with pytest.raises(ScopeError):
        bundle.scope.activate_by_url("不存在的页面")
    with pytest.raises(ScopeError):
        bundle.scope.activate_by_title("不存在的标题")


def test_activate_out_of_range_raises(make_scope):
    """17：越界抛 ``IndexError``（索引操作的语义）；类型/归属错误抛 ``ScopeError``。"""
    bundle = make_scope()
    bundle.scope.new_page()
    with pytest.raises(IndexError) as info:
        bundle.scope.activate(5)
    assert "越界" in str(info.value)

    with pytest.raises(ScopeError):
        bundle.scope.activate("page2")  # type: ignore[arg-type]
    with pytest.raises(ScopeError):
        bundle.scope.activate(True)  # bool 是 int 的子类，必须拦住

    # 关掉的页面不属于本作用域 → ScopeError（不是 IndexError）
    closed = bundle.scope.alive_pages[0]
    closed.close()
    with pytest.raises(ScopeError):
        bundle.scope.activate(closed)


def test_close_current_falls_back(make_scope):
    """18：关闭当前页后自动回退到另一个存活页；全部关掉后 ``page`` 明确报错。"""
    bundle = make_scope()
    bundle.scope.new_page()
    bundle.scope.activate(0)
    bundle.scope.close_current()
    assert len(bundle.scope.alive_pages) == 1
    assert bundle.scope.page.raw is bundle.raw.pages[1]

    bundle.scope.close_current()
    assert bundle.scope.alive_pages == []
    with pytest.raises(ScopeError):
        _ = bundle.scope.page


def test_close_others_returns_count(make_scope):
    """19：``close_others()`` 关闭其余页并**返回数量**，当前页保留。"""
    bundle = make_scope()
    bundle.scope.new_page()
    bundle.scope.new_page()
    keep = bundle.scope.page.raw
    assert bundle.scope.close_others() == 2
    assert bundle.scope.alive_pages == [bundle.scope.page]
    assert bundle.scope.page.raw is keep
    assert bundle.scope.close_others() == 0


# ══════════════════════════════════════════════════════════════════════════
# 20 / 21 · 导航
# ══════════════════════════════════════════════════════════════════════════
def test_goto_formats_route_params(make_scope):
    """20：``route = "/v/list/{space}"`` 按参数格式化，并拼上 base_url。"""
    bundle = make_scope(base_url="http://127.0.0.1:9")
    view = bundle.scope.goto(ListView, space="demo")
    assert view.scope is bundle.scope
    gotos = [call for call in bundle.log.calls if call[1] == "goto"]
    assert [call[2] for call in gotos] == [("http://127.0.0.1:9/v/list/demo",),]

    # 绝对 URL 不拼 base_url；未声明 route 的 View 不能导航但可以绑定
    class NoRoute(View):
        title = L.css("#title").desc("标题")

    with pytest.raises(ScopeError):
        bundle.scope.goto(NoRoute)
    assert bundle.scope.view(NoRoute).scope is bundle.scope

    # 没配 base_url 时相对路由直接拒绝（不静默拼成半截地址）
    bare = make_scope()
    with pytest.raises(ScopeError):
        bare.scope.goto(ListView, space="demo")


def test_expect_view_activates_new_page(make_scope):
    """21：新页面成为当前页并返回其 View；``activate=False`` 时当前页不动。"""
    bundle = make_scope(base_url="http://127.0.0.1:9")

    def open_other() -> Any:
        return bundle.raw.open_page(url="http://127.0.0.1:9/other.html", name="page2")

    other = bundle.scope.expect_view(OtherView, action=open_other)
    assert isinstance(other, OtherView)
    assert bundle.scope.page.raw is bundle.raw.pages[1], "新页应成为当前页"

    bundle.scope.activate(0)
    assert bundle.scope.page.raw is bundle.raw.pages[0]

    def open_third() -> Any:
        return bundle.raw.open_page(url="http://127.0.0.1:9/other.html", name="page3")

    bundle.scope.expect_view(OtherView, action=open_third, activate=False)
    assert len(bundle.scope.alive_pages) == 3
    assert bundle.scope.page.raw is bundle.raw.pages[0], "activate=False 时当前页不许漂移"


def test_expect_view_without_action_finds_page_opened_behind_our_back(make_scope):
    """21 的补充：``expect_view(View)``（不给 action）能等到「已开、但事件还没派发」的新页。

    这条同时守护「``_wait_for_extra_page`` 改走 settle」这个修复：
    原实现是纯 ``time.sleep`` 轮询客户端缓存，在同步 API 下**永远**看不到新页
    （Phase 2 实测，见 ``PHASE2_FINDINGS.md`` 第零节）。

    语义边界也写清楚：**本作用域已经知道**的页面不算「新页面」——那种情况用
    ``activate_by_url`` 或 ``expect_view(action=...)``，而不是在这里猜。
    """
    bundle = make_scope(base_url="http://127.0.0.1:9")
    assert len(bundle.scope.alive_pages) == 1  # 初始页已被认下

    bundle.raw.defer_page(url="http://127.0.0.1:9/other.html", name="page2")
    view = bundle.scope.expect_view(OtherView)
    assert isinstance(view, OtherView)
    assert bundle.scope.page.raw is bundle.raw.pages[1]


# ══════════════════════════════════════════════════════════════════════════
# 22 / 23 / 24 · 事件与收敛
# ══════════════════════════════════════════════════════════════════════════
def test_track_captures_response(make_scope):
    """22：``track`` 捕获业务响应并返回可直接断言的响应对象。"""
    from _doubles import FakeResponse

    bundle = make_scope()
    queued = FakeResponse(url="http://127.0.0.1/api/ping", method="POST", body={"code": 0})
    bundle.raw.queue_event("response", queued)
    with bundle.scope.track("POST", "/api/ping") as response:
        pass
    assert response.status == 200
    assert response.method == "POST"
    assert response.json()["code"] == 0

    # 谓词不匹配 → 超时（而不是返回一个不相干的响应）
    with pytest.raises(TimeoutExceeded):
        with bundle.scope.track("GET", "/api/never", timeout=0.05):
            pass


def test_settle_polls_until_true(make_scope):
    """23：``settle`` 收敛轮询直到条件成立，收敛后不再求值。"""
    bundle = make_scope()
    state = {"calls": 0}

    def predicate() -> bool:
        state["calls"] += 1
        return state["calls"] >= 3

    bundle.scope.settle(predicate, desc="计数器到 3", timeout=2)
    assert state["calls"] == 3


def test_settle_timeout_raises(make_scope):
    """24：``settle`` 超时抛 ``TimeoutExceeded``（带 desc 与真实等待时长）。"""
    bundle = make_scope()
    started = time.monotonic()
    with pytest.raises(TimeoutExceeded) as info:
        bundle.scope.settle(lambda: False, desc="永不成立的条件", timeout=0.15)
    assert time.monotonic() - started >= 0.1
    assert info.value.context["desc"] == "永不成立的条件"
    assert "0.15" in str(info.value)

    # desc 必填（逼迫使用者说明在等什么）
    with pytest.raises(TypeError):
        bundle.scope.settle(lambda: True)  # type: ignore[call-arg]


# ══════════════════════════════════════════════════════════════════════════
# 25 / 26 / 27 / 28 / 29 · 身份、注册表、释放
# ══════════════════════════════════════════════════════════════════════════
def test_identity_recorded(make_scope):
    """25：身份可读可写（多身份用例里要标注「现在是哪个账号」）。"""
    bundle = make_scope(identity="admin")
    assert bundle.scope.identity == "admin"
    bundle.scope.identity = "guest"
    assert bundle.scope.identity == "guest"


def test_login_requires_contract(make_scope):
    """登录契约：没给登录 View、或 View 缺 username/password/submit，都必须明确报错。"""
    bundle = make_scope()
    with pytest.raises(ConfigError):
        bundle.scope.login("admin", "pwd")
    with pytest.raises(ConfigError):
        bundle.scope.login("admin", "pwd", view_cls=OtherView)
    with pytest.raises(ConfigError):
        bundle.scope.login("admin", "pwd", view_cls=LoginView, new_page=True, new_context=True)
    assert bundle.scope.identity is None, "报错时不该悄悄改掉身份"


def test_scope_for_cached_per_context(make_scope):
    """26：同一个 context 永远对应同一个作用域实例（``scope_for`` 是查表而非新建）。"""
    bundle = make_scope()
    assert scope_for(bundle.context) is bundle.scope
    assert scope_for(bundle.context) is scope_for(bundle.context)
    assert to_scope(bundle.scope) is bundle.scope
    assert to_scope(bundle.scope.page) is bundle.scope
    assert to_scope(BtnView(bundle.scope)) is bundle.scope

    with pytest.raises(ScopeError):
        scope_for(object())
    with pytest.raises(ScopeError):
        to_scope({"not": "a scope"})


def test_scope_isolated_between_contexts(make_scope):
    """27：不同 context 的作用域互不相干；关闭后解绑（``scope_for`` 会报错而不是给死对象）。"""
    first = make_scope(identity="admin")
    second = make_scope(identity="guest")
    assert first.scope is not second.scope
    assert first.scope.owner != second.scope.owner
    assert scope_for(first.context) is first.scope
    assert scope_for(second.context) is second.scope

    second.scope.new_page()
    first.scope.close()
    assert len(second.scope.alive_pages) == 2, "关掉第一个作用域不影响第二个"
    with pytest.raises(ScopeError):
        scope_for(first.context)


def test_exit_releases_own_layer_only(make_scope):
    """28：``close_own`` 只释放自己那一层；**传层名一律拒绝**。

    这是 Phase 1 踩过的坑：用层名 ``"scope"`` 当 owner，会让第二个作用域把第一个也关掉。
    """
    first = make_scope()
    second = make_scope()
    first.scope.new_page()
    second.scope.new_page()
    assert first.scope.owner.startswith("scope#")

    with pytest.raises(ScopeError) as info:
        first.scope.close_own("scope")
    assert "owner" in str(info.value)
    assert not first.scope.closed, "拒绝之后不能有任何副作用"

    released = first.scope.close_own(first.scope.owner)
    assert released >= 1, f"应释放监听器 + 已登记页面，实际 {released}"
    assert first.scope.closed and first.raw.is_closed
    assert second.raw.is_closed is False
    assert second.scope.alive_pages, "第二个作用域必须完好"
    assert first.scope.close_own(first.scope.owner) == 0, "重复释放是幂等的"


def test_event_listeners_cleaned_on_exit(make_scope):
    """29：作用域关闭时退订全部监听器（无残留回调、原生监听也摘掉）。"""
    bundle = make_scope()
    seen: list[Any] = []
    unsubscribe = bundle.scope.on(PageOpened, seen.append)
    assert bundle.context.listener_count == 1

    bundle.raw.open_page(url="http://127.0.0.1/other.html", name="page2")
    assert len(seen) == 1, "订阅之后新页事件应当送达"

    unsubscribe()
    assert bundle.context.listener_count == 0

    # 重新订阅一次，然后整体关闭
    bundle.scope.on(PageOpened, seen.append)
    assert bundle.context.listener_count == 1
    bundle.scope.close()
    assert bundle.context.listener_count == 0, "关闭时必须清空处理器表"
    assert bundle.raw.emit("page", None) == 0, "原生监听也应被摘掉（否则每次事件白跑一趟）"
    assert bundle.log.count("remove_listener") >= 1
    assert len(seen) == 1, "关闭之后不应再收到任何事件"


# ══════════════════════════════════════════════════════════════════════════
# 30 · 多标签不再分叉
# ══════════════════════════════════════════════════════════════════════════
def test_all_pages_consistent_after_switch(make_scope):
    """30：切换活动页后，同一 ``scope`` 上的所有解析落到新页（旧包的核心缺陷）。"""
    bundle = make_scope()
    view = BtnView(bundle.scope)
    bundle.raw.pages[0].setup_locator("#btn", matches=1)
    view.btn.click()

    bundle.scope.new_page()
    bundle.raw.pages[1].setup_locator("#btn", matches=1)
    view.btn.click()
    assert bundle.log.count("click", target="page1:#btn") == 1
    assert bundle.log.count("click", target="page2:#btn") == 1, "同一个 view 的动作应落到新页"

    bundle.scope.activate(0)
    bundle.raw.pages[0].setup_locator("#btn", matches=1)
    view.btn.click()
    assert bundle.log.count("click", target="page1:#btn") == 2
    assert bundle.log.count("click", target="page2:#btn") == 1
    assert bundle.scope.page.raw is bundle.raw.pages[0]


# ══════════════════════════════════════════════════════════════════════════
# 派发窗口（Phase 2 实测）的三条约束
# ══════════════════════════════════════════════════════════════════════════
def test_alive_pages_pumps_world_before_reading(make_scope):
    """★ 约束 2 的实现选择：``alive_pages`` **读取前补一次廉价引擎往返**。

    替身里 ``defer_page`` 复刻真实情形：浏览器真的开了新页，但事件还没派发，
    ``context.pages``（客户端缓存）里看不到它。``alive_pages`` 先做一次**真实引擎往返**
    （``Context.pump()``，实现是 ``page.title()`` 这类协议调用）再读缓存，因此**能看到**新页。

    前提是「已经有已知页面」——这正是真实场景：要开新标签，总得先有一个页面可点。
    一个已知页面都没有时泵不到任何东西，那是本决策写明的边界（见 ``Scope._pump`` 的文档）。
    """
    bundle = make_scope()
    assert len(bundle.scope.alive_pages) == 1, "先让作用域认识初始页"

    bundle.raw.defer_page(url="http://127.0.0.1/two.html", name="page2")
    assert len(bundle.raw.pages) == 1, "未派发时缓存里看不到新页"

    assert len(bundle.scope.alive_pages) == 2
    assert bundle.scope.page.raw is bundle.raw.pages[1], "按策略新页成为当前页"
    assert bundle.raw.pumps >= 1, "必须真的发生过引擎往返"


def test_pure_sleep_polling_never_sees_the_new_page(make_scope):
    """★ 对照组：纯 ``time.sleep`` 轮询期间世界是冻结的（Phase 2 实测的替身版）。"""
    bundle = make_scope()
    bundle.raw.defer_page(url="http://127.0.0.1/two.html", name="page2")
    deadline = time.monotonic() + 0.3
    polls = 0
    while time.monotonic() < deadline:
        assert len(bundle.raw.pages) == 1
        polls += 1
        time.sleep(0.01)
    assert polls > 5
    assert bundle.raw.pumps == 0, "纯 sleep 期间不该有任何引擎往返"


def test_settle_pumps_before_evaluating_predicate(make_scope):
    """★ 约束 1 的守护：只读本地缓存的谓词在 ``settle`` 里**也能收敛**。

    谓词 ``lambda: len(raw.pages) == 2`` 完全不碰引擎——按文档它是「非法」写法。
    本实现的做法是 settle 每次求值前自己泵一次，于是这类谓词不会永远看到旧值。
    对照上面那条纯 sleep 的用例：同一段代码在没有泵的轮询里永远不收敛。
    """
    bundle = make_scope()
    bundle.scope.alive_pages  # 先登记初始页（泵需要至少一个已知页面）
    bundle.raw.defer_page(url="http://127.0.0.1/two.html", name="page2")
    assert len(bundle.raw.pages) == 1

    bundle.scope.settle(lambda: len(bundle.raw.pages) == 2, desc="新标签进入缓存", timeout=2)
    assert len(bundle.raw.pages) == 2
    assert bundle.raw.pumps >= 1


def test_settle_and_alive_pages_document_the_dispatch_window():
    """文档守护：这两处决策写在 docstring 里，不许被后来者悄悄删掉。

    决策只写在代码注释里会随重构消失，写在 docstring 里才能被这条测试钉住。
    """
    from ui_ops import Scope

    alive_doc = Scope.alive_pages.__doc__ or ""
    assert "引擎往返" in alive_doc and "缓存" in alive_doc

    settle_doc = Scope.settle.__doc__ or ""
    assert "引擎往返" in settle_doc and "轮询" in settle_doc
    assert "expect_view" in settle_doc, "必须先写明「等新页面用 expect_view」这条反例提示"


# ══════════════════════════════════════════════════════════════════════════
# 静态收口：轮询与 sleep 的唯一出口
# ══════════════════════════════════════════════════════════════════════════
def test_settle_is_the_only_polling_loop():
    """全包唯一的「while + sleep」轮询循环在 ``polling.poll_until`` 里。

    ``Scope.settle`` 与 ``Check.eventually`` 都调用它，因此「唯一允许轮询的出口」这句话
    在代码里是可机械验证的，而不是一句注释。
    """
    offenders: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        relative = path.relative_to(PACKAGE_DIR)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            has_while = any(isinstance(inner, ast.While) for inner in ast.walk(node))
            has_sleep = any(
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr == "sleep"
                for inner in ast.walk(node)
            )
            if has_while and has_sleep and not (
                relative.parts == ("polling.py",) and node.name == "poll_until"
            ):
                offenders.append(f"{relative}:{node.lineno} {node.name}")
    assert not offenders, f"这些函数在自己写轮询，应改用 ui_ops.polling.poll_until：{offenders}"


def test_time_sleep_only_in_justified_places():
    """``time.sleep`` 只允许出现在三处，每处都有明确理由（新增必须显式登记）。

    ``scope/retry.py`` 不在表里是**刻意**的：它不直接调用 ``time.sleep``，
    而是接收一个注入的 ``sleep`` 可调用（默认值是 ``time.sleep``），
    这样重试的间隔在测试里可以被替换掉——因此静态扫描看不到它，这是好事。

    ``scope/scope.py`` → ``scope/waits.py``：``Scope`` 拆分时 ``pause`` 搬到了 waits mixin。
    这里改的是**登记路径**而不是放宽约束——``pause`` 仍是全框架唯一允许的显式固定延迟出口，
    位置变了就重新登记，这正是本表存在的意义。
    """
    allowed = {
        ("polling.py",): "唯一轮询实现（间隔等待）",
        ("engine", "engine.py"): "启动退避与会话关闭宽限期",
        ("scope", "waits.py"): "pause —— 唯一允许的显式固定延迟出口",
    }
    found: set[tuple[str, ...]] = set()
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sleep"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "time"
            ):
                found.add(path.relative_to(PACKAGE_DIR).parts)
    assert found == set(allowed), (
        f"sleep 出现的位置与登记不符。多出来的：{sorted(found - set(allowed))}；"
        f"少了的：{sorted(set(allowed) - found)}"
    )


# ══════════════════════════════════════════════════════════════════════════
# 真实浏览器：多标签、导航、下载、身份
# ══════════════════════════════════════════════════════════════════════════
@pytest.fixture
def slice_view(scope) -> SliceView:
    """导航到真实夹具 ``slice.html``。"""
    return scope.goto(SliceView)


def test_alive_pages_sees_new_tab_without_extra_engine_call(scope, slice_view):
    """★ 约束 2 的真实浏览器验证：点开新标签后，**只用 ``alive_pages``** 就能看到它。

    循环里除了 ``alive_pages`` 没有任何别的引擎调用——这正是 Phase 2 实测里
    「纯 sleep 轮询看不到新页」的那个场景；差异在于 ``alive_pages`` 自带一次引擎往返。
    """
    slice_view.newtab.click()
    pages: list[Any] = []
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        pages = scope.alive_pages
        if len(pages) == 2:
            break
    assert len(pages) == 2, "alive_pages 必须自带引擎往返，否则刚开的新标签永远看不见"
    assert scope.page.url().endswith("slice2.html"), "按 activate_new_pages 策略新页成为当前页"


def test_settle_accepts_cache_reading_predicate_real(scope, slice_view):
    """文档里被点名的「非法」写法在真实浏览器上也能收敛——因为 settle 自己泵了。"""
    slice_view.newtab.click()
    scope.settle(lambda: len(scope.alive_pages) == 2, desc="新标签出现", timeout=10)
    assert len(scope.alive_pages) == 2


def test_expect_view_returns_view_of_new_tab(scope, slice_view):
    """21 的真实版：``expect_view(action=...)`` 是等新页的**正确原语**（阻塞等事件）。"""
    started = time.monotonic()
    other = scope.expect_view(Slice2View, action=slice_view.newtab.click)
    elapsed = time.monotonic() - started
    assert isinstance(other, Slice2View)
    check(other.marker).to_contain_text("切片 B")
    assert scope.page.url().endswith("slice2.html")
    assert elapsed < 10, f"expect_view 应立刻拿到新页（实测 {elapsed:.2f}s）"


def test_expect_view_without_action_real(scope, slice_view):
    """不给 action 时也能等到「点击已经发生」的新页（走 settle + 泵）。"""
    slice_view.newtab.click()
    other = scope.expect_view(Slice2View)
    assert isinstance(other, Slice2View)
    assert scope.page.url().endswith("slice2.html")


def test_activate_by_url_real(scope, slice_view):
    """真实多标签下按 URL 切页，且 ``close_others`` 只留当前页。"""
    scope.expect_view(Slice2View, action=slice_view.newtab.click)
    scope.activate_by_url("slice.html")
    assert scope.page.url().endswith("slice.html")
    assert scope.close_others() == 1
    assert len(scope.alive_pages) == 1


def test_idle_real(scope, slice_view):
    """``idle`` 等待网络空闲并返回作用域（链式）。"""
    assert scope.idle() is scope
    assert scope.idle(timeout=5) is scope
    assert scope.page.url().endswith("slice.html")


def test_expect_download_real(scope):
    """``expect_download`` 返回下载句柄，且能取到落盘路径与内容。"""
    view = scope.goto(DownloadView)
    handle = scope.expect_download(action=view.link.click)
    assert handle.suggested_filename
    path = handle.path()
    assert "阶段三下载产物" in Path(path).read_text(encoding="utf-8")
    handle.delete()


def test_expect_dialog_real(scope):
    """``expect_dialog`` 接住模态对话框，且**监听是临时的**——不永久关掉自动关闭语义。

    后半条是本方法相对 ``scope.context.on(DialogOpened, handler)`` 的**实测差异**：
    常驻监听会永久关掉引擎「无人监听则自动关闭对话框」的语义
    （``engine/handles.py`` / ``engine/context.py`` 都有告警），
    于是**下一个**没人处理的 ``confirm()`` 会把页面挂死。
    ``expect_dialog`` 走 ``expect_event`` 的一次性等待，动作结束监听即消失。
    """
    page = scope.page

    dialog = scope.expect_dialog(
        action=lambda: page.raw.evaluate(  # noqa: SLF001 - 测试用真实页面触发原生对话框
            "() => { setTimeout(() => confirm('确定吗'), 0); }"
        )
    )
    assert dialog.type == "confirm"
    assert dialog.message == "确定吗"
    dialog.accept()

    # 对话框已被处理：页面可以继续交互
    assert page.raw.evaluate("() => 1 + 1") == 2  # noqa: SLF001

    # ★ 关键差异：第二次弹框**没有**监听者 → 引擎自动关闭它，页面不会被挂住。
    # 若把 expect_dialog 实现成常驻 on(DialogOpened, ...)，这一行会永远等下去。
    assert page.raw.evaluate("() => { confirm('第二次'); return 1; }") == 1  # noqa: SLF001


def test_login_records_identity_and_returns_home(scope):
    """按契约登录：填表单 → 提交 → 等首页 → 记身份。"""
    home = scope.login("admin", "pw-admin", view_cls=LoginView, home_view=HomeView)
    assert isinstance(home, HomeView)
    assert scope.identity == "admin"
    assert scope.page.url().endswith("home.html")
    check(home.who).to_contain_text("admin")


def test_login_new_page_shares_cookies_but_marks_identity(scope):
    """``new_page=True``：同 context 的新标签登录**不隔离**（cookies / storage 共享）。

    这正是必须把语义写清楚的地方：多身份要真隔离得用 ``new_context=True``。
    实测证据：用第二个身份登录后，第一个标签重新加载会看到**第二个**身份。
    """
    scope.login("admin", "pw-admin", view_cls=LoginView, home_view=HomeView)
    scope.login("guest", "pw-guest", view_cls=LoginView, home_view=HomeView, new_page=True)
    assert scope.identity == "guest"
    assert len(scope.alive_pages) == 2

    scope.activate(0)  # 回到第一个标签并重新加载
    scope.page.goto(scope.absolute("/home.html"))
    check(scope.view(HomeView).who).to_contain_text("guest")


def test_login_new_context_isolates_identity(scope):
    """``new_context=True``：登录发生在**新作用域**（真隔离），通过返回 View 的 ``.scope`` 拿到它。"""
    scope.login("admin", "pw-admin", view_cls=LoginView, home_view=HomeView)
    home = scope.login("guest", "pw-guest", view_cls=LoginView, home_view=HomeView, new_context=True)
    isolated = home.scope
    try:
        assert isolated is not scope
        assert isolated.identity == "guest"
        assert scope.identity == "admin", "原作用域的身份不受影响"
        assert scope.context is not isolated.context
        assert scope_for(isolated.context) is isolated
        check(home.who).to_contain_text("guest")
        check(HomeView(scope).who).to_contain_text("admin")
    finally:
        isolated.close()


def test_weakref_probe_for_scope_registry(scope, capsys):
    """弱引用可行性探针（任务 3.12 要求验证）。

    结论用在 :func:`ui_ops.scope.registry.scope_for` 的实现选择上：本框架**不需要**弱引用
    （作用域绑在 context 对象上），但这条探针把「当时的实测事实」变成可重复的检查——
    万一将来有人想改用 ``WeakKeyDictionary``，这里先给出答案。
    """
    engine_context_supports = True
    try:
        ref = weakref.ref(scope.context)
        engine_context_supports = ref() is scope.context
    except TypeError:
        engine_context_supports = False

    raw_supports = True
    try:
        raw_ref = weakref.ref(scope.context.raw)
        raw_supports = raw_ref() is scope.context.raw
    except TypeError:
        raw_supports = False

    with capsys.disabled():
        print(f"\n[探究] 弱引用可用性：框架 Context={engine_context_supports}，原生 context={raw_supports}")

    assert engine_context_supports, "框架 Context 必须可弱引用（否则 WeakKeyDictionary 方案不可行）"
    assert scope_for(scope.context) is scope, "本实现（绑定在对象上）不依赖弱引用也能工作"


# ══════════════════════════════════════════════════════════════════════════
# 阶段4.5：mixin 宿主契约的运行期自检
# ══════════════════════════════════════════════════════════════════════════
def test_scope_host_contract_covers_all_mixin_declarations():
    """★ HOST_CONTRACT 清单逐字钉住：六个 mixin 的 TYPE_CHECKING 宿主契约全量登记。

    这张清单是运行期自检的判据——某个 mixin 新增契约成员而忘了登记时，
    这条测试当场变红（否则那个成员就漏在校验之外，软契约缺口重新隐形）。
    """
    from ui_ops.scope.scope import HOST_CONTRACT

    assert HOST_CONTRACT == (
        ("page", "property"),            # nav / waits / storage / keyboard / captcha
        ("timeouts", "property"),        # nav / waits
        ("base_url", "property"),        # nav
        ("_refresh", "method"),          # nav
        ("flush_soft", "method"),        # nav（实现住在 evidence）
        ("resolve_view", "method"),      # nav
        ("view", "method"),              # nav
        ("context", "property"),         # waits / evidence
        ("_listeners", "attribute"),     # waits
        ("_retry_records", "attribute"),  # waits
        ("_pause_records", "attribute"),  # waits
        ("_pump", "method"),             # waits
        ("_reporter", "attribute"),      # evidence
        ("_steps", "attribute"),         # evidence
        ("_soft", "attribute"),          # evidence
    )


def test_scope_host_contract_passes_on_normal_construction(make_scope):
    """正向：正常构造的作用域，契约清单里的每个成员都按各自的核验方式就位。"""
    from ui_ops.scope.scope import HOST_CONTRACT

    bundle = make_scope()
    scope = bundle.scope

    for name, kind in HOST_CONTRACT:
        if kind == "attribute":
            assert name in scope.__dict__, f"{name} 应由 __init__ 就位"
        else:
            assert hasattr(type(scope), name), f"{name} 应在 Scope 类上（{kind}）"


def test_scope_host_contract_check_lists_missing_members(monkeypatch):
    """★ 构造缺成员的宿主 → ScopeError **列出缺哪个**（而不是一句笼统的失败）。

    用 monkeypatch 往清单里加两个「宿主没有提供」的成员，模拟的真实事故是：
    新 mixin 的 TYPE_CHECKING 块声明了宿主成员，而 ``__init__`` 忘了配——
    正是这道运行期防线要抓的那类缺口。attribute 与 method 两种缺失都要能报出来。
    """
    from _doubles import CallLog, FakeContext
    from ui_ops.engine.context import Context
    from ui_ops.engine.stack import ResourceStack
    from ui_ops.scope.scope import HOST_CONTRACT, Scope
    from ui_ops.scope import scope as scope_module

    # 对照组（打补丁之前）：正常清单下构造成功——证明失败只来自「声明的成员缺失」
    healthy = Context(FakeContext(log=CallLog()), stack=ResourceStack(), owner="scope#contract-ok")
    Scope(healthy)

    monkeypatch.setattr(
        scope_module,
        "HOST_CONTRACT",
        HOST_CONTRACT + (("_missing_widget", "attribute"), ("_vanished_hook", "method")),
    )

    raw = FakeContext(log=CallLog())
    context = Context(raw, stack=ResourceStack(), owner="scope#contract")

    with pytest.raises(ScopeError) as info:
        Scope(context)

    message = str(info.value)
    assert "_missing_widget" in message and "_vanished_hook" in message, (
        f"报错必须列出缺失的成员，实际：{message}"
    )
    assert "宿主契约" in message and "TYPE_CHECKING" in message, "报错要指明这是 mixin 宿主契约问题"
