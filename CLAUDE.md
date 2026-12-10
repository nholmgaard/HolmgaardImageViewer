# HolmgaardImageViewer — Claude instructions

## Session startup

When invoked with no arguments in this directory, greet the user briefly, summarise the last few git commits to show what was recently done, and ask what to work on next. Do not wait for the user to say anything first.

## After every feature or fix

Always `git commit` the changes when a feature or fix is complete. Do not wait for the user to ask.

### Version
The version is the git commit height, stored in `src/version.py` so it is known without git. `.githooks/pre-commit` updates and stages that file on every commit; it is shown in the help dialog and in the session-start line of the log.

- Before committing, check that `git config core.hooksPath` prints `.githooks`; if not, set it with `git config core.hooksPath .githooks`.
- Never skip the hook (`--no-verify`) and never edit `src/version.py` by hand.
- Rebase and cherry-pick do not run the hook, so check the number afterwards.

---

## Design specifications

### Purpose
Personal full-screen photo viewer for browsing, tagging, and culling a large library of family/hobby photos. Photos are organised in year subdirectories under a single root. The viewer must feel fast and keyboard-driven at all times.

### Views
- **Single view** — one image fills the screen with an optional info overlay (filename, categories, caption, position).
- **Grid view** — 2×2, 3×3, 4×4, or 5×5 thumbnails for quick comparison and bulk culling. Zoom out/in through the sizes with `-`/`+`.
- Grid scrolls **vertically only**. Right-arrow at the right edge wraps to the first column of the next row; left-arrow at the left edge wraps to the last column of the previous row.
- After assigning a category or caption in grid view, the selection automatically advances to the next cell.
- Empty cells (past the end of the image list) are fully blank — no placeholder, no label.

### Navigation
- Images run oldest → newest; `→` and `Space` go newer.
- Directories are sorted by the date in their name. Within a year the plain-year directory (`2026`) is the latest, after the specific ones (`2026 - Ulrik Birchs Alle`).
- Arrow keys and Space/Backspace move one image at a time.
- PageDown/PageUp go to the first image of the later/earlier top-level directory (in grid view it is placed top-left).
- In single view, holding an arrow/Space/Backspace accelerates: the multiplier grows by 1 for every ~10 auto-repeat events, adapting automatically to the keyboard's repeat rate. Releasing the key resets immediately.
- Grid view does **not** accelerate.
- Grid delete marks follow their image and are dropped when it scrolls off screen.

### Filename encoding
All metadata lives in the filename — no sidecar files. The stem format is:

```
<base> [<CATS> | "-"] [<caption>]
```

- `base` — the core name, ideally starting with `YYYYMMDD-HHMMSS`
- `CATS` — one or more uppercase category letters written adjacently, e.g. `R`, `RH`, `RWT`
- `-` — literal hyphen used as a placeholder when a caption exists but no category
- `caption` — free text after the category token

Examples:
- `20221208-125734-Pixel W` — base only
- `20221208-125734-Pixel W R` — base + category R
- `20221208-125734-Pixel W RH holiday trip` — base + categories R and H + caption
- `20221208-125734-Pixel W - holiday trip` — base + caption, no category

### Categories
- Defined in `settings.json` as single uppercase letters mapped to names (e.g. `R → Rostgaardsvej`).
- Pressing a category key toggles that category on/off for the current image (additive — multiple categories allowed).
- `Shift+category` toggles the category and opens a caption dialog.
- `C` opens the caption dialog without touching categories.
- Categories are editable at runtime via `Ctrl+E`; new ones can be added with the `+` button.
- The dialog warns about letters that are already shortcuts (`C`, `F`, `I`, `X`) and refuses duplicates and non-letters. A new single-letter shortcut must be added to `RESERVED_LETTERS` in `src/dialogs.py`.

### Rename (F2)
- Edits the base portion of the filename; categories and caption are preserved.
- If the base does not already start with a `YYYYMMDD-HHMMSS` timestamp, one is prepended automatically — sourced from EXIF `DateTimeOriginal`, falling back to file mtime.

### Rotation (Ctrl+← / Ctrl+→)
- Rotates the current (grid: selected) JPEG 90° counter-clockwise / clockwise and saves immediately.
- Lossless: only the EXIF `Orientation` tag changes (`src/jpeg_rotate.py`); the compressed image data is never touched, and rotating back restores a file that had the tag byte for byte (one without keeps an added tag saying "normal"). The viewer honours the tag via `QImageReader.setAutoTransform(True)`.
- JPEG only; other formats show a message. Files with a maker note but no orientation tag are refused rather than risk corrupting the maker note.

### Deletion
- `Delete` moves to the system trash (`_deleted/` subfolder without `send2trash`). `Shift+Delete` removes permanently.
- Deletion is deferred: the image is hidden at once and the file is deleted on exit. The list is kept in `settings.json` (`pending_deletes`); if the program did not exit cleanly, those files are trashed at the next start.

### Undo (Ctrl+Z)
- Takes back deletes, renames, category and caption changes and rotations, one user action at a time. The buffer is lost on exit.
- Copies made with `Ctrl+Shift+C` and category definitions are not undone.
- In grid view, mark cells with `Space`, then delete all marked at once; with nothing marked, `Delete` removes the selected cell.

### Filtering
- Filter by category (any image containing that category letter) or by filename substring.
- The active filter is shown in the overlay/status bar: `167 / 2311  (filtered: 167 of 2311 on R Rostgaardsvej)`.
- A restart shows what was on screen: selected image, grid size and scroll position (not delete marks).
- The filter persists across runs. It is only changed or cleared in the filter dialog; `Escape` quits and keeps it.

### Copy filtered images (Ctrl+Shift+C)
- Copies all currently displayed (filtered) images to `<image_root>/<key> <name>/` (or pattern name).
- Skips files already present in the destination; reports count.
- Requires an active filter; shows a message if none is set.

### Clipboard (Ctrl+C)
- Single view: copies the current image as a pixmap.
- Grid view with marks: copies a `;`-separated list of full file paths.

### Logging
- Every user action is appended to `/tmp/HolmgaardImageViewer.log` (`%TEMP%` on Windows) with wall-clock time and session-relative elapsed time.
- stdout, stderr, and Qt diagnostic messages are also captured there.

### Performance design
- Two-level cache: up to 60 full-res `QImage`s and 1000 thumbnail `QImage`s (800 px long side).
- Full-res images are decoded at screen resolution using `QImageReader.setScaledSize()` (DCT subsampling for JPEG/HEIC — fast and memory-efficient).
- Thumbnails are decoded on background threads; cell-size scaling and `QPixmap` conversion happen on the main thread, only for cells whose image changed.
- Up to 12 background loader threads (one per core, min 4). Grid refresh is non-blocking; a 80 ms poll timer fills in cells as thumbnails arrive.
- Prefetch follows reachability, not fixed windows: `prefetch.py` lists what is on screen, then what any single key press (arrows, PageUp/Down, zoom, Home/End) would show, then a look-ahead in the direction of travel. It uses the same `navigation.py` functions as the key handlers — change movement there so both stay in step.
- Each new plan replaces the previous one; running decodes are never cancelled.
- Measure changes with `--keys` (scripted, read-only runs) and `--debug`; see README.

---

## Key architecture

- `main.py` — entry point; captures stdout/stderr and Qt messages to the action log
- `src/viewer_window.py` — main window; all keyboard handling, navigation, zoom, grid logic
- `src/single_view.py` — single-image display widget with info overlay
- `src/grid_view.py` — multi-image grid widget; custom paint, pre-scaled pixmaps
- `src/image_cache.py` — two-level LRU cache; background threads work through the current plan
- `src/navigation.py` — pure model of where each key leads and what is then visible
- `src/prefetch.py` — ordered list of what to load next
- `src/render_log.py` — debug timing from key press to completely drawn screen
- `src/key_driver.py` — scripted key input for performance tests
- `src/image_index.py` — scans year dirs, maintains sorted list, handles filtering and filename parsing
- `src/jpeg_rotate.py` — lossless rotation via the EXIF orientation tag
- `src/file_manager.py` — rename, category assignment, caption editing, delete/trash, undo
- `src/dialogs.py` — all dialogs: GoToDate, Filter, Caption, Setup, Categories, Rename, Help
- `src/settings_manager.py` — JSON settings persistence (`settings.json` in project root)
- `src/action_log.py` — append-only action log at `/tmp/HolmgaardImageViewer.log`

## Settings (`settings.json`)

```json
{
  "image_root": "/path/to/photos",
  "last_image_path": "/path/to/last/viewed.jpg",
  "categories": {"R": "Rostgaardsvej", "W": "Work", "H": "Hobby", "T": "Temporary"},
  "show_overlay": true,
  "grid_zoom": 0,
  "grid_offset": 0,
  "pending_deletes": [],
  "filter_categories": [],
  "filter_pattern": null,
  "filter_exclude_categories": [],
  "filter_exclude_pattern": null,
  "private_exclude_patterns": "*gravid*;nøgen;kort 6"
}
```

`private_exclude_patterns` — semicolon-separated list of fnmatch patterns (e.g. `*gravid*;nøgen;kort 6`). Matched case-insensitively against every path component (filename and each parent directory name). Matching images are excluded at scan time and are invisible in all counts.

## Key shortcuts (summary)

| Key | Action |
|-----|--------|
| `→` / `↓` / `Space` | Next image |
| `←` / `↑` / `Backspace` | Previous image |
| `PageDown/Up` | Later / earlier directory |
| `-` / `+` | Zoom out / in (grid size) |
| `R/W/H/T/…` | Toggle category |
| `Shift+cat` | Toggle category + edit caption |
| `C` | Edit caption |
| `F2` | Rename (prepends timestamp if missing) |
| `Delete` | Trash; `Shift+Delete` permanent delete |
| `Ctrl+C` | Copy image / marked filenames to clipboard |
| `Ctrl+Shift+C` | Copy all filtered images to subdirectory |
| `F` / `Ctrl+F` / `F3` | Filter by category or pattern (the dialog has an Edit categories button) |
| `Ctrl+G` | Go to date |
| `Ctrl+Z` | Undo (delete, rename, category, caption, rotation) |
| `Ctrl+←` / `Ctrl+→` | Rotate JPEG counter-clockwise / clockwise (lossless, saved at once) |
| `Ctrl+E` | Edit category definitions |
| `Escape` | Quit (grid: back to single view) |
| `?` | Help |

## Development

```bash
./run.sh          # start (focuses existing window if already running)
```

Log: `/tmp/HolmgaardImageViewer.log`
