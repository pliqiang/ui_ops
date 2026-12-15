"""验证码接缝（`ui_ops.ocr` + `Scope.read_captcha` / `solve_captcha`）的回归网。

**为什么需要它**：`read_captcha` 是「截图 → 识别 → 返回文本」的一条链，
任何一个环节断了都会让调用方拿到**空串**——而空串会被填进输入框，
然后失败在很远的地方（「登录失败」）。因此这里重点验证**非空保证**与**失败时的可读报错**。

**测试策略**（三层，刻意不 mock）：

* **真识别**：用 Pillow 画一张已知文本的图，让真实 ddddocr 读它——
  mock 掉识别器等于什么都没测（这也是本项目对「替身会生产假绿」的既有纪律）；
* **结构**：`scope → ocr` 的接缝、`charset` 冲突、参数校验——不需要浏览器；
* **真实浏览器**：截图链（元素的 `box` + 页面 `clip` 截图）需要真页面，
  用夹具页 + 一个画在 canvas 上的验证码。

未装 ddddocr 时（可选依赖）相关用例 skip，但**导入与报错路径仍要验证**。
"""

from __future__ import annotations

import io

import pytest

from ui_ops import Captcha, captcha_available
from ui_ops.errors import ConfigError


def _make_captcha_image(text: str) -> bytes:
    """画一张白底黑字的验证码图（不引入字体依赖，用 Pillow 默认字体）。

    只画**数字**：默认字体的字母渲染得很小、粘连严重，ddddocr 也未必读得准；
    数字足够验证「截图 → 识别 → 文本」这条链是通的。
    """
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (120, 48), "white")
    draw = ImageDraw.Draw(image)
    draw.text((12, 14), text, fill="black")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ══════════════════════════════════════════════════════════════════════════
# 一、可选依赖的边界（没装也不能拖垮导入）
# ══════════════════════════════════════════════════════════════════════════
def test_module_imports_without_loading_ddddocr():
    """导入 `ui_ops.ocr` **不该**把 ddddocr 拉进来（可选依赖 + 延迟导入）。

    做法：在干净子进程里导入本模块，再看 `sys.modules`。
    （与 `engine/backend.py` 对 cloakbrowser 的处置同型。）
    """
    import subprocess
    import sys
    from pathlib import Path

    package_root = Path(__file__).resolve().parents[1]
    code = (
        "import sys;"
        f"sys.path.insert(0, r'{package_root}');"
        "import ui_ops.ocr;"
        "print('LOADED' if 'ddddocr' in sys.modules else 'CLEAN')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, proc.stderr
    assert "CLEAN" in proc.stdout, "导入 ui_ops.ocr 不应把 ddddocr 拉进来"


def test_captcha_available_is_a_real_probe():
    """`captcha_available()` 如实反映本机状态（**不导入**，避免加载 onnx）。"""
    value = captcha_available()
    assert isinstance(value, bool)
    # 与本机实际情况一致：本机装了 ddddocr（pyproject 依赖）
    import importlib.util

    expected = importlib.util.find_spec("ddddocr") is not None
    assert value is expected


# ══════════════════════════════════════════════════════════════════════════
# 二、真识别（不 mock）
# ══════════════════════════════════════════════════════════════════════════
needs_ocr = pytest.mark.skipif(not captcha_available(), reason="本机没装 ddddocr（可选依赖）")


@needs_ocr
def test_recognize_real_image_returns_text():
    """真实识别：画一张图，ddddocr 应读出**非空文本**。

    **不 mock 识别器**：mock 掉它就等于只测了「我调用了它」，
    而这条链的价值恰恰在「它真的读得出东西」。

    ⚠️ **刻意不断言"读得对"**。实测：Pillow 默认字体（无抗锯齿、字号很小）
    渲染的 ``"1234"`` 被读成了 ``'va4'`` —— 那是**图片质量**问题，不是接线问题。
    把断言写成 ``text == "1234"`` 会把这条用例变成「测 ddddocr 的准确率」：
    它会在无关的升级后随机变红，而红的时候你分不清是接线坏了还是模型变差了。

    真实验证码（有抗锯齿、字号适中、可能有干扰线）的识别率由
    ``Scope.read_captcha`` 的**重试**兜底 —— 那才是工程上的解法。
    """
    captcha = Captcha()
    text = captcha.recognize(_make_captcha_image("1234"))
    assert text, "真实图片应读出非空文本（内容是空的说明识别链断了）"
    assert len(text) >= 2, f"结果过短，可能是接线问题：{text!r}"


@needs_ocr
def test_charset_filters_the_result():
    """`charset` 过滤：限定纯数字时，结果里不该出现字母。"""
    captcha = Captcha(charset="0123456789")
    text = captcha.recognize(_make_captcha_image("8421"))
    assert all(ch.isdigit() for ch in text), f"限定纯数字后不该有字母：{text!r}"


def test_filter_is_pure_and_predictable():
    """过滤是**纯函数行为**：只删不允许的字符，不修正、不补全（不需要 OCR）。"""
    captcha = Captcha(charset="0123456789")
    assert captcha._filter("1a2b3") == "123"
    # 不指定 charset 时原样返回
    assert Captcha()._filter("AbC123") == "AbC123"
    # None / 空值原样变空串
    assert Captcha()._filter(None) == ""


@needs_ocr
def test_recognize_accepts_a_file_path(tmp_path):
    """`recognize` 既收字节也收路径（使用方常从磁盘拿样本）。"""
    path = tmp_path / "captcha.png"
    path.write_bytes(_make_captcha_image("5678"))
    text = Captcha().recognize(path)
    assert text, "从文件读取也应识别出内容"


def test_recognize_rejects_a_missing_file(tmp_path):
    """路径不存在时给出可读报错，而不是让 Pillow 抛难懂的异常。"""
    with pytest.raises(ConfigError) as info:
        Captcha().recognize(tmp_path / "不存在.png")
    assert "不存在" in str(info.value) or "图片不存在" in str(info.value)


def test_recognize_rejects_a_wrong_type():
    """类型不对时在**调用点**报错。"""
    with pytest.raises(ConfigError) as info:
        Captcha().recognize(12345)  # type: ignore[arg-type]
    assert "bytes" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 三、滑块（不依赖真图：验证返回约定）
# ══════════════════════════════════════════════════════════════════════════
def test_slide_result_extraction_follows_engine_convention():
    """`_extract_x` 按引擎约定取 `target[0]`；结构不符时返回 `-1`（不抛）。"""
    assert Captcha._extract_x({"target": [37, 10, 40, 40]}) == 37
    # 引擎「没找到」时结构可能不同 —— 统一按 -1 处理，让调用方用 x < 0 判断
    assert Captcha._extract_x({}) == -1
    assert Captcha._extract_x(None) == -1
    assert Captcha._extract_x({"target": "垃圾"}) == -1


# ══════════════════════════════════════════════════════════════════════════
# 三·五、失败路径（**必须用替身精确驱动**）
# ══════════════════════════════════════════════════════════════════════════
# 为什么这两条离不开替身：真 ddddocr 在本机**总能识别出内容**，
# 因此「识别出空串要重试」与「没装依赖要报 ConfigError」这两条路径
# 在真实环境里**永远不会被走到**——破坏性验证实测到它们抓不住（两项破坏全绿）。
# 这正是本项目那条既有纪律的实例：**替身不是用来替代真实测试的，
# 而是用来走到真实环境走不到的路径**。

class _ScriptedCaptcha:
    """按脚本返回识别结果的替身（`recognize` 依次返回 `script` 里的值）。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def recognize(self, image):  # noqa: ANN001, ANN201
        self.calls += 1
        # 用完后一直返回最后一个，便于断言「调用了几次」
        index = min(self.calls - 1, len(self.script) - 1)
        return self.script[index]


def test_read_captcha_retries_when_result_is_empty():
    """**识别出空串时必须重试**（这是 `attempts` 存在的理由）。

    用替身精确构造「前两次空、第三次有值」，断言：
    ① 最终拿到了值；② **真的重试了 3 次**（不是只试一次就放弃）。
    """
    from ui_ops.scope.captcha import CaptchaMixin

    class _Stub(CaptchaMixin):
        def _capture_element(self, element, *, attempt=0):  # noqa: ANN001, ANN201
            return b"fake-png"

    stub = _Stub()
    scripted = _ScriptedCaptcha(["", "", "4821"])

    text = stub.read_captcha(object(), captcha=scripted)

    assert text == "4821", f"应在第三次拿到值，实际 {text!r}"
    assert scripted.calls == 3, f"应重试到第 3 次，实际调用 {scripted.calls} 次"


def test_read_captcha_raises_after_exhausting_attempts():
    """**尝试用尽后必须报错，而不是返回空串**。

    返回空串会让调用方把「空」填进输入框，然后在很远的地方失败——
    这条断言守的正是那个失效模式。
    """
    from ui_ops.scope.captcha import CaptchaMixin

    class _Stub(CaptchaMixin):
        def _capture_element(self, element, *, attempt=0):  # noqa: ANN001, ANN201
            return b"fake-png"

    scripted = _ScriptedCaptcha(["", ""])

    with pytest.raises(ConfigError) as info:
        _Stub().read_captcha(object(), captcha=scripted, attempts=2)

    message = str(info.value)
    assert "识别失败" in message
    assert "2 次" in message, f"应说清试了几次：{message[:200]}"
    assert scripted.calls == 2, f"应当恰好尝试 attempts 次，实际 {scripted.calls}"


def test_missing_dependency_raises_configerror_not_importerror():
    """**没装 ddddocr 时要抛 `ConfigError` 并给出安装命令**，不是原始 `ImportError`。

    用替身把 `_engine()` 的依赖探测打成「不可用」，精确走到那条报错路径
    （本机装着 ddddocr，真实环境走不到它）。
    """
    from ui_ops import ocr as ocr_module

    original = ocr_module.captcha_available
    ocr_module.captcha_available = lambda: False  # type: ignore[assignment]
    try:
        with pytest.raises(ConfigError) as info:
            Captcha().recognize(b"fake")
    finally:
        ocr_module.captcha_available = original  # type: ignore[assignment]

    message = str(info.value)
    assert "ddddocr" in message, "应点名缺哪个包"
    # 报错必须**可照着修**：给出确切的安装命令
    assert "uv pip install" in message, f"应给出安装命令：{message[:250]}"
    # 且说明它与框架解耦（不装也能用其它功能）
    assert "解耦" in message or "其它" in message


def test_config_error_is_not_retried():
    """配置类错误（没装依赖）**不该重试**——重试解决不了，只浪费时间。"""
    from ui_ops import ocr as ocr_module
    from ui_ops.scope.captcha import CaptchaMixin

    class _Stub(CaptchaMixin):
        def _capture_element(self, element, *, attempt=0):  # noqa: ANN001, ANN201
            return b"fake-png"

    original = ocr_module.captcha_available
    ocr_module.captcha_available = lambda: False  # type: ignore[assignment]
    try:
        with pytest.raises(ConfigError) as info:
            _Stub().read_captcha(object(), attempts=5)
    finally:
        ocr_module.captcha_available = original  # type: ignore[assignment]

    assert "重试无意义" in str(info.value), (
        f"配置问题应说明不再重试：{str(info.value)[:200]}"
    )


# ══════════════════════════════════════════════════════════════════════════
# 四、Scope 接缝：参数校验与冲突（不需要真浏览器）
# ══════════════════════════════════════════════════════════════════════════
def test_charset_conflicts_with_a_reused_instance():
    """`read_captcha(charset=...)` 与传入的实例冲突时必须报错。

    两个地方都能指定 charset 会让人以为「这里生效」——实际 `Captcha` 在构造时
    就定死了它。**宁可变红也不静默忽略**（与 `where(visible=)` 同一条纪律）。
    """
    from ui_ops.scope.captcha import CaptchaMixin

    class _Stub(CaptchaMixin):
        pass

    with pytest.raises(ConfigError) as info:
        _Stub().read_captcha(
            object(), charset="0123456789", captcha=Captcha(charset="abc")
        )
    assert "冲突" in str(info.value)


def test_attempts_must_be_positive():
    """`attempts < 1` 在调用点报错，而不是悄悄一次都不试。"""
    from ui_ops.scope.captcha import CaptchaMixin

    class _Stub(CaptchaMixin):
        pass

    with pytest.raises(ConfigError) as info:
        _Stub().read_captcha(object(), attempts=0)
    assert "attempts" in str(info.value)


def test_element_without_box_gives_a_readable_error():
    """元素没有 `box`（不可见/未渲染）时，报错要说清怎么补救。"""
    from ui_ops.scope.captcha import CaptchaMixin

    class _NoBox:
        box = None

    class _Stub(CaptchaMixin):
        pass

    with pytest.raises(ConfigError) as info:
        _Stub()._capture_element(_NoBox())
    assert "box" in str(info.value)
    assert "可见" in str(info.value), "应提示先等元素可见"


def test_zero_sized_element_gives_a_readable_error():
    """尺寸为 0 时单独报错（截图会得到一张空图，识别必然失败）。"""
    from ui_ops.scope.captcha import CaptchaMixin

    class _ZeroBox:
        box = {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}

    class _Stub(CaptchaMixin):
        pass

    with pytest.raises(ConfigError) as info:
        _Stub()._capture_element(_ZeroBox())
    assert "尺寸为 0" in str(info.value)


def test_solve_captcha_docstring_keeps_submit_out_of_retry():
    """★ docstring 示例契约：``submit`` 不进 ``retry``（非幂等动作禁令）。

    旧示例把 ``submit=ok`` 一起包进 ``scope.retry``——照抄示例就会重复提交
    （可能触发风控或锁定账号），与 `scope/waits.py` 的非幂等禁令直接冲突。
    这条测试守护示例本身：retry 只包幂等的「识别 + 填入」，提交点一次、判错用 settle。
    """
    from ui_ops.scope.captcha import CaptchaMixin

    doc = CaptchaMixin.solve_captcha.__doc__ or ""

    assert "submit=ok" not in doc, "示例不得再把提交按钮包进 retry"
    assert "幂等" in doc, "示例应说明 retry 只包幂等的 solve+fill"
    assert "settle" in doc, "错误提示的判定应交给 settle（点一次 + 等收敛）"
    assert "非幂等" in doc, "应写明 submit 为什么不能进 retry"


# ══════════════════════════════════════════════════════════════════════════
# 五、真实浏览器：截图链 + 填入（需要真页面）
# ══════════════════════════════════════════════════════════════════════════
def test_read_captcha_from_a_real_page(scope):
    """端到端：真页面上画一张验证码 → 截图 → 识别 → 非空。

    夹具 `captcha.html` 把 `"7362"` 画在 canvas 上（**不引外部图片**，
    避免测试依赖网络或二进制资源）。
    """
    if not captcha_available():
        pytest.skip("本机没装 ddddocr（可选依赖）")

    from ui_ops import L, View

    class CaptchaView(View):
        route = "/captcha.html"
        image = L.css("#captcha-img").desc("验证码图")
        box = L.css("#captcha-input").desc("验证码输入框")
        submit = L.css("#captcha-submit").desc("提交按钮")

    view = scope.goto(CaptchaView)
    text = scope.read_captcha(view.image)
    assert text, "真页面上应读出非空验证码——链路的每一环都该通"
    # 同上：不断言等于 "7362"（那会变成准确率测试）。但 canvas 用的是
    # monospace 28px，比 Pillow 默认字体清晰得多，因此这里可以要求「至少两个字符」。
    assert len(text) >= 2, f"识别结果过短：{text!r}"


def test_solve_captcha_fills_the_input(scope):
    """`solve_captcha` 把识别结果**真的填进输入框**，并返回同一文本。"""
    if not captcha_available():
        pytest.skip("本机没装 ddddocr（可选依赖）")

    from ui_ops import L, View

    class CaptchaView(View):
        route = "/captcha.html"
        image = L.css("#captcha-img").desc("验证码图")
        box = L.css("#captcha-input").desc("验证码输入框")
        submit = L.css("#captcha-submit").desc("提交按钮")

    view = scope.goto(CaptchaView)
    text = scope.solve_captcha(view.image, view.box, submit=view.submit)
    assert text, "应返回非空文本"
    # 输入框里应当是同一个文本（证明 fill 真的发生了）
    assert view.box.value.strip() == text.strip(), (
        f"输入框内容应与返回值一致，实际 {view.box.value!r} != {text!r}"
    )
    # 提交按钮被点击（夹具把点击次数写进 #submit-count）
    assert view.submit.attribute("data-clicked") == "1", "给了 submit 就应点一下"
