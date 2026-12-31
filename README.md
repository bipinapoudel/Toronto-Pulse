# Toronto Pulse

Is my TTC route running late right now, and is that normal for this hour?

So far this repo holds the first step: collecting raw snapshots of the TTC live
vehicle feed (GTFS-Realtime).

## How collection works

A small Cloudflare Worker (`scheduler/worker.js`) starts
`.github/workflows/collect.yml` every 5 minutes, which runs
`collector/collect.py`. Each run fetches the feed once, checks that it is valid
GTFS-Realtime, and saves the original bytes, gzipped, to a GitHub release:

    raw-2027-01-01/vehicles_20270101T170214Z.pb.gz

Days and times in names are UTC. Timed runs save nothing before
January 1, 2027 (Toronto time). The "Run workflow" button works at any time.

Each run logs a one-line summary: vehicle count, routes, and feed age. An
unreadable response or failed upload fails the run. An empty feed, or one more
than 5 minutes old, is saved with a warning.

## Run it yourself

Needs Python 3.11 or later.

    pip install -r requirements-dev.txt
    python collector/collect.py    # saves to ./data
    pytest

## Get a day of snapshots

    gh release download raw-2027-01-01 --dir snapshots/2027-01-01

## Set up the timer

1. Create a fine-grained GitHub token for this repo only, with the Actions
   permission set to read and write.
2. Create a Cloudflare Worker with the code in `scheduler/worker.js`.
3. Add the token to the Worker as a secret named `GITHUB_TOKEN`.
4. Add the cron trigger `*/5 * * * *`.

When the token expires, make a new one and replace the secret.

## Settings

| Variable     | Values                               | Default |
|--------------|--------------------------------------|---------|
| `STORAGE`    | `local` or `github_release`          | `local` |
| `DATA_DIR`   | folder for `local`                   | `data`  |
| `NOT_BEFORE` | `YYYY-MM-DD`, do nothing before this | none    |

To store snapshots elsewhere, add a class with a `save()` method in
`collector/collect.py`.

## Good to know

- GitHub's own schedule ran hours apart when tested, so it is only a backup to
  the Cloudflare timer. Expect occasional gaps anyway. Use the fetch time in
  the file name, not an assumed 5-minute spacing.
- GitHub turns off schedules in public repos after 60 days without repository
  activity. Re-enable it in the Actions tab.
- Leave "release immutability" off in the repo settings. Files are added to each
  day's release throughout the day.
