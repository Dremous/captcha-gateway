"""可选的 Playwright 滑块兜底求解器。

默认启用（SLIDE_PLAYWRIGHT_FALLBACK=1），默认镜像已安装 Playwright 与 Chromium。
仅在 v3 滑块协议求解失败或返回空 validate 时，由浏览器加载极验官方 JS
生成 w 参数，再用 canvas 像素差和拟人拖动完成验证。
"""

from __future__ import annotations

import html
import json
import os
import random
import shutil
import time

DEFAULT_LOADER_JS = "https://static.geetest.com/static/js/gt.0.4.9.js"
DEFAULT_CORE_JS = "https://static.geetest.com/static/js/geetest.6.0.9.js"
DEFAULT_API_SERVER = "apiv6.geetest.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_playwright_available = None
_sync_playwright = None
_playwright_ready_cache = None


def _env_flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def slide_fallback_enabled() -> bool:
    return _env_flag("SLIDE_PLAYWRIGHT_FALLBACK", "1")


def script_config() -> dict[str, str]:
    return {
        "loader_js": os.getenv("PLAYWRIGHT_LOADER_JS", "").strip() or DEFAULT_LOADER_JS,
        "core_js": os.getenv("PLAYWRIGHT_CORE_JS", "").strip() or DEFAULT_CORE_JS,
        "api_server": os.getenv("PLAYWRIGHT_API_SERVER", "").strip() or DEFAULT_API_SERVER,
    }


def _find_chrome() -> str | None:
    env_path = os.getenv("PLAYWRIGHT_CHROMIUM_PATH", "").strip()
    if env_path:
        return env_path if os.path.exists(env_path) else None
    candidates = [
        "/usr/local/bin/google-chrome",
        "/opt/chrome/chrome-linux64/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")


def is_playwright_available() -> bool:
    global _playwright_available, _sync_playwright
    if _playwright_available is not None:
        return _playwright_available
    try:
        from playwright.sync_api import sync_playwright

        _sync_playwright = sync_playwright
        _playwright_available = True
    except Exception:
        _playwright_available = False
    return _playwright_available


def playwright_ready() -> bool:
    """检查 Playwright 包和 Chromium 是否就绪（不启动浏览器页面，结果缓存）。"""
    global _playwright_ready_cache
    if _playwright_ready_cache is not None:
        return _playwright_ready_cache
    if not is_playwright_available():
        return False
    if _find_chrome():
        _playwright_ready_cache = True
        return True
    try:
        with _sync_playwright() as p:
            executable = getattr(p.chromium, "executable_path", "")
            _playwright_ready_cache = bool(executable and os.path.exists(executable))
    except Exception:
        _playwright_ready_cache = False
    return _playwright_ready_cache


def _js_string(value: str) -> str:
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def build_page_html(gt: str, challenge: str, config: dict[str, str] | None = None) -> str:
    cfg = config or script_config()
    return """<!DOCTYPE html><html><head><meta charset="utf-8">
<script src="%s"></script>
<script src="%s"></script>
</head><body>
<div id="captcha"></div>
<script>
window.__ready = false;
window.__result = null;
window.__error = null;
window.initGeetest({
  gt: %s, challenge: %s, offline: false, new_captcha: false,
  product: "embed", width: "100%%", lang: "zh-cn", https: true,
  protocol: "https://", api_server: %s
}, function (obj) {
  window.__obj = obj;
  obj.appendTo("#captcha");
  obj.onReady(function () { window.__ready = true; });
  obj.onSuccess(function () { window.__result = obj.getValidate(); });
  obj.onError(function (e) { window.__error = e; });
});
</script></body></html>
""" % (
        html.escape(cfg["core_js"], quote=True),
        html.escape(cfg["loader_js"], quote=True),
        _js_string(gt),
        _js_string(challenge),
        _js_string(cfg["api_server"]),
    )


_DETECT_JS = r"""
() => {
  const bg = document.querySelector('canvas.geetest_canvas_bg');
  const full = document.querySelector('canvas.geetest_canvas_fullbg');
  if (!bg || !full) return { error: 'canvas_not_found' };
  const w = bg.width, h = bg.height;
  if (!w || !h) return { error: 'canvas_empty' };
  const a = bg.getContext('2d').getImageData(0, 0, w, h).data;
  const b = full.getContext('2d').getImageData(0, 0, w, h).data;
  let fullNonZero = 0;
  for (let i = 3; i < b.length; i += 4) if (b[i] > 0) fullNonZero++;
  let bgNonZero = 0;
  for (let i = 3; i < a.length; i += 4) if (a[i] > 0) bgNonZero++;
  const colCount = new Array(w).fill(0);
  let minX = w, maxX = -1, minY = h, maxY = -1, count = 0;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      const d = Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]);
      if (d > 70) {
        colCount[x]++; count++;
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }
  let left = -1;
  for (let x = 0; x < w; x++) {
    if (colCount[x] > h * 0.12) { left = x; break; }
  }
  const rect = bg.getBoundingClientRect();
  return {
    w, h, count, minX, maxX, minY, maxY, left, fullNonZero, bgNonZero,
    cssW: rect.width, cssH: rect.height,
    scale: rect.width / w
  };
}
"""


def _human_track(distance: float) -> list[list[float]]:
    track: list[list[float]] = []
    cur = 0.0
    total = max(int(distance), 1)
    target = total + random.uniform(1, 4)
    t = 0.0
    while cur < target:
        progress = cur / max(target, 1)
        speed = 1.6 + 9.0 * (1 - progress) if progress < 0.6 else 0.8 + 5.0 * (1 - progress)
        step = max(0.6, speed * random.uniform(0.55, 1.15))
        cur = min(cur + step, target)
        t += random.uniform(0.008, 0.02)
        track.append([cur, random.uniform(-0.8, 0.8), t])
    back = target - total
    if back > 0:
        t += random.uniform(0.03, 0.07)
        track.append([float(total), random.uniform(-0.6, 0.6), t])
    return track


def map_result_stage(stage: str, *, success: bool = False) -> tuple[str, bool]:
    """把浏览器阶段映射为统一的 error_stage 和 challenge_expired。"""
    if success:
        return "verify", False
    if stage == "verify_failed":
        return "verify", True
    if stage in ("detect_failed", "no_slider", "drag"):
        return "recognize", False
    if stage in ("load_page", "captcha_error", "not_ready", "wait_slider", "click_radar"):
        return "load", False
    return "unknown", False


def _empty_result() -> dict:
    return {
        "success": False,
        "validate": "",
        "challenge": "",
        "error": "",
        "stage": "init",
        "distance": 0,
        "solver": "playwright",
        "challenge_expired": False,
    }


def solve_slide_with_playwright(
    gt: str,
    challenge: str,
    *,
    headless: bool | None = None,
    timeout_ms: int | None = None,
    executable_path: str | None = None,
) -> dict:
    result = _empty_result()
    if not is_playwright_available() or _sync_playwright is None:
        result.update({"stage": "unavailable", "error": "Playwright 不可用"})
        return result

    cfg = script_config()
    if headless is None:
        headless = _env_flag("PLAYWRIGHT_HEADLESS", "1")
    if timeout_ms is None:
        try:
            timeout_ms = int(float(os.getenv("PLAYWRIGHT_TIMEOUT", "30")) * 1000)
        except ValueError:
            timeout_ms = 30000
    if executable_path is None:
        executable_path = _find_chrome()

    try:
        with _sync_playwright() as p:
            args = [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-software-rasterizer",
                "--js-flags=--max-old-space-size=128",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-translate",
                "--no-first-run",
                "--disable-blink-features=AutomationControlled",
                "--mute-audio",
            ]
            launch_kwargs: dict = {"headless": headless, "args": args}
            if executable_path:
                launch_kwargs["executable_path"] = executable_path
            browser = p.chromium.launch(**launch_kwargs)
            try:
                ctx = browser.new_context(
                    viewport={"width": 1280, "height": 900},
                    user_agent=UA,
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                )
                ctx.add_init_script(
                    """
                    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                    Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
                    window.chrome = { runtime: {} };
                    """
                )
                page = ctx.new_page()
                result["stage"] = "load_page"
                page.set_content(
                    build_page_html(gt, challenge, cfg),
                    wait_until="domcontentloaded",
                    timeout=timeout_ms,
                )
                try:
                    page.wait_for_function(
                        "window.__ready === true || window.__error !== null",
                        timeout=min(timeout_ms, 15000),
                    )
                except Exception:
                    pass
                if page.evaluate("window.__error"):
                    result.update(
                        {"stage": "captcha_error", "error": str(page.evaluate("window.__error"))}
                    )
                    return result
                if not page.evaluate("window.__ready"):
                    result.update({"stage": "not_ready", "error": "验证码组件未就绪"})
                    return result

                result["stage"] = "click_radar"
                btn = page.locator(".geetest_radar_btn")
                if btn.count() > 0:
                    try:
                        btn.first.click(timeout=5000)
                    except Exception:
                        pass

                result["stage"] = "wait_slider"
                try:
                    page.wait_for_selector(
                        ".geetest_slider_button", state="visible", timeout=min(timeout_ms, 15000)
                    )
                except Exception:
                    result.update({"stage": "no_slider", "error": "未出现滑块"})
                    return result

                deadline = time.time() + timeout_ms / 1000.0
                info = None
                prev_left = None
                stable = 0
                while time.time() < deadline:
                    info = page.evaluate(_DETECT_JS)
                    if info and not info.get("error"):
                        w, h = info.get("w", 0), info.get("h", 0)
                        area = w * h
                        painted = (
                            info.get("fullNonZero", 0) >= area * 0.5
                            and info.get("bgNonZero", 0) >= area * 0.4
                        )
                        if painted and info.get("count", 0) > 0 and info.get("left", -1) >= 0:
                            if info.get("left") == prev_left:
                                stable += 1
                                if stable >= 2:
                                    break
                            else:
                                prev_left = info.get("left")
                                stable = 0
                    time.sleep(0.3)
                if not info or info.get("error") or info.get("left", -1) < 0:
                    result.update({"stage": "detect_failed", "error": f"缺口检测失败: {info}"})
                    return result

                distance = round(info["left"] * info.get("scale", 1), 1)
                result["distance"] = distance
                result["stage"] = "drag"
                box = page.locator(".geetest_slider_button").first.bounding_box()
                if not box:
                    result.update({"stage": "no_slider", "error": "无法获取滑块位置"})
                    return result
                sx = box["x"] + box["width"] / 2
                sy = box["y"] + box["height"] / 2
                page.mouse.move(sx, sy)
                time.sleep(random.uniform(0.05, 0.12))
                page.mouse.down()
                time.sleep(random.uniform(0.04, 0.1))
                last_t = 0.0
                for x, dy, t in _human_track(distance):
                    page.mouse.move(sx + x, sy + dy, steps=1)
                    dt = t - last_t
                    last_t = t
                    if dt > 0:
                        time.sleep(dt)
                time.sleep(random.uniform(0.08, 0.18))
                page.mouse.up()

                result["stage"] = "wait_result"
                try:
                    page.wait_for_function(
                        "window.__result !== null || window.__error !== null", timeout=8000
                    )
                except Exception:
                    pass
                cap = page.evaluate("window.__result")
                err = page.evaluate("window.__error")
                if cap and cap.get("geetest_validate"):
                    result.update(
                        {
                            "success": True,
                            "validate": cap.get("geetest_validate", ""),
                            "challenge": cap.get("geetest_challenge", "") or challenge,
                            "error": "",
                            "stage": "success",
                        }
                    )
                else:
                    tip = ""
                    try:
                        tip = page.locator(".geetest_result_title").first.inner_text(timeout=1000)
                    except Exception:
                        pass
                    result.update(
                        {
                            "stage": "verify_failed",
                            "error": str(err) if err else (tip or "验证未通过"),
                            "challenge_expired": True,
                        }
                    )
                return result
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        result.update({"stage": "exception", "error": f"{type(exc).__name__}: {exc}"})
        return result