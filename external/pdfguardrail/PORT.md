# pdfguardrail in PeerCheck

pdfguardrail detects hidden text and prompt injections in scientific PDFs. The copy in `pdfguard/` is the unchanged
package of release 0.3.0 on PyPI by Sugan Kanagasenthinathan, Prakul Pandit, and Fawad Ahmed Baig
(`github.com/sugannathan/PDFs-Guardrail`), under the MIT license in `LICENSE`. PeerCheck installs the same release
with pip, since `pyproject.toml` pins `pdfguardrail==0.3.0`.

## Use

The hidden-text check in `src/papers/hidden_text.py` imports the checks, the classifier, the ink measures, and the PDF
splitter of pdfguardrail. It then runs the steps of `pdfguard/report.py` in its own function `_scan`, with three
changes.

- `_Renderer` takes the place of `PageRenderer` of `pdfguard/ink.py`. It gives the same results with less work for
  each text span, since it compares the two renders of a page once and measures a span without PyMuPDF rectangles.
- Every call of `classify` sets `use_llm=False`. As a result, pdfguardrail calls no local model and no web service.
- Rules of PeerCheck follow the scan, such as tiny text, text that only sets a clipping path, replacement text, and
  instructions to a human reviewer.
