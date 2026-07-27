"""File persistence for the artist list, download history, and auth token.

All data lives in the data/ folder so it can be mounted as a single Docker volume.
"""
import json
import os
import shutil

DATA_DIR = 'data'
OUTPUT_DIR = 'output'
ARTISTS_FILE = os.path.join(DATA_DIR, 'artists.json')
HISTORY_FILE = os.path.join(DATA_DIR, 'download_history.jsonl')
TOKEN_FILE = os.path.join(DATA_DIR, 'auth_token.txt')
ARCHIVE_FILE = os.path.join(DATA_DIR, 'scdl_archive.txt')


def init():
    """Create folders and migrate data files from older versions of the app."""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    if os.path.exists('artist_list.txt') and not os.path.exists(ARTISTS_FILE):
        with open('artist_list.txt', encoding='utf-8') as file:
            save_artists([line.strip() for line in file if line.strip()])
        os.remove('artist_list.txt')

    if os.path.exists('download_history.txt') and not os.path.exists(HISTORY_FILE):
        entries = []
        with open('download_history.txt', encoding='utf-8') as file:
            for line in file:
                parts = line.strip().split(' | ', 2)
                if len(parts) == 3:
                    entries.append({'time': parts[0], 'source': parts[1], 'file': parts[2]})
        append_history(entries)
        os.remove('download_history.txt')

    if os.path.exists('auth_token.txt') and not os.path.exists(TOKEN_FILE):
        shutil.move('auth_token.txt', TOKEN_FILE)


# --- artist list ---

def read_artists():
    if not os.path.exists(ARTISTS_FILE):
        return []
    with open(ARTISTS_FILE, encoding='utf-8') as file:
        return json.load(file)


def save_artists(artists):
    with open(ARTISTS_FILE, 'w', encoding='utf-8') as file:
        json.dump(artists, file, indent=2)


def add_artist(artist):
    artists = read_artists()
    if artist and artist not in artists:
        artists.append(artist)
        save_artists(artists)


def remove_artist(artist):
    artists = read_artists()
    if artist in artists:
        artists.remove(artist)
        save_artists(artists)


# --- download history (one JSON object per line) ---

def read_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    entries = []
    with open(HISTORY_FILE, encoding='utf-8') as file:
        for line in file:
            if line.strip():
                entry = json.loads(line)
                if entry.get('source') == 'one-off':  # renamed in the UI
                    entry['source'] = 'single'
                entries.append(entry)
    return entries


def append_history(entries):
    if not entries:
        return
    with open(HISTORY_FILE, 'a', encoding='utf-8') as file:
        for entry in entries:
            file.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _entry_key(entry):
    return (entry.get('id'), entry.get('file'), entry.get('time'))


def _write_history(entries):
    with open(HISTORY_FILE, 'w', encoding='utf-8') as file:
        for entry in entries:
            file.write(json.dumps(entry, ensure_ascii=False) + '\n')


def _delete_audio_file(entry):
    if not entry.get('file'):
        return
    file_path = os.path.join(OUTPUT_DIR, entry['file'])
    if os.path.exists(file_path):
        os.remove(file_path)
    base = os.path.splitext(file_path)[0]
    for ext in ('.jpg', '.jpeg', '.png'):
        sidecar = base + ext
        if os.path.exists(sidecar):
            os.remove(sidecar)


def block_download(entry):
    """Delete the audio file but keep the history row (blocked) and archive entry."""
    _delete_audio_file(entry)
    entries = read_history()
    key = _entry_key(entry)
    for index, existing in enumerate(entries):
        if _entry_key(existing) == key:
            entries[index] = {**existing, 'blocked': True}
            break
    _write_history(entries)


def delete_download(entry):
    """Remove the audio file, history entry, and archive entry so the song can be downloaded again."""
    _delete_audio_file(entry)
    if entry.get('id'):
        remove_from_archive(entry['id'])
    remaining = [e for e in read_history() if _entry_key(e) != _entry_key(entry)]
    _write_history(remaining)


def purge_history_entry(entry):
    """Drop a blocked history row and clear the archive so the track can be fetched again."""
    if entry.get('id'):
        remove_from_archive(entry['id'])
    remaining = [e for e in read_history() if _entry_key(e) != _entry_key(entry)]
    _write_history(remaining)


def remove_from_archive(track_id):
    """Remove a track from the scdl download archive so scdl will fetch it again."""
    if not os.path.exists(ARCHIVE_FILE):
        return
    with open(ARCHIVE_FILE, encoding='utf-8') as file:
        lines = file.readlines()
    with open(ARCHIVE_FILE, 'w', encoding='utf-8') as file:
        for line in lines:
            if line.strip() != f'soundcloud {track_id}':
                file.write(line)


# --- auth token ---

def read_token():
    if not os.path.exists(TOKEN_FILE):
        return ''
    with open(TOKEN_FILE, encoding='utf-8') as file:
        return file.read().strip()


def save_token(token):
    with open(TOKEN_FILE, 'w', encoding='utf-8') as file:
        file.write(token.strip() + '\n')


def delete_token():
    if os.path.exists(TOKEN_FILE):
        os.remove(TOKEN_FILE)
