# 第五轮评审：CloakBrowser 是完整封装，我们的 `stealth` 设计要重做

> 用户提交的意见指出：`playwright-stealth` 与 CloakBrowser 不是一回事，
> 且 CloakBrowser 提供**自己的 Playwright API**（`from cloakbrowser import launch`）。
>
> **核实结果：意见完全正确，而且情况比它说的更彻底。**
> 本文记录实测证据，并给出 `stealth` 档位的重新设计。
>
> **本文件不改变任何实现** —— 仍处设计阶段。

> ## ⚠️ 范围声明：本文的全部实测都基于 `cloakbrowser 0.4.3`
>
> 后续核查已发现 **0.5.10 推翻了本文的一处结论**：本文（以及
> `doc/architecture/07-launch-profiles.md` §13.5）判断「公开面无法钉二进制版本、
> 只能靠私有 `_download_and_extract(version=)`」，而 0.5.10 新增了
> **公开的** `CLOAKBROWSER_VERSION` 环境变量与 `ensure_binary(browser_version=…)` /
> `binary_info(browser_version=…)` 参数。
>
> **升级 runbook、逐项差异对照与结论修正见
> [07-launch-profiles.md §十四](../../doc/architecture/07-launch-profiles.md#十四第三方依赖升级会发生什么怎么升怎么处理)。**

---

## ⚠️ 最终判决（先给结论，后文是证据与两次自我推翻 + 一处漏项的记录）

经过 §九 / §十 的实测，本轮结论与本文初稿**相反**：

| 问题 | 初稿倾向 | **实测判决** |
|---|---|---|
| 用 `cloakbrowser.launch()` 作为我们的启动器 | 采纳（§1.3） | ❌ **不可行** —— 它与 `Engine` 抢同一个进程级驱动槽位，五场景全败（§十一） |
| `humanize=True` 叠加到我们的 `adapter` 上 | 方案 A 可行（§9.3b） | ❌ **禁止** —— 四项契约实测被破坏，其中一项是**静默点错元素**（§十） |
| `stealth` 档位的实现方式 | 走 backend 封装 | ✅ **仍然走「backend」，但 backend 必须重新定义为「启动输入提供者」而非「启动器」**（§十二.1） |
| stealth 收益来自哪里 | 未量化 | ✅ **100% 来自打过补丁的二进制，0% 来自 args** —— 四组对照实测（§十二.2） |

**唯一可行的接入形态（已实测通过）**：

```
Driver(sync_playwright().start())                    ← 我们拥有，全进程唯一
playwright.chromium.launch(                          ← 我们的 strategy 自己 launch
    executable_path = cloakbrowser.binary_info()["binary_path"],
    args             = cloakbrowser.get_default_stealth_args(),
    ignore_default_args = [...],
)
```

**即：我们把 CloakBrowser 当作「二进制 + 参数 + 忽略清单」的提供者，而不是启动器。**
实测收益：`navigator.webdriver` 由 `True` 变 `False`、`window.chrome` 由 `undefined` 变 `object`、
`plugins` 由 `0` 变 `5`、GPU 由 SwiftShader 变真实显卡、`HeadlessChrome` UA 标记消失；
**且不破坏我们的所有权模型，同一驱动下可并发多个实例。**

---

## 零、核心发现：CloakBrowser **不是二进制**，是一个完整的 Playwright 封装

我 R1 的实测结论是「CloakBrowser 是二进制管理器，只给路径」
（依据 `cloakbrowser --help` 只有 `install/info/update/clear-cache`）。

**那个结论只对了 CLI 的一半，漏掉了 Python API 的全部。**

### 0.1 实测：本机 `cloakbrowser` 0.4.3 的完整导出面

```python
import cloakbrowser
cloakbrowser.__version__   # '0.4.3'
cloakbrowser.__all__
```

```
launch / launch_async
launch_context / launch_context_async
launch_persistent_context / launch_persistent_context_async
ensure_binary / clear_cache / binary_info / check_for_update
CHROMIUM_VERSION / get_default_stealth_args / build_args / maybe_resolve_geoip
ProxySettings / validate_license / LicenseInfo / HumanConfig / resolve_human_config
```

**这不是「二进制管理器」，这是一个 Playwright 的 drop-in replacement。**

### 0.2 实测：`launch()` 的真实签名（本机）

```python
inspect.signature(cloakbrowser.launch)
```

```
(headless=True, proxy=None, args=None, stealth_args=True,
 timezone=None, locale=None, geoip=False,
 humanize=False, human_preset='default', human_config=None,
 extension_paths=None, license_key=None, **kwargs) -> Any
```

**它自己就处理了**：代理、时区、locale、**geoip 自动匹配**、
**humanize（拟人鼠标/键盘/滚动）**、扩展加载、license。

**这些能力我们 R1 完全不知道存在。**

### 0.3 实测：`launch_persistent_context()` 同样是一等 API

```
(user_data_dir, headless=True, proxy=None, args=None, stealth_args=True,
 user_agent=None, viewport=<sentinel>, locale=None, timezone=None,
 color_scheme=None, geoip=False, humanize=False, human_preset='default',
 human_config=None, extension_paths=None, license_key=None, **kwargs)
```

### 0.4 **决定性发现：`--fingerprint` 的随机 seed 是 CloakBrowser 自己做的**

我们 R1 定下的 `C2` 决策是「**默认随机 seed，可显式固定**」——
并认为这是**我们**要实现的逻辑。

**实测：CloakBrowser 已经做了，而且它就是默认行为。**

```python
cloakbrowser.get_default_stealth_args()
# ['--no-sandbox', '--fingerprint=71310', '--fingerprint-platform=windows']
cloakbrowser.get_default_stealth_args()
# ['--no-sandbox', '--fingerprint=13133', '--fingerprint-platform=windows']
cloakbrowser.get_default_stealth_args()
# ['--no-sandbox', '--fingerprint=38516', '--fingerprint-platform=windows']
```

源码（本机实测 `inspect.getsource`）：

```python
def get_default_stealth_args() -> list[str]:
    """Build stealth args with a random fingerprint seed per launch."""
    seed = random.randint(10000, 99999)          # ← 每次调用随机
    system = platform.system()
    base = ["--no-sandbox", f"--fingerprint={seed}"]
    if system == "Darwin":
        return base + ["--fingerprint-platform=macos"]   # ← 平台自适应
    return base + ["--fingerprint-platform=windows"]
```

**它比我们的设计做得更好的两点**：

1. **平台自适应** —— macOS 上会跳过 Windows 伪装
   （注释原文：「Spoofing Windows on Mac creates **detectable mismatches** (fonts, GPU, etc.)」）；
   **我们 R1 的设计是硬编码 `--fingerprint-platform=windows`** —— **在 mac 上会是错的**；
2. **注释里有一条我们不知道的实测知识**：
   「Screen and window size come from the **real display**, not this flag (verified: identical
   across seeds), so the wrapper must **not emulate a viewport on top in headed mode** —
   that would break `outerWidth >= innerWidth` coherence」
   —— **这是「有头模式下不要再叠 viewport」的真实约束**，我们完全没考虑到。

---

## 一、因此：我们 R1 的 `stealth` 档位设计**要重做**

### 1.1 原设计（`07` §2.7 / §3）

```python
profile="stealth"
    defaults:
        executable_path = <探测 ~/.cloakbrowser/*/chrome.exe>
        args = ["--no-sandbox", "--fingerprint=<我们生成的 seed>", "--fingerprint-platform=windows"]
```

**这是在「手工复刻 CloakBrowser 已经封装好的东西」。**

### 1.2 问题清单

| # | 问题 | 证据 |
|---|---|---|
| 1 | **我们手写 `--fingerprint` 会与它的封装冲突** | 它的 `launch(stealth_args=True)` 默认就注入 random seed；我们再加一个 = 两组 `--fingerprint`（**而我们在 §2.6.1 刚刚论证过「同一参数两次出现是危险的」**） |
| 2 | **平台自适应丢失** | 我们硬编码 `windows`，mac 上会产生可检测的不匹配 |
| 3 | **丢失 `humanize` / `geoip` / `extension_paths`** | 这些是它封装的核心价值，我们手工拼 args 拿不到 |
| 4 | **丢失 `license_key` 通道** | v148+ 需要 Pro key；我们没有这个概念 |
| 5 | **我们自己探测二进制路径** | 它的 `ensure_binary()` / `binary_info()` 已经做了（含版本选择、签名验证、自动下载） |
| 6 | **viewport 一致性约束未知** | 有头模式下叠 viewport 会破坏 `outerWidth >= innerWidth` |

**第 1 条最严重** —— 它会让 `profile="stealth"` 产生一个**可能被检测的重复参数状态**，
而我们刚刚才在 §2.6.1 论证「args 冲突检查做不到」。

### 1.3 修正后的设计：`stealth` 走 **`CloakBrowser 封装`**，不是「executable_path + args」

**这正是 R4 评审提出的 `BrowserBackend` 接缝的第一批真实用户。**

```python
class BrowserBackend(Protocol):
    """一个「怎么让 Playwright 拿到 browser」的后端。"""

    name: str
    engines: frozenset[str]          # 支持哪些引擎（patchright 只支持 chromium）
    launch_style: str                # "launch" | "persistent" | "both"

    def launch(self, options: ResolvedEngineOptions) -> tuple[Any, bool]:
        """返回 (browser_or_context, owns_browser)。"""
```

**`cloakbrowser` backend 的实现方向**：

```python
class CloakBrowserBackend:
    name = "cloakbrowser"
    engines = frozenset({"chromium"})
    launch_style = "both"

    def launch(self, options):
        import cloakbrowser
        browser = cloakbrowser.launch(
            headless=options.headless,
            proxy=options.proxy,                 # ← 我们没封装的能力
            timezone=..., locale=...,            # ← 来自 ContextOptions
            geoip=options.geoip,                 # ← 我们的 Proxy 场景
            humanize=options.humanize,           # ← 拟人行为
            license_key=...,                     # ← Pro 通道
            stealth_args=True,                   # ← 让它自己生成随机 seed
        )
        return browser, True                     # ← 它起的，owns_browser=True
```

**关键：`stealth_args=True` 让 CloakBrowser 自己生成 seed，我们不再拼 `--fingerprint`。**

### 1.4 这**不推翻** C1（`stealth` 走 `launch` 而非 CDP），但**修正了实现方式**

| | R1 结论 | 现在 |
|---|---|---|
| 走 `launch` 而非 CDP | ✅ **仍然成立** | ✅ 不变 |
| **怎么 launch** | ~~`executable_path` + 我们拼 args~~ | **调 `cloakbrowser.launch()`** |

**C1 的理由（复用 `LocalLaunch`、`ResourceStack` 管生命周期）依然成立** ——
因为 `cloakbrowser.launch()` 返回的**就是一个标准 Playwright `Browser`**
（README 原文：「Returns a standard Playwright `Browser` object. All Playwright methods work」）。

**所以 `owns_browser=True` 仍然正确。**

### 1.5 C2（seed 随机）**降级为「由 backend 决定」**

**我们不再实现 seed 随机化**，改为：

```
C2 修订：seed 随机化是 **backend 的能力**，不是框架的逻辑。
        cloakbrowser backend → 它自己随机（默认行为）
        未来若出现不支持随机的 backend → 我们在 Profile 里显式给
```

**并且我们 R1 的「seed 记入证据包」这条仍然要做** ——
但现在要**从 backend 读回实际 seed**，而不是我们自己生成。

⚠️ **实测发现一个缺口**：`cloakbrowser.launch()` **不返回它实际用的 seed**。
所以要记入证据，得在调用前自己调 `get_default_stealth_args()` 并传 `stealth_args=False` +
`args=<我们拿到的>`。**但那样又回到了「我们拼 args」**。

**这是一个真实的两难，需要决策**（见 §四）。

---

## 二、第二条纠正：`playwright-stealth` vs CloakBrowser **确实不是一回事**

意见这条完全正确。CloakBrowser README 有一张直接对比表（原文）：

| Feature | playwright-stealth | undetected-chromedriver | **CloakBrowser** |
|---|---|---|---|
| Patch level | **JS injection** | Config patches | **C++ (Chromium)** |
| Survives Chrome updates | Breaks often | Breaks often | **Yes** |
| Headless / Docker detection | Flagged | Flagged | **Passes** |
| Playwright API | Native | No (Selenium) | **Native** |

README 的另一段（原文）：

> **Config-level patches break** — `playwright-stealth`, `undetected-chromedriver`,
> and `puppeteer-extra` inject JavaScript or tweak flags. Every Chrome update breaks them.
> **Antibot systems detect the patches themselves.**
>
> **CloakBrowser patches Chromium source code** — fingerprints are modified at the C++ level.

**所以两者的关系是「替代」，不是「CloakBrowser 底层用 playwright-stealth」。**
我 R1 写的「CloakBrowser 是二进制管理器」+ 暗示它与 playwright-stealth 同类，**是错的**。

**这反而加强了我们 R4 的判断**：`playwright-stealth` 太低层，不用。

---

## 三、第三条：**Docker 档位有了官方现成实现**（我们还不知道）

CloakBrowser 提供 **`cloakserve`** —— 一个 CDP server：

```bash
docker run -d --name cloak -p 127.0.0.1:9222:9222 cloakhq/cloakbrowser cloakserve
```

然后：

```python
browser = pw.chromium.connect_over_cdp("http://localhost:9222")
# ...
browser.close()  # Disconnects from CDP; cloakserve keeps Chrome running
```

**这与我们 `07` §5.6 的 `docker` 档位设计**几乎一致**：
「容器里的 Chrome + CDP + per-worker 端点」。

### 3.1 而且它做了我们**正在设计**的「per-worker 端点隔离」——用 seed 而不是端口

```python
# 单容器内跑多个浏览器身份，每个 seed 一个独立 Chrome 进程
b1 = pw.chromium.connect_over_cdp("http://localhost:9222?fingerprint=11111")
b2 = pw.chromium.connect_over_cdp("http://localhost:9222?fingerprint=22222")
```

原文：

> **Per-connection fingerprint seeds** — run multiple browser identities from a single container.
> **Each unique seed spawns a separate Chrome process with its own fingerprint.**

**这是一个比我们的「端口隔离」更优雅的方案**：

| | 我们的设计 | `cloakserve` |
|---|---|---|
| 隔离方式 | **端口**（9222/9223/9224…） | **seed 参数**（同一个端口） |
| 容器数 | N 个（或 1 个容器开 N 端口） | **1 个** |
| profile 单实例锁 | **要处理**（我们专门写了 §5.2） | 它内部管理 |
| 清理 | 我们处理 | `--idle-timeout=SECONDS` 自动回收 |

**它甚至处理了 idle 回收**：

> set `--idle-timeout=SECONDS` to automatically terminate a seed's Chrome process
> after its last CDP WebSocket disconnects.

**这直接命中我们 §5.6 那条「docker 的实际收益未测量」+ §5.2 的端口隔离设计。**

### 3.2 但有一条**与我们不兼容**的差异

```python
browser.close()  # Disconnects from CDP; cloakserve keeps Chrome running
```

**原文还提到**：

> To terminate it immediately, connect with a named `fingerprint` seed and call the close endpoint:
> `curl -X POST http://localhost:9222/fingerprint/11111/close`

**它的 `close()` 语义与我们的 `owns_browser=False` 一致** ✅ ——
但这说明**「关掉它」需要一个额外的 HTTP 调用**，
**不是标准 Playwright 能力** → 我们的 `LifecyclePolicy` 若要表达「关闭这个 seed 的进程」，
需要 backend 专用方法。

**这与 §1.3 的 `BrowserBackend` 抽象正好对应**：backend 可以有自己的 `shutdown()`。

---

## 四、需要决策的一个真实两难

### 4.1 问题：seed 的「可追溯性」与「用 backend 封装」冲突

我们 R1 定了一条纪律：

> **seed 进证据包**，这样「不可复现」变成「可追溯」——
> 出了问题能从证据包找回当时的 seed。

**但 `cloakbrowser.launch()` 内部生成 seed 且不返回。**

| 方案 | 做法 | 代价 |
|---|---|---|
| **A. 用 `stealth_args=True`（默认）** | 让 backend 自己随机 | ✅ 最简单、拿到它的平台自适应；❌ **seed 不可追溯** |
| **B. 我们自己调 `get_default_stealth_args()`，再 `stealth_args=False` + `args=`** | 拿到 seed 记入证据 | ❌ **回到「我们拼 args」**，且**失去平台自适应的自动性**（要自己判断 Darwin） |
| **C. 先问 CloakBrowser 是否有回读 seed 的接口** | 最佳 | 需要额外核实 |

**我的建议：先做 C（核实），做不到则选 A 并如实记录「seed 不可追溯」。**

**理由**：方案 B 的代价（重新实现平台判断 + 与 backend 封装重复）
**大于**它的收益（一个诊断用的数字）。而且——
**「seed 不可追溯」的损失是「同一次抓取无法复现」，
而在反爬场景里，「上次的 seed 是多少」对复现几乎没有帮助**
（因为网站状态、IP、时间都已变）。

**这与我们「不为了完整性而牺牲简洁」的取向一致。**

---

## 五、本轮完善目标（下一步要做什么）

按优先级，**前两条建议现在做，后三条是后续**：

### P1（**现在**）：把 `BrowserBackend` 从「接缝」升为「设计的一等概念」

R4 我只是提了「位置要留」，**现在有了三个真实 backend 候选**：

| backend | 底层 | 状态 |
|---|---|---|
| `playwright` | 官方 Playwright（`launch` / `cdp` / `ws` / `persistent`） | **现有四种策略** |
| `cloakbrowser` | CloakBrowser 封装（`launch` + humanize/geoip） | **本机 0.4.3 可用** |
| `patchright` | Patchright（真实 Chrome + 不注入指纹） | 未验证 |

**这说明 backend 不是「未来可能的扩展点」，而是「现在就有三个」** ——
**§12.4 要重写为正式设计，不是「留个位置」。**

**并且 `stealth` 档位的定义要改**：

```
原： stealth = executable_path(CloakBrowser) + args(--fingerprint...)
新： stealth = backend("cloakbrowser")，由 backend 决定二进制与参数
```

### P2（**现在**）：重新核实 `cloakserve` 能否替代我们自研的 `docker` 档位

**实测证据显示它做了我们正在设计的大部分事情**（CDP + 多身份 + idle 回收），
而且用 seed 而非端口做隔离（**比我们的方案更优雅**）。

**要核实的**：
1. `cloakserve` 的 seed 隔离是否真的等价于我们的「per-worker 端点隔离」；
2. `--idle-timeout` 的回收语义是否满足 xdist 的 worker 生命周期；
3. 它是否支持我们需要的 headless 形态。

**若成立 → `docker` 档位可以是「`cloakserve` backend + 少量配置」，
而不是「我们自己管端口分配 + profile 隔离」。**

### P3（后续）：`humanize` / `geoip` 这两个能力我们完全没有建模

CloakBrowser 提供：

* **`humanize=True`** —— 拟人鼠标曲线、键盘时序、滚动模式（「One flag, behavioral detection passes」）
* **`geoip=True`** —— 从代理 IP 自动推导时区/locale（「without this: UTC + en-US = bot signal」）

**这两条对我们的 `stealth` 场景是关键能力**，而我们的 `Profile`/`Policy` 里**没有对应概念**。

**要评估**：它们应该是
* `Profile` 的字段？
* `BrowserBackend` 的参数？
* 还是 `EngineOptions` 的新具名项？

**我倾向 backend 参数**（因为它们是 backend 特有的能力，
patchright 就没有 `humanize`）—— **但这需要先有 P1 的 backend 抽象。**

### P4（后续）：`license_key` 与并发上限

CloakBrowser 的免费版**只有 1 个并发会话**：

> the latest build is free with a GitHub sign-in at **one concurrent session**

**这与我们的 xdist 多 worker 直接冲突** ——
`-n 4` 时若 4 个 worker 各起一个 CloakBrowser，**会超出免费额度**。

**要评估**：
* `Profile` 是否要能声明「这个 backend 有并发上限」？
* 还是启动失败时给出**清晰的报错**（而不是神秘的失败）？

**这条与我们 `07` §5 的并发设计直接相关，不能漏。**

### P5（后续）：更新 `07` §3.2 的证据分级

我们 R1 写的分数里，「已验证」部分需要补：

```
【已验证】（本机实测，可复现）
    - CloakBrowser 提供完整 Playwright API（launch / launch_context /
      launch_persistent_context），本机 0.4.3
    - launch() 签名含 proxy / geoip / humanize / license_key / extension_paths
    - get_default_stealth_args() 每次调用生成随机 seed（10000-99999）
    - 平台自适应：Darwin 用 --fingerprint-platform=macos
    - navigator.webdriver == False（原生 Playwright 是 True）
    - 外部启动 + CDP 连接可行，close() 不关外部浏览器

【新发现的约束】
    - 有头模式下不可再叠 viewport（会破坏 outerWidth >= innerWidth 一致性）
    - 免费版 1 并发会话

【待验证】
    - cloakserve 的 seed 隔离 vs 我们的端口隔离
    - humanize / geoip 的实际效果
```

---

## 六、对既有文档的影响

| 文档 | 影响 |
|---|---|
| `07` §2.7 / §3（`stealth` 实现） | **要重写** —— 改为走 backend，不再手拼 args |
| `07` §0 C1 | **理由不变，实现方式改** |
| `07` §0 C2 | **降级** —— seed 随机是 backend 能力 |
| `07` §5.6（`docker` 未测量） | **要重新评估** —— `cloakserve` 可能已实现 |
| `07` §12.4（`BrowserBackend` 接缝） | **升为正式设计**（现在有三个 backend） |
| `PLAYWRIGHT_ECOSYSTEM_SURVEY.md` | **要补** —— CloakBrowser 是「反爬 + 完整封装」，我原分类不准 |
| `THIRD_PARTY_BROWSER_CONFIG.md` | 不变（那份讲的是 args/proxy 等开关） |

---

## 七、净结论

**意见完全正确，而且我 R1 的核实有系统性缺陷。**

**我 R1 只跑了 `cloakbrowser --help`（CLI），就断定「它是二进制管理器」。**
**而它有完整的 Python API，`__all__` 里 20 个符号，我一个都没看。**

**这是一个方法论教训**：
**核实时不能只查一个入口** —— CLI 和 Python API 是两套接口，
只查 CLI 会得出**片面但看起来确凿**的结论（我当时还把它写成了「实测证据」）。

**修正后的判断**：

> CloakBrowser **不是**「我们要手工接入的二进制」，
> 而是**一个已经实现了 `stealth` 档位大部分需求的 Playwright backend**。
> 我们的工作从「实现 stealth」变成「**把 cloakbrowser 接入我们的 backend 抽象**」。

**这大幅简化了 `stealth` 的实现，同时暴露了两个新问题**：
backend 抽象要正式化（P1）、并发上限要建模（P4）。

---

## 九、**最关键的发现**：`humanize` 会 monkey-patch 与我们**完全重叠**的方法

> ⚠️ **本节 9.3b–9.4 的结论已被 §十 取代**（9.3b 的「它尊重 timeout」本身没错，
> 但它不是判据 —— 真正的判据是**契约是否被破坏**，而那四条全都破了）。
> 本节其余部分（patch 面清单、与 `playwright-stealth` 的区分）仍然有效。

这条比 §1 的「我们手拼 args 是重复劳动」严重得多 ——
**它触及「谁拥有交互层」的架构边界。**

### 9.1 实测：`humanize=True` 会改写 `Browser` 与 `Page` 的方法

`cloakbrowser.launch()` 源码末尾（本机 `inspect.getsource`）：

```python
    # Human-like behavioral patching
    if humanize:
        from .human import patch_browser
        cfg = resolve_config(human_preset, human_config)
        patch_browser(browser, cfg)
```

`patch_browser`（`cloakbrowser/human/__init__.py`）：

```python
def patch_browser(browser, cfg):
    for context in browser.contexts:
        patch_context(context, cfg)

    orig_new_context = browser.new_context
    def _patched_new_context(**kwargs):
        context = orig_new_context(**kwargs)
        patch_context(context, cfg)
        return context
    browser.new_context = _patched_new_context          # ← 改写 Browser 方法

    orig_new_page = browser.new_page
    def _patched_new_page(**kwargs):
        page = orig_new_page(**kwargs)
        if not hasattr(page, '_original'):
            patch_page(page, cfg, _CursorState())
        return page
    browser.new_page = _patched_new_page                # ← 改写 Browser 方法
```

**`patch_page` 改写的方法清单（实测正则提取）**：

```
page.goto      page.click     page.dblclick   page.hover
page.type      page.fill      page.check      page.uncheck
page.select_option            page.press      page.move
```

### 9.2 这与我们的架构**正面冲突**

`03-core-concepts.md` 定义的交互链是：

```
用例 → View（意图方法）→ Element（包装）→ adapter（原语）→ Playwright Page
```

**而我们的 `Element` 的每一个动作，最终都调用的正是被它改写的那批方法**：

| 我们包装的 | CloakBrowser 改写的 |
|---|---|
| `Element.click()` | `page.click` |
| `Element.fill()` | `page.fill` |
| `Element.hover()` | `page.hover` |
| `Element.press()` | `page.press` |
| `Element.check()` / `uncheck()` | `page.check` / `uncheck` |
| `Element.select_option()` | `page.select_option()` |

**`Element.type()`** —— 注意 `page.type` 是**已废弃**的 Playwright API，
而它**同时出现在改写清单和二次改写清单里**（`page.click = ...` / `page.type = ...` 出现两轮）。

### 9.3 三种可能的交互，必须选一个

| # | 方案 | 后果 |
|---|---|---|
| **A. 叠加**（我们包装 → 调它的 patched 方法） | ✅ 拿到 humanize 的拟人行为；❌ **两层超时/重试语义叠加**（我们在 R2 批判 `playright` 的正是这个：「外层 `Wait.for()` 在 `timeout:1000` 面前形同虚设」） |
| **B. 隔离**（`humanize` 只在我们不包装的路径生效） | 矛盾：它就是为了包装交互才存在的 |
| **C. 明确分层**：humanize 是 **backend 的能力**，我们的 `Element` 主动**放弃对这批方法的超时注入** | ✅ 语义清晰；❌ 与 `Timeouts` 唯一事实源冲突 |

**我倾向 A，但要先解决「两层超时」问题** ——
而这正是我们 **R2 已经识别过的失效模式**（`playright` 的 `timeout: 1000` 硬编码）。

**具体要核实**（P1 的一部分）：
`patch_page` 改写后的 `page.click(**kwargs)` **是否仍接受并透传 `timeout`**。

### 9.3b **已实测：它**尊重** `timeout`，所以方案 A 可行**

`_human_click` 的真实实现（本机 `inspect.getsource`）：

```python
def _human_click(selector: str, **kwargs: Any) -> None:
    _ensure_cursor_init()
    call_cfg = merge_config(cfg, kwargs.get("human_config"))
    timeout = kwargs.get("timeout", 30000)          # ← 读取我们传的 timeout
    force = kwargs.get("force", False)
    skip_checks = kwargs.pop("_skip_checks", False)
    deadline = time.monotonic() + timeout / 1000.0  # ← 用它算 deadline

    def _remaining_ms():
        return max(0, (deadline - time.monotonic()) * 1000)

    if not force and not skip_checks:
        ensure_actionable(page, selector, CHECKS_CLICK,
                          timeout=_remaining_ms(), force=force)   # ← 剩余时间传给可交互性检查
    if call_cfg.idle_between_actions:
        human_idle(raw_mouse, rand(call_cfg.idle_between_actions_duration[0...
```

**三条关键结论**：

1. **它读 `kwargs["timeout"]`** —— 我们传 `timeout=ms(Timeouts.action)` 会被采纳；
2. **它把「剩余时间」传给自己的 `ensure_actionable`** —— 拟人化的等待
   **共用同一个 deadline**，不会叠加成 `2 × timeout`；
3. **它自己也做 actionability 检查**（`ensure_actionable` + `CHECKS_CLICK`）——
   **与 Playwright 原生的可交互性检查是同一件事的两份实现**。

**所以方案 A（叠加）可行** —— 而且**比 `playright` 那个案例好得多**：

| | `playright`（R2 批判的） | CloakBrowser `humanize` |
|---|---|---|
| 超时 | **硬编码 `timeout: 1000`** | **读调用方传的 timeout** |
| 效果 | 外层 `Wait.for()` 形同虚设 | 外层控制**有效**，内层共用 deadline |

**这正好印证了我们 R2 的判断标准是对的**：
「两层等待是否打架」的**判据就是内层是否尊重外层的 timeout**。
CloakBrowser 尊重，所以它可以叠加。

### 9.3c 但留下三个要在 P1 验证的问题

| # | 问题 | 为什么要紧 |
|---|---|---|
| 1 | **`ensure_actionable` 抛的异常长什么样？** | 我们的 `translate()` 依赖 Playwright 的 call log（R2 刚做完 `_actionability_hint`）。**若它抛自己的异常类型，我们 P2 的诊断增强在这个档位下会失效** |
| 2 | **`page.type` 被改写** —— 但 Playwright 1.48 的 `page.type` 是**已废弃 API** | 我们的 `Element` 用的是 `locator` API 还是 `page` API？**若我们用 `locator.click()`，`patch_page` 改的是 `page.click` —— 可能根本不生效** |
| 3 | `_patch_frames_sync` / `_patch_page_element_handles_sync` | 它还改了 **Frame 级**与 **ElementHandle 级**方法 —— 影响面比清单更大 |

**问题 2 是最关键的**：CloakBrowser 改写的是 `page.click` / `page.fill`（**Page 级**），
而**我们 `adapter/actions.py` 走的是 `locator.click()`**（本机 R2 探针确认：
`locator.click(timeout=ms(ctx.timeout))`）。

### 9.3d ~~已实测：我们 100% 走 `locator.*`，`humanize` 对我们默认路径零生效~~

> ⚠️ **本节结论已被 §十 推翻。保留原文作为错误记录。**

`adapter/actions.py` 全部 30 处调用（实测 grep）：

```
locator.click / dblclick / hover / fill / press / press_sequentially
locator.check / uncheck / select_option / drag_to / focus / blur
locator.scroll_into_view_if_needed / set_input_files
locator.inner_text / input_value / inner_html / get_attribute / evaluate
locator.bounding_box / count / all_inner_texts / all_input_values
locator.is_visible / is_hidden / is_enabled / is_checked
```

**零处 `page.*`。**

而 `patch_page` 改写的是：

```
page.click / dblclick / hover / type / fill / check / uncheck / select_option / press
page.mouse.* / page.keyboard.*
```

**结论：`humanize=True` 对我们的默认交互路径完全不生效** ——
因为我们从不调用 `page.click()`，只调用 `locator.click()`。

**但 `patch_page` 里还有一行**，需要单独核实：

```python
_patch_frames_sync(page, cfg, cursor, raw_mouse, raw_keyboard, originals)
_patch_page_element_handles_sync(page, cfg, ...)
```

`_patch_page_element_handles_sync` 从名字看是**改写 ElementHandle 级方法**
（`query_selector` / `query_selector_all` / `wait_for_selector`），
**那是比 `page.*` 更底层的一层** —— 但 `locator` 与 `element_handle` 是 Playwright 的**两套 API**，
`locator.click()` **不经过** `element_handle.click()`。

**因此这一条也要实测**（不能从名字推断）。

### 9.3e 这产生了一个**必须决策**的真实取舍

| 方案 | 做法 | 结果 |
|---|---|---|
| **A. 保持 `locator.*`** | 我们现在的 `adapter` 不动 | ✅ 我们的 `Timeouts` / `translate()` / 取证链路**全部按设计工作**；❌ **`humanize` 的实际效果为零**（对默认路径） |
| **B. 切到 `page.*`** | 改 `adapter/actions.py` 全量用 `page.click(selector, ...)` | ✅ 拿到拟人行为；❌ **放弃 locator 语义**（我们的严格模式、`TargetSpec`、链式收窄全部建立在 locator 上）|
| **C. 只对 `stealth` 档位走 `page.*`** | 按 Profile 分支选 API | ❌ **同一动作两套实现** → 正是本包一贯反对的（「判据从代码里消失」的反面） |
| **D. 让 backend 提供「拟人化 locator 包装」** | `humanize` 由我们自己的 `adapter` 实现 | ✅ 架构最干净；❌ **要自己实现鼠标曲线/键盘时序**（CloakBrowser 已做且经过检测验证） |

**我的建议：A（现在）+ 标记 D 为待评估。**

**理由**：
1. **A 不是「放弃 humanize」，而是「humanize 对 locator 路径不生效」这个事实本身要先确认并写下来** ——
   否则会出现「以为开了、实际没开」的**静默失效**，这是最危险的一类；
2. **B 的代价太大** —— 我们会失去本包最核心的差异化（严格模式 + 声明式 locator）；
3. **`humanize` 的实际必要性未验证** —— CloakBrowser 自己在 README 里说
   `humanize` 主要影响**行为检测**（deviceandbrowserinfo.com 的 24 项信号），
   而**指纹检测**（这才是 WAF 的主要判据）由 C++ 补丁负责，**与 humanize 无关**；
4. **D 是正解但要等** —— 等 P1 的 backend 抽象稳定、且真实反爬站实测证明「缺 humanize 过不去」。

⚠️ **无论如何，有一条是必须做的**：
**在 `stealth` 档位的证据包里记录「humanize 是否真的生效」** ——
**不能让使用者以为它开着。**



### 9.4 这条**加强**了 P1（backend 抽象要正式化）的紧迫性

因为它不是「多一个后端」这么简单 ——
**backend 可以改写交互层，这会穿透我们 `engine/` 与 `ui/` 的边界。**

**`BrowserBackend` 协议必须能声明这件事**：

```python
class BrowserBackend(Protocol):
    ...
    patches_interaction: bool     # ← 新增：它是否会改写 page 的交互方法
```

**`patches_interaction=True` 时**，`engine/` 要：
1. 在我们的 `Element` 层**记录这一事实**（进证据包）；
2. **审计超时注入是否仍然生效**（P1 的验证项）；
3. 在文档里写明「这一档位下交互由 backend 主导」。

⚠️ **并且这与 `05-lifecycle-and-scope.md` 的「失败当场取证」有关**：
如果它改写了 `page.click`，**我们的失败取证链路是否还能拿到完整上下文？**
（比如它抛出的异常是否仍带 Playwright 的 call log —— 我们的 `translate()` 依赖那个。）

**这一条必须实测，不能推断。**


| 证据 | 位置 |
|---|---|
| CloakBrowser 完整导出面（20 符号） | 本机：`python -c "import cloakbrowser; print(cloakbrowser.__all__)"`（v0.4.3） |
| `launch()` / `launch_persistent_context()` 真实签名 | 本机：`inspect.signature(...)` |
| **随机 seed 且平台自适应** | 本机：连调 `get_default_stealth_args()` 三次 + `inspect.getsource` |
| `--fingerprint-platform=macos` 的注释理由 | 同上源码注释 |
| viewport 一致性约束 | 同上源码注释（「verified: identical across seeds」） |
| CloakBrowser vs playwright-stealth 对比表 | `https://raw.githubusercontent.com/CloakHQ/CloakBrowser/main/README.md` |
| `cloakserve` / per-seed 隔离 / `--idle-timeout` | 同上 README「Docker → CDP server mode」 |
| 免费版 1 并发会话 | 同上 README「CloakBrowser Pro」节 |
| `cloakbrowser/__init__.py` | `https://raw.githubusercontent.com/CloakHQ/CloakBrowser/main/cloakbrowser/__init__.py` |

---
---

# 第二轮核实（本轮新增，取代前文相关结论）

## 十、`humanize` 的判决：**禁止**（四项契约实测被破坏）

### 10.1 我上一节错在哪：patch 面比 `patch_page` 大一层

§9.3d 我只查了 `patch_page`，于是断定「它只改 `page.*`，我们走 `locator.*`，所以零生效」。

**漏掉的是 `patch_page` 最后一行的调用**：

```python
    # --- Patch Locator class (class-level, runs once) ---
    _patch_locator_class_sync()          # ← cloakbrowser/human/__init__.py:1136
```

`_patch_locator_class_sync()` **直接改写 Playwright 的 `Locator` 类本身**：

```python
from playwright.sync_api._generated import Locator
_orig_click = Locator.click
...
Locator.fill  = _humanized_fill
Locator.click = _humanized_click          # ← 我们调的正是这个
Locator.type  = _humanized_type
Locator.dblclick = _humanized_dblclick
Locator.hover = _humanized_hover
Locator.check / uncheck / set_checked
Locator.select_option / press / press_sequentially
Locator.tap / drag_to / clear / scroll_into_view_if_needed
```

实测（探针 `_probe_humanize.py`）：

```
Locator.click.__qualname__ = _patch_locator_class_sync.<locals>._humanized_click
Locator.click.__module__   = cloakbrowser.human
```

**它把 `locator.click()` 转发成 `page.click(selector)`**：

```python
def _humanized_click(self, **kwargs):
    if _is_humanized(self):                      # hasattr(self.page, '_original')
        self.page.click(self._get_selector(self), **_forward_kwargs(kwargs))
    else:
        _orig_click(self, **kwargs)
```

**`_get_selector()` 又只取 `self._impl_obj._selector`** —— 也就是 `TargetSpec`/链式收窄在
我们这边解析出来的**那一条选择器字符串**，被降级成 `page.click(selector)`。
**我们辛苦维护的 locator 语义，在这一步被拍平了。**

### 10.2 四项契约的实测破坏

探针 `_probe_humanize.py`（本机 0.4.3，`_probe_humanize.html`），逐条对照：

| # | 我们的契约 | `humanize=False`（基线） | `humanize=True` | 判决 |
|---|---|---|---|---|
| **H1** | 多匹配必须抛 `TargetAmbiguous` | `playwright._impl._errors.Error: strict mode violation` → `translate()` 可翻译 | **不报错，静默点了 `dup1`** | ❌ **静默点错元素** |
| **H2** | `locator.click(**kwargs)` 完整透传 | — | `button="right"` → **`leftclick=1, contextmenu=0`**（变成左键）<br>`position={x:5,y:5}` → **实际落点 (47,17)** | ❌ **静默做错动作** |
| **H3** | 异常必须落在 Playwright 体系内 | `PlaywrightTimeoutError`（`isinstance PlaywrightError = True`） | `cloakbrowser.human.actionability.ElementNotAttachedError`<br>`isinstance PlaywrightError = **False**`<br>MRO: `ElementNotAttachedError → ActionabilityError → RuntimeError` | ❌ **`translate()` 捕获不到** |
| **H4** | 不得有进程级可变全局状态 | — | `Locator` 类被**全局永久**改写（`_locator_sync_patched` 一次性守卫，与并发/多实例无关） | ❌ **隐藏全局状态** |

**H1 是致命的**，因为它破坏的是本包**最核心的差异化**：

```
count_matches() 用 Locator.count()（不走严格模式）    → 证据包会如实报「匹配到 2 个」
locator.click() 走 _humanized_click → .first          → 动作却点了第 1 个
```

**证据说「有 2 个候选」，动作却点了 1 个 —— 系统内部自相矛盾，且不报错。**
这正是 `errors.py` 开篇那句「旧包靠 `.first` 把两种情况都退化成超时」要消灭的东西，
**被 `humanize` 原样搬了回来**（它的 `ensure_actionable` / `scroll_to_element` /
`check_pointer_events` 内部**全部**是 `page.locator(selector).first`）。

**H3 的连带损失**：`adapter/translate.py` 在 P2 刚做完的诊断增强
（`TargetNotMatched` / `TargetNotActionable` / `UnactionableView` 的档位细分）
**在这个档位下整条链路不触发** —— 因为异常类型根本进不了 `except PlaywrightError`。

### 10.3 附带的性能代价（实测，非估计）

`_probe_humanize_cost.py`，同一元素连点 8 次、已 warm-up、headless：

| | 中位数 | 最小 | 最大 |
|---|---|---|---|
| `humanize=False` | **33.4 ms** | 29.7 | 127.2 |
| `humanize=True` | **4165.3 ms** | 3324.2 | 5426.5 |

**约 125× 慢。** 按「一个用例 20 次交互 × 100 个用例 = 2000 次」估算，
单 worker 的纯点击开销从 **≈67 秒**变成 **≈2.3 小时**。

> 注：这是行为拟人的**固有代价**（贝塞尔鼠标曲线 + 逐字符输入），不是缺陷。
> 但它意味着 `humanize` 只能是**少数反爬用例的专用档位**，
> 不能是「顺手打开的开关」。

### 10.4 判决

**`humanize` 不是「可以叠加的能力」，是「与我们竞争的交互层」。**

| 方案 | 判决 |
|---|---|
| A. 叠加（§9.3e 的初稿推荐） | ❌ **实测不可行** —— H1/H2/H3 三条静默错误 |
| B. 全量切到 `page.*` | ❌ 放弃 locator 语义 = 放弃本包全部差异化 |
| C. 按档位分支选 API | ❌ 同一动作两套实现 |
| **D. 不采用 `humanize`；若将来真需要，由我们自己的 `adapter` 实现拟人化** | ✅ **本轮结论** |

**D 的理由**：如果拟人化最终被证明是必需的，它应该是**我们 `adapter` 的一层实现**
（那样 H1 的严格模式、H2 的 kwargs、H3 的异常体系都在我们手里），
而**不是**把一个会改写 `Locator` 类的第三方层塞进进程。

⚠️ **必须写进文档的一条**：若将来有人打开 `humanize`，
**第一件事是 `TargetAmbiguous` 会静默失效** —— 这必须成为 `07` 的显式非目标。

---

## 十一、更硬的发现：`cloakbrowser.launch()` 与我们的驱动模型**互斥**

### 11.1 根因

`cloakbrowser/browser.py:203`：

```python
pw = sync_playwright().start()            # ← 它自己起一个驱动
browser = pw.chromium.launch(...)

_original_close = browser.close
def _close_with_cleanup():
    try:
        _original_close()
    finally:
        pw.stop()                         # ← 并把驱动的生命周期绑在 browser.close 上
browser.close = _close_with_cleanup
```

而我们的 `engine/engine.py:317`：

```python
self._stack.open(lambda: Driver(sync_playwright().start()), owner=self._owner)
```

**两边都要「进程里那个唯一的 Playwright sync 驱动」。**

### 11.2 五场景实测（`_probe_coexist.py`，每个场景独立进程）

| 场景 | 结果 |
|---|---|
| 1. 我们的驱动先起 → `cloakbrowser.launch()` | ❌ `Error: It looks like you are using Playwright Sync API inside the asyncio loop.` |
| 2. `cloakbrowser.launch()` 先起 → 我们的驱动 | ❌ 同上 |
| 3. `launch()` → `close()` → `launch()`（串行） | ✅ 可以 |
| 4. `launch()` 存活时再 `launch()`（并发） | ❌ 同上 |
| 5. `cloakbrowser.launch()` → 我们的驱动 → 我们的 `chromium.launch()` | ❌ 同上 |

**即：它占用进程级驱动槽位，与我们**任何**形态的共存都失败，且同进程只能有一个活着的实例。**

这不是它的 bug —— **是 Playwright sync API 的固有约束**，
而且**我们的 `engine.py:306` 已经把这个事实写进注释了**
（「Phase 1 实测到的进程级事实：一次失败的 `sync_playwright()` 会把事件循环状态留在进程里」）。

### 11.3 这升级为一条架构不变量

> **不变量：一个进程内只能有一个 Playwright sync 驱动，且它必须由 `Engine` 拥有。
> 任何 `BrowserBackend` 都不得自己调用 `sync_playwright().start()`。**
>
> 判别方式：backend 的实现**只能接受 `Engine` 传入的 `playwright` 对象**
> （与现有 `strategies.py:68` 的 `LaunchStrategy.open(playwright, ...)` 签名一致），
> **不得 import / 调用任何第三方 `launch()` 包装**。

**这条不变量比 `07` §12.4 现有的「留个接缝」强得多** ——
它是**可测试的**：`test_architecture.py` 可以断言
`engine/` + `adapter/` 之外不出现 `sync_playwright`，且 backend 模块不 import
任何第三方 `launch`。

---

## 十二、可行路线：backend = **启动输入提供者**，不是启动器

### 12.1 路线 A（已实测通过）

```
Driver(sync_playwright().start())        ← 我们拥有，全进程唯一
    └─ playwright.chromium.launch(
           executable_path = cloakbrowser.binary_info()["binary_path"],
           args            = cloakbrowser.get_default_stealth_args(),
           ignore_default_args = ["--enable-automation", "--enable-unsafe-swiftshader"],
       )
```

**只用它的公开 API**（`binary_info()` / `get_default_stealth_args()` / `ensure_binary()`），
**不调它的 `launch()`**。实测（`_probe_route_a.py`）：

```
[OK] 原生 chromium 对照完成（同一个驱动）
[OK] cloakbrowser 二进制启动完成（同一个驱动，没有抢槽位）
[OK] 同一驱动下并发 2 个 cloakbrowser 实例: True, True
  驱动 pw.stop() 正常
```

**结论**：这条路线**同时**拿到 stealth 收益、保住我们的所有权模型、
并且**支持同一进程内并发多实例**（`07` §5 的多 worker 隔离设计不受影响）。

**`owns_browser=True` 仍然正确** —— 而且这次是真的我们拥有的。

#### 12.1.1 ⚠️ 「公开 API」这个说法本身漏了东西（本轮补充）

上面这句「只用它的公开 API」**只列了三个函数**，但 `launch()` 里还有
**两个私有步骤**是我们拿不到的：

```
③ _resolve_proxy_config(proxy)        → (proxy_kwargs, proxy_extra_args)
④ _resolve_webrtc_args(args, proxy)   → WebRTC 泄漏防护 args
```

**③ 是功能性缺口**：它对**带凭据的 SOCKS5 / HTTP(S) 代理**绕过 Playwright 的代理路径，
改把凭据写进 Chrome 的 `--proxy-server` flag（理由：Playwright 的 CDP auth interceptor
在某些代理与 Google 域名上会坏 #182；Chromium 的 URL 解析器会在 `=` 处截断密码 #157）。

生效条件是 `_HTTP_PROXY_INLINE_AUTH_PLATFORMS = {"linux-x64","windows-x64"}`
且版本 `>= 146.0.7680.177.5` —— **本机正好全中**。

**⇒ 封装路线在本机会走这条特殊处理，路线 A 不会。**
**处置：`stealth` + 带凭据代理时必须显式报错，不要静默降级**（详见 `07` §3.1.3）。

**方法论**：这次漏项的成因与 §十一 的两次错误**同型** ——
**列出「公开 API 有哪些」不等于列清「封装到底做了什么」**。
正确做法是**逐行读 `launch()` 的流水线，把每一步标成「公开可调 / 私有拿不到 / 副作用」**，
而不是只看 `__all__`。

### 12.2 四组对照：**收益 100% 来自二进制，0% 来自 args**

不做这个对照，就会把「一行 `ignore_default_args`」的功劳记到 CloakBrowser 头上。
四组全部走同一个驱动（`_probe_stealth_source.py`）：

| 探针 | C1 stock 默认 | C2 stock + ignore | C3 stock + ignore + `--fingerprint` | **C4 cloak 二进制** |
|---|---|---|---|---|
| `navigator.webdriver` | `True` | `True` | `True` | **`False`** |
| `typeof window.chrome` | `undefined` | `undefined` | `undefined` | **`object`** |
| `navigator.plugins.length` | `0` | `0` | `0` | **`5`** |
| `screen` | `1280x720` | `1280x720` | `1280x720` | **`1920x1080`** |
| `outer/innerWidth` | `1280/1280` | `1280/1280` | `1280/1280` | **`1296/1280`** |
| `hardwareConcurrency` | `20` | `20` | `20` | `8` |
| WebGL renderer | SwiftShader | SwiftShader | SwiftShader | **NVIDIA RTX 5070 Ti** |
| UA 含 `HeadlessChrome` | `True` | `True` | `True` | **`False`** |

**C1 = C2 = C3 逐项完全相同。**

**三条结论**：

1. **`ignore_default_args` 单独用，一个信号都改不了** ——
   `navigator.webdriver` 仍是 `True`（新 Chromium 的该信号由 CDP 自动化会话决定，
   不是 `--enable-automation` 一个 flag）；
2. **`--fingerprint=*` 在原始 Chromium 上是**惰性**的** ——
   它是给 CloakBrowser 打过源码补丁的二进制读的，stock 二进制直接忽略；
   ⇒ **「我们给 stock Chromium 加几个参数就能隐身」这条路被实测排除**；
3. **收益全部来自那个打过补丁的二进制** ——
   这同时证明 `07` §3.2 里「参数级伪装」这一档的评分应该**下调**：
   它不是「部分有效」，而是**单独使用完全无效**。

⚠️ **并且这解释了 `C2` 决策的正确表述**：
seed 随机化**不是**我们的逻辑，也**不是**靠 args 生效的 ——
**它是 backend 二进制的能力**，我们只负责把 `get_default_stealth_args()` 的输出转交给
`chromium.launch(args=...)`。

### 12.3 路线 B（推荐作为 `docker` 档位的备选）：`cloakserve` + 我们现有的 `cdp` 策略

`cloakserve` 是 CDP server，**不占进程内驱动槽位**（走网络），因此**与 §十一 的不变量不冲突**：

```python
playwright.chromium.connect_over_cdp("http://localhost:9222?fingerprint=11111")
```

**它天然复用我们的 `CdpStrategy`**，而且 `?fingerprint=N` 直接给出 per-worker 隔离 ——
**这正是 `07` §5.2 我们自己设计「端口隔离」想解决的问题，但用 seed 更优雅**
（1 个容器 vs N 个容器/端口；它自带 `--idle-timeout` 回收）。

⚠️ **但它的 `close()` 语义是「断开连接」。**
要真正杀掉某个 seed 的进程需要额外一次 HTTP 调用
（`POST /fingerprint/<seed>/close`）—— 这不是标准 Playwright 能力，
要由 backend 的 `shutdown()` 承担。**（本轮未实测，保持「待验证」等级。）**

### 12.4 因此 `BrowserBackend` 的正确形状

**我 P1 初稿提的 `patches_interaction: bool` 标志是错的方向** ——
它把「backend 可以改写交互层」当成一个**可配置项**，
而 §十 已经证明那件事**在本包的契约下不可接受**。

**正确的表述**：

```python
class BrowserBackend(Protocol):
    """一个「启动输入提供者」。

    注意它**不是**启动器：它不接触 Playwright 驱动，也不 launch。
    它只回答「用什么二进制、带什么参数、忽略什么默认参数」。
    """

    name: str
    engines: frozenset[str]                    # patchright 只支持 chromium
    launch_style: frozenset[str]               # {"launch", "persistent", "cdp"}

    def binary_path(self) -> str | None: ...    # None = 用 Playwright 自带浏览器
    def default_args(self) -> tuple[str, ...]: ...
    def ignore_default_args(self) -> tuple[str, ...]: ...

    # 显式非目标（不是「默认 False 的开关」，是「违反即架构错误」）：
    #   - 不得改写 Page / Locator / ElementHandle / Frame 的方法
    #   - 不得自己调用 sync_playwright().start()
```

**`patches_interaction` 应该写成一条断言而不是一个字段** ——
即 `test_architecture.py` 里加一条：`engine/` 加载 backend 后，
`playwright.sync_api._generated.Locator.click.__module__` 必须仍是 `playwright.sync_api._generated`。

### 12.5 `IGNORE_DEFAULT_ARGS` 的版本脆弱性（记录）

`IGNORE_DEFAULT_ARGS = ["--enable-automation", "--enable-unsafe-swiftshader"]`
定义在 `cloakbrowser/config.py`，**不在 `__all__` 里**（`__all__` 有 20 个符号，不含它）。

**两个选择**：
1. 从 `cloakbrowser.config` 直接 import（内部路径，升级可能改名）→ 换版本会静默少一个参数；
2. 我们自己写死这两个值（**我们已经在 `_probe_route_a.py` 里验证过写死可用**）。

**建议选 2 + 启动后断言** —— 因为根据 §12.2，
`--enable-unsafe-swiftshader` 的忽略是**真实有效**的（它决定 WebGL renderer 是不是 SwiftShader），
一旦静默丢失，指纹立刻退化。**这正属于「静默失效」类，必须断言。**

> ⚠️ 本机 `cloakbrowser` 有更新提示 `0.4.3 → 0.5.10`。
> **上述结论全部基于 0.4.3**；换版本要重跑 §10.2 / §11.2 / §12.2 三张表。

---

### 12.6 生命周期：路线 A 是**透明**的（本轮补测）

路线 A 胜出有**两个**理由，第一个是所有权（§12.1），**第二个是生命周期**。

因为浏览器是**我们的驱动**通过**我们的 `pw.chromium.launch()`** 起的，
`ResourceStack` 看到的对象类型与 `LocalLaunch` **完全一样**，只有 `executable_path` 不同：

| | `playwright` 档位 | `stealth` 档位（路线 A） |
|---|---|---|
| 策略 | `LocalLaunch` | `LocalLaunch`（**同一个类**） |
| `OpenResult` | `browser=<Browser>, context=None, owns_browser=True` | **完全相同** |
| `Ownership` / `Mutability` | `OURS` / `FULL` | **完全相同** |
| `LifecyclePolicy` / `IsolationPolicy` | `close_browser=True, cleanup_context=True, single_worker=False` / `per_worker` | **完全相同** |

⇒ **`LifecyclePolicy` / `IsolationPolicy` 一个字都不用改，也不加新维度。**

**实测（`_probe_lifecycle.py`，只用我们自己的驱动）**：

```
[1] launch 后存活 chrome 进程: [1768, 19404, 20188, 20616, 21268, 25244]
[1] browser.close() 后存活: []
[1] browser.is_connected() = False
[1] => 进程已回收 ✅
[2] 同一驱动再起一个: OK, is_connected=True  ✅
[2b] 驱动上并发 2 个: True, True  ✅
[3] 第一次 pw.stop(): OK
[3] 第二次 pw.stop(): 未报错 => 幂等 ✅
  收尾后残留 chrome 进程: []
```

**最关键的是 `[2]`**：「**关掉 browser 但保留驱动**」成立 ——
这是 worker 内换用户身份时**不必重启驱动**的前提。

**这同时实测确认了 `07` §5.1 已有的判断**（「`playwright`/`system`/`stealth`
三个档位不需要任何并发改动」）—— 之前那是「三者都是进程内的」的**推断**，现在有实测。

#### 12.6.1 ⚠️ 一处我原本要下、但被实测否掉的判断

我原本准备说：封装路线把 `pw.stop()` 塞进 `browser.close()`，
而资源栈是**逆序释放**（`Page → Context → Browser → Driver`），
所以驱动会在 `Driver` 那一轮**之前**就死掉 —— **释放顺序颠倒，会双重 stop 报错**。

**实测结果：**

* 「顺序颠倒」**是真的**（`browser.close()` 里 `pw.stop()`，而 `Driver` 排在它后面）；
* 「双重 stop 报错」**是错的** —— `pw.stop()` 实测**幂等**，第二次不报错；
* 而且在当前单引擎布局下，`Browser` 与 `Driver` 之间**没有别的资源**，
  没有资源会撞上已死的驱动。

**诚实结论：那是一个「潜伏风险」**（若将来在 `Browser` 与 `Driver` 之间插入任何
需要协议往返的资源，它会立刻变成真故障），**不是现成故障**。
**封装路线出局的真正理由仍然是「抢驱动槽位」（§十一），不是释放顺序。**

> 这是本轮**第三次**「先推断、后被实测否掉」。
> 前两次是 §10.1（humanize 零生效）与 §十一（`browser.close()` 会杀掉所有 worker，R1 那次）。
> **共同教训：生命周期与 teardown 语义只能实测，不能从代码结构推断** ——
> 因为「幂等」「异常隔离」这类性质是**运行期行为**，代码里看不出来。

#### 12.6.2 `cloakserve` 的生命周期缝：**可能不需要加字段**

`browser.close()` 对 CDP 是**只断开**，浏览器继续活；
「关掉这个 seed 的进程」需要 `POST /fingerprint/<seed>/close`，**不是 Playwright 能力**。
表面上这需要 `LifecyclePolicy` 的**第四个字段**（或 backend 的 `shutdown()`）。

**但按现有纪律**（`strategies.py`：「只把**我们拥有**的资源交给资源栈；
`cdp`/`ws` 连上的 browser **不登记**」），这个缝**只在「我们主动杀进程」时才需要**。

⇒ **若接受「不主动杀，靠 `--idle-timeout` 自动回收」，`LifecyclePolicy` 仍然不用改。**

**但 `--idle-timeout` 本身要实测**（并入 P2'）：
它的回收语义**是否满足 xdist 的 worker 生命周期** ——
worker 结束后、下一个 worker 复用同一端点时，上一个 seed 的进程是否已回收，
以及**回收延迟**会不会让端点出现「拿着旧身份」的状态。
**这是生命周期问题，不只是隔离问题。**

#### 12.6.3 ⚠️ 新发现：随机 seed 与 `persistent` 档位语义冲突

`get_default_stealth_args()` **每次调用**随机 seed（`config.py:59`），
而 `persistent` 档位的 `user_data_dir` 是**跨会话持久**的：

```
第 1 次： user_data_dir=D, seed=28456  → 按 seed 28456 写缓存/存储/字体配置
第 2 次： user_data_dir=D, seed=71310  → 指纹是 71310，但 D 里是 28456 留下的状态
```

**可能产生「持久化状态与当前指纹不一致」** —— 而这正是可检测的一类。
CloakBrowser 的注释只声明了「screen/window 跨 seed 一致」，
**没有覆盖持久化状态这一层** ⇒ **不能从它的注释推断，只能我们自己实测**。

**两条候选处置**：**(a)** `persistent` 下把 seed 与 `user_data_dir` 绑定；
**(b)** 接受不一致，先 A/B 实测其可检测性。

**这是 `C2`（随机 seed）与 `persistent` 策略交叉才出现的问题 —— 单看任一都发现不了。**
**⇒ 评审方法要补一条：「按维度交叉评审」（seed × 持久化、隔离 × 端点回收），
不能只按「档位」逐条评审。**

### 12.7 ⚠️ 漏掉的**整个类别**：外部资产生命周期（本轮补）

§12.6 讲清了**进程对象**的生命周期，但 CloakBrowser 的**二进制本身**是
**文件系统上的外部资产** —— 它既不是策略、也不是资源栈里的对象、也不是任何 Policy 字段，
**因此在原设计里根本没有位置。**

#### 12.7.1 决定性事实：**它会在后台自己升版本**

`ensure_binary()` 在**三条分支上都**调 `_maybe_trigger_update_check()`
（`download.py:169 / 178 / 197`，**包括「二进制已装好」那条**），后者起 daemon 线程：

```python
threading.Thread(target=_check_wrapper_update, daemon=True).start()
#   └─ httpx.get("https://pypi.org/pypi/cloakbrowser/json", timeout=5.0)
#      → logger.warning("Update available: ...")        ← 我们实测见过这条 stderr 输出
if _should_check_for_update():
    threading.Thread(target=_check_and_download_update, daemon=True).start()
#   └─ 可能 _download_and_extract(version=latest)        ← ~536 MB 后台下载
```

而 `get_effective_version()` **优先采用 auto-update 写下的版本标记**（只要求「比 base 新」）
⇒ **`binary_info()["version"]` 是「漂移后」的版本，不是我们验证过的版本。**

**⇒ `binary_info()` 是「报告器」，不是「钉版器」。**
**⇒ `07` §9 原来写的「用 `binary_info()`；不硬编码」是误判，已改写。**

#### 12.7.2 实测分工（`_probe_asset_lifecycle.py`）

| 调用 | 触发的 update-check | httpx 请求 | stderr |
|---|---|---|---|
| `binary_info()` | **【无】** | **【无】** | 无 |
| `ensure_binary()` | `['wrapper(PyPI 查询)']` | `['https://pypi.org/pypi/cloakbrowser/json']` | ⚠️ `Update available: cloakbrowser 0.4.3 → ...` |

**风险分级（两个检查频率不同，实测）**：

| 检查 | 限流 | 频率 | 后果 |
|---|---|---|---|
| wrapper 版本检查 | **无限流**（每进程一次） | **必现** | PyPI 请求 + **stderr 污染** |
| binary 后台下载 | **3600s** | 至多每小时 | **版本漂移 → 实测前提静默失效** |

实测本机 `_should_check_for_update() = False`（`.last_update_check` 限流中）
⇒ **「漂移」不是每次发生，但「stderr 污染」是必现的。**

#### 12.7.3 结论：只用 `binary_info()`，禁用 `ensure_binary()`

主防线**不是**设 `CLOAKBROWSER_AUTO_UPDATE=false`（那是进程级全局写入），
**而是根本不调那个函数** —— 与 §11.3「不得自己 `sync_playwright()`」同一种纪律，
落地为 `test_architecture.py` 的**第三条 AST 断言**：

```
① backend 不得 sync_playwright
② 加载 backend 后 Locator.click.__module__ 未被改写
③ 我们的代码不得出现 ensure_binary          ← 新增
```

**并在装配期用 `binary_info()['installed']` 校验**（不是启动期）——
否则 `-n 4` 下 4 个 worker 会各失败一次（`07` §3.4.6）。

#### 12.7.4 仍然无人负责的两件事（已知缺口）

| 缺口 | 现状 |
|---|---|
| 多版本堆积 | `~/.cloakbrowser/chromium-<ver>/` 每个 ~536MB，旧版本永久堆积；`clear_cache()` 无人调用。**不在框架职责内**，但要写明 |
| `persistent` + `stealth` | `07` §2.4 表里 `stealth` 默认走 `launch` —— **那 `persistent` + `stealth` 是否受支持？** 谁建目录 / 谁清理 / 进不进 `evidence_dir` / worker 间如何隔离，**一律未表态** |

## 十三、修订后的优先级（取代 §五）

| 优先级 | 事项 | 状态 |
|---|---|---|
| ~~P1~~ | ~~把 `BrowserBackend` 升为一等概念~~ | ✅ **本轮做了**，但形状按 §12.4 修正（是「输入提供者」，不是启动器） |
| ~~P3（`humanize` 建模）~~ | ~~`humanize` 该放 Profile 还是 backend 参数~~ | ❌ **取消** —— §十 判决禁止采用，改为 `07` 的显式非目标 |
| ~~P5（更新证据分级）~~ | ~~补 `navigator.webdriver` 等~~ | ✅ **本轮做了**，而且升级为**对照实验**（§12.2 的四组表） |
| **P2'** | `cloakserve` 能否替代自研 `docker` 档位 | **仍未实测**（需 Docker 环境），保持「待验证」。**并补一条：`--idle-timeout` 的回收语义是否满足 xdist worker 生命周期**（§12.6.2）—— 这是**生命周期**问题不只是隔离问题 |
| **P4'** | 免费版 **1 并发会话** 与 xdist `-n 4` 冲突 | **仍未实测**（需 license 环境）—— 但 §12.1 已证明**并发本身可行**，所以冲突点是**授权**不是**技术** |
| **P6（新）** | 把 §11.3 的驱动槽位不变量写进 `test_architecture.py` | 待做 |
| **P7（新）** | 把 §12.2 的 `--enable-unsafe-swiftshader` 丢失断言写进启动路径 | 待做 |
| **P8（新）** | **带凭据代理的缺口**（§12.1.1）：`stealth` + 带凭据代理时**显式报错**，不要静默降级 | 待做（无代理/明文代理不受影响） |
| **P9（新）** | 向 CloakBrowser 上游提 issue：请把 `_resolve_proxy_config` 提升为公开 API | 待做（它已是独立函数，只是名字带下划线） |
| **P10（新）** | **随机 seed × `persistent` 的持久状态不一致**（§12.6.3）：`persistent` 下把 seed 与 `user_data_dir` 绑定，或先 A/B 实测其可检测性 | 待做 —— **交叉维度问题，单看任一都发现不了** |
| **P11** | **外部资产生命周期**（§12.7）：① 只用 `binary_info()`，禁用 `ensure_binary()`；② 装配期校验 `installed`；③ 第三条 AST 断言；④ 版本记入证据包 | ✅ **已完成（2026-09-14）**。逐项落地：①③ → `tests/test_architecture.py` 的 `test_backend_never_starts_its_own_playwright_driver` 与 `test_no_module_triggers_cloakbrowser_auto_update`（**这两条在本表标「待做」时其实早已存在 —— 该标记与实际分叉，本轮一并纠正**）；② → `engine/profile.py` 的 `_resolve_binary()` 调 `prepared_binary_path()`，确实落在**装配期**而非启动期；④ → 新增 `evidence/bundle.py` 的 `EngineInfo` + `collect()` 采集 + `tests/test_evidence.py` 三个回归测试（真实浏览器一条） |
| **P12（新）** | **`persistent` + `stealth` 是否受支持**（§12.7.4）：若支持，`user_data_dir` 的建/清/隔离/是否进 `evidence_dir` 要表态 | 待决策 |

**✅ 已实测确认无需改动的一项**（§12.6）：
`stealth` 档位在**生命周期**上与 `playwright` 档位是同一档 ——
`OpenResult` / `Ownership` / `Mutability` / `LifecyclePolicy` / `IsolationPolicy` **全部相同**，
**不加新维度、不加新字段**。且实测支撑：`browser.close()` 真回收进程（6→0）、
驱动可串行/并发复用、`pw.stop()` 幂等。

**P4' 的重要澄清**：初稿把「1 并发会话」写成与我们的并发设计冲突。
**实测显示技术层面不冲突**（§12.1 同驱动并发 2 实例成功），
**冲突纯粹在免费授权的额度上** —— 因此正确的做法是
**启动失败时给出清晰报错**，而不是在 `Profile` 里建一个「并发上限」概念
（那会为了一个商业额度往我们的类型系统里加一个不变量）。

---

## 十四、净结论（本轮）

**用户那条意见是对的，我的核实对了，但我随后有三个判断有问题**（两处推翻 + 一处漏项）。

| 判断 | 对错 | 依据 |
|---|---|---|
| CloakBrowser 不是二进制管理器，是完整 Playwright 封装 | ✅ 对 | §零–§三 |
| 我们手拼 `--fingerprint` 是重复劳动 | ✅ 对 | §0.4 |
| `humanize` 对我们默认路径零生效 | ❌ **错** | §10.1（只查了 `patch_page`，漏了 `_patch_locator_class_sync`） |
| `humanize` 可以叠加（方案 A） | ❌ **错** | §10.2（H1/H2/H3/H4 四项契约破坏） |
| 用 `cloakbrowser.launch()` 接进 backend | ❌ **错** | §十一（驱动槽位互斥，五场景全败） |
| 路线 A「只用它的公开 API」就等价 | ❌ **漏项** | §12.1.1（`_resolve_proxy_config` / `_resolve_webrtc_args` 是私有，拿不到；前者在本机平台**生效**） |
| 封装路线「释放顺序颠倒会导致双重 stop 报错」 | ❌ **错** | §12.6.1（`pw.stop()` 实测**幂等**；是潜伏风险，不是现成故障） |

**四次问题的形状**

* **前三次同型**：**只查一个入口就下结论。**
* **第四次不同型**：**从代码结构推断运行期语义**。

| 次 | 查了什么 | 漏了什么 |
|---|---|---|
| 1 | `cloakbrowser --help`（CLI） | Python API 的 20 个符号 |
| 2 | `patch_page` | 它下面调用的 `_patch_locator_class_sync()` |
| 3 | `__all__` 里的公开函数 | `launch()` 内部的**私有步骤** |
| 4 | 资源栈的**释放顺序**（读代码） | 「`pw.stop()` 是否幂等」是**运行期行为**，代码里看不出来 |

**因此本轮的纪律结论（比技术结论更重要），两条**：

> **(1) 对一个会改写我们依赖的层的第三方库，
> 「它的公开 API 有哪些」不足以判断兼容性** ——
> 必须**逐行走一遍它的主流程**，把每一步标成
> **「公开可调 / 私有拿不到 / 副作用」**三档。
>
> **(2) 生命周期与 teardown 语义只能实测，不能从代码结构推断** ——
> 「幂等」「异常隔离」「进程是否真的回收」都是**运行期行为**。
> 本轮 `browser.close()` 回收进程（6→0）与 `pw.stop()` 幂等两条
> **都是靠探针才拿到的**，读代码读不出来。

**技术结论**：

1. **`stealth` 档位走「路线 A」** —— CloakBrowser 二进制 + 我们的驱动 + 我们的 `chromium.launch()`；
2. **`humanize` 是显式非目标**，理由写进 `07`（附 §10.2 的四项契约破坏作依据）；
3. **驱动槽位单例是架构不变量**，用 `test_architecture.py` 守住；
4. **`docker` 档位优先评估 `cloakserve`**（走 CDP，不受 §十一 约束），但保持「待验证」；
5. **`stealth` 的证据分级要加一条**：参数级伪装**单独使用完全无效**（§12.2 的 C1=C2=C3）；
6. **✅ 生命周期这一环不用改** —— `stealth` 与 `playwright` 在
   `OpenResult` / `Ownership` / `Mutability` / `LifecyclePolicy` / `IsolationPolicy` **全部相同**，
   **不加新维度、不加新字段**（§12.6，有实测支撑）；
7. **评审方法要补「按维度交叉」** —— `C2`（随机 seed）× `persistent` 的矛盾
   **单看任一档位都发现不了**（§12.6.3）。

### 本轮证据表

| 证据 | 复现方式 |
|---|---|
| `Locator` 类被改写 | `_probe_humanize.py`：`Locator.click.__qualname__` |
| H1 严格模式静默失效 | `_probe_humanize.py`：多匹配 `.dup` 静默点 `dup1` |
| H2 kwargs 被丢弃 | `_probe_humanize.py`：`button="right"`→左键；`position` 落点 (47,17) |
| H3 异常脱离 Playwright 体系 | `_probe_humanize.py`：`ElementNotAttachedError`，`isinstance PlaywrightError = False` |
| H4 进程级全局 patch | `_probe_humanize.py`：`Locator.click.__module__ == 'cloakbrowser.human'` |
| humanize 性能代价 ~125× | `_probe_humanize_cost.py`：中位数 33.4ms → 4165.3ms |
| 驱动槽位互斥（五场景） | `_probe_coexist.py 1_own_first / 2_cloak_first / 3_relaunch / 4_two_live / 5_our_launch_after` |
| 路线 A 可行 + 同驱动并发 | `_probe_route_a.py` |
| 收益 100% 来自二进制 | `_probe_stealth_source.py`（C1=C2=C3 vs C4） |
| 生命周期透明（进程回收 / 驱动复用 / `pw.stop()` 幂等） | `_probe_lifecycle.py`（psutil 数 chrome 进程） |
| `binary_info()` 零副作用、`ensure_binary()` 会请求 PyPI | `_probe_asset_lifecycle.py`（patch 掉 httpx，不真发请求） |

> 探针脚本位于 `base/ui_ops/probes/`（含 `README.md` 说明运行方式），
> 用 `D:\miniconda3\python.exe` 运行（`cloakbrowser` 0.4.3 装在那里；
> 本项目的 `.venv` **没有**装 cloakbrowser，这是刻意的 —— 我们不需要依赖它）。

