"""Conflicts of interest between the authors of each paper and the program committee.

The check reuses the methods of the conflict tools of large venues, applied to plain lists of the authors
and of the committee.

- HotCRP (github.com/kohler/hotcrp, Click license), the system of the ICSE 2027 research track, lists
  potential missing conflicts on its page src/pages/p_conflictassign.php by fuzzy matching of
  authors against the names and affiliations of PC members. This module does the same. Two affiliations match the
  way HotCRP's AuthorMatcher matches them: one affiliation shares a strong word with the other, or,
  when it has only weak words, all its words appear in the other. A word also appears through one
  of its alternates, such as carnegie mellon for cmu, and counts only where the two affiliations
  agree on its sync words, such as state for arizona, which keeps Arizona State University apart
  from the University of Arizona. The stop words, weak words, alternates, and sync words come from
  HotCRP's etc/affiliationmatchers.json, which the check reads from external/hotcrp/. PeerCheck adds
  placeholders such as N/A to the stop words, and country names, generic words of other languages
  and of fields, such as politecnica and data, and words of at most two letters to the weak words.
  Strong words of five letters or more, without digits, also match a strong word with a rapidfuzz
  ratio of at least affiliation_min, which absorbs typing errors such as Stutgart. A strong word that
  many institutions share, such as normal or key, joins no two institutions that each hold a name the
  other affiliation lacks. A country, a generic word, a kind of unit, and a legal form, such as
  laboratory or corporation, are no names. The parts after the institution that state no kind of
  institution, such as Menlo Park, USA, are an address and join nothing, while a university named
  by weak words keeps its next part, such as Berkeley. Where only weak words remain, a part that
  states the institution, such as Stanford University beside a department, may match alone. A word that at least
  six names of universities, institutes, colleges, and academies in dblp hold, such as nanjing or medical, listed in
  external/dblp/common-institution-words.txt, joins two affiliations only where both name the same institution with no
  further name word, as Nanjing University does and Nanjing Medical University does not. A near spelling or an
  alternate joins them only where the rest of the name agrees.
- The CLOSET scripts (github.com/pchrszon/ec-closet-support, MIT) and the scripts of
  ISCA 2018 and ISCA 2021 (github.com/mdrumond/pc-chair-kit, github.com/hibagus/ISCA-2021-Script)
  flag co-authorship in dblp within a number of years. ec-closet-support counts a joint paper when
  the current year minus its year is at most the window, the year arithmetic used here.
- OpenReview (openreview-py, MIT, openreview/tools.py) flags shared email domains and drops webmail
  domains. Its list of common domains opens the webmail list below. A domain counts from its
  registered name on, one label below its public suffix in the Public Suffix List (publicsuffix.org,
  MPL-2.0), which the check reads from external/publicsuffix/, such as ubc.ca for cs.ubc.ca,
  ox.ac.uk for cs.ox.ac.uk, and etri.re.kr for mail.etri.re.kr. Alumni and noreply addresses, such
  as a@alumni.example.edu, count as webmail. Two different institutional domains never part two
  affiliations, since one institution may use several, such as a domain for students and one for staff.

find_conflicts returns one Conflict per paper and PC member with every reason found, the strongest
kind first in the order of KIND_ORDER and then by paper, and the rows function turns the conflicts
into rows for a report with the columns of COLUMNS. A person listed twice counts once. A PC member is
an author of the paper where the email, the ORCID iD, or the dblp person ID is the same, or the name
together with the affiliation or the email domain. A PC member who only bears the name of an author
is a same-name pair to confirm. The dblp person ID is the one given or the one the dblp index finds
by more than the name, and two different IDs or ORCID iDs make two people even under one name. An
author whose name several dblp people hold takes the dblp person who wrote with another author of
the paper, where exactly one did. Any other such person is a possible co-author of a person whom dblp
knows as one person, where a dblp person of the name wrote with that person within the window and at
most POSSIBLE_MAX_RECORDS dblp people hold the name. A name that only a dblp disambiguation page
holds counts the same way, through the papers of the page. Where both bear such a name, dblp_notes
counts the pair.

Options (profile key "conflicts"):

- coauthor_years (3): a joint dblp paper counts when its year is at least reference_year minus this
  number. The ACM SIGSOFT Policy on Program Committees counts "a co-author of a paper under
  preparation, submitted, or which was published (or posted online in a digital library or public
  repository such as arXiv) within the past three years" as a conflict
  (https://www2.sigsoft.org/policies/pcpolicy, revised 2026-04).
- reference_year (the current year): the year of the submissions.
- affiliation_min (90): the rapidfuzz ratio at or above which two affiliation words of five letters
  or more count as the same word. ISCA-2021-Script uses 90 as the cutoff of its fuzzy name matches.
- webmail: further email domains to treat as webmail, as a list or as one domain.
- advisor_papers (unset, which leaves the rule out): the number of a person's first ten dblp papers that a
  senior co-author wrote to count as a possible advisor. The reviewer assignment of AAAI 2021 (Leyton-Brown
  et al., Artificial Intelligence 331, 2024, Section 2.1 of arXiv 2202.12273) infers an advisor who began
  publishing at least 5 years earlier, has at least 10 more papers, and wrote at least 3 of the first 10
  papers, the rule used here for people whom dblp knows as one person. The policies of ACM SIGSOFT and of the IEEE Computer Society set no time limit for
  advisors and students.
"""

from __future__ import annotations

import datetime
import functools
import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import islice

from rapidfuzz import fuzz

from peercheck import tools
from peercheck.dblp import DblpIndex, Publication, base_name, fold, parse_orcid, parse_pid
from peercheck.models import Person
from peercheck.progress import Progress

DEFAULTS = {"coauthor_years": 3, "reference_year": None, "affiliation_min": 90, "webmail": (), "advisor_papers": None}
# The kinds of conflict, the strongest first. Rank 1 of a conflict is an author.
KIND_ORDER = ("author", "co-author", "same name", "advisor", "email domain", "affiliation", "possible co-author")
COLUMNS = ("Rank", "Paper", "PC member", "PC member email", "With", "Kinds", "DBLP", "Reasons")
# The ways in which the dblp index finds a person, as the report names them.
MATCHES = {"pid": "by dblp person ID", "orcid": "by ORCID", "name": "by name",
           "first and last name": "by first and last name", "name and affiliation": "by name and affiliation",
           "name and co-authors": "by name and co-authors"}
# The ways that rest on more than the name, so that one dblp person ID found this way on both sides is one person.
SURE_MATCHES = frozenset(["pid", "orcid", "name and affiliation", "name and co-authors"])
# Labels of an address below its registered domain that name no institution of today, such as alumni.
NO_INSTITUTION_LABELS = frozenset(["alum", "alumni", "noreply"])
LISTED_PAPERS = 3
# The most dblp person records of a name that still give a possible co-author. In a reading of 20 such rows of 1,149
# public papers, the 3 names that proved right had 9 to 25 records, and all 10 names above 30 records proved wrong.
POSSIBLE_MAX_RECORDS = 30
FIRST_PAPERS = 10
ADVISOR_YEARS = 5
ADVISOR_PAPERS = 10
FUZZY_WORD_MIN = 5

# The affiliation matching below follows AuthorMatcher::test_affiliation in src/authormatcher.php of HotCRP.
# Copyright (c) 2006-2022 Eddie Kohler. Copyright (c) 2006-2008 Regents of the University of California.
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions: The above
# copyright notice and this permission notice shall be included in all copies or substantial portions of the
# Software. The names and trademarks of copyright holders may not be used in advertising or publicity pertaining to
# the software without specific prior permission. Title to copyright in this software and any associated
# documentation will at all times remain with the copyright holders. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT
# WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
# FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR
# ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF
# OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

# Words that people give for no affiliation, such as N/A, which PeerCheck adds to the stop words.
PLACEHOLDER_WORDS = frozenset([
    "a", "affiliation", "employed", "independent", "n", "na", "no", "none", "phd", "researcher", "retired", "self",
    "student", "students", "unaffiliated",
])
# Country names that PeerCheck adds to the weak words, since a shared country never makes a conflict.
COUNTRY_WORDS = frozenset([
    "albania", "algeria", "argentina", "armenia", "austria", "azerbaijan", "bangladesh", "belarus", "belgium",
    "bolivia", "bosnia", "brazil", "bulgaria", "cameroon", "chile", "colombia", "croatia", "cyprus", "czech",
    "czechia", "ecuador", "egypt", "emirates", "estonia", "ethiopia", "finland", "ghana", "greece", "herzegovina",
    "hungary", "iceland", "indonesia", "iran", "iraq", "ireland", "japan", "jordan", "kazakhstan", "kenya", "kingdom",
    "korea", "kuwait", "latvia", "lebanon", "lithuania", "luxembourg", "macedonia", "malaysia", "malta", "mexico",
    "moldova", "mongolia", "montenegro", "morocco", "nepal", "netherlands", "nigeria", "norway", "oman", "pakistan",
    "palestine", "peru", "philippines", "poland", "portugal", "qatar", "republic", "romania", "russia", "rwanda",
    "saudi", "arabia", "serbia", "slovakia", "slovenia", "spain", "sri", "lanka", "states", "sweden", "switzerland",
    "syria", "taiwan", "tanzania", "thailand", "tunisia", "turkey", "turkiye", "uganda", "ukraine", "uruguay",
    "uzbekistan", "venezuela", "vietnam", "zealand", "zimbabwe"
])
# Generic words of organization names in other languages and names of fields, which PeerCheck adds to the weak words.
GENERIC_WORDS = frozenset([
    "artificial", "autonoma", "catholique", "catolica", "cattolica", "centro", "ciencia", "ciencias", "computacao",
    "computacion", "computation", "computational", "cyber", "das", "data", "degli", "dei", "del", "della", "delle",
    "dello", "departamento", "departement", "der", "des", "die", "digital", "dipartimento", "dos", "electrical",
    "engenharia", "escola", "escuela", "estadual", "facolta", "facultad", "faculdade", "faculte", "fakultat", "federale",
    "forschung", "fur", "informatica", "informatik", "informatique", "ingegneria", "ingenieria", "institutet",
    "institutt", "instytut", "intelligence", "investigacion", "istituto", "katholieke", "laboratoire", "laboratorio",
    "las", "learning", "lehrstuhl", "les", "machine", "mechanical", "nacional", "nationale", "nazionale", "pesquisa",
    "physics", "politechnika", "politecnica", "politehnica", "pontifical", "pontificia", "recherche", "ricerca",
    "robotics", "scienze", "scuola", "statistics", "studi", "studies", "superieure", "superior", "superiore", "tecnica",
    "tecnico", "tecnologia", "tecnologica", "tecnologico", "und", "uni", "universitaet", "universitaire",
    "universitaria", "universitario", "universitas", "universitatea", "universitet", "universiteti", "universiti",
    "univerza", "univerzita", "uniwersytet"
])
# Kinds of institution and the words that name each kind in the languages of the generic words. Two affiliations
# that share a word, such as munich, name one institution only when they agree on these kinds, such as technical.
KINDS = {
    "university": frozenset([
        "tu", "uni", "univ", "universidad", "universidade", "universita", "universitaet", "universitas", "universitat",
        "universitatea", "universite", "universitesi", "universitet", "universiteit", "universiteti", "universiti",
        "university", "univerza", "univerzita", "uniwersytet",
    ]),
    "institute": frozenset([
        "inst", "institut", "institute", "institutet", "instituto", "institutt", "instituut", "instytut", "istituto",
    ]),
    "college": frozenset(["college"]),
    "academy": frozenset(["academia", "academie", "academy", "akademi", "akademia", "akademie"]),
    "technical": frozenset([
        "politecnica", "politecnico", "politechnika", "politehnica", "politeknik", "polytechnic", "polytechnical",
        "polytechnique", "tech", "technical", "technicka", "technicke", "technik", "technische", "technological",
        "technologie", "technology", "tecnica", "tecnico", "tecnologia", "tecnologica", "tecnologico", "tehnica",
        "teknik", "teknisk", "tekniska", "tekniske", "teknologi", "teknoloji", "tu",
    ]),
    "applied": frozenset(["angewandte", "applied", "fachhochschule", "fh", "hogeschool"]),
    "state": frozenset(["estadual", "estatal", "negeri", "state"]),
    "federal": frozenset(["federal", "federale"]),
    "national": frozenset(["kebangsaan", "nacional", "nasional", "national", "nationale", "nazionale"]),
    "metropolitan": frozenset(["metropolitan", "metropolitana", "metropolitano"]),
    "city": frozenset(["city"]),
    "free": frozenset(["free", "freie", "libera", "libre", "livre", "vrije"]),
    "catholic": frozenset([
        "catholic", "catholique", "catolica", "cattolica", "katholieke", "katholische", "katolicki", "katolik",
        "papstliche", "pontifical", "pontificale", "pontificia",
    ]),
    "normal": frozenset(["normal", "normale"]),
}
# The words of the kinds and words of unit names, such as key of State Key Laboratory, which many institutions share.
SHARED_WORDS = frozenset().union(*KINDS.values(), [
    "big", "communication", "communications", "innovation", "key", "posts", "processing", "space", "telecommunication",
    "telecommunications",
])
# Words for a kind of unit or a legal form, which name no institution.
UNIT_WORDS = frozenset([
    "center", "centre", "company", "corp", "corporation", "group", "lab", "laboratories", "laboratory", "labs",
    "limited", "ltd",
])
# The words that tell no institution from another.
NAMELESS_WORDS = SHARED_WORDS | COUNTRY_WORDS | GENERIC_WORDS | UNIT_WORDS
# The words that join two affiliations only where the two name one institution in full, such as nanjing of Nanjing
# University and Nanjing Medical University, counted in the affiliations of dblp.
COMMON_WORDS = "dblp/common-institution-words.txt"
# Words that join the parts of one institution name, such as of in University of Science and Technology of China.
NAME_JOINS = frozenset([
    "and", "at", "da", "das", "de", "degli", "dei", "del", "della", "delle", "dello", "der", "des", "di", "do", "dos",
    "du", "et", "for", "fur", "of", "und", "y",
])
# Abbreviations in parentheses, such as (NJFU), which name no further institution.
PARENTHESES = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
# A word of the words that affiliation_match returns, with the alternate in parentheses through which it matched.
LABEL = re.compile(r"(\S+)(?: \(([^)]*)\))?")
# The kinds that state what an institution is, as against the kinds that qualify it, such as technical.
BASE_KINDS = frozenset(["academy", "college", "institute", "university"])
KIND_WORDS = frozenset().union(*KINDS.values())
# The shortest kind word that a near spelling may give, since states is no misspelled state.
FUZZY_KIND_MIN = 7
# Words of a name that tell no institution from another, such as Research of Huawei Research.
FILLER_WORDS = frozenset(["research"])
# The most words of a campus, such as San Diego, as against a unit, such as Computer Science and Engineering.
CAMPUS_WORDS_MAX = 2
# Commas, parentheses, slashes, and spaced dashes part an affiliation, such as a department from its university.
PART_BREAK = re.compile(r"[,;()\[\]/|]|\s[-\u2013\u2014]\s")
# The same breaks without parentheses, which part an affiliation into its institution, its units, and its address.
SEGMENT_BREAK = re.compile(r"[,;/|]|\s[-\u2013\u2014]\s")
# Words of a unit inside an institution, whose part of an affiliation states no institution.
DEPARTMENT_WORDS = frozenset([
    "chair", "departament", "departamento", "departement", "department", "dept", "dipartimento", "division",
    "facolta", "facultad", "faculdade", "faculte", "faculty", "fakultat", "lehrstuhl", "school",
])
# The common domains of OpenReview's conflict code, then further webmail providers and, last, the member addresses
# of societies.
WEBMAIL = frozenset([
    "gmail.com", "qq.com", "126.com", "163.com", "outlook.com", "hotmail.com", "yahoo.com", "foxmail.com", "aol.com",
    "msn.com", "ymail.com", "googlemail.com", "live.com", "independent-researcher.org",
    "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com", "pm.me", "gmx.de", "gmx.net", "gmx.com",
    "web.de", "t-online.de", "posteo.de", "mailbox.org", "yandex.ru", "yandex.com", "mail.ru", "naver.com",
    "hanmail.net", "daum.net", "sina.com", "sina.cn", "sohu.com", "yeah.net", "aliyun.com", "139.com", "zoho.com",
    "fastmail.com", "tutanota.com", "hey.com", "libero.it", "orange.fr", "free.fr", "laposte.net", "rediffmail.com",
    "mail.com", "email.com", "tuta.io", "tuta.com", "tutanota.de", "fastmail.fm", "zohomail.com", "hushmail.com",
    "mailfence.com", "duck.com", "189.cn", "188.com", "21cn.com", "tom.com", "kakao.com", "nate.com", "rambler.ru",
    "bk.ru", "list.ru", "inbox.ru", "ya.ru", "ukr.net", "seznam.cz", "email.cz", "centrum.cz", "wp.pl", "o2.pl",
    "onet.pl", "op.pl", "interia.pl", "abv.bg", "freemail.hu", "virgilio.it", "tiscali.it", "alice.it", "sfr.fr",
    "wanadoo.fr", "freenet.de", "arcor.de", "sapo.pt", "uol.com.br", "bol.com.br", "terra.com.br", "ig.com.br",
    "btinternet.com", "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "bigpond.com", "shaw.ca", "walla.co.il",
    "ieee.org", "acm.org", "computer.org",
])
# Providers whose country domains, such as yahoo.co.uk or hotmail.fr, are webmail as well.
WEBMAIL_PROVIDERS = frozenset(["gmail", "googlemail", "hotmail", "outlook", "live", "yahoo", "ymail", "aol", "icloud",
                               "protonmail", "gmx", "yandex"])


@dataclass(frozen=True)
class Conflict:
    """One possible conflict between a PC member and a paper, with every reason found as a kind and a text."""

    paper_id: int
    member: Person
    others: tuple[Person, ...]
    kinds: tuple[str, ...]
    reasons: tuple[tuple[str, str], ...]
    matches: str = ""

    @property
    def rank(self) -> int:
        """Return the place of the strongest kind in KIND_ORDER, from 1 for an author."""
        return min(KIND_ORDER.index(kind) for kind in self.kinds) + 1


def find_conflicts(
    authors: dict[int, list[Person]],
    committee: list[Person],
    index: DblpIndex | None = None,
    options: dict | None = None,
    progress: bool = False,
) -> list[Conflict]:
    """Return the possible conflicts of each paper with each PC member, the strongest first and then by paper, and
    show the papers compared so far if asked."""
    settings = {**DEFAULTS, **(options or {})}
    since = _since(settings)
    extra = settings["webmail"] or ()
    webmail = WEBMAIL | {domain.strip().lower() for domain in ([extra] if isinstance(extra, str) else extra)}
    advisor = int(settings["advisor_papers"] or 0)
    profiles = _Profiles(index, since, webmail)
    members = [profiles.of(member) for member in dict.fromkeys(committee)]
    places = _Affiliations([member.person.affiliation for member in members], int(settings["affiliation_min"]))
    shown = Progress("Papers compared with the committee", len(authors)) if progress else None
    found = []
    for paper_id in sorted(authors):
        listed = list(dict.fromkeys(authors[paper_id]))
        people = [profiles.on_paper(author, listed) for author in listed]
        for member in members:
            reasons: list[tuple[str, str]] = []
            others: list[_Profile] = []
            for author in people:
                pair = _pair(author, member, since, places, advisor)
                if pair:
                    others.append(author)
                    reasons.extend(pair)
            if reasons:
                reasons.sort(key=lambda reason: KIND_ORDER.index(reason[0]))
                found.append(Conflict(
                    paper_id, member.person, tuple(other.person for other in others),
                    tuple(dict.fromkeys(kind for kind, _ in reasons)), tuple(reasons),
                    "; ".join(f"{p.person.name}: {_match(p)}" for p in (member, *others)) if index is not None else "",
                ))
        if shown is not None:
            shown.advance()
    if shown is not None:
        shown.close()
    return sorted(found, key=lambda conflict: conflict.rank)


def rows(conflicts: list[Conflict]) -> list[dict[str, str]]:
    """Return the conflicts as rows for a report, keyed by the names of COLUMNS, each reason on a line after its kind.

    Line breaks of the input, such as those of a cell of two lines, become spaces, so that each reason stays one line.
    """
    return [
        dict(zip(COLUMNS, (
            str(c.rank), str(c.paper_id), _one_line(c.member.name), _one_line(c.member.email),
            "; ".join(_one_line(p.name) for p in c.others), "; ".join(c.kinds), _one_line(c.matches),
            "\n".join(f"{kind}: {_one_line(reason)}" for kind, reason in c.reasons),
        )))
        for c in conflicts
    ]


def workload(authors: dict[int, list[Person]], committee: list[Person]) -> str:
    """Return one sentence on the number of pairs of an author and a PC member that the check compares."""
    listed = sum(len(dict.fromkeys(group)) for group in authors.values())
    members = len(dict.fromkeys(committee))
    return (f"Comparing {_counted(listed, 'author')} with {_counted(members, 'committee member')}, "
            f"{_counted(listed * members, 'pair')}.")


def summary(conflicts: list[Conflict]) -> str:
    """Return one sentence that counts the conflicts by their strongest kind."""
    if not conflicts:
        return "No possible conflicts."
    counts = Counter(KIND_ORDER[conflict.rank - 1] for conflict in conflicts)
    kinds = ", ".join(f"{counts[kind]:,} {kind}" for kind in KIND_ORDER if counts[kind])
    return f"{_counted(len(conflicts), 'possible conflict')}: {kinds}."


def dblp_notes(authors: dict[int, list[Person]], committee: list[Person], index: DblpIndex | None,
               options: dict | None = None) -> list[str]:
    """Return sentences that count how DBLP matched the people, name the members it could not tell apart, and count
    the pairs of a paper and a member whose ambiguous names may hide co-authors."""
    if index is None:
        return []
    since = _since({**DEFAULTS, **(options or {})})
    profiles = _Profiles(index, since, WEBMAIL)
    members = [profiles.of(member) for member in dict.fromkeys(committee)]
    unclear_members = [member for member in members if member.homonyms]
    seen: dict[Person, _Profile] = {}
    hidden = 0
    for paper_id in sorted(authors):
        listed = list(dict.fromkeys(authors[paper_id]))
        people = [profiles.on_paper(author, listed) for author in listed]
        for profile in people:
            if profile.person not in seen or seen[profile.person].records:
                seen[profile.person] = profile
        unclear = [profile for profile in people if profile.homonyms]
        hidden += sum(1 for member in unclear_members
                      if any(profiles.homonyms_wrote_together(author, member) for author in unclear))
    for member in members:
        seen.setdefault(member.person, member)
    matched = Counter(profile.method for profile in seen.values() if profile.method in MATCHES)
    ways = ", ".join(f"{matched[method]:,} {label}" for method, label in MATCHES.items() if matched[method])
    notes = [f"DBLP matched {sum(matched.values()):,} of {len(seen):,} people{': ' + ways if ways else ''}."]
    ambiguous = sum(1 for profile in seen.values() if profile.records)
    if ambiguous:
        one = ambiguous == 1
        note = (f"{_counted(ambiguous, 'person', 'people')} {'bears' if one else 'bear'} a name that several dblp "
                "people hold, so that a joint paper counts only as a possible co-author.")
        crowded = sum(1 for profile in seen.values() if profile.records > POSSIBLE_MAX_RECORDS)
        if crowded:
            note += (f" {crowded:,} of them {'bears' if crowded == 1 else 'bear'} a name of more than "
                     f"{POSSIBLE_MAX_RECORDS} dblp people and {'stays' if crowded == 1 else 'stay'} out of the "
                     "co-author check.")
        unclear = [f"{m.person.name} ({_counted(m.records, 'dblp record')})" for m in members if m.records]
        if unclear:
            note += (f" Committee members among them: {', '.join(unclear)}. A dblp person ID in the dblp column of "
                     "the committee file brings each in.")
        notes.append(note)
    if hidden:
        notes.append(f"{_counted(hidden, 'pair')} of a paper and a committee member {'stays' if hidden == 1 else 'stay'} "
                     "out of the report, where an author and the member both bear a name that several dblp people "
                     f"hold and two of those people wrote together since {since}.")
    notes += [f"The dblp person ID {profile.pid} of {profile.person.name} is not in DBLP."
              for profile in seen.values() if profile.method == "pid not found"]
    unknown = sum(1 for profile in seen.values() if profile.method == "no match")
    if unknown:
        notes.append(f"{_counted(unknown, 'person', 'people')} {'is' if unknown == 1 else 'are'} not in DBLP.")
    return notes


def affiliation_match(first: str, second: str, minimum: int = DEFAULTS["affiliation_min"]) -> str:
    """Return the affiliation words that make two affiliations match, or an empty string."""
    for one in first.split(";"):
        for other in second.split(";"):
            for a, b in ((one, other), (other, one)):
                words = _shared_words(a, b, minimum)
                if words and (_specific(words, b) or _one_institution(a, b, words, minimum)):
                    return words
    return ""


@functools.cache
def org_domain(email: str) -> str:
    """Return the registered domain of an email address, such as ox.ac.uk for a@cs.ox.ac.uk."""
    labels = [label for label in email.rpartition("@")[2].strip().lower().split(".") if label]
    rules, exceptions = _public_suffixes()
    suffixes = [".".join(labels[start:]) for start in range(len(labels))]
    for suffix in suffixes:
        if suffix in exceptions:
            return suffix
    for start, suffix in enumerate(suffixes):
        if suffix in rules or ".".join(["*", *labels[start + 1:]]) in rules:
            return suffixes[start - 1] if start else ""
    return ""


@dataclass
class _Profile:
    """What the comparison of two people reads of one person, prepared once."""

    person: Person
    email: str
    domain: str
    orcid: str
    pid: str
    sure: bool
    name: str
    method: str
    names: tuple[str, ...]
    records: int
    candidates: tuple[tuple[str, tuple[str, ...]], ...]
    papers: dict[str, Publication]
    works: dict[str, Publication]
    # The works of the window under each name of another author.
    partners: dict[str, list[Publication]]
    # The person ID of the dblp person or disambiguation page of each name of an ambiguous name.
    homonyms: dict[str, str]
    pages: frozenset[str]


class _Profiles:
    """The profile of each person, with the dblp papers of every year and from a year on, and no webmail domain."""

    def __init__(self, index: DblpIndex | None, since: int, webmail: frozenset[str]) -> None:
        self.index, self.since, self.webmail = index, since, webmail
        self.cache: dict[Person, _Profile] = {}
        self.coauthors: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
        self.homonym_works: dict[Person, dict[str, frozenset[str]]] = {}

    def of(self, person: Person) -> _Profile:
        """Return the profile of a person, whose dblp person ID is the one the index resolves or else the one given."""
        if person not in self.cache:
            identity = self.index.identity(person) if self.index is not None else None
            ambiguous = identity is not None and identity.ambiguous
            method = identity.method if identity is not None else ""
            given = parse_pid(person.dblp)
            known = identity is not None and not ambiguous
            names = identity.names if identity is not None else ()
            candidates = identity.candidates if ambiguous else ()
            # A page beside dblp people of the name holds mostly the papers of others, so only a page alone counts.
            pages = identity.pages if ambiguous and not candidates else ()
            self.cache[person] = _Profile(
                person=person,
                email=person.email.strip().lower(),
                domain=self._institution(person.email),
                orcid=parse_orcid(person.dblp),
                pid=(identity.pid if known else "") or given,
                sure=bool(given) or method in SURE_MATCHES,
                name=fold(person.name),
                method=method,
                names=names,
                records=identity.records if ambiguous else 0,
                candidates=candidates,
                homonyms={name: pid for pid, held in (*candidates, *pages) for name in held},
                pages=frozenset(pid for pid, _ in pages),
                **self._dated(self.index.publications_of(person) if known else [], names),
            )
        return self.cache[person]

    def on_paper(self, person: Person, listed: list[Person]) -> _Profile:
        """Return the profile of an author of a paper, as the one dblp person of the name who wrote with another
        author of the paper, where exactly one did."""
        profile = self.of(person)
        if not profile.candidates:
            return profile
        exact: set[str] = set()
        loose: set[str] = set()
        for fellow in listed:
            if fellow == person:
                continue
            other = self.of(fellow)
            if other.names and not other.records:
                exact.update(other.names)
            else:
                loose.update(fold(base_name(name)) for name in other.names or (fellow.name,))
        fitting = [(pid, names) for pid, names in profile.candidates if self._wrote_with(pid, names, exact, loose)]
        if len(fitting) != 1:
            return profile
        pid, names = fitting[0]
        return replace(profile, pid=pid, sure=True, method="name and co-authors", names=names, records=0,
                       candidates=(), homonyms={}, pages=frozenset(), **self._dated(self.index.publications_under(names), names))

    def _wrote_with(self, pid: str, names: tuple[str, ...], exact: set[str], loose: set[str]) -> bool:
        if pid not in self.coauthors:
            others = {name for p in self.index.publications_under(names) for name in p.authors} - set(names)
            self.coauthors[pid] = frozenset(others), frozenset(fold(base_name(name)) for name in others)
        theirs, folded = self.coauthors[pid]
        return not theirs.isdisjoint(exact) or not folded.isdisjoint(loose)

    def homonyms_wrote_together(self, first: _Profile, second: _Profile) -> bool:
        """Tell whether a dblp person of the name of one ambiguous person wrote with another dblp person of the name of
        the other within the window."""
        mine, theirs = self._homonym_works(first), self._homonym_works(second)
        return any(len(mine[key] | theirs[key]) > 1 for key in mine.keys() & theirs.keys())

    def _homonym_works(self, profile: _Profile) -> dict[str, frozenset[str]]:
        """Return the person IDs of the dblp people of an ambiguous name on each of their works within the window."""
        if profile.person not in self.homonym_works:
            self.homonym_works[profile.person] = {
                p.key: frozenset(profile.homonyms[name] for name in p.authors if name in profile.homonyms)
                for p in self.index.publications_under(profile.homonyms) if p.year is not None and p.year >= self.since
            }
        return self.homonym_works[profile.person]

    def _dated(self, papers: list[Publication], names: tuple[str, ...]) -> dict[str, dict]:
        dated = sorted((p for p in papers if p.year is not None), key=lambda p: p.year)
        works = {p.key: p for p in dated if p.year >= self.since}
        partners: dict[str, list[Publication]] = {}
        for work in works.values():
            for name in set(work.authors).difference(names):
                partners.setdefault(name, []).append(work)
        return {"papers": {p.key: p for p in dated}, "works": works, "partners": partners}

    def _institution(self, email: str) -> str:
        domain = org_domain(email)
        host = email.rpartition("@")[2].strip().lower()
        below = host.removesuffix(domain).split(".")
        return "" if _webmail(domain, self.webmail) or not NO_INSTITUTION_LABELS.isdisjoint(below) else domain


class _Affiliations:
    """The affiliation words that each author affiliation shares with each committee affiliation, held for one run."""

    def __init__(self, members: Iterable[str], minimum: int) -> None:
        self.members = tuple(dict.fromkeys(member for member in members if member.strip()))
        self.minimum = minimum
        self.found: dict[str, dict[str, str]] = {}

    def words(self, author: str, member: str) -> str:
        """Return the words that make the two affiliations match, comparing each author affiliation once."""
        if author not in self.found:
            # Only the matches stay, so that the memory grows with the matches and not with the pairs.
            self.found[author] = {
                other: words for other in self.members
                if author.strip() and (words := affiliation_match(author, other, self.minimum))
            }
        return self.found[author].get(member, "")


def _pair(author: _Profile, member: _Profile, since: int, places: _Affiliations, advisor: int) -> list[tuple[str, str]]:
    apart = bool(author.domain and member.domain and author.domain != member.domain)
    words = places.words(author.person.affiliation, member.person.affiliation)
    same_domain = bool(author.domain) and author.domain == member.domain
    how = _tie(author, member, same_domain, words)
    if how:
        return [("author", f"{member.person.name} is an author of the paper (same {how})")]
    found = []
    named = _same_name(author, member, apart)
    if named:
        found.append(("same name", named))
    # Two names of one dblp person share every paper, which makes no co-author.
    if not (author.pid and author.pid == member.pid):
        joint = [author.works[key] for key in author.works.keys() & member.works.keys()]
        if joint:
            found.append(("co-author", _coauthor_reason(member, author, joint, since)))
        possible = _possible_coauthor(author, member, since)
        if possible:
            found.append(("possible co-author", possible))
        advised = advisor and _advisor_reason(member, author, advisor)
        if advised:
            found.append(("advisor", advised))
    if same_domain:
        reason = f"{member.person.name} and {author.person.name} share the email domain {author.domain}"
        found.append(("email domain", reason))
    if words:
        reason = (f"{member.person.name} ({member.person.affiliation}) and {author.person.name} "
                  f"({author.person.affiliation}) share the words {words}")
        found.append(("affiliation", reason))
    return found


def _tie(author: _Profile, member: _Profile, same_domain: bool, words: str) -> str:
    """Return what makes two people one person, or an empty string."""
    if author.email and author.email == member.email:
        return "email"
    if author.orcid and member.orcid:
        return "ORCID" if author.orcid == member.orcid else ""
    if author.pid and member.pid and author.pid == member.pid and author.sure and member.sure:
        return "dblp person ID"
    if not _alike(author, member):
        return ""
    return "name and email domain" if same_domain else "name and affiliation" if words else ""


def _same_name(author: _Profile, member: _Profile, apart: bool) -> str:
    """Return the reason to confirm whether a member who bears the name of an author is that author."""
    if not _alike(author, member):
        return ""
    if author.name != member.name:
        return (f"{member.person.name} and the author {author.person.name} match one dblp person, {author.pid}, by "
                "name alone; confirm whether they are one person")
    detail = f", and both match the dblp person {author.pid} by name alone" if author.pid == member.pid else ""
    if apart:
        detail += f", and their email domains differ ({author.domain}, {member.domain})"
    return (f"{member.person.name} has the same name as an author of the paper, while no email, ORCID, dblp person "
            f"ID, or affiliation ties the two{detail}; confirm whether they are one person")


def _alike(first: _Profile, second: _Profile) -> bool:
    """Tell whether two people may be one: the same name or one dblp person, and no two IDs that part them."""
    if first.orcid and second.orcid and first.orcid != second.orcid:
        return False
    if first.pid and second.pid:
        return first.pid == second.pid
    return bool(first.name) and first.name == second.name


def _match(profile: _Profile) -> str:
    """Return how DBLP matched a person, for the DBLP column of the report."""
    if profile.method in MATCHES:
        return f"dblp {profile.pid} {MATCHES[profile.method]}"
    if profile.records:
        return f"{_counted(profile.records, 'dblp record')} of this name"
    if profile.method == "pid not found":
        return f"dblp {profile.pid} not found"
    return "not in dblp"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _counted(count: int, noun: str, plural: str = "") -> str:
    return f"{count:,} {noun if count == 1 else plural or noun + 's'}"


def _coauthor_reason(member: _Profile, other: _Profile, joint: list[Publication], since: int) -> str:
    joint = sorted(joint, key=lambda p: (-(p.year or 0), p.key))
    listed = "; ".join(f"{p.title} ({p.year}, dblp {p.key})" for p in joint[:LISTED_PAPERS])
    more = f"; and {len(joint) - LISTED_PAPERS} more" if len(joint) > LISTED_PAPERS else ""
    papers = "1 dblp paper" if len(joint) == 1 else f"{len(joint)} dblp papers"
    return f"{member.person.name} and {other.person.name} wrote {papers} together since {since}: {listed}{more}"


def _possible_coauthor(author: _Profile, member: _Profile, since: int) -> str:
    """Return the reason to confirm whether a person of an ambiguous name is the dblp person of that name who wrote
    with the other person, whom dblp knows as one person, or an empty string."""
    for certain, unsure in ((author, member), (member, author)):
        if certain.records or not unsure.homonyms or unsure.records > POSSIBLE_MAX_RECORDS:
            continue
        fitting: dict[str, tuple[str, list[Publication]]] = {}
        for name in sorted(unsure.homonyms.keys() & certain.partners.keys()):
            _first, joint = fitting.setdefault(unsure.homonyms[name], (name, []))
            joint.extend(certain.partners[name])
        if fitting:
            return _possible_reason(unsure, certain, fitting, since)
    return ""


def _possible_reason(unsure: _Profile, certain: _Profile, fitting: dict[str, tuple[str, list[Publication]]],
                     since: int) -> str:
    opening = (f"{unsure.person.name} bears a name that {_counted(unsure.records, 'dblp person record')} "
               f"{'holds' if unsure.records == 1 else 'hold'}")
    papers = {pid: sorted(set(joint), key=lambda p: (-(p.year or 0), p.key)) for pid, (_, joint) in fitting.items()}
    if len(fitting) == 1:
        (pid, (name, _)), joint = next(iter(fitting.items())), next(iter(papers.values()))
        listed = "; ".join(f"{p.title} ({p.year}, dblp {p.key})" for p in joint[:LISTED_PAPERS])
        more = f"; and {len(joint) - LISTED_PAPERS} more" if len(joint) > LISTED_PAPERS else ""
        if pid in unsure.pages:
            return (f"{opening}, and {'one of them' if unsure.records > 1 else 'that record'}, the dblp "
                    f"disambiguation page {pid} ({name}) of several people, lists {_counted(len(joint), 'dblp paper')} "
                    f"with {certain.person.name} since {since}: {listed}{more}; confirm whether {unsure.person.name} "
                    f"wrote {'it' if len(joint) == 1 else 'them'}")
        return (f"{opening}, and one of them, dblp {pid} ({name}), wrote {_counted(len(joint), 'dblp paper')} with "
                f"{certain.person.name} since {since}: {listed}{more}; confirm whether {unsure.person.name} is that "
                "person")
    each = "; ".join(
        f"{'the dblp disambiguation page' if pid in unsure.pages else 'dblp'} {pid} ({name}), "
        f"{_counted(len(papers[pid]), 'dblp paper')}, the latest {papers[pid][0].title} "
        f"({papers[pid][0].year}, dblp {papers[pid][0].key})"
        for pid, (name, _) in sorted(fitting.items()))
    return (f"{opening}, and {len(fitting)} of them wrote with {certain.person.name} since {since}: {each}; confirm "
            f"whether {unsure.person.name} is one of them")


def _advisor_reason(first: _Profile, second: _Profile, minimum: int) -> str:
    # Only people whom dblp knows as one person have a first paper and a number of papers.
    if first.records or second.records or not first.papers or not second.papers:
        return ""
    for senior, junior in ((first, second), (second, first)):
        earlier = _start(junior) - _start(senior)
        more = len(senior.papers) - len(junior.papers)
        if earlier < ADVISOR_YEARS or more < ADVISOR_PAPERS:
            continue
        early = list(islice(junior.papers, FIRST_PAPERS))
        joint = sum(key in senior.papers for key in early)
        if joint >= minimum:
            return (f"{senior.person.name} may have advised {junior.person.name}: {senior.person.name} wrote "
                    f"{joint} of the first {len(early)} dblp papers of {junior.person.name}, began publishing "
                    f"{earlier} years earlier, and has {more} more dblp papers; confirm the relation")
    return ""


def _start(profile: _Profile) -> int:
    return next(iter(profile.papers.values())).year


def _shared_words(text: str, subject: str, minimum: int) -> str:
    named = _named_words(text)
    seen = {word: _seen(word, text, subject, minimum) for word in named}
    strong = sorted(label for label, weak in seen.values() if label and not weak)
    if strong:
        return " ".join(strong)
    # A strong word outside the departments, such as Diego of San Diego, names what the subject lacks.
    if any(not _weak(word) for words in _named_segments(text) if words.isdisjoint(DEPARTMENT_WORDS) for word in words):
        return ""
    # Where only weak words remain, the subject holds all of them or all of a part that states the institution, such
    # as Stanford University beside a department, and these words hold more than the kinds of institution.
    if named - SHARED_WORDS and all(label for label, _ in seen.values()):
        return " ".join(sorted(label for label, _ in seen.values()))
    for segment in _segments(text):
        words = _words(segment)
        if _kinds(words) & BASE_KINDS and words.isdisjoint(DEPARTMENT_WORDS) and words - SHARED_WORDS:
            labels = [_seen(word, segment, subject, minimum)[0] for word in words]
            if all(labels):
                return " ".join(sorted(labels))
    return ""


def _seen(word: str, text: str, subject: str, minimum: int) -> tuple[str, bool]:
    words, found = _words(text), _named_words(subject)
    rule = _rules().get(word, {})
    weak = _weak(word)
    same = found & {word} or (frozenset() if weak else _similar(word, found, minimum))
    if same:
        held = frozenset([word])
        apart = not weak and word in SHARED_WORDS and _named_apart(text, held, subject, same, minimum)
        label = word if _same_kind(_scope(text, held), _scope(subject, same)) and not apart else ""
    else:
        label = ""
        for alternate in _alternates(word, words):
            if found.issuperset(alternate.split()):
                label = f"{word} ({alternate})"
                # A weak word seen as one strong word, such as massachusetts as mit, counts as strong.
                weak = weak and (" " in alternate or _weak(alternate))
                break
    return (label, weak) if label and _synced(rule.get("sync", ()), words, _words(subject)) else ("", weak)


def _similar(word: str, found: frozenset[str], minimum: int) -> frozenset[str]:
    # Only strong words of letters match by spelling, since Place12 and Place123 name different places and a
    # misspelled Universty would otherwise match every University.
    if len(word) < FUZZY_WORD_MIN or not word.isalpha():
        return frozenset()
    return frozenset(
        other for other in found
        if len(other) >= FUZZY_WORD_MIN and other.isalpha() and not _weak(other) and fuzz.ratio(word, other) >= minimum
    )


def _same_kind(mine: frozenset[str], theirs: frozenset[str]) -> bool:
    # A qualifier that one side lacks, such as technical, parts the two where that side states a base kind, since
    # KTH and Stanford state none and may stand for KTH Royal Institute of Technology and Stanford University. Base
    # kinds part the two where each side states one that the other lacks, as college and university do.
    one, other = _kinds(mine), _kinds(theirs)
    base_one, base_other = one & BASE_KINDS, other & BASE_KINDS
    qualified = one - other - BASE_KINDS and base_other or other - one - BASE_KINDS and base_one
    return not (qualified or base_one - base_other and base_other - base_one)


def _named_apart(text: str, held: frozenset[str], subject: str, same: frozenset[str], minimum: int) -> bool:
    # A shared word, such as normal or key, joins no two institutions that each hold a word the other affiliation
    # lacks, as Northgate Normal University and Eastfield Normal University do.
    hosts = [(one, other) for one in _hosts(text, held) for other in _hosts(subject, same)]
    return bool(hosts) and all(
        _own(one, _words(subject), minimum) and _own(other, _words(text), minimum) for one, other in hosts)


def _own(name: frozenset[str], other: frozenset[str], minimum: int) -> bool:
    # A word of a name that another affiliation lacks, even with a typing error, and that tells institutions apart.
    return any(
        len(word) > 2 and word not in NAMELESS_WORDS and not any(fuzz.ratio(word, seen) >= minimum for seen in other)
        for word in name - other
    )


@dataclass(frozen=True)
class _Name:
    """The name of one institution in an affiliation, such as Nanjing Medical University of its hospital."""

    words: frozenset[str]
    campus: frozenset[str]
    kinds: frozenset[str]
    held: frozenset[str]
    spelled: str
    initials: str
    first: bool


def _specific(words: str, subject: str) -> bool:
    # A word of few institution names joins two affiliations by itself, but not by a near spelling or an alternate,
    # and a kind of institution or of unit and a word that tells no institution from another, such as key, never do.
    common, found = _common_words(), _named_words(subject)
    return any(word not in common and word not in NAMELESS_WORDS and not _kindlike(word) and not alternate
               and word in found for word, alternate in LABEL.findall(words))


def _one_institution(text: str, subject: str, words: str, minimum: int) -> bool:
    # Words of many names join two affiliations only where both name one institution in full, and one of the two
    # names is the first institution of its affiliation, since two colleges of engineering are no one institution.
    labels = LABEL.findall(words)
    held = frozenset(" ".join(" ".join(label) for label in labels).split())
    common = _common_words()
    mine = [name for name in _names(text, minimum) if name.held & held or name.first]
    # Two words of many names each, such as northeastern and northwestern, are no near spellings of each other.
    theirs = [name for name in _names(subject, minimum) if name.held & held or name.first or any(
        _similar(word, name.words - common if word in common else name.words, minimum) for word, _ in labels)]
    return any(_same_institution(one, other, text, subject, minimum)
               for one in mine for other in theirs if one.first or other.first)


def _same_institution(one: _Name, other: _Name, text: str, subject: str, minimum: int) -> bool:
    # A name of kinds alone, such as Polytechnical University, names nothing that the other name could lack. Two
    # spellings of one name, such as Erlangen-Nuremberg and Erlangen-Nurnberg, differ only in words of few names.
    if not _same_kind(one.kinds, other.kinds):
        return False
    if not one.words or not other.words or one.spelled == other.spelled:
        return True
    if fuzz.ratio(one.spelled, other.spelled) >= minimum and (one.words ^ other.words).isdisjoint(_common_words()):
        return True
    return (all(_named_in(word, one, other, text, subject, minimum) for word in one.words)
            and all(_named_in(word, other, one, subject, text, minimum) for word in other.words))


def _named_in(word: str, mine: _Name, theirs: _Name, text: str, subject: str, minimum: int) -> bool:
    # Initials stand for a name of the other affiliation, such as CAS. A campus stands in the other affiliation or
    # where that one names no campus of its own.
    if word in theirs.words or word in _initials(subject, minimum):
        return True
    if word in mine.campus and (word in _words(subject) or theirs.campus <= _words(text)):
        return True
    if any(theirs.held.issuperset(alternate.split()) for alternate in _alternates(word, mine.held)):
        return True
    if any(word in alternate.split() for other in theirs.words for alternate in _alternates(other, theirs.held)):
        return True
    return len(word) >= FUZZY_WORD_MIN and word.isalpha() and any(
        len(other) >= FUZZY_WORD_MIN and other.isalpha() and fuzz.ratio(word, other) >= minimum for other in theirs.words)


@functools.cache
def _initials(text: str, minimum: int) -> frozenset[str]:
    return frozenset(name.initials for name in _names(text, minimum))


@functools.cache
def _names(text: str, minimum: int) -> tuple[_Name, ...]:
    # Each run of words up to its kinds, such as Nanjing University of Nanjing University Medical School, and the
    # institution after an of, such as Jilin University of Hospital of Jilin University.
    segments, named = _segments(text), _named_indices(text)
    first = next((i for i in named if _kinds(_words(segments[i])) & BASE_KINDS), named[0] if named else None)
    names = []
    for i in named:
        tokens = _name_tokens(segments[i], minimum)
        runs = _runs(tokens)
        for at, run in enumerate(runs):
            if not (at == 0 or any(map(_kindlike, run))) or not DEPARTMENT_WORDS.isdisjoint(run):
                continue
            campus = []
            # A university named by weak words takes its campus from the next words, such as Jammu of Indian Institute
            # of Technology, Jammu.
            if _kinds(frozenset(run)) & BASE_KINDS and all(_weak(word) for word in _name_words(run)):
                if at + 1 < len(runs):
                    campus = _name_words(runs[at + 1])
                elif i + 1 in named and not any(map(_kindlike, _name_tokens(segments[i + 1], minimum))):
                    campus = _name_words(_name_tokens(segments[i + 1], minimum))
            campus = [word for word in campus if len(word) > 2] if len(campus) <= CAMPUS_WORDS_MAX else []
            names.append(_name(run, campus, i == first))
        for at, token in enumerate(tokens):
            tail = _runs(tokens[at + 1:])[:1] if token == "of" else []
            if tail and _kinds(frozenset(tail[0])) & BASE_KINDS and DEPARTMENT_WORDS.isdisjoint(tail[0]):
                names.append(_name(tail[0], [], i == first))
    return tuple(names)


def _name(run: list[str], campus: list[str], first: bool) -> _Name:
    words = _name_words(run)
    return _Name(frozenset(words + campus), frozenset(campus), frozenset(filter(_kindlike, run)), frozenset(run),
                 "".join(words + campus), "".join(token[0] for token in run if token not in NAME_JOINS), first)


def _runs(tokens: tuple[str, ...]) -> list[list[str]]:
    # A run of a name ends after its kinds where a word or a unit follows without a join, as Medical or School of
    # Medicine after Nanjing University.
    runs, run = [], []
    for token in tokens:
        if (run and _kindlike(run[-1]) and (not _kindlike(token) or token in DEPARTMENT_WORDS)
                and token not in NAME_JOINS and _name_words(run)):
            runs.append(run)
            run = []
        run.append(token)
    return [*runs, run] if run else runs


def _name_words(run: Iterable[str]) -> list[str]:
    # A country or a generic word, such as Japan or Data, adds no name, as in Big Data Japan beside Big Data.
    return [token for token in run if not _kindlike(token) and token not in NAME_JOINS and token not in COUNTRY_WORDS
            and token not in GENERIC_WORDS]


@functools.cache
def _name_tokens(segment: str, minimum: int) -> tuple[str, ...]:
    tokens = fold(PARENTHESES.sub(" ", segment)).split()
    return tuple(_kind_word(token, minimum) for token in tokens if token in NAME_JOINS or token in _words(token))


@functools.cache
def _kind_word(token: str, minimum: int) -> str:
    # A misspelled kind, such as Universit, still states the kind.
    if token in KIND_WORDS or len(token) < FUZZY_KIND_MIN or not token.isalpha():
        return token
    return max((kind for kind in KIND_WORDS if len(kind) >= FUZZY_KIND_MIN and fuzz.ratio(token, kind) >= minimum),
               key=lambda kind: fuzz.ratio(token, kind), default=token)


def _kindlike(token: str) -> bool:
    return token in KIND_WORDS or token in UNIT_WORDS or token in DEPARTMENT_WORDS or token in FILLER_WORDS


@functools.cache
def _common_words() -> frozenset[str]:
    lines = tools.external(COMMON_WORDS).read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


@functools.cache
def _scope(text: str, held: frozenset[str]) -> frozenset[str]:
    # Kinds come from the parts that hold the word and state a base kind, such as Tsinghua University and not
    # Department of Computer Science and Technology. A word in an address, such as Gothenburg after Chalmers
    # University of Technology, takes the kinds of the nearest part that states one, the later part on a tie.
    parts = _parts(text)
    holding = [i for i, part in enumerate(parts) if part & held]
    named = [i for i in holding if _kinds(parts[i]) & BASE_KINDS]
    if not named and holding:
        nearest = _nearest(parts, holding[0])
        named = holding if nearest is None else [*holding, nearest]
    return frozenset().union(*(parts[i] for i in named))


@functools.cache
def _hosts(text: str, held: frozenset[str]) -> tuple[frozenset[str], ...]:
    # The institutions that a word may belong to: each part that holds it and states a base kind, or else the
    # nearest part that states one, or else the first part with the parts that hold the word.
    parts = _parts(text)
    holding = [part for part in parts if part & held]
    named = tuple(part for part in holding if _kinds(part) & BASE_KINDS)
    if named or not holding:
        return named
    nearest = _nearest(parts, parts.index(holding[0]))
    return (frozenset().union(parts[0], *holding) if nearest is None else parts[nearest],)


def _nearest(parts: tuple[frozenset[str], ...], at: int) -> int | None:
    stated = [i for i, part in enumerate(parts) if _kinds(part) & BASE_KINDS]
    return min(stated, key=lambda i: (abs(i - at), i < at), default=None)


@functools.cache
def _named_indices(text: str) -> tuple[int, ...]:
    # The parts up to the institution and those that state one, without the address after it, such as Menlo Park, USA.
    # A university named by weak words keeps its next part, such as Berkeley of University of California, Berkeley.
    segments = [_words(segment) for segment in _segments(text)]
    stated = [i for i, words in enumerate(segments) if _kinds(words) & BASE_KINDS]
    named = [i for i, words in enumerate(segments) if words.isdisjoint(DEPARTMENT_WORDS)]
    at = stated[0] if stated else named[0] if named else 0
    kept = [i for i in range(len(segments)) if i <= at or i in stated]
    after = stated[-1] + 1 if stated else len(segments)
    if (after < len(segments) and segments[after].isdisjoint(DEPARTMENT_WORDS)
            and all(_weak(word) for i in kept for word in segments[i])):
        kept.append(after)
    return tuple(kept)


@functools.cache
def _named_segments(text: str) -> tuple[frozenset[str], ...]:
    segments = _segments(text)
    return tuple(_words(segments[i]) for i in _named_indices(text))


@functools.cache
def _named_words(text: str) -> frozenset[str]:
    return frozenset().union(*_named_segments(text))


@functools.cache
def _segments(text: str) -> tuple[str, ...]:
    return tuple(segment for segment in SEGMENT_BREAK.split(text) if _words(segment))


@functools.cache
def _parts(text: str) -> tuple[frozenset[str], ...]:
    return tuple(words for words in map(_words, PART_BREAK.split(text)) if words)


@functools.cache
def _kinds(words: frozenset[str]) -> frozenset[str]:
    return frozenset(kind for kind, names in KINDS.items() if words & names)


def _alternates(word: str, words: frozenset[str]) -> list[str]:
    alternates = []
    for alternate in _rules().get(word, {}).get("alternate", ()):
        if isinstance(alternate, dict):
            if not _applies(alternate, words):
                continue
            alternate = alternate["word"]
        alternates.append(alternate)
    return alternates


def _applies(alternate: dict, words: frozenset[str]) -> bool:
    # HotCRP skips an alternate unless all its if words are present, and when all its if_not words are.
    return words.issuperset(alternate.get("if", "").split()) and not (
        alternate.get("if_not") and words.issuperset(alternate["if_not"].split()))


def _synced(sync: str | list[str], words: frozenset[str], found: frozenset[str]) -> bool:
    # Each group of sync words appears in both affiliations or in neither, such as state for arizona.
    groups = [sync] if isinstance(sync, str) else sync
    return all(bool(words.intersection(group.split())) == bool(found.intersection(group.split())) for group in groups)


@functools.cache
def _words(text: str) -> frozenset[str]:
    return frozenset(
        word for word in fold(text).split() if word not in PLACEHOLDER_WORDS and not _rules().get(word, {}).get("stop")
    )


@functools.cache
def _weak(word: str) -> bool:
    return len(word) <= 2 or word in COUNTRY_WORDS or word in GENERIC_WORDS or bool(_rules().get(word, {}).get("weak"))


@functools.cache
def _rules() -> dict[str, dict]:
    return json.loads(tools.external("hotcrp/affiliationmatchers.json").read_text(encoding="utf-8"))


@functools.cache
def _public_suffixes() -> tuple[frozenset[str], frozenset[str]]:
    lines = tools.external("publicsuffix/public_suffix_list.dat").read_text(encoding="utf-8").splitlines()
    rules = {line.split()[0] for line in lines if line.strip() and not line.startswith("//")}
    # The rule * applies where no other rule does, which makes an unknown top-level domain a public suffix.
    return frozenset(r for r in rules if r[0] != "!") | {"*"}, frozenset(r[1:] for r in rules if r[0] == "!")


def _webmail(domain: str, webmail: frozenset[str]) -> bool:
    return domain in webmail or domain.split(".")[0] in WEBMAIL_PROVIDERS


def _since(settings: dict) -> int:
    year = settings["reference_year"] or datetime.date.today().year
    return int(year) - int(settings["coauthor_years"])
