"""Vacho's Google Ads matrix: what the Google lab (vacho/gads_lab.py) saw for each campaign type × bidding
strategy on a Google Ads test account. Filled from real runs pasted in the chat (`vacho lab --matriz` on the
Google lab profile); a combo missing here is "por validar".

Each entry: status (ok | rejected | setup), code / subcode (Google's error family and value) and the date.
"""
UPDATED: str | None = None
RESULTS: dict[str, dict] = {}
