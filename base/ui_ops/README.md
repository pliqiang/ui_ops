# ui_ops —— 与业务无关的 UI 自动化基础库（新框架）

**状态**：Phase 0（骨架与公共 API 面）+ Phase 1（最小纵切）+ Phase 2（engine 完整化）已完成
**设计文档**：[`doc/architecture/README.md`](../../doc/architecture/README.md)
**阶段任务**：[`doc/tasks/phase-0-skeleton.md`](../../doc/tasks/phase-0-skeleton.md)、[`doc/tasks/phase-1-vertical-slice.md`](../../doc/tasks/phase-1-vertical-slice.md)、[`doc/tasks/phase-2-engine.md`](../../doc/tasks/phase-2-engine.md)

---

## 这是什么

`ui_ops` 是**从零重写**的 UI 自动化基础库，与旧包 `base/playwright_ops` 并列存在。

> **新框架不提供旧包的任何 API 兼容。** 两者是各自独立的包：概念本身就换了
> （旧的 `Page` 门面被拆成 `View`（契约）+ `Scope`（运行时权威）），所以不存在兼容层。
> 业务层按 POM 模块分批迁移，全部迁移完成后再删除旧包。

对使用方的全部心智负担只有四个概念：

| 概念 | 谁创建 | 一句话职责 |
|---|---|---|
| `Scope` | 框架（每个 BrowserContext 一个） | 页面与身份的唯一权威；导航与业务事件等待的入口 |
| `View` | 使用方 | 一个页面/区域的契约：`route` + 定位器声明 + 意图方法 |
| `Element` / `ElementList` | 框架（由 View 的声明解析） | 可交互、可取值、可收窄、可遍历的页面对象 |
| `Check` | 使用方调用 | 断言；语义与 Playwright `expect` 一致 |

```python
from ui_ops import Scope, View, Locator as L, check

class FileListView(View):
    route = "/v/list/{space}"
    upload_btn = L.css("button.upload").desc("上传按钮")
    file_rows = L.css(".file-row").many().desc("文件行")
    dialog = L.css(".ant-modal").desc("弹窗")

    def row(self, name: str) -> "Element":
        return self.file_rows.where(text=name)

def test_上传文件(scope: Scope):
    view = scope.goto(FileListView, space="demo")
    with scope.track("POST", "/api/files/upload") as resp:   # 业务事件等待
        view.upload_btn.click()
    assert resp.json()["code"] == 0
    check(view.file_rows).to_have_count(3)
    # 「点击已发出但没生效」用 retry 解决（框架**绝不**隐式重试 click）
    scope.retry(view.upload_btn.click, until=view.dialog.is_visible, attempts=3, interval=0.5)
```

---

## 三条硬约束（可执行，不是口头约定）

由 `tests/test_architecture.py` 用 AST 精确守护，**从第一天起要求 0 违反**：

1. **引擎依赖收口**：只有 `ui_ops/engine/` 与 `ui_ops/adapter/` 两个目录可以依赖引擎库；
2. **新包自足**：不得依赖旧框架包的任何模块（并行期规则 2）；
3. **无模块级可变全局**：多用例并发（xdist 多 worker）与多配置共存时不会互相覆盖。

另外两条由其他测试守护：

* `ms()`（`ui_ops/units.py`，中立叶子模块）**是全包唯一的秒→毫秒换算点**
  （Phase 2 起 engine 也用它，因此它从 `adapter` 提到了中立位置，engine 不再依赖 `adapter`）；
* 导入本包（含 `pytest_plugin` 占位）**不需要 pytest / allure**（子进程实测）。

---

## 运行测试

从仓库根执行（包**没有**安装进 `.venv`，测试用 `conftest.py` 里的显式 `sys.path` 引导）：

```powershell
# 新框架测试
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q

# 旧包基线：迁移期间必须保持 28 passed（证明旧包未被碰）
.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q

# 语法与导入完整性
.venv\Scripts\python.exe -m compileall -q base/ui_ops/ui_ops
```

### 浏览器可用性

真实浏览器用例会**先在子进程里探测**，按 `bundled chromium → 系统 Chrome → 系统 Edge` 的顺序选一个；
三者都不可用时，依赖浏览器的用例 `pytest.skip`（附探测错误），架构测试与替身单测仍然真实运行。

> **当前状态（2026-09-17 实测）**：`probe_browser()` → `chromium:bundled`（ok），
> 即本机 `ms-playwright` 里**已有**当前钉定版本要求的 Chromium，测试直接用它，**不走** `channel="chrome"` 兜底。
>
> ⚠️ 本文早期版本写的是「本机没有 `playwright==1.48` 要求的 `chromium-1140` → 退化到系统 Chrome」——
> 那是 Phase 1/2 当时的事实，**现在两个前提都已不成立**（`chromium-1140` 与 `chromium-1234` 都在，`ffmpeg-1010` 也在）。
> **探测机制本身没变，变的只是它在这台机器上的结果**；凡「缺哪个二进制」的结论都带环境前提，换机器请以探测输出为准。

> ⚠️ **屏幕预设的默认组合是「全屏 + 有头」**（`--po-screen=fullscreen`）。
> CI / 无显示环境请**显式**写 `--po-screen=native`（或 ini `po_screen = native`），
> 否则会在**装配期**得到一条明确的报错（「预设要有头 + 环境无头」），
> 而不是静默把会话变成有头。四个预设与两种模式的取舍见
> [`doc/architecture/07-launch-profiles.md`](../../doc/architecture/07-launch-profiles.md) §十五。

### 需要真实外部环境的用例（默认跳过）

本机当前**只有这一类**会 skip（2026-09-17 实测：全量 2 条）：

* `@pytest.mark.manual` + 环境变量：`UI_OPS_CDP_ENDPOINT`（CDP 连接）、`UI_OPS_WS_ENDPOINT`（WebSocket 连接）
  ——需要一个**真实可连的远程调试端点**（例如先手动起一个带 `--remote-debugging-port=9222` 的 Chrome），本机没有。
  位置：`tests/test_engine_strategies.py:173 / :197`。

> 需要引擎自带 `ffmpeg` 的**录像用例现在会真实运行**（`ffmpeg-1010` 已在本机）。
> 本文早期版本把它也列进「会明确 skip」，那是当时的事实。

这些无法在本机验证的原因都写在 [`PHASE1_FINDINGS.md`](PHASE1_FINDINGS.md) 与
[`PHASE2_FINDINGS.md`](PHASE2_FINDINGS.md) 里，**没有一条是靠降低断言强度换来的绿灯**。

---

## 收口自检命令

```powershell
# 除 engine/ 与 adapter/ 外，不得出现引擎导入（输出应为 0）
.venv\Scripts\python.exe -c "import pathlib,re; bad=[str(p) for p in pathlib.Path('base/ui_ops/ui_ops').rglob('*.py') if 'import playwright' in p.read_text(encoding='utf-8') and not re.search(r'[\\/](engine|adapter)[\\/]', str(p))]; print(len(bad), bad)"

# 不得依赖旧框架包（**预期输出恰好 1 条命中，且只有那一条**——见下方说明）
.venv\Scripts\python.exe -c "import pathlib; print([str(p) for p in pathlib.Path('base/ui_ops').rglob('*.py') if 'playwright_' + 'ops' in p.read_text(encoding='utf-8')])"

# engine 不得依赖适配层（Phase 2 硬验收项，输出必须是 `engine -> adapter: []`）
.venv\Scripts\python.exe -c "import pathlib; ps=list(pathlib.Path('base/ui_ops/ui_ops/engine').rglob('*.py')); print('engine -> adapter:', [p.name for p in ps if 'adapter' in p.read_text(encoding='utf-8')])"
```

> 两条命令都是**子串扫描**，因此代码与文档字符串里都不会出现被禁的写法——
> 真正的规则由 `test_architecture.py` 用 AST 判定（那比子串匹配严格得多）。
>
> **关于第二条的「恰好 1 条命中」（2026-09-17 实测）**：唯一的命中是
> `ui_ops/engine/compat.py` 里 `TestedPair` 的 `evidence` 文本
> （「全量回归 `base/ui_ops/tests` + `base/…/tests` 通过」）——
> 那是一句**可核查的事实记录**，里面出现的是旧包的**路径字符串**，不是 import。
> 把它改写成绕开字面量的形式会削弱这条证据的可读性，因此**保留它，并在此声明这一条预期**。
> 真正的规则（不得 import 旧包）仍由 AST 测试守护且**当前 0 违反**。

---

## 目录结构

```
base/ui_ops/
├── ui_ops/
│   ├── __init__.py       公共 API 面（四个核心概念 + 工具 + 异常）
│   ├── errors.py         公共异常层次（TargetError 携带 selector/matches/url/frame_chain）
│   ├── units.py          中立叶子：ms() 唯一的秒→毫秒换算点（engine 与 adapter 各自导入）
│   ├── engine/           引擎与浏览器生命周期（唯一依赖引擎库的目录之一）
│   │   ├── options.py        纯数据配置（全 frozen，单位统一为秒）
│   │   ├── assembly.py       显式映射 + 白名单校验 + 空值语义
│   │   ├── stack.py          资源栈（登记即拥有、按 owner 分层、逆序、异常隔离）
│   │   ├── strategies.py     四种连接策略 + OpenResult.owns_browser（注册表只读视图 + register 扩展）
│   │   ├── engine.py         Engine 门面（装配展开、策略选择、启动重试、所有权、版本关卡）
│   │   ├── context.py        Context 句柄（页面、能力挂载、事件源、视频产物）
│   │   ├── event_hub.py      事件订阅/派发（去重挂载、引用计数摘除）
│   │   ├── network_ring.py   网络环形记录器（Context 的网络日志后端）
│   │   ├── endpoint.py       docker 档位的 per-worker 端点分配
│   │   ├── page.py           PageHandle（导航、激活、截图、释放）
│   │   ├── handles.py        事件携带的句柄：下载 / 对话框
│   │   ├── events.py         框架事件类型 + 事件源绑定表
│   │   ├── capabilities.py   tracing / CDP / Clock 的薄包装（守卫读 Policy）
│   │   ├── compat.py         版本垫片（过低硬失败、过高 warning）
│   │   ├── probe.py          资产/能力探测
│   │   ├── profile.py        启动档位（浏览器从哪来 / 是谁的 / 谁销毁）—— 见 07 篇
│   │   ├── policy.py         档位的运行语义（Ownership / Mutability / Isolation / Lifecycle / clock_allowed）
│   │   ├── backend.py        「启动输入提供者」（二进制 + 默认参数，**不 launch**）
│   │   └── screen.py         屏幕适应预设（全屏 / 固定大小的一次成对选择）—— 见 07 篇 §十五
│   ├── adapter/          定位 / 操作 / 等待 / 断言原语 + 异常翻译（另一个）
│   ├── scope/            页面权威、登记表、retry（等待出口）
│   ├── ui/               View 基类、Locator 描述符、Element / ElementList
│   ├── verify/           check 断言
│   ├── evidence/         取证与报告（collector / bundle / policies / reporter + adapters/allure）
│   └── pytest_plugin/    pytest 集成（包：_settings/_engine/_fixtures/_reporting/_stash/_xdist；
│                         同名 pytest_plugin.py 是兼容外观，只为按路径读源码的静态守护存在）
├── tests/                架构测试 + 替身单测 + 真实浏览器纵切 + engine 回归（test_engine_*.py）
├── PHASE1_FINDINGS.md    Phase 1 五个假设的结论、文档矛盾与未实现清单
└── PHASE2_FINDINGS.md    Phase 2 的实测发现、文档矛盾与未实现清单（含一个真实 bug）
```

---

## 本阶段明确没有做的事

Phase 1：`login` / `idle` / `expect_download`、`capture` / `reporter`、
`frame` 之外的下钻细节、软断言 `check.soft`、pytest 插件与作用域阶梯
（完整清单与理由见 [`PHASE1_FINDINGS.md`](PHASE1_FINDINGS.md) 最后一节）。

Phase 2：CDP / WS 的**真实连接**验证（本机没有可连的调试端点）、
真实录像产物验证（本机缺引擎自带的 `ffmpeg`）、
「对话框/下载谁来决定怎么处理」的策略（属于 `scope` / `evidence`）、
多引擎抽象与 async 双实现（设计文档明确不做）
（完整清单与理由见 [`PHASE2_FINDINGS.md`](PHASE2_FINDINGS.md) 最后一节）。
