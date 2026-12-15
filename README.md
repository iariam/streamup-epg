# StreamUp EPG

Programme guides for the server-managed StreamUp Live lineup, one XMLTV file per
country, rebuilt twice a day by GitHub Actions and served from GitHub Pages.

iptv-org does not host a guide. Its [`epg`](https://github.com/iptv-org/epg)
repository is a grabber that scrapes listings sites; someone has to run it.
This folder is that someone.

## How it works

1. `scripts/build_channels.py` reads the iptv-org API and lists exactly the
   channels the StreamUp Live server shows for a country, each paired with one working guide
   source. Only sources the pinned grabber's own `SITES.md` marks as working are
   used, so a site iptv-org adds after the pin waits until the pin moves instead
   of stopping the whole grab.
2. The workflow runs the iptv-org grabber on that list.
3. `scripts/guide_tools.py` keeps current and upcoming listings for 30 hours,
   bounds the XML to 20 MiB, rejects expired or empty results and writes `index.json`.

The grabber writes every channel under the app's own channel id
(`Channel.cc@Feed`), so the app joins guide to lineup with a dictionary lookup.

Published files:

| File | Purpose |
| --- | --- |
| `index.json` | Which countries have a guide. The StreamUp Live server reads this first. |
| `<cc>.xml.gz` | The guide for one country, for example `us.xml.gz`. |
| `<cc>.meta.json` | Channel and programme counts, and when it was grabbed. |

## One-time setup

This folder is the root of its own **public** repository. It has to be public
because the StreamUp repository is private, and a private repository can
neither serve Pages on a free plan nor run Actions without using up minutes.

1. Create a public repository named `streamup-epg` under the `iariam` account.
2. Push the contents of this folder as that repository's root, so
   `.github/workflows/update.yml` sits at the top level.
3. In the repository, open **Settings → Pages** and set **Source** to
   **GitHub Actions**.
4. Open **Actions → Update guides → Run workflow**.

The first run publishes `https://iariam.github.io/streamup-epg/index.json`,
which is the guide origin configured in the StreamUp Live server. The Apple
apps receive the resulting schedule through the server’s native guide endpoint;
they do not run this grabber. A different account or repository name requires
updating the server’s guide origin.

## Configuration

`config.json`:

| Key | Meaning |
| --- | --- |
| `countries` | iptv-org country codes to build, for example `["US", "CA", "UK"]`. |
| `days` | Days of listings to grab. |
| `max_connections` | Concurrent requests the grabber makes. |
| `prefer_sites` | Guide sources to use first when a channel has several. |
| `exclude_sites` | Guide sources never to use. |
| `languages` | Listing language per country, for example `{"US": ["en", "es"]}`. Defaults to the language most of that country's listings are in. |

Each country is grabbed in its own job. If a country's grab fails or comes back
empty, the guide already published for it stays live.

## Running the pieces locally

```sh
python3 -m unittest discover tests
python3 scripts/build_channels.py --country US --out build
```

The second command needs network access and prints how many of the country's
channels have a guide source, and from which sites.

Run `python3 scripts/guide_tools.py compact --guide build/us.xml.gz --out public/us.xml.gz`
before generating its statistics and index. The compact file fits below the
server’s 24 MiB XML limit. The workflow pins its actions and upstream grabber
to reviewed commits; update those pins deliberately.

## Things to know

- GitHub pauses scheduled workflows after 60 days without repository activity.
  Re-enable it from the Actions tab if that happens.
- A channel only gets a guide when iptv-org maps it to a listings site. On
  2026-12-10 the channel mapper matched 975 of 2,070 US lineup entries; actual
  programme coverage depends on the listings sources that answer.
- When a feed has no listings of its own, another feed of the same channel
  stands in only if both share the same timezones and languages.
- The current configuration builds US guides only. Other countries keep their
  channel lineup and playback; they need a country added to `config.json`
  before this pipeline publishes their guide.
- Failed refreshes retain the previous file, which can eventually expire.
  Check the Actions run and the published metadata when listings go missing.
