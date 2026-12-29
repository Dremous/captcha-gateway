"""Playwright 浏览器 v3 求解器。

镜像内置 Playwright、Chromium、Xvfb 与 xdotool：由浏览器加载极验官方 JS 生成
w 参数，在页面内完成直通/滑块/点选/九宫格验证；滑块定位使用 canvas 缺口/拼图块
形状匹配和拟人拖动。
"""

from __future__ import annotations

import atexit
import concurrent.futures
import html
import io
import json
import os
import queue
import random
import re
import shutil
import subprocess
import threading
import time

import config as app_config

DEFAULT_LOADER_JS = "https://static.geetest.com/static/js/gt.0.4.9.js"
DEFAULT_CORE_JS = "https://static.geetest.com/static/js/geetest.6.0.9.js"
DEFAULT_API_SERVER = "apiv6.geetest.com"
PAGE_ORIGIN = "http://geetest.local"

_playwright_available = None
_sync_playwright = None
_playwright_ready_cache = None


def _env_flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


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


_CLICK_IMAGE_JS = r"""
() => {
  const wraps = Array.from(document.querySelectorAll('.geetest_item_wrap'));
  if (!wraps.length) return {};
  const rectOf = (e) => {
    const r = e.getBoundingClientRect();
    return {x: r.x, y: r.y, width: r.width, height: r.height};
  };
  const urlFromBg = (value) => {
    const m = String(value || '').match(/url\(["']?(.*?)["']?\)/);
    return m && m[1] ? m[1] : '';
  };
  let url = '';
  let source = '';
  for (const wrap of wraps) {
    url = urlFromBg(getComputedStyle(wrap).backgroundImage || '');
    if (url) { source = 'background'; break; }
  }
  if (!url) {
    for (const wrap of wraps) {
      const img = wrap.querySelector('img');
      if (!img) continue;
      const src = img.currentSrc || img.src || '';
      if (src) { url = src; source = 'img'; break; }
    }
  }
  if (!url) {
    for (const wrap of wraps) {
      for (const el of wrap.querySelectorAll('*')) {
        url = urlFromBg(getComputedStyle(el).backgroundImage || '');
        if (url) { source = 'child-background'; break; }
      }
      if (url) break;
    }
  }
  return {
    url,
    source,
    count: wraps.length,
    rect: rectOf(wraps[0]),
  };
}
"""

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
    mouse,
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
        mouse.move(
            start_x + (tx - start_x) * e + random.uniform(-1.5, 1.5),
            start_y + (ty - start_y) * e + random.uniform(-1.5, 1.5),
            steps=1,
        )
        time.sleep(random.uniform(0.008, 0.025))
    mouse.move(tx, ty, steps=1)


def _approach(mouse, tx: float, ty: float) -> None:
    """把光标分多步移到目标附近，避免瞬移式出现。"""
    start_x = max(2.0, min(1276.0, tx + random.uniform(-180, 180)))
    start_y = max(2.0, min(896.0, ty + random.uniform(-120, 120)))
    _move_with_ease(mouse, start_x, start_y, tx, ty)


def _human_scan(mouse) -> None:
    """点击前在验证码区域内缓慢移动几次，模拟用户先观察页面。"""
    x, y = 0.0, 0.0
    if hasattr(mouse, "position"):
        try:
            x, y = mouse.position()
        except Exception:
            x, y = 0.0, 0.0
    x = max(0.0, min(1279.0, float(x)))
    y = max(0.0, min(899.0, float(y)))
    first_x = random.uniform(160.0, 420.0)
    first_y = random.uniform(90.0, 300.0)
    _move_with_ease(mouse, x, y, first_x, first_y, steps=random.randint(10, 18))
    first_x = max(2.0, min(1276.0, first_x))
    first_y = max(2.0, min(896.0, first_y))
    x, y = first_x, first_y
    time.sleep(random.uniform(0.12, 0.3))
    for _ in range(random.randint(2, 3)):
        nx = max(8.0, min(1272.0, x + random.uniform(-220.0, 260.0)))
        ny = max(8.0, min(892.0, y + random.uniform(-120.0, 160.0)))
        _move_with_ease(mouse, x, y, nx, ny, steps=random.randint(8, 16))
        x, y = nx, ny
        time.sleep(random.uniform(0.12, 0.35))


def _click_human(mouse, box: dict) -> None:
    """移动到目标按钮并带停顿点击，替代 locator.click 的瞬移点击。"""
    tx = box["x"] + box["width"] / 2
    ty = box["y"] + box["height"] / 2
    _approach(mouse, tx, ty)
    for _ in range(random.randint(2, 4)):
        mouse.move(
            tx + random.uniform(-1.2, 1.2),
            ty + random.uniform(-1.2, 1.2),
            steps=1,
        )
        time.sleep(random.uniform(0.06, 0.18))
    mouse.move(tx, ty, steps=1)
    time.sleep(random.uniform(0.08, 0.16))
    mouse.down()
    time.sleep(random.uniform(0.06, 0.14))
    mouse.up()


def _click_grid_cell_human(mouse, box: dict) -> None:
    """九宫格连续勾选：缩短单格移动和停顿，保留轨迹、抖动与随机间隔。"""
    tx = box["x"] + box["width"] / 2
    ty = box["y"] + box["height"] / 2
    try:
        start_x, start_y = mouse.position()
    except Exception:
        start_x = tx + random.uniform(-60.0, 60.0)
        start_y = ty + random.uniform(-40.0, 40.0)
    _move_with_ease(
        mouse,
        float(start_x),
        float(start_y),
        tx,
        ty,
        steps=random.randint(4, 7),
    )
    for _ in range(random.randint(1, 2)):
        mouse.move(
            tx + random.uniform(-1.2, 1.2),
            ty + random.uniform(-1.2, 1.2),
            steps=1,
        )
        time.sleep(random.uniform(0.025, 0.06))
    mouse.move(tx, ty, steps=1)
    time.sleep(random.uniform(0.03, 0.07))
    mouse.down()
    time.sleep(random.uniform(0.04, 0.08))
    mouse.up()


def _display_usable(display: str) -> bool:
    env = dict(os.environ)
    env["DISPLAY"] = display
    try:
        completed = subprocess.run(
            ["xdotool", "getmouselocation"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return completed.returncode == 0
    except Exception:
        return False


_xvfb_lock = threading.Lock()
_reserved_displays: set[str] = set()


def _terminate_xvfb(proc) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        pass


def _release_virtual_display(display: str | None) -> None:
    if not display:
        return
    with _xvfb_lock:
        _reserved_displays.discard(display)


def _spawn_private_virtual_display() -> tuple[str, subprocess.Popen] | None:
    """启动一个仅供当前 worker 使用的 Xvfb 显示，不复用已有 display。"""
    if not (shutil.which("Xvfb") and shutil.which("xdotool")):
        return None
    with _xvfb_lock:
        for num in range(99, 139):
            display = f":{num}"
            socket_path = f"/tmp/.X11-unix/X{num}"
            if display in _reserved_displays or os.path.exists(socket_path):
                continue
            try:
                proc = subprocess.Popen(
                    [
                        "Xvfb",
                        display,
                        "-screen",
                        "0",
                        "1280x900x24",
                        "-nolisten",
                        "tcp",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                continue
            for _ in range(50):
                if proc.poll() is not None:
                    break
                if _display_usable(display):
                    _reserved_displays.add(display)
                    return display, proc
                time.sleep(0.1)
            _terminate_xvfb(proc)
    return None


class _VirtualDisplay:
    """单个 v3 worker 独占的 Xvfb 虚拟显示生命周期管理。"""

    def __init__(self, *, allow_existing_env: bool = False):
        self._allow_existing_env = bool(allow_existing_env)
        self._lock = threading.Lock()
        self._process = None
        self._display: str | None = None

    def _stop_locked(self) -> None:
        proc, self._process = self._process, None
        display, self._display = self._display, None
        _terminate_xvfb(proc)
        _release_virtual_display(display)

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def ensure(self) -> str | None:
        if not (shutil.which("Xvfb") and shutil.which("xdotool")):
            return None
        with self._lock:
            if self._display and _display_usable(self._display):
                return self._display
            self._stop_locked()
            if self._allow_existing_env:
                existing = os.getenv("DISPLAY", "").strip()
                if existing and _display_usable(existing):
                    self._display = existing
                    return existing
            started = _spawn_private_virtual_display()
            if started is None:
                return None
            display, proc = started
            self._display = display
            self._process = proc
            return display


_legacy_virtual_display = _VirtualDisplay(allow_existing_env=True)


def _stop_virtual_display() -> None:
    _legacy_virtual_display.stop()


def _ensure_virtual_display() -> str | None:
    """兼容入口：单 worker/直接调用时使用独立虚拟显示。"""
    return _legacy_virtual_display.ensure()


def _resolve_mouse_runtime(
    display_manager: _VirtualDisplay | None = None,
) -> tuple[str, str | None]:
    """选择鼠标输入后端：镜像内默认使用 Xvfb + xdotool 系统级事件。"""
    mode = os.getenv("PLAYWRIGHT_MOUSE_BACKEND", "auto").strip().lower()
    if mode in ("cdp", "playwright"):
        return "cdp", None
    if mode not in ("", "auto", "xdotool", "system"):
        return "cdp", None
    display = (
        display_manager.ensure()
        if display_manager is not None
        else _ensure_virtual_display()
    )
    if display:
        return "xdotool", display
    return "cdp", None


class _XdotoolMouse:
    """通过 xdotool 向 Xvfb 中的有头 Chromium 发送系统级鼠标事件。"""

    def __init__(self, display: str, offset_x: float = 0.0, offset_y: float = 0.0):
        self._env = dict(os.environ)
        self._env["DISPLAY"] = display
        self._offset_x = float(offset_x)
        self._offset_y = float(offset_y)
        self._x = 0.0
        self._y = 0.0

    def _run(self, *args, timeout: float = 5) -> str:
        command = ["xdotool", *[str(arg) for arg in args]]
        try:
            completed = subprocess.run(
                command,
                env=self._env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
                check=False,
            )
        except Exception as exc:
            raise RuntimeError(f"xdotool 执行失败: {type(exc).__name__}: {exc}") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(f"xdotool 失败({completed.returncode}): {detail}")
        return completed.stdout or ""

    def position(self) -> tuple[float, float]:
        output = self._run("getmouselocation", "--shell")
        values = {}
        for line in output.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        if "X" in values and "Y" in values:
            self._x = float(values["X"]) - self._offset_x
            self._y = float(values["Y"]) - self._offset_y
        return self._x, self._y

    def move(self, x: float, y: float, steps: int = 1) -> None:
        del steps
        self._x = float(x)
        self._y = float(y)
        self._run(
            "mousemove",
            int(round(self._offset_x + self._x)),
            int(round(self._offset_y + self._y)),
        )

    def down(self) -> None:
        self._run("mousedown", "1")

    def up(self) -> None:
        self._run("mouseup", "1")


def _page_screen_origin(page) -> tuple[float, float]:
    """计算页面视口左上角在 Xvfb 屏幕中的物理像素坐标。"""
    info = page.evaluate(
        """() => {
          const sx = Number(window.screenX ?? window.screenLeft ?? 0);
          const sy = Number(window.screenY ?? window.screenTop ?? 0);
          const ow = Number(window.outerWidth || 0);
          const oh = Number(window.outerHeight || 0);
          const iw = Number(window.innerWidth || 0);
          const ih = Number(window.innerHeight || 0);
          const dpr = Number(window.devicePixelRatio || 1);
          return {
            x: Math.round((sx + Math.max(0, ow - iw) / 2) * dpr),
            y: Math.round((sy + Math.max(0, oh - ih)) * dpr),
          };
        }"""
    )
    if not isinstance(info, dict):
        return 0.0, 0.0
    return float(info.get("x") or 0.0), float(info.get("y") or 0.0)


def _create_mouse(page, backend: str, display: str | None = None):
    if backend == "xdotool" and display:
        offset_x, offset_y = _page_screen_origin(page)
        return _XdotoolMouse(display, offset_x, offset_y)
    return page.mouse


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
    if stage == "timeout":
        return "timeout", False
    if stage == "verify_failed":
        return "verify", True
    if stage in ("detect_failed", "no_slider", "no_widget", "drag", "recognize", "click", "wait_click", "submit"):
        return "recognize", False
    if stage in ("load_page", "captcha_error", "not_ready", "wait_slider", "click_radar", "unavailable", "load"):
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
        "mouse_backend": "cdp",
        "challenge_expired": False,
        "captcha_type": "",
        "pic_type": "",
        "pic": "",
        "coords": [],
        "grid_indices": [],
    }


def _parse_jsonp_data(text: str) -> dict | None:
    """解析极验 JSONP 响应中的 data 对象，异常时返回 None。"""
    body = (text or "").strip()
    start = body.find("(")
    end = body.rfind(")")
    if start < 0 or end <= start:
        return None
    try:
        root = json.loads(body[start + 1 : end])
    except (TypeError, ValueError):
        return None
    data = root.get("data") if isinstance(root, dict) else None
    return data if isinstance(data, dict) else None


def _success_from_capture(
    result: dict, captured: dict, captcha_type: str, fallback_challenge: str
) -> dict:
    result.update(
        {
            "success": True,
            "validate": captured.get("geetest_validate", ""),
            "challenge": captured.get("geetest_challenge", "") or fallback_challenge,
            "error": "",
            "stage": "success",
            "captcha_type": captcha_type,
            "challenge_expired": False,
        }
    )
    return result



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
        self._launch_key: tuple[bool, str, str] | None = None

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

    def _ensure_browser(
        self,
        headless: bool,
        executable_path: str | None,
        display: str | None = None,
    ):
        key = (bool(headless), executable_path or "", display or "")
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
        elif display:
            # Xvfb 下使用全屏 kiosk 窗口，避免浏览器工具栏造成视口坐标偏移。
            launch_args.extend(["--kiosk", "--window-position=0,0", "--window-size=1280,900"])
        launch_kwargs: dict = {
            "headless": False,
            "args": launch_args,
            "ignore_default_args": ["--enable-automation"],
        }
        if display:
            launch_env = dict(os.environ)
            launch_env["DISPLAY"] = display
            launch_kwargs["env"] = launch_env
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

    def _solve_click_page(
        self,
        page,
        ctx,
        mouse,
        result: dict,
        click_solver,
        captured: dict,
        challenge: str,
        timeout_ms: int,
        deadline: float | None = None,
    ) -> dict:
        result["stage"] = "wait_click"
        result["captcha_type"] = "click"
        if deadline is None:
            deadline = time.time() + max(0.001, timeout_ms / 1000.0)

        def _remaining_ms(max_ms: int | None = None) -> int:
            remaining = int(max(0.0, (deadline - time.time()) * 1000.0))
            if max_ms is not None:
                remaining = min(remaining, max_ms)
            return remaining

        def _timeout_result(stage: str | None = None) -> dict:
            result.update(
                {
                    "stage": "timeout",
                    "timeout_stage": stage or result.get("stage") or "unknown",
                    "error": "Playwright 求解超时",
                    "challenge_expired": False,
                }
            )
            return result

        info: dict = {}
        wait_deadline = min(deadline, time.time() + min(timeout_ms / 1000.0, 8.0))
        while time.time() < wait_deadline:
            try:
                info = page.evaluate(_CLICK_IMAGE_JS) or {}
            except Exception:
                info = {}
            if isinstance(info, dict) and info.get("url"):
                break
            remaining = wait_deadline - time.time()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))

        cfg = captured.get("click_config") or {}
        pic_type = str(cfg.get("pic_type") or "")
        if pic_type == "space":
            result.update(
                {
                    "stage": "unsupported",
                    "captcha_type": "space",
                    "error": "不支持的验证码题型 pic_type=space（3D 空间点选）",
                }
            )
            return result
        captcha_type = "nine" if pic_type == "nine" else "click"
        result["captcha_type"] = captcha_type
        result["pic_type"] = pic_type or "click"
        result["pic"] = str(cfg.get("pic") or "")
        if not isinstance(info, dict) or not info.get("url"):
            result.update({"stage": "load", "error": "未获取到点选图片"})
            return result
        if _remaining_ms() <= 0:
            return _timeout_result("wait_click")
        if click_solver is None:
            result.update(
                {"stage": "unknown", "error": "click captcha requires a Solver"}
            )
            return result

        url = str(info["url"])
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/"):
            url = "https://static.geetest.com" + url
        request_timeout = max(1, _remaining_ms(min(timeout_ms, 15000)))
        try:
            response = ctx.request.get(url, timeout=request_timeout)
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            image_bytes = response.body()
        except Exception as exc:
            result.update(
                {
                    "stage": "load",
                    "error": f"点选图片下载失败: {type(exc).__name__}: {exc}",
                }
            )
            return result
        try:
            from PIL import Image as _PILImage

            with _PILImage.open(io.BytesIO(image_bytes)) as image:
                image_w, _image_h = image.size
        except Exception as exc:
            result.update(
                {
                    "stage": "recognize",
                    "error": f"点选图片解码失败: {type(exc).__name__}: {exc}",
                }
            )
            return result

        result["stage"] = "recognize"
        if _remaining_ms() <= 0:
            return _timeout_result("recognize")
        try:
            if getattr(click_solver, "supports_pic_type", False):
                solve_result = click_solver.solve(image_bytes, pic_type=pic_type)
            else:
                solve_result = click_solver.solve(image_bytes)
        except Exception as exc:
            result.update(
                {
                    "stage": "recognize",
                    "error": f"click solve failed: {type(exc).__name__}: {exc}",
                    "challenge_expired": False,
                }
            )
            return result
        if _remaining_ms() <= 0:
            return _timeout_result("recognize")
        coords = [
            (float(c[0]), float(c[1]))
            for c in (getattr(solve_result, "coords", None) or [])
        ]
        grid_indices = [
            int(i) for i in (getattr(solve_result, "grid_indices", None) or [])
        ]
        if not coords:
            result.update(
                {
                    "stage": "recognize",
                    "error": "click solver returned no matches",
                    "challenge_expired": False,
                }
            )
            return result
        result["coords"] = [[round(x, 2), round(y, 2)] for x, y in coords]
        result["grid_indices"] = grid_indices
        result["stage"] = "click"
        if captcha_type == "nine":
            if not grid_indices:
                result.update(
                    {
                        "stage": "recognize",
                        "error": "nine captcha result is missing grid indices",
                        "challenge_expired": False,
                    }
                )
                return result
            cells = page.locator(".geetest_item_wrap")
            try:
                cell_count = int(cells.count())
            except Exception:
                cell_count = 0
            for index in grid_indices:
                if index < 0 or index >= cell_count:
                    result.update(
                        {
                            "stage": "detect_failed",
                            "error": f"九宫格索引越界: {index}",
                        }
                    )
                    return result
                cell_box = cells.nth(index).bounding_box()
                if not cell_box:
                    result.update(
                        {
                            "stage": "detect_failed",
                            "error": f"无法获取九宫格第 {index + 1} 格位置",
                        }
                    )
                    return result
                if _remaining_ms() <= 0:
                    return _timeout_result("click")
                _click_grid_cell_human(mouse, cell_box)
                remaining = deadline - time.time()
                if remaining <= 0:
                    return _timeout_result("click")
                time.sleep(min(random.uniform(0.07, 0.15), remaining))
        else:
            box = page.locator(".geetest_item_wrap").first.bounding_box()
            if not box:
                result.update(
                    {"stage": "detect_failed", "error": "无法获取点选图片位置"}
                )
                return result
            scale = float(box["width"]) / max(1.0, float(image_w))
            for cx, cy in coords:
                if _remaining_ms() <= 0:
                    return _timeout_result("click")
                px = float(box["x"]) + cx * scale
                py = float(box["y"]) + cy * scale
                _click_human(
                    mouse,
                    {"x": px - 1.0, "y": py - 1.0, "width": 2.0, "height": 2.0},
                )
                remaining = deadline - time.time()
                if remaining <= 0:
                    return _timeout_result("click")
                time.sleep(min(random.uniform(0.18, 0.32), remaining))

        result["stage"] = "submit"
        if _remaining_ms() <= 0:
            return _timeout_result("submit")
        try:
            page.wait_for_function(
                "() => { const c = document.querySelector('.geetest_commit');"
                " return !!c && !/(^|\\s)geetest_disable(\\s|$)/.test(c.className); }",
                timeout=max(1, _remaining_ms(min(3000, timeout_ms))),
            )
        except Exception:
            pass
        if _remaining_ms() <= 0:
            return _timeout_result("submit")
        try:
            commit = page.locator(".geetest_commit").first
            cbox = commit.bounding_box()
            if cbox:
                _click_human(mouse, cbox)
            else:
                commit.click(timeout=max(1, _remaining_ms(3000)))
        except Exception as exc:
            result.update(
                {"stage": "submit", "error": f"点击确认失败: {type(exc).__name__}: {exc}"}
            )
            return result

        result["stage"] = "wait_result"
        wait_deadline = min(deadline, time.time() + min(8.0, timeout_ms / 1000.0))
        tip = ""
        while time.time() < wait_deadline:
            cap = page.evaluate("window.__result")
            if cap and isinstance(cap, dict) and cap.get("geetest_validate"):
                return _success_from_capture(result, cap, captcha_type, challenge)
            err = page.evaluate("window.__error")
            if err:
                result.update(
                    {
                        "stage": "verify_failed",
                        "error": str(err),
                        "challenge_expired": True,
                    }
                )
                return result
            try:
                tip = str(
                    page.locator(".geetest_result_tip").first.inner_text(timeout=500)
                    or ""
                ).strip()
            except Exception:
                tip = ""
            if not tip:
                try:
                    body_text = page.locator("body").inner_text(timeout=500)
                except Exception:
                    body_text = ""
                if "验证失败" in body_text:
                    tip = "验证失败"
            if tip and any(word in tip for word in ("失败", "错误", "重试")):
                break
            remaining = wait_deadline - time.time()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))
        if _remaining_ms() <= 0:
            return _timeout_result("wait_result")
        result.update(
            {
                "stage": "verify_failed",
                "error": tip or "验证未通过",
                "challenge_expired": True,
            }
        )
        return result

    def solve(
        self,
        result: dict,
        gt: str,
        challenge: str,
        cfg: dict[str, str],
        headless: bool,
        timeout_ms: int,
        executable_path: str | None,
        click_solver=None,
        display_manager: _VirtualDisplay | None = None,
    ) -> dict:
        overall_deadline = time.time() + max(0.001, timeout_ms / 1000.0)

        def _remaining_ms(max_ms: int | None = None) -> int:
            remaining = int(max(0.0, (overall_deadline - time.time()) * 1000.0))
            if max_ms is not None:
                remaining = min(remaining, max_ms)
            return remaining

        def _bounded_sleep(seconds: float) -> None:
            remaining = overall_deadline - time.time()
            if remaining > 0:
                time.sleep(min(seconds, remaining))

        def _timeout_result(stage: str | None = None) -> dict:
            result.update(
                {
                    "stage": "timeout",
                    "timeout_stage": stage or result.get("stage") or "unknown",
                    "error": "Playwright 求解超时",
                    "challenge_expired": False,
                }
            )
            return result

        mouse_backend, display = _resolve_mouse_runtime(display_manager)
        if mouse_backend == "xdotool":
            # 系统级鼠标事件需要 Xvfb 中的有头 Chromium，忽略无头默认值。
            headless = False
        result["mouse_backend"] = mouse_backend
        browser = self._ensure_browser(headless, executable_path, display)
        ctx = None
        try:
            if _remaining_ms() <= 0:
                return _timeout_result("load_page")
            ctx_kwargs: dict = {
                "viewport": {"width": 1280, "height": 900},
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
            }
            if headless:
                ctx_kwargs["user_agent"] = _browser_user_agent(browser)
            ctx = browser.new_context(**ctx_kwargs)
            page = ctx.new_page()
            captured: dict = {"click_config": {}, "ajax": {}}

            def _on_response(resp):
                try:
                    url = str(resp.url or "")
                except Exception:
                    return
                if not any(key in url for key in ("/ajax.php", "/get.php")):
                    return
                if "geetest.com" not in url and "geevisit.com" not in url:
                    return
                try:
                    data = _parse_jsonp_data(resp.text())
                except Exception:
                    return
                if not isinstance(data, dict):
                    return
                if "/ajax.php" in url and isinstance(data.get("result"), str):
                    captured["ajax"] = data
                if "type=click" in url or (
                    "/get.php" in url
                    and isinstance(data.get("pic_type"), str)
                    and data.get("pic")
                ):
                    captured["click_config"] = data

            if hasattr(page, "on"):
                page.on("response", _on_response)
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
            goto_timeout = _remaining_ms(timeout_ms)
            if goto_timeout <= 0:
                return _timeout_result("load_page")
            try:
                page.goto(
                    f"{PAGE_ORIGIN}/",
                    wait_until="domcontentloaded",
                    timeout=max(1, goto_timeout),
                )
            except Exception as exc:
                if _remaining_ms() <= 0 or "timeout" in type(exc).__name__.lower():
                    result["load_error"] = f"{type(exc).__name__}: {exc}"
                    return _timeout_result("load_page")
                raise
            wait_ready_timeout = _remaining_ms(min(timeout_ms, 15000))
            if wait_ready_timeout <= 0:
                return _timeout_result("load_page")
            try:
                page.wait_for_function(
                    "window.__ready === true || window.__error !== null",
                    timeout=max(1, wait_ready_timeout),
                )
            except Exception:
                pass
            if page.evaluate("window.__error"):
                result.update(
                    {"stage": "captcha_error", "error": str(page.evaluate("window.__error"))}
                )
                return result
            if not page.evaluate("window.__ready"):
                if _remaining_ms() <= 0:
                    return _timeout_result("load_page")
                result.update({"stage": "not_ready", "error": "验证码组件未就绪"})
                return result

            if _remaining_ms() <= 0:
                return _timeout_result("click_radar")
            mouse = _create_mouse(page, mouse_backend, display)
            result["stage"] = "click_radar"
            btn = page.locator(".geetest_radar_btn")
            if btn.count() > 0:
                try:
                    box = btn.first.bounding_box()
                    if box:
                        _human_scan(mouse)
                        _click_human(mouse, box)
                    else:
                        btn.first.click(timeout=5000)
                except Exception:
                    pass

            result["stage"] = "wait_captcha"
            mode = ""
            wait_deadline = min(
                overall_deadline, time.time() + min(timeout_ms / 1000.0, 15.0)
            )
            while time.time() < wait_deadline:
                cap = page.evaluate("window.__result")
                if cap:
                    return _success_from_capture(result, cap, "success", challenge)
                err = page.evaluate("window.__error")
                if err:
                    result.update({"stage": "captcha_error", "error": str(err)})
                    return result
                try:
                    if page.locator(".geetest_slider_button").count() > 0:
                        mode = "slide"
                        break
                    if page.locator(".geetest_item_wrap").count() > 0:
                        mode = "click"
                        break
                except Exception:
                    pass
                remaining = wait_deadline - time.time()
                if remaining <= 0:
                    break
                time.sleep(min(0.25, remaining))
            if not mode:
                cap = page.evaluate("window.__result")
                if cap:
                    return _success_from_capture(result, cap, "success", challenge)
                if _remaining_ms() <= 0:
                    return _timeout_result("wait_captcha")
                result.update(
                    {"stage": "no_widget", "error": "未出现滑块或点选组件"}
                )
                return result
            if mode == "click":
                return self._solve_click_page(
                    page,
                    ctx,
                    mouse,
                    result,
                    click_solver,
                    captured,
                    challenge,
                    timeout_ms,
                    deadline=overall_deadline,
                )

            result["captcha_type"] = "slide"
            result["stage"] = "wait_slider"
            slider_timeout = _remaining_ms(min(timeout_ms, 15000))
            if slider_timeout <= 0:
                return _timeout_result("wait_slider")
            try:
                page.wait_for_selector(
                    ".geetest_slider_button",
                    state="visible",
                    timeout=max(1, slider_timeout),
                )
            except Exception:
                if _remaining_ms() <= 0:
                    return _timeout_result("wait_slider")
                result.update({"stage": "no_slider", "error": "未出现滑块"})
                return result

            # 等拼图块画布完成首轮渲染，避免把动画/逐块绘制中的临时轮廓当成稳定结果。
            _bounded_sleep(0.3)
            if _remaining_ms() <= 0:
                return _timeout_result("detect_failed")
            detect_started = time.time()
            detect_deadline = min(
                overall_deadline, detect_started + timeout_ms / 1000.0
            )
            info = None
            prev_key = None
            stable = 0
            while time.time() < detect_deadline:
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
                remaining = detect_deadline - time.time()
                if remaining <= 0:
                    break
                time.sleep(min(0.3, remaining))
            if _remaining_ms() <= 0:
                return _timeout_result("detect_failed")
            if not info or info.get("error") or info.get("left", -1) < 0:
                result.update(
                    {
                        "stage": "detect_failed",
                        "error": f"缺口检测失败: {info}",
                    }
                )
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
            if _remaining_ms() <= 0:
                return _timeout_result("drag")
            _approach(mouse, sx, sy)
            for _ in range(random.randint(3, 5)):
                if _remaining_ms() <= 0:
                    return _timeout_result("drag")
                mouse.move(
                    sx + random.uniform(-1.5, 1.5),
                    sy + random.uniform(-1.5, 1.5),
                    steps=1,
                )
                _bounded_sleep(random.uniform(0.12, 0.3))
            mouse.move(sx, sy, steps=1)
            _bounded_sleep(random.uniform(0.1, 0.2))
            if _remaining_ms() <= 0:
                return _timeout_result("drag")
            mouse.down()
            _bounded_sleep(random.uniform(0.08, 0.16))
            last_t = 0.0
            for x, dy, t in _human_track(distance):
                if _remaining_ms() <= 0:
                    mouse.up()
                    return _timeout_result("drag")
                mouse.move(sx + x, sy + dy, steps=1)
                dt = t - last_t
                last_t = t
                if dt > 0:
                    _bounded_sleep(dt)
            if _remaining_ms() <= 0:
                mouse.up()
                return _timeout_result("drag")
            _bounded_sleep(random.uniform(0.08, 0.18))
            mouse.up()
            if _remaining_ms() <= 0:
                return _timeout_result("drag")

            try:
                box2 = page.locator(".geetest_slider_button").first.bounding_box()
                if box2 and box:
                    result["slider_moved"] = round(box2["x"] - box["x"], 1)
            except Exception:
                pass

            result["stage"] = "wait_result"
            result_timeout = _remaining_ms(8000)
            if result_timeout <= 0:
                return _timeout_result("wait_result")
            try:
                page.wait_for_function(
                    "window.__result !== null || window.__error !== null",
                    timeout=max(1, result_timeout),
                )
            except Exception:
                pass
            cap = page.evaluate("window.__result")
            err = page.evaluate("window.__error")
            if cap and cap.get("geetest_validate"):
                return _success_from_capture(result, cap, "slide", challenge)
            if not err and _remaining_ms() <= 0:
                return _timeout_result("wait_result")
            tip = ""
            if not err:
                try:
                    tip = page.locator(".geetest_result_title").first.inner_text(
                        timeout=max(1, _remaining_ms(1000))
                    )
                except Exception:
                    pass
                if not tip and _remaining_ms() <= 0:
                    return _timeout_result("wait_result")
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


class _BrowserWorker:
    """单个 v3 浏览器 worker：独占线程、Xvfb 虚拟显示和持久化 Chromium 会话。"""

    def __init__(self, index: int, *, allow_existing_display: bool):
        self.index = index
        self._display = _VirtualDisplay(allow_existing_env=allow_existing_display)
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=f"captcha-v3-worker-{index}",
        )
        self._session: _BrowserSession | None = None

    def submit(
        self,
        result: dict,
        gt: str,
        challenge: str,
        cfg: dict[str, str],
        headless: bool,
        timeout_ms: int,
        executable_path: str | None,
        click_solver=None,
    ) -> concurrent.futures.Future:
        return self._executor.submit(
            self._solve,
            result,
            gt,
            challenge,
            cfg,
            headless,
            timeout_ms,
            executable_path,
            click_solver,
        )

    def _solve(
        self,
        result: dict,
        gt: str,
        challenge: str,
        cfg: dict[str, str],
        headless: bool,
        timeout_ms: int,
        executable_path: str | None,
        click_solver=None,
    ) -> dict:
        try:
            if self._session is None:
                self._session = _BrowserSession()
            return self._session.solve(
                result,
                gt,
                challenge,
                cfg,
                headless,
                timeout_ms,
                executable_path,
                click_solver=click_solver,
                display_manager=self._display,
            )
        except Exception as exc:
            if self._session is not None:
                self._session.close()
                self._session = None
            result.update({"stage": "exception", "error": f"{type(exc).__name__}: {exc}"})
            return result

    def _close_in_worker(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None
        self._display.stop()

    def close(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        try:
            future = self._executor.submit(self._close_in_worker)
            future.result(timeout=max(0.1, timeout))
        except Exception:
            self._display.stop()
        try:
            self._executor.shutdown(wait=wait, cancel_futures=True)
        except Exception:
            pass


class _BrowserWorkerPool:
    """固定数量的 v3 浏览器 worker；每个 worker 同时只处理一个任务。"""

    def __init__(self, worker_count: int):
        self.worker_count = max(1, int(worker_count))
        self._closed = False
        self._workers = [
            _BrowserWorker(
                index,
                allow_existing_display=(self.worker_count == 1),
            )
            for index in range(self.worker_count)
        ]
        # LifoQueue 让顺序请求优先复用最近空闲的 worker，
        # 只有并发请求时才启用其他 worker，避免无谓启动多个 Chromium。
        self._idle: queue.LifoQueue[_BrowserWorker] = queue.LifoQueue()
        for worker in reversed(self._workers):
            self._idle.put(worker)

    def solve(
        self,
        result: dict,
        gt: str,
        challenge: str,
        cfg: dict[str, str],
        headless: bool,
        timeout_ms: int,
        executable_path: str | None,
        click_solver=None,
    ) -> dict:
        if self._closed:
            raise RuntimeError("browser worker pool is shut down")
        worker = self._idle.get()
        try:
            future = worker.submit(
                result,
                gt,
                challenge,
                cfg,
                headless,
                timeout_ms,
                executable_path,
                click_solver,
            )
            return future.result()
        finally:
            self._idle.put(worker)

    def shutdown(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        self._closed = True
        per_worker_timeout = max(0.2, timeout / max(1, len(self._workers)))
        for worker in self._workers:
            worker.close(wait=wait, timeout=per_worker_timeout)


_browser_pool: _BrowserWorkerPool | None = None
_browser_pool_lock = threading.Lock()


def _get_browser_pool() -> _BrowserWorkerPool:
    global _browser_pool
    with _browser_pool_lock:
        if _browser_pool is None:
            _browser_pool = _BrowserWorkerPool(app_config.V3_WORKERS)
        return _browser_pool


def shutdown_browser_worker(*, wait: bool = True, timeout: float = 5.0) -> None:
    """关闭所有常驻浏览器 worker 及其独立虚拟显示。"""
    global _browser_pool
    with _browser_pool_lock:
        pool = _browser_pool
        _browser_pool = None
    if pool is not None:
        pool.shutdown(wait=wait, timeout=timeout)
    _stop_virtual_display()


atexit.register(shutdown_browser_worker, wait=False, timeout=3.0)


def solve_v3_with_playwright(
    gt: str,
    challenge: str,
    click_solver=None,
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
        timeout_ms = int(app_config.PLAYWRIGHT_TIMEOUT * 1000)
    if executable_path is None:
        executable_path = _find_chrome()

    try:
        pool = _get_browser_pool()
        return pool.solve(
            result,
            gt,
            challenge,
            cfg,
            bool(headless),
            timeout_ms,
            executable_path,
            click_solver,
        )
    except Exception as exc:
        result.update({"stage": "exception", "error": f"{type(exc).__name__}: {exc}"})
        return result
