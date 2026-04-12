# HolmgaardImageViewer — Claude instructions

## After every feature or fix

Always `git commit` the changes when a feature or fix is complete. Do not wait for the user to ask.

## App overview

Full-screen image viewer built with PySide6 (Qt6), designed for browsing and culling large photo libraries organised in year subdirectories.

## Key architecture

- `main.py` — entry point; captures stdout/stderr and Qt messages to the action log
- `src/viewer_window.py` — main window; all keyboard handling, navigation, zoom, grid logic
- `src/single_view.py` — single-image display widget with info overlay
- `src/grid_view.py` — multi-image grid widget (2×2 … 5×5); custom paint, pre-scaled pixmaps
- `src/image_cache.py` — two-level LRU cache (full-res + thumbnails); background `ThreadPoolExecutor` with stale-job cancellation and directional preloading
- `src/image_index.py` — scans year dirs, maintains sorted list, handles filtering and filename parsing
- `src/file_manager.py` — rename, category assignment, caption editing, delete/trash, undo
- `src/dialogs.py` — all dialogs: GoToDate, Filter, Caption, Setup, Categories, Rename, Help
- `src/settings_manager.py` — JSON settings persistence (`settings.json` in project root)
- `src/action_log.py` — append-only action log at `/tmp/HolmgaardImageViewer.log`

## Filename encoding

Images carry metadata in the filename stem:

```
<base> [<CATS>|"-"] [<caption>]
```

- `CATS` — one or more adjacent uppercase category letters, e.g. `R`, `RH`
- `-` placeholder — caption present but no category
- Examples: `20221208-125734-Pixel W`, `20221208-125734-Pixel W RH holiday trip`

## Navigation & views

- Single view (default) and grid views: 2×2, 3×3, 4×4, 5×5 (`-` / `+` / `Tab`)
- Arrow keys, Space/Backspace, PageUp/Down, Home/End
- Key-repeat acceleration: multiplier grows with hold duration, adapts to keyboard repeat rate
- Directional cache preloading during acceleration; symmetric cancel window on reversal

## Grid behaviour

- Scrolls vertically only; right edge wraps to first column of next row
- Non-blocking thumbnail loading; 80 ms poll timer fills blank cells
- After category/caption edit, selection advances to next cell
- Empty cells (beyond image count) are fully blank

## Categories & captions

- Multiple categories per image (additive toggle)
- Caption optional; stored without category using `-` placeholder
- Shift+category key → assign category and prompt for caption
- `C` → edit caption only

## Cache

- Full-res: 200 images; thumbnails: 600 images (1024 px long side)
- 8 background worker threads
- `preload_around` (steady-state, no cancellation)
- `preload_directional` (acceleration; cancels stale jobs outside 2× window)

## Settings (`settings.json`)

```json
{
  "image_root": "/path/to/photos",
  "last_image_path": "/path/to/last/viewed.jpg",
  "categories": {"R": "Rostgaardsvej", "W": "Work", "H": "Hobby", "T": "Temporary"},
  "show_overlay": true,
  "filter_category": null,
  "filter_pattern": null
}
```

## Key shortcuts (summary)

| Key | Action |
|-----|--------|
| `→` / `Space` | Next image |
| `←` / `Backspace` | Previous image |
| `PageDown/Up` | Jump ±10 (accelerates) |
| `-` / `+` | Zoom out / in (grid size) |
| `Tab` | Toggle 2×2 grid |
| `R/W/H/T/…` | Toggle category |
| `Shift+cat` | Toggle category + edit caption |
| `C` | Edit caption |
| `F2` | Rename (prepends timestamp if missing) |
| `Delete` | Trash; `Shift+Delete` permanent delete |
| `Ctrl+C` | Copy image / marked filenames to clipboard |
| `Ctrl+Shift+C` | Copy all filtered images to subdirectory |
| `F` | Filter by category or pattern |
| `Ctrl+G` | Go to date |
| `Ctrl+Z` | Undo last rename |
| `Ctrl+E` | Edit category definitions |
| `Escape` | Clear filter or quit |
| `?` | Help |

## Development

```bash
./run.sh          # start (focuses existing window if already running)
```

Log: `/tmp/HolmgaardImageViewer.log`
