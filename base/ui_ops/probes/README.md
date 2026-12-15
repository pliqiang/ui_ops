# 探针（原始证据）

这些脚本是 `base/ui_ops/CLOAKBROWSER_API_REVIEW.md` §十–§十二 与
`doc/architecture/07-launch-profiles.md` §三 的**原始证据**。
保留它们的目的：**结论可以被独立复现，而不是只留下一句断言。**

两组内容：

| 组 | 归属 | 脚本 |
|---|---|---|
| **R5：CloakBrowser 兼容性** | `07` §三 / `CLOAKBROWSER_API_REVIEW.md` | `_probe_humanize*` / `_probe_coexist` / `_probe_route_a` / `_probe_stealth_source` / `_probe_lifecycle` / `_probe_asset_lifecycle` / `_probe_launch_close` / `_probe_pid_leak_check` |
| **R9：屏幕适应（全屏 / 固定大小）** | `07` **§十五**（决策 **C12**） | `_probe_screen_adaptation`（无头）/ `_probe_screen_adaptation_headed`（有头） |
| **R10：Clock × 反检测** | `engine/capabilities.py` 的 `Clock` 守卫 / `03` 篇的时间控制一行 | `_probe_clock_stealth` |

## 运行环境

**两个解释器都可以跑，但必须说明跑在哪个上** ——
因为这决定了结论对应的是哪一对 **(Playwright × 二进制)**：

| 解释器 | Playwright | cloakbrowser | 用途 |
|---|---|---|---|
| 项目 `.venv` | **1.48.0** | 0.4.3（R8 起装入） | **框架钉住的那一版**；`doc/architecture/07-launch-profiles.md` §13.6.6 的 B 路线 |
| `D:\miniconda3` | 1.56.0 | 0.4.3 | 原 R5 证据的来源（当时 `.venv` 还没装 cloakbrowser） |

```powershell
# 推荐：用项目解释器跑（结论直接对应框架钉住的 Playwright 版本）
$env:PYTHONIOENCODING="utf-8"
.venv\Scripts\python.exe base\ui_ops\probes\_probe_route_a.py

# 也可以（原 R5 证据的那一版）
D:\miniconda3\python.exe base\ui_ops\probes\_probe_route_a.py
```

### 依赖（缺了会让结论**退化成定性**，必须留意）

| 包 | 谁需要 | 缺了会怎样 |
|---|---|---|
| `cloakbrowser` | 除 `_probe_stealth_source.py` 之外全部 | 直接 import 失败 |
| `psutil` | `_probe_lifecycle.py`、`_probe_launch_close.py`、`_probe_pid_leak_check.py` | ⚠️ **`_probe_lifecycle.py` 会打「(无 psutil)」并静默跳过所有进程数**，看起来跑通了其实没有进程证据 |
| Playwright 自带 Chromium | 各探针的**对照组**（C1–C3 / native） | 对照组起不来（`Executable doesn't exist`）—— 装：`.venv\Scripts\python.exe -m playwright install chromium` |

前两个已在根 `pyproject.toml` 里声明为可选组（`stealth` / `probes`），
并被 `uv.lock` 锁定。**安装用 `uv pip install`，不要用 `uv sync`**：

```powershell
uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==0.4.3"
uv pip install --python .venv\Scripts\python.exe psutil
.venv\Scripts\python.exe -m playwright install chromium
```

> ⚠️ **`uv sync` 在本仓库是破坏性的**：`.venv` 是**超集**环境，还装着 `desktop/` 的
> PySide6 / PyInstaller / matplotlib 栈，而它们不在本项目锁文件里 —— `uv sync`
> 会把它们卸掉（实测不带可选组卸 21 个包、带上卸 19 个），可选组救不了这一点。
> 详见 `doc/architecture/07-launch-profiles.md` §13.6.6。

**为什么 `.venv` 里现在装了它**：R8 的「反向铆钉」发现
「框架测试跑在 1.48.0、独立二进制探针跑在 1.56.0」——
两个事实各自为真，但 `(1.48.0, 独立二进制)` 这一对**从没验过**。
按 §13.6.6 的 B 路线把 `cloakbrowser` 装进 `.venv` 并重跑全部探针，
结论逐条复现，于是那一对正式进入 `ui_ops/engine/compat.py` 的 `TESTED_PAIRS`。

⚠️ 装的时候用 `--no-deps`：不是图省事，而是**保证 Playwright 不被碰**
（它的 `requires_dist` 是 `playwright>=1.40`，上界敞开）。
装完必须核对 `playwright` 仍是 `1.48.0`。

## 脚本清单

| 脚本 | 回答的问题 | 关键结论 |
|---|---|---|
| `_probe_humanize.py` | `humanize=True` 会不会破坏我们的 adapter 契约？ | **会**：多匹配静默点第 1 个；`button="right"` 变左键；`position` 被丢弃；异常脱离 Playwright 体系；`Locator` 类被进程级改写 |
| `_probe_humanize_cost.py` | `humanize` 的性能代价？ | 单次 click 中位数 **33.4ms → 4165.3ms**（约 125×，8 次已 warm-up） |
| `_probe_coexist.py` | `cloakbrowser.launch()` 能否与我们自己的驱动共存？ | **不能**（5 个场景，跑法见下）。⚠️ **机制**：错误文本是 `It looks like you are using Playwright Sync API inside the asyncio loop` —— 是 `cloakbrowser` 0.4.3 **在内部留下了一个 asyncio 事件循环**，此后同线程的任何 sync API 调用都会失败；**不是**「驱动槽位被占」（那个说法是早期的错误概括，1.48.0 与 1.56.0 上错误文本逐字相同） |
| `_probe_route_a.py` | 「我们的驱动 + 它的二进制」这条路线可行吗？ | **可行**：拿到全部 stealth 收益，同驱动下还能并发 2 实例 |
| `_probe_stealth_source.py` | stealth 收益到底来自哪里？ | **100% 来自打过补丁的二进制，0% 来自 args**（C1=C2=C3 ≠ C4） |
| `_probe_lifecycle.py` | 二进制路线引入新生命周期语义了吗？ | **没有**：`browser.close()` 真回收进程（6→0）；驱动可串行/并发复用；`pw.stop()` **幂等** |
| `_probe_asset_lifecycle.py` | `binary_info()` 与 `ensure_binary()` 的副作用差别？ | `binary_info()`：httpx 请求 **0**，零副作用 ✅<br>`ensure_binary()`：**请求 PyPI** + stderr 警告 + 可能后台下载新版本 ⚠️ |
| `_probe_launch_close.py` | 换 `executable_path` 会改变 Playwright 的启动/关闭语义吗？ | **不会**：两组浏览器根进程的**父进程都是同一个 `node.exe`（Playwright 驱动）**；`browser.close()` 都 0 残留 |
| `_probe_pid_leak_check.py` | `close()` + `pw.stop()` 后有进程泄漏吗？ | **零泄漏**（按 exe 路径分桶：我们 6→0，用户自己的 Chrome 29→29 不受影响） |
| `_probe_screen_adaptation.py` | 视口是 **context 级**还是 **page 级**？两种模式各拿到什么？ | **page 级**：`page.set_viewport_size()` 只改调用它的那一页；`target=_blank` 新页继承 context 初值；无头 + `no_viewport` 只有 **800×600**；`viewport` + `no_viewport=True` 同时给**不报错**（inner 1920 / outer 800） |
| `_probe_screen_adaptation_headed.py` | 「全屏」与「固定大小」的真实窗口差别？ | 固定视口 ⇒ 窗口被调成视口大小、`screen` 被顶掉、**DPR 1.25→1**；`viewport` + `--start-maximized` ⇒ **谁都不生效**（inner 1920 / **outer 1011**）；`--window-size` 在固定视口下**被静默覆盖**。⚠️ **会弹窗口** |
| `_probe_clock_stealth.py` | Playwright 的 `Clock` 会不会破坏 CloakBrowser 的反检测特征？ | **会，两个模式都会**：`Date` / `setTimeout` / `setInterval` / `requestAnimationFrame` / `performance.now` 等**六个时间 API 全部不再是原生实现**（`Function.prototype.toString` 不再含 `native code`）。而且官方**推荐**的 `set_fixed_time` 反而最差 —— 它还额外造出 `Date`−`performance` 的**持续漂移**（1.2s 内 Δ=−1210ms），而 `install` 是自洽的。⇒ `Clock` 在反检测档位下**硬拒绝** |

`_probe_humanize.html` 是被测页面（多匹配 + 右键 + 输入框）。

> ⚠️ `_probe_asset_lifecycle.py` **全程 patch 掉 `httpx.get` 与 `_download_and_extract`**，
> 不发真实网络请求、不下真实载 —— 可安全反复运行。
> **这是刻意的**：它要证明的正是「哪些调用会发网络请求」，
> 所以必须在不真的发请求的前提下测出来。

## `_probe_coexist.py` 的 5 个场景（**必须逐个独立进程运行**）

```powershell
foreach ($s in @("1_own_first","2_cloak_first","3_relaunch","4_two_live","5_our_launch_after")) {
  .venv\Scripts\python.exe base\ui_ops\probes\_probe_coexist.py $s
}
```

**为什么必须独立进程**：被测的就是「同线程的事件循环被留下后还能不能再用 sync API」，
同进程连跑会互相污染，得到的结论无效。

**预期结果**：场景 1 / 2 / 4 / 5 **失败**，场景 3（只串行 `launch → close → launch`）**成功**。

## 结论失效条件

> **当前实测基线（2026-09-19）**：`cloakbrowser **0.5.10**` × `playwright 1.62.0` ×
> 二进制 `146.0.7680.177.5`。此前的 0.4.3 结论**已逐条复现**（本节末有对照），
> 因此下面那批结论在 0.5.10 上仍然成立。
>
> **到期判据是机械的**：`tests/test_version_pairing.py` 会在
> 「本机包版本 ≠ `TESTED_PAIRS` 里为当前 Playwright × 独立二进制记录的那个版本」时**变红**，
> 并在消息里列出要重跑哪些探针。**不要靠人记着版本。**

**升级后这些结论必须重跑**（并用重跑结果更新
`ui_ops/engine/compat.py` 的 `TESTED_PAIRS` —— 版本一变，实测组合就变了）：

* `_probe_humanize.py`（四项契约）
* `_probe_coexist.py`（五场景）
* `_probe_stealth_source.py`（四组对照）
* `_probe_lifecycle.py`（进程回收 + 驱动复用 + `pw.stop()` 幂等性）
* `_probe_asset_lifecycle.py`（`binary_info()` 零副作用 + `ensure_binary()` 的网络面）
* `_probe_launch_close.py`（父进程归属 + 换二进制的启动/关闭对照）
* `_probe_pid_leak_check.py`（进程泄漏，按 exe 路径分桶）

### 一键自助升级：`_probe_upgrade_contract.py`（2026-09-19 新增）

上面那份清单是**给人看的**，而升级需要**机器可执行**的判据。因此新增一个
**契约探针**，它只检查那些「升级前后必须保持不变」的**结构性事实**，
并按退出码回答「这一版能不能用」：

```powershell
# 升级前：看当前是什么状态（也应全绿）
.venv\Scripts\python.exe base\ui_ops\probes\_probe_upgrade_contract.py

# 装新版（--no-deps 保护 playwright）→ 再跑一次
uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==<新版>"
.venv\Scripts\python.exe base\ui_ops\probes\_probe_upgrade_contract.py
# exit 0 = 私有面契约全部成立，可以只更新 TESTED_PAIRS 收口
# exit 1 = 有契约被破坏 → 按消息里的指引处理（或回滚）
```

它检查的**七项契约**（全部是 `backend.py` 实际依赖的面）：

| # | 契约 | 破坏的后果 |
|---|---|---|
| 1 | 包可导入 + `binary_info()` 可调 | `backend` 直接不可用 |
| 2 | `CHROMIUM_VERSION` + `config.get_chromium_version()` 可读 | 取不到期望版本 → 无法钉版本 |
| 3 | `binary_info()` 的**键形状**不变（7 个键全在） | `version_status()` 报出错误事实 |
| 4 | `binary_info()` **零网络活动**（patch 掉 httpx 后调） | 纯读入口产生副作用 |
| 5 | `download.get_binary_path(version=)` 仍在 | 钉住的二进制路径解析失败 |
| 6 | `download._download_and_extract(version=)` 仍在 | **无法下载指定版本**（公开面无等价入口） |
| 7 | `get_default_stealth_args()` 同形态（no-sandbox + fingerprint + platform） | 反检测参数丢失 |

**它不检查的**：反检测**效果**本身（那要跑 `_probe_stealth_source` 等重探针，
需要真浏览器、分钟级）。契约探针是**秒级的第一道闸**——
它回答「接口还在不在」，不回答「效果还好不好」。
两者分工写在探针自己的 docstring 里，避免被误当成「升级验证全部完成」。

**屏幕适应那一组还有第二条失效条件**（与 CloakBrowser 无关）：
它的数字与 **Playwright 版本 + 显示器的分辨率 / 缩放比** 强相关。
换机器、换缩放比（100% / 125% / 150%）或升 Playwright 之后，
`_probe_screen_adaptation_headed.py` 的 A–E 五行应当重跑并更新 `07` §15.3 的表
—— 本仓目前只验过 **windows-x64 + 2048×1280 @ DPR 1.25** 这一种组合
（与 §13.6.6「`TESTED_PAIRS` 是平台相关的」同一个教训）。

## ⚠️ 数进程必须做基线差并按路径分桶

`_probe_launch_close.py` 第一版末尾打出过「`pw.stop()` 后残留 30 个」——
**那是探针 bug**：它没做基线差，把**用户自己开着的 Chrome**（本机 29 个）算成了我们的泄漏。
`_probe_pid_leak_check.py` 按 `exe` 路径分桶后证明**我们的是 0**。

**写这类探针时：先取基线快照，再按 `exe` 路径把「我们的」与「用户环境的」分开。**
否则会把用户的环境误判成框架的泄漏 —— 这是**假阳性**，比漏报更费时间。

### ⚠️ 按 `exe` 路径分桶还不够：双方都是 `chrome.exe` 时要按**命令行**分桶

上面的教训只解决了一半 —— 它靠 `exe` 路径区分「我们的 cloakbrowser」与
「用户的 Chrome」。**但当两边的可执行文件都叫 `chrome.exe` 时（`channel="chrome"`
就是这种情况），`exe` 路径分不开它们。**

这个坑在**测试套件**里真的踩到了：`test_pytest_plugin.py` 的
「会话结束后无残留进程」原先用**全局 `chrome.exe` 前后差集**，
于是用户在测试窗口里新开一个标签页（产生新的 renderer 进程 PID，且永不消失）
就会把框架报成「泄漏」。实测 6 次全量里失败 2 次，而同期用户的
`chrome.exe` 数量在 0 ↔ 29 之间变化 —— 相关性完全吻合。

**正确判据**（已落地在 `test_pytest_plugin.py` 的 `_is_our_cmdline`）：
按**命令行**分桶，判据是 `--user-data-dir` **落在系统临时目录下**，
因为实测我们三种启动形态（`channel="chrome"` / Playwright 自带 chromium /
cloakbrowser 二进制）的**全部**进程都带
`--user-data-dir=%TEMP%\playwright_chromiumdev_profile-*`，
而用户自己的 Chrome 指向 `%LOCALAPPDATA%\Google\Chrome\User Data`。

**两个反直觉的细节**（都是实测踩出来的）：

* `--remote-debugging-pipe` / `--headless` / `--enable-automation`
  **只出现在根进程**上，子进程只继承 `--user-data-dir` ——
  用它们当判据会漏掉我们自己的子进程（**假阴性**，比假阳性更危险）；
* 不要硬编码 Playwright 的临时 profile 前缀：那是它的实现细节，一改名判据就
  永远返回 `False`，于是「没有残留」变成**永远成立**。
  用「profile 在临时目录里」这个**语义**判据，并配一条**正面对照**
  （`test_our_browser_is_distinguishable_from_the_users`：
  判据必须能看见我们**正在运行**的浏览器）—— 破坏性验证确认过：
  判据一旦失灵，那条正面对照会**立刻失败**，而不是让泄漏检测悄悄假绿。

`_probe_route_a.py` 若 `binary_info()` 的返回键名变化也会失效
（它读 `binary_path`）。
