# Phase 3 · adapter 与 scope 完整化

**目标**: 补齐 `adapter/` 的全部交互原语与异常翻译，并把 `scope/` 补成页面与身份的完整权威（导航、多标签、多身份、业务事件等待）。

**前置依赖**: [Phase 2](phase-2-engine.md)
**预估工作量**: 3 人日
**风险等级**: **中** —— 原语数量多但形态统一；`scope` 是核心概念，需要仔细实现「唯一权威」的语义

**背景**: 见 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md)（adapter 设计）与 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md) 第二节（Scope API 全表）。

---

## 一、任务清单

### 3A · adapter 完整化

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 3.1 | 定位解析完整化 | `ui_ops/adapter/locator.py` | `FrameChain` 组合；strict 策略（0 个 / 多个 / 恰好 1 个三种结果可区分）；元数据传递 | 已完成 |
| 3.2 | 操作原语完整化 | `ui_ops/adapter/actions.py` | 覆盖 `click` / `dblclick` / `right_click` / `hover` / `fill` / `clear` / `press` / `press_sequentially` / `check` / `uncheck` / `select_option` / `upload` / `drag_to` / `scroll_into_view` / `focus` / `blur`；每个原语返回匹配信息或抛已翻译异常 | 已完成 |
| 3.3 | 等待原语完整化 | `ui_ops/adapter/waits.py` | 元素状态等待；导航与加载态（`wait_for_url` / `wait_for_load_state`）；全部以秒为参数。**Phase 3 修正**：「响应与下载事件」**不属于本模块**——它归**引擎事件层**（`Context.expect` / `Scope.track` / `Scope.expect_download`）。本模块只保留「等导航 / 等加载态」这类纯 adapter 原语 | 已完成 |
| 3.4 | 断言原语 | `ui_ops/adapter/expectations.py` | 全包**唯一**调用 Playwright `expect()` 的地方；失败时给出匹配数与上下文 | 已完成 |
| 3.5 | 异常翻译完整化 | `ui_ops/adapter/translate.py` | 映射到 `errors.py` 全部异常类；**必须 `raise ... from err`** 保留 `__cause__`；`ms()` 为全包唯一秒→毫秒换算点 | 已完成 |
| 3.6 | 移除旧包的字符串拼接入侵 | 同上 | 不再出现 `type(e)(msg)` 式重建（旧包 `handle_element_error` 的做法） | 已完成 |

### 3B · scope 完整化

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 3.7 | 页面权威 | `ui_ops/scope/scope.py` | `page` property：活动页存活则返回；已被关闭则回退到最后一页并 warning；无存活页抛 `ScopeError` | 已完成 |
| 3.8 | 页面管理 | 同上 | `alive_pages` / `new_page(activate)` / `close_current()` / `close_others()` / `activate(target, bring_to_front)` / `activate_last/by_url/by_title`。**Phase 2 实测约束**：`alive_pages` 读的是本地缓存，一次开新标签的动作之后可能尚未包含新页——必须定「读取前补一次廉价引擎往返」还是「文档写明仅在引擎调用后可见」，并加测试 | 已完成 |
| 3.9 | 导航 | 同上 | `goto(view_cls, **params)`（按 `route` 格式化）；`expect_view(view_cls, action, activate, timeout)`；`view(view_cls)` | 已完成 |
| 3.10 | 业务事件等待 | 同上 | `track(method, url_fragment)` 上下文管理器；`settle(predicate, *, desc, timeout)` 唯一轮询出口（`desc` 必填）；`idle(timeout)`；`expect_download(action)`。**Phase 2 实测约束**：同步 API 只在引擎调用期间刷新世界，因此 **`settle` 的谓词必须包含至少一次引擎往返**——`lambda: rows.count == 3` 合法，`lambda: len(scope.alive_pages) == 2` 非法（永远看到旧值）。必须加一条「谓词只读本地缓存」的守护测试。**Phase 3 落地补充两条**：① **`settle` 不能用来等「新页面出现」**——那用 `expect_view`（它还要处理激活策略与超时，不是普通条件）；② **`settle` 与 `Check.eventually` 共用 `ui_ops/polling.py`**——全包只有一份轮询实现，任何新增轮询点必须复用它（由架构测试守护） | 已完成 |
| 3.10b | 显式固定延迟出口 | 同上 | `pause(seconds, *, reason)`——**唯一允许 sleep 的出口，`reason` 必填**；配合 `--po-fail-on-pause` 可在 CI 中禁止。设计理由见 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md) 第二节 | 已完成 |
| 3.10c | **带后置条件的动作重试** | `ui_ops/scope/retry.py` + `errors.py` 增 `RetryExhausted` | `retry(action, *, until, attempts=3, interval=0.5, desc=None, on_error=None)`。**完整设计见 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md) 第二节「重试与 click 如何配合」**，要点：① `until` 必填、**`desc` 可选**（能从 Element 元数据推导则推导）；② **先判后做**（条件已成立时动作执行 0 次）；③ **不设隐式自动重试**；④ 只重试瞬时异常白名单（`TargetDetached`/`TargetNotActionable`），**`TimeoutExceeded` 与 `TypeError` 立即抛出**；⑤ 返回 `action()` 的返回值以保链式；⑥ **不做 `*args` 透传**（`retry(click, 5)` 会把 5 绑成 `force`）；⑦ **不做 `click_until` 动作级糖、不把 `until` 塞进动作方法签名** | 已完成 |
| 3.11 | 身份 | 同上 | `identity` 读写；`login(user, password, *, view_cls, home_view=None, new_page=False, new_context=False, timeout=None)`。**Phase 3 修正**：原签名缺「登录页是谁」；因模块级注册表被架构测试禁止，改为显式传 `view_cls`，该类须声明 `username`/`password`/`submit` | 已完成 |
| 3.12 | 作用域注册表 | `ui_ops/scope/registry.py` | `scope_for(context)` 按 context 缓存；`to_scope(page_or_scope)`；**验证弱引用可行性**，不可则 `id()` 映射 + 显式注销 | 已完成 |
| 3.13 | 释放与注销 | `ui_ops/scope/scope.py` | `__enter__` / `__exit__`；`close_own(self._owner)` 只释放本层——**owner 必须是实例唯一标识（如 `f"scope#{n}"`），不能用层名 `"scope"`**，否则两个 scope 会互相关闭；事件监听器在关闭时清理 | 已完成 |
| 3.14 | 回归测试 | `base/ui_ops/tests/test_adapter_primitives.py`、`test_scope_authority.py` | 见下节 | 已完成 |

---

## 二、验收标准（本阶段整体）

- [ ] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿
- [ ] `.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q` → 28 passed
- [ ] 架构测试全绿（收口 0 违反）
- [ ] **异常可区分三种匹配结果**：`TargetNotMatched`（0）/ `TargetAmbiguous`（多个，携带 `matches`）/ 正常（1）
- [ ] 异常翻译保留 `__cause__`（`e.__cause__` 是原始 Playwright 异常）
- [ ] 全包只有一处秒→毫秒换算（`translate.ms`）
- [ ] **多标签不再分叉**：切换活动页后，同一 `scope` 上的所有解析落到新页
- [ ] 新标签按 `activate_new_pages` 策略自动激活或否
- [ ] `scope.track` 能捕获真实业务请求并返回响应对象
- [ ] `scope.settle` 是框架内**唯一**允许轮询的地方（可用静态检查确认）
- [ ] `scope.retry(action, *, until=...)` 可用，且 **`until` 缺失时抛 `TypeError`**（不允许省略）
- [ ] **`until` 可直接传 Element 的瞬时判定方法**（`until=dialog.is_hidden`），无需 lambda
- [ ] **`desc` 可省略**；能推导时从 Element 元数据推导，否则退化为 `file:line`
- [ ] **先判后做**：条件已成立时动作执行 0 次，且该事实记入证据
- [ ] `retry` **不设隐式自动重试**：未显式调用时，`click()` 绝不重复执行
- [ ] `retry` **不提供 `*args` 透传**：`retry(click, 5)` 报错而不是把 5 绑成 `force`
- [ ] `retry` 每次尝试的后置条件结果进入证据包（失败时可见「第 N 次尝试、当时条件值」）
- [ ] `retry` 重试成功时报告标注「第 N 次才生效」（让高频重试暴露出来）
- [ ] `scope.pause(N, reason=...)` 可用，**`reason` 缺失时抛 `TypeError`**（与 `retry` 的 `desc` 可选形成对照）
- [ ] 用例结束 `Scope.__exit__` 逆序释放且清理事件监听
- [ ] **旧包与业务层零改动**

---

## 三、回归测试清单

### adapter（`test_adapter_primitives.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 1 | `test_resolve_single_match` | 恰好 1 个匹配正常返回 |
| 2 | `test_resolve_zero_match_raises_not_matched` | 0 个 → `TargetNotMatched` |
| 3 | `test_resolve_multi_match_raises_ambiguous` | 多个 → `TargetAmbiguous` 且带 `matches` |
| 4 | `test_resolve_frame_chain` | frame 链组合正确 |
| 5 | `test_action_returns_match_info` | 操作原语返回匹配信息 |
| 6 | `test_translate_preserves_cause` | `__cause__` 保留 |
| 7 | `test_translate_pointer_events_is_not_actionable` | 被遮挡 → `TargetNotActionable` |
| 8 | `test_translate_timeout_is_timeout_exceeded` | 超时 → `TimeoutExceeded` |
| 9 | `test_only_one_ms_conversion_point` | 秒→毫秒换算唯一 |
| 10 | `test_waits_accept_seconds` | 等待原语以秒为参数 |
| 11 | `test_expectations_is_only_expect_caller` | `expect()` 调用点唯一 |
| 11a | `test_retry_requires_until` | **`until` 是必填参数**，省略即 `TypeError` |
| 11b | `test_retry_desc_is_optional` | **`desc` 可省略**，省略时能自动推导 |
| 11b2 | `test_retry_desc_derived_from_element_metadata` | 传绑定方法时从 `__self__.desc` 推导出可读描述 |
| 11b3 | `test_retry_desc_falls_back_to_call_site` | 传 lambda 时退化为 `file:line`，不报错 |
| 11c | `test_retry_checks_condition_before_acting` | **先判后做**：条件已成立时动作执行 **0 次** |
| 11c2 | `test_retry_records_zero_action_when_skipped` | 0 次执行这一事实记入证据，不静默 |
| 11d | `test_retry_repeats_until_condition_true` | 条件未成立时重复动作，成立后立即停止 |
| 11e | `test_retry_stops_after_attempts_and_raises_retry_exhausted` | 达上限抛 `RetryExhausted`，携带尝试轨迹 |
| 11f | `test_retry_does_not_wrap_implicitly` | **`click()` 本身绝不自动重试**（防止重复提交） |
| 11g | `test_retry_returns_action_result` | 返回 `action()` 的返回值，链式可延续 |
| 11h | `test_retry_accepts_bound_element_predicate` | `until=dialog.is_hidden` 可直接用，无需 lambda |
| 11i | `test_retry_retries_transient_exception` | `TargetDetached` / `TargetNotActionable` 触发重试 |
| 11j | `test_retry_does_not_retry_timeout_exceeded` | **`TimeoutExceeded` 立即抛出**，不把 15 秒变成 90 秒 |
| 11k | `test_retry_does_not_retry_type_error` | **代码 bug 立即暴露**，不被重试掩盖 |
| 11l | `test_retry_on_error_extends_whitelist` | `on_error=` 可显式扩大重试范围 |
| 11m | `test_retry_rejects_positional_args` | **不提供 `*args`**：多传位置参数即报错，杜绝 `retry(click, 5)` 静默绑成 `force` |
| 11n | `test_retry_records_attempt_trace_in_evidence` | 每次尝试的后置条件结果进证据包 |
| 11o | `test_retry_success_reports_attempt_number` | 第 N 次才生效时报告标注 N |
| 11p | `test_pause_requires_reason` | `pause` 的 `reason` 必填（与 `retry` 的 `desc` 可选形成对照） |

### scope（`test_scope_authority.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 12 | `test_page_raises_when_no_alive_page` | 无存活页抛 `ScopeError` |
| 13 | `test_page_falls_back_and_warns` | 活动页被关后回退并 warning |
| 14 | `test_new_page_auto_activates_by_default` | 默认自动激活 |
| 15 | `test_new_page_no_activate_when_disabled` | 关闭自动激活时行为正确 |
| 16 | `test_activate_by_index_and_object_and_url` | 三种激活方式 |
| 17 | `test_activate_out_of_range_raises` | 越界抛 `IndexError` |
| 18 | `test_close_current_falls_back` | 关闭当前页后回退 |
| 19 | `test_close_others_returns_count` | 关闭其余页返回数量，保留当前页 |
| 20 | `test_goto_formats_route_params` | `route = "/v/list/{space}"` 参数格式化正确 |
| 21 | `test_expect_view_activates_new_page` | 新页面成为活动页并返回其 View |
| 22 | `test_track_captures_response` | 业务请求捕获 |
| 23 | `test_settle_polls_until_true` | 收敛轮询 |
| 24 | `test_settle_timeout_raises` | 收敛超时抛异常 |
| 25 | `test_identity_recorded` | 身份被记录 |
| 26 | `test_scope_for_cached_per_context` | 同一 context 返回同一实例 |
| 27 | `test_scope_isolated_between_contexts` | 不同 context 作用域独立 |
| 28 | `test_exit_releases_own_layer_only` | 只释放 scope 层 |
| 29 | `test_event_listeners_cleaned_on_exit` | 监听器清理，无残留 |
| 30 | `test_all_pages_consistent_after_switch` | **多标签不再分叉**（旧包此处的核心缺陷） |

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_scope_authority.py -v
```

---

## 四、回滚方案

删除 `adapter/` 与 `scope/` 中本阶段新增的实现，回退到 Phase 1 的最小版本。阶段开始时备份为 `base/ui_ops.bak-phase3/`。

---

## 五、风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| `BrowserContext` 不支持弱引用 | `scope_for` 的 `WeakKeyDictionary` 方案不可用 | 任务 3.12 先做可行性验证（写一个最小脚本试 `weakref.ref(context)`）；退化方案为 `id()` 映射 + `Scope.__exit__` 时显式注销 |
| 事件监听器泄漏 | context 关闭后仍有回调，产生告警或异常 | `Scope.__exit__` 中 `context.remove_listener`；测试 29 守护 |
| `settle` 被滥用成通用 sleep | 重蹈旧包 348 处 `wait.timeout` 覆辙 | 在 `settle` 的 docstring 与 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md) 中写明「必须给出明确条件」；`desc` 参数设为必填，逼迫使用者描述在等什么 |
| **`retry` 被用于不可重复的动作** | **重复提交、重复删除，产生脏数据** | **最危险的风险点**。不设隐式自动重试，必须显式调用；文档中用「提交 / 删除 / 发送 / 创建不可重试」的对照表明确边界；对这类动作建议在 POM 层就不暴露 `click_until` |
| `retry` 被当作 sleep 的替代品随便用 | 退化成「点了没反应就重点」的盲目重试 | `until` 设为必填且必须在语义上可判定；测试覆盖「until 恒真时不应重试」 |
| 重试掩盖真实缺陷 | 偶发失败被重试吞掉，问题延后爆发 | 每次尝试的结果进证据包；重试成功时在报告里标注「第 N 次才生效」，让高频重试暴露出来 |
| `expect_view` 对新标签的判定不稳定 | 偶发超时 | 明确判据：先 `context.expect_page`，再等该页 `route` 匹配；两者都有独立超时 |
| 异常层次与旧包不一致导致使用方困惑 | 迁移期认知负担 | 在 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md) 中列出异常对照表（旧包「Playwright 超时」→ 新框架三类异常） |

---

## 六、本阶段完成后可以兑现的能力

| 能力 | 量化收益 |
|---|---|
| 异常可区分 0 个 / 多个匹配 | 定位器问题从「超时」变成「明确告知匹配到 N 个」 |
| `scope` 单一权威 | 旧包「同一对象两个当前页」的缺陷从结构上消除 |
| `scope.track` / `settle` | 为 Phase 6 迁移那 405 处 `wait.*` 提供目标 API |
| `owns_browser` 与分层释放 | 资源泄漏从结构上消除 |
| `act/waits/expectations` 三处唯一入口 | 计量、翻译、日志只写一次，不再像旧包那样重复四份 `rtime` |
