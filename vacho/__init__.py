"""Vacho — fun way of running ads.

MCP server for analysing a client's ads (Meta, GA4, Google Ads).
Read-only by default; guarded write tools are opt-in (see vacho/writes).
"""

import os

# Local-first: no network calls other than the ad platforms you configure.
# FastMCP otherwise checks PyPI for updates on start and shows a promo banner.
# setdefault → you can still override these in your shell if you want.
os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")
os.environ.setdefault("FASTMCP_SHOW_SERVER_BANNER", "false")
os.environ.setdefault("FASTMCP_TELEMETRY_MODE", "off")

APP_NAME = "Vacho"
TAGLINE = "fun way of running ads"
__version__ = "0.47.0"
