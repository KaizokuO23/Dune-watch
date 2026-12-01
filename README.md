# dune-watch

Watches BookMyShow for *Dune: Part Three* and *Avengers: Doomsday* tickets in Hyderabad and
posts to Discord when seats appear at the theatres we care about.

It only sends alerts. Booking is done by a person, on BookMyShow.

## How it works

Every run, `watch.py` does four things:

1. **Ask** BookMyShow which shows exist, for every format and date.
2. **Filter** down to the shows the rules in `config.toml` want.
3. **Compare** with what it saw last time (`state.json`).
4. **Tell** Discord about anything newly bookable: a new show, or a sold-out show with seats again.

GitHub Actions runs it about every 5 minutes (`.github/workflows/watch.yml`). GitHub's own timer
skips runs for hours at a time, so the watcher keeps itself going like a relay: each run checks,
waits until about 5 minutes have passed, then starts the next run. GitHub's timer stays on as a
backup that restarts the relay if it ever stops.

## The files

| File | What it is |
|---|---|
| `config.toml` | What to watch: dates, movies, theatres, formats, screens, seats. The only file to edit. |
| `watch.py` | The checker. |
| `MENU.md` | Written by the checker: everything BookMyShow currently offers. Use it to fill in `config.toml`. |
| `state.json` | Written by the checker: its memory between runs. |
| `.github/workflows/watch.yml` | The timer: the relay of runs, plus GitHub's timer as a backup. |

## Changing what is watched

Edit `config.toml`. Each `[[rule]]` is one thing to hear about, for example:

```toml
[[rule]]
label   = "Prasads PCX, evening only"
theatre = "Prasads"
screen  = "PCX"
after   = "17:00"
```

## Setup

1. In Discord: channel settings → Integrations → Webhooks → New Webhook → Copy Webhook URL.
2. In this repo: Settings → Secrets and variables → Actions → New repository secret,
   named `DISCORD_WEBHOOK`, with that URL as the value.
3. Actions tab → Watch tickets → Run workflow. Once is enough: from then on it keeps itself going.

To stop it: Actions tab → Watch tickets → "⋯" (top right) → Disable workflow.

To start it again: Enable workflow, then Run workflow.

## Running it on your own computer

Needs Python 3.11 or newer and nothing else.

```bash
python watch.py
```

Without a `DISCORD_WEBHOOK` it prints the messages instead of sending them.

## Good to know

This uses BookMyShow's website data feed unofficially, so it can stop working whenever they
change something.

BookMyShow answers about 20 questions from one computer and then refuses for a while. One
question covers one film, in one format, on one day. So each run asks at most 18, and the
next run carries on where the last one stopped. With a run every 5 minutes, every theatre and
day gets checked about every 10 (a little longer as more days open).
