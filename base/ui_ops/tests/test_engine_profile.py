"""``engine/profile.py`` 的回归测试：五个档位 + 展开算法七步。

设计依据：``doc/architecture/07-launch-profiles.md`` §2.4–§2.8。

这一组测试按**展开算法的七步**组织，每一步都有独立的失败面：

1. 未知档位 → ``ConfigError``
2. ``strategy`` 矛盾 → ``ConfigError``（这是唯一不可覆盖的字段）
3. ``requires`` 不满足 / 二进制不可用 → ``ConfigError``（**装配期**，不是启动期）
4. ``defaults`` 只填使用者留 ``None`` 的字段
5. ``args`` 三态
6. Policy 一致性（在 policy.py 构造时校验）+ 展开结果带 policy
7. 产出完整、无歧义；且**重复展开被拒绝**

``stealth`` 档位的「没装可选依赖」这条路径**不依赖本机环境**：
测试用 ``sys.modules[...] = None`` **显式强制** ``cloakbrowser`` 不可导入。
（R8 之前这里靠的是「本机 ``.venv`` 恰好没装」这个环境事实，
而 §13.6.6 的 B 路线为了在项目解释器上重跑独立二进制探针，
**把 ``cloakbrowser`` 装进了 ``.venv``** —— 环境事实会随环境失效，
强制缺失的写法反而更确定。）需要「装好了」的成功路径时，
用 ``_install_fake_backend`` 注入一个假后端。
"""

from __future__ import annotations

import sys
from types import MappingProxyType

import pytest

from ui_ops.engine.backend import Backends, CloakBrowserBackend, PlaywrightBackend
from ui_ops.engine.options import EngineOptions
from ui_ops.engine.policy import Mutability, Ownership
from ui_ops.engine.profile import Profile, Profiles
from ui_ops.errors import ConfigError, FrameworkError

ALL_PROFILES = ("playwright", "system", "stealth", "docker", "attached")


@pytest.fixture
def fake_backend(monkeypatch: pytest.MonkeyPatch) -> type[CloakBrowserBackend]:
    """把 ``cloakbrowser`` 后端换成一个返回固定路径/参数的假实现。

    它替换的是**注册表里的实例**，因此 ``Profiles.expand`` 走的是真实代码路径，
    只有「二进制从哪来」这一环被替掉 —— 而不是把整个展开逻辑 mock 掉。
    """

    class _Fake(CloakBrowserBackend):
        def binary_path(self):  # type: ignore[override]
            return r"C:\fake\cloakbrowser\chrome.exe"

        def prepared_binary_path(self):  # type: ignore[override]
            # 「准备」这一步在假后端里就是「读」——版本检查/下载由
            # test_engine_backend.py 专门覆盖（那里才有假的 download 子模块）
            return self.binary_path()

        def default_args(self):  # type: ignore[override]
            return ("--no-sandbox", "--fingerprint=123", "--fingerprint-platform=windows")

        def ignore_default_args(self):  # type: ignore[override]
            return self.DEFAULT_IGNORE_ARGS

    # 阶段 4.1 起 TABLE 是只读视图；替身换的是真正的表（_TABLE），monkeypatch 负责还原
    monkeypatch.setitem(Backends._TABLE, "cloakbrowser", _Fake())
    return _Fake


# ── 注册表本身 ────────────────────────────────────────────────────────────────


def test_registry_has_exactly_five_profiles():
    """五个档位、名字固定、每个都自带描述（帮助文本不另写一份）。"""
    assert Profiles.names() == ALL_PROFILES
    for name in ALL_PROFILES:
        profile = Profiles.get(name)
        assert isinstance(profile, Profile)
        assert profile.name == name
        assert profile.summary
        assert profile.backend in Backends.names()
    assert "docker" in Profiles.describe()


def test_registry_rejects_misspelled_declarations():
    """档位声明写错是**框架缺陷**，必须在构造时就炸，而不是运行时静默走偏。"""
    base = dict(
        name="x",
        strategy="launch",
        backend="playwright",
        summary="s",
        requires=frozenset(),
        defaults={},
        policy=Profiles.get("playwright").policy,
    )

    with pytest.raises(ConfigError) as info:
        Profile(**{**base, "strategy": "launhc"})
    assert "launhc" in str(info.value)

    with pytest.raises(ConfigError) as info:
        Profile(**{**base, "backend": "patchright"})
    assert "patchright" in str(info.value)

    # defaults 写了 EngineOptions 没有的字段 → 会静默不生效，因此直接拒绝
    with pytest.raises(ConfigError) as info:
        Profile(**{**base, "defaults": {"headles": False}})
    assert "headles" in str(info.value)

    # requires 含框架自己填的字段 → 报错信息会变成「你缺 policy」
    with pytest.raises(ConfigError) as info:
        Profile(**{**base, "requires": frozenset({"policy"})})
    assert "policy" in str(info.value)

    # 同一个字段不能既「必须提供」又「有默认值」
    with pytest.raises(ConfigError) as info:
        Profile(**{**base, "requires": frozenset({"channel"}), "defaults": {"channel": "chrome"}})
    assert "channel" in str(info.value)


def test_get_unknown_profile_lists_valid_names():
    with pytest.raises(ConfigError) as info:
        Profiles.get("stealthy")
    message = str(info.value)
    assert "stealthy" in message
    assert "attached" in message
    assert isinstance(info.value, FrameworkError)


# ── 阶段 4.1：注册表开放扩展（register + 只读视图） ──────────────────────────


@pytest.fixture
def restore_profiles_registry():
    """注册表是**进程级类状态**：注册过自定义档位的用例退出前必须还原，
    否则会泄漏进后续用例的「名字清单」断言（``test_registry_has_exactly_five_profiles``）。"""
    snapshot = dict(Profiles._TABLE)
    yield
    Profiles._TABLE.clear()
    Profiles._TABLE.update(snapshot)


def test_register_custom_profile_works_end_to_end(restore_profiles_registry):
    """注册自定义档位走通：登记后 names/get/describe/expand **全链路**认识它。"""
    Profiles.register(
        Profile(
            name="intranet",
            strategy="launch",
            backend="playwright",
            summary="内网 msedge 常驻浏览器 —— 需要配置 base_url",
            requires=frozenset({"base_url"}),
            defaults={"channel": "msedge"},
            policy=Profiles.get("playwright").policy,
        )
    )

    assert "intranet" in Profiles.names()
    assert Profiles.get("intranet").defaults == {"channel": "msedge"}
    assert "intranet=" in Profiles.describe(), "CLI 帮助文本从注册表现查，自定义档位自动出现"

    # 展开走真实代码路径：defaults 填进使用者留空的字段，requires 在缺字段时拦住
    resolved = Profiles.expand(EngineOptions(profile="intranet", base_url="http://intranet"))
    assert resolved.channel == "msedge"
    assert resolved.strategy == "launch"

    with pytest.raises(ConfigError) as info:
        Profiles.expand(EngineOptions(profile="intranet"))
    assert "base_url" in str(info.value)


def test_register_rejects_duplicate_profile_name(restore_profiles_registry):
    """重名登记必须报错：绝不允许静默覆盖——那会让同名配置有两种语义。"""
    def _make(summary: str) -> Profile:
        return Profile(
            name="intranet",
            strategy="launch",
            backend="playwright",
            summary=summary,
            requires=frozenset(),
            defaults={},
            policy=Profiles.get("playwright").policy,
        )

    Profiles.register(_make("内网浏览器（第一版）"))
    with pytest.raises(ConfigError) as info:
        Profiles.register(_make("内网浏览器（第二版）"))
    message = str(info.value)
    assert "已被占用" in message
    assert "内网浏览器（第一版）" in message, "报错要说清被占用名字的现有描述，便于排查"
    # 原档位原封不动
    assert Profiles.get("intranet").summary == "内网浏览器（第一版）"


def test_register_rejects_non_profile_item(restore_profiles_registry):
    """register 的入参类型要当场说清，而不是把一个坏对象存进全局注册表。"""
    with pytest.raises(ConfigError) as info:
        Profiles.register("playwright")  # type: ignore[arg-type]
    assert "Profile" in str(info.value)
    assert "intranet" not in Profiles.names()


def test_profile_table_view_is_read_only():
    """``TABLE`` 公开面是 ``MappingProxyType`` 只读视图：外部赋值当场 ``TypeError``。"""
    assert isinstance(Profiles.TABLE, MappingProxyType)
    with pytest.raises(TypeError):
        Profiles.TABLE["intranet"] = Profiles.get("playwright")  # type: ignore[index]
    with pytest.raises(TypeError):
        del Profiles.TABLE["playwright"]  # type: ignore[attr-defined]
    # 视图是活的：读操作照常（这是注册表的主要消费方式）
    assert Profiles.TABLE.get("playwright") is Profiles.get("playwright")


# ── 第 1、2、3 步：拒绝 ──────────────────────────────────────────────────────


def test_expand_without_profile_is_identity():
    """没有档位时 ``expand`` 是恒等函数 —— 不是「必须做点什么」的钩子。"""
    options = EngineOptions(headless=False, args=["--window-size=1920,1080"])
    assert Profiles.expand(options) is options


def test_expand_rejects_strategy_conflict():
    """``strategy`` 是**唯一**不可覆盖的字段：显式写了与档位不同的值当场报矛盾。

    阶段4.3 哨兵修正后判据是**原始值**：``None``（没提）放行；显式写了哪怕旧默认
    ``launch``，与 cdp 档位矛盾也照样报错——不再被静默改成档位声明的那个。
    """
    with pytest.raises(ConfigError) as info:
        Profiles.expand(EngineOptions(profile="stealth", strategy="ws"))
    message = str(info.value)
    assert "stealth" in message and "ws" in message

    # ★ 哨兵修正的回归：显式写 launch + docker（cdp 档位）→ ConfigError，
    #   不再静默改成 cdp（旧默认值把「没写」和「显式写了 launch」混为一谈）。
    with pytest.raises(ConfigError) as sentinel_info:
        Profiles.expand(
            EngineOptions(profile="docker", strategy="launch", endpoint="http://127.0.0.1:9222")
        )
    assert "launch" in str(sentinel_info.value)

    # 「没提这件事」不构成矛盾：docker/attached 是 cdp 档位，strategy 缺省（None）
    # 就随档位——若把「没写」当矛盾，每个 cdp 档位都被迫显式写一遍 strategy。
    docker = Profiles.expand(EngineOptions(profile="docker", endpoint="http://127.0.0.1:9222"))
    assert docker.strategy == "cdp"
    assert EngineOptions(profile="docker").strategy is None, "原配置没被就地改写（哨兵保持 None）"
    assert EngineOptions(profile="docker").resolved_strategy == "launch", (
        "未展开配置的解析值仍是 launch（哨兵的解析语义）"
    )

    # 与档位声明一致也不矛盾
    assert Profiles.expand(
        EngineOptions(profile="docker", strategy="cdp", endpoint="http://127.0.0.1:9222")
    ).strategy == "cdp"


def test_expand_requires_endpoint_for_remote_profiles():
    """``docker`` / ``attached`` 必须有 ``endpoint``；缺了就说清缺什么 + 档位是干什么的。"""
    for name in ("docker", "attached"):
        with pytest.raises(ConfigError) as info:
            Profiles.expand(EngineOptions(profile=name))
        message = str(info.value)
        assert "endpoint" in message
        assert name in message
        assert Profiles.get(name).summary in message


def test_expand_probes_binary_at_assembly_time(monkeypatch):
    """**装配期**探测二进制：**显式强制「没装」**，不依赖本机装了什么。

    为什么必须在装配期：留到启动期时 ``pytest -n 4`` 下四个 worker 会各失败一次，
    而报错信息还可能被 worker 的汇总吞掉。

    ⚠️ 这里**不能**依赖「本机没装 ``cloakbrowser``」：§13.6.6 的 B 路线把它装进了
    项目 ``.venv``（为了让独立二进制探针能在这侧重跑）。靠环境碰巧缺失的写法
    会随环境失效，而这条测试要测的是「后端报告缺失时装配期怎么办」——
    与这台机器装没装无关。
    """
    monkeypatch.setitem(sys.modules, "cloakbrowser", None)
    with pytest.raises(ConfigError) as info:
        Profiles.expand(EngineOptions(profile="stealth"))
    message = str(info.value)
    assert "cloakbrowser install" in message  # 有修复命令，不是只说「失败了」
    assert "pip install" in message

    # docker/attached 用官方后端 → 不需要独立二进制，因此不会因为二进制缺失而失败
    assert Profiles.expand(
        EngineOptions(profile="attached", endpoint="http://127.0.0.1:9222")
    ).executable_path is None


# ── 第 4 步：defaults 只填「使用者留 None」的字段 ─────────────────────────────


def test_defaults_only_fill_fields_left_none():
    """判据是 ``is None``，不是「等于 dataclass 默认值」。

    后者会把「使用者显式写了 True」误判成「没给」，于是档位的值静默盖掉使用者的选择。
    """
    # system 的默认值是 channel=chrome
    assert Profiles.expand(EngineOptions(profile="system")).channel == "chrome"
    # 使用者给了别的 channel → 保留
    assert Profiles.expand(EngineOptions(profile="system", channel="msedge")).channel == "msedge"

    # headless 不在任何档位的 defaults 里，因此原样保留（True 与 False 都不被碰）
    assert Profiles.expand(EngineOptions(profile="system")).headless is True
    assert Profiles.expand(EngineOptions(profile="system", headless=False)).headless is False


def test_expand_does_not_mutate_input():
    """frozen 配置只能派生：原对象一个字段都不许变。"""
    original = EngineOptions(profile="system", args=["--window-size=1920,1080"])
    resolved = Profiles.expand(original)
    assert resolved is not original
    assert original.channel is None
    assert original.args == ["--window-size=1920,1080"]
    assert original.policy is None


# ── 第 5 步：args 三态 ───────────────────────────────────────────────────────


def test_args_three_states(fake_backend):
    """``None`` 继承 / ``()`` 清空 / 非空追加 —— 缺任何一态都会丢掉一半能力。"""
    stealth_args = ("--no-sandbox", "--fingerprint=123", "--fingerprint-platform=windows")

    # ① None（默认）→ 继承档位参数。**这一态是「覆盖」写法会丢掉档位语义的地方**
    inherited = Profiles.expand(EngineOptions(profile="stealth"))
    assert inherited.args == stealth_args
    assert inherited.executable_path == r"C:\fake\cloakbrowser\chrome.exe"

    # ② () → 清空参数，但**档位仍然生效**（二进制还在，策略还是 launch）
    cleared = Profiles.expand(EngineOptions(profile="stealth", args=()))
    assert cleared.args == ()
    assert cleared.executable_path == r"C:\fake\cloakbrowser\chrome.exe"
    assert cleared.strategy == "launch"

    # ③ 非空 → 追加，档位参数仍然在（这正是「覆盖」写法会静默丢掉的那一段）
    appended = Profiles.expand(
        EngineOptions(profile="stealth", args=["--window-size=1920,1080"])
    )
    assert appended.args == stealth_args + ("--window-size=1920,1080",)

    # 没有档位时三态退化为「不设置 / 空 / 给定」，行为与旧包一致
    assert Profiles.expand(EngineOptions()).args is None
    plain = EngineOptions(profile="playwright", args=["--disable-gpu"])
    assert Profiles.expand(plain).args == ("--disable-gpu",)


def test_ignore_default_args_follows_the_same_three_states(fake_backend):
    """``ignore_default_args`` 沿用同一套三态。

    否则 ``launch_options={"ignore_default_args": [...]}`` 会**静默丢掉**
    ``--enable-unsafe-swiftshader`` —— 与 args 被覆盖时丢掉指纹参数是同一个失效模式
    （实测：丢了它 WebGL 会退化成 SwiftShader，一个显著的自动化特征）。
    """
    pinned = CloakBrowserBackend.DEFAULT_IGNORE_ARGS

    # ① 没写 → 用后端的
    assert Profiles.expand(EngineOptions(profile="stealth")).launch_options[
        "ignore_default_args"
    ] == list(pinned)

    # ② 写 [] → 清空（使用者知道自己在做什么）
    cleared = Profiles.expand(
        EngineOptions(profile="stealth", launch_options={"ignore_default_args": []})
    )
    assert cleared.launch_options["ignore_default_args"] == []

    # ③ 写非空 → 追加，且**不丢**后端的两个；重复项被去掉
    appended = Profiles.expand(
        EngineOptions(
            profile="stealth",
            launch_options={"ignore_default_args": ["--disable-gpu", "--enable-automation"]},
        )
    )
    got = appended.launch_options["ignore_default_args"]
    assert got == [*pinned, "--disable-gpu"]
    assert "--enable-unsafe-swiftshader" in got
    assert len(got) == len(set(got)), f"有重复项：{got}"

    # 官方后端的清单是空的 → 兜底字典原样不动（不凭空塞一个键进去）
    assert "ignore_default_args" not in Profiles.expand(
        EngineOptions(profile="playwright")
    ).launch_options


def test_explicit_executable_path_wins_over_backend(fake_backend):
    """二进制优先级：**使用者显式值 > 环境变量 > 后端缓存**。"""
    mine = r"D:\my\chromium\chrome.exe"
    resolved = Profiles.expand(EngineOptions(profile="stealth", executable_path=mine))
    assert resolved.executable_path == mine


# ── 第 6、7 步：Policy 与幂等 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "ownership", "mutability", "close_browser", "cleanup", "context_scope", "single"),
    [
        ("playwright", Ownership.OURS, Mutability.FULL, True, True, "per_worker", False),
        ("system", Ownership.OURS, Mutability.FULL, True, True, "per_worker", False),
        ("stealth", Ownership.OURS, Mutability.FULL, True, True, "per_worker", False),
        ("docker", Ownership.EXTERNAL, Mutability.CONTEXT_ONLY, False, True, "per_worker", False),
        ("attached", Ownership.EXTERNAL, Mutability.READ_ONLY, False, False, "existing", True),
    ],
)
def test_expansion_carries_the_declared_policy(
    fake_backend, name, ownership, mutability, close_browser, cleanup, context_scope, single
):
    """展开结果**带上**档位语义，而且与文档 §2.4 的表格逐格一致。

    引擎需要它来做 §2.3.2 的一致性校验（声明 OURS 却拿到 owns_browser=False
    会导致漏登记 → 进程泄漏）。
    """
    extra = {"endpoint": "http://127.0.0.1:9222"} if name in ("docker", "attached") else {}
    resolved = Profiles.expand(EngineOptions(profile=name, **extra))

    assert resolved.policy is Profiles.get(name).policy
    assert resolved.policy.ownership is ownership
    assert resolved.policy.mutability is mutability
    assert resolved.policy.owns_browser is (ownership is Ownership.OURS)
    assert resolved.policy.lifecycle.close_browser is close_browser
    assert resolved.policy.lifecycle.cleanup_context is cleanup
    assert resolved.policy.lifecycle.single_worker is single
    assert resolved.policy.isolation.context == context_scope


def test_docker_and_attached_differ_only_where_the_design_says():
    """``docker`` 与 ``attached`` 的 ownership 相同、其余不同 —— 两维不能合并的证据。"""
    docker = Profiles.get("docker").policy
    attached = Profiles.get("attached").policy
    assert docker.ownership is attached.ownership
    assert docker.mutability is not attached.mutability
    assert docker.lifecycle.single_worker is False
    assert attached.lifecycle.single_worker is True


def test_expand_is_rejected_twice():
    """重复展开**被拒绝**，而不是把档位参数合并两遍。

    没有这个守卫时只能靠「args 里是不是已经含档位参数」来猜 —— 那是启发式，
    而合并后的 args 与使用者自己写的 args 在值上根本无法区分。
    """
    once = Profiles.expand(EngineOptions(profile="playwright"))
    with pytest.raises(ConfigError) as info:
        Profiles.expand(once)
    message = str(info.value)
    assert "展开过" in message
    assert "policy" in message


def test_stealth_uses_the_official_strategy_class(fake_backend):
    """``stealth`` 走 ``launch``（不是 cdp），因此复用 ``LocalLaunch`` —— 零新增策略代码。

    这是本设计与参考实现最大的分歧点：它是 Node 插件所以只能自己拉进程 + 连 CDP，
    我们有 Playwright，可以直接 launch（实测同驱动可并发 2 个实例）。
    """
    resolved = Profiles.expand(EngineOptions(profile="stealth"))
    assert resolved.strategy == "launch"
    assert resolved.browser == "chromium"
    assert resolved.policy.isolation.context == "per_worker"  # 与 launch 档位同一套隔离
    # 后端确实是 cloakbrowser（收益 100% 来自它的二进制，见 §3.2 四组对照）
    assert Profiles.get("stealth").backend == "cloakbrowser"
    assert isinstance(Backends.get("playwright"), PlaywrightBackend)
