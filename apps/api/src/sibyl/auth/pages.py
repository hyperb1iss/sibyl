"""The few pages the server draws itself: approving a device and MCP sign-in.

They carry no script and load nothing from anywhere else, so they work on a
server with no web app and under a strict content security policy.
"""

from html import escape

from starlette.requests import Request
from starlette.responses import HTMLResponse

# docs/public/brand/sibyl-logo-dark.svg, with the ink part following the theme.
LOGO = (
    '<svg class="logo" viewBox="0 0 662 270" role="img" aria-label="Sibyl">'
    '<path fill="#e135ff" d="M98.56 1.96A14.74 14.74 0 0 0 83.82 1.96L19.16 39.29L18.41 40.59L60.34 '
    "64.82L61.09 63.52L91.19 46.15L160.27 86.02A14.74 14.74 0 0 0 182.38 73.25L182.38 58.86A14.74 "
    '14.74 0 0 0 175.01 46.1Z"/>'
    '<path class="floor" d="M83.82 204.04A14.74 14.74 0 0 0 98.56 204.04L163.22 166.71L163.97 '
    "165.41L122.04 141.18L121.29 142.48L91.19 159.85L22.11 119.98A14.74 14.74 0 0 0 0 132.75L0 "
    '147.14A14.74 14.74 0 0 0 7.37 159.9Z"/>'
    '<path class="ink" d="M19.16 39.29L7.37 46.1A14.74 14.74 0 0 0 0 58.86L0 63.95A14.74 14.74 0 0 0 '
    "7.37 76.72L163.22 166.71L175.01 159.9A14.74 14.74 0 0 0 182.38 147.14L182.38 142.05A14.74 14.74 "
    "0 0 0 175.01 129.28ZM228.9 0.62A4.92 4.92 0 0 0 224 0.68L204.74 11.8A4.92 4.92 0 0 0 202.34 "
    "16.07L202.34 38.32A4.92 4.92 0 0 0 204.84 42.53L224.1 53.65A4.92 4.92 0 0 0 229 53.59L248.26 "
    "42.47A4.92 4.92 0 0 0 250.66 38.2L250.66 15.96A4.92 4.92 0 0 0 248.16 11.74ZM211 66h31a7 7 0 0 1 "
    "7 7v126a7 7 0 0 1 -7 7h-31a7 7 0 0 1 -7 -7v-126a7 7 0 0 1 7 -7ZM278 0L309 0A7 7 0 0 1 316 7L316 "
    "49A7 7 0 0 0 323 56L355.5 56A66.5 66.5 0 0 1 422 122.5L422 139.5A66.5 66.5 0 0 1 355.5 206L337.5 "
    "206A66.5 66.5 0 0 1 271 139.5L271 7A7 7 0 0 1 278 0ZM337.5 101A21.5 21.5 0 0 0 316 122.5L316 "
    "139.5A21.5 21.5 0 0 0 337.5 161L355.5 161A21.5 21.5 0 0 0 377 139.5L377 122.5A21.5 21.5 0 0 0 "
    "355.5 101ZM451 56L482 56A7 7 0 0 1 489 63L489 139.5A21.5 21.5 0 0 0 510.5 161L543 161A7 7 0 0 0 "
    "550 154L550 63A7 7 0 0 1 557 56L588 56A7 7 0 0 1 595 63L595 203.5A66.5 66.5 0 0 1 528.5 270L475.75 "
    "270A7 7 0 0 1 468.75 263L468.75 232A7 7 0 0 1 475.75 225L540.5 225A9.5 9.5 0 0 0 540.5 206L510.5 "
    "206A66.5 66.5 0 0 1 444 139.5L444 63A7 7 0 0 1 451 56ZM624 0h31a7 7 0 0 1 7 7v192a7 7 0 0 1 -7 "
    '7h-31a7 7 0 0 1 -7 -7v-192a7 7 0 0 1 7 -7Z"/>'
    "</svg>"
)

_CSS = """
:root {
  color-scheme: dark;
  --page: #07050d; --row: #130c26; --field: #1d1338; --hover: #2a1d4d;
  --text: #f4f0ff; --soft: #b3a8cf; --mark: #80ffea; --floor: #80ffea;
}
@media (prefers-color-scheme: light) {
  :root {
    color-scheme: light;
    --page: #f3eeff; --row: #ffffff; --field: #e6dcfb; --hover: #cbbcf0;
    --text: #120a24; --soft: #574a78; --mark: #08727e; --floor: #0fa9b8;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 12vh 20px 48px; background: var(--page); color: var(--text);
  font: 17px/1.5 Saira, system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif;
}
main { max-width: 440px; margin: 0 auto; }
.logo { display: block; width: 118px; margin-bottom: 44px; }
.logo .ink { fill: var(--text); }
.logo .floor { fill: var(--floor); }
h1 { margin: 0; font-size: 42px; line-height: 1; font-weight: 800; letter-spacing: -0.02em; text-wrap: balance; }
.sub { margin: 14px 0 0; font-size: 19px; color: var(--soft); }
.sub strong { color: var(--text); }
form { margin: 0; }
form:first-of-type, .facts, .error { margin-top: 28px; }
.facts { display: grid; gap: 4px; }
.facts + form { margin-top: 4px; }
.facts div, .choice { padding: 14px 20px; background: var(--row); }
.facts dt { color: var(--soft); }
.facts dd { margin: 0; font-size: 21px; font-weight: 650; overflow-wrap: anywhere; }
label { display: block; margin-top: 18px; font-weight: 600; }
input:not([type=radio]), textarea {
  display: block; width: 100%; margin-top: 6px; padding: 13px 16px; border: 0;
  background: var(--field); color: var(--text); font: inherit; font-size: 19px;
}
input[name=user_code] { font: 600 26px/1.2 'Fira Code', ui-monospace, monospace; }
code { font: 600 0.95em 'Fira Code', ui-monospace, monospace; color: var(--mark); overflow-wrap: anywhere; }
textarea { min-height: 88px; resize: vertical; }
::placeholder { color: var(--soft); opacity: 1; }
.choice { display: flex; align-items: center; gap: 14px; margin-top: 4px; min-height: 60px; font-size: 19px; cursor: pointer; }
.choice:hover { background: var(--hover); }
.choice:has(:checked) { background: #e135ff; color: #07050d; }
.choice input { width: 20px; height: 20px; margin: 0; accent-color: #07050d; }
.choice span { font-weight: 400; }
button, .button {
  display: block; width: 100%; min-height: 54px; margin-top: 20px; padding: 13px 20px; border: 0;
  background: #e135ff; color: #07050d; font: inherit; font-size: 19px; font-weight: 700;
  text-align: center; text-decoration: none; cursor: pointer;
}
button:hover, .button:hover { background: #ee7bff; }
.secondary { margin-top: 4px; background: var(--row); color: var(--text); }
.secondary:hover { background: var(--hover); }
.or { margin: 24px 0 0; color: var(--soft); }
.or + .secondary { margin-top: 8px; }
.error { padding: 18px 20px; background: #ff6363; color: #07050d; font-weight: 600; }
.block { padding: 30px 28px 34px; color: #07050d; }
.block p { margin: 12px 0 0; font-size: 21px; font-weight: 500; }
.good { background: #50fa7b; }
.bad { background: #ff6363; }
a { color: var(--text); text-underline-offset: 4px; }
p a { display: inline-block; padding: 10px 0; }
:focus-visible { outline: 3px solid var(--mark); outline-offset: 2px; }
"""


def render_page(title: str, body: str) -> str:
    """A whole page. ``title`` is text; ``body`` is markup the caller escaped."""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{escape(title)} | Sibyl</title>
  <style>{_CSS}</style>
</head>
<body>
  <main>
    {LOGO}
    {body}
  </main>
</body>
</html>
"""


def render_heading(title: str, detail: str = "") -> str:
    """The big line, and ``detail`` below it as markup the caller escaped."""
    sub = f'<p class="sub">{detail}</p>' if detail else ""
    return f"<h1>{escape(title)}</h1>{sub}"


def render_outcome(title: str, message: str, *, good: bool) -> str:
    """How something ended, as one solid block."""
    return (
        f'<div class="block {"good" if good else "bad"}">'
        f"<h1>{escape(title)}</h1><p>{escape(message)}</p></div>"
    )


def render_error(message: str) -> str:
    return f'<div class="error" role="alert">{escape(message)}</div>'


def page_response(html: str) -> HTMLResponse:
    """A page whose buttons grant access, so no other site may frame it."""
    return HTMLResponse(
        html,
        headers={
            "Content-Security-Policy": "frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
        },
    )


def posted_from_elsewhere(request: Request) -> bool:
    """Whether the browser says a form came from another origin.

    Every form these pages post must check it. SameSite=Lax keeps the session
    cookie from other sites, but a sibling subdomain is the same site and its
    form carries the cookie. A client that sends no such header is not a
    browser and holds no one's cookie.
    """
    return request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")


def posted_from_elsewhere_response() -> HTMLResponse:
    return HTMLResponse(
        render_page(
            "Sign in",
            render_outcome(
                "not from here.", "Submit this form from the Sibyl sign-in page.", good=False
            ),
        ),
        status_code=403,
    )
