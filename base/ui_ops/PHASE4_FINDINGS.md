# Phase 4 结论：ui / verify / evidence 的收尾、源码审查与回归测试

**范围**：`base/ui_ops` 的 Phase 4（`ui` 双视图模型与 View 契约 + `verify` 断言 + `evidence` 证据与报告）
**验收基线**：`base/ui_ops/tests` **248 passed, 3 skipped**；旧包 `base/playwright_ops/tests` **28 passed**（未碰）
**本阶段新增**：63 条测试（`test_view.py` 10 + `test_target_model.py` 29 + `test_check.py` 12 + `test_evidence.py` 12）与 3 个夹具
**既有回归网**：Phase 0~3 的 185 条**一条未改**（唯一例外见第一节第 8 条：`tests/_doubles.py` 的替身保真度修正，不是降低强度）

> 本阶段的执行背景：Phase 4 的**源码**由上一次执行写完（`evidence/*`、`verify/check.py` 的软断言、
> `element.py` / `locator.py` / `adapter/locator.py` / `adapter/expectations.py` / `scope/*` / `engine/context.py`），
> 但**没有留下任何测试**，作者随后中断。因此本轮的核心工作是「**用测试去证伪那批源码**」，
> 而不是「照着源码补测试」。

---

## 零、最重的两条结论

### ★ 1. `where(visible=...)` 在下钻链上作用错了对象——参数生效了，但落在错的那一环

`Element.where` / `ElementList.where` 原来的实现是：

```python
spec = spec.with_(selector=_with_visible(spec.selector, visible))   # ← 打在**基选择器**上
```

对于 `L.css("#panel")` 这种「一步到位」的定位器，这是对的。但解析链是可以复合的
（R3：`find` / `frame` 都往同一条链上追加步骤），于是：

| 写法 | 修复前的实际选择器 | 语义 |
|---|---|---|
| `panel.where(visible=True)` | `#panel:visible` | ✅ 正确 |
| `panel.find_all(".row").where(visible=True)` | `#panel:visible >> .row` | ❌ **「面板可见就全都要」** |

夹具 `phase4.html` 的判别点是 `#vis_panel`（可见）里有两条 `.vrow`、其中一条 `display:none`：

```
修复前：view.vis_panel.find_all(".vrow").where(visible=True).count == 2   （期望 1）
修复后：                                                              == 1   ✅
```

这条缺陷**不会报错、不会超时**，只会让「只要可见的」悄悄变成「全都要」——
正是新框架最想消除的那类失效模式。

**修复**：`visible` 现在追加到**解析链末端的选择器**上（末端的步骤是 `FindStep` 时替换它的选择器，
链为空时就是基选择器，与 Phase 3 的行为一致）；末端不是 `find`（已经索引 / 过滤 / 进 frame 过）时
**直接抛 `ConfigError`**——「先索引再判可见」与「先判可见再索引」是不同的语义，
与其猜一个，不如要求把 `visible=` 写在 `find()` 紧跟着的位置。
守护：`test_where_visible_applies_to_the_drilled_selector`、`test_where_visible_requires_css_base`。

顺带把两份 `where`（`Element` 与 `ElementList`）的重复实现收成一处 `_narrow()`：
Phase 4 的这次缺陷正是「两份实现各自处理 visible」造成的，收成一处才能保证形状相同、
语义也相同。（重构过程中我自己一度把 `ElementList.where(index=)` 的返回类型改错，
**当场被 `test_where_narrows_by_text` 抓住**——这条测试保住了 Phase 3 的既有契约。）

### ★ 2. `check` 从来没有把「失败发生的那一页」交给取证

`element.py` 的 `_expect_target()`（`verify.check` 与 `ui` 之间的鸭子协议）只给了
`selector` / `url` / `frame_chain`，**没有 `page`，也没有 `target`**。后果有两层：

1. `collector` 每次取证都走「未指定失败页 → 退回当前活动页」这条分支，
   于是**每一份证据包里都带一条 `调用方未指定失败页` 的 warning**——
   噪声还不是最坏的：多标签场景下「当前活动页」与「失败页」本来就可能不是同一个，
   这正是证据最容易取错的地方（`05-lifecycle-and-scope.md` 第三节把「证据取自失败页」
   列为硬要求）；
2. `target` 缺失导致 `resolution`（「当时匹配到几个」）**永远是 `None`**——
   而这一项恰恰是排查定位器最有用的一条信息。任务 4.10 要求采集
   「截图 + DOM + **定位器解析结果** + 活动页信息 + 最近网络尾部 + 步骤栈」，
   六项里有一项从来没被采到过。

**修复**：`Element._expect_target()` 现在带上 `page`（解析时那一页）与 `target`（元素自己）；
`PageHandle._expect_target()` 带上 `page`（句柄自己）。
守护：`test_check_failure_carries_evidence`（断言 `resolution.matches == 1` 且没有那条 warning）、
`test_evidence_uses_failing_page`（用一个「元数据里的 page 故意不是当前活动页」的桩目标，
证明证据真的跟着失败页走）。

---

## 一、真实缺陷（已修，均有回归测试）

| # | 位置 | 问题 | 修复与守护 |
|---|---|---|---|
| 1 | `ui/element.py` | **`where(visible=)` 在下钻链上作用错对象**（见第零节） | 追加到链末端选择器；`test_where_visible_applies_to_the_drilled_selector` |
| 2 | `ui/element.py` / `engine/page.py` | **取证拿不到失败页与定位目标**（见第零节） | `_expect_target` 带 `page` + `target`；`test_check_failure_carries_evidence` / `test_evidence_uses_failing_page` |
| 3 | `verify/check.py` | **`Check.eventually` 不带泵**：谓词只读本地缓存时永远看不到新值，而**同一个谓词在 `settle` 里能收敛**（Phase 3 明确给 `settle` 加了泵） | `eventually` 现在传 `pump=scope.context.pump`；泄漏面与 `settle` 完全一致（`04` 篇决策 6 的同一份知识只有一个出处） |
| 4 | `ui/view.py` | **任务 4.4 / 4.6 / 4.7 的三件事根本没做**：`View` 只有 `route` / `__locators__` / `scope`，**没有 `next()`、没有自动记步骤、没有契约自检** | 见下节「补做的部分」 |
| 5 | `evidence/bundle.py` | `PageInfo.active_index` 的字段注释说「**活动页**在 tabs 里的下标」，实现算的是「**传给采集器的那一页**的下标」；修好第 2 条之后这两者不再等价（多标签下会不同） | 注释改成精确表述（下标跟着**取证页**走，正常情况下它就是失败时的活动页），并在 `test_evidence_uses_failing_page` 里把两种情形都钉住 |
| 6 | `tests/_doubles.py` | **替身失真**：`FakeLocator.nth(i).inner_text()` 无论 `i` 是几都返回同一个文本（真引擎返回第 i 个元素的文本） | 改成按 `_texts[index]` 取值、越界才回退。这不是「为了让新测试变绿」——它是 Phase 3 第零节那条教训的直接推论：**替身里少一个真实行为，就少发现一类缺陷**（「实现把 index 丢了」这类 bug 在旧替身上永远看不见） |
| 7 | `tests/test_evidence.py`（我自己写的） | 新增用例里 `scope.new_scope()` 泄漏了一个作用域（在引擎资源栈里多出一个 owner） | 被**既有回归网** `test_two_scopes_release_independently` 抓住（一次全量运行变红），改成 `with` 关闭。记在这里是因为它正好反证了那张回归网是有效的 |

---

## 二、补做的部分（任务表里有、源码里没有）

| 任务 | 内容 | 落地 | 守护 |
|---|---|---|---|
| 4.4 | `View.next(view_cls, **params)`：按类**或名字**导航并返回新 View | `ui/view.py` | `test_view_next_navigates_and_returns` |
| 4.5 | View 按类解析、**打破循环 import** | `scope/registry.py` 的 `ViewRegistry`（Phase 3 已有）+ 本阶段把它接进 `next()` | `test_view_registry_breaks_circular_import`（两个用 `sys.modules` 装出来的模块互相只按名字引用，全程不 import 对方） |
| 4.6 | **意图方法自动记步骤** | `View.__init_subclass__` 把子类自己声明的公开实例方法包一层 `scope.begin_step("View.方法名")` | `test_view_intent_method_records_step`（含嵌套与「方法自己抛异常时栈要弹干净」） |
| 4.7 | **契约自检** | `ui/view.py::contract_problems(cls)` + `View.contract_problems()` | `test_contract_check_detects_duplicate_key` / `test_contract_check_detects_unused_locator` / `test_view_registry_reports_route_conflicts` |

三个刻意的设计取舍：

* **自动记步骤只包「本类声明的公开普通函数」**：继承来的由定义它的那一层包（不然会嵌套两层）；
  `_` 开头的、`classmethod` / `staticmethod` / `property` / 描述符一律不动；
  拿不到 `scope`（或作用域没有 `begin_step`）时**直接调用原方法**——报告是附加价值，
  坏了不该打断业务动作。`Scope.begin_step` 保证「报告步骤」与「证据里的步骤栈」同进同出。
* **契约自检只诊断、不抛异常**：返回 `tuple[str, ...]`（空 = 通过）。它既可以当断言
  （`assert not problems`），也可以给文档生成脚本当报告；「能枚举出来的问题」比
  「在某个时机抛第一个异常」有用得多。**它不在 `__init_subclass__` 里自动跑**——
  View 的定位器常由用例层直接使用（类内没有引用），自动跑会把这种正常写法报成问题。
* **路由冲突不在 `contract_problems` 里**：那是「多个 View 之间」的关系，
  检查函数是 `ViewRegistry.route_conflicts()`（它才看得到全部已登记的 View）。
  两个函数一起构成任务 4.7 要求的「重复 key / 未使用定位器 / 路由冲突」三项。

---

## 三、文档矛盾与设计缺陷（`doc/` 不许改，全部记在这里）

### 1. ★ 文档的「参数化定位器」示例链不起来

`03-core-concepts.md` 第五节给出：

```python
link_items = L.css("ul.links > li").many()

def link(self, name: str) -> "Element":        # 参数化收窄，一行
    return self.link_items.where(text=name)
```

并声称用法是 `view.link("我的外链").click()`。**但 `ElementList.where()` 在 `index=` 缺省时保持集合语义**
（这正是 R2「显式转换」的要求，也是 `view.rows.where(text="a").first` 能成立的前提），
所以 `link()` 的返回类型是 `ElementList`——**集合没有 `click()`**，这一行会在运行时
`AttributeError`，而返回类型标注 `-> Element` 更是错的。

**本阶段的处理**：不动实现（实现是对的），把正确写法写进测试：
`self.rows.where(text=name).first`（或 `where(text=name, index=0)`）。
守护 `test_parameterized_locator_returns_narrowed_element`。
**建议文档改成**：`def link(self, name) -> "Element": return self.link_items.where(text=name).first`。

### 2. `where(has=...)` 传「已经下钻过的元素」会静默匹配 0 个

`filter(has=locator)` 的引擎语义是「拿这个 locator 去**当前元素内部**再查一次」。
因此 `view.rows.first.find(".cell")` 这种已经带上完整链的元素，作为 `has=` 传进去必然 0 匹配；
能用的只有「页面级声明」的元素（`L.css(".cell")`）。
框架忠实透传引擎语义（这是对的，不该在框架里偷偷改写），但**文档的方法表没提这一点**，
使用方很容易踩。已写进 `Element.where` 的 docstring，并在
`test_where_narrows_by_text` 里用正确写法做了对照（这一条是我自己先踩了一次才发现的）。

### 3. `to_have_url(pattern)` 的 `pattern` 是**正则**，不是 glob

文档第六节写 `to_have_url(pattern)`。实测 `playwright==1.48` 的签名是
`to_have_url(url_or_reg_exp: Union[str, Pattern[str]])`——传字符串是**完全相等**匹配，
想要通配只能传已编译的正则（`wait_for_url` 才支持 glob 字符串，两者不同名但易混）。
本阶段用 `re.compile(r"phase4\.html$")` 写测试，**踩过一次**（传 `"**/phase4.html"` 直接断言失败）。

### 4. `evidence/collector.py` 反向依赖了 `ui` 层（轻微）——**已于 2026-09-14 解决**

`_resolution()` 里有 `from ..ui.element import ElementList`（局部导入）。
`evidence/__init__.py` 的 docstring 声称本层「不 import 引擎层、不持有全局状态」——
严格说它没违反这两条（`ElementList` 不是引擎类型），但「证据层只认纯数据」这条
边界因此不再成立：采集一次定位解析结果会顺带构造一个 `ui` 对象并**真的发起两次 IPC**
（`count` + `all_inner_texts`）。
**建议**：要么把「基集合有几个候选 + 文本样本」做成 `adapter.locator` 上的一个纯函数
（`describe_matches(raw_locator, spec, limit)`），要么在文档里承认证据层依赖 `ui`。

> **解决方案采用的是前者。** 落地形态：`adapter.locator.match_count(page, spec)` /
> `match_texts(page, spec)` 两个**纯数据原语**，且**原生对象由 adapter 拆封**
> （采集器交 `PageHandle` 进来，自己不碰 `raw`）。
> `LAYER_DEPENDENCIES["evidence"]` 从 `{scope, engine, ui}` **收紧为 `{adapter}`**
> （那三项里 `scope` / `engine` 从未被 import，`ui` 是这条边）。
> **未减少引擎往返**——要回答「匹配到几个」就必须问引擎；改的是代码归属。
> 架构测试做过破坏性验证：把 `evidence → ui` 加回去会立刻变红。

### 5. `Check._reporter_of` 的条件是多余的

```python
return reporter if isinstance(reporter, Reporter) or reporter is not None else NullReporter()
```

`isinstance(reporter, Reporter) or reporter is not None` 恒等于 `reporter is not None`——
`isinstance` 那一半永远不会改变结果（`Reporter` 是 `runtime_checkable` 的 Protocol）。
行为没错（本意就是「非 None 就用它」，这样 `MemoryReporter` 之外的临时后端也能用），
但表达容易让人以为「不是 Reporter 就会被换掉」。**建议**直接写成
`return reporter if reporter is not None else NullReporter()`，或改成显式的
「鸭子类型校验 + `ConfigError`」（与 `Scope.set_reporter` 的做法对齐——
那里确实校验了三个方法）。

### 6. `ExpectationError.expectation` 不是属性，而在 `.context` 里

`errors.py` 的 `FrameworkError` 把未知关键字收进 `self.context`，
`ExpectationError` 的类属性只有 `evidence`。于是写测试时 `error.expectation` 会
`AttributeError`，必须写 `error.context["expectation"]`。
行为一致、也不算错，但**「断言方法名」是一等诊断信息**，和它并列的 `selector` / `url`
都是正式属性。**建议**给它一个正式字段（`ExpectationError.expectation`），
或至少在 `errors.py` 的类文档里点明它在 `context` 里。

### 7. 软断言汇总异常里的 `evidence` 是**元组**，硬断言里是**单个包**

`SoftAssertions.raise_if_any` 传 `evidence=bundles`（`tuple[EvidenceBundle, ...]`），
而硬断言的 `ExpectationError.evidence` 永远是单个 `EvidenceBundle`。
两种形状同名同字段，消费方（报告 / 插件）必须判类型。
本阶段用断言把现状钉住（`test_soft_scope_exit_raises_aggregate_and_keeps_original_exception`
断言它是长度 2 的元组），**建议**将来统一成 `tuple`（硬断言就是长度 1 的元组），
或改名成 `evidences`。

### 8. `ElementList.attrs(name)` 是逐个取值，`texts` / `values` 是批量

实测（替身上数 IPC）：`rows.texts` 走引擎的 `all_inner_texts()`，**1 次往返**；
`rows.values` 同理；而 `rows.attrs(name)` 是 `[item.attribute(name) for item in self]`，
**N 次往返**。文档的方法表把三者并列在「批量取值」一栏，使用方会默认它们同价。
`test_element_list_texts_is_batched_but_attrs_is_not` 把这条差异记录下来。
**建议**：要么补一个 `all_attribute_values(name)` 原语，要么在文档里注明 `attrs` 是逐个取值。

### 9. `PHASE3_FINDINGS.md` 第五节第 2 行已经过时

那里仍写着「软断言 `check.soft` … 占位函数仍会明确抛 `NotImplementedError`」，
而 Phase 4 已把它实现成真实语义（收集到 `scope.soft`、`Scope.__exit__` 统一汇总）。
属于**历史文件里的过时结论**，本阶段不改那份文件，在此标注。

---

## 四、任务 4.2b：`ElementList` 的取值次数与缓存/失效策略

**现有实现的策略是「不缓存，但一次遍历只数一次」**：

* `_resolve()` 在**每次**操作时重新解析（绝不缓存 page / locator）；
* `__iter__` 是惰性生成器，`range(self.count)` 在进入循环时求值**一次**，
  之后每个元素用 `nth(i)` 惰性派生，各自在自己的解析链上取值；
* `each()` / `map()` 同样是「先数一次、再逐个」。

替身上实测的 IPC（`tests/_doubles.py` 的 `CallLog` 直接数得出）：

| 写法 | `count` 次数 | 取值次数 | 合计 |
|---|---|---|---|
| `[row.text for row in rows]`（N=3） | **1** | 3（`inner_text`） | 4 |
| `len(rows)` + `rows.nth(i).text` 逐个 | **1** | 3 | **N+1 = 4** |
| `rows.texts` | 0 | 0（走 `all_inner_texts`） | **1** |
| `rows.attrs("data-x")` | 1 | 3（`get_attribute`） | 4 |

**「一次遍历只发生 1 次解析」的断言：通过。** 这里的「1 次解析」指的是
**集合级解析**（`count` 只求值一次，不随元素数量增长），而不是「元素级取值」——
后者天然是每个元素一次（那才是 `inner_text` 的语义），把 N 次读取也算进「解析」会得出
「必须缓存元素内容」的结论，而缓存元素内容正是 `03` 篇明令禁止的那件事
（缓存 page/element = 把「快照过期」搬回来）。
四条断言：`test_element_list_traversal_resolves_count_exactly_once`、
`test_element_list_len_plus_indexed_reads_is_n_plus_one`、
`test_element_list_texts_is_batched_but_attrs_is_not`、
`test_element_list_is_not_cached_across_actions`（最后一条钉住「两次 `count` 访问 = 两次解析」，
将来若真加了缓存会立刻变红，逼着重谈失效策略）。

**没有实现 `snapshot()`**：任务表给的二选一里，本实现落在「一次遍历只数一次」这一侧。
若将来使用方真的需要「同一份快照反复遍历」，`snapshot()` 应当是**显式**入口
（返回 `list[Element]` 并把当时的匹配数固定下来），而不是默认行为——
默认缓存会让「遍历期间列表变了」这类竞态从可见变成不可见。

---

## 五、本阶段新增/修改的文件

### A. 只是补测试（新增文件）

| 文件 | 行数 | 内容 |
|---|---|---|
| `tests/test_view.py` | 266 | 清单 1~9（描述符是真类属性 / `__locators__` 收集 / **切页重解析** / 不缓存 / route 格式化 / `next()` / 打破循环 import / 契约自检两项）+ 路由冲突 |
| `tests/test_target_model.py` | 368 | 清单 10~30（R1 严格 / R2 转换 / R3 下钻 / 收窄 / 集合边界 / 属性等待 / 不可调用 / 参数化收窄 / 链式契约 5 条）+ 任务 4.2b 四条 |
| `tests/test_check.py` | 393 | 清单 31~40 + 软断言汇总的两种出口 + 证据附加的部分失败 |
| `tests/test_evidence.py` | 309 | **清单之外**的补充：证据包物化/序列化/落盘、采集器单项失败、网络尾部、基集合匹配数、Reporter 协议零依赖 |

> `test_evidence.py` 是清单里没有的第 4 个测试文件。清单把 37/38 条放在 `test_check.py`，
> 本阶段照办了；证据层自己的单元语义（采集器怎么采、证据包长什么样）不属于那 40 条，
> 单独成文件可以让 `test_check.py` 只讲「check 这条链路」。

### B. 只是补测试（新增夹具）

| 文件 | 内容 |
|---|---|
| `tests/fixtures/phase4.html` | Phase 4 主夹具：写松的定位器（3 命中）、面板→行→单元格下钻链（点击回写）、可见性收窄判别点（`#vis_panel` / `#vis_list`）、300ms 迟到元素、表单、`target=_blank`、内嵌 iframe |
| `tests/fixtures/phase4b.html` | 多标签目标页 |
| `tests/fixtures/phase4_frame.html` | iframe 内容页 |

### C. 修正了上一次的源码

| 文件 | 变化 | 行数 |
|---|---|---|
| `ui_ops/ui/view.py` | **重写**：补 `next()` / 意图方法自动记步骤 / `contract_problems()`；`__init_subclass__` 同时做收集与包装 | 139（原 52） |
| `ui_ops/ui/element.py` | `where` 的 `visible` 改为追加到链末端选择器；新增 `_narrow` / `_narrow_visible` / `_visible_selector`；`_expect_target` 带 `page` + `target` | 429（原 365） |
| `ui_ops/verify/check.py` | `eventually` 带上泵（`_pump_of`） | 368（原 357） |
| `ui_ops/engine/page.py` | `_expect_target` 带 `page` | 135（原 133） |
| `ui_ops/evidence/bundle.py` | `PageInfo.active_index` 的注释精确化 | 198（原 196） |

### D. 测试基础设施

| 文件 | 变化 |
|---|---|
| `tests/_doubles.py` | `FakeLocator.nth` 按 index 取文本（替身保真度修正，见第一节第 6 条） |

---

## 六、清单 40 条的落实情况

清单 40 条的名字**全部落地**（`pytest --collect-only` 逐条可比对），另有 23 条清单外补充，
合计新增 **63** 条。按执行方式分：

| 执行方式 | 条数 | 说明 |
|---|---|---|
| **真实浏览器**（`phase4*.html`，Chromium `channel=chrome`） | **41** | 语义在真页面上才成立的那些：R1 严格、下钻链、iframe、可见性收窄、属性读等待 vs 判定不等待、链式契约、`check` 全链路、取证、软断言、网络尾部 |
| **替身单测**（零浏览器、毫秒级） | **7** | 真实浏览器上量不准或构不出来的：任务 4.2b 的四条取值次数、0/多匹配的替身侧、`each` 的动作次数、按名字解析 View |
| **纯静态 / 桩对象**（不碰引擎，毫秒级） | **15** | 词汇表对照、`ElementList` 没有 `click`、`Element` 不可调用、契约自检两项、路由冲突、证据包物化/序列化/落盘、采集器单项失败、Reporter 协议、Allure 降级 |

对应关系（清单编号 → 文件）：

* 1~9 → `test_view.py`（第 3、4 条是**真实浏览器**的双页夹具，
  因为「描述符被误写成缓存」这条回归只有在真页面上切标签才暴露得出来）
* 10~25 → `test_target_model.py`
* 26~30 → `test_target_model.py`（链式契约四类各一条 + 集合遍历）
* 31~40 → `test_check.py`（第 34、35 条用桩目标 + 真浏览器，第 37、38 条不需要浏览器）
* 清单外 23 条 → `test_target_model.py`（4.2b 四条 + 可见性三条 + 替身侧两条）、
  `test_view.py`（路由冲突）、`test_check.py`（软断言汇总出口、证据附加部分失败）、
  `test_evidence.py`（12 条）

skip 仍然是 **3 条**（2 条 CDP/WS 真实连接 + 1 条真实录像），**没有增加**。

---

## 七、刻意未实现（缺口，不是遗漏）

| 项 | 为什么现在不做 |
|---|---|
| pytest 插件与 `when == "call"` 取证钩子 | Phase 5 的交付物（`ui_ops/pytest_plugin.py` 现在刻意不定义任何钩子）；本阶段的 `Scope.capture` 已经是不依赖 pytest 的入口 |
| 自动失败取证（fixture 级） | 同上。`check` 失败会自动取证是 Phase 4 的范围，**用例体里非断言异常**的自动取证要等 Phase 5 的钩子 |
| `ElementList.snapshot()` | 见第四节：现策略是「不缓存 + 一次遍历只数一次」，显式快照等真有需求再加 |
| `where(visible=)` 对非 CSS 选择器 | 引擎不提供 self-visible 语义（`:visible` 只在 CSS 选择器上有效），宁可变红也不静默降级——与 Phase 3 的结论一致 |
| 契约自检的自动执行（import 期 / 收集期） | 会造成大量误报（定位器常由用例层直接使用），契约自检保持**显式调用** |
| `evidence` 层与 `ui` 层解耦（第 3 节第 4 条） | **已于 2026-09-14 完成**：`_resolution` 下沉为 `adapter.locator.match_count()` / `match_texts()`，`evidence` 的允许依赖收紧为 `{adapter}` |
| `ExpectationError.expectation` 变正式字段 | 属于 `errors.py` 的公共面变更，跨 Phase 契约；已记录建议 |

---

## 八、附：复现方式

```powershell
# 六条验收命令（真实输出见交接报告）
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q
.venv\Scripts\python.exe -m compileall -q base/ui_ops/ui_ops
.venv\Scripts\python.exe -c "import pathlib,re; bad=[str(p) for p in pathlib.Path('base/ui_ops/ui_ops').rglob('*.py') if 'import playwright' in p.read_text(encoding='utf-8') and not re.search(r'[\\/](engine|adapter)[\\/]', str(p))]; print(len(bad), bad)"
.venv\Scripts\python.exe -c "import pathlib; print([str(p) for p in pathlib.Path('base/ui_ops').rglob('*.py') if 'playwright_ops' in p.read_text(encoding='utf-8')])"
.venv\Scripts\python.exe -c "import pathlib; ps=list(pathlib.Path('base/ui_ops/ui_ops/engine').rglob('*.py')); print('engine -> adapter:', [p.name for p in ps if 'adapter' in p.read_text(encoding='utf-8')])"

# 单看软断言的实测输出（-s 才会显示 print）
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_check.py -s -v -k "soft"
# 单看 where(visible=) 的三条
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_target_model.py -v -k "where_visible"
# 4.2b 的取值次数
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_target_model.py -v -k "element_list"
```

**探针（本轮实测，可直接复现）**：

```python
import inspect, playwright.sync_api as s
inspect.signature(s.Locator.filter)          # 只有 has_text/has_not_text/has/has_not —— 没有 visible
hasattr(s.LocatorAssertions, "to_be_detached")   # False（等价写法是 not_to_be_attached）
inspect.signature(s.PageAssertions.to_have_url)  # (url_or_reg_exp: Union[str, Pattern[str]], ...)
```

---

## 九、建议回写到文档（本阶段未执行）

| 目标 | 建议改动 |
|---|---|
| `doc/architecture/03-core-concepts.md` 第四节 `where(visible=)` 行 | 补一句：「参数追加到**解析链末端**的选择器上；末端不是 `find` 时抛 `ConfigError`（不猜语义）」 |
| 同上、`where(has=)` | 补充引擎语义：「传进去的元素会被**相对当前元素**重新查询，因此要用页面级声明的元素，不能传已下钻过的链」 |
| 同上、`to_have_url(pattern)` | 把 `pattern` 改写成 `url_or_reg_exp`，并注明字符串是**完全相等**匹配（glob 只属于 `wait_for_url`） |
| 同上、第五节「参数化定位器」示例 | `link()` 的返回类型与 `where(...)` 的集合语义矛盾，改成 `self.link_items.where(text=name).first` |
| 同上、`ElementList` 方法表 | 注明 `texts` / `values` 是批量（1 次往返），`attrs(name)` 是逐个（N 次往返） |
| `doc/architecture/05-lifecycle-and-scope.md` 第三节 | 注明 `PageInfo.active_index` 是「**取证页**在标签列表里的下标」（正常情况下就是失败时的活动页） |
| `doc/tasks/phase-4-ui-verify.md` 第三节清单 | 补一条：「`test_evidence.py`：证据包物化 / 采集器单项失败 / 网络尾部 / 基集合匹配数」 |
| 同上、任务 4.7 | 「路由冲突」的检查函数落在 `ViewRegistry.route_conflicts()`（跨 View 的关系），单类契约在 `View.contract_problems()` |
| `base/ui_ops/PHASE3_FINDINGS.md` 第五节 | 「`check.soft` 仍是占位」这句话已过时（Phase 4 已实现真实语义） |
