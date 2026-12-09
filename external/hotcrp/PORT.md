# banal in PeerCheck

`banal` is the format analyzer of HotCRP by Eddie Kohler, a Perl script that reads the output of `pdftohtml` of
poppler. It reports the paper size, the margins, the columns, the body font size, the line spacing, and a type for
each page. The copy here is the unchanged script of `github.com/kohler/hotcrp` at commit `4c1ef77`, under
GPL-2.0-or-later as its header states. PeerCheck no longer runs the script.

## Port

`src/papers/page_measures.py` computes the same report on PyMuPDF. Therefore, the format check needs neither Perl
nor poppler. The port keeps the units of banal, such as the body size of 10 pt that banal reports as 10.3, since
`src/papers/layout.py` turns the report into true points.

- The port reads each page as runs of text with the font names, the metrics, and the glyph widths that poppler
  gives, and then follows the steps of banal for the margins, the columns, the sizes, and the page types.
- A PDF that MuPDF cannot open, that needs a password, or that holds no pages raises `UnreadablePdf`, where banal
  ended with an error of Perl.
- `tests/test_page_measures.py` compares the port with reports of banal on made-up papers, which
  `tests/fixtures/layout/banal-reports.json` holds.

## Comparison

On 600 public arXiv papers, the format check gives the same findings from the port as from banal on 599 (99.8%).
The one other paper holds a font name with a line break, after which banal stops at page 2 of 15, while the port and
`pdfinfo` count 15 pages. The paper size, the columns, the body font size, and the line spacing agree on all 600
papers, and the margins agree within 1 pt on 595.

`affiliationmatchers.json` and `authormatcher.php` in this folder are unrelated to banal. The conflict check reads
the word lists of `affiliationmatchers.json`. Its affiliation match in `src/conflicts.py` follows
`AuthorMatcher::test_affiliation` of `authormatcher.php` with code of its own.
