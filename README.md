# HolmgaardImageViewer

Full-screen image viewer optimised for browsing large photo archives stored in
year-named directories (`2024/`, `2025/`, …).

## Features

- **Full-screen display** with smooth EXIF-aware rendering
- **Background preloading** — next images are always ready
- **Category tagging** via single-key shortcuts; encoded directly in the filename
- **2×2 grid view** for comparing and culling duplicate shots
- **Date navigation** (`Ctrl+G`) — jump to any date instantly
- **Filtering** by category or filename pattern (`F`)
- **Undo** deletes, renames, categories, captions and rotations (`Ctrl+Z`) until you quit; deleted files are removed from disk on exit
- **Persists** position and filter across sessions

## File naming convention

Categories are appended to the filename stem:

```
ORIGINAL_NAME CATEGORY [caption].ext

Examples:
  DSC00123 R.jpg              ← Rostgaardsvej, no caption
  DSC00456 W Beach sunset.jpg ← Work, with caption
```

## Keyboard shortcuts

### Single-image view

| Key | Action |
|-----|--------|
| `→` / `Space` | Next image |
| `←` / `Backspace` | Previous image |
| `Page Down / Up` | First image of the later / earlier directory |
| `Home / End` | First / last image |
| `R` `W` `H` `T` … | Assign/toggle category (defined in settings) |
| `Shift` + cat key | Assign category and enter caption |
| `C` | Edit caption (category must be set) |
| `Delete` | Move current image to trash |
| `Shift+Delete` | Permanently delete |
| `Ctrl+Z` | Undo (delete, rename, category, caption, rotation) |
| `Ctrl+←` / `Ctrl+→` | Rotate JPEG counter-clockwise / clockwise, saved at once (also in grid view) |
| `Ctrl+G` | Go to date… |
| `F` / `Ctrl+F` / `F3` | Filter dialog |
| `I` | Toggle info overlay |
| `Escape` | Quit (the filter is kept) |
| `Ctrl+O` | Change image root directory |
| `Ctrl+E` | Edit category definitions |
| `Ctrl+Q` | Quit |

### Grid view (2×2)

| Key | Action |
|-----|--------|
| Arrow keys | Move selection |
| `Space` | Toggle mark for deletion |
| `Delete` | Trash all marked, or the selected image if none are marked |
| `Shift+Delete` | Same, but permanently |
| `Enter` | Open selected image in single view |
| `Page Down / Up` | First image of the later / earlier directory |
| `Escape` | Back to single view |

## Order

Images run from oldest to newest. Directories are sorted by the date in their
name; within a year, the directory named just by the year (`2026`) comes after
the specific ones (`2026 - Ulrik Birchs Alle`).

## Debugging and performance tests

`--debug` logs every key press (`KEY`) and when the screen is completely drawn
(`SHOWN`, with milliseconds since the key; `PAINT` for incomplete frames,
`SUPERSEDED` when the next key came first).

`--keys` plays a key script, prints latency statistics and exits. It is
read-only: only navigation keys work, and settings and photo directories are
not written.

```bash
python main.py --keys "- - - idle Down*20 idle hold:Down*90 idle PageDown*5" \
    --start /path/to/image.jpg --log /tmp/perf.log
# without opening a window on screen, at the pixel size of a 4K display:
QT_QPA_PLATFORM=offscreen QT_SCALE_FACTOR=2 python main.py --window 1920x1200 --keys "…"
```

The script syntax is described in `src/key_driver.py`.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

When developing, enable the hook that keeps the version number (commit height, in `src/version.py`) up to date, once per clone:

```bash
git config core.hooksPath .githooks
```

On first launch you will be prompted to select your image root directory
(the folder that contains the year subdirectories).

## Categories

Default categories (editable at runtime via `Ctrl+E` or directly in `settings.json`):

| Key | Name |
|-----|------|
| `R` | Rostgaardsvej |
| `W` | Work |
| `H` | Hobby |
| `T` | Temporary |

## Settings

`settings.json` is stored in the program directory and is excluded from git.
It records your last position, active filter, and category definitions.
