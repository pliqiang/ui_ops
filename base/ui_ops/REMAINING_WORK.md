# `base/ui_ops/` 剩余工作清单

> **范围**：只覆盖框架包 `base/ui_ops/ui_ops/` 自身。**不含业务层迁移**——Phase 6 暂缓，本文不列业务项。
>
> **性质**：把分散在 `doc/architecture/07-launch-profiles.md`、五份 `PHASE*_FINDINGS.md` 与各任务文档里的「未做 / 留白 / 未验证」汇总成一张可执行清单。**每一项都给出权威出处**，便于核对而无需重读全部文档。
>
> **首次汇总**：2026-09-14。修改本文时请同时核对第七节的建议顺序。

---

## 零、基线

### 2026-09-25 实测（当前）

| 项 | 值 |
|---|---|
| 包规模 | **14998 行**（62 个 `.py`） |
| ├ 顶层 | 741（6 个模块：`errors.py` / `ocr.py` / `polling.py` / `units.py` / `__init__.py` / 兼容外观 `pytest_plugin.py` 9 行） |
| ├ `engine/` | 5589（20 个模块，含 `endpoint.py` / `event_hub.py` / `network_ring.py`） |
| ├ `scope/` | 2398（10 个模块） |
| ├ `evidence/` | 1379（7 个模块，含 `adapters/allure.py`） |
| ├ `adapter/` | 1436（6 个模块） |
| ├ `ui/` | 1430（4 个模块） |
| ├ `verify/` | 831（2 个模块） |
| └ `pytest_plugin/` | 1194（7 个模块；**已由单文件拆为包**） |
| 测试 | **42 个文件 / 731 条用例**（729 passed + 2 skipped） |
| 全量结果 | **729 passed, 2 skipped**（`base/ui_ops/tests`） |
| 架构不变式测试 | **12 条**（`tests/test_architecture.py`）+ **4 条文档契约**（`tests/test_docs_contract.py`） |
| 引擎版本 | `playwright==1.62.0` |
| 阶段状态 | Phase 0–5 **全部完成**；Phase 6 暂缓 |
| 版本管理 | **2026-09-25 起本仓库有了 git**（此前无 `.git`）：基线 `0924d06` → `604db2c`（阶段2）→ `79e0288`（阶段3）→ `6ab9bac`（阶段4） |

> **口径说明**：分项**含各目录的 `__init__.py` 与空行**，且分项之和 = 总计
> （本轮实测核对：741+5589+2398+1379+1436+1430+831+1194 = 14998）。
> 上一版表的「总计 15847」与它自己的分项之和（14658）**不符**——这是本套文档漂移过的又一例，
> 已按实测口径统一。

> **本轮（09-25）变化：五阶段优化（方案经批准、全程留痕）**
>
> | 阶段 | 内容 | 提交 | 验证 |
> |---|---|---|---|
> | 0 | 卫生批 8 项（`Dict→dict` 注解、死代码、`Timeouts.as_dict` 改字段驱动、allure MIME 补 ZIP/WEBM、captcha 示例对齐非幂等禁令、frame 未命中重分类…） | `0924d06`（并入基线） | 693 passed |
> | 1 | collector 失败页口径统一（截图/DOM 与定位器采样**同源**）+ pytest 插件接通 Reporter（新增 `--po-report`） | 同上 | 699 passed |
> | 2 | Context 运行时补课：监听器生命周期（去重挂载/退订真摘）、`_handles` 剪除、等待路径错误保真、只读 `known_pages` | `604db2c` | 711 passed |
> | 3 | 结构重构：`pytest_plugin` 拆包（**测试零改动**）+ Context 抽 `EventHub` / `NetworkRing`（公开面 27 项快照钉死） | `79e0288` | 712 passed |
> | 4 | 扩展机制与配置诚实化：四表 `register` + 只读视图、`Engine.start` 自动 expand、`strategy` 三态哨兵、Clock 守卫改 Policy、Scope mixin 宿主契约自检 | `6ab9bac` | 726 passed |
>
> **对外语义变化（使用者需要知道的三条）**：
>
> 1. **`strategy` 默认值由 `"launch"` 改为 `None`（三态哨兵）**：不写 = 随档位；
>    显式写了且与档位不同 → 装配期 `ConfigError`（旧行为是**静默**按档位策略连）。
>    消费点一律读 `resolved_strategy`。
> 2. **装配期展开收进引擎**：`Engine.start()` 自动执行 `Screens.expand ∘ Profiles.expand`
>    （`engine.prepare`），调用方不再自己拼链——拼接顺序颠倒会静默跳过冲突检测，这个自由度已消失。
> 3. **注册表可扩展**：`Profiles` / `Backends` / `Screens` / `EventBindings` / `Strategies`
>    各有 `register(...)`，公开 `TABLE` 是 `MappingProxyType` 只读视图；登记后
>    `EngineOptions(profile=.../strategy=...)` 的构造期校验**立即接受**该名字。
>    ⚠️ `pytest --help` 的档位/预设清单是**插件导入期快照**——业务侧 `register` 要在自己的
>    conftest 顶部完成（运行期 `get`/`expand` 读活表，不受影响）。
>
> **本轮关闭的遗留项**：`t9-F1`（基线误收 `$null` 重定向产物 → 随 `6ab9bac` 移除）；
> `Strategies.TABLE` 与另外四张注册表的一致性缺口（本轮补齐：只读视图 + `register` +
> 校验改读活注册表，并加 3 条回归——**注意这条不只是加视图**：若校验仍读出厂常量
> `STRATEGY_NAMES`，登记进来的策略名会在 `EngineOptions` 构造期被拒，注册表就成了装饰品）。
>
> **收尾提交（本次）**：上述注册表对齐 + 文档回写（本台账基线、`07` 篇的注册表约定与
> `strategy` 判据、`README` 目录树）——全量 **729 passed, 2 skipped**。
>
> **本轮仍未验证（环境受限，保持原状）**：`docker` 档位成本、反爬档位实测——
> 需要容器 / 反爬环境，本机跑不了；判据与步骤仍见本清单既有条目。

### 2026-09-17 实测（历史快照，保留以便对照）

| 项 | 值 |
|---|---|
| 包规模 | **15847 行**（53 个 `.py`） |
| ├ 顶层 | 1705（`pytest_plugin.py` / `errors.py` / `polling.py` / `__init__.py` / `units.py`） |
| ├ `engine/` | 5536（18 个模块，含 `endpoint.py`） |
| ├ `scope/` | 2343（8 个模块） |
| ├ `evidence/` | 1590（7 个模块，含 `adapters/allure.py`） |
| ├ `adapter/` | 1419（6 个模块） |
| ├ `ui/` | 1367（4 个模块） |
| └ `verify/` | 698（2 个模块） |
| 测试 | **42 个文件 / 689 条用例**（687 passed + 2 skipped） |
| 全量结果 | **687 passed, 2 skipped**（`base/ui_ops/tests`；旧包另 28 passed，合计 715 passed） |
| 架构不变式测试 | **12 条**（`tests/test_architecture.py`）+ **4 条文档契约**（`tests/test_docs_contract.py`） |
| 引擎版本 | `playwright==1.62.0` |
| 阶段状态 | Phase 0–5 **全部完成**；Phase 6 暂缓 |

> **本轮（09-17）相对 09-14 的变化**：
>
> 1. **G2 落地**——`docker` 档位的 per-worker 端点分配（`engine/endpoint.py` + 14 条回归 + 3 次破坏性验证），
>    **真缺口至此清零**；容器端到端用本机 `wslc` 实测四路互不串；
> 2. 新增**文档契约测试 4 条**与 View 契约自检的遮蔽检查（+2 条回归）；
> 3. 修掉一条**毫秒级计时竞态**的脆弱断言（`test_real_clock_advances_the_page_clock`——
>    它此前在真实浏览器 + 全量负载下偶发假红：`resume()` 前后两次采样只差一次往返，
>    而 `>` 比较的分辨率是毫秒）。该用例现在改为「隔 0.2 秒再采一次，必须变大」，
>    **断言强度不降反升**；
> 4. 把长期存在的**文档漂移**收口（`02` 模块清单、`phase-0`/`phase-1` 共 19 行任务状态与
>    3 处产出物落点、`07` 的钉定版本），**并新增机械守护使这类漂移在发生的那一刻变红**。
>
> **新增的两条守护当场就抓到了本轮的作者本人**：`endpoint.py` 未登记进 02 篇、
> 以及 `_WORKER_ID = re.compile(...)` 被判为模块级可变对象（改代码而非放宽守护）。

### 2026-09-14 实测（历史快照，保留以便对照）

| 项 | 值 |
|---|---|
| 包规模 | **14251 行**（升级 Playwright + 补 P11-④ + 加 Clock 之后） |
| ├ 顶层 | 1677（`pytest_plugin.py` 1115 / `errors.py` 232 / `polling.py` 199 / `__init__.py` 91 / `units.py` 40） |
| ├ `engine/` | 5280（17 个模块） |
| ├ `scope/` | 2324（8 个模块） |
| ├ `evidence/` | 1590（7 个模块，含 `adapters/allure.py`） |
| ├ `adapter/` | 1419（6 个模块） |
| ├ `ui/` | 1341（4 个模块） |
| └ `verify/` | 620（2 个模块） |
| 测试 | 34 个文件 / 614 条用例 |
| 全量结果 | 612 passed, 2 skipped（含旧包 28 条基线） |

> 模块数含各目录的 `__init__.py`；与早期版本的计数口径可能相差一两个（旧数未标注口径）。
> **两套口径不一致这件事本身就是本轮要修的漂移**——`doc/tasks/README.md` 当时写的是
> 「13714 行 / 570 条」，与本表相差 500 余行、44 条用例。现已统一到 09-17 实测口径。

---

## 一、真缺口：设计承诺了但用不了（**0 项 —— 已清零**）

| # | 缺口 | 现状 | 影响 | 权威出处 |
|---|---|---|---|---|
| ~~**G2**~~ | ~~`docker` 档位的 worker 端口隔离~~ | ✅ **已于 2026-09-17 落地**，见 §六.6 | — | `07-launch-profiles.md` §5.5 / §七 步骤 7 |

> **G1（`attached` 借用 context）已于 2026-09-14 落地**，见 §六.4。
> **G2 于 2026-09-17 落地**，见 §六.6。**真缺口至此清零。**

---

## 二、真技术债（0 项）

**T1（`evidence → ui` 反向依赖）已于 2026-09-14 解决**，见 §六.5。

> **一处更正**：本文初版把 T1 描述成「唯一一处层级方向不干净」，**说重了**。
> 核对代码后的事实是：那条边本来就在 `test_architecture.py` 的允许表里、
> 也在 `02` 篇第 62/77 行明确声明过——**是登记过的依赖，不是隐藏的越界**。
> 准确的描述是「依赖图里**唯一一处可以消掉的边**」，而它现在消掉了。

---

## 三、未验证：缺环境，不是缺代码（**2 项**）

| # | 项 | 缺什么 | 备注 |
|---|---|---|---|
| V1 | `docker` 档位的**四组成本实测** | 容器环境 | 不测就**「档位存在的理由未经验证」**（`07` §5.6 / §九）。**本机 `wslc` 已验证可起多容器**，四组配置现在做得成 |
| ~~V2~~ | ~~CDP / WS 的**真实连接**用例~~ | — | ✅ **已覆盖**（2026-09-19）：真实容器化 Chromium + 我们的 `Engine(strategy="cdp")` 端到端跑通，见 §六.6 与 `07` §七.3 |
| ~~V3~~ | ~~真实 `.webm` 视频产物~~ | — | ✅ **已关闭**（2026-09-19 复核）：`test_real_video_artifacts_after_close` **真跑通过**（非 skip），产出真实 `.webm`。此前那行「本机缺 ffmpeg」是过期记录——1.62 起 `ffmpeg-1011` 已就位，用例注释里早就写了「已真实运行」 |
| V4 | 反爬浏览器在**真实反爬站**上的通过率 | 真实站点 | `07` §九 |

**时效性风险 —— ✅ 已关闭（2026-09-19）**

> **升级已执行并验证**：`cloakbrowser 0.4.3 → 0.5.10`，**结论零漂移**。
> §14.4 清单上的探针**逐条复现**（`_probe_stealth_source` 的八项独有指纹**逐字相同**、
> `_probe_coexist` 五场景错误文本逐字相同、生命周期 / PID / launch_close / asset / humanize 全部一致），
> 全量回归 **665 passed / 2 skipped** 与升级前逐字相同。
> **二进制版本没变**（`146.0.7680.177.5`），因此反检测结论的前提未动。
> `TESTED_PAIRS` 已加入 `0.5.10` 那条（`0.4.3` 保留为历史），`pyproject.toml` + `uv lock` 已同步。
> 完整记录见 `07` §14.7.2。
>
> **这条风险现在由机器守着，而不是靠人记着**：
>
> 1. **到期判据**：`tests/test_version_pairing.py::test_installed_cloakbrowser_matches_the_recorded_one`
>    —— 包一升级而表没更新就**立刻变红**，消息里列出要重跑什么。
>    **本次升级实测到它按设计工作**：升级完成、表未更新时，它是全量里唯一的红；
> 2. **自主升级入口**：`probes/_probe_upgrade_contract.py` —— 七项**秒级**契约
>    （私有面在不在、形状变没变），用**退出码**回答「这一版能不能用」；
>    四项破坏性验证全部 RED，且各项**独立可诊断**。完整说明见 `07` §14.7.3；
> 3. **它不检查反检测效果**（那要跑重探针，分钟级）——这个边界写在探针输出末尾，
>    避免被误当成「升级验证全部完成」。

---

## 四、明确留白：设计上就不做（不建议动）

列在这里是为了**防止后来者把它们当遗漏重复提**。

| 项 | 为什么不做 | 出处 |
|---|---|---|
| `Context.off(event, handler)` | `on()` 已经返回 unsubscribe，再给一个 API 只是重复 | `PHASE2_FINDINGS.md` §四 |
| `persistent` 模式下的多身份 | 引擎限制（`launch_persistent_context` 只产出一个 context），不可行 | 同上 |
| `where(visible=)` 支持非 CSS 基选择器 | 引擎不提供 self-visible 语义；**宁可变红也不静默降级** | `PHASE3_FINDINGS.md` §五 |
| `retry` 包住多步流程 | 只包单个动作——包流程会让失败点无法定位 | 同上 |
| 动作级糖（`click_until`）与 `until` 进动作签名 | 任务表明确否决；有测试断言 `Element` 上不存在这些名字 | 同上 |
| `expect_download` 的「等文件落盘超时」 | 引擎的 `Download.path()` 不接受超时，框架不伪造引擎不支持的参数 | 同上 |
| `ElementList.snapshot()` | 现策略是「不缓存 + 一次遍历只数一次」，等真有需求再加 | `PHASE4_FINDINGS.md` §七 |
| 契约自检的自动执行（import 期 / 收集期） | 定位器常由用例层直接使用，自动执行会大量误报；保持**显式调用** | 同上 |
| `--po-*` 与 `pytest-playwright` 的互操作约定 | 两者各自管自己的 fixture；将来要直接用 `page` fixture 时另立条目 | `PHASE5_FINDINGS.md` §12 |
| `humanize` / 任何改写 `Locator` 的第三方交互层 | **架构不允许**，不是「暂不支持」——本包全部差异化都建立在「我们拥有交互层」这个前提上 | `07-launch-profiles.md` §八 |

---

## 五、小的确定项（**已清零**，2026-09-14）

| # | 项 | 处置 |
|---|---|---|
| S1 | `or_` 跨族并集的报错文案写着「…留到 Phase 2」 | ✅ 改为「**明确不支持**」并给出理由（`internal:` 是未公开 API，与「不 import 第三方私有常量」的纪律冲突）。`adapter/locator.py` + `ui/locator.py` 两处 |
| S2 | `test_skeleton.py` 的 docstring 写着「`pytest_plugin` 占位」 | ✅ 订正为「插件是真实实现（1115 行），因此必须优雅降级」 |
| S3 | `expect_dialog()` 不存在 | ✅ **补齐**（判断依据见下） |

**S3 的判断依据**（不是为对称而加）：

* 对话框会**阻塞页面**——不处理它，后续每个动作都会挂住。所以「做动作」与「接住对话框」
  必须成对出现，与 `expect_download` 同型；
* 而 `RequestFailed` **没有**加包装：它只是**观察**，用 `on` 订阅后照常继续，
  包一层不增加任何正确性。**只给会阻塞的那一个加**；
* 另一个实测差异：`expect_dialog` 走 `expect_event` 的**一次性**等待，监听随动作结束消失；
  而常驻的 `on(DialogOpened, ...)` 会**永久**关掉引擎「无人监听则自动关闭」的语义，
  于是**下一个**没人处理的 `confirm()` 会把页面挂死。这一条做过破坏性验证：
  把实现换成常驻监听后，测试在 75 秒超时（页面真的挂住了）。

API 面因此从 55 增到 **56**，`test_scope_surface.py` 的清单与计数测试已同步更新并写明理由。

---

## 六、已完成（记录以免重复劳动）

### 6.6 **G2 已落地：`docker` 档位的 per-worker 端点分配（2026-09-17）**

**缺口原文**：`docker` 档位的 `IsolationPolicy` 声明 `endpoint="per_worker"`（意图：每个 worker 连自己的
浏览器端点），但**没有任何代码消费这个声明** —— `-n 4` 下四个 worker 全连 `--po-endpoint` 给的
同一个端点，共享 namespace 里互相看到对方的页面。

| 改了什么 | 位置 |
|---|---|
| 新增 `endpoint_for_worker(base, worker)` / `worker_index(worker)` —— **纯函数、不依赖 pytest** | `engine/endpoint.py` |
| `PluginOptions.engine_options(worker=...)` 新增可选参数；档位 `endpoint=per_worker` 时偏移，其余原样 | `pytest_plugin.py` |
| 会话 fixture 传入 `_worker_id()`（读 `PYTEST_XDIST_WORKER`） | `pytest_plugin.py` |
| 14 条回归（10 纯函数 + 4 接线判据；**全部零外部依赖**） | `tests/test_endpoint_allocation.py` |
| 模块登记进权威清单 | `02-target-architecture.md` §四 |

**为什么分配器放在 `engine/` 且是纯函数**：`engine/` 不得 import pytest（架构约束 1），
所以「哪个 worker 连哪个端口」不能写在插件里被引擎调用。分工是
**pytest 层算好 → 经 `EngineOptions.endpoint` 传入**，引擎对 pytest 保持无知。
用 `test_endpoint_module_does_not_import_pytest`（子进程检查 `sys.modules`）守护这条。

**规格不是自创的**：映射逐字对齐 `07` §5.5 给出的三行
（`gw0→9222` / `gw1→9223` / `gw2→9224`），测试名即 `test_endpoint_matches_documented_mapping`。

**三次破坏性验证**（改坏 → 恰好变红 → 还原 → 全绿）：

1. 拆掉 `engine_options` 里的接线 → `test_plugin_allocates_endpoint_for_docker_profile` 红
   （**这条最要紧**：纯函数正确但没人调用，等于没修）；
2. 偏移改成 `+index+1`（off-by-one）→ 6 条红；
3. 解析失败改成静默 `return 0`（= 四路全连第一个端口）→ `test_worker_index_rejects_unparsable_ids` 红。

**端到端验证（2026-09-19，真实容器）**：**不是「HTTP 端点隔离」的近似验证，而是完整链路**——
容器里跑真实 Chromium（Playwright 官方镜像，`Chrome/151.0.7922.34`），
宿主机用**我们自己的 `Engine(strategy="cdp")`** 连上去：

| 验证项 | 结果 |
|---|---|
| `Engine` 连接 / `owns_browser is False` / `Scope` 导航读元素 / `shutdown` | ✅ |
| **四路各连各的容器化浏览器** | ✅ 各读到 `WORKER-0/1/2/3`，互不串 |
| 某 worker 端点未起时的报错可诊断 | ✅ 点明「per-worker 偏移 + 基准端口」 |

**可诊断性是这次测试发现的真缺口，已修**：`docker` 档位在 `-n 4` 下把
`--po-endpoint=http://127.0.0.1:9222` 偏移成 `…:9223`，而某个 worker 的容器没起时，
原始报错只有 `ECONNREFUSED 127.0.0.1:9223` —— 使用者会困惑「我明明配的是 9222」。
现在 `EngineOptions.endpoint_base` 记下基准（**纯诊断元数据**，已登记进
`test_engine_assembly.py` 的 `NON_ENGINE_FIELDS`，绝不传给引擎），
失败信息写明「基准 X + worker 序号」。0 号恒等与 `shared` 档位不记基准（不制造噪音）。

**为什么容器验证没进回归网**：它验证的是**容器环境的能力**，不是本包的契约——
把 `endpoint_for_worker` 改坏时，那 19 条纯逻辑判据会立刻变红，容器用例红不红都一样；
且它依赖一个 2.4 GB 镜像与容器引擎，必须默认跳过，作为回归网**价值为零**。
按本仓库分工（`probes/README.md`），这类「环境事实」归 `probes/`，复现脚本：
`_setup_docker_browser.py` / `_verify_docker_browser.py` / `_verify_docker_multiworker.py`。
完整结论与三个实测坑见 `doc/architecture/07-launch-profiles.md` §七.3。

> ⚠️ **上一轮的教训（记下来以免重犯）**：第一次做这个验证时，我把一个**自己造成的 bug**
> （`finally` 里删掉挂载源目录 → 下次运行挂载失效 → 容器启动即退出）
> 误判成「环境偶发」，并用「相同代码路径重跑成功」支持那个判断。
> 重跑之所以「成功」，是因为上一批容器还占着端口、返回了**残留响应**。
> **「重跑一次就好了」不是根因，只是把两个错误叠加在了一起**；
> 真正的判据是看容器状态与日志（`wslc list` / `wslc logs`），那里直接写着 `Cannot find module`。

**顺带被自己的守护抓到三处**（这正是那四条文档守护 + 架构守护的价值）：

* 新增 `endpoint.py` 后 `test_docs_contract.py` 立刻报「模块未登记进 02 篇」→ 补登记；
* `_WORKER_ID = re.compile(...)` 被 `test_no_module_level_mutable_state` 判为
  **模块级可变对象**（`re.Pattern` 在它的保守判据里算可变）→ **改代码而不是放宽守护**：
  正则改为现编译（每 worker 装配期只调一次，代价可忽略）。
  给守护开白名单会让「无模块级可变全局」这条硬约束出现第一个例外，不值得；
* 新增 `endpoint_base` 字段后 `test_engine_assembly.py` 立刻报
  「该字段既不在 `LAUNCH_MAP` 也不在 `NON_ENGINE_FIELDS`」→ **登记进 `NON_ENGINE_FIELDS`**
  （它是诊断元数据，绝不能传给引擎），而不是放宽那条断言。

---

### 6.5 **T1 已落地：`evidence → ui` 那条边消掉了（2026-09-14）**

| 改了什么 | 位置 |
|---|---|
| 新增 `match_count(page, spec)` / `match_texts(page, spec)`——**纯数据原语**，且**原生对象由 adapter 拆封** | `adapter/locator.py` |
| `_resolution()` 不再自建 `ElementList`；改调上面两个原语（仍各自独立包 `_safe`） | `evidence/collector.py` |
| 允许表从 `{scope, engine, ui}` **收紧为 `{adapter}`** | `tests/test_architecture.py` 的 `LAYER_DEPENDENCIES` |
| 依赖表与「收紧记录」 | `02-target-architecture.md` §2 |

**收紧的理由**：那三项里 `scope` / `engine` **从未被 import**（采集器读 `scope.alive_pages` /
`scope.network_log` 全是鸭子类型），是「以为要用」的历史遗留；`ui` 就是这次消掉的那条边。
于是 `evidence` 现在是一个只依赖 `adapter` 的叶子。

**诚实说明：这次改动没有减少引擎往返**——要回答「匹配到几个」就必须问引擎，
两个原语各发一次。改的是**代码归属**：「谁拆原生对象」「谁发起往返」都收在 adapter。

**破坏性验证**：把 `evidence → ui` 加回去 → 架构测试立刻变红；
只放宽允许表而不改代码 → 仍然全绿（表就是契约）；把 adapter 调用去掉 → 证据测试变红。

### 6.4 **G1 已落地：`attached` 的「借用 context」（2026-09-14）**

`attached` 档位此前遇到 `IsolationPolicy.context == "existing"` 会明确报错。现在可用。

| 改了什么 | 位置 |
|---|---|
| `Context(..., borrowed=True)` + `Context.borrowed` 属性；借用的「什么都不登记」 | `engine/context.py` |
| `Engine._attach_existing_context()`：读 Policy 判据、拒绝歧义、不登记 | `engine/engine.py` |
| `_unsupported_context_scope()` 只剩 `forbidden` 一条路径 | 同上 |
| 不变式断言按 §5.3 自己的要求，从「零处」**收紧**为「只允许那一个函数」，并要求它确实出现 | `tests/test_architecture.py` |
| 7 条新测试（借用命中 / 不被关 / 页面不被关 / 页面不登记 / 0 个报错 / 多个报错 / `forbidden` 仍报错） | `tests/test_engine_profile_integration.py` |
| 落地形态记录（5 条） | `07-launch-profiles.md` §七.1 |

**两次破坏性验证**（改坏 → 恰好变红 → 还原 → 全绿）：

1. 借用的关闭守卫 / 登记守卫 / `_borrowed` 标志本身 —— 三处破坏分别让 2 / 1 / 4 条测试变红；
2. 架构不变式的四种绕过（别处属性访问 / `getattr` 字符串 / 下标访问 / 允许名单空转）—— 全部被抓到，
   且在允许名单内正常放行。

> **过程中抓到的一个假绿**：只断言「借来的页面没被关」时，破坏 `adopt()` 的登记守卫**不会**让测试变红——
> 因为 `close()` 的另一处守卫恰好跳过了 `close_own`，两个守卫互相掩盖。补上**结构断言**
> （「借来的 context 里一个资源都不进栈」）才真正守住。这条记在这里，是因为它很可能再犯。

### 6.1 文档回写：27 条建议**已全部执行**（2026-09-14）

三份 findings 里各有一节「建议回写到设计文档」，此前**全部标注未执行**。现已逐条回写：

| 来源 | 条数 | 落点 |
|---|---|---|
| `PHASE2_FINDINGS.md` §五 | 9 | `04-engine-layer.md`（策略能力矩阵 / owner 层名 vs 实例 id / 第二节第三处调整 / 决策 4 超时界定 / 决策 6 两条规则）、`doc/tasks/phase-2-engine.md`（2.5、2.7） |
| `PHASE3_FINDINGS.md` §七 | 9 | `03-core-concepts.md`（`settle` / `alive_pages` / `activate` 三行）、`04` 决策 6、`doc/tasks/phase-3-adapter-scope.md`（3.3 归属、3.10 两条）、`doc/tasks/README.md` 第三节 |
| `PHASE4_FINDINGS.md` §九 | 9 | `03-core-concepts.md`（`where(visible=)` 链末端 / `where(has=)` / `to_have_url` 参数名 / 参数化定位器 / `ElementList` 表）、`05-lifecycle-and-scope.md` 第三节、`doc/tasks/phase-4-ui-verify.md`（4.7、证据层测试清单） |

其中 **5 条在回写时发现文档已经是对的**（`Scope.login` 签名、`where(visible=)` 的 CSS 约束、`ElementList` 批量/逐个、参数化定位器的 `.first`、`to_have_url` 的正则说明），核对后未重复改动。

### 6.2 模块清单漂移**已修**

`02-target-architecture.md` 的清单**漏登记了 6 个模块、共 2182 行**——全部来自 `07` 篇那批启动/反检测工作：

`engine/backend.py`(613) · `engine/profile.py`(340) · `engine/policy.py`(186) · `engine/screen.py`(331) · `engine/probe.py`(130) · `evidence/policies.py`(582)

同时 `04` 篇补了**「设计预估 vs 落地实测」对照**（预估 ~1810 行 → 实际 **6195 行**），并修正了「这一层约 1900 行」那句（保留原文 + 标注修正，因为当时那个论点仍然成立）。

### 6.3 其他已修

- `doc/architecture/README.md` 两个失效锚点。其中一个是**我自己在改文档时弄坏的**：GitHub 的 slug 规则**不合并**连续空格产生的 `--`，我按「合并」规则改错了，已回退。
- `base/ui_ops/CLOAKBROWSER_API_REVIEW.md` 指向 `doc/architecture/` 的链接**缺两级 `../`**（把链接校验范围扩到 `base/ui_ops/*.md` 后才暴露）。
- `doc/tasks/README.md` 的阶段状态表此前**七行全写「待开始」**，而 Phase 0–5 早已完成。
- `PHASE3_FINDINGS.md` §五 里「`check.soft` 仍是占位」「`capture` 未交付」两行已过时。

---

## 七、建议的下一步（按性价比排序）

| 序 | 做什么 | 为什么排这个位置 |
|---|---|---|
| 1 | **V1–V4** | 全都需要环境，可长期挂起。**V1（`docker` 档位四组成本实测）现在可做了**——本机 `wslc` 已验证能起多容器（见 §六.6），只差按 `07` §5.6 的四组配置真的量一遍 |
| 2 | **S4**（仓库根 `conftest.py` 接入） | 不属于 `base/ui_ops/`，是接入步骤 |

> **G1、G2、T1、S1–S3 均已完成**，形态记录见 §六.6 / §六.4 / §六.5 / §五。
> **真缺口 0（G2 已清零），真技术债 0，小确定项已清零。**
> **文档治理已机械化**（§七末尾那条，四条守护 + 破坏性验证，2026-09-17 落地）。

### 机械化守护：**已落地**（2026-09-17）

本节初版提议「加一条 `test_architecture_docs_list_every_module`」。落地时扩成了**四条**——
因为核对下来，漂移过的**不止模块清单**，而是「文档里的状态与口径」这一整类，
单加一条只会把下一次漂移推到没被守护的那几处。四条都在
`base/ui_ops/tests/test_docs_contract.py`：

| 检查 | 权威源 | 守护什么 | 已抓到的真实事故 |
|---|---|---|---|
| 模块清单覆盖 | `ui_ops/` 下的实际 `.py` | 新增模块必须登记进 `02` 篇 | 漏登记 6 个模块 / 2182 行；09-17 又漏了 4 个顶层模块 |
| 文档引用可解析 | `doc/architecture/` 下的实际文件 | 不许引用不存在的「NN 篇」 | `REMAINING_WORK.md` 引用过并不存在的第 8 篇 |
| 阶段状态一致 | `doc/tasks/*.md` 的实际状态列 | 已完成阶段不许留「待开始」 | `phase-0`/`phase-1` 共 19 行全错 |
| 版本钉定一致 | `pyproject.toml` 的 `playwright==X.Y.Z` | 文档声明的当前钉定必须一致 | 升级到 1.62.0 后 `07` 篇三处仍是 1.48.0 |

**四条都做过破坏性验证**（制造违规 → 恰好变红 → 还原 → 全绿）：

* 新增一个未登记的模块文件 → 红；
* 在文档里引用一个不存在的篇目 → 红；
* 把已完成阶段的一行改回「待开始」 → 红；
* 在文档里写一个与 `pyproject.toml` 不符的钉定版本 → 红。

> **一条教训**：第一次做破坏性验证时，第 2 条**假绿**了——原因是 PowerShell 的反引号是转义符，
>   我用它往文档里追加一段带反引号的引用时，反引号被 shell 吃掉，实际写入的是另一种形态。
>   **破坏性验证本身也会骗人**：验证脚本与被验证的东西之间多一层 shell，就要多确认一次
>   「我到底写进去了什么」（这次的确认方式是把追加后的最后几行原样打印出来看）。
>   与 Phase 2 那条「替身比现实更强会生产假绿」是同一类教训。

---

## 八、升级到 Playwright 1.62 后**新解锁**的能力（尚未落地）

> 来源：2026-09-14 的 1.48 → 1.62 升级（`07` §14.7）。**升级本身零行为回归**
> （602 passed / 2 skipped 与升级前逐字相同），这一节记的是**升级之后才拿得到**的东西，
> 免得这份清单随对话蒸发。**不是缺陷**——它们是「可以做，但还没想清楚要不要做」。
>
> **N1 已落地**（2026-09-14，本次会话）：见本节末尾的「已落地」表。

| 序 | 能力 | 版本 | 为什么值得考虑 |
|---|---|---|---|
| ~~**N1**~~ | ~~`page.console_messages()` / `page.page_errors()`~~ | ~~1.56+~~ | ✅ **已落地**，见下 |

| **N2** | `locator.aria_snapshot()` + `to_match_aria_snapshot` | 1.49+ | **快照测试范式**（与断言测试分工不同，见官方 aria-snapshots 指南）。`ui_ops` 定位族**已有 `L.role()`**，无障碍树本来就在范围内。⚠️ 本文初版此处指向的那一篇**并不存在**（`doc/architecture/` 只到 `07`），已改为直接指官方指南——将来若真的补上下一篇，再把引用换回来 |
| **N3** | `context.set_storage_state()` | 1.59+ | 运行期换存储态、不新建 context —— 补上「只能在装配期给 `storage_state`」的缺口 |
| ~~**N4**~~ | ~~`locator.drop()`~~ | ~~1.60+~~ | ✅ **已落地**（2026-09-19）：`Element.drop()` + 13 条回归，见本节末尾 |
| **N5** | `locator.wait_for_function()` | 1.62 | 引擎侧谓词等待（与 `settle` 同族） |
| **N6** | `get_by_role(description=)`、`to_have_accessible_error_message`、`to_contain_class` | 1.50+ / 1.52+ / 1.60+ | 无障碍与类名断言 |
| **N7** | `page.requests()` | 1.56+ | `record_network` 的原生版本 |
| **N8** | `page.local_storage` / `session_storage`（**WebStorage**） | 1.61 | ⚠️ **与 `ui_ops` 的 storage 族撞车**——上游追平了我们。这是「**应当换实现**」的债（现在走 `evaluate` 兜），不是缺口 |
| **N9** | `context.credentials`（WebAuthn） | 1.61 | 通行密钥登录 |
| ~~**N10**~~ | ~~`browser.bind()`~~ | ~~1.59+~~ | ✅ **已落地**（2026-09-19）：`Engine.bind_for_takeover()` + 6 条回归，见本节末尾 |
| **N11** | `screencast` | 1.59+ | 视频 + 动作注解，可替代 `record_video_dir` |

### 与版本无关、仍然存在的表达力缺口（升级解决不了）

| 序 | 缺口 | 说明 |
|---|---|---|
| ~~**E1**~~ | ~~`L.alt_text()` / `L.title()`~~ | ✅ **已落地**（2026-09-19），见下 |
| ~~**E2**~~ | ~~`check` 的**否定形**~~ | ✅ **已落地**（2026-09-19），见下 |
| **E3** | `and_`（定位交集） | 有 `or_` 没 `and_`（1.48 就有 `and_`）。**倾向不加**，但建议在文档里写明「为什么只做 `or_`」，否则下一个人会再问一遍 |
| ~~**E4**~~ | ~~全局键盘~~ | ✅ **已落地**（2026-09-19）：`Scope.press` / `press_keys` / `hold` / `release`，见下 |
| **E5** | `Element.where(visible=)` 的末端限制 | **已不是引擎限制**：`Locator.filter()` 自 1.51 起有 `visible`。改不改是取舍（伪类一次查询但只吃 CSS 末端；`filter` 任何末端都能用）—— 见 `ui/element.py` 的 note |

### 已落地（2026-09-19）：E1 与 E2

**E1 —— 定位族 8 缺 2 补齐**（`L.alt_text()` / `L.title()`，`Frame` 区域内的镜像方法一并补）：

| 改了什么 | 位置 |
|---|---|
| `L.alt_text(value)` / `L.title(value)` 两个构造器 | `ui/locator.py` 的 `_TargetBuilder` |
| `Frame.alt_text()` / `Frame.title()`（区域内定位的镜像入口） | 同上，`Frame` 类 |
| 装配：`get_by_alt_text` / `get_by_title`（**语义 API，不拼 CSS**） | `adapter/locator.py` 的 `build()` |

**E2 —— 断言族补齐否定形**：`Check` 从 **20 → 54** 个方法；
`expectations.SUPPORTED` 同步扩到 54，并新增 `NOT_YET_SUPPORTED`（只读映射）
登记 2 个**故意不收**的方法（ARIA 快照，理由：未决定快照存储与更新策略）。

实测依据：Playwright 1.62 有 **52 个 Locator 级 + 6 个 Page 级 = 56 个**断言，
此前只有 20 个、其中否定形仅 2 个 —— 「断言某东西不存在 / 不包含」只能绕道或写裸 `assert`。
**54 + 2 = 56，完全覆盖**，且每个名字都逐个 `hasattr` 核实过真实存在（不自造词汇）。

**守卫同步加强（这是 E2 的另一半）**：原守卫只断言「`Check` 是 `expect` 的**子集**」，
因此**缺口它检测不到**——少 36 个也一直全绿。现在补第二条：
**Playwright 有而我们没有的，必须在 `NOT_YET_SUPPORTED` 里显式登记理由**。
于是 Playwright 升级带来新方法时，守卫会变红并要求二选一：实现它，或写下不收的理由。

**测试**：新增 `tests/test_semantic_and_negative.py`（13 条）+ 夹具 `fixtures/semantic.html`；
`test_check.py` 的词汇守卫加强。**三轮破坏性验证**：

1. 删掉 `not_to_contain_text` → 4 条红（词汇守卫 + 行为 + 失败消息 + 引擎对照）；
2. 从 `NOT_YET_SUPPORTED` 拿掉一项（模拟漏登记缺口）→ 词汇守卫红；
3. 把 `alt_text` 的装配从 `get_by_alt_text` 改成拼 CSS → **第一轮没抓住**（行为等价），
   补了一条**结构性断言**（AST 检查 `build()` 里调用的确实是语义方法）后变红。

> **第 3 条值得记**：行为测试抓不住「用语义 API 还是拼 CSS」——
> 两者定位结果相同。但**用语义 API 正是补 E1 的全部理由**
> （与 `L.role()` 同一条：最稳定、官方文档可直接迁移）。
> **当「为什么这么做」本身是需求时，只能靠结构性断言守护，行为断言无能为力。**

### 已落地（本轮）

| 项 | 落地位置 |
|---|---|
| **N1 页面无 JS 报错** | `engine/page.py` 的 `ConsoleMessage` / `PageError` + `PageHandle.console_messages()` / `.page_errors()`；`Scope` 上两个读取式访问器（面 57 → 59）；`verify.check_no_page_errors(target, *, desc, allow=(), soft=False)` + **6 条回归测试**。设计要点：**读取式**（无需订阅、无需管生命周期，且拿得到动作之前发生的事）；两个信号**故意分开**（`console.error` 是主动打印，噪声大得多）；**断言不挂在 `Check` 上**（那些方法全是元素级的） |
| **P11-④ 版本事实进证据包** | `Engine.version_facts()` + `evidence/bundle.py` 的 `EngineInfo` + 3 条回归测试 |
| **Clock（时间控制）** | `engine/capabilities.py` 的 `Clock` + `Context.clock`（**反检测档位下硬拒绝**）+ `Scope.clock` + 7 条回归测试；实测依据 `probes/_probe_clock_stealth.py` |
| **N4 拖拽上传**（2026-09-19） | `Element.drop()` + `adapter/actions.py` 的 `drop` 原语 + **13 条回归测试**（`tests/test_drop_upload.py` + `fixtures/dropzone.html`）。见下 |
| **E4 全局键盘**（2026-09-19） | `scope/keyboard.py` 的 `KeyboardMixin`（`press` / `press_keys` / `hold` / `release`）+ `PageHandle.keyboard_press/down/up` 三个引擎原语 + **10 条回归测试**（`tests/test_global_keyboard.py` + `fixtures/keyboard.html`）。`Scope` 公共面 59 → **63** |
| **N10 人工接管**（2026-09-19） | `Engine.bind_for_takeover()` + **9 条回归测试**（`tests/test_takeover.py`）。⚠️ 收尾时发现两个真实缺陷并修复，见本节末尾「N10 的两个缺陷」 |
| **版本对照表第三轴 + 自主升级**（2026-09-19） | `TestedPair.cloakbrowser` + `installed_cloakbrowser_version()` + 机械守护（`tests/test_version_pairing.py`，8 条）+ 秒级契约探针 `probes/_probe_upgrade_contract.py`（7 项，按退出码判定）。**并已用它完成第一次真实升级**：`cloakbrowser 0.4.3 → 0.5.10`，结论零漂移。见 `07` §14.7.1 / §14.7.2 / §14.7.3 |
| **验证码接缝**（2026-09-19） | 中立叶子 `ui_ops/ocr.py`（`Captcha` / `captcha_available()`，**延迟导入**）+ `scope/captcha.py` 的 `CaptchaMixin`（`read_captcha` / `solve_captcha`）+ **19 条回归测试**（`tests/test_captcha_ocr.py` + `fixtures/captcha.html`）。`Scope` 公共面 63 → **65**。见下 |

#### 验证码接缝的落地形态（2026-09-19）

**起因**：项目里**早就有** `shared_utils/shared_utils/ocr/captcha_ocr.py`（255 行的 `CaptchaOCR`），
但实测它**全仓零调用点**——只有自己的 docstring 在引用自己。
而按分层规则 `ui_ops` **不得依赖 `shared_utils`**（base 层各包互不依赖），
于是「读验证码」这件事在新框架里**没有出口**：使用方只能自己 `import ddddocr`、
自己处理 Pillow 10+ 的 `Image.ANTIALIAS` 兼容补丁。这是一个**真实的接缝缺口**。

**分成两块，理由是职责根本不同**：

| 位置 | 内容 | 为什么在这里 |
|---|---|---|
| `ui_ops/ocr.py`（顶层中立叶子） | `Captcha` / `captcha_available()`——纯图像识别 | 与 `units.py` / `polling.py` 同一处置：**不 import 任何 ui_ops 内部模块**，因此谁都能依赖它而不成环，也不需进 `LAYER_DEPENDENCIES` 表。识别与页面无关，不该进 scope |
| `ui_ops/scope/captcha.py`（mixin） | `read_captcha` / `solve_captcha`——取图 → 识别 → 填入 | 它是**页面级**动作（要截图、要知道当前页），属于 scope。**识别算法不在这一层** |

**明确的能力边界**（写进了 `ocr.py` 的模块 docstring，避免被误当万能）：

* ✅ 字符型（英文数字/中文）、滑块缺口（`slide_match` / `slide_comparison`）；
* ❌ **不做风控对抗**——极验 / 阿里 / 腾讯 / Turnstile / reCAPTCHA 那类是
  JS 逆向 + 轨迹模拟 + 指纹伪装，不是图像识别问题。这类方案生命周期以月计，
  框架引入它会把「与业务无关的一层」绑死在一条**必然腐坏**的依赖上，
  与既有纪律（引擎依赖收口、无模块级可变全局）冲突。要接请放在业务层。

**两处刻意的设计决定**：

1. **识别不出要抛错，不返回空串**：调用方几乎总是要把结果填进输入框，
   返回空串会让失败发生在**很远的地方**（「登录失败」），排查方向被完全带偏。
   宁可当场报错并说清「试了几次、是识别问题」；
2. **重试在框架内，但「判断验证码对不对」留给用例层**：框架不知道业务上的
   失败标志是什么（「验证码错误」提示是哪一条）。内建一个「猜」的判据
   （如「URL 变了就算成功」）会在不同站点给出错误答案——那正是本框架一直在消除的
   那类静默失效。docstring 里给了用 `scope.retry` 组合的正确写法。

**依赖声明的如实说明**：`ddddocr==1.0.6` 目前在 `pyproject.toml` 的
**[project] dependencies**（主依赖）里，因此从**安装**角度看它并非可选
（本机 `captcha_available()` 恒为 `True`）。那为什么仍按「可选」写（延迟导入 + 探测 +
说清安装命令）？两个理由：① 延迟导入本身有独立价值——`ddddocr` 顶层导入会连带加载
**onnxruntime**（实测数百毫秒 + 常驻内存），而绝大多数用例用不到验证码；
② 它让「把 ddddocr 移出主依赖」成为一次**纯配置改动**，代码侧一行都不用改。
**不要把 `captcha_available() == True` 当成「依赖声明正确」的证据**——两件事不同。

**破坏性验证（5 项，全部 RED）**：

| 破坏 | 抓住它的用例 |
|---|---|
| 识别出空串时静默返回（不再重试） | 2 条（重试 + 用尽报错） |
| charset 冲突静默忽略 | 1 条 |
| 无依赖时抛原始 `ImportError`（非 `ConfigError`） | 2 条 |
| `solve_captcha` 不填入输入框 | 1 条 |
| 识别失败后返回空串而非报错 | 1 条 |

> ⚠️ **前两项破坏第一轮时没被抓住**（`15 passed` 全绿）——因为真 ddddocr 在本机
> **总能识别出内容**，那两条**失败路径在真实环境里永远不会被走到**。
> 补了 4 条**替身驱动**的用例（脚本化识别结果 / 把依赖探测打成不可用）之后才抓住。
> 这是本项目那条既有纪律的又一实例：**替身不是用来替代真实测试的，
> 而是用来走到真实环境走不到的路径**。第一轮的「绿」是**假绿**。

#### E4 的落地形态（2026-09-19）

**与 `Element.press` 的分工**（不是替代关系）：

| 场景 | 用哪个 | 为什么 |
|---|---|---|
| 给某个输入框回车 | `el.press("Enter")` | 需要先把焦点给那个元素 |
| 页面级快捷键 | `scope.press("Control+s")` | 焦点在哪都行（键发给页面） |
| 走一遍 Tab 顺序 | `scope.press_keys(["Tab", "Tab"])` | 焦点自己移动，没有固定目标 |
| 按住 Shift 做范围选择 | `scope.hold("Shift")` … `scope.release("Shift")` | 成对语义，引擎**没有自动松开** |

此前这些只能 `scope.page.raw.keyboard.press(...)`——`raw` 是文档写明「仅供适配层」的
毛细管，碰它就破坏了分层（与 `storage` 族当初的处境同型）。

**为什么是四个而不是一个**：`press` 与 `press_keys` 的差别是「焦点是否随按键移动」
（Tab 顺序必须连发）；`hold`/`release` 是「按住不放」的成对语义——
合成一个方法会让「忘记松开」变成静默失效（后续所有点击都带着那个修饰键，**且不报错**）。

#### N10 的落地形态（2026-09-19）

`Engine.bind_for_takeover(title, *, host=None, port=None, workspace_dir=None) -> str`：
把**正在运行**的浏览器暴露出去，供 `playwright-cli` / MCP / Inspector 接管，
用于**排查卡住的用例**（元素在不在、有没有遮罩、控制台报了什么）。

三条实测得到的边界（都写进了 docstring）：

1. **引擎只允许 bind 一次**：第二次调用得到
   `Browser.bind: Server is already started.`（Playwright 的行为，不是框架判定）。
   因此本方法**记住首次端点并复用**——重复调用不报错、不开第二个服务。
   换端点需要重启浏览器，那是会话级决定，不该藏在调试方法里；
2. **它是 Playwright 的「浏览器服务」协议，不是 CDP 端点**：实测
   `connect_over_cdp(endpoint)` 会握手成功但失败于
   `Protocol error (Browser.getVersion): undefined`。消费者是 Playwright 客户端，
   不是任意 CDP 客户端。因此回归网**只验证到「端点确实在监听且 WS 握手成功」**，
   不假装验证「客户端能正常接管」——那需要外部工具；
3. **不给 host/port 时建命名管道**（仅本机）；给了则建 WebSocket 服务
   （`port=0` 让系统挑空闲端口）。

**与测试通道的边界**：它是**调试通道**。不改变所有权语义——
浏览器仍由本引擎持有与释放（`owns_browser` 不变），外部工具只是接上去看。

**测试里的一个坑**（项目已记录过）：验证「外部客户端能连」时**必须放子进程**——
同进程再起 `sync_playwright()` 会撞上
`It looks like you are using Playwright Sync API inside the asyncio loop`
（见 `doc/tasks/README.md` 第六节）。

#### N4 的落地形态（2026-09-19）

**两种上传形态的分工**（这是 N4 存在的理由）：

| 形态 | 机制 | 适用 |
|---|---|---|
| `Element.upload()` | 给 `<input type=file>` **设值**（`set_input_files`） | 传统文件选择框 |
| `Element.drop()` | 派发原生 `dragenter`/`dragover`/`drop` + 合成 `DataTransfer` | 拖放区（`<div>`）、现代上传组件、粘贴图片 |

`set_input_files` **不触发**拖放事件，所以对监听 `drop` 的前端组件完全无效。
回归网里有一条**对照实验**专门证明这一点（`test_upload_does_not_trigger_drop_events`）。

**两种调用形态**（互斥，同时给就报 `ConfigError`）：

```python
view.dropzone.drop({"files": ["D:/a.png"]})        # 引擎形状，可带 data
view.dropzone.drop(files=["D:/a.png"])             # 更短的关键字形态
view.dropzone.drop(data={"text/plain": "粘贴的文字"})  # upload 完全没有的能力
```

**引擎语义的一条硬约束**（照抄官方，因为它以异常形式出现）：
目标元素的 `dragover` 监听器**没有**调用 `preventDefault()` 时，
引擎认为该目标**拒绝了投放** —— 派发 `dragleave` 并**抛异常**。
框架**不吞、不重试**：吞掉会变成「用例以为拖上去了、其实什么都没发生」。

**三轮破坏性验证**：

1. drop 不把 payload 传给引擎（吞内容）→ 7 条红；
2. 去掉互斥校验（静默取 payload）→ 1 条红；
3. **吞掉「目标拒绝投放」的异常**（最危险的假绿）→ 2 条红。

#### N10 的两个缺陷（2026-09-19 收尾时发现并修复）

两个都是**做这次 cloakbrowser 升级收尾、跑全量回归时暴露的**。
它们的共同点值得记：**都不是「代码写错」，而是「语义没想全」**。

**缺陷 1：参数不同时静默返回旧端点（真缺陷）**

引擎限制是 `browser.bind()` **一个浏览器只能调一次**，因此实现做了「首次记住端点、之后复用」。
但复用时**没有比对参数**，于是：

```
先 bind_for_takeover("x")                    # 无 host/port → 命名管道 \\.\pipe\...
后 bind_for_takeover("y", host=..., port=0)  # 想要 WebSocket
→ 返回的还是那个**管道端点**，而且看起来成功了
```

调用方以为自己拿到了 WebSocket，实际拿到管道——**正是本框架要消除的失效模式**。
修法：记录首次参数 `_takeover_params`，重复调用时**比对**，不一致就报错并列出两边参数。

**缺陷 2：测试设计与会话级 fixture 冲突（测试缺陷，但暴露了语义边界）**

`tests/test_takeover.py` 最初用会话级 `engine` fixture。因为「只能 bind 一次」，
**七条用例里只有一条能真正 bind**，其余都在验证「别人的缓存」——
于是「命名管道那条先跑」会让 `assert endpoint.startswith("ws://")` 假红。
在 `pytest-randomly` 下**失败率约 1/3**。

第一次修法（每条用例各起一个引擎）**更糟**：同一进程只能起一个 sync Playwright 驱动
（项目记录过的进程级陷阱），第 2 条起全部 **skip** —— 而**全量依然显示绿色**，
8 条用例实际上没在测。这个失败模式比顺序相关更危险。

最终修法：**每条用例一个子进程 + 一个引擎**（与 `_plugin_support.Session` 同一思路）。
代价每条约 1 秒；换来顺序无关 + 每条真的在测。

> **两条教训**：
>
> 1. **「只能做一次」的外部约束，必须在 API 层显式化**——
>    否则调用方会拿到「看起来成功但语义不对」的返回值；
> 2. **测试里的 skip 必须被当成失败对待**。那次「660 passed / 10 skipped」
>    表面全绿，实际有 8 条从未执行——**绿色的 skip 比红色的 failure 更危险**，
>    因为它不会引起任何人注意。（本项目 `doc/tasks/README.md` 第六节
>    早写过「任何试错式启动必须放子进程」，这次是它的第二个实例。）

