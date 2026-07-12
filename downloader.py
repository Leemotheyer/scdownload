"""Runs scdl, records what was downloaded, and tracks progress."""
import os
import re
import subprocess
import sys
from datetime import datetime

import requests

import storage

AUDIO_EXTENSIONS = ('.mp3', '.m4a', '.opus', '.flac', '.wav', '.ogg', '.aiff')

is_downloading = False

# bumped whenever new files are added, so the UI knows to refresh the history
history_version = 0

# the UI polls this to draw the progress bar
progress = {'active': False, 'label': '', 'value': 0.0}


def try_acquire():
    """Claim the download lock. Returns False if a download is already running."""
    global is_downloading
    if is_downloading:
        return False
    is_downloading = True
    return True


def release():
    global is_downloading
    is_downloading = False


def _begin_progress(label):
    progress['label'] = label
    progress['value'] = 0.0
    progress['active'] = True


def _end_progress():
    progress['active'] = False
    progress['label'] = ''
    progress['value'] = 0.0


def resolve_link(link):
    """Turn any pasted link (including app share text) into a canonical soundcloud.com URL."""
    link = link.strip()
    # Grab the first URL out of the pasted text (app shares include extra text)
    match = re.search(r'https?://\S+', link)
    if match:
        link = match.group(0)
    # Short share links (on.soundcloud.com) redirect to the real track URL
    if 'on.soundcloud.com' in link:
        try:
            response = requests.get(link, allow_redirects=True, timeout=10, stream=True,
                                    headers={'User-Agent': 'Mozilla/5.0'})
            link = response.url
            response.close()
        except requests.RequestException:
            pass
    # Strip tracking query params
    return link.split('?')[0]


def extract_artist(text):
    """Get an artist slug from pasted text - a plain name or a profile share link from the app."""
    text = text.strip()
    if 'http' not in text:
        return text
    url = resolve_link(text)
    match = re.search(r'soundcloud\.com/([^/?#\s]+)', url)
    if match:
        return match.group(1)
    return ''


def _snapshot_files():
    """Set of all audio files (relative paths) currently in the output folder."""
    os.makedirs(storage.OUTPUT_DIR, exist_ok=True)
    files = set()
    for root, _, names in os.walk(storage.OUTPUT_DIR):
        for name in names:
            if name.lower().endswith(AUDIO_EXTENSIONS):
                files.add(os.path.relpath(os.path.join(root, name), storage.OUTPUT_DIR))
    return files


ITEM_PATTERN = re.compile(r'\[download\] Downloading item (\d+) of (\d+)')
PERCENT_PATTERN = re.compile(r'\[download\]\s+(\d+(?:\.\d+)?)% of')
TRACK_ID_PATTERN = re.compile(r'\[soundcloud\] (\d+):')
DESTINATION_PATTERN = re.compile(r'\[download\] Destination: (.+)')


def _stem(path):
    """Normalized filename without folder or extension, for duplicate comparison."""
    return os.path.splitext(os.path.basename(path))[0].strip().casefold()


def _strip_album_prefix(rel_path):
    """Remove a redundant album name from a playlist track's filename.

    Some artists title album tracks "ALBUM_song title"; since the album already
    is the folder name, "NIGHTLIGHT/artist - NIGHTLIGHT_song.m4a" becomes
    "NIGHTLIGHT/artist - song.m4a". Returns the (possibly unchanged) relative path.
    """
    folder = os.path.dirname(rel_path)
    if not folder:
        return rel_path
    album = re.escape(os.path.basename(folder))
    name = os.path.basename(rel_path)
    stem, ext = os.path.splitext(name)
    separator = r'[ _\-:]+'
    # album prefix at the start of the name, or right after the "uploader - " part
    match = re.match(rf'(?i)^{album}{separator}(.+)$', stem)
    if match:
        new_stem = match.group(1)
    else:
        match = re.match(rf'(?i)^(.+? - ){album}{separator}(.+)$', stem)
        if not match:
            return rel_path
        new_stem = match.group(1) + match.group(2)
    return os.path.join(folder, new_stem + ext)


def run_scdl(args, source, progress_base=0.0, progress_span=1.0):
    """Run scdl, log new files to the history, and detect auth-token failures.

    Tracks already in the download archive are skipped by scdl itself; freshly
    downloaded files whose name already exists anywhere in the output tree are
    deleted again (so an existing music library never gets duplicates).

    Progress within this run fills the [progress_base, progress_base + progress_span]
    slice of the progress bar. Returns (success, auth_failed).
    """
    global history_version
    # pin the file name formats so they don't depend on the local scdl config
    # (scdl 3's default config prefixes the track id, e.g. "[580282875] artist - title")
    command = ['scdl', *args, '-c', '--extract-artist', '--path', storage.OUTPUT_DIR,
               '--download-archive', storage.ARCHIVE_FILE,
               '--name-format', '%(uploader)s - %(title)s.%(ext)s',
               '--playlist-name-format', '%(uploader)s - %(title)s.%(ext)s']
    token = storage.read_token()
    if token:
        command += ['--auth-token', token]

    before = _snapshot_files()
    stems_before = {_stem(path) for path in before}

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding='utf-8', errors='replace', bufsize=1)
    output_lines = []
    item, total_items = 1, 0
    current_id = None
    track_ids = {}  # filename stem -> soundcloud track id
    for line in process.stdout:
        output_lines.append(line)
        # avoid UnicodeEncodeError on Windows consoles that don't default to UTF-8
        sys.stdout.buffer.write(line.encode('utf-8', errors='replace'))

        match = TRACK_ID_PATTERN.match(line)
        if match:
            current_id = match.group(1)
            continue
        match = DESTINATION_PATTERN.search(line)
        if match and current_id:
            track_ids[_stem(match.group(1))] = current_id
            continue
        match = ITEM_PATTERN.search(line)
        if match:
            item, total_items = int(match.group(1)), int(match.group(2))
            value = progress_base + progress_span * (item - 1) / total_items
            progress['value'] = max(progress['value'], value)
            continue
        match = PERCENT_PATTERN.search(line)
        if match:
            file_fraction = min(float(match.group(1)) / 100, 1.0)
            if total_items:
                job_fraction = (item - 1 + file_fraction) / total_items
            else:
                job_fraction = file_fraction
            # yt-dlp size estimates fluctuate; never let the bar move backward
            value = progress_base + progress_span * job_fraction
            progress['value'] = max(progress['value'], value)
    process.wait()
    sys.stdout.flush()
    output = ''.join(output_lines)

    new_files = _snapshot_files() - before
    entries = []
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    for name in sorted(new_files):
        track_id = track_ids.get(_stem(name))
        clean_name = _strip_album_prefix(name)
        if clean_name != name:
            destination = os.path.join(storage.OUTPUT_DIR, clean_name)
            if not os.path.exists(destination):
                os.rename(os.path.join(storage.OUTPUT_DIR, name), destination)
                print(f'Renamed "{name}" -> "{clean_name}"')
                name = clean_name
        if _stem(name) in stems_before:
            # the song already exists elsewhere in the library; drop the fresh copy
            # (its archive entry remains, so it won't be downloaded again)
            print(f'Skipping duplicate already in library: {name}')
            _remove_download_artifacts(name)
            continue
        entries.append({'time': timestamp, 'source': source, 'file': name,
                        'id': track_id})
    if entries:
        storage.append_history(entries)
        history_version += 1

    auth_failed = bool(token) and bool(
        re.search(r'401|unauthorized|forbidden|invalid[^\n]*token', output, re.IGNORECASE))
    return process.returncode == 0, auth_failed


def _remove_download_artifacts(name):
    """Delete a downloaded audio file and any leftover cover art next to it."""
    path = os.path.join(storage.OUTPUT_DIR, name)
    if os.path.exists(path):
        os.remove(path)
    base = os.path.splitext(path)[0]
    for ext in ('.jpg', '.jpeg', '.png'):
        if os.path.exists(base + ext):
            os.remove(base + ext)


def download_single(text):
    """Resolve a pasted link/share text and download it. Returns (success, auth_failed)."""
    url = resolve_link(text)
    _begin_progress('Downloading track')
    try:
        return run_scdl(['-l', url], 'single')
    finally:
        _end_progress()


def download_all_artists():
    """Download new tracks for every artist in the list. Returns True if the auth token failed."""
    artists = storage.read_artists()
    total = len(artists)
    if not total:
        return False
    any_auth_failed = False
    _begin_progress('Starting artist downloads')
    try:
        for index, artist in enumerate(artists):
            progress['label'] = f'Downloading {artist} ({index + 1}/{total})'
            progress['value'] = index / total
            # -t: only the artist's own uploads, no reposts
            _, auth_failed = run_scdl(['-l', f'https://soundcloud.com/{artist}', '-t'], artist,
                                      progress_base=index / total, progress_span=1 / total)
            any_auth_failed = any_auth_failed or auth_failed
        progress['value'] = 1.0
        return any_auth_failed
    finally:
        _end_progress()
