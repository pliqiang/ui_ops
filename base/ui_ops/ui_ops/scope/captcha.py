"""``Scope`` 的验证码职责（mixin）：截图 → 识别 → 填入。

**为什么单独一块**：验证码是「页面上的一个区域，我要读出它写了什么」——
它天然是**页面级**动作（要截图、要知道当前页），因此属于 ``scope``；
而**识别算法**与页面无关，放在中立叶子 :mod:`ui_ops.ocr`。
本模块只做**粘合**：取图 → 交给识别器 → 把结果填进目标元素。

**它不做风控对抗**（极验 / 阿里 / 腾讯 / Turnstile 那类 JS 逆向）：见
:mod:`ui_ops.ocr` 的边界说明。本模块的三件事都是图像层面的：
截图、识别、填入。

**重试策略在本模块**，而**是否重试由调用方决定**：

* :meth:`read_captcha` 默认重试（识别空串时换一张图重试）——
  因为「识别不出」是**已知会发生**的（字符型识别率不是 100%），
  重试比追求单次准确率实用；
* :meth:`solve_captcha` 同样默认重试，但它**不判断登录是否成功**——
  那需要业务知识（登录失败的标志是什么），属于用例层。
  它只保证「填进去的是一个非空的识别结果」。

**本模块的契约**：宿主类必须提供 :attr:`page`（当前页句柄）。本模块
**不定义** ``__init__``、不持有实例状态。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional, TypeVar

from ..errors import ConfigError
from ..ocr import Captcha

if TYPE_CHECKING:  # 仅静态分析可见：只出现在宿主契约声明里，运行期不需要
    from ..engine.page import PageHandle

#: 「返回 self」的写法（为什么不用 ``typing.Self`` / ``typing_extensions``：见 :mod:`ui_ops.scope.nav`）。
_M = TypeVar("_M", bound="CaptchaMixin")

#: 默认重试次数。取 3 的理由：字符型验证码单次识别率通常在 80% 上下，
#: 三次全错的概率约 1%（0.2³），再往上加收益递减而耗时线性增长。
DEFAULT_ATTEMPTS = 3


class CaptchaMixin:
    """验证码：读出来、填进去（**图像识别，不对抗风控**）。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        @property
        def page(self) -> PageHandle: ...

    # ── 读 ──────────────────────────────────────────────────────────────────
    def read_captcha(
        self,
        element: Any,
        *,
        charset: Optional[str] = None,
        attempts: int = DEFAULT_ATTEMPTS,
        captcha: Optional[Captcha] = None,
    ) -> str:
        """截取 ``element``（验证码图片元素）并识别出文本。

        :param element: 验证码图片的 ``Element``
        :param charset: 限定字符集（如 ``"0123456789"`` 表示纯数字）；``None`` = 不限
        :param attempts: 最多尝试几次（每次重截一张图）。识别出空串即重试——
            极少数情况下是渲染没完成，重截一张就好了
        :param captcha: 复用已有的 :class:`~ui_ops.ocr.Captcha` 实例。
            不传则每次构造（**会重新加载 onnx 模型，慢**）——
            一条用例里读多次验证码时，请显式传一个实例
        :returns: 识别出的文本（**保证非空**，否则抛错——见下）
        :raises ConfigError: 没装 ddddocr（消息给出安装命令）；或 ``attempts`` 次后仍识别不出；
            或元素没有尺寸（拿不到截图区域）

        **为什么识别不出要抛错而不是返回空串**：调用方几乎总是要把结果填进输入框。
        返回空串会让它把「空」填进去，然后在**很远的地方**失败（如「登录失败」），
        排查方向完全被带偏。这里宁可当场报错，消息里说清「重试了几次、是识别问题」。
        """
        recognizer = captcha or Captcha(charset=charset)
        if captcha is not None and charset is not None:
            # 复用的实例带着自己的 charset；再传一个会让人以为这里生效
            raise ConfigError(
                "read_captcha 的 charset 与传入的 captcha 实例冲突："
                "charset 在 Captcha 构造时确定，请只在一处指定"
            )
        if attempts < 1:
            raise ConfigError(f"attempts 至少为 1，收到 {attempts}")

        last_error = ""
        for index in range(attempts):
            image = self._capture_element(element, attempt=index)
            try:
                text = recognizer.recognize(image)
            except ConfigError as err:
                # 没装 ddddocr 这类**配置问题**不该重试——重试解决不了，只浪费时间
                raise ConfigError(f"{err}\n（这是配置问题，重试无意义，因此不再重试）") from err
            if text:
                return text
            last_error = f"第 {index + 1} 次识别结果为空"
        raise ConfigError(
            f"验证码识别失败：{attempts} 次尝试都没能读出内容（{last_error}）。\n"
            f"  可能原因：图片还没渲染完 / 该验证码不是字符型（如滑块、点选）/ 模型不认识这种字体。\n"
            f"  若是滑块类，请用 ui_ops.ocr.Captcha 的 slide_* 方法；"
            f"若是点选/风控类（极验、阿里、腾讯），框架**不提供**，需在业务层自行接入。"
        )

    # ── 读 + 填 ─────────────────────────────────────────────────────────────
    def solve_captcha(
        self,
        image_element: Any,
        input_element: Any,
        *,
        submit: Any = None,
        charset: Optional[str] = None,
        attempts: int = DEFAULT_ATTEMPTS,
        captcha: Optional[Captcha] = None,
    ) -> str:
        """读出验证码并填入输入框（可选自动提交），返回填入的文本。

        :param image_element: 验证码图片的 ``Element``
        :param input_element: 验证码输入框的 ``Element``
        :param submit: 可选的提交按钮 ``Element``；给了就点一下
        :param charset: 限定字符集
        :param attempts: 识别尝试次数（录入 :meth:`read_captcha`）
        :param captcha: 复用已有的 :class:`~ui_ops.ocr.Captcha` 实例
        :returns: 填入的文本（非空）

        ⚠️ **它不判断验证码是否正确**——那需要业务知识（「验证码错误」的提示是哪一条），
        属于用例层。要「错了就换一张重来」，结构必须是：``retry`` 只包**不含提交的
        solve+fill**（识别与填入都是**幂等**动作——重截一张图、重填一次输入框都安全）；
        提交按钮在 ``retry`` 之外**只点一次**；错误提示用 ``settle`` 等它收敛::

            view = scope.goto(LoginPage)     # 页面对象上声明了 img / box / ok / error

            scope.retry(
                lambda: scope.solve_captcha(view.img, view.box),  # 只包幂等的「识别 + 填入」
                until=lambda: view.box.value != "",               # 填入了非空识别结果
                attempts=3,
                desc="识别验证码并填入输入框",
            )
            view.ok.click()                       # 提交在 retry 外**只点一次**
            scope.settle(
                lambda: view.error.is_hidden(),   # 瞬时判定；轮询是 settle 的事
                desc="提交后无「验证码错误」提示",
            )
            # settle 超时 → 由用例层决定回到第一行再来一轮；submit 绝不进 retry。

        **为什么 submit 不能包进 ``retry``**：重试 = 重复执行，而提交是**非幂等**动作
        （重复提交可能触发风控或锁定账号）——与 :meth:`~ui_ops.scope.waits.WaitsMixin.retry`
        的非幂等禁令（登录 / 提交 / 支付 / 删除一律不进 retry，见 ``idle`` 的反例一节）
        同一条纪律。旧版示例曾把提交按钮一起塞进 retry，照抄就会重复提交。

        **为什么把重试留给调用方而不是内建**：框架不知道「怎么判断失败」。
        内建一个「猜」的判据（如「URL 变了就算成功」）会在不同站点上给出错误答案，
        那正是本框架一直在消除的那类静默失效。
        """
        text = self.read_captcha(
            image_element,
            charset=charset,
            attempts=attempts,
            captcha=captcha,
        )
        input_element.fill(text)
        if submit is not None:
            submit.click()
        return text

    # ── 内部：截取元素区域 ──────────────────────────────────────────────────
    def _capture_element(self, element: Any, *, attempt: int = 0) -> bytes:
        """把 ``element`` 的可见区域截图成 PNG 字节。

        走元素的 ``box``（包围盒）+ 页面级 ``screenshot(clip=...)``：
        **不调用引擎的 ``locator.screenshot()``**，因为那要经过 adapter 的交互原语，
        而本模块只需要「一块像素」，不需要动作语义（也就不会触发 auto-wait 的重试逻辑）。
        """
        box = getattr(element, "box", None)
        if box is None:
            raise ConfigError(
                "验证码元素没有 box（拿不到包围盒）——它可能不可见或尚未渲染。\n"
                "  可先用 view.xxx.wait_until_visible() 等它出现，再读验证码。"
            )
        try:
            rect = {"x": float(box["x"]), "y": float(box["y"]),
                    "width": float(box["width"]), "height": float(box["height"])}
        except Exception as err:  # noqa: BLE001 - 形状不对时给出可读报错
            raise ConfigError(f"验证码元素的 box 形状异常：{box!r}") from err
        if rect["width"] <= 0 or rect["height"] <= 0:
            raise ConfigError(
                f"验证码元素的尺寸为 0（{rect['width']}×{rect['height']}）——它还没渲染出来。"
            )
        shot = self.page.screenshot(full_page=False, clip=rect)
        if not isinstance(shot, (bytes, bytearray)):
            raise ConfigError(f"截图应返回字节，实际 {type(shot).__name__}")
        return bytes(shot)
