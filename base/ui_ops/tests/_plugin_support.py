"""Phase 5 回归测试的公共脚手架：在**隔离目录**里跑「另一场 pytest 会话」。

``doc/tasks/phase-5-pytest-plugin.md`` 的 25 条清单里，大多数断言的对象不是「某个函数
返回了什么」，而是「**一场 pytest 会话**里 fixture 阶梯怎么走、报告钩子在什么时刻做了什么」。
要测这种语义，只有两条路：

1. 在隔离目录里真的跑一场 pytest（本模块提供的方式）；
2. 手工拼一个假的 ``request`` / ``config`` 去骗插件——**这条被否决**：
   它会把「插件在真实 pytest 里的行为」替换成「我以为 pytest 会这么调用」，
   而那正是 Phase 3~4 反复踩到的坑（替身保真度决定单测能发现什么）。

因此本模块统一用 ``pytester``（pytest 自带的插件）生成一场会话。两个刻意的选择：

* **一律走子进程**（``runpytest_subprocess``）。看似比 ``runpytest_inprocess`` 慢，
  但它换掉的是「污染外层进程」的风险：内层会话要往 ``ui_ops.engine.engine.sync_playwright``
  上装替身、要往 ``sys.path`` 里插路径、要注册自己的插件——这些一旦发生在同一个进程里，
  外层 248 条回归网就会悄悄跑在替身上（**假绿**）。
  本题目的第一条纪律就是「假绿比失败更贵」，所以这里多花的那点启动时间买的是
  「外层会话永远干净」；
* **替身只换驱动进程**。生成的 conftest 里只把 ``sync_playwright`` 换成
  :class:`~tests._doubles.FakePlaywright`，插件的 fixture 阶梯、报告钩子、取证链路
  全部走真实代码路径。同时用 ``--po-channel=chrome`` 让插件**跳过子进程探测**
  （否则每场会话都要真的起三次浏览器）。
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent  # base/ui_ops
REPO_ROOT = PACKAGE_DIR.parent.parent  # 仓库根

#: 生成的 conftest 头部：把包放进 sys.path 并**注册插件**（就是项目 conftest 那一行）。
_HEAD = '''\
"""自动生成：ui_ops Phase 5 插件的隔离会话（由 tests/_plugin_support.py 产出）。"""
from __future__ import annotations

import json
import sys

sys.path.insert(0, {package!r})
sys.path.insert(0, {tests!r})

import pytest

pytest_plugins = ["ui_ops.pytest_plugin"]
'''

#: 替身引擎 + 统计收集。统计在 ``pytest_sessionfinish`` 里落成 JSON，
#: 由外层用例读回来断言——这是「跨进程观测内层会话」的唯一可靠通道。
#:
#: 这里**替换的是驱动进程**（``sync_playwright``）与两个类方法计数钩子；
#: 插件的 fixture 阶梯、报告钩子、取证链路全部是真实代码路径。
#: 整段只在**子进程**里生效——这正是本模块坚持 ``runpytest_subprocess`` 的原因：
#: 在一个进程里替换 ``Engine.start`` 会让外层的 248 条回归网悄悄跑在替身上。
_FAKE = '''
# ── 替身驱动：只把「驱动进程」换成替身，其余全是真实代码路径 ──────────────
from _doubles import FakePlaywright
from ui_ops import Engine, Scope
from ui_ops.engine import engine as engine_module

REPORT = {report!r}
STATS = {{"outcomes": {{}}, "teardown_errors": [], "close_others": 0, "stack_after_shutdown": None}}

FAKE = FakePlaywright()
engine_module.sync_playwright = lambda: FAKE

BROWSERS = []
_ORIGINAL_LAUNCH = FAKE.chromium.launch


def _counting_launch(**kwargs):
    """记录每一次浏览器启动（``--po-isolated-browser`` 的断言要数它）。"""
    browser = _ORIGINAL_LAUNCH(**kwargs)
    BROWSERS.append(browser)
    return browser


FAKE.chromium.launch = _counting_launch

_ORIGINAL_ENGINE_START = Engine.start
_ORIGINAL_ENGINE_SHUTDOWN = Engine.shutdown
_ORIGINAL_CLOSE_OTHERS = Scope.close_others


def _counting_start(self):
    STATS["engine_starts"] += 1
    return _ORIGINAL_ENGINE_START(self)


def _counting_shutdown(self):
    STATS["engine_shutdowns"] += 1
    _ORIGINAL_ENGINE_SHUTDOWN(self)
    # 释放之后资源栈必须是空的：这才是「无残留」在框架语言里的判据
    STATS["stack_after_shutdown"] = len(self.stack)


def _counting_close_others(self):
    STATS["close_others"] += 1
    return _ORIGINAL_CLOSE_OTHERS(self)


Engine.start = _counting_start
Engine.shutdown = _counting_shutdown
Scope.close_others = _counting_close_others
STATS["engine_starts"] = 0
STATS["engine_shutdowns"] = 0


def pytest_runtest_logreport(report):
    if report.when == "call":
        STATS["outcomes"][report.nodeid] = report.outcome
    elif report.failed and report.when == "teardown":
        STATS["teardown_errors"].append(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    STATS["exitstatus"] = int(exitstatus)
    STATS["driver_starts"] = FAKE.log.count("start", target="playwright")
    STATS["driver_stops"] = FAKE.log.count("stop", target="playwright")
    STATS["launches"] = FAKE.log.count("launch")
    STATS["pauses"] = FAKE.log.count("pause")
    STATS["contexts"] = sum(len(browser.contexts) for browser in BROWSERS)
    STATS["context_closes"] = sum(
        1
        for target, method, _, _ in FAKE.log.calls
        if method == "close" and str(target).startswith("context")
    )
    STATS["page_closes"] = sum(
        1
        for target, method, _, _ in FAKE.log.calls
        if method == "close" and str(target).startswith("page")
    )
    STATS["tracing"] = [
        {{
            "started": list(context.tracing.started_with),
            "stopped": list(context.tracing.stopped_with),
        }}
        for browser in BROWSERS
        for context in browser.contexts
    ]
    with open(REPORT, "w", encoding="utf-8") as handle:
        json.dump(STATS, handle, ensure_ascii=False, indent=2)
'''


#: pytester 的 ``MonkeyPatch`` 会把 ``USERPROFILE`` / ``HOME`` 重定向到它自己的临时目录。
#: 这里在**模块导入时**（早于任何 pytester 夹具）把真实值记下来。
#:
#: 为什么要这么绕：Chrome 152 在被重定向的家目录下会拒绝
#: ``--remote-debugging-pipe`` 启动，报
#: ``DevTools remote debugging requires a non-default data directory``。
#: 这是**环境与工具链的相互作用**，不是被测代码的缺陷——但真浏览器用例不该因此
#: 退化成「永远跳过」，所以跑真浏览器会话前把这两个变量还原。
#: 完整证据链（含反例与排除项）见 ``base/ui_ops/PHASE5_FINDINGS.md``。
_NATIVE_USER_ENV = {name: os.environ[name] for name in ("USERPROFILE", "HOME") if name in os.environ}


@contextmanager
def native_user_env():
    """临时把 ``USERPROFILE`` / ``HOME`` 还原成真实值（只给真浏览器会话用）。"""
    previous = {name: os.environ.get(name) for name in _NATIVE_USER_ENV}
    os.environ.update(_NATIVE_USER_ENV)
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@contextmanager
def utf8_io():
    """临时让**子进程**以 UTF-8 写标准输出。

    Windows 下子进程的 stdout 走本地代码页（中文环境是 GBK），而 ``pytester``
    用 ``encoding="utf8"`` 读回结果——不设这个变量就会在**读输出**这一步炸掉
    （``doc/tasks/README.md`` 第六节把这条记为前置事实）。
    用完立即还原，不改这个进程之外的东西。
    """
    previous = os.environ.get("PYTHONIOENCODING")
    os.environ["PYTHONIOENCODING"] = "utf-8"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PYTHONIOENCODING", None)
        else:
            os.environ["PYTHONIOENCODING"] = previous


class Session:
    """一场隔离的 pytest 会话（生成 conftest + 测试文件 → 跑子进程 pytest → 读回统计）。

    典型用法：先 ``add(test_xxx='...源码...')`` 追加测试模块，必要时 ``conftest(...)``
    追加一段项目侧夹具，然后 ``run()`` 跑一场会话、``stats()`` 读回内层统计。
    统计里既有 pytest 的成败（``outcomes`` / ``teardown_errors``），
    也有替身记下的引擎行为（``engine_starts`` / ``launches`` / ``contexts`` / ``tracing``）。
    """

    def __init__(self, pytester: Any, *, name: str = "main", fake: bool = True) -> None:
        self.pytester = pytester
        self.name = name
        self.fake = fake
        #: 内层会话的统计文件（``fake=False`` 时不会生成）
        self.report = pytester.path / f"stats-{name}.json"
        #: 产物目录（``--po-evidence-dir``）
        self.artifacts = pytester.path / f"artifacts-{name}"
        #: 视频产物目录（替身不会真录像，测试自己往里放文件）
        self.video_dir = pytester.path / f"video-{name}"
        self.extra_conftest = ""
        self.files: Dict[str, str] = {}

    # ── 组装 ────────────────────────────────────────────────────────────────
    def add(self, **files: str) -> "Session":
        """追加测试文件（键是模块名，不含 ``.py``）。"""
        self.files.update(files)
        return self

    def conftest(self, source: str) -> "Session":
        """追加一段 conftest 源码（用来造「项目侧已有的夹具」或额外的钩子）。"""
        self.extra_conftest = source
        return self

    def write(self) -> "Session":
        """把 conftest 与测试文件写进 pytester 的隔离目录。"""
        head = _HEAD.format(package=str(PACKAGE_DIR), tests=str(TESTS_DIR))
        body = head
        if self.fake:
            body += _FAKE.format(report=str(self.report))
        body += "\n" + self.extra_conftest + "\n"
        self.pytester.makeconftest(body)
        if self.files:
            self.pytester.makepyfile(**self.files)
        return self

    def write_ini(self, body: str) -> "Session":
        """在隔离目录里写一份 ``pytest.ini``（用来验证「ini 是第二优先级」）。"""
        (self.pytester.path / "pytest.ini").write_text(body, encoding="utf-8")
        return self

    # ── 运行与读回 ──────────────────────────────────────────────────────────
    def run(self, *args: str, fake_args: Optional[Mapping[str, Any]] = None) -> Any:
        """跑一场子进程 pytest 会话，返回 :class:`pytester.RunResult`。

        真浏览器会话（``fake=False``）会顺带把 ``USERPROFILE`` / ``HOME`` 还原成真实值：
        pytester 会把它们重定向到自己的临时目录，而 Chrome 在被重定向的家目录下
        拒绝 ``--remote-debugging-pipe`` 启动（详见 :data:`_NATIVE_USER_ENV`）。
        """
        self.write()
        # ``-rs``：把 skip 的原因打进输出，外层据此判断「是不是环境里没有可用浏览器」
        default = ["-p", "no:randomly", "-rs"]
        if self.fake:
            # 显式给 channel：跳过插件的子进程探测（否则每场会话都要真的起浏览器）。
            default += ["--po-channel=chrome", f"--po-evidence-dir={self.artifacts}"]
        else:
            # 真浏览器会话显式关掉屏幕预设：插件的默认组合是 ``fullscreen``（有头全屏），
            # 而框架自己的 E2E 必须是**无头**的（CI 上根本没有屏幕）。
            # 默认组合本身由 test_pytest_plugin.py 的纯函数用例覆盖，不靠这里。
            default += ["--po-screen=native"]
        if fake_args:
            for key, value in fake_args.items():
                # 布尔开关不带值（``action="store_true"``）；其余按 ``--po-x=值`` 传
                default.append(f"--po-{key}" if value is True else f"--po-{key}={value}")
        user_env = nullcontext() if self.fake else native_user_env()
        with user_env, utf8_io():
            return self.pytester.runpytest_subprocess(*default, *args)

    def stats(self) -> Dict[str, Any]:
        """读回内层会话落下的统计（``fake=False`` 时为空字典）。"""
        if not self.report.exists():
            return {}
        return json.loads(self.report.read_text(encoding="utf-8"))

    # ── 产物目录的小工具 ────────────────────────────────────────────────────
    def artifacts_of(self, *, suffix: str = "") -> list:
        """产物目录下的全部文件（按需过滤后缀），路径已排序便于断言。"""
        if not self.artifacts.exists():
            return []
        files = sorted(path for path in self.artifacts.rglob("*") if path.is_file())
        if suffix:
            files = [path for path in files if path.name.endswith(suffix)]
        return files


def fake_engine_stat(result: Any, key: str) -> Any:
    """从一次 ``RunResult`` 的行内输出里取统计（调试用；正常路径请用 :meth:`Session.stats`）。"""
    for line in result.outlines:
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1]
    raise AssertionError(f"输出里没有 {key}：{result.outlines}")


#: 内层会话「起不来浏览器」时会出现的两种消息（插件在 ``po_engine`` 里 skip）
_BROWSER_MISSING = ("但进程内启动失败", "没有可用的浏览器")


def browser_unavailable(result: Any) -> Optional[str]:
    """内层会话是不是因为**环境里起不来浏览器**而跳过的；是则返回原因。

    为什么需要它：本机只有系统 Chrome（没有 bundled 二进制），而 Chrome 在
    「短时间内被反复拉起」时会间歇性拒绝 `--remote-debugging-pipe` 启动
    （实测：连打 20 次后开始报 ``DevTools remote debugging requires a non-default
    data directory``，停 30 秒即恢复）。这是**环境**问题，不是被测代码的缺陷。
    遇到它时外层用例应当 **skip 而不是 fail、更不是假装通过**——
    跳过会被如实计入报告，而「假装通过」会让整张验收表变成假绿。
    """
    text = "\n".join(result.outlines)
    for marker in _BROWSER_MISSING:
        if marker in text:
            index = text.find(marker)
            return text[index : index + 400].splitlines()[0]
    return None
