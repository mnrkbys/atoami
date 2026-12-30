# Read Text From RDP Cache Sheets With Tesseract

- Status: Proposed
- Date: 2026-12-31
- Scope: new optional capability over RDP bitmap caches

## Context

ADR-0301 keeps RDP cache tiles as sheets and leaves OCR to its own change. Finding a command or an address means reading every sheet.

Measured offline with Tesseract 5.5.0:

- Real sheets (one host, 26 strings read by eye beforehand, exact matches): right to left 23 and left to right 5 with Pillow's Lanczos 2x; left to right added none. Other filters, right to left: bicubic 22, bilinear 20, nearest 18, none 17. One string on 26 from one host does not rank Lanczos over bicubic. Adaptive thresholding lost two and doubled the words below confidence 50. Tesseract took about 30 seconds per order.
- A 2x upscale in pure Python, for 21 sheets: Lanczos 21 seconds, bicubic 16 to 17 (peak 74 MB); both matched 22 right to left. Pillow takes under 1 second.
- With the own bicubic upscale, both orders take about a minute and a half in total (upscale about 33 seconds, Tesseract about 60; one host, one run), and right to left matched 22 of 26.
- Self-drawn screens (English and Japanese, no real Japanese sample): English words of 3 or more letters at confidence 90 or above were correct in 70 of 72; most words below 50 were not on the screen. Whole lines read exactly: 9 of 40 English, 9 of 60 Japanese.

## Decision

- Add `rdp_cache_text`, one row per recognised line, marked as inferred, with confidence, sheet, order, box and engine version. The image stays the evidence.
- The runner builds its own sheets, so it does not depend on another capability having run.
- Read both orders. The one-host measurement shows no gain from left to right, but text painted a little at a time, such as typed input, reads contiguously only in that order; this doubles the time.
- Keep every word and expose confidence as columns; the runner applies no threshold.
- Store the line also without spaces, because Japanese comes out one character per word.
- Scale 2x with a bicubic filter written with the standard library; default thresholding.
- Use English and Japanese data when present.

Open, waiting for the user: how Tesseract and its language data are installed, and whether analysis runs OCR by default.

## Alternatives Considered

- Right to left only: half the time, but typed text would be read in scattered pieces.
- A row per word: a phrase or a Japanese string would not match.
- Dropping low-confidence words: a partial address can be the only trace.
- Adaptive thresholding: better on the self-drawn screens, worse on the real sheets.
- Pillow for scaling: saves about 16 seconds per order, but adds a dependency for one fixed-factor filter.
- Reading the sheets the tiles capability published: an ordering dependency between capabilities.

## Consequences

- Rows are leads, with false strings and misses; absence of a match says nothing.
- Japanese is weak and unverified on a real screen.
- Engine builds differ between installs, so rows record the version.

## Revisit When

- A real Japanese cache, a second host, or a better engine of reasonable size is available.

## References

- `docs/design/10-normalized-schema.md` 10.18, ADR-0301
