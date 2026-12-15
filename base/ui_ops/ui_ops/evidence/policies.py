"""证据的**运行期策略**：什么时候开录、什么情况下留下痕迹、失败现场怎么落地。

设计依据：``doc/tasks/phase-5-pytest-plugin.md`` 任务 5.7 / 5.8 / 5.9 / 5.10 与
``doc/architecture/05-lifecycle-and-scope.md`` 第三节。

Phase 4 交付的是「证据**长什么样**」（:mod:`bundle`）、「**怎么**采」（:mod:`collector`）与
「报告**往哪去**」（:mod:`reporter`）；这一层回答的是第四问——「**何时**录、录完留不留」。
它与前三者的边界刻意画得很清楚：

====================  ==========================================================
问题                   归属
====================  ==========================================================
证据长什么样           :mod:`bundle`（纯数据）
怎么采                 :mod:`collector`（单项失败不中断）
往哪里报告             :mod:`reporter`（协议 + 空实现 + Allure 适配器）
**何时录 / 留不留**    本模块
====================  ==========================================================

三条硬约束（与 :mod:`ui_ops.evidence` 的其余模块完全一致）：

1. **不认识 pytest**：本模块只接收「这一次用例失败了吗」这个布尔值，
   由调用方（``ui_ops.pytest_plugin``）在报告钩子里判定。因此它同样可以在
   桌面壳 / CLI 脚本里被复用（08 篇「非 pytest 场景」的验收项）；
2. **不 import 引擎**：录制走 ``scope.context.tracing``、视频走
   ``scope.context.video_artifacts()``、截图走 ``scope.page.screenshot()``——
   全是框架类型，本模块里没有一行引擎导入；
3. **没有模块级可变全局**：策略是 frozen dataclass，执行者是**实例**，
   产物清单挂在实例上（多 worker / 多配置共存时互不干扰）。

产物落盘的两条纪律（来自 phase-5 文档第六节风险表）：

* **按 ``test_id`` 哈希分片**——两个同名参数化用例不会互相覆盖；
* **worker 编号进路径**——``-n 4`` 下四个 worker 各自写各自的目录。

> 本模块**不做**的事：不决定「失败页是哪一页」（那是调用方的输入），
> 不决定「取证时机」（那是 pytest 钩子 / ``Scope.capture`` 的入口），
> 也不自己判定用例成败（只接收 ``failed=``）。
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

from ..errors import ConfigError
from .reporter import MIME_TEXT, MIME_WEBM, MIME_ZIP, Reporter

_LOG = "ui_ops.evidence.policies"

#: trace 的录制策略：不录 / 全录 / 只在失败时保留（成功用例照录但不留文件）
TRACE_CHOICES: Tuple[str, ...] = ("off", "on", "retain-on-failure")

#: video 的录制策略。注意 video 是 **context 的创建选项**，所以它只能在
#: 「开 context 之前」决定——一旦 context 建好就无法回退（引擎的既定事实）。
VIDEO_CHOICES: Tuple[str, ...] = ("off", "on", "retain-on-failure")

#: 截图策略：不截 / 失败时截失败页 / 每个用例都截
SCREENSHOT_CHOICES: Tuple[str, ...] = ("off", "on-failure", "always")

#: 失败取证策略：不取证 / 失败时取证 / 每个用例都取证
CAPTURE_CHOICES: Tuple[str, ...] = ("off", "on-failure", "always")

#: 单份产物最多附加多少字节到报告（超过只附路径）。
#: 一次 trace 动辄几十 MB，无上限地塞进报告后端会把内存与报告体积一起拖垮；
#: 而**路径**对本地排查已经够用，所以这里选「有上限的字节 + 恒有的路径」。
MAX_ATTACH_BYTES = 8 * 1024 * 1024

#: 文件名里允许保留的字符（其余折叠成 ``_``）。
#: **刻意写成字符类而不是模块级 ``re.Pattern`` 对象**：全包禁止模块级可变全局，
#: 而 ``re.Pattern`` 不在架构测试认可的不可变类型表里——这里选「不引入争议」而不是
#: 「有理由地放宽架构测试」。
_UNSAFE_CHARS = r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+"

__all__ = [
    "TRACE_CHOICES",
    "VIDEO_CHOICES",
    "SCREENSHOT_CHOICES",
    "CAPTURE_CHOICES",
    "MAX_ATTACH_BYTES",
    "EvidencePolicies",
    "ScopeRecording",
]


def _check_choice(value: str, choices: Tuple[str, ...], *, name: str) -> str:
    """取值必须在枚举里；否则抛 :class:`~ui_ops.errors.ConfigError`。

    **不静默降级**：把 ``--po-trace=retain-on-failuer``（拼错）悄悄当成 ``off``，
    会让「我明明开了 trace 却没有产物」变成一次昂贵的排查（与
    :class:`~ui_ops.engine.strategies.Strategies` 拒绝未知策略是同一条纪律）。
    """
    if value not in choices:
        raise ConfigError(f"{name} 的取值 {value!r} 不合法；应为 {list(choices)} 之一")
    return value


@dataclass(frozen=True)
class EvidencePolicies:
    """一次运行（或一个用例）的证据策略。

    四个字段一一对应 phase-5 任务表的 5.7~5.10，外加一个落盘目录：

    ==============  ==================================================
    字段             语义
    ==============  ==================================================
    ``trace``       ``off`` / ``on`` / ``retain-on-failure``
    ``video``       ``off`` / ``on`` / ``retain-on-failure``
    ``screenshot``  ``off`` / ``on-failure`` / ``always``
    ``capture``     ``off`` / ``on-failure`` / ``always``
    ``directory``   产物根目录；``None`` 时产物留在内存里、不落盘
    ==============  ==================================================

    **frozen**：策略只能派生（:meth:`fork`），不能原地改。这是
    :class:`~ui_ops.engine.options.EngineOptions` 的同一条纪律——
    旧包 ``managed_context`` 临时改写配置再于 ``finally`` 还原的做法在嵌套调用时会串味。
    """

    trace: str = "retain-on-failure"
    video: str = "off"
    screenshot: str = "on-failure"
    capture: str = "on-failure"
    #: 产物根目录（``--po-evidence-dir`` / ``po_evidence_dir``）；``None`` = 不落盘
    directory: Optional[str] = None

    def __post_init__(self) -> None:
        """构造期即拒绝非法取值（错误在配置解析那一刻暴露，而不是在用例跑到一半时）。"""
        _check_choice(self.trace, TRACE_CHOICES, name="trace")
        _check_choice(self.video, VIDEO_CHOICES, name="video")
        _check_choice(self.screenshot, SCREENSHOT_CHOICES, name="screenshot")
        _check_choice(self.capture, CAPTURE_CHOICES, name="capture")

    # ── 派生 ────────────────────────────────────────────────────────────────
    def fork(self, **overrides: Any) -> "EvidencePolicies":
        """派生一份改动过的副本；未知字段立刻报错（与 ``EngineOptions.fork`` 同源）。"""
        unknown = sorted(set(overrides) - {item.name for item in fields(self)})
        if unknown:
            raise ConfigError(
                f"EvidencePolicies 不认识这些字段 {unknown}；"
                f"可用字段见 {[item.name for item in fields(self)]}"
            )
        return replace(self, **overrides)

    # ── 判定：给调用方用的四个纯函数 ─────────────────────────────────────────
    @property
    def records_trace(self) -> bool:
        """是否需要在用例开始时打开 trace 录制。

        ``retain-on-failure`` **也要开录**——「保留」是结束时的动作，
        而录制的决定只在开始时做得出来（trace 不是录像机，不能事后补录）。
        """
        return self.trace != "off"

    @property
    def records_video(self) -> bool:
        """是否需要在创建 context 时打开视频录制（video 是 context 的创建选项）。"""
        return self.video != "off"

    def keeps_trace(self, *, failed: bool) -> bool:
        """结束录制时，这一份 trace 要不要**留下文件**。"""
        return self.trace == "on" or (self.trace == "retain-on-failure" and failed)

    def keeps_video(self, *, failed: bool) -> bool:
        """关闭 context 之后，这一份视频要不要**留下文件**。"""
        return self.video == "on" or (self.video == "retain-on-failure" and failed)

    def takes_screenshot(self, *, failed: bool) -> bool:
        """这一次用例结束时是否需要**额外**截一张图（``always`` 策略）。

        失败时的截图走的是取证链路（:meth:`ScopeRecording.capture`），
        不在这里重复判定——否则失败用例会截两张图，报告里多一份噪声。
        """
        return self.screenshot == "always" and not failed

    def captures_evidence(self, *, failed: bool) -> bool:
        """这一次用例是否需要采集证据包。"""
        if self.capture == "off":
            return False
        if self.capture == "always":
            return True
        return failed

    def wants_screenshot(self) -> bool:
        """证据包要不要包含截图（``off`` 时连引擎往返都省掉）。"""
        return self.screenshot != "off"

    # ── 产物目录 ────────────────────────────────────────────────────────────
    def directory_for(self, test_id: str, *, worker: str = "") -> Optional[Path]:
        """算出这个用例的产物目录（``test_id`` 哈希分片 + worker 编号），返回 ``None`` 表示不落盘。

        目录形状::

            <evidence_dir>/<worker>/<10位哈希>-<可读尾部>/

        * **哈希在前**：排序稳定，且两个同名参数化用例（``test_x[a]`` / ``test_x[b]``）
          一定落在不同目录，不会互相覆盖；
        * **可读尾部在后**：``ls`` 一眼能看出是哪个用例，不必回头查哈希表；
        * **worker 目录**：``-n 4`` 下四个 worker 各写各的，绝无跨进程覆盖。
        """
        if not self.directory:
            return None
        root = Path(self.directory)
        if worker:
            root = root / worker
        digest = hashlib.sha1(test_id.encode("utf-8")).hexdigest()[:10] if test_id else "no-test-id"
        slug = re.sub(_UNSAFE_CHARS, "_", test_id)[-60:].strip("_") or "case"
        return root / f"{digest}-{slug}"

    def describe(self) -> str:
        """一行可读描述（进 pytest 抬头，一眼看出这次运行的证据策略）。"""
        directory = self.directory or "<不落盘>"
        return (
            f"trace={self.trace} video={self.video} "
            f"screenshot={self.screenshot} capture={self.capture} 目录={directory}"
        )


class ScopeRecording:
    """把 :class:`EvidencePolicies` 作用在**一个作用域**上的执行者。

    **它是实例状态，不是模块级单例**——这正是 phase-5 任务 5.10 与
    ``05-lifecycle-and-scope.md`` 第六节要消除的反模式（旧包的
    ``_global_recording_manager``：导入期求值的单例，多 worker 会互相覆盖）。
    一个用例一个实例，作用域关闭后它连同产物清单一起被丢弃。

    一次典型的生命周期（顺序由 pytest 插件保证）::

        rec = ScopeRecording(scope, policies, test_id=nodeid, worker=worker)
        rec.start()                       # 开网络记录 + 开 trace
        ... 用例执行；失败时 rec.capture(reason=...) ...
        rec.screenshot_now()              # screenshot=always 时才调（成功用例）
        scope.close()                     # 视频在 context 关闭时才写完
        rec.finish(failed=True/False)     # 停 trace、按策略留产物、经 Reporter 附加

    三条「不许把失败顶掉」的纪律，与方法内的 ``try/except`` 一一对应：
    录制、落盘、附加中的任何一步出错都只记 warning——取证与录制是**附加价值**，
    它们坏了也绝不能让用例真正的失败原因消失。
    """

    def __init__(
        self,
        scope: Any,
        policies: EvidencePolicies,
        *,
        test_id: str = "",
        worker: str = "",
        reporter: Optional[Reporter] = None,
    ) -> None:
        self._scope = scope
        self._policies = policies
        self._test_id = test_id
        self._worker = worker
        #: 报告后端取作用域上的那一个（**不新建全局单例**）；调用方也可以显式给
        self._reporter: Any = reporter if reporter is not None else getattr(scope, "reporter", None)
        self._directory = policies.directory_for(test_id, worker=worker)
        self._trace_started = False
        self._network_started = False
        self._videos: Tuple[str, ...] = ()
        self._trace_path: Optional[str] = None
        self._screenshots: Tuple[str, ...] = ()
        self._bundles: list = []
        self._started = False

    # ── 观测（全部返回只读视图） ─────────────────────────────────────────────
    @property
    def policies(self) -> EvidencePolicies:
        """本执行者用的策略。"""
        return self._policies

    @property
    def test_id(self) -> str:
        """本执行者服务的用例标识（pytest 的 nodeid；非 pytest 场景可以是任意字符串）。"""
        return self._test_id

    @property
    def worker(self) -> str:
        """产出目录里的 worker 标识（``gw0`` / 空串）。"""
        return self._worker

    @property
    def directory(self) -> Optional[Path]:
        """本用例的产物目录（``None`` = 不落盘）。"""
        return self._directory

    @property
    def trace_path(self) -> Optional[str]:
        """留下的 trace 文件路径（没留则为 ``None``）。"""
        return self._trace_path

    @property
    def videos(self) -> Tuple[str, ...]:
        """留下的视频文件路径。"""
        return self._videos

    @property
    def screenshots(self) -> Tuple[str, ...]:
        """``always`` 策略额外截下的图片路径。"""
        return self._screenshots

    @property
    def bundles(self) -> Tuple[Any, ...]:
        """本次采集到的证据包（按顺序）。"""
        return tuple(self._bundles)

    @property
    def trace_started(self) -> bool:
        """trace 是否真的开录过（``off`` 策略下必须是 ``False``）。"""
        return self._trace_started

    # ── 生命周期 ────────────────────────────────────────────────────────────
    def start(self) -> "ScopeRecording":
        """用例开始：按策略打开**网络记录**与 **trace**。

        网络记录是「最近请求尾部」的唯一来源，而它同样**只能开始时打开**
        （引擎的环形缓冲不会事后回填）。要不要它由取证策略决定：
        ``capture=off`` 时一点开销都不花。
        """
        self._started = True
        if self._policies.capture != "off" and not self._network_started:
            try:
                self._scope.record_network()
                self._network_started = True
            except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
                logging.getLogger(_LOG).warning("开启网络记录失败（已忽略）：%s", exc)
        if self._policies.records_trace:
            try:
                self._scope.context.tracing.start(screenshots=True, snapshots=True)
                self._trace_started = True
            except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
                logging.getLogger(_LOG).warning("开启 trace 录制失败（已忽略）：%s", exc)
        return self

    def capture(
        self,
        *,
        reason: str,
        message: str = "",
        page: Any = None,
        target: Any = None,
    ) -> Optional[Any]:
        """采集一份证据包（失败当场 / ``capture=always`` 的每个用例）。

        :param page: **失败发生的那一页**；调用方（pytest 钩子）传失败时的活动页，
            多标签场景下这与「标签列表的最后一页」可能不是同一页
        :returns: :class:`~ui_ops.evidence.bundle.EvidenceBundle`；策略为 ``off`` 或采集本身出错时 ``None``
        """
        if not self._policies.captures_evidence(failed=True):
            return None
        try:
            bundle = self._scope.capture(
                reason=reason,
                page=page,
                target=target,
                message=message,
                screenshot=self._policies.wants_screenshot(),
            )
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("失败取证出错（已忽略，不影响用例结果）：%s", exc)
            return None
        # ``test_id`` 由调用方（本层）填进证据包：collector 不认识 pytest 的 nodeid。
        bundle = replace(bundle, test_id=self._test_id)
        self._bundles.append(bundle)
        self._save_bundle(bundle)
        return bundle

    def screenshot_now(self, *, name: str = "screenshot-always") -> Optional[str]:
        """给**通过**的用例补一张截图（``screenshot=always`` 策略）。

        与失败路径分开：失败时的截图属于证据包（走 :meth:`capture`），
        这里只服务「每个用例都留一张图」的诉求，避免失败用例截两张。
        """
        try:
            page = self._scope.page
            data = page.screenshot()
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("always 截图失败（已忽略）：%s", exc)
            return None
        path = self._write_bytes(name, data, suffix=".png")
        if path:
            self._screenshots = self._screenshots + (path,)
        self._attach(name, data, mime="image/png")
        return path

    def stop_trace(self, *, failed: bool) -> Tuple[str, ...]:
        """停 trace 并按策略留文件。**必须在 context 关闭之前调用。**

        为什么必须拆成两步（Phase 5 实测出来的顺序约束）：

        * ``tracing.stop()`` 是一条协议往返，**context 关掉之后就调不动了**
          —— Playwright 会抛 ``Target page, context or browser has been closed``，
          于是「失败用例的 trace」永远留不下来（本阶段第一版就是这样，
          真浏览器演示里立刻报了出来）；
        * 而视频产物恰恰相反：**引擎是在关闭那一刻才把视频写完的**，
          读早了只会拿到空路径。

        所以收尾被有意拆成「关之前」与「关之后」两段，由调用方按时序各调一次。
        """
        kept: list = []
        kept.extend(self._finish_trace(failed=failed))
        return tuple(kept)

    def collect_video(self, *, failed: bool) -> Tuple[str, ...]:
        """读视频产物并补齐截图账目。**必须在 context 关闭之后调用**（见 :meth:`stop_trace`）。"""
        kept: list = []
        kept.extend(self._finish_video(failed=failed))
        if self._screenshots:
            kept.append("screenshot")
        return tuple(kept)

    def finish(self, *, failed: bool) -> Tuple[str, ...]:
        """一步收尾（先停 trace、再读视频）：给**没有时序约束**的调用方与测试用。

        pytest 插件不用它——插件的夹具 teardown 天然把「关之前 / 关之后」分开，
        用 :meth:`stop_trace` + :meth:`collect_video` 各调一次才符合上面的时序要求。
        若拿它去替代那两步（例如在 context 已关闭之后才调），trace 会**静默丢失**
        （只留一条 warning），所以这里把话写在文档里而不是让人去猜。

        :param failed: 这一次用例失败了吗（由 pytest 的报告钩子判定后传进来；
            本层不 import pytest，也不自己猜）
        :returns: 留下的产物名字（trace / video / screenshot），顺序稳定便于断言
        """
        kept: list = []
        kept.extend(self.stop_trace(failed=failed))
        kept.extend(self.collect_video(failed=failed))
        return tuple(kept)

    # ── 内部：trace ─────────────────────────────────────────────────────────
    def _finish_trace(self, *, failed: bool) -> list:
        """停 trace：``on`` 与「失败且 retain-on-failure」留文件，其余**原地丢弃**。"""
        if not self._trace_started:
            return []
        tracing = None
        try:
            tracing = self._scope.context.tracing
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("读取 tracing 能力失败（已忽略）：%s", exc)
            return []
        keep = self._policies.keeps_trace(failed=failed)
        path = self._product_path("trace", ".zip") if keep else None
        try:
            tracing.stop(None if path is None else str(path))
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("结束 trace 录制失败（已忽略）：%s", exc)
            return []
        self._trace_started = False
        if path is None:
            return []
        self._trace_path = str(path)
        self._attach_file("trace", path, mime=MIME_ZIP)
        return ["trace"]

    # ── 内部：video ─────────────────────────────────────────────────────────
    def _finish_video(self, *, failed: bool) -> list:
        """读视频产物：**必须在 context 关闭之后**（引擎保证关闭时才写完）。

        不留的（``on`` 之外的策略、或 ``retain-on-failure`` 下的成功用例）**当场删掉**——
        磁盘上留一堆成功用例的录像，等于让「查看产物」这件事失去意义。
        """
        paths = self._video_paths()
        if not paths:
            return []
        keep = self._policies.keeps_video(failed=failed)
        if not keep:
            for item in paths:
                try:
                    Path(item).unlink(missing_ok=True)
                except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
                    logging.getLogger(_LOG).warning("删除多余视频失败（已忽略）：%s", exc)
            return []
        self._videos = tuple(paths)
        for item in paths:
            self._attach_file("video", Path(item), mime=MIME_WEBM)
        return ["video"]

    def _video_paths(self) -> Tuple[str, ...]:
        """尽最大努力取视频产物（没开录制 / 不支持 / 已消失都返回空元组）。"""
        try:
            return tuple(str(item) for item in self._scope.context.video_artifacts())
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("读取视频产物失败（已忽略）：%s", exc)
            return ()

    # ── 内部：落盘与附加 ────────────────────────────────────────────────────
    def _product_path(self, name: str, suffix: str) -> Optional[Path]:
        """产物路径；没有配置目录时返回 ``None``（调用方据此改为「不落盘」）。"""
        if self._directory is None:
            return None
        return self._directory / f"{name}{suffix}"

    def _write_bytes(self, name: str, data: Any, *, suffix: str) -> Optional[str]:
        """把字节写到产物目录；没配置目录时返回 ``None``（内容仍会进报告）。"""
        path = self._product_path(name, suffix)
        if path is None or data is None:
            return None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes(data))
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("写入产物 %s 失败（已忽略）：%s", path, exc)
            return None
        return str(path)

    def _save_bundle(self, bundle: Any) -> Tuple[str, ...]:
        """证据包落盘（截图 / DOM / JSON）；没配置目录时跳过。"""
        if self._directory is None:
            return ()
        try:
            return tuple(bundle.save(self._directory, prefix="evidence"))
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("证据包落盘失败（已忽略）：%s", exc)
            return ()

    def _attach_file(self, name: str, path: Path, *, mime: str) -> None:
        """附加一个**文件**产物：恒附路径（文本），文件不超过上限时再附字节。"""
        self._attach(f"{name} 路径", str(path), mime=MIME_TEXT)
        try:
            size = path.stat().st_size
        except Exception:  # noqa: BLE001 - 文件可能已经被移动/删除
            return
        if size > MAX_ATTACH_BYTES:
            logging.getLogger(_LOG).info(
                "%s 产物 %s 超过附加上限（%d > %d 字节），只附路径", name, path, size, MAX_ATTACH_BYTES
            )
            return
        try:
            self._attach(name, path.read_bytes(), mime=mime)
        except Exception as exc:  # noqa: BLE001 - 见类文档第 1 条
            logging.getLogger(_LOG).warning("读取产物 %s 失败（已忽略）：%s", path, exc)

    def _attach(self, name: str, content: Any, *, mime: str = MIME_TEXT) -> None:
        """经 :class:`~ui_ops.evidence.reporter.Reporter` 协议附加一份材料。

        **只认协议、不认 Allure**：没有报告后端时 ``NullReporter`` 什么都不做，
        因此这条路径在裸环境里也照常跑完（phase-5 清单第 15 条）。
        """
        reporter = self._reporter
        if reporter is None:
            return
        try:
            reporter.attach(name, content, mime=mime)
        except Exception as exc:  # noqa: BLE001 - 报告是附加价值，坏了不该打断清理
            logging.getLogger(_LOG).warning("附加 %s 失败（已忽略）：%s", name, exc)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return (
            f"<ScopeRecording test_id={self._test_id!r} dir={self._directory} "
            f"trace={'已录' if self._trace_started else '未录'} videos={len(self._videos)}>"
        )


def cleanup_directory(policies: EvidencePolicies, test_id: str, *, worker: str = "") -> None:
    """删除某个用例的产物目录（重跑 / 失败重试前清理上一次的残留）。

    单独抽成函数而不是塞进 :class:`ScopeRecording`：清理是**幂等的外部动作**，
    与「本次录制」没有共享状态。
    """
    directory = policies.directory_for(test_id, worker=worker)
    if directory is None:
        return
    try:
        shutil.rmtree(directory, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 - 清理失败不是致命问题
        logging.getLogger(_LOG).warning("清理产物目录 %s 失败（已忽略）：%s", directory, exc)


def policies_from_mapping(values: Mapping[str, Any]) -> EvidencePolicies:
    """从一份「可能含 ``None``」的映射构造策略（``None`` 表示该项没被配置，用默认值）。

    这是配置来源优先级（默认 < ini < CLI < 用例标记）的**组装点**：
    上层逐个来源把值填进同一个 dict，最后在这里一次性物化成不可变对象，
    字段校验只发生一次（未知键、非法取值都在这里报出来）。
    """
    known = {item.name for item in fields(EvidencePolicies)}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ConfigError(f"证据策略不认识这些字段 {unknown}；可用字段见 {sorted(known)}")
    filtered = {key: value for key, value in values.items() if value is not None}
    return EvidencePolicies(**filtered)
