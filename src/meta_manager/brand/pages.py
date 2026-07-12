"""Branded HTML pages for docs, legal, and consent (open-source package)."""

from __future__ import annotations

from html import escape


def _layout(
    *,
    title: str,
    body: str,
    base_url: str,
    active: str | None = None,
) -> str:
    base = escape(base_url.rstrip("/"))
    nav = [
        ("docs", "Docs", f"{base}/docs"),
        ("terms", "Terms", f"{base}/legal/terms"),
        ("privacy", "Privacy", f"{base}/legal/privacy"),
        ("brand", "Brand", f"{base}/brand"),
    ]
    links = []
    for key, label, href in nav:
        cls = ' class="active"' if key == active else ""
        links.append(f'<a href="{escape(href)}"{cls}>{escape(label)}</a>')
    nav_html = " · ".join(links)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <meta name="color-scheme" content="light dark"/>
  <title>{escape(title)} · Meta MCP Manager</title>
  <link rel="icon" href="{base}/static/favicon.svg" type="image/svg+xml"/>
  <link rel="apple-touch-icon" href="{base}/static/logo.svg"/>
  <style>
    :root {{
      --bg: #0b1220;
      --card: #111827;
      --text: #e5e7eb;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --border: #1f2937;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: radial-gradient(1200px 600px at 10% -10%, #1e293b 0%, var(--bg) 55%);
      color: var(--text); line-height: 1.55; min-height: 100vh;
    }}
    header {{
      display: flex; align-items: center; gap: .75rem;
      padding: 1.25rem 1.5rem; border-bottom: 1px solid var(--border);
      backdrop-filter: blur(8px); position: sticky; top: 0; background: rgba(11,18,32,.85);
    }}
    header img {{ width: 40px; height: 40px; border-radius: 10px; }}
    header .brand {{ font-weight: 700; letter-spacing: -.02em; }}
    header nav {{ margin-left: auto; font-size: .9rem; color: var(--muted); }}
    header nav a {{ color: var(--muted); text-decoration: none; margin-left: .25rem; }}
    header nav a:hover, header nav a.active {{ color: var(--accent); }}
    main {{ max-width: 44rem; margin: 0 auto; padding: 2rem 1.25rem 4rem; }}
    .card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 16px;
      padding: 1.5rem 1.35rem; box-shadow: 0 20px 50px rgba(0,0,0,.25);
    }}
    h1 {{ font-size: 1.45rem; margin: 0 0 .75rem; letter-spacing: -.02em; }}
    h2 {{ font-size: 1.05rem; margin: 1.5rem 0 .5rem; color: #f8fafc; }}
    p, li {{ color: var(--muted); }}
    code, pre {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: .88em;
    }}
    code {{ background: #0f172a; padding: .1rem .35rem; border-radius: 4px; color: #e2e8f0; }}
    pre {{
      background: #0f172a; border: 1px solid var(--border); border-radius: 10px;
      padding: 1rem; overflow-x: auto; color: #e2e8f0;
    }}
    a {{ color: var(--accent); }}
    .muted {{ color: var(--muted); font-size: .9rem; }}
    ul {{ padding-left: 1.2rem; }}
    footer {{ margin-top: 2rem; font-size: .85rem; color: #64748b; text-align: center; }}
  </style>
</head>
<body>
  <header>
    <img src="{base}/static/logo.svg" width="40" height="40" alt="Meta MCP Manager logo"/>
    <div class="brand">Meta MCP Manager</div>
    <nav>{nav_html}</nav>
  </header>
  <main>
    <div class="card">
      {body}
    </div>
    <footer>
      Open source MCP control plane · MIT License ·
      <a href="{base}/static/logo.svg">Logo (SVG)</a>
    </footer>
  </main>
</body>
</html>"""


def docs_page(base_url: str) -> str:
    b = base_url.rstrip("/")
    body = f"""
      <h1>Documentation</h1>
      <p>Self-hosted hub that unifies many MCP servers behind one Streamable HTTP endpoint
      with retrieval-first tools and OAuth (inbound + outbound).</p>

      <h2>Connect a client</h2>
      <p>MCP URL:</p>
      <pre>{escape(b)}/mcp</pre>
      <p>Local/dev with API key:</p>
      <pre>Authorization: Bearer &lt;META_API_KEY&gt;</pre>
      <p>Claude / ChatGPT: paste the MCP URL; the client discovers OAuth metadata automatically.</p>

      <h2>Discovery endpoints</h2>
      <ul>
        <li><code>/.well-known/oauth-protected-resource</code></li>
        <li><code>/.well-known/oauth-authorization-server</code></li>
        <li><code>/oauth/register</code> (Dynamic Client Registration)</li>
        <li><code>/oauth/authorize</code> · <code>/oauth/token</code></li>
      </ul>

      <h2>Meta tools</h2>
      <ul>
        <li><code>search_tools</code> · <code>get_tool_schema</code> · <code>call_tool</code></li>
        <li><code>list_servers</code> · <code>list_tools</code> · <code>stats</code></li>
        <li><code>manage_servers</code> · <code>manage_auth</code> (require <code>meta:admin</code>)</li>
      </ul>

      <h2>Scopes</h2>
      <ul>
        <li><code>meta:read</code> — catalog (search/list/schema)</li>
        <li><code>meta:invoke</code> — call upstream tools (when enforce mode on)</li>
        <li><code>meta:admin</code> — manage servers and upstream OAuth</li>
      </ul>

      <h2>Environment</h2>
      <pre>META_PUBLIC_URL=https://your-host
META_API_KEY=...
META_OAUTH_PASSWORD=...   # optional consent password
META_CONFIG=./mcp.json</pre>
      <p class="muted">See the project README for Docker and full configuration.</p>
    """
    return _layout(title="Docs", body=body, base_url=base_url, active="docs")


def terms_page(base_url: str) -> str:
    body = """
      <h1>Terms of Service</h1>
      <p style="background:#422006;color:#fde68a;padding:.65rem .8rem;border-radius:8px;font-size:.9rem">
        <strong>Operator notice:</strong> this is a self-host open-source template, not formal legal counsel.
        Replace this page before offering a commercial hosted service.
      </p>
      <p class="muted">Open-source software notice — not legal advice. Adapt for your deployment.</p>
      <p>Meta MCP Manager is provided under the MIT License as-is, without warranty of any kind.</p>
      <h2>Self-hosted responsibility</h2>
      <p>If you run this software, <strong>you</strong> are the operator. You are responsible for:</p>
      <ul>
        <li>Access control (API keys, OAuth passwords, network exposure)</li>
        <li>Compliance with third-party MCP providers you connect</li>
        <li>Data protection for logs, tokens, and tool outputs stored on your systems</li>
      </ul>
      <h2>No official affiliation</h2>
      <p>This project is not affiliated with Anthropic, OpenAI, or any upstream MCP vendor
      unless explicitly stated by those parties.</p>
      <h2>Acceptable use</h2>
      <p>Do not use this software to violate laws, abuse third-party APIs, or bypass security controls.</p>
    """
    return _layout(title="Terms", body=body, base_url=base_url, active="terms")


def privacy_page(base_url: str) -> str:
    body = """
      <h1>Privacy policy</h1>
      <p style="background:#422006;color:#fde68a;padding:.65rem .8rem;border-radius:8px;font-size:.9rem">
        <strong>Operator notice:</strong> this is a self-host open-source template.
        The package does not phone home; your deployment may process third-party data via connected MCPs.
      </p>
      <p class="muted">For self-hosted open-source deployments. Replace if you offer a hosted service.</p>
      <h2>What this software stores</h2>
      <p>When you run Meta MCP Manager on your infrastructure, data typically stays on that host:</p>
      <ul>
        <li>Upstream MCP configuration (<code>mcp.json</code>)</li>
        <li>OAuth tokens for upstream servers (encrypted at rest when configured)</li>
        <li>Inbound OAuth clients, codes, and access tokens for connecting AI clients</li>
        <li>Activity log in SQLite (<code>activity.db</code>): each meta-tool call, actor (OAuth client name / API key), duration, arg keys only</li>
      </ul>
      <h2>What we (the OSS authors) collect</h2>
      <p>The open-source package does <strong>not</strong> phone home. There is no built-in telemetry
      to the project maintainers.</p>
      <h2>Third parties</h2>
      <p>When you connect upstream MCPs (e.g. Logfire, GitHub), those providers process data under
      their own policies. Review each provider before connecting.</p>
      <h2>Contact</h2>
      <p>For issues with a particular deployment, contact the operator of that instance.</p>
    """
    return _layout(title="Privacy", body=body, base_url=base_url, active="privacy")


def brand_page(base_url: str) -> str:
    b = base_url.rstrip("/")
    body = f"""
      <h1>Brand assets</h1>
      <p>Logo for connectors, docs, and README (MIT with the project).</p>
      <p style="text-align:center;margin:1.5rem 0">
        <img src="{escape(b)}/static/logo.svg" width="128" height="128" alt="Meta MCP Manager logo"
             style="border-radius:28px;border:1px solid #1f2937"/>
      </p>
      <ul>
        <li><a href="{escape(b)}/static/logo.svg">logo.svg</a> — primary app icon (128 viewBox)</li>
        <li><a href="{escape(b)}/static/favicon.svg">favicon.svg</a> — compact mark</li>
      </ul>
      <h2>Connector metadata fields</h2>
      <pre>logo_uri: {escape(b)}/static/logo.svg
resource: {escape(b)}/mcp
resource_documentation: {escape(b)}/docs
resource_tos_uri: {escape(b)}/legal/terms
resource_policy_uri: {escape(b)}/legal/privacy</pre>
      <p class="muted">Use a stable HTTPS origin in production (not a disposable tunnel URL).</p>
    """
    return _layout(title="Brand", body=body, base_url=base_url, active="brand")


def home_page(base_url: str, *, stats: dict | None = None) -> str:
    b = base_url.rstrip("/")
    st = stats or {}
    body = f"""
      <h1>Meta MCP Manager</h1>
      <p>Open-source control plane for many MCP servers — one endpoint, search-first tools,
      inbound OAuth for Claude/ChatGPT, outbound OAuth for upstreams.</p>
      <pre>MCP URL
{escape(b)}/mcp</pre>
      <p class="muted">Servers: {st.get("servers", "—")} · Tools: {st.get("tools", "—")} ·
      Healthy: {st.get("healthy", "—")}</p>
      <h2>Quick links</h2>
      <ul>
        <li><a href="{escape(b)}/docs">Documentation</a></li>
        <li><a href="{escape(b)}/brand">Logo &amp; connector assets</a></li>
        <li><a href="{escape(b)}/.well-known/oauth-protected-resource">Protected resource metadata</a></li>
        <li><a href="{escape(b)}/health">Health JSON</a></li>
      </ul>
    """
    return _layout(title="Home", body=body, base_url=base_url)


def consent_html(
    *,
    pending_id: str,
    client_name: str,
    scopes: list[str],
    base_url: str,
    error: str | None = None,
) -> str:
    base = escape(base_url.rstrip("/"))
    err = (
        f'<p style="color:#f87171;background:#450a0a;padding:.6rem .75rem;border-radius:8px">{escape(error)}</p>'
        if error
        else ""
    )
    scope_list = "".join(f"<li><code>{escape(s)}</code></li>" for s in scopes)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Authorize · Meta MCP Manager</title>
  <link rel="icon" href="{base}/static/favicon.svg" type="image/svg+xml"/>
  <style>
    body {{
      margin: 0; min-height: 100vh; display: grid; place-items: center;
      font-family: ui-sans-serif, system-ui, sans-serif;
      background: radial-gradient(900px 500px at 50% -20%, #1e293b, #0b1220 60%);
      color: #e5e7eb; padding: 1rem;
    }}
    .card {{
      width: min(26rem, 100%); background: #111827; border: 1px solid #1f2937;
      border-radius: 16px; padding: 1.5rem; box-shadow: 0 24px 60px rgba(0,0,0,.35);
    }}
    .head {{ display: flex; gap: .75rem; align-items: center; margin-bottom: 1rem; }}
    .head img {{ width: 48px; height: 48px; border-radius: 12px; }}
    h1 {{ font-size: 1.15rem; margin: 0; }}
    p {{ color: #94a3b8; line-height: 1.5; margin: .4rem 0; }}
    ul {{ color: #cbd5e1; }}
    input[type=password] {{
      width: 100%; padding: .7rem .8rem; border-radius: 10px; border: 1px solid #334155;
      background: #0f172a; color: #f8fafc; font-size: 1rem; box-sizing: border-box;
    }}
    button {{
      width: 100%; margin-top: .65rem; padding: .75rem; border: 0; border-radius: 10px;
      font-weight: 650; cursor: pointer; font-size: .95rem;
    }}
    .ok {{ background: linear-gradient(135deg,#38bdf8,#818cf8); color: #0f172a; }}
    .no {{ background: #1e293b; color: #e2e8f0; }}
    .hint {{ font-size: .8rem; color: #64748b; }}
    a {{ color: #38bdf8; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="head">
      <img src="{base}/static/logo.svg" width="48" height="48" alt=""/>
      <div>
        <h1>Authorize Meta MCP</h1>
        <p class="hint">Open-source MCP control plane</p>
      </div>
    </div>
    <p><b>{escape(client_name)}</b> wants to access tools via your Meta hub.</p>
    <p>Requested scopes:</p>
    <ul>{scope_list}</ul>
    {err}
    <form method="post" action="/oauth/authorize" id="consent-form">
      <input type="hidden" name="pending_id" value="{escape(pending_id)}"/>
      <label class="hint">Owner password — use: META_OAUTH_PASSWORD or META_API_KEY</label>
      <input type="password" name="password" required autocomplete="current-password" placeholder="Password" autofocus/>
      <button class="ok" type="submit" name="decision" value="approve">Authorize</button>
      <button class="no" type="submit" name="decision" value="deny">Deny</button>
    </form>
    <p class="hint" style="margin-top:1rem">
      After Authorize you should leave this page and return to the client app.
      If nothing happens, check the browser console for CSP blocks, then retry once.
    </p>
    <p class="hint" style="margin-top:1rem">
      <a href="{base}/legal/privacy">Privacy</a> ·
      <a href="{base}/legal/terms">Terms</a> ·
      <a href="{base}/docs">Docs</a>
    </p>
  </div>
</body>
</html>"""


def session_gone_html(*, base_url: str) -> str:
    """Friendly page when consent was already submitted or expired."""
    base = escape(base_url.rstrip("/"))
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Session done · Meta MCP</title>
  <link rel="icon" href="{base}/static/favicon.svg" type="image/svg+xml"/>
  <style>
    body {{
      margin: 0; min-height: 100vh; display: grid; place-items: center;
      font-family: ui-sans-serif, system-ui, sans-serif;
      background: #0b1220; color: #e5e7eb; padding: 1rem;
    }}
    .card {{
      width: min(26rem, 100%); background: #111827; border: 1px solid #1f2937;
      border-radius: 16px; padding: 1.5rem;
    }}
    h1 {{ font-size: 1.1rem; margin: 0 0 .75rem; }}
    p {{ color: #94a3b8; line-height: 1.5; }}
    a {{ color: #38bdf8; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Authorization already finished</h1>
    <p>
      This consent session was already used or expired (common after double-click
      or refreshing the form).
    </p>
    <p>
      If Claude/ChatGPT still shows an error, start a <b>new</b> connect from the
      client. Do not resubmit this page.
    </p>
    <p class="hint"><a href="{base}/docs">Docs</a></p>
  </div>
</body>
</html>"""
