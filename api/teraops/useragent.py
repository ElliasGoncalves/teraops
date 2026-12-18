"""Turn a browser user agent into a short label such as "Edge on Windows" or "Safari on iPhone".

Deliberately small: a few ordered checks cover the browsers and systems that matter for sign-in lists. The raw
string is always kept next to the label.
"""

from __future__ import annotations

import re

# Order matters: Edge and Opera also say "Chrome", Chrome also says "Safari", iOS browsers all use WebKit.
_BROWSERS: list[tuple[str, str]] = [
    (r"\bEdg(?:e|A|iOS)?/", "Edge"),
    (r"\bOPR/|\bOpera\b", "Opera"),
    (r"\bSamsungBrowser/", "Samsung Internet"),
    (r"\bFirefox/|\bFxiOS/", "Firefox"),
    (r"\bCriOS/", "Chrome"),
    (r"\bChrome/|\bChromium/", "Chrome"),
    (r"\bVersion/[\d.]+.*\bSafari/", "Safari"),
]

_SYSTEMS: list[tuple[str, str]] = [
    (r"\biPhone\b", "iPhone"),
    (r"\biPad\b", "iPad"),
    (r"\bAndroid\b", "Android"),
    (r"\bCrOS\b", "ChromeOS"),
    (r"\bWindows\b", "Windows"),
    (r"\bMac OS X\b|\bMacintosh\b", "macOS"),
    (r"\bLinux\b", "Linux"),
]

_TOOLS: list[tuple[str, str]] = [
    (r"^curl/", "curl"),
    (r"python-httpx|python-requests|aiohttp", "Python script"),
    (r"PowerShell", "PowerShell"),
]


def _first(patterns: list[tuple[str, str]], ua: str) -> str | None:
    for pattern, name in patterns:
        if re.search(pattern, ua):
            return name
    return None


def describe(user_agent: str | None) -> str:
    ua = (user_agent or "").strip()
    if not ua:
        return "Unknown browser"
    tool = _first(_TOOLS, ua)
    if tool:
        return tool
    browser = _first(_BROWSERS, ua)
    system = _first(_SYSTEMS, ua)
    if browser and system:
        return f"{browser} on {system}"
    if browser:
        return browser
    if system:
        return f"Browser on {system}"
    return "Unknown browser"
