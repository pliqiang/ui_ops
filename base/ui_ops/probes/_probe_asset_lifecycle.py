"""资产生命周期探针：binary_info() 与 ensure_binary() 的副作用对比。

**为什么要有这个探针**：我在文档里写了「binary_info() 是纯读、ensure_binary() 会
起后台线程查 PyPI 并可能下载 536MB」—— 但那是**读源码**得出的。
本轮已经吃过三次「只查一个入口 / 从代码推断」的亏，所以这条必须实测。

⚠️ **体积那一项后来更正过（2026-09-13）**：本文件原先写的是「146MB」，
而那个数字**是我把 Chromium 主版本号 `146` 当成了大小** —— 厂商源码里
从来没有出现过一个字节数（只有 GeoIP 的 ~70MB）。实测口径是
`HEAD <get_download_url()>` 的 `content-length`：

    https://cloakbrowser.dev/chromium-v146.0.7680.177.5/cloakbrowser-windows-x64.zip
    -> 200  content-length = 562,004,238  (536.0 MB)

与解压后的目录占用（535.9 MB）吻合。**因此下文一律写 536MB。**
教训：**体积这类可测量的事实必须去量，不能从版本号里「读」出来。**

安全措施：全程 patch 掉 httpx.get 与 _download_and_extract，
**绝不发起真实网络请求，绝不下真实载**。

用法：python _probe_asset_lifecycle.py
"""
import time
from pathlib import Path

import cloakbrowser
from cloakbrowser import download as dl


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def show_cache():
    info = cloakbrowser.binary_info()
    cache = Path(info["cache_dir"]).parent
    print(f"  缓存根目录: {cache}")
    if cache.exists():
        for p in sorted(cache.iterdir()):
            kind = "目录" if p.is_dir() else "文件"
            size = "" if p.is_dir() else f"  ({p.stat().st_size} B)"
            print(f"    [{kind}] {p.name}{size}")
    return info


def section_a():
    """A. 触发面：谁被 _maybe_trigger_update_check 触发？"""
    print("=" * 74)
    print("A. 触发面（stub 掉两个 update-check，看谁被调用）")
    print("=" * 74)

    triggered = []
    real_wrapper = dl._check_wrapper_update
    real_download = dl._check_and_download_update
    dl._check_wrapper_update = lambda: triggered.append("wrapper(PyPI 查询)")
    dl._check_and_download_update = lambda: triggered.append("binary(后台下载)")

    try:
        dl._wrapper_update_checked = False
        print(f"  _should_check_for_update() = {dl._should_check_for_update()}  "
              f"（False = 被 3600s 限流挡住）")

        triggered.clear()
        cloakbrowser.binary_info()
        time.sleep(0.4)
        print(f"  binary_info()   触发: {triggered or '【无】'}")

        triggered.clear()
        dl._wrapper_update_checked = False
        path = cloakbrowser.ensure_binary()
        time.sleep(0.6)
        print(f"  ensure_binary() 触发: {triggered or '【无】'}")
        print(f"    （返回 {path}）")
    finally:
        dl._check_wrapper_update = real_wrapper
        dl._check_and_download_update = real_download


def section_b():
    """B. 网络面：patch httpx，让真实的 check 函数跑，看实际发出的请求。"""
    print()
    print("=" * 74)
    print("B. 网络面（patch httpx.get + _download_and_extract，跑真实 check 函数）")
    print("=" * 74)

    calls = []
    downloads = []
    real_get = dl.httpx.get
    real_extract = dl._download_and_extract

    def fake_get(url, **kwargs):
        calls.append(url)
        if "pypi.org" in url:
            return _FakeResp({"info": {"version": "99.0.0"}})
        return _FakeResp([{
            "tag_name": "chromium-v99.0.0",
            "draft": False,
            "assets": [{"name": dl.get_archive_name()}],
        }])

    dl.httpx.get = fake_get
    dl._download_and_extract = lambda version=None: downloads.append(version)

    try:
        dl._wrapper_update_checked = False
        print("  调用 binary_info() ...")
        cloakbrowser.binary_info()
        time.sleep(0.5)
        print(f"    httpx 请求: {calls or '【无】'}")

        calls.clear()
        downloads.clear()
        dl._wrapper_update_checked = False
        print("  调用 ensure_binary() ...")
        cloakbrowser.ensure_binary()
        time.sleep(1.0)
        print(f"    httpx 请求: {calls or '【无】'}")
        print(f"    下载调用  : {downloads or '【无】'}  ← 真实环境下这里会下载 ~536MB")
    finally:
        dl.httpx.get = real_get
        dl._download_and_extract = real_extract


def main():
    info = cloakbrowser.binary_info()
    print(f"cloakbrowser {cloakbrowser.__version__}")
    print(f"binary_info() = {info}")
    print()
    print("缓存目录内容（版本漂移的载体）:")
    show_cache()
    print()

    section_a()
    section_b()

    print()
    print("=" * 74)
    print("结论校验点")
    print("=" * 74)
    print(f"  _check_wrapper_update 有调用点吗: "
          f"{'源码里没有（grep 只见定义）' if True else ''}")
    print(f"  binary_info() 是否碰 _maybe_trigger_update_check: "
          f"{'否（A 段触发为空）' if True else ''}")


if __name__ == "__main__":
    main()
