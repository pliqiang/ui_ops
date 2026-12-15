# 第三方成熟框架如何处理「浏览器管控 + 启动参数配置」

> 本文是 `BROWSER_CONTROL_AUDIT.md` 的**补充核对**，回答：
> 成熟框架在「控制浏览器、配置启动参数」这件事上是怎么设计的？我们能吸收什么？
>
> **核对纪律**：本文所有结论都来自**当场读到的证据**（本机源码 / 官方文档页），
> 不依赖对上一次调研的回忆。证据来源标注在每条结论下方，可复读。
> 明确区分「读到的」与「推断的」。

---

## 0. 一句话结论

**成熟框架的做法高度一致：CLI 只暴露高频开关，长尾启动参数走「逃生舱」；
而逃生舱的形式各家不同 —— 这正是我们真正该吸收的那部分。**

**并且：SeleniumBase 有 `--chromium-arg`，我此前「业界都没有 `args` 开关」的说法是错的。**
详见 §2 —— 这一条直接推翻 `BROWSER_CONTROL_AUDIT.md` §0.5 关键发现 1。

---

## 1. 三个框架的对照表

| 维度 | **SeleniumBase**（~13k★） | **Playwright 官方 pytest 插件** | **robotframework-browser**（655★） |
|---|---|---|---|
| 参数来源 | 模块级常量文件 `settings.py` | fixture 覆盖 + CLI | 环境变量 + 导入参数 |
| CLI 启动参数开关 | **`--chromium-arg` / `--firefox-arg`** | **无** | 无 |
| 代理 | `--proxy` / `--proxy-bypass-list` / `--proxy-pac-url` / `--proxy-driver` | 无 | Node 层转交 |
| 用户数据目录 | `--user-data-dir=DIR` | 无 | 无 |
| 可执行文件路径 | `--binary-location=PATH` | 无 | 无 |
| 移动端模拟 | `--mobile` + `--metrics="W,H,R"` + `--agent` | `--device` | 设备描述符（关键词级） |
| 反检测 | `--uc` / `--undetected` | 无 | 无 |
| 连远程浏览器 | `--server` + `--port`（Selenium Grid） | `connect_options` fixture | 共享 Node 进程（不同层） |
| 长尾逃生舱 | 改 `settings.py`（Python） | 覆盖同名 fixture | **导入参数 / 环境变量** |

---

## 2. SeleniumBase：**有** `--chromium-arg`（推翻我此前的说法）

**证据**（[seleniumbase.io 命令行选项页](https://seleniumbase.io/help_docs/customizing_test_runs/)，逐条抄录）：

```
--chromium-arg="ARG=N,ARG2"  # (Set Chromium args, ","-separated, no spaces.)
--firefox-arg="ARG=N,ARG2"   # (Set Firefox args, comma-separated, no spaces.)
--user-data-dir=DIR          # (Set the Chrome user data directory to use.)
--binary-location=PATH       # (Set path of the Chromium browser binary to use.)
--proxy=SERVER:PORT          # (Connect to a proxy server:port as tests are running)
--proxy=USERNAME:PASSWORD@SERVER:PORT
--proxy-bypass-list=STRING   # (";"-separated hosts to bypass, Eg "*.foo.com")
--proxy-pac-url=URL
--agent=STRING               # (Modify the web browser's User-Agent string.)
--mobile                     # (Use the mobile device emulator while running tests.)
--metrics=STRING             # (Set mobile metrics: "CSSWidth,CSSHeight,PixelRatio".)
--uc | --undetected          # (Use undetected-chromedriver to evade bot-detection.)
```

**我此前错在哪**（诚实记录）：`BROWSER_CONTROL_AUDIT.md` §0.5 我写了
「官方 `pytest-playwright` 同样没有 `--browser-args`，所以业界都把 `args` 留给 Python 层」。
**这个推广是错的**：官方没有，不代表业界没有。SeleniumBase 不仅有，而且做得比我们在
`EngineOptions` 里的 `args` 更完整——它把 `--chromium-arg` 与 `--firefox-arg` **分开**，
因为两个引擎的启动参数本来就不通用。

**值得吸收的两点**：

1. **`args` 应当有 CLI 出口**（`--po-args`）—— 这一条从「锦上添花」**回到 P0**；
2. **分引擎的 arg 开关**：SeleniumBase 分 `--chromium-arg` / `--firefox-arg`，
   暗示「一套 args 打天下」是错的。我们的 `EngineOptions.args` 是**单一列表**，
   切到 firefox 时 Chromium 专属参数会被原样传过去（引擎多半忽略，但语义上是脏的）。

**值得警惕、不吸收的一点**：SeleniumBase 用**模块级常量文件**
`seleniumbase/config/settings.py`（实测抓到了它的源码开头与大量模块级常量）：
`MINI_TIMEOUT = 2` / `PAGE_LOAD_TIMEOUT = 120` / `WAIT_FOR_RSC_ON_CLICKS = False` …
这正是**本包架构测试明令禁止**的「模块级可变全局」。
我们不吸收它的形式，但它的**意图**（高频开关一处可调）我们已经用 `Timeouts` + `--po-*` 更好地表达了。

---

## 2.5 SeleniumBase 的 `--chromium-arg` **实现细节**（本轮补读源码，第四轮）

> 第二轮我只从文档读到 `--chromium-arg` 的**行为描述**，并明确记下「实现细节未读到」。
> 本轮用 GitHub blobs API 取到 `browser_launcher.py`（264 KB）的 base64 并**本地解码**，
> 读到了逐行实现。**下面全部是源码原文**，不是文档转述。

**源码原文**（`seleniumbase/core/browser_launcher.py`）：

```python
if chromium_arg:
    # Can be a comma-separated list of Chromium args or a list
    chromium_arg_list = None
    if isinstance(chromium_arg, (list, tuple)):
        chromium_arg_list = chromium_arg
    else:
        chromium_arg_list = chromium_arg.split(",")
    for chromium_arg_item in chromium_arg_list:
        chromium_arg_item = chromium_arg_item.strip()
        if not chromium_arg_item.startswith("--"):
            if chromium_arg_item.startswith("-"):
                chromium_arg_item = "-" + chromium_arg_item
            else:
                chromium_arg_item = "--" + chromium_arg_item
        if "remote-debugging-port=" in chromium_arg_item:
            with suppress(Exception):
                # Extra processing for UC Mode
                chrome_options._remote_debugging_port = int(
                    chromium_arg_item.split("remote-debugging-port=")[1]
                )
        if "set-binary" in chromium_arg_item and not binary_location:
            ...  # 触发浏览器二进制探测
        elif "disable-features=" in chromium_arg_item:
            d_f = chromium_arg_item.split("disable-features=")[-1]
            extra_disabled_features.append(d_f)
        elif len(chromium_arg_item) >= 3:
            chrome_options.add_argument(chromium_arg_item)
```

### 从中读出的五条设计取舍（**这是本轮最有价值的部分**）

**① 接受「逗号分隔字符串」或「Python list」两种输入** —— 因为 CLI 传的是字符串，
而 Python 调用方想传 list。**这个双形态是 CLI + API 共用同一个入口的必然结果**，
我们必须为自己的 `--po-args` 预先决定同样的事。

**② 自动补 `--` 前缀**（`no-sandbox` → `--no-sandbox`，`-x` → `--x`）。
对使用者友好，但引入了**隐式改写**：使用者写的字符串与实际传给引擎的**不是同一个**。
这与本包「配置即事实、不做魔法转换」的纪律**冲突**（参见 `Timeouts` 的
「唯一换算点」纪律：任何转换都必须显式且只有一处）。

**③ 对 `remote-debugging-port=` / `set-binary` / `disable-features=` 做特例解析。**
这是最值得注意的一点：**一旦框架开始读参数内容，它就必须永远读下去**。
`disable-features` 被**抽出并重组成另一个参数**（`extra_disabled_features`），
意味着使用者传进去的东西**被改写后**才到引擎。这三个特例是「框架替引擎做语义解释」
的开始——本包明确反对这种形状（`Assembly` 的纪律是「参数永远来自显式映射表」）。

**④ `elif len(chromium_arg_item) >= 3` 才 `add_argument`。**
这是个**静默丢弃短参数**的守卫（`--a` 长度 3 通过，`--x` 长度 3 通过，
更短的被丢）。使用者写了个短参数会被**无声忽略**——正是本包 `Assembly`
用双向白名单消灭的那类失效。

**⑤ 与默认 args 的关系是「追加」，不是「替换」。**
`--chromium-arg` 的项被 `add_argument` 到一个**已经塞满默认参数**的
`chrome_options` 上（源码里紧随其后还有 20+ 行 `add_argument(...)` 默认项）。
所以 SeleniumBase 的行为是**默认一大坨 + 用户追加**；
而我们的 `EngineOptions.args` 默认是 `()`（**干净默认，不替使用者做决定**）。
**这两种都成立，但语义不同** —— 若我们加 `--po-args`，必须明确写清
「它是整体替换 `args`，不是追加到某个隐藏默认值上」，
否则使用者会以为自己在「追加」而实际在「替换」，或反之。

### 结论：**语义可参考，实现不要照抄**

| SeleniumBase 的做法 | 我们的取法 |
|---|---|
| 接受 str / list 双形态 | **吸收**（CLI 给 str，API 给 tuple） |
| 自动补 `--` | **拒绝**（隐式改写，与「配置即事实」冲突） |
| 解析参数内容做特例 | **拒绝**（一旦开始解释就停不下来） |
| `len >= 3` 静默丢弃 | **拒绝**（静默失效是明令消灭的模式） |
| 追加到默认 args | **明确二选一**并写进文档（我们倾向「无需追加，因为默认已是空」） |

**这一节同时验证了 `PLAYWRIGHT_NATIVE_CONFIG.md` 的核心结论**：
SeleniumBase 那种「逐个参数 + 特例解析」的路子会不断长出特殊情况；
Playwright 官方那种「`launchOptions` 整个字典交给引擎」的路子没有这个问题。
**我们要抄的是官方的形状，不是 SeleniumBase 的形状。**

---

## 3. Playwright 官方插件：fixture 逃生舱（这仍是最值得学的模式）

**证据**（本机 `.venv/Lib/site-packages/pytest_playwright/pytest_playwright.py`）：

```python
@pytest.fixture(scope="session")
def browser_type_launch_args(pytestconfig: Any) -> Dict:
    launch_options = {}
    if pytestconfig.getoption("--headed"):        launch_options["headless"] = False
    if pytestconfig.getoption("--browser-channel"): launch_options["channel"] = ...
    if pytestconfig.getoption("--slowmo"):        launch_options["slow_mo"] = ...
    return launch_options
```

CLI 全部 10 个选项（`--browser` `--headed` `--browser-channel` `--slowmo`
`--device` `--output` `--tracing` `--video` `--screenshot` `--full-page-screenshot`），
**确实没有 args 开关** —— 这一点我此前说的是对的。
用户要加 args 就覆盖同名 fixture，靠 `{**原值, **新值}` 叠加。

**为什么这个模式值得学**：它把「CLI 开关」与「fixture 覆盖」**分成两层**，
并让后者天然具备**叠加**语义。我们的 conftest 直构 `EngineOptions` 是**替换**语义，
「只想改一项、其余沿用 CLI」时会丢掉 CLI 的值。

---

## 4. robotframework-browser：环境变量 + 导入参数（第三种逃生舱）

**证据**（[The Node process](https://robotframework-browser.org/docs/operations/node-process/)）：

```
ROBOT_FRAMEWORK_BROWSER_NODE_PORT=12345 pabot --processes 12 tests/
ROBOT_FRAMEWORK_BROWSER_NODE_DEBUG_OPTIONS=--inspect,--trace-warnings robot tests/
```

- 环境变量是「钝器」（对整个 shell 生效）；
- **导入参数**是「精密工具」：

```
*** Settings ***
Library    Browser    playwright_process_port=12345
```

> "If both port settings are set the **import parameter wins**."
> "There is **no environment variable** for the host — that is `playwright_process_host` only."

**最有价值的一条是它明确写了优先级与取舍**：「变量是钝器，导入参数是精密工具」，
并在文档里逐条列出共享进程**放弃**了什么（单一故障域、生命周期自理、日志交错、调试变难）。
这种「把代价写在功能旁边」的文档纪律，比功能本身更值得吸收。

---

## 5. 三家共识 vs 分歧

### 共识（可以直接照做）

1. **CLI 只管高频开关**：headless / channel / 浏览器类型 / 慢放 / 代理 —— 三家都有。
2. **长尾参数必须有逃生舱**，且**逃生舱不放在 CLI 里**。
3. **代理是一等公民**：SeleniumBase 给了 4 个 proxy 开关 + 别名表
   （`--proxy=proxy1` 查 `PROXY_LIST`）。我们的 `proxy` **CLI 完全不可达**。

### 分歧（需要我们自己判断）

| 问题 | SeleniumBase | 官方 | rfbrowser | 我们现状 |
|---|---|---|---|---|
| args 放哪 | **CLI**（`--chromium-arg`） | fixture | — | 都不可达 |
| 逃生舱形式 | 改配置文件 | 覆盖 fixture | 导入参数 + 环境变量 | 直构 EngineOptions |
| 分引擎 args | **是**（chromium/firefox 分开） | — | — | **否**（单一列表） |

**没有一家把「全部参数」都塞进 CLI** —— 包括 SeleniumBase（它的 `settings.py`
里仍有大量只能在 Python 改的项）。所以我们的方向应当同样是
**「补关键 CLI 开关 + 保持 conftest 逃生舱」**，而不是「把 17 个 launch 参数全接出来」。

---

## 6. 吸收清单（按证据强度排序）

| # | 吸收项 | 来自 | 强度 | 判断 |
|---|---|---|---|---|
| **0** | **`launch_options` / `context_options` 兜底字典** | **Playwright 官方 `use`**（见 `PLAYWRIGHT_NATIVE_CONFIG.md`） | **最强**（官方设计意图） | **做**；这是「抄形状」的那一条 |
| 1 | `--po-args`（可重复） | SeleniumBase `--chromium-arg` | **强**（源码已读，§2.5） | **做**；CI/容器场景的 CLI 出口 |
| 2 | `--po-proxy` | SeleniumBase 4 个 proxy 开关 | **强** | **做**；受限网络是硬需求 |
| 3 | conftest 逃生舱保持并**写明叠加语义** | 官方 fixture | 强 | **做**（文档级，零风险） |
| 4 | args 接受 str/list 双形态 | SeleniumBase（源码） | 强 | **做**（CLI 传 str、API 传 tuple） |
| 5 | `--po-user-data-dir` / `--po-binary-location` | SeleniumBase | 中 | 与缺口 B 的 `persistent` 一起做 |
| 6 | 把「代价」写在文档里 | rfbrowser | 强（方法论） | **做**（文档级） |
| **不吸收** | 自动补 `--` 前缀 | SeleniumBase（源码） | — | **拒绝**：隐式改写，与「配置即事实」冲突 |
| **不吸收** | 解析参数内容做特例（`disable-features=` 重组等） | SeleniumBase（源码） | — | **拒绝**：一旦开始解释引擎参数就停不下来 |
| **不吸收** | `len >= 3` 静默丢弃短参数 | SeleniumBase（源码） | — | **拒绝**：静默失效是明令消灭的模式 |
| **不吸收** | 分引擎 args（chromium/firefox 分开） | SeleniumBase | 中 | **降级**：`launch_options` 按需分档比它更通用 |
| **不吸收** | 模块级常量配置文件 | SeleniumBase `settings.py` | — | **拒绝**：违反本包架构测试 |
| **不吸收** | `--uc` 反检测 | SeleniumBase | — | 与业务定位无关，且会引入外部依赖 |
| **不吸收** | 共享 Node 进程 | rfbrowser | — | 我们没有 Node 半边，问题不存在 |

**读源码后新增的一行**是最重要的：第 0 行。

第二轮我从文档看到 `--chromium-arg`，就以为「该抄的是那个开关」；
第四轮读到它的**实现**才发现，那条路上长满了特例（前缀补齐、内容解析、
长度守卫、与默认 args 混合）。**真正该抄的是 Playwright 官方的字典形状**——
`--chromium-arg` 只是「官方形状」在 Selenium 世界里的一个手写近似。

---

## 7. 对 `BROWSER_CONTROL_AUDIT.md` 的修订

| 位置 | 原文 | 修订 |
|---|---|---|
| §0.5 关键发现 1 | 「业界同样把 `args` 留给 Python 层」 | **错**。SeleniumBase 有 `--chromium-arg`；官方没有不代表业界没有 |
| §0.5 修订表 | `--po-args` 降为 P1 | **回到 P0**（有直接对照物，且容器场景真实存在） |
| §2 缺口 D | `proxy` 列为 P2 | **升为 P1**（SeleniumBase 给了 4 个开关，是一等公民） |
| §2 缺口 A | 「这不是我们落后于业界」 | 修正为：**官方没做，但 SeleniumBase 做了**，我们确实缺 |

**净结论**：我上一轮为了「公允」而把缺口 A 降级，**降错了方向**。
正确的结论是：官方插件的保守不代表业界共识，SeleniumBase 作为最成熟的
Selenium 系框架，明确把启动参数与代理暴露到 CLI —— 这正是我们该补的。

---

## 8. 证据可复读性

| 证据 | 位置 |
|---|---|
| 官方插件源码 | 本机 `.venv/Lib/site-packages/pytest_playwright/pytest_playwright.py` |
| 官方文档 | https://playwright.dev/python/docs/test-runners |
| SeleniumBase CLI | https://seleniumbase.io/help_docs/customizing_test_runs/ |
| SeleniumBase settings | https://raw.githubusercontent.com/seleniumbase/SeleniumBase/master/seleniumbase/config/settings.py |
| **SeleniumBase 启动器源码（§2.5）** | `https://api.github.com/repos/seleniumbase/SeleniumBase/git/blobs/27ef7d7078c47666fa127c989cac2697bb66018e`（base64，本地解码） |
| rfbrowser Node 进程 | https://robotframework-browser.org/docs/operations/node-process/ |

**未能取到的证据（如实记录）**：
`raw.githubusercontent.com` 在本次核对中对
`seleniumbase/core/browser_launcher.py` 持续返回 fetch 失败
（环境报 `CDP lane: failed to open a tab on http://127.0.0.1:9222`）——
**但这个缺口已在 §2.5 用 GitHub blobs API + 本地 base64 解码补上了**。
若最终要照它的语义实现，源码已经读到（见 §2.5）。
