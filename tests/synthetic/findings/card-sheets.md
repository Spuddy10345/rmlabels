# Pre-arranged card sheets (rmlabels/sheets.py), December 2026

What prompted it: a 2-page PDF made in LibreOffice Draw. Page 1 is one picture (480 × 396 px, its dashed cut
border inside it) placed 12 times on a 3 × 4 grid at 193.7 × 205.4 pt. The placements overlap their neighbours
and spill off the page, and there is an invisible OCR text layer. Page 2 is a QR picture placed 12 times on the
same pitch. All 12 sit about 7 × 8 mm up and left of the card centres; three are off further (the top-right one
2.3 mm low, the middle of row 3 4.2 mm right, the whole bottom row 12 mm low). Cards treated the file as one
design and shrank the whole sheet into every card.

## Results

- The real file: found from cut lines (3 × 4, 68.4 × 72.4 mm, edges within 0.4 mm of the drawn lines) in about
  40 ms. Split into **one** design × 12. Every printed back sits within 0.11 mm (one analysis pixel) of its
  card's centre.
- Sweep of every fixture page (`tests/fixtures/private` and the 157 regenerated synthetic labels and documents,
  193 pages). Only true multi-up sheets are flagged: the user's file, `03-multiup/a4-4up-same-label-x4.pdf`
  (4 identical labels) and `03-multiup/a4-8up-4rows.pdf` (8 labels in a clean grid). None took over a second.
  Before the guards below, 9 were flagged, including a Royal Mail label screenshot (its divider lines read as
  1 × 4), a Parcel2Go page, an Evri label and a landscape 2-up A5 page cut through the middle of each label.

## What decided the design

- **Comparing cells by pixels can't tell "same card" from "different card".** Placing the same QR picture
  again at a different sub-pixel phase changes up to 10% of its pixels by more than 48 grey levels. Changing
  one digit on a card with a coloured background changes 0.01%. So `same_card` compares what is *drawn* in
  each cell: visible text (from the text trace, so invisible OCR text is ignored), which picture xref at what
  relative position, and the shapes that lie wholly inside the cell. Pure scans fall back to a strict pixel
  test, lined up first. A wrong merge loses a design, while a missed one only adds a line to the list, so
  merging happens only when sure.
- **A cut line must be lighter on both sides.** Otherwise the edge of a full-bleed block reads as a line.
  Breaks of up to 10 mm are allowed, because the next picture's white margin covers part of each dashed line
  on the user's sheet.
- **Gap-only sheets are ambiguous.** A white band also opens up inside a card (between a name and a logo),
  and those bands line up too. Gap grids must hold all the artwork, cut through no ink (under 0.5% of the
  cut's length), and split the artwork into alike halves when there is a single cut. Of the grids that pass,
  the one nearest a usual card size wins (85 × 55, 3.5 × 2 in, 91 × 55, ID-1, 63 × 88, 90 × 50/55).
- **Grids whose cells don't repeat need more evidence.** At least 2 × 2 with 4 cells of artwork. Every inner
  cut must be drawn across at least 80% of the block, or ticked at both ends. A gap grid needs at least 3
  cells along one axis. This is what keeps labels with divider lines whole.
- **Scans are straightened** by finding the angle (±2°, 0.1° steps) at which the ink's row and column
  projections are sharpest. The page is analysed straightened, and cards are cut from a straightened copy at
  the scan's own resolution. Pictures become pages at an assumed 300 dpi, so analysis scales to about 1400 px
  on the long side whatever the page size: a 150 dpi scan of A4 arrives as an A6 page.
- **The split file is a normal stored upload.** It has one page per distinct card plus its back, written
  byte-for-byte the same each time (`no_new_id`, fixed metadata). Designs, thumbnails, printing, History and
  Freeform needed no changes, and splitting the same sheet twice is caught by the usual "already added" check.

## Known limits

- With a gap-only sheet the card edges are a guess (half the gap past the artwork); the review shows them and
  they can be typed.
- A page laid out as alternating front/back pages beyond 2 pages is split page by page, fronts only. Add the
  backs with *Add back* (a sheet of backs there is split with the fronts).
- Tilt beyond 2° isn't straightened; split such a scan by hand after straightening it.
