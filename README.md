# rmlabels

Puts shipping labels onto 4-up A4 label sheets (J8169 / L7169, 99.1 × 139 mm):

```
1 | 2
3 | 4
```

It takes PDFs from any carrier or marketplace, images and screenshots, and text-only labels. You can
use it from the command line, from Raycast, or from a small web UI that also works on your phone.

## Install

```sh
uv tool install --force -e ~/code/rmlabels     # puts `rmlabels` in ~/.local/bin
```

Settings go in `~/.config/rmlabels/config.toml`: printer, alignment nudge, text presets, mail, and the
web UI's `allowed_hosts` and `api_token`. Every key is optional. The queue, print history and which
labels on the sheet are used live in `~/.local/share/rmlabels/`.

## Command line

```sh
rmlabels [--start N|auto] [--print|--preview] [--mono] [--draft] [--fill] [--text TEXT ...] FILE ...
rmlabels --grid --print --mono           # alignment test sheet
rmlabels serve                           # web UI on http://127.0.0.1:8765
rmlabels fetch-mail                      # pull label attachments from email into the web queue
```

| Flag | What it does |
|---|---|
| `--start N` | Where the first label goes, `1`–`4` (default `1`); labels before it count as used |
| `--start auto` | Uses the saved sheet: fills the free labels on your last part-used sheet, gaps included |
| `--preview` | Opens the result in Preview. This is the default and uses up nothing. |
| `--print` | Prints at 100% (Fine, 720 dpi) and records the job in history |
| `--mono` | Black cartridge only. Raycast and the web UI default to this; the CLI doesn't. |
| `--draft` | 360 dpi. Faster, but barcodes are less sharp. |
| `--fill` | Allows small PDF labels to be enlarged. Images always fill the label. |
| `--text TEXT` | Adds a text-only label (repeatable). Use `\n` for a new line and `@name` for a preset. Text labels go after the files. |

```sh
rmlabels --print --mono a.pdf b.png                  # a PDF and a screenshot
rmlabels --start auto --print --mono --text @fragile label.pdf
rmlabels --text "Please leave with\nnumber 12"      # preview a note
```

**Input**
- **PDFs:** each page counts as one label. Whitespace is trimmed, Click & Drop 2-up and 4-up pages
  are split, and landscape labels are rotated. Parcel2Go's stray `↑` is removed. Full-page 4×6in
  thermal labels, including FedEx international ones that are a single raster picture, are placed
  whole and shrunk to about 87%, and their barcodes still scan. Pages with only
  text (no barcode or image) are skipped with a warning; use `--text` for notes instead.
- **Images:** PNG, JPG, HEIC, WebP, GIF, TIFF and BMP. White margins are trimmed and the image is
  scaled to fill the label. Crop screenshots first if they include app chrome, because only white
  is trimmed.
- **Our own sheets:** feeding an `rm-labels-*.pdf` back in splits it into its labels again.
- Nothing is ever changed in your original files.

**Output and state**
- Each run saves `~/Downloads/rm-labels-<date>-<time>.pdf`.
- A real print updates which labels on the sheet are used (`used_mask`, with `next_position` kept
  alongside for older tools) and adds the job to history.
- Printing a file that has been printed before gives a warning.
- Sheets print in order, sheet 1 first (`outputorder=normal`; the Epson driver would otherwise print the last
  page first). On a part-used sheet, sheet 1 is the one that skips the used labels, so load the part-used sheet
  where the printer takes it first.

## Web UI

The LaunchAgent `com.finjo.rmlabels-web` runs it at http://127.0.0.1:8765.
`tailscale serve --bg --https=8765 http://127.0.0.1:8765` makes it available at
**https://<your-mac>.<your-tailnet>.ts.net:8765**, from the tailnet only.

- Drop files, paste a screenshot (⌘V, even while typing in the text box) or tap to choose. Add text
  labels, with preset buttons that leave whatever you've typed alone.
- **The sheet in the printer:** tap any label you've already peeled off, in any order. It shows
  which spots *will print*, and the preview shades the used ones. *Save this as the sheet in the
  printer* remembers it (after a jam, or when you load a different sheet). When a job needs more than one
  sheet, it tells you that sheet 1 goes on the part-used sheet, and the previews are labelled in print order.
- Each queued file shows a thumbnail. Badges show *no label found*, *N labels* and
  *printed before* (duplicate). Click a sheet preview to enlarge it.
- **Print and Clear are two taps:** the first tap shows exactly what will happen ("Tap again to
  print 3 labels on 2 sheets…"), the second sends it. They never use the browser's own confirm
  box, which browsers can silently block.
- **After Print** a status line follows the job in CUPS: *Sent*, *Printing…*, *Finished spooling*,
  or *The print failed* with the printer's reason (out of paper, jam…) and **Undo this print**.
  "Finished spooling" means CUPS is done, not that paper is in the tray.
- **Safety:** if the queue changed since you looked (phone upload, email, another tab) Print refuses
  and shows you the new queue. Open tabs refresh themselves within about 15 seconds. Two taps
  or two devices can never print the same sheet twice.
- **Undo** appears after removing an item or Clearing the queue. **History** shows how each print
  went, pages through older ones, reopens the sheet PDF or forgets a print. Tick what to take from a
  label print, then *Open again in Labels* (back in the queue), *Open in Freeform* or *Open in Cards*
  (a new plan holding the ticked files; text labels are left out). A Cards or Freeform print has
  *Open the plan* and *Copy to Freeform* / *Copy to Cards*: a new plan of the other kind with the
  same artwork (not its layout). The print and its plan stay as they were.
- A printer line shows problems before you print, and *Print test grid* is the alignment sheet.
- Your ink and quality choices are remembered across devices.
- Failed requests, a lost connection or a timeout show a message at the top of the page instead of doing nothing.
- On iPhone: Safari → Share → *Add to Home Screen*.

**Security.** The app only answers to `localhost`, `127.0.0.1` and `*.ts.net` names (add others with
`allowed_hosts = ["labels.home"]`), refuses cross-site POSTs, and limits uploads to 25 MB per file.
Anyone on your tailnet can use it. To require a token from the phone Shortcut, set
`api_token = "…"` in the config and add the header `Authorization: Bearer …` to its request.
Logs: `~/.local/share/rmlabels/rmlabels.log` (rotated) and `~/Library/Logs/rmlabels/web.log`.

### Cards tab (business cards on plain A4)
For printing cards on uncut A4 paper and cutting them with a guillotine. Separate from the label queue: it
has its own artwork and never touches the sheet position the Labels tab tracks.

1. **Add artwork.** Drop PDFs or pictures. A 2-page PDF is one card (page 1 front, page 2 back); separate
   files work too: add the front, then "Add back" on it, or set one shared back (a logo) for every card.
   Several designs can share a sheet ("Cards" per design, 0 = share what's left).

   **Already arranged a sheet yourself?** A page that holds several cards (your own cut lines, crop ticks, white
   gaps between cards, or the same picture placed again and again, including a scan or photo of a printed sheet)
   is spotted and shown with the cuts drawn on it in red. Check them, fix *Across*, *Down* or the block's edges
   (mm from the page's top-left) if needed, then **Split**: each card becomes its own design, identical cards
   become one design, and with a 2-page file each back is paired with the card in front of it and **centred on
   it**, so backs you placed a little off come out straight. Say how page 2 was laid out (turned over left to
   right, the usual setting; top to bottom; or the same places as the fronts). On an empty plan the card size
   and layout are then set to match the sheet (shrunk by up to 3% if it wouldn't fit inside the printer's
   margins); otherwise you're offered *Use this sheet's layout*. *Keep as one page* leaves it as it is, and
   *Split…* on any design splits one that wasn't spotted.
2. **Layout.** Cards are never turned; as many as fit go on (UK 85 × 55 mm gives 2 × 5). Preset sizes, custom
   size, a gap between cards (default 2 mm: the cut goes down its middle and the artwork runs 1 mm past each
   edge so no white shows), margin, and optional cards across / down / per sheet. The preview shows the cuts in
   red; the cut list gives each one's distance from the sheet edge. Cut marks on the front show them on paper.
3. **Print front, turn the sheet over, print back.** It prints with Epson Matte, High Quality, 720 dpi, colour.
   After the front the page tells you how to turn the paper over (long edge like a page, or short edge) and
   keeps the layout locked so the back matches. Plans are saved: come back tomorrow and the back is still there.
   The back is printed mirrored so every card sits exactly behind its front.
4. **If the back is off.** "Front test" / "Back test" print crosses on every card corner on plain paper. Turn
   the sheet over as for a real run, hold it to the light, and enter how far apart the crosses are under
   "Back alignment" (mm, + is right / down).

### Freeform tab (artwork anywhere on A4)
For sheets that aren't a grid: stickers, inserts, thank-you notes, one-off designs. You place each piece of
artwork where you like, front and back, and it prints on A4 with Epson Matte. It has its own plans, separate from
Labels and Cards (*New plan*, *Put away*, *Other plans*), and saves as you edit.

1. **Add artwork.** Drop or paste PDFs and pictures anywhere on the page, or use *Add artwork*. Every page is its own
   piece of artwork (up to 40 per plan). Tap one in the list to put it on the side you're editing: it goes in at its
   natural size, shrunk only if it won't fit inside the margins, in the first free spot from the top-left (beside
   what is already there, not on top of it; only a full side stacks it in the middle). With an item selected, tapping artwork fills or
   swaps that box instead. The box takes the artwork's shape so all of it shows: bigger artwork is shrunk to fit,
   smaller stays its size unless *Enlarge smaller artwork to fill the box* is on. Removing artwork leaves its boxes
   on the sheet as empty boxes.
2. **Move and shape it.** Drag to move: it snaps to the sheet's edges and centre, the margins, other items and the
   grid (hold Option/Alt to move freely). Drag a corner to resize (Shift, or *Keep its shape when resizing*, keeps
   the proportions). Drag the round handle to turn it: it clicks to every 15° (hold Shift for free turning). On a
   touch screen, pinch to resize and twist to turn. The side panel has exact values: x, y, width, height, turn
   (with 90° buttons), crop left / right / top / bottom in %, outline width and colour, *Send back*, *Bring
   forward*, *Duplicate* and *Remove* (two taps). Arrow keys nudge 0.1 mm (Shift: 1 mm), ⌘D duplicates, Delete
   removes, Esc deselects (these keys act only while the editor has the focus, never while typing in a field),
   ⌘Z / ⇧⌘Z undo and redo (also *Undo* and *Redo*). *−*, *Fit* and *+* zoom the editor.
3. **Margins, snapping and cut marks.** Under *Sheet*: four margins (3–50 mm, blue on the editor), a grid to snap to
   (off, 0.5, 1, 5 or 10 mm) and *Cut marks on the front*, which put small ticks at the corners of every item, ready
   for a guillotine. The red line is 3 mm in from the paper's edge: the printer can't print outside it, so
   anything crossing it will be cut off, and anything crossing the margins is flagged. These are warnings under the
   sheet; they don't stop a print. Cut marks are left off wherever they'd fall inside that 3 mm. *Check print
   preview* shows the real result with the margin lines and empty boxes drawn on (those never print).
4. **Front, turn over, back.** The *Front* and *Back* tabs edit each side. The back tab shows the front faintly,
   flipped the way it will show through the paper, so you can line things up behind it. Choose how you'll turn the
   paper under *Turn the paper over the* (long edge like a page, or short edge like a calendar). The back
   is printed as drawn, with no mirroring to work out. *Print front* then *Print back* are two taps each; after the
   front, the page tells you how to turn the sheet over. The back won't print until the front has been. *Front PDF*
   and *Back PDF* open either side without printing.
5. **If the back is off.** Freeform has no alignment tests of its own: it uses the Cards tab's *Back alignment*
   (the offsets are shared). Open any Cards plan, print its *Front test* and *Back test* on plain paper, and enter
   the offset under *Back alignment* there; it then applies to Freeform backs too.
6. **Two tabs or devices.** The layout saves as you edit. If it was changed somewhere else since this page loaded
   (your phone, another tab), this page stops saving and says so, with *Reload* to see the newer layout: it never
   overwrites the other one's work. Coming back to a page with nothing unsaved reloads it by itself if the plan
   changed meanwhile.
7. **Templates.** Under *Templates*, *Save* the layout as *With artwork* or *Empty boxes only* (the positions,
   sizes, turns and outlines, ready to fill with new artwork). *Use* starts a new plan from it and leaves the
   current one alone. If a saved piece of artwork's file has gone, its box comes back empty and the page says so.

Each print saves `rm-free-<plan>-<front|back>-<date>-<time>.pdf` in the output folder (`out_dir` in the config,
`~/Downloads` by default), at Epson Matte, High Quality, 720 dpi, colour. Freeform and Cards prints don't change which labels on
the label sheet are used.

### iPhone share-sheet Shortcut

1. Create a new Shortcut. In its details, turn on *Show in Share Sheet* and set it to accept
   **PDFs** and **Images**.
2. Add *Get Contents of URL* with:
   - URL: `https://<your-mac>.<your-tailnet>.ts.net:8765/api/upload`
   - Method: POST
   - Request Body: Form, with a field `file` of type File set to *Shortcut Input*
3. Add *Get Dictionary Value* for `summary` from *Contents of URL*, then *Show Notification*
   with it.

To use it, share a label from Vinted, eBay, Mail or Files and choose the Shortcut. The label
lands in the queue. The Mac has to be awake.

### Email

1. In Proton, make a filter that applies a **Labels** label to label emails from senders such as
   Vinted, eBay and Parcel2Go.
2. In the config, set `[mail] user = "you@proton.me"`. Optionally set `senders`.
3. Store the Bridge password (from the Bridge app, not your Proton password):
   `security add-generic-password -s rmlabels-imap -a you@proton.me -w`
4. Restart the web UI:
   `launchctl kickstart -k gui/$(id -u)/com.finjo.rmlabels-web` (or stop and rerun `rmlabels serve`)

It checks every 5 minutes, and whenever you press *Check now*. PDF and image attachments are
queued, and each email is only looked at once.

## Alignment

If every label comes out slightly off, print `rmlabels --grid --print --mono` on plain paper and
hold it against a label sheet. Then set `nudge_x` and `nudge_y` in the config, in mm: positive
moves right and down.

## Development

```sh
uv run pytest
```

The web UI is htmx 2.0.x, vendored in `rmlabels/web/static/` (htmx 4 renames events and changes
error handling, so it is a separate upgrade). Try changes without touching the live service by
running `RMLABELS_DATA=/tmp/rm RMLABELS_CONFIG=/tmp/rm.toml rmlabels serve --port 8766`, and put a stub
`lp` first on `PATH` so nothing really prints.

The database upgrades itself on start (`MIGRATIONS` in `store.py`) and uses WAL, so there are
`rmlabels.db-wal` and `-shm` files next to it: use `sqlite3 rmlabels.db ".backup backup.db"` for a consistent copy, or stop the service and copy all three.

`tests/fixtures/private/` is gitignored and holds real labels, which contain addresses. Tests that
need a fixture that isn't there are skipped. `tests/test_regression.py` checks that the engine
still produces pixel-identical sheets to v1 (`tests/reference/rmlabels_v1.py`).
