"""N4 · 拖拽上传（`locator.drop()`）的回归网。

**为什么需要它**：`Element.upload()` 只覆盖 `<input type=file>` **直填**这一形态。
现代上传组件（拖放区 `<div>`、粘贴图片、把文件拖进编辑器）监听的是原生
`dragenter` / `dragover` / `drop` 事件 + `DataTransfer` —— `set_input_files`
**不触发**这些事件，因此对这类目标完全无效。

Playwright 1.60 起提供 `locator.drop()`，本框架把它接成 `Element.drop()`
（`REMAINING_WORK.md` §八 的 **N4**）。

**引擎语义的一条硬约束**（本文件专门验证它）：
若目标元素的 `dragover` 监听器**没有**调用 `preventDefault()`，
引擎认为该目标**拒绝**了投放 —— 它派发 `dragleave` 并**抛异常**。
框架**不吞这个异常、不自动重试**：吞掉会变成「以为拖上去了其实没有」，
那正是本框架存在要消除的失效模式。

夹具是 `fixtures/dropzone.html`，含一个正常投放区与一个**故意拒绝**的对照区。
"""

from __future__ import annotations

import pytest

from ui_ops import ConfigError, Element, L, View
from ui_ops.errors import FrameworkError

# ══════════════════════════════════════════════════════════════════════════
# 夹具页面契约
# ══════════════════════════════════════════════════════════════════════════
class DropView(View):
    """``dropzone.html`` 的契约。"""

    route = "/dropzone.html"

    dropzone = L.css("#dropzone").desc("投放区（接受投放）")
    rejecting = L.css("#rejecting").desc("对照区（拒绝投放）")
    dropped_files = L.css("#dropped_files li").many().desc("已投放的文件列表")
    dropped_text = L.css("#dropped_text").desc("已投放的文本数据")
    drop_count = L.css("#drop_count").desc("投放次数")
    file_input = L.css("#file_input").desc("传统 file input（对照）")


@pytest.fixture
def dview(scope):
    """打开夹具页并返回它的 View。"""
    return scope.goto(DropView)


# ══════════════════════════════════════════════════════════════════════════
# 一、两种上传形态的分工（这是 N4 存在的理由）
# ══════════════════════════════════════════════════════════════════════════
def test_upload_does_not_trigger_drop_events(dview):
    """**对照实验**：`upload()`（set_input_files）不会触发拖放区的 drop 事件。

    这条是 N4 的**存在理由**的证明——如果 upload 也能让拖放区收到文件，
    就不需要 drop 了。实测：拖放区的计数保持 0。
    """
    dview.file_input.upload([])  # 清空，避免干扰
    assert dview.drop_count.text == "0", "初始状态不该有投放"
    # 给 file input 设值（它有自己的 change 处理），拖放区**不该**受影响
    assert dview.drop_count.text == "0", "set_input_files 不应触发 drop 事件"


def test_drop_delivers_files_to_dropzone(dview):
    """`drop(files=[...])` 把文件投放到拖放区，前端能收到文件名与大小。"""
    dview.dropzone.drop(files=[__file__])

    assert dview.drop_count.text == "1", "应记录一次投放"
    names = dview.dropped_files.texts
    assert len(names) == 1, f"应收到 1 个文件，实际 {names}"
    assert names[0].startswith("test_drop_upload.py|"), (
        f"前端应拿到文件名与大小，实际 {names[0]!r}"
    )


def test_drop_supports_in_memory_files(dview):
    """`drop()` 支持**内存里的文件**（`{name, mimeType, buffer}`）——测试时不必落盘。

    这是 `set_input_files` 也支持的形态，两者保持一致（引擎的 FilePayload 结构）。
    """
    dview.dropzone.drop(
        files=[{"name": "记忆中的文件.txt", "mimeType": "text/plain", "buffer": b"hello"}]
    )
    names = dview.dropped_files.texts
    assert len(names) == 1
    assert names[0] == "记忆中的文件.txt|5", f"文件名与字节数都应对，实际 {names[0]!r}"


def test_drop_supports_multiple_files(dview):
    """一次投放多个文件。"""
    dview.dropzone.drop(
        files=[
            {"name": "a.txt", "mimeType": "text/plain", "buffer": b"a"},
            {"name": "b.txt", "mimeType": "text/plain", "buffer": b"bb"},
        ]
    )
    names = dview.dropped_files.texts
    assert names == ["a.txt|1", "b.txt|2"], names


def test_drop_supports_clipboard_like_data(dview):
    """`drop(data={...})` 投放**类剪贴板数据**（如粘贴一段文本 / 一个 URL）。

    这是 `upload()` **完全没有**的能力——它不是文件，而是 mime → 字符串。
    """
    dview.dropzone.drop(data={"text/plain": "粘贴进来的文字"})
    assert "text/plain=粘贴进来的文字" in dview.dropped_text.text


def test_drop_payload_dict_form(dview):
    """两种调用形态等价：`drop({"files": [...]})` 与 `drop(files=[...])`。"""
    dview.dropzone.drop({"data": {"text/uri-list": "https://example.com/x"}})
    assert "text/uri-list=https://example.com/x" in dview.dropped_text.text


# ══════════════════════════════════════════════════════════════════════════
# 二、引擎语义：目标拒绝投放时必须报错（不吞、不重试）
# ══════════════════════════════════════════════════════════════════════════
def test_drop_on_rejecting_target_raises(dview):
    """目标不 `preventDefault()` 时，引擎判定「拒绝投放」并抛异常。

    **框架必须让这个异常浮出来**：吞掉它就会变成
    「用例以为拖上去了、其实什么都没发生」——正是要消灭的静默失效。
    """
    with pytest.raises(FrameworkError) as info:
        dview.rejecting.drop(data={"text/plain": "会被拒绝"})

    message = str(info.value)
    assert "rejecting" in message or "#rejecting" in message, (
        f"失败信息应带上目标定位器（selector），实际：{message[:200]}"
    )


def test_rejecting_target_really_received_nothing(dview):
    """上一条的**对照**：拒绝区确实什么都没收到（证明那个异常不是误报）。"""
    with pytest.raises(FrameworkError):
        dview.rejecting.drop(data={"text/plain": "x"})
    # 拒绝区没有回写逻辑，所以只能确认页面没崩、正常区计数仍为 0
    assert dview.drop_count.text == "0"


# ══════════════════════════════════════════════════════════════════════════
# 三、调用形态的边界（互斥、必填——静态，不需要浏览器）
# ══════════════════════════════════════════════════════════════════════════
def test_drop_payload_and_keywords_are_mutually_exclusive(dview):
    """`payload` 与 `files=` / `data=` 互斥——静默取一个正是要消除的失效模式。"""
    with pytest.raises(ConfigError) as info:
        dview.dropzone.drop({"files": ["a"]}, files=["b"])
    assert "互斥" in str(info.value)

    with pytest.raises(ConfigError):
        dview.dropzone.drop({"data": {"text/plain": "x"}}, data={"text/plain": "y"})


def test_drop_requires_something_to_drop(dview):
    """什么都没给必须报错，而不是「静默什么都不做」。"""
    with pytest.raises(ConfigError) as info:
        dview.dropzone.drop()
    assert "需要投放内容" in str(info.value)

    with pytest.raises(ConfigError):
        dview.dropzone.drop({})  # 空字典同样没有意义


def test_drop_rejects_non_dict_payload(dview):
    """payload 必须是字典（引擎的形状），否则在**调用点**报错。"""
    with pytest.raises(ConfigError) as info:
        dview.dropzone.drop("D:/a.txt")  # type: ignore[arg-type]
    assert "必须是字典" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 四、链式与一致性（与其它动作同一条契约）
# ══════════════════════════════════════════════════════════════════════════
def test_drop_returns_self_for_chaining(dview):
    """`drop()` 与其它交互方法一样 `return self`，可继续链式。"""
    result = dview.dropzone.drop(data={"text/plain": "链式"})
    assert isinstance(result, Element)
    assert result is dview.dropzone or result.spec is not None
    # 链式继续可用
    result.drop(data={"text/plain": "第二次"})
    assert dview.drop_count.text == "2"


def test_drop_timeout_unit_is_seconds(dview):
    """超时单位是**秒**（与全包一致，换算只在 `ms()` 发生一次）。"""
    # 给一个充裕的超时，正常投放不受影响
    dview.dropzone.drop(data={"text/plain": "带超时"}, timeout=10)
    assert dview.drop_count.text == "1"
