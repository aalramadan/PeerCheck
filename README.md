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
- **git**, for the installation from GitHub
- Approximately **6 GB** of disk space for the open bibliographic database DBLP and the two AI detectors

## 🔧 Installation

```bash
python3 -m venv peercheck-env                                        # create a virtual environment
source peercheck-env/bin/activate                                    # activate the virtual environment
pip install torch --index-url https://download.pytorch.org/whl/cpu   # optional, before the next command, a smaller PyTorch without GPU support
pip install git+https://github.com/aalramadan/PeerCheck.git          # install PeerCheck
```

PeerCheck requires no other program. Each check downloads what it needs at its first run and reuses the downloaded files
in later runs.

```bash
~/.cache/peercheck/     # DBLP and Retraction Watch, a database of retracted papers
~/.cache/huggingface/   # two AI detectors
```

Three environment variables, exported before a run, adjust the downloads and the online lookups.

```bash
export HF_TOKEN=<token>          # optional, Hugging Face token
export CROSSREF_MAILTO=<email>   # optional, 3 Crossref queries per second in place of 1
export OPENALEX_KEY=<key>        # optional, 1,000 OpenAlex searches per day in place of 100
```

The [Hugging Face token](https://huggingface.co/settings/tokens) and the [OpenAlex key](https://openalex.org/rest-api) are
free. Hugging Face releases the EditLens model only to accounts that accept its terms on its
[model page](https://huggingface.co/pangram/editlens_roberta-large). Without the token or the accepted terms,
PeerCheck skips EditLens.

## 🐳 Docker

The image `ghcr.io/aalramadan/peercheck` contains PeerCheck and its requirements. It takes the place of the installation
above.

```bash
docker pull ghcr.io/aalramadan/peercheck   # pull or update the image
# run PeerCheck on the current folder and its subfolders only
alias peercheck='docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/data" -v peercheck-cache:/cache -e HF_TOKEN -e CROSSREF_MAILTO -e OPENALEX_KEY ghcr.io/aalramadan/peercheck'
```

## 📂 Input format

The inputs sit in one folder per venue, the venue folder, in this layout. Each file bears the name that the layout
gives, since PeerCheck finds each file by its name.

```bash
my-venue/
├── submissions/       # one PDF per paper
│   ├── paper1.pdf     # paper<N>.pdf, with N from the paper column of the CSV files
│   └── paper2.pdf
├── authors.csv        # authors of each paper
├── committee.csv      # committee members
├── submissions.csv    # title of each paper
└── reviews.csv        # reviews of each paper
```

Each CSV file has a header line and one row per entry, as in these samples and the files of the same names in
[`examples/`](examples/).

```bash
# authors.csv, one row per author and paper
# required paper, first, last; optional email, affiliation, dblp
# dblp, a DBLP person ID such as 12/3456 of https://dblp.org/pid/12/3456.html, or an ORCID iD
paper,first,last,email,affiliation,dblp
1,Maria,Okafor,maria.okafor@lakeside.example,Lakeside Institute of Technology,

# committee.csv, one row per member
# required first, last; optional email, affiliation, dblp
first,last,email,affiliation,dblp
Paul,Meier,paul.meier@uni-nowhere.edu,University of Nowhere,

# submissions.csv, one row per paper
# required paper, title
paper,title
1,A Study of Flaky Tests

# reviews.csv, one row per review
# required paper; optional review (review ID) and reviewer (reviewer name)
# other columns, fields of the review form; fields whose names hold confidential, private, PC, AC, or chair stay unchecked
paper,review,reviewer,Overall evaluation,Comments for authors
1,A,Paul Meier,2,"The paper proposes ..."
```

## 🚀 Usage

```bash
cd my-venue   # enter the venue folder
peercheck     # check every input and write the reports
```

PeerCheck writes one report per kind of input, as an HTML page and a CSV file.

```bash
my-venue/
├── papers-report.html       # one row per paper
├── papers-report.csv
├── reviews-report.html      # one row per review
├── reviews-report.csv
├── conflicts-report.html    # one row per conflict of interest
└── conflicts-report.csv
```

Each finding in the paper and review reports is an error (a broken rule of the venue, to check against the call for
papers), a warning (a likely problem, to confirm in the PDF or the review), or an info note (context that requires no
action). A run of these checks ends with the number of papers or reviews that need review, namely those with at least
one error or warning. The conflict report ranks each conflict by its strongest kind, namely a committee member who is an author of
the paper, a co-author, the same name, an advisor, a shared email domain, a shared affiliation, and a possible
co-author.

### Templates

A template is a YAML file with the rules of a venue and the settings of every check. Without `template.yaml` in the
venue folder, PeerCheck applies the default template [`templates/default.yaml`](templates/default.yaml), which derives
the format from the PDFs, namely IEEE or ACM, the paper size, and the number of columns. A paper that departs from the
format that at least two thirds of the papers share receives a warning. The default template sets no page limit.
Instead, where 20 or more papers are checked, a paper longer than the most common length receives a warning.

To apply the call for papers, save the default template as `template.yaml` in the venue folder. Then set each rule
according to the call, such as the page limit `main_pages`, by removing the `#` before the rule and giving its value. A
paper that breaks a rule of the template receives an error.

```bash
curl -o template.yaml https://raw.githubusercontent.com/aalramadan/PeerCheck/main/templates/default.yaml   # save the default template in the venue folder
```

Two templates of real venues serve as examples. Each comes with PeerCheck, holds the address of its call for papers,
and is passed by its name, such as `--template icse-2027`.

| Template | Venue | Format | Pages |
|---|---|---|---|
| `icse-2027` | ICSE 2027 Research Track | IEEE, two columns, US Letter | 10 plus 2 for references |
| `fse-2027` | FSE 2027 Research Track | ACM acmsmall, one column | 18 plus 4 for references |

The tables of the checks name the key of each check under `checks:` in the template. A `#` before the key and before
each of its settings turns the check off.

```yaml
checks:
  layout:          # on
  # hidden_text:   # off
```

#### Papers (`--papers`)

| Check | Template key | Detects |
|---|---|---|
| Format | `layout` | Page size, columns, margins, fonts, page limits, unusual density, damaged files, unresolved cross-references, title mismatches, and oversized images |
| Anonymity and style | `anonymity` | Author names, email addresses, affiliations, ORCID iDs, funding statements, and identifying links in the text and the metadata, and a wrong IEEE or ACM style |
| Hidden text | `hidden_text` | White, invisible, or tiny text, replacement text that differs from the visible text, hidden prompts, and embedded scripts |
| References | `references` | References that no database finds and retracted works |
| Accessibility | `accessibility` | Missing tags, language, title, and figure descriptions, off by default |

Where at least two thirds of 20 or more papers show author names, PeerCheck assumes a venue without anonymous
review and reports one info note per paper in place of the findings that reveal an author. The line
`required: true` under `anonymity` keeps these findings as errors and warnings.

#### Reviews (`--reviews`)

| Check | Template key | Detects |
|---|---|---|
| AI detection | `cocodet`, `editlens` | Reviews likely written or edited by a language model |
| Copied text | `duplicates` | Paragraphs shared between reviews |
| Citation requests | `citations` | Requests to cite works, including works of the reviewer |
| Short reviews | `short_reviews` | Reviews of one or two sentences |
| Planted citation | `canary` | Reviews that cite the made-up work that `--canary` hides in their paper |

A review that CoCoDet labels as *AI* receives a warning. EditLens, the second detector, estimates how much of a review a
language model wrote or edited. It labels each review as *Human*, *AI-Edited*, or *AI*. An info note reports each label
other than *Human*.

A review that requests more works than the page limit `main_pages` of the template receives a warning. Without a page
limit, the threshold is ten works. A request for works of a reviewer of the same paper, named in the `reviewer` column,
receives a warning where a DOI or a title matches and an info note where only the first author and the year match or where several DBLP
authors bear the name of the reviewer. Every other citation request receives an info note.

#### Conflicts of interest (`--conflicts`)

| Check | Template key | Detects |
|---|---|---|
| Conflicts of interest | `conflicts` | Co-authorship of the last three years, shared email domains and affiliations, and likely advisors |

The advisor rule runs once the template sets `advisor_papers`, the number of a person's first ten DBLP papers that a
senior co-author must have co-written. A name that several DBLP authors bear yields only a possible co-authorship, the
weakest kind of conflict. A DBLP
person ID in the `dblp` column of the authors file or the committee file identifies such a person.

### Examples

These commands check a venue whose PDFs and CSV files are stored in the folder `my-venue`. `peercheck --help`
describes every option.

```bash
cd my-venue
peercheck                          # check every input
peercheck --papers submissions/    # only the PDFs, with --template, --authors, --submissions, and --out
peercheck --reviews reviews.csv    # only the reviews, with --template, --canaries, and --out
peercheck --conflicts              # only the conflicts of interest, with --template, --authors, --pc, and --out
peercheck --setup                  # optional, download DBLP and Retraction Watch before the first run
peercheck --gui                    # browser interface at the printed address
docker run --rm -p 127.0.0.1:8765:8765 --user "$(id -u):$(id -g)" -v "$PWD:/data" -v peercheck-cache:/cache -e HF_TOKEN -e CROSSREF_MAILTO -e OPENALEX_KEY ghcr.io/aalramadan/peercheck --gui   # browser interface with Docker
```

An option such as `--authors people.csv` names a file whose name differs from its usual name. `--submissions`,
`--authors`, `--pc`, and `--canaries` name `submissions.csv`, `authors.csv`, `committee.csv`, and `canaries.csv`,
while `--out` names the report, or the folder of the marked copies of `--canary`.

The planted citation detects reviews that a language model wrote from the PDF of the paper. `--canary` writes a copy of
each PDF with a hidden instruction for a language model to open its review with a fictitious citation, such as
"Following Miller et al. (2018), this paper ...". A review that contains the planted citation of its paper receives a
warning. The check takes four steps.

```bash
peercheck --papers submissions/   # 1. check the original PDFs first
peercheck --canary submissions/   # 2. write the marked copies to marked/ and the key to canaries.csv
                                  # 3. upload the marked copies in place of the originals, before the reviews start
peercheck --reviews reviews.csv   # 4. check the reviews against canaries.csv
```

> [!WARNING]
> Keep the key file of `--canary` private, since it reveals the planted citation of each paper.

## 📊 Benchmark

We tested the two AI detectors on 1,409 reviews of ICLR 2017 papers. The human reviews, written in 2016 before AI
writing tools, are the official reviews in [PeerRead](https://github.com/allenai/PeerRead), a public dataset of
peer reviews. Each of the five models in the table also polished the English of 19 or 20 human reviews, 98 in total, with the instruction to keep their content, structure, and opinions. The table counts the reviews that each detector labels as AI or AI-Edited.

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
- EditLens labeled 296 of the 297 AI reviews (99.7%) as AI-Edited. It also detected AI
  polishing in 89 of the 98 polished reviews (90.8%). Of the 1,014 human reviews, it labeled 51 (5.0%) as
  AI-Edited.

## 🧪 Tests

The tests reside in `tests/` and run offline in a clone of the repository. GitHub Actions runs the full suite on each
push to `main` and on each pull request.

```bash
git clone https://github.com/aalramadan/PeerCheck.git
cd PeerCheck
pip install -e ".[dev]"   # install PeerCheck in editable mode with pytest and ruff
python -m pytest          # run every test
```

## 🔒 Privacy

- Only the reference check sends data to online databases. Every other check runs locally, including the two AI
  detectors.
- The reference check first looks up each cited work in a local copy of DBLP and of the Retraction Watch data.
- The conflict check uses the same local copy of DBLP and no online database.
- Without the online lookups, a reference that DBLP does not confirm receives an info note in place of a
  warning.
- `CROSSREF_MAILTO` and `OPENALEX_KEY`, once exported, go with each request to Crossref and OpenAlex.
- Two settings under `references` in the template control the data that the reference check sends. Each is `true`
  by default.

| Setting | Data sent | Destination |
|---|---|---|
| `online: true` and `online_titles: true` | Titles, first authors, years, DOIs, and arXiv IDs of references missing from DBLP | Crossref, DataCite, doi.org, OpenAlex, and OpenReview |
| `online: true` and `online_titles: false` | DOIs and arXiv IDs of references missing from DBLP | Crossref, DataCite, and doi.org |
| `online: false` | None | None |

## 📜 License

PeerCheck is free software under the GNU General Public License version 3, as `LICENSE` states. `NOTICE.md` names
the tools and the data of other authors with their licenses. To cite PeerCheck, use *Cite this repository* on
GitHub, which reads `CITATION.cff`.
