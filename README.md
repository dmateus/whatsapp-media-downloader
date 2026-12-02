# WhatsApp Media Downloader

WhatsApp photos and videos can fill an iPhone until there's no room left for an
iOS update. This app runs on your Mac, shows every WhatsApp photo and video
grouped by chat (largest chat first), and lets you go through them a sheet at a
time: keep the ones you want, discard the rest. The keepers are saved to a
folder, dated correctly, ready to upload to Google Photos. Then you can clear
WhatsApp's media on the phone.

**Everything stays on your computer.** The app reads a local iPhone backup,
runs a server only on `127.0.0.1`, and makes no network requests. It never
deletes anything from your phone or from the backup.

> Not affiliated with, endorsed by, or connected to WhatsApp or Meta.

## Requirements

- A Mac (macOS 12 or newer) and an iPhone with WhatsApp
- Python 3.9+ (already on most Macs; if not, run `xcode-select --install`)
- Free disk space for the iPhone backup

Android isn't supported: the app reads the iPhone backup format.

## Use it

1. **Back up the iPhone to this Mac.** Connect it, open Finder, select the
   iPhone, choose *Back up all the data on your iPhone to this Mac*, click
   *Back Up Now*. Encrypted and unencrypted backups both work.
2. **Give your terminal Full Disk Access** (macOS protects the backup folder):
   System Settings → Privacy & Security → Full Disk Access → turn on your
   terminal app → quit and reopen it.
3. **Run it:**
   ```sh
   git clone https://github.com/dmateus/whatsapp-media-downloader.git
   cd whatsapp-media-downloader
   ./run.sh
   ```
   The first run sets up a Python environment. The app opens at
   http://localhost:8765 (`./run.sh --no-browser` to skip opening it,
   `PORT=9000 ./run.sh` for another port).
4. **Choose the backup and import.** This takes about 10 seconds for ~25,000
   photos and videos.
5. **Sort.** Pick a chat. Each sheet starts with everything marked discard;
   click the ones to keep, press Enter for the next sheet. You can also
   discard the rest of a chat in one go, or group all chats with fewer than
   500 items into one.
6. **Save kept media** writes them to `export/<chat>/`, stamped with the date
   each was sent so Google Photos puts them on the right day. Saving is
   incremental: run it as often as you like.
7. **Upload** the `export` folder to Google Photos (photos.google.com, or
   Google Drive for desktop → *Back up to Google Photos* for large uploads).
   Check the count matches before going further.
8. **Free the space** on the iPhone: WhatsApp → Settings → Storage and Data →
   Manage Storage → open a chat → Select → Select All → Delete. Your messages
   stay; only media is removed. (Don't use iOS "Offload App": it keeps
   WhatsApp's data, so it frees almost nothing.)
9. Delete the Mac backup when you're done: Finder → Manage Backups.

Optional: **Save chats as text** writes every chat's messages (text only) to
`chats/<chat>.txt`.

## Keys

| Key | Action |
| --- | --- |
| click / 1–9 / Space | toggle keep |
| Enter | save this sheet, show the next |
| A / D | keep all / discard all on this sheet |
| Z | undo the last sheet |
| V or double-click | view large (K keep, X discard, ← → move, Esc close) |
| arrows | move focus |

## How it works

- The importer finds WhatsApp's files in the backup's `Manifest.db`, reads the
  chat database (`ChatStorage.sqlite`) for chat names, senders and dates, and
  indexes every photo and video into `data/library.db`.
- Unencrypted backups are read in place (no copy). Encrypted backups are
  decrypted with [iphone_backup_decrypt](https://github.com/jsharkey13/iphone_backup_decrypt)
  into `data/media` (photos and videos only).
- Decisions are stored per file content, so a photo forwarded to five chats is
  decided once. They survive restarts and re-imports.
- The server is plain Python standard library; the UI is plain HTML/CSS/JS.

## Your data

These folders hold your personal data. They are in `.gitignore`; delete them
when you're done:

| Folder | Contains |
| --- | --- |
| `data/` | the index, your decisions, a copy of the chat database, decrypted media |
| `export/` | the photos and videos you kept |
| `chats/` | chat text, if you saved it |

**Keep the iPhone backup until you've saved your media.** Saving reads the
files from the backup.

## License

[MIT](LICENSE)
