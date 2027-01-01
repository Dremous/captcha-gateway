"""公开导航页：根路径展示管理后台、自助申请与打码接口入口。"""

from __future__ import annotations

import html


def render_landing(self_service_enabled: bool, public_base_url: str = "") -> str:
    raw_base = public_base_url.rstrip("/")
    api_base = f"{raw_base}/solve" if raw_base else "/solve"
    example_base = raw_base or "http://服务器地址:8000"
    configured_attr = "1" if raw_base else "0"
    escaped_api_base = html.escape(api_base, quote=True)
    escaped_example_base = html.escape(example_base, quote=True)
    example_base_span = (
        f'<span class="example-base" data-configured="{configured_attr}">'
        f"{escaped_example_base}</span>"
    )
    apply_status = (
        '<span class="pill ok">自助申请已开放</span>'
        if self_service_enabled
        else '<span class="pill muted">自助申请暂未开放</span>'
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>captcha-gateway · 导航</title>
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='16' fill='%234f46e5'/%3E%3Cpath d='M32 12l16 7v13c0 10-7 18-16 21-9-3-16-11-16-21V19l16-7z' fill='none' stroke='white' stroke-width='5' stroke-linejoin='round'/%3E%3Cpath d='M24 32l6 6 11-12' fill='none' stroke='white' stroke-width='5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f6fb;
      --card: #ffffff;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --primary: #4f46e5;
      --primary-dark: #3730a3;
      --soft: #eef2ff;
      --ok: #047857;
      --ok-bg: #ecfdf5;
      --warn: #92400e;
      --warn-bg: #fffbeb;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: var(--text);
      background:
        radial-gradient(900px 420px at 8% -10%, #e0e7ff 0%, transparent 60%),
        radial-gradient(800px 400px at 100% 0%, #dbeafe 0%, transparent 55%),
        var(--bg);
    }}
    .wrap {{ width: min(1060px, calc(100% - 40px)); margin: 0 auto; padding: 48px 0 56px; }}
    header {{ display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 40px; }}
    .brand {{ display: flex; align-items: center; gap: 12px; }}
    .brand-mark {{
      width: 42px; height: 42px; border-radius: 13px; display: grid; place-items: center;
      background: linear-gradient(135deg, #6366f1, #4338ca); color: #fff;
      box-shadow: 0 10px 24px rgba(79, 70, 229, .28);
    }}
    .brand-title {{ font-size: 16px; font-weight: 700; letter-spacing: -.01em; }}
    .brand-sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
    .pill {{ font-size: 12px; font-weight: 600; padding: 6px 11px; border-radius: 999px; white-space: nowrap; }}
    .pill.ok {{ color: var(--ok); background: var(--ok-bg); border: 1px solid #a7f3d0; }}
    .pill.muted {{ color: var(--warn); background: var(--warn-bg); border: 1px solid #fde68a; }}
    .hero {{ margin-bottom: 26px; }}
    .hero h1 {{ margin: 0 0 10px; font-size: clamp(30px, 5vw, 46px); letter-spacing: -.035em; line-height: 1.1; }}
    .hero p {{ margin: 0; max-width: 680px; color: var(--muted); font-size: 15px; line-height: 1.7; }}
    .nine {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 18px; }}
    .card {{
      position: relative; display: block; text-decoration: none; color: inherit;
      background: var(--card); border: 1px solid var(--border); border-radius: 18px;
      padding: 22px; box-shadow: 0 8px 26px rgba(15, 23, 42, .04);
      transition: transform .18s ease, box-shadow .18s ease, border-color .18s ease;
    }}
    .card:hover {{ transform: translateY(-2px); border-color: #c7d2fe; box-shadow: 0 14px 32px rgba(49, 46, 129, .10); }}
    .card-icon {{
      width: 38px; height: 38px; border-radius: 11px; display: grid; place-items: center;
      background: var(--soft); color: var(--primary); margin-bottom: 14px;
    }}
    .card h2 {{ margin: 0 0 7px; font-size: 17px; }}
    .card p {{ margin: 0 0 14px; color: var(--muted); font-size: 13px; line-height: 1.65; }}
    .card-path {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; font-weight: 600; color: var(--primary-dark); }}
    .card-link {{ display: inline-flex; align-items: center; gap: 6px; font-size: 13px; font-weight: 600; color: var(--primary); }}
    .panel {{
      background: var(--card); border: 1px solid var(--border); border-radius: 18px;
      padding: 22px; box-shadow: 0 8px 26px rgba(15, 23, 42, .04); margin-top: 16px;
    }}
    .panel-head {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }}
    .panel h2 {{ margin: 0 0 5px; font-size: 18px; }}
    .panel p {{ margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }}
    .endpoint-row {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .endpoint {{
      flex: 1 1 320px; padding: 11px 13px; border-radius: 10px; border: 1px solid var(--border);
      background: #f8fafc; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 13px; overflow-wrap: anywhere;
    }}
    .tag {{ font-size: 11px; font-weight: 700; color: var(--primary-dark); background: var(--soft); padding: 3px 8px; border-radius: 6px; }}
    button.copy {{
      border: 1px solid var(--border); background: #fff; color: var(--text); border-radius: 9px;
      padding: 8px 12px; font-size: 12px; font-weight: 600; cursor: pointer;
    }}
    button.copy:hover {{ border-color: #c7d2fe; color: var(--primary); }}
    pre {{
      margin: 12px 0 0; padding: 14px 15px; border-radius: 12px; overflow-x: auto;
      background: #0f172a; color: #e2e8f0; font-size: 12.5px; line-height: 1.65;
    }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
    .note {{
      margin-top: 16px; padding: 14px 16px; border-radius: 12px; border: 1px solid #fde68a;
      background: var(--warn-bg); color: #78350f; font-size: 13px; line-height: 1.65;
    }}
    .note strong {{ color: #92400e; }}
    .meta {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 14px; }}
    .meta-item {{ padding: 13px 14px; border-radius: 12px; background: #f8fafc; border: 1px solid var(--border); }}
    .meta-label {{ font-size: 11px; color: var(--muted); margin-bottom: 5px; }}
    .meta-value {{ font-size: 13px; font-weight: 600; }}
    footer {{ margin-top: 30px; text-align: center; color: var(--muted); font-size: 12px; }}
    @media (max-width: 820px) {{
      .nine {{ grid-template-columns: 1fr; }}
      .meta {{ grid-template-columns: 1fr; }}
      .wrap {{ width: min(100% - 28px, 1060px); padding-top: 28px; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <span class="brand-mark">
          <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 3l7 3v6c0 4.5-3 8-7 9.5C8 20 5 16.5 5 12V6l7-3z"/>
            <path d="M9 12l2 2 4-4"/>
          </svg>
        </span>
        <div>
          <div class="brand-title">captcha-gateway</div>
          <div class="brand-sub">验证码适配网关</div>
        </div>
      </div>
      {apply_status}
    </header>

    <section class="hero">
      <h1>打码入口导航</h1>
      <p>按「自定义打码接口规范」提供极验 v3 / v4 验证码适配服务。选择下方入口进入管理后台、申请 API Key，或直接调用打码接口。</p>
    </section>

    <div class="nine">
      <a class="card" href="/admin">
        <span class="card-icon">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>
            <rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>
          </svg>
        </span>
        <h2>管理后台</h2>
        <p>查看仪表盘、管理 API Key、打码记录、错误日志与免鉴权设置。</p>
        <div class="card-path">/admin</div>
      </a>

      <a class="card" href="/apply">
        <span class="card-icon">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <circle cx="7.5" cy="15.5" r="4.5"/><path d="M10.7 12.3L20 3m-4 4l3 3m-6 0l2 2"/>
          </svg>
        </span>
        <h2>申请 API Key</h2>
        <p>填写应用名称和用途说明，立即获取属于自己的 API Key，完整 Key 只显示一次。</p>
        <div class="card-path">/apply</div>
      </a>

      <div class="card">
        <span class="card-icon">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M5 6h14M5 12h14M5 18h9"/><circle cx="3" cy="6" r="0.6" fill="currentColor" stroke="none"/>
            <circle cx="3" cy="12" r="0.6" fill="currentColor" stroke="none"/><circle cx="3" cy="18" r="0.6" fill="currentColor" stroke="none"/>
          </svg>
        </span>
        <h2>打码接口</h2>
        <p>支持 v3 / v4；请求头携带 <code>X-API-Key</code>，也可以由管理员配置本机或子网免鉴权。</p>
        <div class="card-path">GET /solve</div>
      </div>
    </div>

    <section class="panel">
      <div class="panel-head">
        <div>
          <h2>接口地址</h2>
          <p>所有打码请求统一发送到 <code>/solve</code>，通过查询参数 <code>version</code> 选择 v3 或 v4。</p>
        </div>
      </div>
      <div class="endpoint-row">
        <div class="endpoint"><span class="tag">GET</span> <span id="api-base" data-configured="{configured_attr}">{escaped_api_base}</span></div>
        <button class="copy" type="button" data-copy-target="api-base">复制地址</button>
      </div>
      <div class="meta">
        <div class="meta-item"><div class="meta-label">v3 参数</div><div class="meta-value">gt、challenge</div></div>
        <div class="meta-item"><div class="meta-label">v4 参数</div><div class="meta-value">captcha_id、risk_type、user_info</div></div>
        <div class="meta-item"><div class="meta-label">鉴权请求头</div><div class="meta-value">X-API-Key: cgw_…</div></div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <div>
          <h2>调用示例</h2>
          <p>把示例中的 Key 替换为你在管理后台或自助申请页获得的完整 Key。</p>
        </div>
      </div>
      <pre><code id="curl-v4">curl -H "X-API-Key: cgw_你的Key" \\
  "{example_base_span}/solve?version=4&amp;captcha_id=你的captcha_id&amp;risk_type=slide"</code></pre>
      <pre><code id="curl-v3">curl -H "X-API-Key: cgw_你的Key" \\
  "{example_base_span}/solve?version=3&amp;gt=你的gt&amp;challenge=你的challenge"</code></pre>
      <div class="note">
        <strong>路径已调整：</strong>根路径 <code>/</code> 仅用于导航，不再受理打码请求。请把上游系统中的自定义打码地址改为 <code>{example_base_span}/solve</code>。
      </div>
    </section>

    <footer>captcha-gateway · 自定义打码接口适配服务</footer>
  </div>
  <script>
    (function () {{
      var apiBase = document.getElementById('api-base');
      if (apiBase && apiBase.getAttribute('data-configured') !== '1') {{
        apiBase.textContent = window.location.origin + '/solve';
        document.querySelectorAll('.example-base').forEach(function (el) {{
          el.textContent = window.location.origin;
        }});
      }}
      document.querySelectorAll('button.copy').forEach(function (btn) {{
        btn.addEventListener('click', function () {{
          var target = document.getElementById(btn.getAttribute('data-copy-target'));
          if (!target) return;
          var text = target.textContent || '';
          var done = function () {{
            var old = btn.textContent;
            btn.textContent = '已复制';
            window.setTimeout(function () {{ btn.textContent = old; }}, 1500);
          }};
          if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(text).then(done).catch(function () {{}});
          }} else {{
            var area = document.createElement('textarea');
            area.value = text;
            document.body.appendChild(area);
            area.select();
            try {{ document.execCommand('copy'); done(); }} catch (e) {{}}
            document.body.removeChild(area);
          }}
        }});
      }});
    }})();
  </script>
</body>
</html>
"""
