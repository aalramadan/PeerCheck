# 🔎 PeerCheck

[![Tests](https://github.com/aalramadan/PeerCheck/actions/workflows/tests.yml/badge.svg)](https://github.com/aalramadan/PeerCheck/actions/workflows/tests.yml) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white) [![Release](https://img.shields.io/github/v/release/aalramadan/PeerCheck)](https://github.com/aalramadan/PeerCheck/releases/latest) [![License](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)

**PeerCheck** checks the **submissions**, the **reviews**, and the **conflicts of interest** of IEEE and ACM venues.

- 📄 For **papers**, it checks the format and page limits, anonymity leaks, hidden text and prompts, and references
  that no bibliographic database confirms.
- 📝 For **reviews**, it runs two AI detectors, CoCoDet and EditLens, and finds text copied between reviews, excessive
  citation requests, very short reviews, and planted citations.
- 🤝 For **conflicts of interest**, it compares the co-authorship, the email domains, and the affiliations of the
  authors and the committee members.

> [!IMPORTANT]
> PeerCheck assists program chairs. A human should verify every flagged paper or review.

> [!TIP]
> The [live demo](https://aalramadan.github.io/PeerCheck/) shows the reports of PeerCheck on the files of
> [`examples/`](examples/). [`external/README.md`](external/README.md) names every check with the tools and the papers
> it builds on.

## 📦 Requirements

- **Python 3.10** or newer with venv (`python3-venv`)
- Approximately **7 GB** of disk space for the open bibliographic database DBLP and the two AI detectors

## 🔧 Installation

```bash
python3 -m venv peercheck-env                                 # create a virtual environment
source peercheck-env/bin/activate                             # activate the virtual environment
pip install git+https://github.com/aalramadan/PeerCheck.git   # install PeerCheck and its two AI detectors
```

PeerCheck requires no other program. Each check downloads its data at its first run. The paper checks and the
conflict check download DBLP. For retracted works, the paper checks also download the Retraction Watch data. The
review checks download the models of the two AI detectors.

> [!NOTE]
> EditLens requires a free [Hugging Face token](https://huggingface.co/settings/tokens) in the environment variable
> `HF_TOKEN` for the download of its model. Without a token, PeerCheck skips EditLens.

> [!TIP]
> With an email address in `CROSSREF_MAILTO`, the reference check queries CrossRef three times per second in place
> of once. A free [OpenAlex key](https://openalex.org/rest-api) in `OPENALEX_KEY` raises the daily OpenAlex searches
> from 100 to 1,000. References beyond the daily limit receive their verdict in a run on a later day.

## 🐳 Docker

The image `ghcr.io/aalramadan/peercheck` contains PeerCheck and its requirements.

```bash
docker pull ghcr.io/aalramadan/peercheck   # pull or update the image
alias peercheck='docker run --rm -v "$PWD:/data" -v peercheck-cache:/cache -e HF_TOKEN -e CROSSREF_MAILTO -e OPENALEX_KEY -e PEERCHECK_OFFLINE ghcr.io/aalramadan/peercheck'  # run PeerCheck inside the container
```

## 🚀 Usage

```bash
cd my-venue   # enter the folder with the PDFs and the CSV files of the venue
peercheck     # check everything that the folder contains
```

Without a command such as `--papers`, PeerCheck checks each input that the folder contains under its usual name.
Each kind of input yields an HTML report and a CSV file with one row per paper, review, or conflict. Each finding
in a report is an error (a broken rule of the venue), a warning (a likely problem), or an info note.

| Input | Usual name | Reports |
|---|---|---|
| Submission PDFs | The venue folder or a subfolder, such as `submissions/`, with the optional `authors.csv` and `submissions.csv` | `papers-report.html` and `papers-report.csv` |
| Reviews file | `reviews.csv` | `reviews-report.html` and `reviews-report.csv` |
| Authors file with the committee file | `authors.csv` with `pc.csv` or `committee.csv` | `conflicts-report.html` and `conflicts-report.csv` |

During the run, PeerCheck saves the result of each paper and of each review in a file next to the report.
Therefore, a stopped run continues where it stopped once the command runs again. A later run checks only the PDFs
and the reviews that are new or changed.

### Templates

A template is a YAML file with the rules of a venue and the settings of every check. Without a template, PeerCheck
derives the format from the PDFs, namely IEEE or ACM, the paper size, and the number of columns. A paper that
departs from the format that at least two thirds of the papers share receives a warning. To state the rules of a
venue, save a copy of [`templates/default.yaml`](templates/default.yaml) as `template.yaml` in the folder of the
venue and set each value according to the call for papers. A paper that breaks a rule of the template receives an
error.

Two templates of real venues serve as examples. Each holds the address of its call for papers and is passed by its
name, such as `--template icse-2027`.

| Template | Venue | Format | Pages |
|---|---|---|---|
| `icse-2027` | ICSE 2027 Research Track | IEEE, two columns, US Letter | 10 plus 2 for references |
| `fse-2027` | FSE 2027 Research Track | ACM acmsmall, one column | 18 plus 4 for references |

Each check has a key in the template and runs while the key is present. Commenting out the key and its settings turns
the check off.

#### Papers (`--papers`)

| Check | Template key | Detects |
|---|---|---|
| Format | `layout` | Page size, columns, margins, fonts, page limits, unusual density, damaged files, unresolved cross-references, title mismatches, and oversized images |
| Anonymity and template | `anonymity` | Author names, email addresses, affiliations, ORCID iDs, funding statements, and identifying links in the text and the metadata, and a wrong IEEE or ACM template |
| Hidden text | `hidden_text` | White, invisible, or tiny text, replacement text that differs from the visible text, hidden prompts, and embedded scripts |
| References | `references` | Unconfirmed and retracted references |

Where at least two thirds of 20 or more papers show author names, PeerCheck assumes a venue without anonymous
review and reports one info note per paper in place of the findings of the anonymity check. The line
`required: true` under `anonymity` keeps these findings as errors and warnings.

#### Reviews (`--reviews`)

| Check | Template key | Detects |
|---|---|---|
| AI detection | `cocodet`, `editlens` | Reviews likely written or edited by a language model |
| Copied text | `duplicates` | Paragraphs shared between reviews |
| Citation requests | `citations` | Requests to cite works, including works of the reviewer |
| Short reviews | `short_reviews` | Reviews of one or two sentences |
| Planted citation | `canary` | Reviews that cite the planted work |

#### Conflicts of interest (`--conflicts`)

| Check | Template key | Detects |
|---|---|---|
| Conflicts of interest | `conflicts` | Co-authorship, shared email domains, matching affiliations, and, once the template sets `advisor_papers`, likely advisors |

A name that several DBLP authors bear yields only a possible co-authorship, the weakest kind of conflict. A DBLP
person ID in the `dblp` column of the authors file or the committee file identifies such a person.

### Input format

PDFs may have any names. A number in the name, such as 12 in `CONF_2027_paper_12.pdf`, becomes the paper number.
The other inputs are CSV files with a header and one row per entry. PeerCheck also accepts the column names of the
exports of submission systems, such as `Submission #` and `First Name`. The files of the same names in
[`examples/`](examples/) serve as starting points. These samples show the columns of each file.

```bash
# authors.csv, the authors of each paper for the anonymity check and the conflict check, as examples/authors.csv
paper,first,last,email,affiliation
1,Maria,Okafor,maria.okafor@lakeside.example,Lakeside Institute of Technology

# pc.csv or committee.csv, the committee members for the conflict check, as examples/committee.csv, with an optional dblp person ID
first,last,email,affiliation,dblp
Paul,Meier,paul.meier@uni-nowhere.edu,University of Nowhere,

# submissions.csv, the title of each paper, which the format check compares with the title in the PDF
paper,title
1,A Study of Flaky Tests

# reviews.csv, the reviews for the review checks, as examples/reviews.csv, with one column per field of the review form and an optional reviewer column
paper,review,Overall evaluation,Comments for authors
1,A,2,"The paper proposes ..."
```

### Examples

These commands check a venue whose PDFs and CSV files are stored in the folder `my-venue`. `peercheck --help`
describes every option.

```bash
cd my-venue
peercheck                          # check the papers, the reviews, and the conflicts of interest
peercheck --papers submissions/    # check only the PDFs, with --template, --authors, --submissions, and --out
peercheck --reviews reviews.csv    # check only the reviews, with --template, --canaries, and --out
peercheck --conflicts              # find only the conflicts of interest, with --template, --authors, --pc, and --out
peercheck --canary submissions/    # plant a fictitious citation in a copy of each PDF
peercheck --gui                    # open the browser interface
```

An option such as `--authors people.csv` names a file whose name differs from its usual name. `--canary` writes
the marked copies to `marked/` and the key file `canaries.csv`, which a later review check reads. With Docker, the
browser interface requires a published port, as in `docker run --rm -p 127.0.0.1:8765:8765 -v
peercheck-cache:/cache -e HF_TOKEN ghcr.io/aalramadan/peercheck --gui`.

> [!TIP]
> Check the original PDFs with `--papers` before `--canary`, since the hidden-text check reports the planted
> citation. Then upload the marked copies to the submission system in place of the originals, before the reviewers
> download the papers.

> [!WARNING]
> Keep the key file of `--canary` private, since it reveals the planted citation of each paper.

## 📊 Benchmark

We tested the two AI detectors on 1,409 reviews of ICLR 2017 papers. The human reviews, written in 2016 before AI
writing tools, are the official reviews in [PeerRead](https://github.com/allenai/PeerRead), a public dataset of
peer reviews. The table counts the reviews that each detector labels as AI or AI-Edited.

| Written by | Reviews | CoCoDet (AI) | EditLens (AI-Edited) | EditLens (AI) |
|---|---|---|---|---|
| People | 1,014 | 0 | 51 | 0 |
| People, then polished by a model | 98 | 0 | 89 | 0 |
| DiffusionGemma 26B | 58 | 58 | 58 | 0 |
| Gemma 4 31B | 60 | 60 | 60 | 0 |
| Mistral Large 4 | 60 | 52 | 60 | 0 |
| Nemotron 3 Ultra | 60 | 56 | 60 | 0 |
| Step 5 | 59 | 47 | 58 | 0 |
| **Total** | **1,409** | **273** | **436** | **0** |

- CoCoDet detected 273 of the 297 AI reviews (91.9%) and flagged none of the human or polished reviews.
- EditLens, the second detector, labeled 296 of the 297 AI reviews (99.7%) as AI-Edited. It also detected AI
  polishing in 89 of the 98 polished reviews (90.8%). Of the 1,014 human reviews, it labeled 51 (5.0%) as
  AI-Edited.

## 🧪 Tests

The tests reside in `tests/` and run offline in a clone of the repository. GitHub Actions runs the full suite on
every push. The tests of the review checks require PyTorch, which `pip install` provides.

```bash
pip install -e ".[dev]"   # install PeerCheck in editable mode with pytest and ruff
python -m pytest          # run every test
```

## 🔒 Privacy

- Only the reference check sends data to online databases. Every other check runs locally, including the two AI
  detectors.
- The reference check first looks up each cited work in a local copy of DBLP and of the Retraction Watch data.
- The conflict check uses the same local copy of DBLP and no online database.
- `PEERCHECK_OFFLINE=1` in the environment keeps PeerCheck from every download and every online lookup.
- Without the online lookups, a reference that DBLP does not confirm receives an info note in place of a
  warning.
- Two settings under `references` in the template control the data that the reference check sends. Each is `true`
  by default.

| Setting | Data sent | Destination |
|---|---|---|
| `online: true` and `online_titles: true` | Titles, DOIs, and arXiv IDs of references missing from DBLP | CrossRef, DataCite, doi.org, OpenAlex, and OpenReview |
| `online: true` and `online_titles: false` | DOIs and arXiv IDs of references missing from DBLP | CrossRef, DataCite, and doi.org |
| `online: false` | None | None |

## 📜 License

PeerCheck is free software under the GNU General Public License version 3, as `LICENSE` states. `NOTICE.md` names
the tools and the data of other authors with their licenses. To cite PeerCheck, use *Cite this repository* on
GitHub, which reads `CITATION.cff`.
