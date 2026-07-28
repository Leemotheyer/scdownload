"""Runs scdl, records what was downloaded, and tracks progress."""
import os
import re
import struct
import subprocess
import sys
import tempfile
from datetime import datetime

import mutagen
import requests
from mutagen.flac import Picture
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, Encoding, PictureType
from mutagen.mp4 import MP4, MP4Cover
from yt_dlp import YoutubeDL

import storage

AUDIO_EXTENSIONS = ('.mp3', '.m4a', '.opus', '.flac', '.wav', '.ogg', '.aiff')

# Jellyfin's audio image extractor often fails on huge M4A attached pictures (e.g. 1080px originals).
MAX_COVER_EDGE = 500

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


def _scdl_settings_args():
    """Extra scdl CLI flags from user settings (format, playlists, yt-dlp)."""
    settings = storage.read_settings()
    args = []
    audio_format = settings['audio_format']
    yt_dlp_args = ['--convert-thumbnails', 'jpg']
    if audio_format == 'mp3':
        args.append('--onlymp3')
    elif audio_format == 'wav':
        yt_dlp_args.extend(['-x', '--audio-format', 'wav'])
    if not settings['playlist_subfolders']:
        args.append('--no-playlist-folder')
    args.extend(['--yt-dlp-args', ' '.join(yt_dlp_args)])
    return args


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
               '--playlist-name-format', '%(uploader)s - %(title)s.%(ext)s',
               *_scdl_settings_args()]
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
        _ensure_cover_art(name, track_id)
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
    _remove_sidecar_covers(name)


def _remove_sidecar_covers(name):
    base = os.path.splitext(os.path.join(storage.OUTPUT_DIR, name))[0]
    for ext in ('.jpg', '.jpeg', '.png'):
        sidecar = base + ext
        if os.path.exists(sidecar):
            os.remove(sidecar)


def _image_format(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpeg'
    if data.startswith(b'\x89PNG'):
        return 'png'
    return None


def _image_dimensions(data, fmt):
    """Return (width, height) or None if the size cannot be read."""
    if fmt == 'png' and len(data) >= 24 and data[:8] == b'\x89PNG\r\n\x1a\n':
        width, height = struct.unpack('>II', data[16:24])
        return width, height
    if fmt != 'jpeg':
        return None
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            break
        marker = data[index + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height, width = struct.unpack('>HH', data[index + 5:index + 9])
            return width, height
        if marker in (0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0x01):
            index += 2
            continue
        segment_length = struct.unpack('>H', data[index + 2:index + 4])[0]
        index += 2 + segment_length
    return None


def _cover_needs_resize(data, fmt):
    dimensions = _image_dimensions(data, fmt)
    if dimensions is None:
        return False
    width, height = dimensions
    return max(width, height) > MAX_COVER_EDGE


def _resize_cover(data, fmt, max_edge=MAX_COVER_EDGE):
    suffix = '.jpg' if fmt == 'jpeg' else '.png'
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as source_file:
        source_file.write(data)
        source_path = source_file.name
    output_path = f'{source_path}.out.jpg'
    try:
        subprocess.run(
            [
                'ffmpeg', '-y', '-loglevel', 'error', '-i', source_path,
                '-vf', f"scale='min({max_edge},iw)':'min({max_edge},ih)':force_original_aspect_ratio=decrease",
                '-q:v', '3', output_path,
            ],
            check=True,
        )
        with open(output_path, 'rb') as resized:
            return resized.read(), 'jpeg'
    finally:
        for path in (source_path, output_path):
            if os.path.exists(path):
                os.remove(path)


def _normalize_cover(data, fmt):
    if not _cover_needs_resize(data, fmt):
        return data, fmt
    return _resize_cover(data, fmt)


def _read_embedded_cover(path):
    """Return (image_bytes, 'jpeg'|'png') if the audio file has cover art."""
    ext = os.path.splitext(path)[1].lower()
    if ext == '.m4a':
        audio = MP4(path)
        if not audio.tags or 'covr' not in audio.tags:
            return None
        cover = audio.tags['covr'][0]
        fmt = 'jpeg' if cover.imageformat == MP4Cover.FORMAT_JPEG else 'png'
        return bytes(cover), fmt
    if ext in ('.mp3', '.wav', '.aiff'):
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            return None
        for frame in tags.values():
            if isinstance(frame, APIC):
                fmt = 'jpeg' if frame.mime.endswith('jpeg') else 'png'
                return frame.data, fmt
        return None
    if ext in ('.flac', '.ogg', '.opus'):
        audio = mutagen.File(path)
        if audio is None or not getattr(audio, 'pictures', None):
            return None
        pic = audio.pictures[0]
        fmt = 'jpeg' if 'jpeg' in pic.mime else 'png'
        return pic.data, fmt
    return None


def _cover_art_needs_update(path, data, fmt):
    """True if cover bytes or tag framing should be rewritten for Jellyfin."""
    if _cover_needs_resize(data, fmt):
        return True
    ext = os.path.splitext(path)[1].lower()
    if ext == '.mp3':
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            return True
        apic_frames = [frame for frame in tags.values() if isinstance(frame, APIC)]
        if len(apic_frames) != 1:
            return True
        frame = apic_frames[0]
        if frame.desc != 'Cover' or frame.mime != 'image/jpeg':
            return True
        if frame.type != PictureType.COVER_FRONT:
            return True
    return False


def _embed_cover(path, data, fmt):
    """Write cover art using the same payload style as Jellyfin-friendly MP3 tags."""
    if fmt != 'jpeg':
        data, fmt = _resize_cover(data, fmt)
    ext = os.path.splitext(path)[1].lower()
    if ext == '.m4a':
        audio = MP4(path)
        audio['covr'] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return
    if ext in ('.mp3', '.wav', '.aiff'):
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall('APIC')
        tags.add(APIC(
            encoding=Encoding.UTF16,
            mime='image/jpeg',
            type=PictureType.COVER_FRONT,
            desc='Cover',
            data=data,
        ))
        tags.save(path)
        return
    if ext == '.flac':
        audio = mutagen.File(path)
        pic = Picture()
        pic.data = data
        pic.mime = 'image/jpeg'
        pic.type = PictureType.COVER_FRONT
        pic.desc = 'Cover'
        audio.clear_pictures()
        audio.add_picture(pic)
        audio.save()


def _cover_from_sidecar(name):
    """Use a leftover thumbnail next to the audio file, if scdl left one."""
    base = os.path.splitext(os.path.join(storage.OUTPUT_DIR, name))[0]
    for ext in ('.jpg', '.jpeg', '.png'):
        sidecar = base + ext
        if os.path.exists(sidecar):
            with open(sidecar, 'rb') as file:
                data = file.read()
            fmt = _image_format(data)
            if fmt:
                return data, fmt
    return None


def _download_cover(track_id):
    """Fetch cover art for a SoundCloud track id."""
    url = f'https://api.soundcloud.com/tracks/{track_id}'
    params = {'quiet': True, 'no_warnings': True}
    token = storage.read_token()
    if token:
        params['username'] = 'oauth'
        params['password'] = token
    with YoutubeDL(params) as ydl:
        info = ydl.extract_info(url, download=False)
    thumb_url = None
    for thumb_id in ('t500x500', 't300x300', 'large', 't67x67'):
        for thumb in info.get('thumbnails') or []:
            if thumb.get('id') == thumb_id and thumb.get('url'):
                thumb_url = thumb['url']
                break
        if thumb_url:
            break
    if not thumb_url:
        thumb_url = info.get('thumbnail')
    if not thumb_url:
        for thumb in reversed(info.get('thumbnails') or []):
            thumb_url = thumb.get('url')
            if thumb_url:
                break
    if not thumb_url:
        return None
    response = requests.get(thumb_url, timeout=30)
    response.raise_for_status()
    fmt = _image_format(response.content)
    if not fmt:
        return None
    return response.content, fmt


def _ensure_cover_art(name, track_id=None):
    """Embed cover art in the audio file when scdl did not, and remove leftover thumbnails."""
    path = os.path.join(storage.OUTPUT_DIR, name)
    if not os.path.exists(path):
        return

    embedded = _read_embedded_cover(path)
    if embedded:
        raw_data, raw_fmt = embedded
        data, fmt = _normalize_cover(raw_data, raw_fmt)
        if raw_data != data or _cover_art_needs_update(path, raw_data, raw_fmt):
            try:
                _embed_cover(path, data, fmt)
            except Exception as err:
                print(f'Could not embed cover art for "{name}": {err}')
        _remove_sidecar_covers(name)
        return

    cover = _cover_from_sidecar(name)
    if not cover and track_id:
        cover = _download_cover(track_id)
    if not cover:
        _remove_sidecar_covers(name)
        return

    data, fmt = cover
    data, fmt = _normalize_cover(data, fmt)
    try:
        _embed_cover(path, data, fmt)
    except Exception as err:
        print(f'Could not embed cover art for "{name}": {err}')
    _remove_sidecar_covers(name)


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
