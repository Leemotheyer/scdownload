"""NiceGUI front end for the SoundCloud downloader."""
import asyncio

from nicegui import app, run, ui

import downloader
import storage

storage.init()

GRADIENT_TEXT = ('background: linear-gradient(to right, #ff8800, #ff3300); '
                 '-webkit-background-clip: text; -webkit-text-fill-color: transparent;')
INNER_CARD = 'w-full no-shadow border-[2px] rounded-xl'
INNER_BORDER = 'border-color: #ff3300;'
ROW_DIVIDER = 'border-bottom: 1px solid rgba(255, 51, 0, 0.4);'

download_buttons = []


def set_download_buttons(enabled):
    for button in download_buttons:
        if enabled:
            button.enable()
        else:
            button.disable()


async def confirm(message, button_text='Delete'):
    with ui.dialog() as dialog, ui.card().classes('border-[2px] rounded-xl').style(INNER_BORDER):
        ui.label(message).classes('break-words')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat')
            ui.button(button_text, on_click=lambda: dialog.submit(True), color='secondary')
    return await dialog


def notify_auth_failure():
    ui.notify('SoundCloud rejected your auth token - it has probably expired. '
              'Save a fresh one in the account section.', color='negative', timeout=10000)


# --- handlers ---

async def on_add_artist(artist_input):
    text = (artist_input.value or '').strip()
    if not text:
        ui.notify('Please enter an artist name or profile link', color='negative')
        return
    artist = await run.io_bound(downloader.extract_artist, text)
    if not artist:
        ui.notify('Could not find an artist in that text', color='negative')
        return
    storage.add_artist(artist)
    artist_input.set_value(None)
    artist_grid.refresh()


async def on_delete_artist(artist):
    if await confirm(f'Remove "{artist}" from the artist list?', 'Remove'):
        storage.remove_artist(artist)
        artist_grid.refresh()


async def on_download_all():
    if not storage.read_artists():
        ui.notify('The artist list is empty', color='negative')
        return
    if not downloader.try_acquire():
        ui.notify('A download is already in progress', color='warning')
        return
    try:
        auth_failed = await run.io_bound(downloader.download_all_artists)
        if auth_failed:
            notify_auth_failure()
        file_list.refresh()
        ui.notify('Artist downloads finished', color='positive')
    finally:
        downloader.release()


async def on_download_song(link_input):
    text = (link_input.value or '').strip()
    if not text:
        ui.notify('Please enter a link', color='negative')
        return
    if not downloader.try_acquire():
        ui.notify('A download is already in progress', color='warning')
        return
    try:
        ok, auth_failed = await run.io_bound(downloader.download_single, text)
        file_list.refresh()
        if auth_failed:
            notify_auth_failure()
        if ok:
            ui.notify('Download complete', color='positive')
            link_input.set_value(None)
        else:
            ui.notify('Download failed - check the console for details', color='negative')
    finally:
        downloader.release()


# --- scheduled artist downloads (runs server-side, no browser needed) ---

async def scheduled_download_loop():
    while True:
        settings = storage.read_settings()
        interval = settings['schedule_hours'] * 3600 if settings['schedule_enabled'] else 300
        await asyncio.sleep(interval)
        settings = storage.read_settings()
        if not settings['schedule_enabled']:
            continue
        if not storage.read_artists():
            continue
        if not downloader.try_acquire():
            continue  # a manual download is running; next cycle will catch up
        try:
            print('Running scheduled artist list download')
            await run.io_bound(downloader.download_all_artists)
        finally:
            downloader.release()


app.on_startup(lambda: asyncio.create_task(scheduled_download_loop()))


async def confirm_remove_download(filename):
    """Ask whether to remove a download; returns None (cancel), False (allow re-download), or True (blocked)."""
    with ui.dialog() as dialog, ui.card().classes('border-[2px] rounded-xl').style(INNER_BORDER):
        ui.label(f'Remove "{filename}"?').classes('break-words')
        dont_download_again = ui.checkbox("Don't download again")
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
            ui.button('Remove', on_click=lambda: dialog.submit(dont_download_again.value),
                      color='secondary')
    return await dialog


async def on_remove_download(entry):
    filename = entry.get('file', '?')
    choice = await confirm_remove_download(filename)
    if choice is None:
        return
    if choice:
        await run.io_bound(storage.block_download, entry)
        file_list.refresh()
        ui.notify('File removed - this song will not be downloaded again', color='positive')
    else:
        await run.io_bound(storage.delete_download, entry)
        file_list.refresh()
        ui.notify('Removed - the song can be downloaded again', color='positive')


async def on_purge_history(entry):
    filename = entry.get('file', '?')
    if await confirm(
            f'Remove "{filename}" from history and allow downloading it again?',
            'Remove from history'):
        await run.io_bound(storage.purge_history_entry, entry)
        file_list.refresh()
        ui.notify('Removed from history - the song can be downloaded again', color='positive')


def on_save_token(token_input):
    token = (token_input.value or '').strip()
    if not token:
        ui.notify('Please paste a token first', color='negative')
        return
    storage.save_token(token)
    token_input.set_value(None)
    token_status.refresh()
    ui.notify('Token saved - downloads will now use your account', color='positive')


def on_clear_token():
    storage.delete_token()
    token_status.refresh()
    ui.notify('Token removed', color='positive')


def on_save_settings(format_select, schedule_enabled, schedule_hours, playlist_subfolders):
    storage.save_settings({
        'audio_format': format_select.value,
        'schedule_enabled': schedule_enabled.value,
        'schedule_hours': schedule_hours.value,
        'playlist_subfolders': playlist_subfolders.value,
    })
    schedule_blurb.refresh()
    ui.notify('Settings saved', color='positive')


# --- refreshable sections ---

@ui.refreshable
def artist_grid():
    artists = storage.read_artists()
    with ui.column().classes('w-full gap-0'):
        if not artists:
            ui.label('No artists yet').classes('py-2 opacity-60')
        for artist in artists:
            with ui.row().classes('w-full items-center flex-nowrap gap-2 py-1').style(ROW_DIVIDER):
                ui.label(artist).classes('flex-grow min-w-0 truncate')
                ui.button(icon='delete', on_click=lambda artist=artist: on_delete_artist(artist)) \
                    .props('flat round dense color=secondary')


@ui.refreshable
def token_status():
    if storage.read_token():
        with ui.row().classes('items-center gap-1'):
            ui.icon('check_circle', color='positive')
            ui.label('Token saved - downloads use your account (original quality when available)')
    else:
        with ui.row().classes('items-center gap-1'):
            ui.icon('info', color='warning')
            ui.label('No token saved - downloads work fine, but original-quality files are unavailable')


@ui.refreshable
def schedule_blurb():
    settings = storage.read_settings()
    if settings['schedule_enabled']:
        ui.label(
            f'New songs are also downloaded automatically every {settings["schedule_hours"]} hours'
        ).classes('text-xs opacity-60')
    else:
        ui.label('Automatic artist downloads are disabled (see Settings)').classes('text-xs opacity-60')


@ui.refreshable
def file_list():
    history = storage.read_history()
    with ui.scroll_area().classes('w-full h-[50vh]'):
        if not history:
            ui.label('Nothing downloaded yet').classes('py-2 opacity-60')
        for entry in reversed(history):
            blocked = entry.get('blocked')
            with ui.row().classes('w-full items-center flex-nowrap gap-2 py-2 pr-2').style(ROW_DIVIDER):
                with ui.column().classes('flex-grow min-w-0 gap-0'):
                    label_classes = 'w-full break-words'
                    if blocked:
                        label_classes += ' line-through opacity-50'
                    ui.label(entry.get('file', '?')).classes(label_classes)
                    with ui.row().classes('items-center flex-nowrap gap-2'):
                        ui.label(entry.get('source', '?')).classes('text-xs whitespace-nowrap') \
                            .style('color: #ff8800;')
                        ui.label(entry.get('time', '')).classes('text-xs whitespace-nowrap opacity-60')
                if blocked:
                    ui.button(icon='undo', on_click=lambda entry=entry: on_purge_history(entry)) \
                        .props('flat round dense color=secondary') \
                        .tooltip('Remove from history and allow download again')
                else:
                    ui.button(icon='delete', on_click=lambda entry=entry: on_remove_download(entry)) \
                        .props('flat round dense color=secondary')


# --- page layout ---

_ui_settings = storage.read_settings()

ui.colors(primary='#ff8800', secondary='#ff3300', accent='#ff3300')

ui.query('.nicegui-content').classes('p-2 sm:p-4')

with ui.card().classes('w-full max-w-5xl mx-auto border-[2px] rounded-xl p-3 sm:p-6') \
        .style('border-color: #ff8800; box-shadow: 0px 0px 6px #ff8800;'):
    ui.label('Soundcloud Downloader') \
        .classes('w-full text-center text-3xl sm:text-4xl font-bold mb-2') \
        .style(GRADIENT_TEXT)

    with ui.grid().classes('w-full gap-3 sm:gap-4 grid-cols-1 lg:grid-cols-2 items-start'):
        with ui.card().classes(INNER_CARD).style(INNER_BORDER):
            ui.label('Artist List').classes('text-2xl font-bold').style(GRADIENT_TEXT)
            artist_grid()
            with ui.row().classes('w-full items-center flex-nowrap gap-2'):
                artist_input = ui.input('Add artist').classes('flex-grow min-w-0').props('dense outlined')
                ui.button(icon='add', on_click=lambda: on_add_artist(artist_input)).props('round dense')
            download_buttons.append(
                ui.button('Download all artists', icon='download', on_click=on_download_all).classes('w-full'))
            schedule_blurb()

        with ui.column().classes('w-full gap-2'):
            with ui.card().classes(INNER_CARD).style(INNER_BORDER):
                ui.label('Single Download').classes('text-2xl font-bold').style(GRADIENT_TEXT)
                song_link = ui.input('Soundcloud Link').classes('w-full').props('dense outlined')
                download_buttons.append(
                    ui.button('Download', icon='download',
                              on_click=lambda: on_download_song(song_link)).classes('w-full'))
            with ui.column().classes('w-full gap-1 px-1') as progress_area:
                progress_label = ui.label('').classes('text-sm')
                progress_bar = ui.linear_progress(value=0, show_value=False, size='12px') \
                    .props('rounded instant-feedback')
            progress_area.visible = False

    with ui.card().classes(INNER_CARD + ' mt-3 sm:mt-4').style(INNER_BORDER):
        with ui.row().classes('w-full items-center justify-between flex-nowrap'):
            ui.label('Download History').classes('text-2xl font-bold').style(GRADIENT_TEXT)
            ui.button(icon='refresh', on_click=lambda: file_list.refresh()).props('flat round dense')
        file_list()

    with ui.card().classes(INNER_CARD + ' mt-3 sm:mt-4').style(INNER_BORDER):
        ui.label('Settings').classes('text-2xl font-bold').style(GRADIENT_TEXT)
        with ui.column().classes('w-full gap-3'):
            format_select = ui.select(
                {'m4a': 'M4A (AAC, default)', 'mp3': 'MP3', 'wav': 'WAV'},
                value=_ui_settings['audio_format'],
                label='Download format',
            ).classes('w-full').props('dense outlined')
            schedule_enabled = ui.checkbox(
                'Automatic artist downloads',
                value=_ui_settings['schedule_enabled'],
            )
            schedule_hours = ui.number(
                'Download interval (hours)',
                value=_ui_settings['schedule_hours'],
                min=1,
                max=168,
                step=1,
            ).classes('w-full').props('dense outlined')
            playlist_subfolders = ui.checkbox(
                'Save playlists in subfolders',
                value=_ui_settings['playlist_subfolders'],
            )
            ui.label(
                'Format applies to new downloads only. WAV files are larger; MP3 and M4A use '
                'SoundCloud streams. With an auth token, originals may still be used when allowed.'
            ).classes('text-xs opacity-60')
            ui.button(
                'Save settings',
                icon='save',
                on_click=lambda: on_save_settings(
                    format_select, schedule_enabled, schedule_hours, playlist_subfolders),
            ).props('dense')

    with ui.card().classes(INNER_CARD + ' mt-3 sm:mt-4').style(INNER_BORDER):
        ui.label('SoundCloud Account (optional)').classes('text-2xl font-bold').style(GRADIENT_TEXT)
        token_status()
        with ui.row().classes('w-full items-center flex-nowrap gap-2'):
            token_input = ui.input('Auth token', password=True, password_toggle_button=True) \
                .classes('flex-grow min-w-0').props('dense outlined')
            ui.button('Save', on_click=lambda: on_save_token(token_input)).props('dense')
            ui.button('Remove', on_click=on_clear_token).props('dense flat color=secondary')
        with ui.expansion('How do I get my auth token?', icon='help_outline').classes('w-full'):
            ui.markdown(
                'Adding your SoundCloud auth token lets scdl download the **original uploaded file** '
                '(e.g. lossless WAV/FLAC) when the artist allows it, and also lets you download '
                'your private tracks and playlists.\n\n'
                '1. Open [soundcloud.com](https://soundcloud.com) in your browser and **log in**\n'
                '2. Press **F12** to open developer tools\n'
                '3. Go to the **Application** tab (Chrome/Edge) or **Storage** tab (Firefox)\n'
                '4. In the left sidebar expand **Cookies** and select `https://soundcloud.com`\n'
                '5. Find the cookie named **`oauth_token`** and copy its **value** '
                '(it looks like `2-123456-123456789-AbCdEfGhIjKlMn`)\n'
                '6. Paste it in the field above and press **Save**\n\n'
                '*The token is stored in plain text in `data/auth_token.txt`, so only use this on '
                'a machine you trust. If you log out of SoundCloud in the browser the token stops working '
                'and you will need to repeat these steps.*'
            )

_seen_history_version = 0


def poll_download_state():
    """Keep the progress bar, buttons, and history in sync with the downloader."""
    global _seen_history_version
    state = downloader.progress
    progress_area.visible = state['active']
    if state['active']:
        progress_label.set_text(state['label'])
        progress_bar.set_value(round(state['value'], 3))
    set_download_buttons(not downloader.is_downloading)
    if _seen_history_version != downloader.history_version:
        _seen_history_version = downloader.history_version
        file_list.refresh()


ui.timer(0.3, poll_download_state)

ui.run(dark=True, title='Soundcloud Downloader')
