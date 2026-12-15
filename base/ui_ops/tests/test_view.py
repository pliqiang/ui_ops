"""Phase 4 · View / Locator 描述符与契约自检的回归网。

设计依据：``doc/tasks/phase-4-ui-verify.md`` 第三节清单第 1~9 条，
以及 ``doc/architecture/03-core-concepts.md`` 第三节。

本文件守护的核心是那条**最危险的回归**（任务表风险表第 1 条）：
「描述符的 ``__get__`` 被误写成缓存」——切页后静默失效，而且很难在评审时看出来。
因此第 3、4 条用的是**真实浏览器**上的两页夹具，而不是替身。
"""

from __future__ import annotations

import sys
import types

import pytest

from ui_ops import (
    ConfigError,
    Element,
    ElementList,
    L, Locator,
    ScopeError,
    View,
    check,
)
from ui_ops.scope.registry import ViewRegistry, scope_for
from ui_ops.ui.view import contract_problems

# ══════════════════════════════════════════════════════════════════════════
# View 契约
# ══════════════════════════════════════════════════════════════════════════
class Phase4View(View):
    """``phase4.html`` 的契约。"""

    route = "/phase4.html"

    title = L.css("#title").desc("标题")
    greeting = L.css("#greeting").desc("问候语")
    newtab = L.css("#newtab").desc("新标签链接")
    rows = L.css("#panel .row").many().desc("行集合")

    def read_title(self) -> str:
        """意图方法：读标题（给「自动记步骤」用）。"""
        return self.title.text


class Phase4BView(View):
    """``phase4b.html`` 的契约（多标签的目标页）。"""

    route = "/phase4b.html"

    title = L.css("#title").desc("标题")
    marker = L.css("#marker").desc("标记文本")


class Phase4RouteView(View):
    """带 ``{param}`` 的路由模板。"""

    route = "/phase4{name}.html"

    title = L.css("#title").desc("标题")


@pytest.fixture
def view(scope) -> Phase4View:
    """导航到 ``phase4.html`` 并返回绑定好的 View。"""
    return scope.goto(Phase4View)


# ══════════════════════════════════════════════════════════════════════════
# 1. 描述符是真类属性
# ══════════════════════════════════════════════════════════════════════════
def test_descriptor_is_real_class_attribute(scope, view):
    """定位器是**真实的类属性**（不是 ``__getattr__`` 动态解析出来的）。"""
    declared = vars(Phase4View)["title"]
    assert isinstance(declared, Locator), "类体里那条赋值必须就是 Locator 对象本身"
    assert Phase4View.title is declared, "类访问返回描述符本身（不构造 Element）"
    assert Phase4View.title.attr == "title", "__set_name__ 记下了属性名"
    assert "title" in dir(Phase4View), "IDE 补全与静态类型推断依赖这一点"

    # 实例访问才产出 Element（每次都是新的，见第 4 条）
    assert isinstance(view.title, Element)
    assert view.title.scope is scope
    assert view.title.desc == "标题"

    # 装饰器派生的定位器不改原对象（描述符是不可变数据的派生）
    derived = Phase4View.title.desc("改过的描述")
    assert derived is not declared
    assert declared.spec.desc == "标题", "desc() 必须返回新对象，不得原地改写"
    assert derived.spec.desc == "改过的描述"
    assert derived.attr == "title", "派生时保留属性名（异常消息里才有可读定位）"


# ══════════════════════════════════════════════════════════════════════════
# 2. __locators__ 收集
# ══════════════════════════════════════════════════════════════════════════
def test_locators_collected_into_dunder_locators():
    """``__init_subclass__`` 把定位器收集进 ``__locators__``（含继承而来的）。"""

    class BaseCard(View):
        panel = L.css("#card")

    class DerivedCard(BaseCard):
        title = L.css("#card .title")

    assert set(BaseCard.__locators__) == {"panel"}
    assert set(DerivedCard.__locators__) == {"panel", "title"}, "子类必须同时收集基类的定位器"
    assert DerivedCard.locator_names() == ("panel", "title")
    assert all(isinstance(item, Locator) for item in DerivedCard.__locators__.values())

    # 基类访问不该被污染（收集结果放在子类自己身上）
    assert set(View.__locators__) == set()
    assert set(BaseCard.__locators__) == {"panel"}


# ══════════════════════════════════════════════════════════════════════════
# 3. ★ 每次访问重新解析（切页后自动生效）
# ══════════════════════════════════════════════════════════════════════════
def test_descriptor_reresolves_after_page_switch(scope, view):
    """★ 最危险的回归：描述符**不会**缓存 Element，切页后同一个 view 自动落到新页。"""
    assert view.title.text == "Phase4 主页"

    other = scope.expect_view(Phase4BView, action=lambda: view.newtab.click())
    assert other.title.text == "Phase4 B 页"

    # 关键：用**原来的** view 对象访问，它必须跟着当前页走
    assert view.title.text == "Phase4 B 页"
    assert scope.page.url().endswith("phase4b.html")
    assert scope_for(scope.context) is scope

    # 切回去也一样
    scope.activate(0)
    assert view.title.text == "Phase4 主页"
    assert other.title.text == "Phase4 主页", "两个 View 都只是 scope 的视图，谁也不持有页面"


# ══════════════════════════════════════════════════════════════════════════
# 4. 不在实例上缓存 Element
# ══════════════════════════════════════════════════════════════════════════
def test_descriptor_does_not_cache_element(scope, view):
    """``View`` 实例的状态只有 ``scope``：不缓存 Element，也不缓存 page。"""
    assert set(vars(view)) == {"scope"}, f"View 实例只允许存 scope，实际：{sorted(vars(view))}"
    assert not any(isinstance(value, Element) for value in vars(view).values())
    assert not any(isinstance(value, ElementList) for value in vars(view).values())

    first = view.title
    second = view.title
    assert first is not second, "每次属性访问都应构造新的 Element（否则就是缓存了）"
    assert first.desc == second.desc == "标题"
    assert first.spec is second.spec, "解析方案（纯数据）可以共享，缓存的禁忌只针对 page/element"

    # 「不缓存 page」的可观测后果：开一个空白新标签之后，同一个 view 立刻看不到旧页的元素
    scope.new_page(activate=True)
    assert view.title.exists() is False
    scope.activate(0)
    assert view.title.text == "Phase4 主页"


# ══════════════════════════════════════════════════════════════════════════
# 5. route 参数格式化
# ══════════════════════════════════════════════════════════════════════════
def test_view_route_params_formatted(scope):
    """``route`` 里的 ``{param}`` 由 ``scope.goto(View, **params)`` 格式化。"""
    assert Phase4RouteView.route == "/phase4{name}.html"

    navigated = scope.goto(Phase4RouteView, name="b")
    assert isinstance(navigated, Phase4RouteView)
    assert scope.page.url().endswith("phase4b.html")
    check(navigated.title).to_have_text("Phase4 B 页")

    # 没有 route 的 View 不能导航，但可以绑定当前页
    class NoRoute(View):
        marker = L.css("#marker")

    with pytest.raises(ScopeError):
        scope.goto(NoRoute)
    assert scope.view(NoRoute).marker.text == "这是阶段四 B 页的标记文本"

    # 非 View 的目标在装配期就被拒绝
    with pytest.raises(ScopeError):
        scope.view(dict)  # type: ignore[arg-type]


# ══════════════════════════════════════════════════════════════════════════
# 6. next() 导航并返回新 View
# ══════════════════════════════════════════════════════════════════════════
def test_view_next_navigates_and_returns(scope, view):
    """``View.next()``：按类或**名字**导航，返回绑定同一个作用域的新 View。"""
    other = view.next(Phase4BView)
    assert isinstance(other, Phase4BView)
    assert other.scope is scope, "新 View 必须绑在同一个页面权威上"
    assert scope.page.url().endswith("phase4b.html")
    check(other.title).to_have_text("Phase4 B 页")

    # 按名字导航：意图方法因此不必 import 目标模块（见第 7 条）
    back = other.next("Phase4View")
    assert isinstance(back, Phase4View)
    assert scope.page.url().endswith("phase4.html")

    # 名字解析不了的产物必须是可读的装配期错误，而不是 None / AttributeError
    with pytest.raises(ScopeError) as info:
        back.next("这个 View 不存在")
    assert "这个 View 不存在" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 7. ★ 按名字解析打破循环 import
# ══════════════════════════════════════════════════════════════════════════
_A_SOURCE = '''
from ui_ops import View, L, Locator


class AView(View):
    """A 页：它的意图方法只**按名字**引用 B 页，绝不 import B。"""

    route = "/a"

    title = L.css("#a-title")

    def go_b(self):
        return self.next("ui_ops_phase4_cycle_b:BView")
'''
_B_SOURCE = '''
from ui_ops import View, L, Locator


class BView(View):
    """B 页：只按名字引用 A 页，绝不 import A。"""

    route = "/b"

    title = L.css("#b-title")

    def go_a(self):
        return self.next("ui_ops_phase4_cycle_a:AView")
'''


def _install_module(monkeypatch, name: str, source: str) -> types.ModuleType:
    """把一段源码装成一个真模块（放进 ``sys.modules``，测试结束自动摘掉）。"""
    module = types.ModuleType(name)
    module.__file__ = f"<{name}>"
    monkeypatch.setitem(sys.modules, name, module)
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


def test_view_registry_breaks_circular_import(scope, make_scope, monkeypatch):
    """★ 两个互相引用的 View 不需要互相 import：名字在**调用时**才解析成类。

    这正是旧包「POM 之间互相 return 对方的类，只能在函数体里 import」那套绕法的替代品。
    """
    cycle = make_scope(base_url="http://127.0.0.1")
    module_a = _install_module(monkeypatch, "ui_ops_phase4_cycle_a", _A_SOURCE)
    _install_module(monkeypatch, "ui_ops_phase4_cycle_b", _B_SOURCE)

    # 造出来的时候谁都还没 import 谁——这就是「循环」被打破的样子
    assert "ui_ops_phase4_cycle_b" not in vars(module_a)
    user_a = cycle.scope.goto("ui_ops_phase4_cycle_a:AView")
    assert type(user_a).__name__ == "AView"
    assert cycle.scope.page.url() == "http://127.0.0.1/a"

    # 首次真正需要 B 类时才按全路径 import 它
    user_b = user_a.go_b()
    assert type(user_b).__name__ == "BView"
    assert cycle.scope.page.url() == "http://127.0.0.1/b"
    assert cycle.scope.view_registry.contains("BView")

    # 反向同样成立
    assert type(user_b.go_a()).__name__ == "AView"

    # 注册表里两个名字都指向唯一定义，且名字冲突在装配期就被拒绝
    assert set(cycle.scope.view_registry.names()) >= {"AView", "BView"}
    with pytest.raises(ConfigError):
        cycle.scope.view_registry.register(type("BView", (View,), {"__locators__": {}}))


def test_view_registry_reports_route_conflicts():
    """路由冲突：「这条路由对应哪个页面契约」必须有唯一答案。"""
    registry = ViewRegistry()

    class ConflictingOne(View):
        route = "/same"

    class ConflictingTwo(View):
        route = "/same"

    class UniqueOne(View):
        route = "/unique"

    for cls in (ConflictingOne, ConflictingTwo, UniqueOne):
        registry.register(cls)

    problems = registry.route_conflicts()
    assert len(problems) == 1
    assert "/same" in problems[0]
    assert "ConflictingOne" in problems[0] and "ConflictingTwo" in problems[0]


# ══════════════════════════════════════════════════════════════════════════
# 8 / 9. 契约自检
# ══════════════════════════════════════════════════════════════════════════
class CleanCardView(View):
    """干净契约：每个定位器都被引用，没有重复 key。"""

    title = L.css("#title")
    action = L.css("#action")

    def read(self) -> str:
        """意图方法：两个定位器都用到了。"""
        return self.title.text + self.action.text


class BaseFormView(View):
    """基类：声明了 title 与 submit。"""

    title = L.css("#base-title")
    submit = L.css("#submit")

    def read_title(self) -> str:
        """用到了 title。"""
        return self.title.text


class DerivedFormView(BaseFormView):
    """子类：**静默覆盖**了基类的 ``title`` key。"""

    title = L.css("#derived-title")

    def read_title(self) -> str:
        return self.title.text

    def click_submit(self) -> None:
        """用到了继承来的 submit。"""
        self.submit.click()


class SloppyFormView(View):
    """声明了两个定位器，只有一个被用到。"""

    used = L.css("#used")
    stale = L.css("#stale")

    def read(self) -> str:
        return self.used.text


def test_contract_check_detects_duplicate_key():
    """契约自检 1：同一个定位器 key 被多层声明（子类静默盖掉基类）。"""
    problems = DerivedFormView.contract_problems()
    duplicates = [item for item in problems if "重复" in item]
    assert len(duplicates) == 1, f"应恰好报一条重复 key，实际：{problems}"
    assert "title" in duplicates[0]
    assert "BaseFormView" in duplicates[0] and "DerivedFormView" in duplicates[0]

    # 继承来的 submit 只被声明一次，不能被误报成重复
    assert not any("submit" in item and "重复" in item for item in problems)

    # 干净契约必须一条都不报（否则这条自检就是「永远在响」的噪声）
    assert CleanCardView.contract_problems() == ()

    # 基类自己没有引用 submit，因此只报一条「未使用」——不该顺带报出任何重复 key
    base_problems = BaseFormView.contract_problems()
    assert len(base_problems) == 1 and "submit" in base_problems[0]
    assert all("重复" not in item for item in base_problems)

    # 不是 View 的东西给出可读失败，而不是 AttributeError
    problems = contract_problems(object)
    assert len(problems) == 1 and "不是 View 子类" in problems[0]


def test_contract_check_detects_unused_locator():
    """契约自检 2：声明了但没有任何方法引用的定位器。"""
    problems = SloppyFormView.contract_problems()
    assert len(problems) == 1, f"应恰好报一条未使用，实际：{problems}"
    assert "stale" in problems[0] and "未使用" in problems[0]
    assert "used" not in problems[0]

    # 全用到的契约不报
    assert CleanCardView.contract_problems() == ()

    # 静态可枚举：契约自检读的是 __locators__，因此 IDE 与脚本都能列出全部定位器
    assert set(SloppyFormView.__locators__) == {"used", "stale"}


# ── 契约自检 3：定位器被方法遮蔽（2026-09-17 新增）────────────────────────
class ShadowBaseView(View):
    """基类：``title`` 与 ``submit`` 都被自己的方法引用（干净契约）。"""

    title = L.css("#shadow-base-title")
    submit = L.css("#shadow-submit")

    def read_title(self) -> str:
        """用到了 title。"""
        return self.title.text

    def click_submit(self) -> None:
        """用到了 submit。"""
        self.submit.click()


class ShadowByMethodView(ShadowBaseView):
    """子类：用**方法**盖住了基类的 ``title`` 定位器。"""

    def title(self, prefix: str) -> str:
        return prefix

    def click_submit(self) -> None:
        """用到了继承来的 submit。"""
        self.submit.click()


class SameClassShadowView(View):
    """同层遮蔽：方法与定位器同名，定位器在类创建时即被丢弃。"""

    row = L.css(".row")

    def row(self, name: str) -> str:  # noqa: F811 - 有意演示同层遮蔽
        return name


def test_contract_check_detects_locator_shadowed_by_method():
    """契约自检 3：``__locators__`` 声称有它，但类上取到的不是那个 Locator。

    判据是**身份**（``getattr(cls, name) is locator``），因此能抓住
    「子类方法遮蔽基类定位器」——此前这一形态只报一条**误导性**的「未使用」。
    """
    problems = ShadowByMethodView.contract_problems()

    shadow = [item for item in problems if "遮蔽" in item]
    assert len(shadow) == 1, f"应恰好报一条遮蔽，实际：{problems}"
    assert "title" in shadow[0]
    assert "ShadowByMethodView" in shadow[0]

    # 被遮蔽的名字不该再报一条误导性的「未使用」——真问题是遮蔽
    assert not any("未使用" in item and "title" in item for item in problems)

    # 继承来的 submit 既没被遮蔽、也被引用了 → 一条都不报
    assert not any("submit" in item for item in problems)

    # 基类自己没问题
    assert ShadowBaseView.contract_problems() == ()


def test_contract_check_cannot_detect_same_class_shadowing():
    """**已知边界**（写成测试，以免被误以为已覆盖）：同层遮蔽检测不到。

    Python 在类创建时就丢弃了被覆盖的 ``Locator``（``__set_name__`` 都不会被调用），
    ``__locators__`` 里不留任何痕迹，因此契约自检**只能返回空**。
    这类冲突靠命名约定守住：定位器用名词（``file_rows``）、意图方法用动词（``row``）。
    详见 ``doc/architecture/03-core-concepts.md``「定位器名与意图方法名」一节。
    """
    assert SameClassShadowView.__locators__ == {}
    assert SameClassShadowView.contract_problems() == ()

    # 使用处是**响亮失败**（不是静默产出错误结果）——这是「暂不机制化」的依据：
    # 类上拿到的是普通函数，当作定位器用立刻 AttributeError。
    assert not isinstance(SameClassShadowView.row, Locator)
    with pytest.raises(AttributeError):
        SameClassShadowView.row.click()
