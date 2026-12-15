"""Phase 5 清单第 16~25 条：取证与录制的**运行期**语义。

这一组守护的是 ``doc/tasks/phase-5-pytest-plugin.md`` 第四节「证据运行期」那张表，
以及 ``base/ui_ops/PHASE4_FINDINGS.md`` 里明确推迟给本阶段的两项
（用例体非断言异常的自动取证、``when == "call"`` 取证钩子）。

三类执行方式与 ``test_pytest_plugin.py`` 一致；绝大多数用**隔离会话 + 替身驱动**，
因为这一组要断言的是「在什么时刻、对哪一页、留下什么产物」——
这些判据在替身上是完全确定的，在真浏览器上反而要靠时序去赌。
替身唯一的缺口（截图是真图）由 :func:`test_real_browser_capture_end_to_end` 补上。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from _plugin_support import PACKAGE_DIR, Session, browser_unavailable

from ui_ops.evidence.policies import EvidencePolicies, ScopeRecording
from ui_ops.evidence.reporter import (
    MIME_TEXT,
    MIME_WEBM,
    MIME_ZIP,
    MemoryReporter,
)

#: 内层会话里记「ScopeRecording 这一轮留下了什么」的补丁。
#: 打在**子进程**里，因此不会污染外层 248 条回归网。
#:
#: 注意这里包的是 ``stop_trace`` / ``collect_video`` 两个**分开的**方法，
#: 不是 ``finish``：插件的夹具 teardown 天然分成「关 context 之前 / 之后」两段，
#: trace 必须在关之前停、视频必须在关之后读（详见 ``evidence/policies.py`` 的说明）。
#: 统计按 test_id **合并**成一条，外层断言仍按「每个用例一条记录」来写。
_RECORDING_PATCH = '''
from ui_ops.evidence import policies as _policies

_ORIGINAL_STOP_TRACE = _policies.ScopeRecording.stop_trace
_ORIGINAL_COLLECT_VIDEO = _policies.ScopeRecording.collect_video
_ORIGINAL_CAPTURE = _policies.ScopeRecording.capture


def _entry_for(self, failed):
    store = STATS.setdefault("recordings", [])
    for item in store:
        if item["test_id"] == self.test_id:
            item["failed"] = bool(failed)
            return item
    item = {
        "test_id": self.test_id,
        "failed": bool(failed),
        "kept": [],
        "trace": None,
        "videos": [],
        "screenshots": [],
    }
    store.append(item)
    return item


def _recording_stop_trace(self, *, failed):
    kept = _ORIGINAL_STOP_TRACE(self, failed=failed)
    entry = _entry_for(self, failed)
    entry["kept"].extend(kept)
    if self.trace_path is not None:
        entry["trace"] = self.trace_path
    return kept


def _recording_collect_video(self, *, failed):
    kept = _ORIGINAL_COLLECT_VIDEO(self, failed=failed)
    entry = _entry_for(self, failed)
    entry["kept"].extend(kept)
    entry["videos"] = list(self.videos)
    entry["screenshots"] = list(self.screenshots)
    return kept


def _recording_capture(self, **kwargs):
    bundle = _ORIGINAL_CAPTURE(self, **kwargs)
    STATS.setdefault("captures", []).append(
        {
            "test_id": self.test_id,
            "reason": kwargs.get("reason"),
            "page": None if bundle is None or bundle.page is None else bundle.page.url,
            "tabs": [] if bundle is None or bundle.page is None else list(bundle.page.tabs),
            "has_screenshot": bool(bundle is not None and bundle.screenshot),
            "warnings": [] if bundle is None else list(bundle.warnings),
        }
    )
    return bundle


_policies.ScopeRecording.stop_trace = _recording_stop_trace
_policies.ScopeRecording.collect_video = _recording_collect_video
_policies.ScopeRecording.capture = _recording_capture
'''

#: 内层会话里记「call 阶段的取证时刻，context 还活着吗、证据在不在」的钩子。
#: ``tryfirst=True`` 让它成为**最外层**的包装器：后置代码最后执行，
#: 于是它看到的是插件取证**之后**的状态。若顺序不如预期，这一条会**报错而不是静默通过**
#: （``evidence_present`` 会是 False）——测试自己是它自己的哨兵。
_CALL_PHASE_PROBE = '''
import pytest


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return
    from ui_ops.pytest_plugin import get_evidence

    bundle = get_evidence(item)
    active = item.funcargs.get("scope")
    STATS["call_phase"] = {
        "failed": bool(report.failed),
        "evidence_present": bundle is not None,
        "context_open": active is not None and not active.context.is_closed,
        "captured_url": None if bundle is None or bundle.page is None else bundle.page.url,
    }
'''


def _evidence_files(session: Session):
    """产物目录里全部 ``evidence.json``（按路径排序）。"""
    return session.artifacts_of(suffix="evidence.json")


def _load(paths):
    """把若干证据 JSON 读成 ``{文件路径: 字典}``。"""
    return {str(path): json.loads(path.read_text(encoding="utf-8")) for path in paths}


# ── 清单 16：取证发生在 call 阶段（teardown 之前） ───────────────────────────
def test_capture_happens_at_call_phase(pytester):
    """清单 16：取证在 **fixture teardown 之前**——这是「失败当场取证」的全部依据。

    三件事一起断言，缺一不可：

    1. ``when == "call"`` 的那一刻，**证据已经产生了**（钩子真的在报告阶段跑了）；
    2. 同一刻**context 还活着**（``is_closed`` 为假）——所以截得到图、读得到 DOM；
    3. 证据里的 URL 就是失败时那一页的 URL（不是事后补的 ``about:blank``）。
    """
    session = Session(pytester, name="call-phase").add(test_fail='''
def test_ok(scope):
    assert scope.alive_pages


def test_fail(scope):
    scope.page.goto("http://probe.test/at-failure")
    assert False, "故意失败"
''')
    session.conftest(_CALL_PHASE_PROBE)
    result = session.run()
    result.assert_outcomes(passed=1, failed=1)

    probe = session.stats()["call_phase"]
    assert probe["failed"] is True
    assert probe["evidence_present"] is True, "报告钩子必须在 call 阶段就把证据采下来"
    assert probe["context_open"] is True, "取证时 context 必须还活着（teardown 还没跑）"
    assert probe["captured_url"] == "http://probe.test/at-failure"

    # 落盘的证据包里有截图与 DOM——只有 context 活着才采得到
    bundles = _load(_evidence_files(session))
    assert len(bundles) == 1, f"只该有失败用例的取证，实际 {list(bundles)}"
    (bundle,) = bundles.values()
    assert bundle["reason"].startswith("用例失败")
    assert bundle["page"]["url"] == "http://probe.test/at-failure"
    assert "故意失败" in bundle["message"]
    assert bundle["screenshot_bytes"] > 0, "context 还活着时必须采得到截图"
    assert bundle["dom_chars"] > 0, "context 还活着时必须采得到 DOM"


# ── 清单 17 / 21：证据取自**失败那一页** ────────────────────────────────────
_MULTI_TAB_CASE = '''
def test_fails_on_first_tab(scope):
    first = scope.page
    first.goto("http://first.test/")
    scope.new_page()
    scope.page.goto("http://second.test/")     # 第二个标签成为活动页
    scope.activate(0)                          # 再切回第一个
    assert scope.page is first
    assert len(scope.alive_pages) == 2
    assert False, "在第一个标签上失败"
'''


def test_evidence_uses_active_page_at_failure(pytester):
    """清单 17：用失败时的**活动页**，而不是 ``alive_pages[-1]``。

    构造了一个能把两者区分开的多标签场景：``alive_pages`` 里最后一个是第二个标签
    （URL ``http://second.test/``），而失败发生在被切回来的第一个标签上
    （``http://first.test/``）。旧包的钩子取 ``context.pages[-1]``，在这里必然取错。
    """
    session = Session(pytester, name="multi-tab").add(test_multi_tab=_MULTI_TAB_CASE)
    session.conftest(_RECORDING_PATCH)
    result = session.run()
    result.assert_outcomes(failed=1)

    (capture,) = session.stats()["captures"]
    assert capture["page"] == "http://first.test/", f"证据必须取自失败页，实际 {capture['page']}"
    assert capture["tabs"] == ["http://first.test/", "http://second.test/"]
    assert capture["tabs"][-1] != capture["page"], "失败页恰好不是标签列表的最后一页（判据才有区分力）"

    (bundle,) = _load(_evidence_files(session)).values()
    assert bundle["page"]["url"] == "http://first.test/"
    assert bundle["page"]["active_index"] == 0
    assert "调用方未指定失败页" not in " ".join(bundle["warnings"])


def test_screenshot_uses_failing_page(pytester):
    """清单 21：截图取自**失败那一页**。

    替身返回的「截图」字节里带着页面名（``b"<png:page1>"``，见 ``tests/_doubles.py``），
    于是「截错页」这件事第一次变得可断言——真图只能人眼看，而人眼不会出现在 CI 里。
    """
    session = Session(pytester, name="shot-page").add(test_multi_tab=_MULTI_TAB_CASE)
    session.conftest(_RECORDING_PATCH)
    result = session.run()
    result.assert_outcomes(failed=1)

    shots = session.artifacts_of(suffix="evidence.png")
    assert len(shots) == 1, f"失败用例应当留一张失败页截图，实际 {shots}"
    assert shots[0].read_bytes() == b"<png:page1>", "截图必须来自失败页 page1，而不是另一个标签 page2"


# ── 清单 18 / 19：trace 策略 ────────────────────────────────────────────────
def test_trace_policy_retain_on_failure(pytester):
    """清单 18：``retain-on-failure`` —— 失败**留文件**，成功**不留**。

    两个用例都开录（trace 不能在事后补录，所以开始时一律开），
    区别只在结束时给不给 ``stop(path=...)``：给路径 = 落盘保留，不给 = 原地丢弃。
    """
    session = Session(pytester, name="trace-retain").add(test_trace='''
def test_ok(scope):
    assert scope.alive_pages


def test_bad(scope):
    assert False, "故意失败"
''')
    session.conftest(_RECORDING_PATCH)
    result = session.run(fake_args={"trace": "retain-on-failure"})
    result.assert_outcomes(passed=1, failed=1)

    stats = session.stats()
    starts = [item["started"] for item in stats["tracing"]]
    assert all(entries for entries in starts), f"两个用例都该开录，实际 {starts}"

    recorded = {item["test_id"]: item for item in stats["recordings"]}
    assert len(recorded) == 2
    kept = {test_id: item["kept"] for test_id, item in recorded.items()}
    failing = [item for item in recorded.values() if item["failed"]]
    passing = [item for item in recorded.values() if not item["failed"]]
    assert [item["trace"] for item in failing] != [None], f"失败用例必须留下 trace：{kept}"
    assert all(item["trace"] is not None for item in failing)
    assert all(item["trace"] is None for item in passing), "成功用例不该留 trace 文件"
    assert "trace" in failing[0]["kept"] and "trace" not in passing[0]["kept"]


def test_trace_policy_off(pytester):
    """清单 19：``off`` 时**完全不录**——连 ``tracing.start`` 都不调用。

    与 ``retain-on-failure`` 的差别就在这一条：后者会录（结束时才决定丢不丢），
    前者一次引擎往返都不花。
    """
    session = Session(pytester, name="trace-off").add(test_trace='''
def test_ok(scope):
    assert scope.alive_pages


def test_bad(scope):
    assert False, "故意失败"
''')
    session.conftest(_RECORDING_PATCH)
    result = session.run(fake_args={"trace": "off"})
    result.assert_outcomes(passed=1, failed=1)

    stats = session.stats()
    assert all(item["started"] == [] for item in stats["tracing"]), "off 时一次都不该开录"
    assert all(item["stopped"] == [] for item in stats["tracing"])
    assert all(item["trace"] is None for item in stats["recordings"])


# ── 清单 20：视频产物在 context 关闭之后可读 ─────────────────────────────────
def _video_session(pytester, name):
    """造一场「页面带着视频产物」的会话。

    ``record_video_dir`` 是 context 的创建选项，替身不会真的录像；
    因此这里在用例体里给页面挂一个 ``FakeVideo``（真实引擎里它由 ``record_video_dir``
    产生，关闭 context 的那一刻写完），**关键是它必须在 context 关闭之后仍然可读**——
    那正是本清单要验证的时序。
    """
    session = Session(pytester, name=name)
    session.video_dir.mkdir(parents=True, exist_ok=True)
    clip = session.video_dir / "clip.webm"
    session.add(test_video=f'''
import os

from _doubles import FakeVideo

CLIP = {str(clip)!r}


def test_video(scope):
    with open(CLIP, "wb") as handle:
        handle.write(b"fake-webm-bytes")
    scope.page.raw.video = FakeVideo(CLIP)
''')
    session.conftest(_RECORDING_PATCH)
    return session


def test_video_artifacts_available_after_close(pytester):
    """清单 20：视频产物在 **context 关闭之后**读得到，并按策略附加到报告。

    收尾顺序是本条的全部意义：``ScopeRecording.finish`` 必须在 ``scope.close()``
    **之后**调用（引擎是在关闭那一刻才把视频写完的）。顺序反了就会读到空路径。
    """
    session = _video_session(pytester, "video-on")
    result = session.run(fake_args={"video": "on"})
    result.assert_outcomes(passed=1)

    (recording,) = session.stats()["recordings"]
    assert recording["videos"] == [str(session.video_dir / "clip.webm")]
    assert "video" in recording["kept"]
    assert Path(recording["videos"][0]).exists(), "留下的视频必须还在盘上"


def test_video_retain_on_failure_drops_the_passing_case(pytester):
    """清单 20 的另一半：``retain-on-failure`` 下**成功用例的录像被当场删掉**。

    磁盘上留一堆成功用例的录像，等于让「查看产物」这件事失去意义。
    """
    session = _video_session(pytester, "video-retain")
    result = session.run(fake_args={"video": "retain-on-failure"})
    result.assert_outcomes(passed=1)

    (recording,) = session.stats()["recordings"]
    assert recording["kept"] == [], f"成功用例不该留任何产物，实际 {recording['kept']}"
    assert recording["videos"] == []
    assert not (session.video_dir / "clip.webm").exists(), "成功用例的录像必须被删掉"


# ── 清单 22：screenshot=always ──────────────────────────────────────────────
def test_screenshot_always_policy(pytester):
    """清单 22：``always`` 下**每个用例都截**（含通过的用例），且失败用例不重复截。

    「不重复截」是有意的：失败用例的截图属于证据包（取自失败页），
    再补一张「当前页」的图只会给报告添噪声。
    """
    session = Session(pytester, name="shot-always").add(test_shot='''
def test_ok(scope):
    scope.page.goto("http://ok.test/")
    assert scope.alive_pages


def test_bad(scope):
    scope.page.goto("http://bad.test/")
    assert False, "故意失败"
''')
    session.conftest(_RECORDING_PATCH)
    result = session.run(fake_args={"screenshot": "always"})
    result.assert_outcomes(passed=1, failed=1)

    recorded = {item["failed"]: item for item in session.stats()["recordings"]}
    passing, failing = recorded[False], recorded[True]
    assert "screenshot" in passing["kept"], "通过用例在 always 策略下也要截一张"
    assert "screenshot" not in failing["kept"], "失败用例的截图走证据包，不该再补一张"

    shots = [path.read_bytes() for path in session.artifacts_of(suffix="screenshot-always.png")]
    assert shots == [b"<png:page1>"], f"always 截图应当来自该用例的页面，实际 {shots}"


# ── 清单 23：没有模块级录制单例 ─────────────────────────────────────────────
def test_no_module_level_recording_singleton(tmp_path):
    """清单 23：录制**没有模块级单例**（旧包的 ``_global_recording_manager`` 反模式）。

    两条判据：

    * 静态：``evidence/policies.py`` 与 ``pytest_plugin.py`` 的模块命名空间里
      既没有录制实例，也没有可变容器（多 worker / 多配置共存时不会互相覆盖）；
    * 运行期：两个 :class:`ScopeRecording` 实例的状态**完全独立**。
    """
    from ui_ops.evidence import policies as policies_module
    from ui_ops import pytest_plugin as plugin_module

    for module in (policies_module, plugin_module):
        for name, value in vars(module).items():
            if name.startswith("__") and name.endswith("__"):
                continue  # ``__all__`` / ``__builtins__`` 是语言约定，不是共享状态
            assert not isinstance(value, ScopeRecording), f"{module.__name__}.{name} 是模块级录制实例"
            assert not isinstance(value, (list, dict, set, bytearray)), (
                f"{module.__name__}.{name} 是模块级可变容器"
            )

    # 静态扫描：模块顶层的赋值只能是「声明式」的东西
    # （``__all__`` 这类 dunder 是语言约定，与架构测试的豁免口径保持一致）
    source = (PACKAGE_DIR / "ui_ops" / "evidence" / "policies.py").read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if all(name.startswith("__") and name.endswith("__") for name in targets):
            continue
        assert not isinstance(node.value, (ast.List, ast.Dict, ast.Set)), (
            f"policies.py:{node.lineno} 出现模块级可变字面量"
        )

    # 运行期：两个实例互不干扰（一个采集不会出现在另一个的账上）
    first = _stub_recording("tests/test_a.py::test_x", str(tmp_path))
    second = _stub_recording("tests/test_b.py::test_y", str(tmp_path))
    first.capture(reason="第一个")
    assert len(first.bundles) == 1 and second.bundles == ()
    assert first.directory != second.directory, "两个用例的产物目录必须按 test_id 分片"
    assert second.directory.name not in str(first.directory)
    # 没配置产物目录时不抛异常（产物留在内存 / 交给 Reporter）
    assert _stub_recording("t").directory is None


# ── 清单 24：录制经 Reporter 协议附加 ───────────────────────────────────────
def test_recording_attached_via_reporter(tmp_path):
    """清单 24：录制产物经 **Reporter 协议**附加，不硬绑 allure。

    这里用一个真实实现了协议的 :class:`MemoryReporter`：
    能通过它就说明「换任何后端都能工作」——Allure 适配器降级、无后端
    （``NullReporter``）三条路走的是同一段代码。
    """
    reporter = MemoryReporter()
    scope = _StubScope(reporter, tmp_path)
    policies = EvidencePolicies(trace="on", video="on", directory=str(tmp_path))
    recording = ScopeRecording(scope, policies, test_id="tests/test_x.py::test_attach", reporter=reporter)
    recording.start()
    recording.finish(failed=True)

    names = [name for name, _, _ in reporter.attachments]
    assert "trace 路径" in names and "trace" in names, names
    assert "video 路径" in names and "video" in names, names
    kinds = {name: mime for name, _, mime in reporter.attachments}
    assert kinds["trace"] == MIME_ZIP
    assert kinds["video"] == MIME_WEBM
    assert kinds["trace 路径"] == MIME_TEXT
    # 内容确实是产物本身（不是占位）
    assert reporter.attachment("trace") == b"zip-bytes"
    assert reporter.attachment("video") == b"webm-bytes"


def test_recording_swallows_reporter_failure(tmp_path):
    """清单 24 的反面：报告后端坏了也**不许**把用例的失败顶掉（只记 warning）。"""

    class _Broken:
        def attach(self, name, content, *, mime=MIME_TEXT):
            raise RuntimeError("后端炸了")

    policies = EvidencePolicies(trace="on", directory=str(tmp_path))
    recording = ScopeRecording(_StubScope(None, tmp_path), policies, test_id="t", reporter=_Broken())
    recording.start()
    kept = recording.finish(failed=True)
    assert kept == ("trace",), "附加失败不影响「产物已经留下」这件事"
    assert recording.trace_path is not None


# ── 清单 25：采集失败不破坏清理 ─────────────────────────────────────────────
def test_collector_failure_does_not_break_teardown(pytester):
    """清单 25：取证本身出错时，**释放链照常走完**，而且不制造 teardown error。

    做法是把 ``Scope.capture`` 整个换成会抛异常的版本：
    报告钩子里的取证因此失败，夹具 teardown 仍然必须关闭 context 与页面。
    这正是「取证是附加价值、不能顶掉原始失败」这条纪律的端到端验证。
    """
    session = Session(pytester, name="capture-boom").add(test_boom='''
def test_ok(scope):
    assert scope.alive_pages


def test_fails_and_capture_explodes(scope):
    assert False, "原始失败必须原样保留"
''')
    session.conftest('''
from ui_ops import Scope

_ORIGINAL_CAPTURE = Scope.capture


def _exploding_capture(self, **kwargs):
    raise RuntimeError("取证炸了（模拟截图/DOM 读取失败）")


Scope.capture = _exploding_capture
''')
    result = session.run()
    result.assert_outcomes(passed=1, failed=1)

    stats = session.stats()
    assert stats["teardown_errors"] == [], f"取证失败不该制造 teardown error：{stats['teardown_errors']}"
    assert stats["contexts"] == 2 and stats["context_closes"] == 2, "两个 context 都必须释放"
    assert stats["stack_after_shutdown"] == 0, "引擎释放后资源栈必须为空"
    text = "\n".join(result.outlines)
    assert "原始失败必须原样保留" in text, "真正的失败原因必须留在报告里"
    assert "RuntimeError: 取证炸了" not in text.split("short test summary info")[-1], (
        "取证自身的异常不该被当成用例的失败原因（它只该进日志）"
    )

    # 成功用例不该被取证路径影响（capture=on-failure 时它根本不取证）
    assert session.stats()["outcomes"] == {
        "test_boom.py::test_ok": "passed",
        "test_boom.py::test_fails_and_capture_explodes": "failed",
    }


# ── 真实浏览器：端到端一遍（补替身唯一的缺口） ───────────────────────────────
def test_real_browser_capture_end_to_end(pytester, browser_channel, site_url):
    """清单 16 / 18 / 21 的真实浏览器一遍：真截图、真 DOM、真 trace、真证据包。

    替身能确定地证明「取的是哪一页」，但它的截图是假字节、tracing 是假记录；
    这一条用真 Chrome 跑一次失败用例，断言：

    * 证据包里的**截图是真 PNG**（PNG 魔数 + IHDR 尺寸）；
    * **trace.zip 真的落盘**（``PK`` 魔数）——这一条同时是那条顺序约束的回归网：
      ``tracing.stop()`` 必须在 context 关闭**之前**调用，否则 Playwright 会抛
      ``Target page, context or browser has been closed``，trace 静默丢失
      （本阶段第一版正是这样，真浏览器演示当场报了出来）。
    """
    session = Session(pytester, name="real-capture", fake=False)
    session.add(test_real_capture=f'''
HOME = {site_url!r}


def test_fails_for_real(scope):
    scope.page.goto(HOME + "/slice.html")
    assert False, "真实浏览器上的失败"
''')
    args = () if browser_channel is None else (f"--po-channel={browser_channel}",)
    result = session.run(*args, f"--po-evidence-dir={session.artifacts}", "--po-trace=retain-on-failure")
    reason = browser_unavailable(result)
    if reason:
        pytest.skip(reason)
    result.assert_outcomes(failed=1)

    shots = session.artifacts_of(suffix="evidence.png")
    assert len(shots) == 1, f"失败用例应当留下真截图，实际 {shots}"
    data = shots[0].read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n"), "截图必须是真 PNG"
    assert int.from_bytes(data[16:20], "big") > 100 and int.from_bytes(data[20:24], "big") > 100

    traces = session.artifacts_of(suffix="trace.zip")
    assert len(traces) == 1, f"失败用例必须留下真 trace，实际 {traces}"
    assert traces[0].read_bytes()[:2] == b"PK", "trace 必须是一个真的 zip 包"

    (bundle,) = _load(_evidence_files(session)).values()
    assert bundle["page"]["url"].endswith("/slice.html")
    assert bundle["reason"].startswith("用例失败")
    assert bundle["dom_chars"] > 100, "真浏览器上应当采到 DOM"
    assert bundle["screenshot_bytes"] > 1000, "真截图应当有像样的体积"


# ── 测试替身与桩 ────────────────────────────────────────────────────────────
class _StubTracing:
    """``context.tracing`` 的极简桩：只记 ``start`` / ``stop`` 的调用。"""

    def __init__(self, directory: Path) -> None:
        self.started = False
        self.stopped_with = []
        self._directory = directory

    def start(self, **kwargs):
        self.started = True
        return self

    def stop(self, path=None):
        self.stopped_with.append(path)
        if path is not None:
            # ★ 必须建父目录：真实引擎会自己建（``Tracing.stop(path=...)`` 写出的
            # trace 目录由 Playwright 保证存在），替身少了这一步就会静默地
            # 「产出没写出来」，而 :meth:`ScopeRecording._finish_trace` 的
            # 「单项失败不中断」会把这条异常吞成一条 warning——
            # 本套用例第一次跑就是这个样子（现象是「trace 没有附加」，
            # 原因却在替身里）。替身保真度不够，缺陷就只会以别的形状出现。
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"zip-bytes")
        return path


class _StubContext:
    """``scope.context`` 的极简桩（只提供录制链路用到的那几项）。"""

    def __init__(self, directory: Path) -> None:
        self.tracing = _StubTracing(directory)
        self._directory = directory

    def video_artifacts(self):
        """视频产物：真实引擎在 context 关闭后才写得完，桩在这里直接写一个真文件。"""
        path = self._directory / "video.webm"
        path.write_bytes(b"webm-bytes")
        return (str(path),)


class _StubPage:
    """``scope.page`` 的极简桩（``screenshot_now`` 会用到它）。"""

    def __init__(self) -> None:
        self.url = "http://stub.test/"

    def screenshot(self):
        return b"stub-png"


class _StubScope:
    """``Scope`` 的极简桩。

    这里用桩而不用真 Scope 是有意的：本组用例要断言的是
    :class:`ScopeRecording` **怎么把材料交给 Reporter**，不必（也不该）把引擎拖进来。
    真正的引擎集成由「隔离会话 + 替身驱动」的那一组负责。
    """

    def __init__(self, reporter: Any, directory: Path) -> None:
        self._reporter = reporter
        self._context = _StubContext(directory)
        self._page = _StubPage()
        self.identity = "stub"

    def record_network(self, **kwargs):
        return self

    @property
    def reporter(self):
        return self._reporter

    @property
    def context(self):
        return self._context

    @property
    def page(self):
        return self._page


def _stub_recording(test_id: str, directory=None) -> ScopeRecording:
    """造一个**只用来断言实例独立**的录制对象（不碰引擎、不落盘）。

    ``directory=None`` 时还顺带验证「没配置产物目录框架照常工作」
    （产物留在内存 / 交给 Reporter），而不是抛异常。
    """
    scope = SimpleNamespace(reporter=None, capture=lambda **kwargs: _fake_bundle())
    return ScopeRecording(scope, EvidencePolicies(directory=directory), test_id=test_id)


def _fake_bundle():
    """一个够用的证据包桩（``ScopeRecording.capture`` 只做 ``replace(test_id=...)``）。"""
    from ui_ops.evidence.bundle import EvidenceBundle

    return EvidenceBundle(reason="桩")
