# youtube

Small scripts for playing, downloading and casting YouTube videos from Linux,
built on yt-dlp, VLC and catt.

| Script | What it does |
|---|---|
| `yt-cast` | Stream to a Chromecast TV in up to 4K **while it downloads** |
| `yt-share-server.py` | Receive links from the phone's share menu over Wi-Fi and run `yt-cast` |
| `yt-dl` | Download in up to 4K (VP9 preferred) |
| `yt-vlc` | Play in a local VLC window |
| `yt-tv` | Older cast path via VLC: downloads fully first, H.264 only (max 1080p) |

## Setup

```sh
uv venv
uv pip install -r requirements.txt
ln -s "$PWD"/yt-{cast,dl,vlc,tv} ~/.local/bin/     # optional: run from anywhere
```

System packages: `ffmpeg` (required by `yt-cast`, `yt-dl`, `yt-vlc`, `yt-tv`),
`vlc` (for `yt-vlc`, `yt-tv`), `avahi-utils` (for `yt-tv`'s TV discovery).
`yt-cast` checks for its tools at startup and names any that are missing.

The scripts put this folder's `.venv/bin` on `PATH` themselves (following the
symlink back here), so the venv doesn't need to be activated. Keep the folder
where it is if you symlink the scripts.

**Why `deno` and `yt-dlp-ejs`:** yt-dlp needs a JavaScript runtime to solve
YouTube's challenges, otherwise most formats are missing. The system Node (v20)
is too old for it; the `deno` PyPI package puts a supported runtime in the venv.

## yt-cast

```sh
yt-cast [-k|--keep] URL [max-height]     # default max-height 2160
```

- `-k` saves the merged video as `Title [id].webm` in the current directory.
  With `-k` the download is finished even if playback stops early; an
  interrupted download is discarded.
- `YT_TV_NAME` picks the Chromecast (default `Living room`), `YT_CAST_PORT` the
  HTTP port (default 45115).
- Needs a VP9 version of the video (YouTube has one for nearly everything).
- No seeking while it plays.

How it works:

1. yt-dlp resolves the video once (~30 s for YouTube's JS challenge).
2. Video and audio download **in parallel** with yt-dlp's native downloader.
   (yt-dlp's own merge-to-stdout goes through ffmpeg, which YouTube throttles
   far below 4K bitrates, and it fetches video and audio one after the other.)
3. ffmpeg merges the two growing files into one growing WebM (no re-encode).
   WebM because MPEG-TS can't carry VP9.
4. `tail-serve.py` serves that file over HTTP as it grows, and `catt` tells the
   TV to play it. catt's own file server can't do this: it fixes the file size
   when it starts.
5. **Startup wait:** playback begins only once the download can stay ahead of
   it, comparing the recent download rate with the video's average bitrate.
   A 5G connection that starts slow and ramps up just waits a bit longer
   instead of freezing every few seconds.
6. The script watches the TV itself and exits when playback ends (the receiver
   doesn't always report "finished"). It resets the TV's media player with
   `catt stop` before casting and on Ctrl-C.

Logs of the last run (files, the TV's HTTP requests, catt/ffmpeg errors) are
kept in `~/.cache/yt-cast/last.log`.

### tail-serve.py

`python tail-serve.py FILE DONE_MARKER PORT [OWNER_PID] [SIZE_HINT]`

Serves a file that is still being written. Lessons from the Chromecast
receiver that shaped it:

- It needs a **total size** in the first response. With no size, a dropped
  connection looks like the end of the video and it stops; with one, it
  reconnects with `Range: bytes=X-` and resumes. So while the file grows, range
  requests get `206` with `SIZE_HINT` (video + audio size from YouTube's
  metadata, padded 0.5% + 1 MB) as the total, streamed as the file grows.
- It gives up on a `206` that only covers the bytes available so far
  (`Content-Range: bytes 0-N/*`), so don't do that.
- Once `DONE_MARKER` exists, ranges are answered with the real size. At the end
  of playback the TV asks for one range past the end; `416` is the right answer.
- Exits when `OWNER_PID` is gone.

## Share from your phone (yt-share-server.py)

A small web server (stdlib only) that takes a YouTube link and runs `yt-cast`
on it, so the Android share menu can send videos to the TV over Wi-Fi.

- `POST /cast` with the link as form field `url`, JSON `{"url": ...}` or raw
  text. Anything containing a YouTube link works: shared text usually has the
  title in front of it. `keep=1` saves the video (`yt-cast -k`). A new cast
  replaces the one that's playing.
- `POST /stop` stops playback; `GET /status` says what's playing.
- `GET /` is a page with a URL box and Cast/Stop buttons, for any browser.

Settings, as environment variables (for the service: in `~/.config/yt-share.env`):

| Variable | Default | |
|---|---|---|
| `YT_SHARE_PORT` | `8765` | |
| `YT_SHARE_TOKEN` | none | Required on every request when set (`token` field, `?token=`, or `Authorization: Bearer`). Without it, anyone on the Wi-Fi can cast. |
| `YT_SHARE_KEEP` | `0` | `1` = always keep videos |
| `YT_SHARE_DIR` | `~/Videos` | Where kept videos go |

Output of each cast goes to `~/.cache/yt-cast/share-server.log`, server
messages to the journal (`journalctl --user -u yt-share`).

### Install on the always-on machine (e.g. cm4)

```sh
sudo apt install ffmpeg                       # yt-cast needs it
cd ~/youtube && uv venv && uv pip install -r requirements.txt
echo "YT_SHARE_TOKEN=$(openssl rand -hex 8)" > ~/.config/yt-share.env
mkdir -p ~/.config/systemd/user && cp systemd/yt-share.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now yt-share
sudo loginctl enable-linger $USER             # keep it running without a login
```

The service expects the repo at `~/youtube`. Test it from another machine:

```sh
curl -X POST -d token=TOKEN --data-urlencode url='https://youtu.be/...' http://cm4.local:8765/cast
```

### Phone: HTTP Shortcuts (Android)

Install **HTTP Shortcuts** (Play Store or F-Droid), then:

1. **Variables → +** → type *Static*/*Text*, name it `shared`, and enable the
   option to receive values shared from other apps (wording varies by version).
2. **New shortcut → Regular shortcut**, name it e.g. *Cast to TV*:
   - Method `POST`, URL `http://cm4.local:8765/cast` (or cm4's IP address)
   - Request body: *Form parameters* → `url` = `{shared}`, `token` = your token
     (add `keep` = `1` for a second "Cast & keep" shortcut if you like)
3. In the YouTube app: **Share → HTTP Shortcuts → Cast to TV**. HTTP Shortcuts
   shows the shortcuts that use a "receive shared values" variable.

A third shortcut posting to `/stop` makes a handy stop button.

## yt-dl

```sh
yt-dl URL [max-height]     # default 2160
```

Highest resolution up to the cap, VP9 preferred (hardware-decodable on this
laptop's i7-8750H, unlike AV1), falling back to any codec, then to a single
combined stream. Saves `Title [id].mkv` in the current directory.

## yt-vlc

```sh
yt-vlc URL [max-height]    # default 1080
```

yt-dlp downloads and merges, piping into VLC. No seeking. VLC 3.0.x can't play
YouTube URLs itself any more: its `youtube.lua` was removed in May 2026 as
unfixable.

## yt-tv

```sh
yt-tv URL [max-height]     # default 1080
```

Downloads to a temp file, then casts with VLC's Chromecast output. Limited to
H.264 (YouTube offers it only up to 1080p) so the TV needs no transcoding.
Casting a live pipe through VLC froze on the first frame, hence the download
first. Superseded by `yt-cast`.

## Notes

- streamlink's YouTube plugin refuses these videos ("does not support protected
  videos"), so it isn't used.
- Piping video into `catt cast -` doesn't work: catt reads a URL or path from
  stdin, not media.
