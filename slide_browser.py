"""可选的 Playwright 滑块兜底求解器。

默认启用（SLIDE_PLAYWRIGHT_FALLBACK=1），默认镜像已安装 Playwright 与 Chromium。
仅在 v3 滑块协议求解失败或返回空 validate 时，由浏览器加载极验官方 JS
生成 w 参数，再用 canvas 缺口/拼图块形状匹配和拟人拖动完成验证。
"""

from __future__ import annotations

import atexit
import concurrent.futures
import html
import json
import os
import random
import shutil
import threading
import time

DEFAULT_LOADER_JS = "https://static.geetest.com/static/js/gt.0.4.9.js"
DEFAULT_CORE_JS = "https://static.geetest.com/static/js/geetest.6.0.9.js"
DEFAULT_API_SERVER = "apiv6.geetest.com"
PAGE_ORIGIN = "http://geetest.local"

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
  gt: %s, challenge: %s, offline: false, new_captcha: true,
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
  const holeMask = new Uint8Array(w * h);
  let minX = w, maxX = -1, minY = h, maxY = -1, count = 0;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      const d = Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]);
      if (d > 70) {
        holeMask[y * w + x] = 1;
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
  // 拼图块在 slice 画布里的真实像素轮廓，用作形状模板。
  // alpha>200 可排除画布外围的半透明阴影，避免轮廓被撑大 5~6px。
  const sl = document.querySelector('canvas.geetest_canvas_slice');
  let pieceLeft = -1, pieceW = 0, pieceTop = -1, pieceH = 0;
  let pmask = null;
  if (sl && sl.width && sl.height && sl.width === w && sl.height === h) {
    const sw = sl.width, sh = sl.height;
    const sd = sl.getContext('2d').getImageData(0, 0, sw, sh).data;
    let mnx = sw, mxx = -1, mny = sh, mxy = -1;
    for (let y = 0; y < sh; y++) {
      for (let x = 0; x < sw; x++) {
        if (sd[(y * sw + x) * 4 + 3] > 200) {
          if (x < mnx) mnx = x;
          if (x > mxx) mxx = x;
          if (y < mny) mny = y;
          if (y > mxy) mxy = y;
        }
      }
    }
    if (mxx >= 0) {
      pieceLeft = mnx; pieceTop = mny;
      pieceW = mxx - mnx + 1; pieceH = mxy - mny + 1;
      pmask = new Uint8Array(pieceW * pieceH);
      for (let y = 0; y < pieceH; y++) {
        for (let x = 0; x < pieceW; x++) {
          const si = ((mny + y) * sw + (mnx + x)) * 4;
          pmask[y * pieceW + x] = sd[si + 3] > 200 ? 1 : 0;
        }
      }
    }
  }
  // 形状重合度匹配：拼图块与缺口轮廓一致，平移块掩码与缺口掩码重合度最高的偏移
  // 就是需要拖动的距离。相比像素内容 SAD，不受拼图块高亮描边影响。
  let matchX = -1, matchScore = 0;
  if (pmask) {
    const px = [], py = [];
    for (let y = 0; y < pieceH; y++) {
      for (let x = 0; x < pieceW; x++) {
        if (pmask[y * pieceW + x]) { px.push(pieceLeft + x); py.push(pieceTop + y); }
      }
    }
    const pArea = px.length;
    const preferred = left >= 0 ? left - pieceLeft : 0;
    // 在全画布范围搜索，避免左侧噪声像素污染 minX 或列阈值 left 后把搜索窗口带偏。
    for (let dy = -4; dy <= 4; dy++) {
      for (let dx = -pieceLeft; dx <= w - pieceLeft - pieceW; dx++) {
        let hit = 0;
        for (let k = 0; k < pArea; k++) {
          const xx = px[k] + dx, yy = py[k] + dy;
          if (xx < 0 || xx >= w || yy < 0 || yy >= h) continue;
          if (holeMask[yy * w + xx]) hit++;
        }
        const score = hit / pArea;
        if (score > matchScore ||
            (score === matchScore && score > 0 &&
             Math.abs(dx - preferred) < Math.abs(matchX - preferred))) {
          matchScore = score; matchX = dx;
        }
      }
    }
  }
  const hasPiece = Boolean(pmask && pieceW > 0 && pieceH > 0);
  const rect = bg.getBoundingClientRect();
  return {
    w, h, count, minX, maxX, minY, maxY, left, fullNonZero, bgNonZero,
    cssW: rect.width, cssH: rect.height,
    scale: rect.width / w,
    pieceLeft, pieceW, pieceTop, pieceH, matchX, hasPiece,
    matchScore: Math.round(matchScore * 1000) / 1000
  };
}
"""


def _human_track(distance: float) -> list[list[float]]:
    """拟人轨迹：缓入-中段加速-缓出，y 轴随机游走，偶发回拉和停顿，过冲回正。"""
    total = max(float(distance), 1.0)
    target = total + random.uniform(1.0, 3.0)
    track: list[list[float]] = []
    cur = 0.0
    y = 0.0
    t = 0.0
    guard = 0
    while cur < target and guard < 1600:
        guard += 1
        progress = cur / target
        if progress < 0.2:
            base_speed = 0.6 + progress / 0.2 * 1.6
        elif progress < 0.7:
            base_speed = 2.2 + (progress - 0.2) / 0.5 * 1.6
        else:
            base_speed = 3.8 - (progress - 0.7) / 0.3 * 3.0
        step = max(0.4, base_speed * random.uniform(0.5, 1.4))
        if cur > 6 and random.random() < 0.06:
            step = -random.uniform(0.4, 1.4)
        cur = max(0.0, min(cur + step, target))
        y += random.uniform(-0.7, 0.7)
        if random.random() < 0.05:
            y += random.uniform(-2.0, 2.0)
        y = max(-4.0, min(4.0, y))
        dt = random.uniform(0.012, 0.024)
        if progress < 0.2 or progress > 0.8:
            dt *= random.uniform(1.3, 2.0)
        if random.random() < 0.07:
            dt += random.uniform(0.04, 0.12)
        t += dt
        track.append([cur, y, t])
    back = cur - total
    if back > 0.2:
        n = max(int(back) + 2, 4)
        start_x = cur
        for i in range(1, n + 1):
            y += random.uniform(-0.5, 0.5)
            t += random.uniform(0.012, 0.026)
            track.append([start_x - back * i / n, y, t])
    final_x = track[-1][0] if track else total
    for _ in range(random.randint(1, 3)):
        y += random.uniform(-0.6, 0.6)
        t += random.uniform(0.015, 0.04)
        track.append([final_x, y, t])
    return track


def _move_with_ease(
    page,
    start_x: float,
    start_y: float,
    tx: float,
    ty: float,
    *,
    steps: int | None = None,
) -> None:
    steps = steps or random.randint(8, 16)
    for i in range(1, steps + 1):
        p = i / steps
        e = 1 - (1 - p) ** 2
        page.mouse.move(
            start_x + (tx - start_x) * e + random.uniform(-1.5, 1.5),
            start_y + (ty - start_y) * e + random.uniform(-1.5, 1.5),
            steps=1,
        )
        time.sleep(random.uniform(0.008, 0.025))
    page.mouse.move(tx, ty, steps=1)


def _approach(page, tx: float, ty: float) -> None:
    """把光标分多步移到目标附近，避免瞬移式出现。"""
    start_x = max(2.0, min(1276.0, tx + random.uniform(-180, 180)))
    start_y = max(2.0, min(896.0, ty + random.uniform(-120, 120)))
    _move_with_ease(page, start_x, start_y, tx, ty)


def _human_scan(page) -> None:
    """点击前在验证码区域内缓慢移动几次，模拟用户先观察页面。"""
    x, y = 0.0, 0.0
    first_x = random.uniform(160.0, 420.0)
    first_y = random.uniform(90.0, 300.0)
    _move_with_ease(page, x, y, first_x, first_y, steps=random.randint(10, 18))
    x, y = first_x, first_y
    time.sleep(random.uniform(0.12, 0.3))
    for _ in range(random.randint(2, 3)):
        nx = max(8.0, min(1272.0, x + random.uniform(-220.0, 260.0)))
        ny = max(8.0, min(892.0, y + random.uniform(-120.0, 160.0)))
        _move_with_ease(page, x, y, nx, ny, steps=random.randint(8, 16))
        x, y = nx, ny
        time.sleep(random.uniform(0.12, 0.35))


def _click_human(page, box: dict) -> None:
    """移动到目标按钮并带停顿点击，替代 locator.click 的瞬移点击。"""
    tx = box["x"] + box["width"] / 2
    ty = box["y"] + box["height"] / 2
    _approach(page, tx, ty)
    for _ in range(random.randint(2, 4)):
        page.mouse.move(
            tx + random.uniform(-1.2, 1.2),
            ty + random.uniform(-1.2, 1.2),
            steps=1,
        )
        time.sleep(random.uniform(0.06, 0.18))
    page.mouse.move(tx, ty, steps=1)
    time.sleep(random.uniform(0.08, 0.16))
    page.mouse.down()
    time.sleep(random.uniform(0.06, 0.14))
    page.mouse.up()


def _shape_match_ok(info: dict) -> bool:
    """形状匹配结果是否可信到足以直接作为拖动距离。"""
    match_x = info.get("matchX")
    score = float(info.get("matchScore") or 0)
    return (
        bool(info.get("hasPiece"))
        and isinstance(match_x, (int, float))
        and match_x > 0
        and score >= 0.75
    )


def _resolve_slide_distance(info: dict) -> float:
    scale = info.get("scale", 1) or 1
    if _shape_match_ok(info):
        return round(float(info["matchX"]) * scale, 1)
    left = info.get("left")
    piece_left = info.get("pieceLeft")
    if (
        isinstance(left, (int, float))
        and isinstance(piece_left, (int, float))
        and left >= 0
        and piece_left >= 0
    ):
        return round(max(0.0, left - piece_left) * scale, 1)
    fallback_left = float(left) if isinstance(left, (int, float)) and left >= 0 else 0.0
    return round(fallback_left * scale, 1)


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
        "detect": {},
        "slider_moved": None,
        "solver": "playwright",
        "challenge_expired": False,
    }



_browser_executor: concurrent.futures.ThreadPoolExecutor | None = None
_browser_executor_lock = threading.Lock()
_browser_session = None  # 仅在专用浏览器工作线程内访问

_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
]


def _browser_user_agent(browser) -> str:
    """按实际 Chromium 主版本生成普通桌面 UA，避免写死旧版本导致指纹不一致。"""
    version = str(getattr(browser, "version", "") or "")
    major = version.split(".", 1)[0]
    if not major.isdigit():
        major = "120"
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


class _BrowserSession:
    """持久化 Chromium 会话，只在专用浏览器工作线程内访问。"""

    def __init__(self):
        self._pw_manager = None
        self._pw = None
        self._browser = None
        self._launch_key: tuple[bool, str] | None = None

    def _close_browser(self) -> None:
        browser, self._browser = self._browser, None
        self._launch_key = None
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass

    def close(self) -> None:
        self._close_browser()
        manager, self._pw_manager = self._pw_manager, None
        self._pw = None
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except Exception:
                pass

    def _ensure_browser(self, headless: bool, executable_path: str | None):
        key = (bool(headless), executable_path or "")
        browser = self._browser
        if browser is not None:
            connected = True
            checker = getattr(browser, "is_connected", None)
            if callable(checker):
                try:
                    connected = bool(checker())
                except Exception:
                    connected = False
            if connected and self._launch_key == key:
                return browser
            self._close_browser()
        if self._pw is None:
            manager = _sync_playwright()
            pw = manager.__enter__()
            self._pw_manager = manager
            self._pw = pw
        launch_args = list(_LAUNCH_ARGS)
        if headless:
            # 新版无头模式：不显示窗口，同时避免旧 headless 暴露 HeadlessChrome UA。
            launch_args.append("--headless=new")
        launch_kwargs: dict = {
            "headless": False,
            "args": launch_args,
            "ignore_default_args": ["--enable-automation"],
        }
        if executable_path:
            launch_kwargs["executable_path"] = executable_path
        try:
            browser = self._pw.chromium.launch(**launch_kwargs)
        except Exception:
            self.close()
            raise
        self._browser = browser
        self._launch_key = key
        return browser

    def solve(
        self,
        result: dict,
        gt: str,
        challenge: str,
        cfg: dict[str, str],
        headless: bool,
        timeout_ms: int,
        executable_path: str | None,
    ) -> dict:
        browser = self._ensure_browser(headless, executable_path)
        ctx = None
        try:
            ctx_kwargs: dict = {
                "viewport": {"width": 1280, "height": 900},
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
            }
            if headless:
                ctx_kwargs["user_agent"] = _browser_user_agent(browser)
            ctx = browser.new_context(**ctx_kwargs)
            page = ctx.new_page()
            result["stage"] = "load_page"
            page_html = build_page_html(gt, challenge, cfg)

            def _fulfill_page(route):
                route.fulfill(
                    status=200,
                    content_type="text/html; charset=utf-8",
                    body=page_html,
                )

            # 用真实 HTTP 源承载页面，避免 about:blank/set_content 的不透明源导致
            # document.cookie、localStorage 异常，极验提交时读不到探测阶段存的 key。
            page.route(f"{PAGE_ORIGIN}/**", _fulfill_page)
            page.goto(
                f"{PAGE_ORIGIN}/",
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
                    box = btn.first.bounding_box()
                    if box:
                        _human_scan(page)
                        _click_human(page, box)
                    else:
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

            # 等拼图块画布完成首轮渲染，避免把动画/逐块绘制中的临时轮廓当成稳定结果。
            time.sleep(0.3)
            detect_started = time.time()
            deadline = detect_started + timeout_ms / 1000.0
            info = None
            prev_key = None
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
                    base_ok = (
                        painted
                        and info.get("count", 0) > 0
                        and info.get("left", -1) >= 0
                    )
                    key = None
                    if base_ok and _shape_match_ok(info):
                        key = (
                            "shape",
                            info.get("matchX"),
                            info.get("pieceLeft"),
                            info.get("pieceW"),
                            info.get("pieceTop"),
                            info.get("pieceH"),
                        )
                    elif base_ok and time.time() - detect_started >= 5.0:
                        # 无 slice 轮廓或形状匹配不可用时，等待一段时间后回退到列阈值位置。
                        key = ("fallback", info.get("left"), info.get("pieceLeft"))
                    if key is not None:
                        if key == prev_key:
                            stable += 1
                            if stable >= 2:
                                break
                        else:
                            prev_key = key
                            stable = 0
                time.sleep(0.3)
            if not info or info.get("error") or info.get("left", -1) < 0:
                result.update({"stage": "detect_failed", "error": f"缺口检测失败: {info}"})
                return result

            detect = {
                "w": info.get("w"),
                "h": info.get("h"),
                "left": info.get("left"),
                "scale": round(info.get("scale", 1), 4),
                "count": info.get("count"),
                "fullNonZero": info.get("fullNonZero"),
                "bgNonZero": info.get("bgNonZero"),
                "pieceLeft": info.get("pieceLeft"),
                "pieceW": info.get("pieceW"),
                "pieceTop": info.get("pieceTop"),
                "pieceH": info.get("pieceH"),
                "minX": info.get("minX"),
                "maxX": info.get("maxX"),
                "matchX": info.get("matchX", -1),
                "hasPiece": bool(info.get("hasPiece")),
                "matchScore": info.get("matchScore"),
            }
            result["detect"] = detect
            distance = _resolve_slide_distance(info)
            result["distance"] = distance
            result["stage"] = "drag"
            box = page.locator(".geetest_slider_button").first.bounding_box()
            if not box:
                result.update({"stage": "no_slider", "error": "无法获取滑块位置"})
                return result
            sx = box["x"] + box["width"] / 2
            sy = box["y"] + box["height"] / 2
            _approach(page, sx, sy)
            for _ in range(random.randint(3, 5)):
                page.mouse.move(
                    sx + random.uniform(-1.5, 1.5),
                    sy + random.uniform(-1.5, 1.5),
                    steps=1,
                )
                time.sleep(random.uniform(0.12, 0.3))
            page.mouse.move(sx, sy, steps=1)
            time.sleep(random.uniform(0.1, 0.2))
            page.mouse.down()
            time.sleep(random.uniform(0.08, 0.16))
            last_t = 0.0
            for x, dy, t in _human_track(distance):
                page.mouse.move(sx + x, sy + dy, steps=1)
                dt = t - last_t
                last_t = t
                if dt > 0:
                    time.sleep(dt)
            time.sleep(random.uniform(0.08, 0.18))
            page.mouse.up()

            try:
                box2 = page.locator(".geetest_slider_button").first.bounding_box()
                if box2 and box:
                    result["slider_moved"] = round(box2["x"] - box["x"], 1)
            except Exception:
                pass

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
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass


def _get_browser_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _browser_executor
    with _browser_executor_lock:
        if _browser_executor is None:
            _browser_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="captcha-playwright",
            )
        return _browser_executor


def _solve_slide_on_worker(
    result: dict,
    gt: str,
    challenge: str,
    cfg: dict[str, str],
    headless: bool,
    timeout_ms: int,
    executable_path: str | None,
) -> dict:
    global _browser_session
    try:
        if _browser_session is None:
            _browser_session = _BrowserSession()
        return _browser_session.solve(
            result, gt, challenge, cfg, headless, timeout_ms, executable_path
        )
    except Exception as exc:
        if _browser_session is not None:
            _browser_session.close()
            _browser_session = None
        result.update({"stage": "exception", "error": f"{type(exc).__name__}: {exc}"})
        return result


def _close_browser_in_worker() -> None:
    global _browser_session
    if _browser_session is not None:
        _browser_session.close()
        _browser_session = None


def shutdown_browser_worker(*, wait: bool = True, timeout: float = 5.0) -> None:
    """关闭常驻浏览器工作线程；主要供进程退出和测试清理使用。"""
    global _browser_executor
    with _browser_executor_lock:
        executor = _browser_executor
        _browser_executor = None
    if executor is None:
        return
    try:
        executor.submit(_close_browser_in_worker).result(timeout=timeout)
    except Exception:
        pass
    try:
        executor.shutdown(wait=wait, cancel_futures=True)
    except Exception:
        pass


atexit.register(shutdown_browser_worker, wait=False, timeout=3.0)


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
        executor = _get_browser_executor()
        future = executor.submit(
            _solve_slide_on_worker,
            result,
            gt,
            challenge,
            cfg,
            bool(headless),
            timeout_ms,
            executable_path,
        )
        return future.result()
    except Exception as exc:
        result.update({"stage": "exception", "error": f"{type(exc).__name__}: {exc}"})
        return result
