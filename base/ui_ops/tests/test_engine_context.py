"""Phase 2 回归测试 19 + 能力挂载点：视频产物在关闭后可读、tracing / CDP 可挂载。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单第 19 条
``test_context_video_artifacts_after_close``，以及任务 2.6 的「能力挂载点」验收。

决策 8 的三件套归属：tracing 是 context 上的**能力**、video 是 context 的**创建选项 + 产物**、
screenshot 是 page 上的**操作**。这里验证前两件在引擎层的形态，
「何时录、何时截」由证据层决定（Phase 4），本阶段不涉及。
"""

from __future__ import annotations

import functools
import inspect
import time
from pathlib import Path

import pytest

from _doubles import FakeContext, FakePage, FakeVideo
from ui_ops.engine.capabilities import CdpSession, Tracing
from ui_ops.engine.context import Context
from ui_ops.engine.stack import ResourceStack
from ui_ops.errors import EngineError
from ui_ops.scope.scope import Scope


def test_context_public_surface_is_frozen():
    """★ Context 公共面快照：公开方法/属性清单**逐字钉住**。

    这是阶段3.2 拆分（从 context.py 抽出 NetworkRing / EventHub 协作对象）的前提契约：
    重构只允许动**方法体**（改为薄委托），公开面多一个、少一个、改名、
    property 与 method 互换都当场变红——调用方（scope / ui / verify / 插件）
    看到的接口必须一个字都不变。
    """
    snapshot: list[str] = []
    for name in sorted(dir(Context)):
        if name.startswith("_"):
            continue
        attr = inspect.getattr_static(Context, name)
        if isinstance(attr, (property, functools.cached_property)):
            kind = "property"
        elif isinstance(attr, (staticmethod, classmethod)) or callable(attr):
            kind = "method"
        else:
            kind = "classvar"
        snapshot.append(f"{name}:{kind}")

    assert tuple(snapshot) == (
        "adopt:method",
        "alive_pages:method",
        "bind_scope:method",
        "borrowed:property",
        "cdp_session:method",
        "clock:property",
        "close:method",
        "expect:method",
        "expect_page:method",
        "is_closed:property",
        "known_pages:property",
        "listener_count:property",
        "network_log:property",
        "new_page:method",
        "on:method",
        "owner:property",
        "pages:property",
        "pump:method",
        "raw:property",
        "record_network:method",
        "recording_network:property",
        "response_waiter:method",
        "scope:property",
        "timeouts:property",
        "tracing:property",
        "unbind_scope:method",
        "video_artifacts:method",
    )


def _fake_context(**kwargs: object) -> tuple[Context, object]:
    """替身 context + 一个已收养的页面。"""
    stack = ResourceStack()
    raw = FakeContext()
    context = Context(raw, stack=stack, owner="scope#1", **kwargs)  # type: ignore[arg-type]
    return context, context.adopt(raw.new_page())


def test_context_video_artifacts_after_close(tmp_path):
    """视频产物**关闭后可读**；文件尚不存在时不返回路径（引擎保证关闭时才写完）。

    替身路径同样是真实文件：``video_artifacts()`` 返回**存在**的文件，
    因此「关闭前文件还没写完」这件事在替身上也是可断言的。
    """
    context, page = _fake_context()
    video_file = tmp_path / "recording.webm"
    page.raw.video = FakeVideo(str(video_file))  # type: ignore[attr-defined]

    assert context.video_artifacts() == (), "关闭前文件还没写完 → 不该返回不存在的路径"

    context.close()
    video_file.write_bytes(b"webm-bytes")  # 引擎在 context 关闭时才把视频写完

    assert context.video_artifacts() == (str(video_file),)
    assert Path(context.video_artifacts()[0]).exists()

    # 没开录制的页面：返回空（而不是报错或返回 None）
    plain, _ = _fake_context()
    plain.close()
    assert plain.video_artifacts() == ()

    # 单页取不到视频路径不影响其余页面
    broken, broken_page = _fake_context()
    broken_page.raw.video = FakeVideo(str(video_file))  # type: ignore[attr-defined]
    broken_page.raw.video.path_error = RuntimeError("引擎拿不到路径")  # type: ignore[attr-defined]
    broken.close()
    assert broken.video_artifacts() == ()


def test_real_video_artifacts_after_close(engine, site_url, tmp_path):
    """真实浏览器：``record_video_dir`` 打开录制，关闭 context 后拿到真实视频文件。

    ⚠️ 录像需要引擎自带的 ``ffmpeg``。Phase 2 时本机**没有**（1.48 要 ``ffmpeg-1010``），
    因此这里在缺失时**明确 skip** 并打印原因，而不是偷偷把断言降级成「跑过就算」。
    **2026-09-14 升级到 1.62 后 ``ffmpeg-1011`` 已就位，本用例已真实运行**（不再 skip）；
    skip 分支保留，因为别的机器上仍可能缺。
    """
    try:
        context = engine.new_context(record_video_dir=str(tmp_path))
        page = context.new_page()
    except EngineError as error:
        if "ffmpeg" in str(error).lower():
            pytest.skip(f"本机缺少引擎自带的 ffmpeg，真实录像无法验证（不允许下载依赖）：{error}")
        raise
    page.goto(f"{site_url}/slice.html")
    page.raw.evaluate("() => document.title")  # noqa: SLF001 - 让页面真的渲染出内容

    assert context.video_artifacts() == (), "关闭前视频还没落盘"

    context.close()
    videos = context.video_artifacts()
    assert len(videos) == 1, f"应当恰好产出一个视频，实际 {videos}"
    assert Path(videos[0]).exists()
    assert videos[0].endswith(".webm")

    # 未开录制的 context：返回空，且不报错
    plain = engine.new_context()
    plain.new_page().goto(f"{site_url}/slice.html")
    plain.close()
    assert plain.video_artifacts() == ()


def test_real_context_capability_mounts(engine, site_url, tmp_path):
    """真实浏览器：tracing 与 CDP 会话都能挂载、能出产物、能关闭。"""
    with Scope.open(engine, base_url=site_url) as scope:
        context = scope.context

        tracing = context.tracing
        assert isinstance(tracing, Tracing)
        assert tracing.active is False
        tracing.start(snapshots=True)
        assert tracing.active is True

        trace_path = str(tmp_path / "trace.zip")
        assert tracing.stop(trace_path) == trace_path
        assert tracing.active is False
        assert Path(trace_path).exists(), "tracing 应当产出真实文件"

        with context.cdp_session() as cdp:
            assert isinstance(cdp, CdpSession)
            version = cdp.send("Browser.getVersion")
            assert "product" in version, f"CDP 命令应当返回引擎数据，实际 {version}"
        assert cdp.detached is True


def test_unclosed_cdp_session_is_detached_on_context_close(caplog):
    """能力对象不代管：调用方没关的 CDP 会话由 context 兜底 detach 并告警。"""
    import logging

    context, _ = _fake_context()
    session = context.cdp_session()
    assert session.detached is False

    with caplog.at_level(logging.WARNING, logger="ui_ops.engine.context"):
        context.close()

    assert session.detached is True
    assert any("CDP 会话" in record.message for record in caplog.records)
    # 已经自己关掉的会话不会触发告警
    caplog.clear()
    other, _ = _fake_context()
    other.cdp_session().detach()
    with caplog.at_level(logging.WARNING, logger="ui_ops.engine.context"):
        other.close()
    assert not caplog.records


def test_cdp_session_requires_explicit_page_when_ambiguous():
    """CDP 会话同样遵守「引擎不猜当前页」：多页面时必须显式点名。"""
    from ui_ops.errors import EngineError

    context, first = _fake_context()
    context.adopt(context.raw.open_page(url="http://127.0.0.1/second"))  # type: ignore[attr-defined]

    with pytest.raises(EngineError) as info:
        context.cdp_session()
    assert "显式指定 page" in str(info.value)

    session = context.cdp_session(page=first)
    assert session.detached is False

    # 关闭后的 context 上做任何事都要明确报错
    context.close()
    with pytest.raises(EngineError):
        context.cdp_session(page=first)


def test_context_rejects_tracing_when_engine_lacks_it():
    """引擎对象没有 tracing 能力时报明确错误，而不是 AttributeError。"""
    from ui_ops.errors import EngineError

    class NoTracing:
        """没有 tracing 属性的引擎对象替身。"""

        pages: list = []

        def close(self) -> None:
            """关闭。"""

    context = Context(NoTracing(), stack=ResourceStack(), owner="scope#1")
    with pytest.raises(EngineError) as info:
        _ = context.tracing
    assert "tracing" in str(info.value)


# ── Clock（时间控制）：替身验守卫、真浏览器验效果 ────────────────────────────
def test_clock_is_refused_when_the_policy_disallows_it():
    """★ 守卫在**引擎层**生效：Policy 禁用 clock 的 context 上取 ``clock`` 直接抛。

    阶段4.4 起判定由 ``ProfilePolicy.clock_allowed`` 持有（``Engine`` 建 Context 时
    传入 ``allow_clock=``），不再按后端名字判断。放在这里而不是只测 ``Clock`` 构造，
    是因为**真正要守的是「绕不过去」**：即便有人绕开 ``Scope`` 直接用引擎能力，
    也照样被拒。
    """
    from ui_ops.errors import ConfigError

    context, _ = _fake_context(allow_clock=False)
    with pytest.raises(ConfigError) as info:
        _ = context.clock
    assert "反检测" in str(info.value)

    # 默认（未禁用）照常可用（守卫不能变成假报警）
    plain, _ = _fake_context()
    assert plain.clock.installed is False


def test_stealth_profile_policy_disallows_clock():
    """★ 阶段4.4：``stealth`` 档位的 Policy 禁用 clock——``scope.clock`` 直接 ``ConfigError``。

    stealth 的策略是 ``replace(_SELF_HOSTED, clock_allowed=False)`` 的**独立实例**：
    playwright / system 共享的 ``_SELF_HOSTED`` 不受影响（时钟照常可用）。
    拒绝消息保留实测理由（``probes/_probe_clock_stealth.py``：Clock 会让六个
    时间 API 失去原生实现，正是反爬指纹的经典检查项）。
    """
    from _doubles import CallLog, FakeContext
    from ui_ops.engine.context import Context
    from ui_ops.engine.profile import Profiles
    from ui_ops.engine.stack import ResourceStack
    from ui_ops.scope.scope import Scope
    from ui_ops.errors import ConfigError

    # Policy 层：stealth 禁用，playwright / system 共享实例不受影响
    assert Profiles.get("stealth").policy.clock_allowed is False
    assert Profiles.get("playwright").policy.clock_allowed is True
    assert Profiles.get("system").policy.clock_allowed is True
    assert Profiles.get("playwright").policy is Profiles.get("system").policy, (
        "共享实例没有被 stealth 的 replace 复制污染"
    )

    # 按 stealth 的 Policy 判定建出来的 context（Engine 的真实传参路径）：
    policy = Profiles.get("stealth").policy
    context = Context(
        FakeContext(log=CallLog()),
        stack=ResourceStack(),
        owner="scope#stealth",
        allow_clock=policy.clock_allowed,
    )
    scope = Scope(context)
    with pytest.raises(ConfigError) as info:
        _ = scope.clock
    assert "反检测" in str(info.value)
    assert "_probe_clock_stealth.py" in str(info.value), "消息保留实测理由"

    # playwright 档位（clock_allowed=True 的同一判定路径）正常
    playwright_context = Context(
        FakeContext(log=CallLog()),
        stack=ResourceStack(),
        owner="scope#playwright",
        allow_clock=Profiles.get("playwright").policy.clock_allowed,
    )
    assert Scope(playwright_context).clock.installed is False


def test_clock_refused_even_when_backend_is_unknown():
    """★ 堵漏：``clock_allowed=False`` + ``backend=""`` 的组合**照样拒绝**。

    旧实现按 ``backend == "cloakbrowser"`` 判断——漏传 backend（空串）时守卫
    静默放行，反检测约束形同虚设。判定改由 Policy 持有后，与后端信息无关。
    """
    from ui_ops.errors import ConfigError

    context, _ = _fake_context(backend="", allow_clock=False)
    with pytest.raises(ConfigError) as info:
        _ = context.clock
    assert "反检测" in str(info.value)


def test_real_clock_advances_the_page_clock(engine):
    """真实浏览器：``install`` + ``fast_forward`` **真的**推进了页面时钟。

    这是「确定性替代 ``pause``」那条纪律的功能证据 ——
    对时钟的控制如果只是转发成功而没有实际效果，用例会以「什么都没发生」的样子跑下去。
    """
    import datetime

    context = engine.new_context()
    try:
        page = context.adopt(context.raw.new_page())
        clock = context.clock

        start = datetime.datetime(2026, 1, 1, 10, 0, 0)
        clock.install(time=start)
        assert clock.installed is True

        first = page.raw.evaluate("() => Date.now()")
        # naive datetime 按**本地时间**解释（与 Playwright 一致），所以这里也用 .timestamp()
        expected_start = int(start.timestamp() * 1000)
        assert abs(first - expected_start) < 2000, (first, expected_start)

        clock.fast_forward("30:00")
        after = page.raw.evaluate("() => Date.now()")
        assert abs(after - (expected_start + 30 * 60 * 1000)) < 2000, (
            f"快进 30 分钟后应当是 {expected_start + 1800000}，实际 {after}"
        )

        clock.resume()
        assert clock.installed is False
        # 恢复后页面时钟应当**继续走**。
        #
        # ⚠️ 不要把它写成「resume 之后的取值 > resume 之前的取值」——那个比较的分辨率是毫秒，
        # 而两次采样之间只隔一次协议往返，先后关系并不被保证。此前这条断言偶发失败正是这个原因
        # （真实浏览器 + 全量负载下，`after` 采到 t+20ms、resume 后采到 t+3ms 就会假红）。
        # 正确的断言是：**隔一段真实时间再采一次，它必须变大**——这才是在验证「时钟在走」。
        resumed_first = page.raw.evaluate("() => Date.now()")
        time.sleep(0.2)
        resumed_second = page.raw.evaluate("() => Date.now()")
        assert resumed_second > resumed_first, (
            f"resume 后页面时钟应当继续走，实际 {resumed_first} → {resumed_second}"
        )
    finally:
        context.close()


# ══════════════════════════════════════════════════════════════════════════
# 阶段2：(b) _handles 剪除 + (d) known_pages 只读登记表
# ══════════════════════════════════════════════════════════════════════════
class _SpyClosedPage(FakePage):
    """统计 ``is_closed`` 被查询次数的替身页（结构性验证「剪除后不再扫死页」）。"""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.closed_checks = 0

    def is_closed(self) -> bool:  # noqa: D102 - 见类文档
        self.closed_checks += 1
        return True


def _owned_page_handles(context: Context, owner: str = "scope#1") -> int:
    """栈里登记在指定 owner 名下的 PageHandle 数（记账断言用）。"""
    return sum(1 for entry_owner, kind in context._stack.entries if kind == "PageHandle" and entry_owner == owner)  # noqa: SLF001


def test_pump_prunes_dead_pages_and_releases_stack():
    """★ pump 剪除已关闭的收养页，并同步释放资源栈登记（「登记即拥有」的另一半）。

    浏览器侧关掉的页面不经过 ``PageHandle.close``（那里会自己 release），
    剪除前它们会一直留在 ``_handles`` 与栈里。本用例用「raw.close() 绕开框架关闭路径」
    复刻这一情形。
    """
    context, alive = _fake_context()
    doomed = context.adopt(context.raw.open_page(url="http://127.0.0.1/second"))  # type: ignore[attr-defined]
    assert _owned_page_handles(context) == 2
    assert context.known_pages == [alive, doomed], "剪除前：dead 页仍在登记表（known_pages 如实反映）"

    doomed.raw.close()  # 浏览器侧关页：不走 PageHandle.close，栈不会自己释放

    assert context.pump() is True, "存活页撑起一次真实往返"
    assert context.known_pages == [alive], "已关闭的收养页被 pump 剪除"
    assert _owned_page_handles(context) == 1, "资源栈记账同步释放"


def test_pump_no_longer_touches_pruned_dead_pages():
    """★ 剪除后 pump 不再被死页拖累：第二次 pump 对死页的 ``is_closed`` 查询为 0。

    「耗时不随死页数增长」的结构性保证——死页从登记表消失后，
    后续 pump 一次都不碰它们（比计时断言更确定，不受 CI 负载抖动影响）。
    """
    context = Context(FakeContext(), stack=ResourceStack(), owner="scope#1")
    pages = [_SpyClosedPage(name=f"dead{index}") for index in range(500)]  # type: ignore[misc]
    for page in pages:
        context.adopt(page)  # type: ignore[arg-type]

    assert len(context.known_pages) == 500

    for page in pages:
        page.closed_checks = 0  # 收养期的 is_closed 查询不计入；只考察 pump 阶段

    context.pump()
    assert len(context.known_pages) == 0, "pump 入口剪除全部死页"
    first_total = sum(page.closed_checks for page in pages)
    assert first_total == 500, "每个死页在剪除时被判一次 is_closed"

    context.pump()
    second_total = sum(page.closed_checks for page in pages) - first_total
    assert second_total == 0, "剪除后 pump 不再触碰任何死页"
    assert _owned_page_handles(context) == 0, "栈记账无残留"


def test_raw_close_event_prunes_page_eagerly():
    """★ 浏览器侧关页（原生 close 事件）**当场**剪除并同步记账，不必等下一次 pump。"""
    context, initial = _fake_context()
    victim = context.adopt(context.raw.open_page(url="http://127.0.0.1/third"))  # type: ignore[attr-defined]
    assert _owned_page_handles(context) == 2

    victim.raw.emit("close")  # 真实引擎在页面被（任何一方）关闭时派发 close 事件

    assert context.known_pages == [initial], "close 事件路径当场剪除"
    assert _owned_page_handles(context) == 1, "栈记账同步释放"


def test_page_close_then_pump_does_not_double_release():
    """框架自己关的页（close 已 release）再被 pump 剪除：幂等，无异常、无残留。"""
    context, _ = _fake_context()
    extra = context.new_page()
    extra.close()
    assert _owned_page_handles(context) == 1, "PageHandle.close 已经自己释放"

    context.pump()
    assert len(context.known_pages) == 1, "已关闭的页被剪除（幂等，不重复释放）"
    assert _owned_page_handles(context) == 1, "栈里只剩初始存活页"


def test_known_pages_reads_registry_without_side_effects():
    """★ known_pages：只读登记表——不收养、不触发引擎往返；pages 读取则有副作用。"""
    raw = FakeContext()
    stack = ResourceStack()
    context = Context(raw, stack=stack, owner="scope#1")
    page = context.adopt(raw.new_page())
    raw.defer_page(url="http://127.0.0.1/pending")  # 浏览器开了新页，但事件还没派发

    pumps_before = raw.pumps
    known = context.known_pages
    assert known == [page]
    assert raw.pumps == pumps_before, "known_pages 不触发任何引擎往返"
    assert len(raw.pages) == 1, "known_pages 不收养新页"

    snapshot = context.known_pages
    snapshot.clear()
    assert len(context.known_pages) == 1, "返回的是快照副本，外部改动不影响登记表"

    # 对照：pages 读取有副作用（收养引擎缓存里已派发的页）
    context.pump()  # FakePage.title() 会推进 raw 的事件派发，pending 页进入 raw.pages
    assert len(context.pages) == 2, "pages 读取触发收养"
    assert len(context.known_pages) == 2
