# Vendored fonts

`DejaVuSans.ttf` and `DejaVuSans-Bold.ttf`, from the official
[dejavu-fonts 2.37 release](https://github.com/dejavu-fonts/dejavu-fonts/releases/tag/version_2_37),
unmodified. `LICENSE` is that release's licence file, included verbatim as it requires.

## Why these are here

The PDF renderer needs a font with the glyphs the reports actually contain. reportlab's built-in
Type1 fonts cover Latin-1 only, and the bundled Vera faces were checked — **none of them has
`₹` (U+20B9)**, which appears throughout reports on Indian companies. Without a Unicode face the
rupee sign renders as a black box.

Vendoring rather than installing from the system keeps the host and the container identical:
`python:3.14-slim` ships no fonts at all, and `COPY . .` in the Dockerfile carries these in with no
Dockerfile change.

## Licence summary

Bitstream Vera licence: redistribution is permitted, including as part of a larger software
package, provided the copyright and permission notice travels with it. The fonts here are
unmodified and are not sold separately. See `LICENSE` for the full text.
