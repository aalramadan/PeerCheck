# External tools and data

Each folder of `external/` holds a copy of a tool or a data set of other authors that PeerCheck reads, ports, or
follows. The table gives the origin, the version, and the license of each copy and what PeerCheck takes from the
copy. PeerCheck reads five of these files at run time, namely `census-surnames/census_surnames.txt`,
`dblp/common-institution-words.txt`, `hotcrp/affiliationmatchers.json`, `publicsuffix/public_suffix_list.dat`, and
`snowball/stop.txt`. Pip installs them with PeerCheck, together with the license files of `hotcrp/`, `publicsuffix/`,
and `snowball/`. The other copies stay for reference, since `src/` ports them, follows their rules, or imports the
same release from pip, as for pdfguardrail. A `PORT.md` beside the copies in `coconuts/`, `editlens/`, `hotcrp/`,
`pdfguardrail/`, and `submission-checker/` states what PeerCheck takes and changes. `NOTICE.md` at the root of the
repository gives every license.

| Folder | Origin | Version | License | What PeerCheck takes |
|---|---|---|---|---|
| `aclpubcheck/` | github.com/acl-org/aclpubcheck, the format checker of the Association for Computational Linguistics (ACL) | `fb584f3` | MIT | the names of the Times fonts, copied into `src/papers/fonts.py`, the margin scan, which `src/papers/margins.py` follows, and the title comparison, which `src/papers/title_match.py` follows |
| `census-surnames/` | U.S. Census Bureau, Frequently Occurring Surnames from the 2010 Census | 2010 census | public domain | the 9,999 most common surnames, for the made-up citations of the planted citation check |
| `coconuts/` | github.com/icip-cas/CoCoNUTS, the code of the CoCoDet detector | `25df608` | MIT, per the CoCoDet model card | `infer.py`, which `src/reviews/cocodet.py` ports |
| `dblp/` | a word list that PeerCheck counted in the DBLP dump of dblp.org/xml | dump of 2026-12-05 | CC0 1.0 | `common-institution-words.txt`, the 358 words that at least 6 of the 7,394 institution names in DBLP hold, such as `nanjing`. Such a word joins two affiliations only where the two name the same institution. |
| `ec-closet-support/` | github.com/pchrszon/ec-closet-support, scripts for the conflict detection of CLOSET | `1d4fa7b` | MIT | the year arithmetic of the co-authorship window in `feedback.py` |
| `editlens/` | github.com/pangramlabs/EditLens, the code of EditLens, which Pangram Labs released as Open Pangram | `05a588f` | CC BY-NC-SA 4.0, per its README | the inference steps of `scripts/inference.py` and the thresholds that `data/val.csv` gives, which `src/reviews/editlens.py` implements with code of its own |
| `hotcrp/` | github.com/kohler/hotcrp, a submission and review system | `4c1ef77` | GPL-2.0-or-later for `banal`, the BSD-style Click license of `LICENSE` for the rest | `banal`, the format analyzer that `src/papers/page_measures.py` ports, the affiliation word lists of `affiliationmatchers.json`, and the affiliation match of `authormatcher.php`, which `src/conflicts.py` follows |
| `isca-2021-script/` | github.com/hibagus/ISCA-2021-Script, the scripts that helped organize ISCA 2021, the International Symposium on Computer Architecture | `9d7b70b` | GPL-2.0 | the year threshold of the co-authorship window in `s02_pccoauthors_dblp_crawler.py`, the cutoff of 90 of the fuzzy name matches in `s03_pcconflict_crosscheck.py`, which `affiliation_min` reuses for affiliation words, and `filter_affiliation` of `s00_function.py`, which `src/dblp.py` follows to choose among DBLP people of one name |
| `mubanal/` | github.com/kohler/mubanal, the PDF analyzer that HotCRP uses | `f185559` | AGPL-3.0 | the nine categories of active content of `extract.cc` and `mubanal.hh`, which `src/papers/active_content.py` checks with a scan of its own in pikepdf |
| `openreview-py/` | github.com/openreview/openreview-py, the Python client of OpenReview | `9e8ba8e` | MIT | the webmail domains of `openreview/tools.py`, copied into `src/conflicts.py` |
| `pdfbox/` | github.com/apache/pdfbox, the PDF library of the Apache Software Foundation | release 2.0.37 | Apache-2.0 | the text extraction of `PDFTextStripper.java` and `TextPosition.java`, which `src/papers/anonymity.py` follows with code of its own |
| `pdfguardrail/` | github.com/sugannathan/PDFs-Guardrail, a scanner for hidden prompts in PDFs | release 0.3.0 on PyPI | MIT | the package that pip installs as a dependency, whose scan `src/papers/hidden_text.py` runs with a renderer of its own |
| `phantomlint/` | github.com/tobycmurray/phantom-lint, a detector of hidden prompts | `7f62001` | BSD-3-Clause | the warning phrases, copied into `src/papers/hidden_text.py` |
| `publicsuffix/` | publicsuffix.org, the Public Suffix List | version `2026-11-06_09-01-47_UTC`, commit `94ec5df` | MPL-2.0 | the public suffixes, such as `ac.uk`, that give the organization of each email address in the conflict check |
| `snowball/` | github.com/snowballstem/snowball-website, the English stop words of Snowball | `dc14fb4` | BSD-3-Clause | the 174 stop words of `stop.txt`, the common words of the text check in `src/papers/unreadable_text.py` |
| `submission-checker/` | github.com/acmsigsoft/submission-checker, the submission checker of ACM SIGSOFT, the Special Interest Group on Software Engineering | release v0.4.3, commit `3ffa1eb` | Apache-2.0 | the source of the checker, revised as its `PORT.md` states, which `src/papers/anonymity.py` ports, and the line count of `PdfChecker.java`, which `src/papers/line_numbers.py` follows |
| `verapdf/` | github.com/veraPDF/veraPDF-validation-profiles | `fc5a92f` | CC BY 4.0 | rules 6.2-1, 7.1-9, 7.1-11, 7.2-29, and 7.3-1 of `PDFUA-1.xml`, the PDF/UA-1 profile of veraPDF, which `src/papers/accessibility.py` checks |

## Checks

A number in brackets refers to References.

| Command | Check (template key) | Finds | Built on |
|---|---|---|---|
| `--papers` | Format (`layout`) | page size, columns, margins, font size, line spacing, page limits without exempt sections such as Data Availability, page numbers, the fonts and the title size of the IEEE or ACM style, fonts that are not embedded, sections that are missing, content in the margins, and papers far denser than the rest of the batch | the port of banal of HotCRP, the Times fonts and the margin scan of aclpubcheck, and checks of PeerCheck with PyMuPDF |
| `--papers` | File and text (`layout`) | locked, damaged, or unreadable files, garbled or scanned text, broken cross-references such as Section ?? or the error text of Word, a title that differs from the submissions file, no line numbers where the template asks for them, images too large or too coarse, and files above the size limit | checks of PeerCheck with PyMuPDF and pikepdf, the title comparison of aclpubcheck, the line count of the SIGSOFT checker, the stop words of Snowball, and the image size limit of arXiv |
| `--papers` | Accessibility (`accessibility`, off by default) | missing tags, language, title, and figure descriptions | five rules of the PDF/UA-1 profile of veraPDF |
| `--papers` | Anonymity and style (`anonymity`) | author names, email addresses, affiliations, links that reveal the authors, an ORCID iD or a funding statement on the first page, author names and home folders in the metadata, images, attachments, comments, and earlier saved versions of the PDF, and an IEEE or ACM style other than that of the venue | the port of the SIGSOFT submission checker, with the text extraction of PDFBox, and a scan of the PDF objects by PeerCheck |
| `--papers` | Hidden text (`hidden_text`) | white, invisible, or tiny text, replacement text that differs from the visible text, text that only sets a clipping path, invisible Unicode characters, prompts hidden for AI tools, and scripts and other active content | pdfguardrail with PyMuPDF, the phrases of PhantomLint [1], and the nine categories of active content of mubanal |
| `--papers` | References (`references`) | references that no bibliographic database holds, references whose database record names other authors or whose DOI or arXiv ID belongs to another work, and retracted references | code of PeerCheck that looks up DBLP first, as Hallucinator does, then Crossref, DataCite, doi.org, OpenAlex, and OpenReview, with the Retraction Watch data |
| `--reviews` | AI detection (`cocodet`, `editlens`) | potentially AI-generated reviews, with the label of each detector | CoCoDet [2], trained on peer reviews, and EditLens [3], trained on AI-edited text |
| `--reviews` | Planted citation (`canary`) | reviews that cite the made-up work that `--canary` hides in the PDF of their paper, with a chance of a wrong hit among all reviews of 0.1% or less at the default family-wise error rate (`fwer`) | the method of Rao et al. [4] that ICML 2026 used [5] |
| `--reviews` | Copied text (`duplicates`) | paragraphs that reviews share, with at least half of their short character sequences alike | MinHash, a fast search for similar text, in code of PeerCheck with NumPy, after the study of Day [6] |
| `--reviews` | Citation requests (`citations`) | works that reviewers ask the authors to cite, their own included, and requests for more works than the main pages that the template allows, ten without a page limit | the works of the reviewers in DBLP, Wren et al. [7], and Barnett [8] |
| `--reviews` | Short reviews (`short_reviews`) | reviews of one or two sentences and reviews without text for the authors | the reviewer rules of EMNLP 2025 [9] |
| `--conflicts` | Conflicts of interest (`conflicts`) | co-authorship within three years, a possible co-author under a name that several DBLP people bear, shared email domains other than webmail, affiliations that match, while two universities of one city, such as Nanjing University and Nanjing Medical University, stay apart, and, once the template sets `advisor_papers`, a likely advisor | DBLP, the affiliation word lists and the affiliation match of HotCRP, the webmail domains of OpenReview, the Public Suffix List, the window of the ACM SIGSOFT Policy on Program Committees [10], the CLOSET scripts, the PC Chair Kit of ISCA 2018, the ISCA 2021 scripts, and the advisor rule of the reviewer assignment of AAAI 2021 [11] |

## Not in this folder

- Model weights and databases. The first run of the reference check downloads DBLP and the Retraction Watch data, as
  `peercheck --setup` does ahead of that run. The first runs of `--conflicts` and of `--reviews` with named reviewers
  download DBLP. The first review run downloads CoCoDet with ModernBERT-base and the EditLens weights, which require
  a Hugging Face token. `NOTICE.md` gives the license of each download.
- Python dependencies, such as PyMuPDF and pikepdf, which pip installs.
- Hallucinator (github.com/gianlucasb/hallucinator, AGPL-3.0-or-later), the reference checker whose approach the
  reference check follows with code of its own.
- The PC Chair Kit of ISCA 2018 (github.com/mdrumond/pc-chair-kit), whose co-authorship window the conflict check
  follows. Its repository states no license.
- Code of the planted citation method, since Rao et al. [4] published none.

## References

The papers and policies that the checks of PeerCheck build on.

1. Hidden-text phrases: Murray. 2025. *PhantomLint: Principled Detection of Hidden LLM Prompts in Structured
   Documents.* arXiv preprint. [arxiv.org/abs/2508.17884](https://arxiv.org/abs/2508.17884)
2. CoCoDet: Chen et al. 2026. *CoCoNUTS: Concentrating on Content while Neglecting Uninformative Textual Styles
   for AI-Generated Peer Review Detection.* ACL 2026.
   [doi.org/10.18653/v1/2026.acl-long.1240](https://doi.org/10.18653/v1/2026.acl-long.1240)
3. EditLens: Thai et al. 2026. *EditLens: Quantifying the Extent of AI Editing in Text.* ICLR 2026.
   [arxiv.org/abs/2510.03154](https://arxiv.org/abs/2510.03154)
4. Planted citation: Rao et al. 2025. *Detecting LLM-generated peer reviews.* PLOS ONE.
   [doi.org/10.1371/journal.pone.0331871](https://doi.org/10.1371/journal.pone.0331871)
5. Planted citation: ICML. 2026. *On Violations of LLM Review Policies.* ICML Blog.
   [blog.icml.cc](https://blog.icml.cc/2026/03/18/on-violations-of-llm-review-policies/)
6. Copied text: Day. 2022. *Exploratory analysis of text duplication in peer-review reveals peer-review fraud
   and paper mills.* Scientometrics 127(10), 5965–5987.
   [doi.org/10.1007/s11192-022-04504-5](https://doi.org/10.1007/s11192-022-04504-5)
7. Limit on citation requests: Wren et al. 2019. *Reviewer-coerced citation: case report, update on journal policy
   and suggestions for future prevention.* Bioinformatics 35(18), 3217–3218.
   [doi.org/10.1093/bioinformatics/btz071](https://doi.org/10.1093/bioinformatics/btz071)
8. Citations of works of the reviewers: Barnett. 2025. *Are peer reviewers influenced by their work being cited?*
   eLife 14. [doi.org/10.7554/eLife.108748](https://doi.org/10.7554/eLife.108748)
9. Short reviews: EMNLP. 2025. *Criteria for Determining Irresponsible Reviewers.* Reviewer policies.
   [2025.emnlp.org/reviewer-policies](https://2025.emnlp.org/reviewer-policies)
10. Co-authorship window: ACM SIGSOFT. 2026. *ACM SIGSOFT Policy on Program Committees.* Revised April 2026.
    [www2.sigsoft.org/policies/pcpolicy](https://www2.sigsoft.org/policies/pcpolicy)
11. Advisor rule: Leyton-Brown et al. 2024. *Matching papers and reviewers at large conferences.* Artificial
    Intelligence 331, 104119. [doi.org/10.1016/j.artint.2024.104119](https://doi.org/10.1016/j.artint.2024.104119)
