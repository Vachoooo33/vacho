<p align="right"><a href="README.md">Español</a> · <b>English</b></p>

<a href="https://crowbar.pe/en/vacho/"><img src="docs/img/portada-en.jpg" alt="Vacho. Ask Claude how your ads are doing. Free, open source, runs on your PC."></a>

# Vacho

**fun way of running ads**

Vacho connects Claude to your **Meta Ads, Google Ads, GA4, Search Console and CRM** accounts. Ask in your own words and it answers with the real numbers from your accounts.

> **You:** Which ad brings me customers, not just messages?
>
> **Claude + Vacho:** The one with the cheapest messages brought 2 sales. The next costs 30% more per message and brought 11. Shall I prepare the dry run to move budget to it?
>
> <sub>Sample reply.</sub>

**[Install it](https://crowbar.pe/en/vacho/#install)** · [Manual](https://crowbar.pe/en/vacho/manual/) · [What's new](https://crowbar.pe/en/vacho/manual/#news)

<a href="https://crowbar.pe/en/vacho/#trailer"><img src="docs/img/trailer-en.jpg" width="640" alt="Watch the Vacho trailer, 30 seconds with sound"></a>

## What it does

- **Tells you what moved and why.** By campaign, ad set or ad, and across platforms, with GA4 as the common metric.
- **Measures the real cost.** Matches spend with your CRM (Respond.io or a Google Sheet) and shows what each appointment, sale or enrolment cost.
- **Finds what slips through.** UTMs that never reach GA4, tired ads, Google Ads terms that spend and bring nothing.
- **Writes the report.** KPIs, the reading and recommendations, ready for your team or your client.
- **Makes changes, if you want it to.** Pause, move budget or edit ads: a dry run first, then your "yes", and everything is logged.

It keeps your daily data in a local database (DuckDB) that you can export to Excel or Power BI.

## Security

- **Runs on your computer.** Your tokens stay on your machine and there is no server of ours in between. What Claude reads to answer you goes through your own Claude account, as in any chat.
- **Read-only by default.** Changes are switched on per client. On Meta, a daily budget goes up by 20% a day at most; to go past that, Vacho shows you the risk and waits for another “yes”.
- **One exception, off by default.** Free Roam is experimental: if you switch it on, it adjusts Google Ads budgets and keywords once a day without asking each time, always within the plan you set.
- **Open source.** Read it before you install it: [Apache-2.0](LICENSE).

## Install

**Easiest way:** go to [crowbar.pe/en/vacho](https://crowbar.pe/en/vacho/#install). Claude installs it for you, with no terminal and no GitHub account. You need a paid Claude plan.

**By hand**, with [uv](https://docs.astral.sh/uv/) installed, inside Claude Code:

```bash
/plugin marketplace add Vachoooo33/vacho#estable
```

```bash
/plugin install vacho@vacho
```

It asks for your **Vacho folder**, where `.env`, `clients/` and `data/` will live on your computer (for example `Documents/vacho`). Then type:

```bash
/vacho:empezar
```

It explains what Vacho does, checks what's missing and gives you the next step. To update later, run `vacho update` from your Vacho folder.

## Documentation

The [manual](https://crowbar.pe/en/vacho/manual/) is in English. The technical docs in this repo ([connecting accounts](docs/CONECTAR.md), [technical guide](docs/GUIA.md), [roadmap](ROADMAP.md)) are in Spanish for now. Shortcuts have Spanish names, but you can ask for everything in English ("weekly report") and Claude answers in your language.

**Found a bug?** Run `/vacho:errores`, which puts together a summary without tokens, and [open an issue](https://github.com/Vachoooo33/vacho/issues).

---

Made in Lima by [CROWBAR](https://crowbar.pe/en/). Would you rather we install and run it for you? [Get in touch](https://crowbar.pe/en/contact/).

Licensed under [Apache-2.0](LICENSE). Vacho is an independent project that uses the official public APIs of Meta and Google and is not affiliated with them. See [NOTICE](NOTICE).
