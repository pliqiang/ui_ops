"""验证码识别接缝（**可选依赖 + 延迟导入**，中立叶子模块）。

## 这个模块是什么、不是什么

**是什么**：把「一张图片字节 → 一段文本」这件事做成框架的一等能力，
让使用方不必自己 `import ddddocr`、自己处理 Pillow 兼容补丁、自己写重试。

**不是什么**：它**不做**风控对抗。没有 JS 逆向、没有轨迹模拟、没有指纹伪装。
只做**字符型/滑块型的图像识别**——即「图片就在那儿，读出它写了什么」。
理由见下。

## 为什么放顶层而不是 scope/ 或 adapter/

与 :mod:`ui_ops.units` / :mod:`ui_ops.polling` 同一处置：它**不 import 任何
ui_ops 内部模块**，因此是**中立叶子**——谁都能依赖它而不形成环，
也不需要进 ``test_architecture.py`` 的 ``LAYER_DEPENDENCIES`` 表。

（它不是 adapter 的职责：adapter 是「与引擎对话」的那一层，而 OCR 与引擎无关；
也不是 scope 的职责：scope 是「当前页是谁」的权威，不该长识别能力。）

## 可选依赖：延迟导入，且**没装时给出可照做的报错**

**当前的实际声明状态（要如实说）**：``ddddocr==1.0.6`` 写在
``pyproject.toml`` 的 **[project] dependencies**（主依赖）里，
因此从**安装**角度看它并非可选——``captcha_available()`` 在本仓库环境里恒为 ``True``。

那为什么代码仍按「可选」写（延迟导入 + 探测 + 说清安装命令）？两个理由：

1. **延迟导入本身就有独立价值**：``ddddocr`` 顶层导入会连带加载 **onnxruntime**
   （实测数百毫秒 + 常驻内存）。而绝大多数用例**用不到验证码**——
   让它们为此付代价不公平。这与 ``engine/backend.py`` 对 ``cloakbrowser``
   的处置是同一条思路：**把代价推迟到真的要用那一刻**；
2. **它让「把 ddddocr 移出主依赖」成为一次纯配置改动**：哪天决定不再默认装它，
   代码侧**一行都不用改**——``captcha_available()`` 会开始返回 ``False``，
   报错路径已经写好并验证过。

> ⚠️ 因此**不要**把 ``captcha_available() == True`` 当成「依赖已正确声明」的证据；
> 它反映的是**本机能不能 import 到**。声明在 ``pyproject.toml``，两者是不同的事。

## 能做什么、不能做什么（诚实边界）

============  ==================================================
能做           说明
============  ==================================================
字符型验证码    英文数字混合（``ddddocr.classification``）
中文验证码      同上（``ddddocr`` 内置中文模型）
滑块缺口        边缘匹配（``slide_match``）/ 图像差异（``slide_comparison``）
============  ==================================================

============  ==================================================
**不能做**      为什么
============  ==================================================
极验 / 阿里 /    那是**风控对抗**（JS 逆向 + 轨迹模拟 + 指纹），
腾讯 / Cloudflare  不是图像识别问题。这类方案的生命周期以月计，
reCAPTCHA       且会把「与业务无关的框架」绑死在一条会腐坏的依赖上。
                **框架明确不提供**——使用方要自己接，且应放在业务层。
============  ==================================================

这条边界是刻意的：本框架的既有纪律是「引擎依赖收口」「无模块级可变全局」，
再引入一个**必然腐坏**的对抗性依赖与之冲突。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple, Union

from .errors import ConfigError

__all__ = ["Captcha", "captcha_available"]

#: ddddocr 的发行版名（报错信息里要给出确切的安装命令）
_PACKAGE = "ddddocr"


def captcha_available() -> bool:
    """本机是否装了可用的 OCR 后端（**不导入它**，只判断能否找到）。

    :returns: ``True`` 表示 :class:`Captcha` 的字符识别可用。

    实现用 ``importlib.util.find_spec`` 而不是 ``import``：探测**不该有副作用**
    （导入 ddddocr 会真的加载 onnxruntime，那是百毫秒级且会占用内存）。
    """
    try:
        import importlib.util

        return importlib.util.find_spec(_PACKAGE) is not None
    except Exception:  # noqa: BLE001 - 探测失败就当不可用，不抛
        return False


def _patch_pillow_antialias() -> None:
    """兼容补丁：Pillow 10.0+ 移除了 ``Image.ANTIALIAS``，而 ddddocr 会用它。

    ``shared_utils/ocr/captcha_ocr.py`` 里已有同样的补丁——这里**重写一遍而不是
    导入它**：``ui_ops`` 是 ``base`` 层的独立包，**不得依赖 ``shared_utils``**
    （架构约束：base 层各包互不依赖，各自由 ``test_architecture.py`` 的
    「新包自足」类规则守护）。三行代码重复一次，换掉一条跨包依赖，值得。
    """
    try:
        from PIL import Image

        if not hasattr(Image, "ANTIALIAS"):  # pragma: no cover - 取决于 Pillow 版本
            Image.ANTIALIAS = Image.Resampling.LANCZOS  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - Pillow 缺失或形态变化时交给 ddddocr 自己报
        pass


class Captcha:
    """验证码识别器（**一个类，按需构造，不持有可变全局**）。

    用**实例**而不是模块级单例：``ddddocr.DdddOcr()`` 的构造要加载 onnx 模型
    （实测数百毫秒），因此值得复用；但复用必须是**显式**的——使用方持有一个实例，
    而不是让框架偷偷维护一个模块级缓存（那会违反「无模块级可变全局」）。

    :param show_ad: 是否让 ddddocr 打印它自己的推广信息（默认关闭）
    :param charset: 限定字符集（如 ``"0123456789"`` 表示纯数字验证码）；
        ``None`` = 不限，交给模型

    .. code-block:: python

        captcha = Captcha()                    # 构造要加载模型，别每条用例都建
        text = captcha.recognize(png_bytes)    # 字符型
        x = captcha.slide_gap(bg_bytes, slider_bytes)   # 滑块缺口横坐标
    """

    def __init__(self, *, show_ad: bool = False, charset: Optional[str] = None) -> None:
        self._show_ad = bool(show_ad)
        self._charset = charset
        self._ocr: Any = None  # 懒构造：真正第一次识别时才加载模型

    # ── 内部：懒构造 ddddocr 对象 ───────────────────────────────────────────
    def _engine(self) -> Any:
        """拿到（并缓存）ddddocr 的识别对象；未安装时给出**可照着修**的报错。"""
        if self._ocr is not None:
            return self._ocr
        if not captcha_available():
            raise ConfigError(
                f"验证码识别需要可选依赖 {_PACKAGE}，本机没装。\n"
                f"  安装：uv pip install --python .venv\\Scripts\\python.exe {_PACKAGE}\n"
                f"  （它与框架解耦：不装也能用其它全部功能，只是 Captcha 不可用）"
            )
        _patch_pillow_antialias()
        try:
            import ddddocr
        except Exception as err:  # noqa: BLE001 - onnxruntime DLL 缺失是常见原因
            raise ConfigError(
                f"{_PACKAGE} 已安装但导入失败（常见原因：onnxruntime 的 DLL 缺失）：{err}"
            ) from err
        try:
            self._ocr = ddddocr.DdddOcr(show_ad=self._show_ad)
        except TypeError:
            # 老版本没有 show_ad 参数——降级构造，不让一个装饰性参数挡住功能
            self._ocr = ddddocr.DdddOcr()
        return self._ocr

    # ── 字符型 ──────────────────────────────────────────────────────────────
    def recognize(self, image: Union[bytes, bytearray, str, Path]) -> str:
        """识别**字符型**验证码（英文数字或中文）。

        :param image: 图片字节，或图片文件路径
        :returns: 识别出的文本（已按 ``charset`` 过滤，可能为空串）
        :raises ConfigError: 没装 ddddocr，或识别过程抛错

        **结果可能是空串**：识别不出时 ddddocr 返回 ``""`` 而不抛异常。
        本方法**如实返回空串**，让调用方决定重试——框架不替它猜一个值
        （猜一个错误的验证码会得到「登录失败」这种远离原因的报错）。
        """
        data = self._as_bytes(image)
        engine = self._engine()
        try:
            raw = engine.classification(data)
        except Exception as err:  # noqa: BLE001 - 统一翻译成框架异常
            raise ConfigError(f"验证码识别失败：{err}") from err
        return self._filter(raw)

    # ── 滑块型 ──────────────────────────────────────────────────────────────
    def slide_gap(self, background: Union[bytes, bytearray, str, Path],
                  slider: Union[bytes, bytearray, str, Path]) -> int:
        """滑块验证码的**缺口横坐标**（左边缘像素）。

        :param background: 带缺口的背景图
        :param slider: 滑块小图
        :returns: 缺口左边缘的 x 像素；``-1`` 表示没找到（引擎的约定）
        :raises ConfigError: 没装 ddddocr，或识别过程抛错

        用 ``slide_match``（边缘匹配）。要不要再减去滑块自身的宽度、
        怎么换算成拖拽距离，**随目标站点而异**——那是使用方的事，
        本方法只给出图像层面的缺口位置。
        """
        bg = self._as_bytes(background)
        fg = self._as_bytes(slider)
        engine = self._engine()
        try:
            result = engine.slide_match(fg, bg, simple_target=True)
        except Exception as err:  # noqa: BLE001
            raise ConfigError(f"滑块缺口识别失败：{err}") from err
        return self._extract_x(result)

    def slide_gap_by_comparison(self, full: Union[bytes, bytearray, str, Path],
                                gap: Union[bytes, bytearray, str, Path]) -> int:
        """滑块缺口的另一种算法：**两张完整图求差异**（``slide_comparison``）。

        :param full: 无缺口的完整背景图
        :param gap: 有缺口的背景图
        :returns: 缺口左边缘的 x 像素；``-1`` 表示没找到

        与 :meth:`slide_gap` 的分工：前者适用于「给了背景图 + 滑块小图」，
        后者适用于「给了有缺口与无缺口两张背景图」。两种形态都常见，
        因此都提供——**但不合并成一个方法**，因为输入形状根本不同。
        """
        a = self._as_bytes(full)
        b = self._as_bytes(gap)
        engine = self._engine()
        try:
            result = engine.slide_comparison(a, b)
        except Exception as err:  # noqa: BLE001
            raise ConfigError(f"滑块缺口比对失败：{err}") from err
        return self._extract_x(result)

    # ── 内部工具 ────────────────────────────────────────────────────────────
    @staticmethod
    def _as_bytes(image: Union[bytes, bytearray, str, Path]) -> bytes:
        """统一成字节；路径则读文件。"""
        if isinstance(image, (bytes, bytearray)):
            return bytes(image)
        if isinstance(image, (str, Path)):
            path = Path(image)
            if not path.is_file():
                raise ConfigError(f"验证码图片不存在：{path}")
            return path.read_bytes()
        raise ConfigError(
            f"验证码图片应是 bytes 或路径，收到 {type(image).__name__}"
        )

    def _filter(self, raw: Any) -> str:
        """按 ``charset`` 过滤识别结果（未指定 charset 时原样返回）。

        **只过滤、不修正**：不把 ``O`` 改成 ``0``、不补长度。
        猜错比留空更糟——它会让失败发生在更远的地方（如「登录失败」），
        而调用方本可以重试一次。
        """
        text = "" if raw is None else str(raw)
        if self._charset:
            allowed = set(self._charset)
            text = "".join(ch for ch in text if ch in allowed)
        return text

    @staticmethod
    def _extract_x(result: Any) -> int:
        """从 ``slide_match`` / ``slide_comparison`` 的返回值里取左边缘横坐标。

        引擎返回 ``{'target': [x, y, w, h], ...}``（``simple_target=True``）;
        取 ``target[0]``。取不到时返回 ``-1``（引擎自己的「没找到」约定），
        **不抛异常**——滑块没找到往往只是要换一张图重试，
        让调用方用 ``x < 0`` 判断即可，与 ``ddddocr`` 的既有约定一致。
        """
        try:
            target: Sequence[Any] = result["target"]
            return int(target[0])
        except Exception:  # noqa: BLE001 - 结构不符时按「没找到」处理
            return -1
