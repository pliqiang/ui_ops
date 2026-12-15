"""导航原语的回归（``Scope.goto_url`` / ``reload`` / ``go_back`` / ``go_forward``）。

**这一组测试为什么存在**：业务层有约 20 处 ``self.ops.goto_route(...)``、
3 处 ``self.ops.reload()``、2 处 ``self.ops.go_back()``、4 处 ``self.ops.goto(url)``。
新框架的 ``Scope.goto`` 要求传 **View 类**并解析 ``route``——这对已迁移的页面是对的，
但对「还没迁移成 View 的裸路径」与「纯浏览器动作」不可达。

因此补上 ``goto_url``（裸路由）+ 三个浏览器动作，并把它们与 ``goto`` 的分工写成契约：
**已迁移的页面用 goto，迁移期的裸路径用 goto_url，后者是过渡设施**。

``goto_url`` 沿用 ``absolute()`` 的既有纪律：相对路由必须有 ``base_url``，
**绝不猜域名**（猜错会得到一个看似正常的 404 页面，让用例在错误的地方失败）。
"""

from __future__ import annotations

import pytest

from ui_ops import L, View
from ui_ops.errors import ScopeError

# ══════════════════════════════════════════════════════════════════════════
# 契约
# ══════════════════════════════════════════════════════════════════════════
class ListView(View):
    """带参数路由的 View（``goto`` 的对照用例）。"""

    route = "/v/list/{space}"

    title = L.css("#title").desc("标题")


# ══════════════════════════════════════════════════════════════════════════
# goto_url：裸路由导航
# ══════════════════════════════════════════════════════════════════════════
def test_goto_url_joins_base_url_for_relative_route(fake_scope):
    """相对路由拼 ``base_url``——与 ``goto`` 走同一条 ``absolute()``。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url("/v/list/ent")

    assert scope.page.url() == "https://app.example/v/list/ent"


def test_goto_url_passes_absolute_url_through(fake_scope):
    """绝对地址原样透传（不重复拼 base_url）——站外地址与动态拼接地址的用法。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url("https://other.example/page")

    assert scope.page.url() == "https://other.example/page"


@pytest.mark.parametrize(
    "absolute",
    [
        "http://x.example/a",
        "https://x.example/a",
        "file:///tmp/a.html",
        "about:blank",
        "data:text/html,<p>a</p>",
        "blob:https://x.example/uuid",
    ],
)
def test_goto_url_treats_every_absolute_prefix_as_absolute(fake_scope, absolute):
    """``_ABSOLUTE_PREFIXES`` 的六种前缀都不拼 base_url（与 ``absolute()`` 一致）。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url(absolute)

    assert scope.page.url() == absolute


def test_goto_url_without_base_url_rejects_relative_route(fake_scope):
    """★ 未配 ``base_url`` 时**拒绝**相对路由——绝不猜域名。

    与 ``absolute()`` 是同一条纪律：猜一个域名会得到一个能导航成功的错误页面，
    用例于是「跑通了但测的不是那个站点」。
    """
    scope = fake_scope.scope  # 未配置 base_url

    with pytest.raises(ScopeError) as info:
        scope.goto_url("/v/list/ent")

    assert "base_url" in str(info.value)


def test_goto_url_returns_self_for_chaining(fake_scope):
    """返回 ``self``，与其它 Scope 动作一致（可继续链式调 ``scope.goto_url(...).settle(...)``）。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    assert scope.goto_url("/a") is scope


def test_goto_url_makes_the_new_page_current(fake_scope):
    """导航后「当前页」跟着更新（唯一权威的语义不被绕过）。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    before = scope.page
    scope.goto_url("/a")

    assert scope.page is before  # 同一个页面对象（不是新标签）
    assert scope.page.url() == "https://app.example/a"


def test_goto_url_and_goto_agree_on_resulting_url(fake_scope):
    """★ 同一条路由，``goto(View)`` 与 ``goto_url(...)`` 必须落到**同一个地址**。

    这条断言是「两个入口不是两套实现」的证明：只要它们共用 ``absolute()``，
    就不会出现「View 走的地址」与「裸路由走的地址」漂移——
    而漂移会让迁移中的页面与原页面测的不是同一个地方。
    """
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url("/v/list/ent")
    by_url = scope.page.url()

    scope.goto(ListView, space="ent")
    by_view = scope.page.url()

    assert by_url == by_view == "https://app.example/v/list/ent"


def test_goto_still_requires_a_view_with_route(fake_scope):
    """``goto`` 的既有契约不变：没有 ``route`` 的 View 仍然被拒绝。

    （回归护栏：本次新增没有顺手把 ``goto`` 放宽成「也接受字符串」——
    那会让「route 是契约」这条设计原则失效。）
    """

    class NoRouteView(View):
        marker = L.css("#marker").desc("标记")

    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    with pytest.raises(ScopeError) as info:
        scope.goto(NoRouteView)

    assert "未声明 route" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# reload / go_back / go_forward：纯浏览器动作
# ══════════════════════════════════════════════════════════════════════════
def test_reload_keeps_the_same_url(fake_scope):
    """刷新不改变地址。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"
    scope.goto_url("/a")

    scope.reload()

    assert scope.page.url() == "https://app.example/a"
    assert fake_scope.log.count("reload") == 1


def test_reload_returns_self_for_chaining(fake_scope):
    """返回 ``self``。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"
    scope.goto_url("/a")

    assert scope.reload() is scope


def test_go_back_returns_to_previous_url(fake_scope):
    """后退回到上一个地址。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"
    scope.goto_url("/first")
    scope.goto_url("/second")

    scope.go_back()

    assert scope.page.url() == "https://app.example/first"


def test_go_forward_returns_after_going_back(fake_scope):
    """前进是后退的逆操作。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"
    scope.goto_url("/first")
    scope.goto_url("/second")
    scope.go_back()

    scope.go_forward()

    assert scope.page.url() == "https://app.example/second"


def test_go_back_without_history_is_not_an_error(fake_scope):
    """★ **无历史可退不是失败**：引擎返回 ``None``，框架照常返回 ``self``。

    这是与 Playwright 一致的行为，也是刻意的分工：
    「退回去了没有」应当用 ``check(...)`` / ``settle(...)`` 表达，
    而不是让导航动作自己判定——等待与断言分开（03 篇）。
    """
    scope = fake_scope.scope

    assert scope.go_back() is scope


def test_go_forward_without_history_is_not_an_error(fake_scope):
    """前进方向同理。"""
    scope = fake_scope.scope

    assert scope.go_forward() is scope


def _kwargs_of(log, method: str) -> dict:
    """取 ``method`` **最后一次**调用的 kwargs。

    注意不能直接用 ``log.last()``：导航之后外壳会走一次 ``_refresh()``（内部是一次
    ``title()`` 协议往返，见 ``Scope._pump``），因此序列末尾是 ``title`` 而不是 ``goto``。
    """
    matched = [entry for entry in log.calls if entry[1] == method]
    assert matched, f"没有记录到 {method} 调用：{log.names()}"
    return matched[-1][3]


def test_navigation_passes_navigation_timeout_to_engine(fake_scope):
    """超时来自 ``Timeouts.navigation``（不是硬编码的 30 秒）。

    三条导航路径都要带上它；否则「超时可配置」这条契约会在新增的原语上悄悄失效。
    """
    from ui_ops import Timeouts

    scope = fake_scope.scope
    scope._base_url = "https://app.example"
    # 超时的唯一事实源在 context 上（``Scope.timeouts`` 只是转发）
    scope.context._timeouts = Timeouts(navigation=7.5)

    scope.goto_url("/a")
    assert _kwargs_of(fake_scope.log, "goto")["timeout"] == 7500  # 秒 → 毫秒只在 units.ms

    scope.reload()
    assert _kwargs_of(fake_scope.log, "reload")["timeout"] == 7500


def test_navigation_forwards_wait_until_when_given(fake_scope):
    """``wait_until`` 只在**给了**的时候才透传（不给就用引擎默认，不伪造参数）。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url("/a", wait_until="domcontentloaded")
    assert _kwargs_of(fake_scope.log, "goto")["wait_until"] == "domcontentloaded"

    scope.goto_url("/b")
    assert "wait_until" not in _kwargs_of(fake_scope.log, "goto")


def test_navigation_actions_are_logged_distinctly(fake_scope):
    """四个动作在引擎上留下**可区分**的调用痕迹（诊断时能看出发生了什么）。"""
    scope = fake_scope.scope
    scope._base_url = "https://app.example"

    scope.goto_url("/a")
    scope.goto_url("/b")
    scope.go_back()
    scope.reload()

    watched = {"goto", "reload", "go_back", "go_forward"}
    methods = [method for _, method, _, _ in fake_scope.log.calls if method in watched]
    assert methods == ["goto", "goto", "go_back", "reload"]
