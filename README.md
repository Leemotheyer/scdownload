# SoundCloud Downloader

A small self-hosted web UI (built with [NiceGUI](https://nicegui.io)) around
[scdl](https://github.com/scdl-org/scdl) for downloading music from SoundCloud.

## Features

- **Artist list** - keep a list of artists and download all their tracks in one click
- **Scheduled updates** - new tracks from your artists are downloaded automatically every
  12 hours, entirely server-side (works headless in a Docker container with no browser open)
- **Single downloads** - paste a track link, or the share text straight from the SoundCloud
  app ("Listen to ... on #SoundCloud https://..."); tracking parameters and short links are
  handled automatically. Artist profile share links work the same way in the artist list
- **No duplicates** - a download archive tracks every song by its SoundCloud ID, and freshly
  downloaded files whose name already exists anywhere in the output tree are discarded. You
  can safely point `output/` at an existing music library
- **Download history** - live-updating list of everything downloaded, with a delete button
  that also clears the archive entry so a song can be re-downloaded
- **Progress bar** - one bar for a whole artist-list run, or per track for single downloads
- **Original quality** (optional) - save your SoundCloud auth token in the UI to download
  original files (WAV/FLAC when the artist allows it) and private tracks. A step-by-step
  guide for finding the token is built into the page

## Running with Docker (recommended)

A prebuilt image (amd64 + arm64) is published to GitHub Container Registry on every commit:

```bash
docker pull ghcr.io/leemotheyer/scdownload:latest
```

Or just use the included compose file:

```bash
docker compose up -d
```

Then open http://localhost:8080.

The included [docker-compose.yml](docker-compose.yml) mounts two folders next to it:

| Mount          | Contents                                                        |
| -------------- | --------------------------------------------------------------- |
| `./output`     | Downloaded music - point this at your music library if you have one |
| `./data`       | Artist list, download history, auth token, download archive     |

Both survive container rebuilds. To use an existing music library, change the volume line to
`- /path/to/your/library:/app/output`.

## Running without Docker

Requirements: Python 3.10+ and [ffmpeg](https://ffmpeg.org/) on your PATH.

```bash
pip install -r requirements.txt
python scdlpage.py
```

The app runs at http://localhost:8080.

## How duplicate protection works

1. Every download is recorded by SoundCloud track ID in `data/scdl_archive.txt`;
   archived tracks are skipped before any downloading happens, even if you move or
   rename the files afterwards.
2. As a second layer, a freshly downloaded file whose filename already exists anywhere
   in the output tree (case-insensitive, any subfolder) is deleted again and remembered
   in the archive, so songs already in your library are fetched at most once.
3. Removing a song from the history in the UI deletes the file *and* its archive entry,
   making it downloadable again.

## Auth token note

The token is stored in plain text in `data/auth_token.txt`, so only use it on a machine
you trust. If you log out of SoundCloud in your browser, the token stops working.

## Project layout

| File              | Purpose                                              |
| ----------------- | ---------------------------------------------------- |
| `scdlpage.py`     | NiceGUI front end and scheduler (entry point)        |
| `downloader.py`   | Runs scdl, parses progress, dedup, records history   |
| `storage.py`      | File persistence for artists, history, token, archive |
