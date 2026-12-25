# reelqueue

A small framework for scheduling short videos to **Instagram Reels, YouTube Shorts, or both**, from a git repo, with your laptop off.

You keep one folder per reel and say when it goes out and where. reelqueue books it on each platform and checks the live accounts before every change, so a reschedule cannot quietly put two posts on one day or upload the same video twice. An optional dashboard shows live insights for the platforms you use.

Python 3.11+, no Python dependencies.

## Try it without any accounts

```bash
git clone https://github.com/adityapokuri229/reelqueue && cd reelqueue
pip install .
reelqueue demo
```

The demo books, posts, shifts and cancels reels on fake platforms, including a double booking being refused.

## How it works

```
reels/launch/          schedule "2030-01-31 19:00"
  final.mp4   ──┬──►  YouTube    uploaded now as private, YouTube publishes it on time
  cover.png     └──►  Instagram  hosted on Cloudflare Pages, posted on time by GitHub Actions
  post.json   ◄──  all state lives here, shared through git
```

Instagram has no scheduling in its API, which is why it needs hosting and a scheduled job. If you only use YouTube, you need neither.

`post.json` needs a `caption`; `hashtags`, `youtube_title` and `youtube_caption` are optional. Instagram reels may have up to 5 hashtags; change `max_hashtags` in `reelqueue.toml` if Instagram's limit changes. reelqueue fills in the rest.

Two optional parts run on Cloudflare: a password-protected insights dashboard, and a timer that starts the posting job within five minutes of a reel falling due.

![Dashboard with demo data](docs/dashboard.png)

## Commands

| Command | What it does |
|---|---|
| `init` | Create the config, workflows and an example reel in this folder |
| `schedule NAME "2030-01-31 19:00"` | Book a reel on every platform you use. Run again to change the time. `--platform instagram` or `--platform youtube` books just that one, so each can have its own time |
| `shift NAME --days 1` | Move a reel and every later one, on each platform where it is upcoming |
| `cancel NAME` | Take a reel off the schedule and delete its YouTube copy |
| `list` | Every reel, from local files |
| `verify` | Read the platforms. Exits 1 on clashes, duplicate titles, missed or missing posts |
| `sync` | Copy what the platforms say into `post.json` |
| `deploy` | Rebuild the hosted site and dashboard, for example after editing a draft's caption |
| `dashboard-setup` | Set up the dashboard and timer. Run again after changing a secret |
| `post-due` | Run by the GitHub workflow: posts one due Instagram reel |

`schedule`, `shift` and `cancel` all take `--platform`. Without it they act on every platform in `reelqueue.toml`.

Put `--dry` before any command to see its effect without saving or sending: `reelqueue --dry shift launch`. A dry run uses only local files. It cannot see posts made outside reelqueue, so use `verify` for the real state.

## Guardrails

Each of these comes from something that went wrong in real use.

| What went wrong | What the code does |
|---|---|
| Two Shorts went public on one day after a manual reschedule | One post per platform per day, checked against the live account on every platform before anything changes. `--allow-same-day` overrides |
| A cancelled video stayed online and its replacement became a duplicate | `cancel` deletes the YouTube copy, and rescheduling moves the existing video instead of uploading another |
| A run crashed after uploading but before saving, and the video was uploaded again | State is saved right after each upload, and a title already on the channel is refused |
| Moving five scheduled Shorts by hand | `shift` moves them all, furthest first, and moves them back if YouTube refuses one |
| A runner outage would release a pile of overdue posts | At most one per run. Anything over `max_late_hours` late is held and shown by `verify` |

## Setup

### 1. Content repo

Keep your reels in their own **private** repo, separate from this one.

```bash
reelqueue init                      # both platforms
reelqueue init --platform youtube   # or just one
```

Edit `reelqueue.toml` (timezone, and the Cloudflare project if you use Instagram), and copy `.env.example` to `.env`. You can change `platforms` in `reelqueue.toml` at any time. Then follow only the steps for the platforms you chose.

### 2. Instagram

1. Switch the Instagram account to Business or Creator and link it to a Facebook Page.
2. Create an app at [developers.facebook.com](https://developers.facebook.com) and add the Instagram Graph API.
3. Create a token with `instagram_basic`, `instagram_content_publish`, `pages_show_list` and `pages_read_engagement`. Ordinary long-lived tokens expire after about 60 days. A system user token from Meta Business settings can be set not to expire.
4. Find the account ID with `GET /me/accounts?fields=instagram_business_account`.
5. Put `IG_ACCESS_TOKEN` and `IG_USER_ID` in `.env`.

### 3. YouTube

1. In [Google Cloud Console](https://console.cloud.google.com), enable the YouTube Data API v3 and create an OAuth client of type **Desktop app**.
2. Set the consent screen to **In production**. In "Testing", sign-ins expire after 7 days.
3. Put `YT_CLIENT_ID` and `YT_CLIENT_SECRET` in `.env`, then run `reelqueue auth` and pick the right channel.
4. Verify the channel's phone number at [youtube.com/verify](https://www.youtube.com/verify) so covers can be set as thumbnails. Without it the upload still works and the thumbnail is skipped.

Google may lock uploads from unaudited API projects as private. If your first upload does not go public on time, request an audit through the YouTube API Services form.

### 4. Cloudflare Pages (Instagram or dashboard)

Install Node.js, then:

```bash
npx wrangler@4 login
npx wrangler@4 pages project create my-reels --production-branch main
```

Files are capped at 25 MB each. They sit at an unguessable address, but anyone with the link can open it, and old deployments stay online until you delete them in Cloudflare.

### 5. GitHub Actions (Instagram)

Add `IG_ACCESS_TOKEN` and `IG_USER_ID` as repository secrets, and push. Notes:

- Running every 15 minutes uses about 2,900 Actions minutes a month, and private repos on the free plan get 2,000. GitHub also starts scheduled runs late at times. The timer below fixes both.

### 6. Dashboard and timer (optional)

The dashboard shows whichever platforms you use. The timer is only for Instagram. Turn on either in `reelqueue.toml`:

```toml
[dashboard]
enabled = true
title = "My reels"

[timer]
enabled = true
repo = "you/your-content-repo"
```

1. **Dashboard:** put a `DASH_PASSWORD` of at least 12 characters in `.env`. For YouTube watch time, enable the YouTube Analytics API in Google Cloud.
2. **Timer:** create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens) for the content repo only, with **Actions: read and write**, and put it in `.env` as `GH_DISPATCH_TOKEN`.
3. Install `ffmpeg` so the dashboard gets thumbnails and watch percentages.
4. Run `reelqueue dashboard-setup`. It sends these secrets to your own Cloudflare account, and the dashboard opens at your Pages address.

The timer does not post by itself. It starts `post-due.yml`, so every guardrail still applies. It tries when a reel falls due, then 15 and 60 minutes later. Keep a slow schedule in the workflow as a backup, such as `40 * * * *`, because the GitHub token expires.

The dashboard reads live numbers on every load. The list of drafts and captions is as of the last deploy. `due.json` on the site is public and holds only upcoming post times.

## Adding a platform or host

Adapters are plain classes in `src/reelqueue/adapters/`. `fake.py` is the smallest full example of each. A host needs `urls`, `deploy` and `check`; register it in `adapters/__init__.py`. The rules in `rules.py` are pure functions and know nothing about any platform.

## Using it with an AI agent

Optional: `integrations/claude/SKILL.md` teaches Claude to run `verify` around every change and to ask before deleting. Copy it to `.claude/skills/reelqueue/` in your content repo.

## Limits

- Instagram's API cannot delete a live reel; do that in the app.
- Only the latest 100 Instagram posts are checked. The dashboard shows the latest 40 on Instagram and 50 on YouTube, to stay within Cloudflare's free plan.
- A deploy replaces the whole Pages site, so give reelqueue its own project. It refuses to overwrite a site it did not make.
- Shorts that reelqueue did not upload block their day but are never moved.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

MIT licensed.
