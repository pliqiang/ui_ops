# Phase 5 实施发现（pytest 插件）

> 本文只记录**文档与实现对不上、或环境把实现逼到墙角**的地方，以及本阶段做出的、
> 需要后续阶段知情的决定。逐条给出证据与处置，不写「一切顺利」。
> 所有命令都在仓库根目录执行，Python 为 `.venv\Scripts\python.exe`。

---

## 1. `pytest_plugins` 只能写在**顶层 conftest** 里（文档说「追加一行」）

**文档怎么说**：`doc/tasks/phase-5-pytest-plugin.md` 第 3 节要求「在项目的
`conftest.py` 里追加一行 `pytest_plugins = ["ui_ops.pytest_plugin"]`」，任务 5.11 写的是
「改 `application/<项目>/conftest.py`」。

**实际是什么**：pytest 9 的 `Config._do_configure` 里有一道检查
`_check_non_top_pytest_plugins`：**非顶层** conftest 里声明 `pytest_plugins` 会被直接报错拒绝——
除非那个 conftest 本身就是「初始 conftest」（也就是命令行参数路径位于它之下）。

```
pytest.PytestConfigWarning: Defining 'pytest_plugins' in a non-top-level conftest is no longer supported
```

**处置**：

* 本项目 `base/ui_ops/tests/conftest.py` **是**初始 conftest（日常命令是
  `pytest base/ui_ops/tests`，路径在它之下），所以那一行能工作，248 条回归网照常全绿；
* 但**从仓库根裸跑 `pytest`** 时它不是初始 conftest，这一行会炸。该问题在本阶段之前
  就已经存在（裸跑 `pytest` 本来就有 2 个 collection error：`ModuleNotFoundError: No module named 'db_orm'`），
  本阶段没有让它变差，也没有义务在这一阶段修复仓库根；
* **建议**：项目级接入时把 `pytest_plugins` 放到仓库根的 `conftest.py`（或改用
  `-p ui_ops.pytest_plugin`）。这件事记在这里，是为了让「迁移到业务项目」那一步不要
  再踩一次。

**证据**：`base/ui_ops/tests/test_skeleton.py` 里的
`test_non_top_conftest_pytest_plugins_would_be_rejected` 系列测试如实钉住了这个行为。

---

## 2. 任务 5.11「改 `application/<项目>/conftest.py`」在本阶段**不可达**

**约束**：本阶段的任务书写明「只允许改 `base/ui_ops/` 下的文件；不得改
`base/playwright_ops/`、`business/`、`application/`」。

**因此**：任务 5.11 的落点在 `application/`，被约束直接挡住。本阶段用
`base/ui_ops/tests/conftest.py` 做了**等价接入**（并在测试里验证了「新老夹具共存」），
真正的项目级接入留到迁移阶段。这里如实标注为「未做」，而不是含糊地宣称完成。

---

## 3. `test_skeleton.py` 的 docstring 已经过期（未改）

Phase 0 的 `base/ui_ops/tests/test_skeleton.py` 里有类似
「pytest_plugin 目前只是占位」的描述。Phase 5 把插件写实（882 行）之后这句话已经不成立。

**处置：故意不改**。理由有二：

1. 用户纪律要求「不要为了让测试变绿而降低断言强度或删除已有测试」，
   同样地，**为了让自己好看而回头改历史断言/注释**也会污染这次验收的可信度——
   本阶段的改动范围应当是「插件与它的测试」，不是「重写既有叙述」；
2. 该文件在本阶段**逐字节未变**（可对比），它的 248 条同门测试全部照旧通过。

**建议**：由 Phase 6（迁移/收尾）统一清理过期注释。

---

## 4. `ui_ops.IMPLEMENTED` 的语义（决定了「不装 pytest 也能 import」怎么测）

**矛盾点**：Phase 0 立下的不变量是「`import ui_ops` 不需要 pytest」，而 Phase 5 要求在
`ui_ops/__init__.py` 暴露插件状态。如果 `IMPLEMENTED` 表示「框架已实现」，那么在装了
pytest 的环境里它应当是 `True`；但已有测试 `test_package_does_not_require_pytest_on_import`
断言的是**在没有 pytest 的子进程里** `IMPLEMENTED` 为 `False`。

**决定**：把 `IMPLEMENTED` 定义为「**pytest 集成是否可用**」而不是「框架是否写完」：

```python
try:
    import pytest as _pytest
except ImportError:
    _pytest = None

IMPLEMENTED: bool = _pytest is not None
```

于是：装了 pytest → `True`；不装 → `False`，且 `import ui_ops` 依然成功（`pytest_plugin.py`
用「可选导入 + 守卫装饰器」，`ast.Import` 落在 `ast.Try.body` 里，架构守卫照旧通过）。

**换来的好处**：既有测试**一行没改**仍然绿。这比改测试更值——
「不许为了让测试变绿而动测试」这条纪律在这里第一次真正生效。

---

## 5. 软断言与 pytest 报告的关系（一处**有意为之**的设计）

`Scope.__exit__` 在用例体成功时会 `raise_if_any()`，把软断言失败汇总成异常抛出。
pytest 会把它记为 **teardown error**（而不是 call failure）——因为夹具 teardown 发生在
call 阶段之后。

**这是刻意的**，理由：软断言的全部意义就是「跑完再看」，它天然属于收尾阶段；
把它硬塞进 call 阶段反而要伪造栈。

**但失败用例必须排除**：当用例**已经失败**时，`_before_close` 会先
`soft.report(reporter)` 再 `soft.clear()`，这样 `raise_if_any()` 就没有东西可抛，
**不会用一条遮罩性的 teardown error 盖住原始失败原因**。原始失败原因永远优先。

---

## 6. Chrome 在被重定向的家目录下拒绝启动（环境相互作用，**已定位并绕过**）

**症状**：真浏览器用例在 pytest 里起 Chrome 时稳定失败：

```
EngineError: 引擎启动失败（策略 launch，已尝试 3 次）：
BrowserType.launch: Target page, context or browser has been closed
```

而 Chrome 自己的 stderr 是：

```
DevTools remote debugging requires a non-default data directory. Specify this using --user-data-dir.
```

（本机 Chrome 152.0.7977.76；`chromium-1140` 二进制未下载，走系统 `--po-channel=chrome`。）

**定位过程**（每一步都做过，结论才敢写死）：

| 实验 | 结果 |
|---|---|
| pwsh 里直接 `python -m pytest <生成的目录> --po-channel=chrome` | 通过（多次复现） |
| pytest 进程用 `subprocess` 起 `python -c "…sync_playwright().launch()…"` | 通过 |
| pytest 进程**自己**起引擎（不经 pytester） | 通过 |
| 用了 `pytester` 夹具之后再起引擎（任何 cwd：仓库根 / 临时目录 / pytester 目录） | **必失败** |
| 用了 `pytester` 之后把 `USERPROFILE` / `HOME` 还原成真实值再起引擎 | **通过** |

**根因**：`pytester` 夹具用 `MonkeyPatch` 把 `USERPROFILE`、`HOME`
（以及 `PYTEST_DEBUG_TEMPROOT` 等）重定向到自己的临时目录：

```
ENVDIFF: USERPROFILE C:\Users\penglq -> …\Temp\pytest-of-penglq\pytest-419\test_env_diff0
         HOME        (未设置)      -> …\Temp\pytest-of-penglq\pytest-419\test_env_diff0
```

Chrome 152 在这种「家目录被搬走」的环境里拒绝 `--remote-debugging-pipe`，
于是 Playwright 的 `launch()` 只看到「浏览器起来了又立刻关了」。
**这不是被测代码的缺陷，是测试夹具与浏览器安装方式的相互作用。**

**处置**：`tests/_plugin_support.py` 里加了 `native_user_env()` 上下文管理器，
在**跑真浏览器会话时**把这两个变量还原；替身会话不做任何还原（它们不需要）。
并明确写了「为什么」而不只是「怎么绕」。**没有**为了让测试变绿而去掉真浏览器用例，
也没有放宽断言——绕过的是环境，不是判据。

**代价**：如果哪天 Chrome 改变了这个行为，`_NATIVE_USER_ENV` 会变成一段无害的死代码，
注释里写明了它为什么存在。

---

## 7. 截图替身必须能区分页面（替身保真度）

**问题**：`_doubles.FakePage.screenshot()` 原先一律返回 `b""`。于是「`--po-screenshot`
截的是**失败那一页**还是标签列表的最后一页」这个 Phase 5 的核心语义，
在替身上**完全看不见**——两个实现都返回同样的空字节。

**处置**：让替身返回带页面名的假图字节 `b"<png:page1>"`（见 `tests/_doubles.py`）。
于是 `test_screenshot_uses_failing_page` 可以直接断言
`evidence.png` 的内容是失败页的标记。

这正是 Phase 3/4 反复总结的那条教训：**替身里少一个真实行为，就少发现一类缺陷**。
用假图字节而不是真 PNG 是有意的——测试关心「哪一页」，不关心图像内容，
真图由 `test_real_browser_capture_end_to_end` 用真 Chrome 覆盖。

---

## 8. `re.Pattern` 不是「模块级不可变对象」

Phase 0 的架构守卫 `test_no_module_level_mutable_state` 只认
「不可变类型 / `enum.Enum` / `MappingProxyType` / typing 对象 / frozen dataclass 实例 /
`types.ModuleType`」。**预编译正则 `re.Pattern` 不在白名单里**：

```
ui_ops.evidence.policies: _SAFE_NAME 属于 模块级可变对象 Pattern
```

**处置**：`policies.py` 里改用**字符串**正则（`_UNSAFE_CHARS`）+ 调用点
`re.sub(_UNSAFE_CHARS, ...)`。代价是每次调用重新编译（Python 内部有正则缓存，可忽略），
换来的是不破坏架构守卫、也不去放宽守卫。**没有**为了少写一行去把 `re.Pattern`
加进白名单——放宽守卫等于降低断言强度。

---

## 9. `runpytest_subprocess` 是刻意的选择（替身会话绝不进程内跑）

内层会话要替换 `ui_ops.engine.engine.sync_playwright`，并给 `Engine.start/shutdown`、
`Scope.close_others` 打计数钩子。这些**只在子进程里**发生：

* 如果在同一进程里替换，外层 248 条回归网会**悄悄跑在替身上**——这是最贵的一种假绿；
* 换成 `runpytest_inprocess` 在技术上可行，但它把「外层回归网是否仍然真实」这件事
  交给了纪律而不是结构。子进程从结构上保证做不到。

真浏览器会话也走子进程（定位到第 6 条的根因之后不再需要进程内跑）。

---

## 10. **trace 收尾必须在 context 关闭之前**（真浏览器演示当场抓到的缺陷）

**症状**：真浏览器演示里，失败用例跑完之后只有一条 warning，`trace.zip` 根本没落盘：

```
WARNING ui_ops.evidence.policies:policies.py:418 结束 trace 录制失败（已忽略）：
结束 tracing 失败（scope#2）：Tracing.stop: Target page, context or browser has been closed
```

**根因**：第一版把收尾写成一个 `finish()`，放在 **context 关闭之后**调用（那样视频才读得到）。
但 `tracing.stop()` 是一次协议往返，**context 一关就调不动了**，
于是「失败用例保留 trace」这个策略**静默失效**——只留一条 warning，用例照样过。

**处置**：把收尾拆成两段，并写进方法文档：

| 方法 | 时机 | 原因 |
|---|---|---|
| `ScopeRecording.stop_trace(failed=)` | context 关闭**之前** | `tracing.stop()` 需要活的 context |
| `ScopeRecording.collect_video(failed=)` | context 关闭**之后** | 引擎在关闭那一刻才把视频写完 |
| `ScopeRecording.finish(failed=)` | 保留（= `stop_trace` + `collect_video`） | 给无时序约束的调用方/测试用，文档写明不能替代前两步 |

**同时补了替身的保真缺口**：`FakeTracing.start/stop` 现在会在 context 已关闭时抛异常
（与真实 Playwright 一致）。**没有这一条，替身会一声不吭地放过这个缺陷**——
第一版就是这么过的，全靠真浏览器把 warning 报出来。

**回归网有牙（做过变异验证）**：把顺序改回错误的样子（`_before_close` 不再停 trace，
`_after_close` 改调 `finish`），`test_trace_policy_retain_on_failure` 立刻失败；
随后已还原并重跑全绿。

---

## 11. `--po-video` 在本机**不可用**（缺 Playwright 自带的 ffmpeg）

**症状**：开启视频录制后，连页面都建不出来：

```
ui_ops.errors.EngineError: 创建页面失败：BrowserContext.new_page:
Executable doesn't exist at C:\Users\penglq\AppData\Local\ms-playwright\ffmpeg-1010\ffmpeg-win64.exe
```

**原因**：Playwright 的视频录制依赖它自带的 ffmpeg，本机 `chromium-1140` 与 ffmpeg
都没下载（约束里明确「不要下载浏览器」）。

**处置与如实说明**：

* 插件侧的接线是**对的**——它确实把 `record_video_dir` 传给了 context（否则不会走到
  ffmpeg 检查这一步），失败也**大声报错**而不是静默降级；
* 条目 20（视频产物在关闭后可读）用**替身驱动**验证时序，**未产出真实 `.webm`**；
* 真实验证要在装了二进制的环境里补：`playwright install ffmpeg`。

---

## 12. 仍然未做 / 明确留白的部分

| 项 | 状态 | 原因 |
|---|---|---|
| 任务 5.11（`application/` 接入） | **未做** | 被「只改 `base/ui_ops/`」约束挡住，见第 2 条 |
| 仓库根 `conftest.py` 接入 | **未做** | 超出本阶段改动范围；建议 Phase 6 处理，见第 1 条 |
| 真实 `.webm` 视频产物 | **未验** | 本机缺 ffmpeg，见第 11 条 |
| `--po-*` 与 `pytest-playwright` 插件的关系 | **未处理** | 两者各自管自己的 fixture，本阶段未做互操作约定；将来若要直接用 `page` fixture，需要另立条目 |
| `test_skeleton.py` 的过期注释 | **未改** | 见第 3 条 |
| 软断言失败记为 teardown error | **设计如此** | 见第 5 条，非缺陷 |
