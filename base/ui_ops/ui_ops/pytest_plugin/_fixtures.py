"""夹具阶梯与作用域装配：会话两级引擎复用、每用例一个 context、失败时序收尾。

作用域阶梯（05 篇第一节）——**隔离单元是 BrowserContext，不是 Browser**：

=====================  ================  ==================================================
fixture                作用域             持有什么
=====================  ================  ==================================================
``po_options``         session            解析后的配置（纯数据，不可变）
``po_engine``          session            Playwright 引擎 + Browser 进程（**一个会话一次**）
``scope`` / ``po_scope``  function        一个 BrowserContext + 初始页面 + 录制/取证
``po_current``         function           本用例生效的配置（已应用 ``@pytest.mark.po``）
=====================  ================  ==================================================

失败取证为什么能成立（05 篇第三节，pytest 的时序事实）：``pytest_runtest_makereport``
在 ``when == "call"`` 阶段被调用时，**fixture 的 teardown 还没跑**——
那一刻的取证动作在 :mod:`._reporting`，本模块只负责把「关之前 / 关之后」的时序分开。
"""

from __future__ import annotations

import logging
from typing import Any, Iterator, Optional

from ..engine.engine import Engine, prepare
from ..errors import ConfigError
from ..evidence.policies import ScopeRecording
from ..scope.scope import Scope
from ._engine import create_engine, stop_engine
from ._settings import (
    _LOG,
    _pytest,
    MARKER_NAME,
    PluginOptions,
    _fixture,
    engine_shape_mismatch,
    options_for_node,
    policy_of,
    resolve_options,
)
from ._stash import _ScopeHandles, _is_failed, _put
from ._xdist import _worker_id, worker_count

__all__ = [
    "po_options",
    "po_engine",
    "po_current",
    "scope",
    "po_scope",
    "_skip",
    "_open_scope",
    "_before_close",
    "_after_close",
    "_make_scope",
]


# ── 夹具 ────────────────────────────────────────────────────────────────────
@_fixture(scope="session")
def po_options(request: Any, tmp_path_factory: Any) -> PluginOptions:
    """会话级配置（默认 < ini < CLI，已 fork 成不可变对象）。

    产物目录的兜底：``--po-evidence-dir`` 没给时落到 pytest 自己的临时目录
    （``pytest-of-*/ui_ops-evidence*``）。这样 ``--po-trace=retain-on-failure``
    这个**默认值**不会往仓库里写垃圾，而产物路径又能在失败时被打印出来定位。
    """
    options = resolve_options(request.config)
    for note in options.matrix_warnings():
        logging.getLogger(_LOG).warning("开关组合提醒：%s", note)
    if not options.evidence_dir:
        options = options.fork(evidence_dir=str(tmp_path_factory.mktemp("ui_ops-evidence")))
    return options


@_fixture(scope="session")
def po_engine(request: Any, po_options: PluginOptions) -> Iterator[Optional[Engine]]:
    """**会话级**引擎：整个 pytest 会话（xdist 下每个 worker）只启动一次浏览器。

    这是 Phase 5 最直接的收益：冷启动开销从「每用例一次」降到「每会话一次」。
    隔离并没有因此变弱——Playwright 的隔离单元本来就是 ``BrowserContext``
    （cookies / localStorage / cache 都是 per-context），每用例一个 context 由
    ``scope`` 夹具保证。

    ``--po-isolated-browser`` 时本夹具产出 ``None``：退回旧行为，
    由 ``scope`` 自己为每个用例起一个引擎（进程级隔离，代价是启动开销）。
    """
    if po_options.isolated_browser:
        yield None
        return
    # 档位展开（配置错误）**在下面的跳过判定之外**：``ConfigError`` 有两种来源，
    # 必须分开对待 ——
    #
    # * ``pick_channel`` 报的「这台机器没有可用浏览器」是**环境**问题 → skip 是对的；
    # * ``Profiles.expand`` 报的「你让我用 stealth，但 cloakbrowser 没装」
    #   是**配置**问题 → 必须报错。
    #
    # 合并处理过一次的后果是：``--po-profile=stealth`` 在没装可选依赖的机器上
    # 变成「7 passed, 3 skipped」的全绿 —— 档位名义上生效、实际整个没用上，
    # 正是本包要消灭的那类静默失效。
    #
    # ``_worker_id()`` 在这里传进去：``docker`` 档位的 ``endpoint=per_worker``
    # 要靠它把基准端点偏移到本 worker 的端口（07 §5.5 / §七 步骤 7，即 G2）。
    #
    # 阶段4.2 起展开的**编排**收进引擎（``Engine.start`` 自动 ``prepare``），
    # 但本夹具仍然**提前**走一次 :func:`~ui_ops.engine.engine.prepare`——
    # 这不是重排展开链，而是保住下面这段注释描述的纪律：装配期配置错误
    # （缺 ``requires``、档位要的二进制没装、屏幕组合矛盾）必须在
    # ``try/except ConfigError → skip`` 的**包装之外**硬失败
    # （pick_channel 报的「这台机器没有浏览器」才是环境问题，才轮到 skip）。
    resolved = prepare(po_options.engine_options(worker=_worker_id()))

    # 单 worker 约束由 **Policy** 决定，不比较档位名（07 §5.4）：
    # ``attached`` 接管的是使用者的浏览器，那东西只有一个，四路并发必然互相踩。
    policy = policy_of(resolved)
    if policy is not None and policy.lifecycle.single_worker:
        workers = worker_count(request.config)
        if workers > 1:
            # 报错而不自动降级为单 worker：静默降级会让使用者以为自己在跑并发，
            # 实际是串行 —— 那比报错更糟。
            raise ConfigError(
                f"档位 {po_options.profile!r} 只能单 worker 运行"
                f"（它接管的浏览器是共享的外部资源，多 worker 并发接管必然互相踩），"
                f"但本次会话有 {workers} 个 worker；请去掉 -n 或把它设为 1"
            )

    try:
        engine = create_engine(po_options)
    except ConfigError as exc:
        _skip(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 环境问题一律 skip，不伪装成代码缺陷
        _skip(f"浏览器探测通过（channel={po_options.channel}），但进程内启动失败：{type(exc).__name__}: {exc}")
        return
    try:
        yield engine
    finally:
        stop_engine(engine, po_options)


def _skip(reason: str) -> None:
    """没有可用浏览器时 **skip**（而不是 fail）——环境缺失不是代码缺陷。"""
    if _pytest is None:  # pragma: no cover - 防御：非 pytest 环境下不会走到这里
        raise ConfigError(reason)
    _pytest.skip(reason)


@_fixture
def po_current(request: Any, po_options: PluginOptions) -> PluginOptions:
    """**本用例**生效的配置（会话配置 + ``@pytest.mark.po(...)`` 覆盖）。

    单独成一个夹具而不是藏在 ``scope`` 里，是为了让「标记有没有生效」这件事
    可以被用例直接断言（``tests/test_pytest_plugin.py`` 的清单第 8 条）。
    """
    options = options_for_node(po_options, request.node)
    mismatch = engine_shape_mismatch(po_options, options)
    if mismatch and not options.isolated_browser:
        logging.getLogger(_LOG).warning(
            "@pytest.mark.%s 覆盖了 %s，但会话级引擎已经启动，这些项不会生效；"
            "要按用例改变浏览器请加 --po-isolated-browser",
            MARKER_NAME,
            list(mismatch),
        )
    return options


def _open_scope(engine: Engine, options: PluginOptions, *, test_id: str, worker: str) -> Scope:
    """建一个作用域（新 context + 初始页；video 是 context 的创建选项，逐用例传）。

    随手把**报告后端**接上（阶段 1b）：``report=allure`` 时经
    :func:`~ui_ops.evidence.adapters.allure.create_reporter` 挑后端——
    装了 allure 用 AllureReporter，没装**自动降级** NullReporter（既有行为，调用方无需 try/except）；
    ``report=off`` 显式要空实现（维持接通前的现状）。

    **必须在这里做、且在 ``ScopeRecording`` 构造之前**：录制器的证据附件走
    「作用域上的那一个」后端（``ScopeRecording.__init__`` 读 ``scope.reporter``），
    后接上的话失败证据会写进上一刻还是空的 NullReporter——静默丢证据。

    工厂**经包命名空间在调用时取值**（而不是导入期钉死在本模块的名字上）：
    替换 ``ui_ops.pytest_plugin.create_reporter`` 是报告链路端到端测试的公开接缝
    （``tests/test_pytest_plugin.py`` 的替身靠它观察 fail / 附件是否进后端）。
    局部导入没有环：调用发生时包早已完成初始化。
    """
    from ui_ops import pytest_plugin as plugin  # noqa: PLC0415 - 见上：调用时取值

    active = Scope.open(
        engine,
        identity=options.identity,
        **dict(options.context_overrides(test_id=test_id, worker=worker)),
    )
    return active.set_reporter(plugin.create_reporter(prefer_allure=options.report == "allure"))


def _before_close(active: Any, recording: Optional[ScopeRecording], options: PluginOptions, *, failed: bool) -> None:
    """**关闭 context 之前**该做的事（此刻页面还活着）。

    顺序有讲究：先按策略关多余标签（否则它们会挡住后续动作的「当前页」），
    再处理软断言，最后是 ``screenshot=always`` 的补拍与 **trace 收尾**。

    为什么 trace 必须在这里停：``tracing.stop()`` 是一次协议往返，
    context 一关就调不动了（Playwright 抛 ``Target page, context or browser has been closed``），
    失败用例的 trace 会**静默丢失**。Phase 5 第一版把 trace 收尾放在关闭之后，
    真浏览器演示当场报了 warning——这条顺序是实测出来的，不是推出来的。
    """
    if options.close_extra_tabs:
        try:
            active.close_others()
        except Exception as exc:  # noqa: BLE001 - 清理是尽力而为
            logging.getLogger(_LOG).warning("关闭多余标签失败（已忽略）：%s", exc)
    if failed:
        # 软断言的两个出口（``SoftAssertions`` 的 docstring）：
        # 用例**已经失败**时只报告、不抛——否则 teardown error 会和原始失败并列，
        # 把真正要查的那条挤到报告的第二行。这里先报告再清账，
        # 于是 ``Scope.__exit__`` 里的 ``raise_if_any`` 不会再抛第二次。
        try:
            active.soft.report(active.reporter)
            active.soft.clear()
        except Exception as exc:  # noqa: BLE001 - 报告是附加价值
            logging.getLogger(_LOG).warning("汇总软断言失败（已忽略）：%s", exc)
    if recording is None:
        return
    if options.policies.takes_screenshot(failed=failed):
        recording.screenshot_now()
    try:
        recording.stop_trace(failed=failed)
    except Exception as exc:  # noqa: BLE001 - 见 ScopeRecording 的类文档
        logging.getLogger(_LOG).warning("trace 收尾失败（已忽略）：%s", exc)


def _after_close(recording: Optional[ScopeRecording], *, failed: bool) -> None:
    """**关闭 context 之后**的收尾（视频在关闭时才写完，所以顺序不能颠倒）。"""
    if recording is None:
        return
    try:
        recording.collect_video(failed=failed)
    except Exception as exc:  # noqa: BLE001 - 见 ScopeRecording 的类文档
        logging.getLogger(_LOG).warning("录制收尾失败（已忽略）：%s", exc)


def _make_scope(engine: Optional[Engine], options: PluginOptions, request: Any) -> Iterator[Any]:
    """``scope`` 夹具的主体（抽成生成器是为了让两个夹具名共用同一份实现）。"""
    if engine is None:
        raise ConfigError(
            "scope 夹具需要一个引擎：--po-isolated-browser 时由本夹具自行创建，"
            "其余情况应由 po_engine 提供。若你替换了 po_engine，请一并替换 scope。"
        )
    item = request.node
    test_id = str(getattr(item, "nodeid", "") or "")
    worker = _worker_id()
    failed = False
    recording: Optional[ScopeRecording] = None

    with _open_scope(engine, options, test_id=test_id, worker=worker) as active:
        recording = ScopeRecording(active, options.policies, test_id=test_id, worker=worker)
        recording.start()
        _put(item, _ScopeHandles(scope=active, recording=recording, options=options))
        try:
            yield active
        finally:
            # 走到这里说明用例已经跑完（正常或异常）：pytest 的 yield 夹具**看不到**
            # 用例体的异常，成败必须由报告钩子在 call 阶段记下来。
            failed = _is_failed(item)
            _before_close(active, recording, options, failed=failed)
    # ``with`` 退出即 ``Scope.__exit__``：关 context（视频在这一刻写完）+ 按需汇总软断言
    _after_close(recording, failed=failed)


@_fixture
def scope(request: Any, po_engine: Optional[Engine], po_options: PluginOptions) -> Iterator[Any]:
    """**每用例一个作用域**：一个 BrowserContext + 一个初始页面（function 作用域）。

    三件事一起保证「异常路径也释放干净」：

    1. ``with Scope.open(engine) as scope`` —— 释放走 ``Scope.__exit__``，
       页面 → context 逆序关闭，用例不需要写任何 ``finally``；
    2. ``--po-isolated-browser`` 时本夹具自己建引擎，并在 ``finally`` 里关掉它；
    3. 录制与取证是**尽力而为**的：它们出错只记 warning，绝不打断释放链
       （``tests/test_evidence_runtime.py`` 清单第 25 条）。

    与项目 conftest 的共存规则（phase-5 文档第一节）：pytest 的夹具解析**就近优先**，
    因此项目 conftest 里同名的 ``scope`` 会盖住本夹具——旧用例继续用旧夹具，
    新迁移的用例用本夹具（或显式用 :func:`po_scope`），两者不会互相打架。
    """
    options = options_for_node(po_options, request.node)
    temporary = None
    engine = po_engine
    if options.isolated_browser:
        temporary = create_engine(options)
        engine = temporary
    try:
        yield from _make_scope(engine, options, request)
    finally:
        stop_engine(temporary, options)


@_fixture
def po_scope(request: Any, po_engine: Optional[Engine], po_options: PluginOptions) -> Iterator[Any]:
    """``scope`` 的**别名**，供并行迁移期使用。

    用途只有一个：项目 conftest 里已经存在一个旧 ``scope`` 夹具时（它仍然服务未迁移的
    POM 与用例），新迁移的用例可以写 ``po_scope`` 明确取**新框架**的那一个，
    从而遵守「同一个用例文件内不混用两个夹具」的规则。
    两种名字拿到的是**同一套实现**，不是两套语义。
    """
    options = options_for_node(po_options, request.node)
    temporary = None
    engine = po_engine
    if options.isolated_browser:
        temporary = create_engine(options)
        engine = temporary
    try:
        yield from _make_scope(engine, options, request)
    finally:
        stop_engine(temporary, options)
