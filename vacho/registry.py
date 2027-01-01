"""Builds and caches API sources per client.

Decision: sources are created lazily on first use and cached per client, so
the server starts instantly even if one platform is misconfigured, and tests
can inject fakes by subclassing / overriding the factory methods.
"""

from __future__ import annotations

from pathlib import Path

from .config import ClientConfigs, Settings
from .month_guard import project
from .sources.ga4 import GA4Source, build_ga4_client
from .sources.google_ads import GoogleAdsSource, build_google_ads_client
from .sources.meta import MetaSource
from .sources.meta_http import MetaReadClient
from .store import Store
from .writes.changelog import Changelog
from .writes.meta_write import MetaWriteClient, MetaWriter


class Registry:
    def __init__(self, configs: ClientConfigs | None = None):
        self.configs = configs or ClientConfigs()
        self._cache: dict[tuple[str, str], object] = {}

    @property
    def store(self) -> Store:
        return Store(self.configs.data_dir)

    def settings(self, client: str | None) -> Settings:
        return self.configs.settings(client)

    def _cached(self, kind: str, s: Settings, build):
        key = (kind, s.client)
        if key not in self._cache:
            self._cache[key] = build(s)
        return self._cache[key]

    def meta(self, s: Settings) -> MetaSource:
        s.require_meta()
        return self._cached("meta", s, lambda s: MetaSource(
            MetaReadClient(s.meta_access_token, s.meta_app_secret, s.meta_api_version),
            s.meta_account, s.meta_result_actions))

    def ga4(self, s: Settings) -> GA4Source:
        s.require_ga4()
        return self._cached("ga4", s, lambda s: GA4Source(
            build_ga4_client(s, self.configs.root), s.ga4_property_id, s.ga4_key_events))

    def gsc(self, s: Settings):
        from .sources.gsc import GSCSource, build_gsc_session
        s.require_gsc()
        return self._cached("gsc", s, lambda s: GSCSource(build_gsc_session(s), s.gsc_site_url))

    def google_ads(self, s: Settings) -> GoogleAdsSource:
        s.require_google_ads()
        return self._cached("gads", s, lambda s: GoogleAdsSource(
            build_google_ads_client(s), s.gads_customer_id))

    def respondio(self, s: Settings):
        from .sources.crm import RespondioSource
        s.require_respondio()
        return self._cached("respondio", s, lambda s: RespondioSource(
            s.respondio_api_token, s.respondio_api_url, s.timezone))

    def crm_sheet(self, s: Settings, conf=None):
        """One of the client's sheets (the first by default). `conf` may be a sheet not saved yet: the
        setup looks at it before writing anything."""
        from .sources.crm import SheetSource, build_sheets_session
        if conf is None:
            s.require_crm_sheet()
            conf = s.crm_sheets[0]
        creds = s.crm_sheet_credentials_file
        if creds and not Path(creds).is_absolute():
            creds = str(self.configs.root / creds)
        return self._cached(f"crm_sheet:{conf.sheet_id}", s, lambda s: SheetSource(
            conf.sheet_id, conf.ranges[0], build_sheets_session(creds, s)))

    def google_ads_writer(self, s: Settings):
        from .sources.google_ads import build_google_ads_client
        from .writes.gads_write import GoogleAdsWriter
        s.require_google_ads_writes()
        return self._cached("gads_write", s, lambda s: GoogleAdsWriter(
            build_google_ads_client(s), s.gads_customer_id,
            Changelog(self.configs.root / s.changelog_path, s.timezone), s.client, s.gads_max_daily_writes))

    def google_ads_text_writer(self, s: Settings):
        from .sources.google_ads import build_google_ads_client
        from .writes.gads_write import AdTextWriter
        s.require_google_ads_writes()
        return self._cached("gads_text_write", s, lambda s: AdTextWriter(
            build_google_ads_client(s), s.gads_customer_id,
            Changelog(self.configs.root / s.changelog_path, s.timezone), s.client, s.gads_max_daily_writes))

    def free_roam_writer(self, s: Settings):
        from .sources.google_ads import build_google_ads_client
        from .writes.gads_write import FreeRoamWriter
        s.require_google_ads_writes()
        return self._cached("gads_free_roam", s, lambda s: FreeRoamWriter(
            build_google_ads_client(s), s.gads_customer_id,
            Changelog(self.configs.root / s.changelog_path, s.timezone), s.client, s.gads_max_daily_writes))

    def meta_writer(self, s: Settings) -> MetaWriter:
        s.require_meta_writes()
        return self._cached("meta_write", s, lambda s: MetaWriter(
            MetaWriteClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version),
            s.meta_account, Changelog(self.configs.root / s.changelog_path, s.timezone),
            s.client, s.max_budget_change_pct,
            month=lambda client, obj, new, cur, **how: project(self, s, client, obj, new, cur, **how)))
