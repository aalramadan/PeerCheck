"""Tells whether a database record names the work of a reference, by the title and the authors of its entry."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from rapidfuzz import fuzz, utils
from rapidfuzz.distance import Indel, Levenshtein

from peercheck import dblp

WORD = re.compile(r"[a-z0-9]+")
NAME_WORD = re.compile(r"[^\W\d_]+")
ET_AL = re.compile(r"\bet\s+al\b")
# A name with one of these words names a body, such as a group, a lab, or a company, which stands in an entry or a
# record for its members.
BODY_NAME = re.compile(
    r"\b(?:collaboration|consortium|team|group|project|authors|research|robotics|labs?|laboratory|institute|"
    r"university|foundation|inc|corp|corporation|company|communication|anthropic|openai|google|deepmind|microsoft|"
    r"nvidia|deepseek|qwen|alibaba|bytedance|tencent|baidu|huawei|xiaomi)\b|(?-i:\bAI\b)", re.IGNORECASE)
# A cited name of one word in capitals, such as MIT, or with a capital inside, such as MadeupTeam, names a body. A
# capital after a particle, as in McDonald or LeCun, stays a part of a family name.
BODY_WORD = re.compile(r"[A-Z]{2,}|(?!(?:Mc|Mac|De|Di|Da|Du|La|Le|Van|Von)[A-Z])[A-Z][a-z]+[A-Z]\w*")
# An entry may give the affiliation of an author in parentheses after the name.
AFFILIATION = re.compile(r"\s*\([^()]*\)")
# Letters that Unicode does not split into a plain letter and an accent.
PLAIN_LETTERS = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ð": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i"})
# German and Nordic names write ä, ö, ü, and å also as ae, oe, ue, and aa.
WRITTEN_UMLAUT = re.compile(r"(?<=[aou])e|(?<=a)a")
# A title stands in an entry as a field between these marks. A colon closes a title before its subtitle, and a
# parenthesis or a bracket closes the year before a title in an author-year style.
FIELD_OPENS, FIELD_CLOSES = "“\"'‘.,:;([`)]", "”\"'’.,:;?!)]"
# A shorter title, in letters and digits, stands in too many entries by chance.
MIN_TITLE_LENGTH = 16
# Two titles are nearly the same from this ratio of their letters and digits, out of 100.
NEAR_TITLE = 95
# A record of the cited authors names the cited work from this ratio, as with a word more or a short name before
# its title, such as Framework or BenchGuard:.
CLOSE_TITLE = 90
# The text of a PDF may change a word of five letters or more by up to two letters, as a spelling variant does, and
# leave out up to three letters of a ligature, as in ecient for efficient.
CHANGED_WORD, CHANGED_LETTERS, LIGATURE_LETTERS = 5, 2, 3
# A line end takes a hyphen out of a word or puts one in.
HYPHEN = re.compile(r"[-\u00ad\u2010\u2011]")
# A word after a family name is no part of it when it marks a generation or holds up to three capital initials.
GENERATIONS = frozenset({"jr", "sr", "ii", "iii", "iv"})
MOST_INITIALS = 3
# A family name one letter off beside the same given name is a spelling of it, unless the shorter one has fewer letters.
SPELLED_LETTERS = 3
# Two titles of one work share this part of the words of four letters or more of the title that has fewer of them.
LONG_WORD, SHARED_WORDS = 4, 0.5
# Two forms of one title share this many of those words and this part of them.
FORM_WORDS, FORM_SHARE = 4, 2 / 3


class Citation:
    """A reference as the comparison reads it: the folded text of its entry, and the title and the family names of
    the authors that the splitter read from the entry."""

    def __init__(self, text: str, title: str, authors: Iterable[str]):
        self.entry = folded(text)
        self.title = title
        names = [AFFILIATION.sub("", name).strip() for name in authors]
        people = [name for name in names if not (BODY_NAME.search(name) or BODY_WORD.fullmatch(name))]
        self.cites_group = len(people) < len(names)
        # The first letters of the other words of each cited name, and those words in full, by its family name.
        self._initials: dict[str, set[str]] = {}
        self._given_names: dict[str, set[str]] = {}
        for name in people:
            for family in family_names([name]):
                others = [word for word in _words(name) if word != family]
                self._initials.setdefault(_name_key(family), set()).update(word[0] for word in others)
                self._given_names.setdefault(_name_key(family), set()).update(
                    _name_keys(word for word in others if len(word) > 1))
        self.families = set(self._initials)
        self._given = _name_keys(word for name in people for word in _words(name)) - self.families
        self._places = [index for index, letter in enumerate(self.entry) if letter.isalnum()]
        self._letters = "".join(self.entry[index] for index in self._places)

    def bears(self, title: str) -> bool:
        """Tell whether the reference bears the title of a record: nearly the title that the splitter read, or a
        whole field of the entry, also when the entry leaves the subtitle of the record out."""
        main = title.split(":")[0]
        return ((len(letters(title)) >= MIN_TITLE_LENGTH and near(self.title, title))
                or self._place(title, field=True) is not None
                or (main != title and self._place(main, field=True) is not None))

    def bears_reordered(self, title: str) -> bool:
        """Tell whether the title of a record holds nearly the words of the title that the splitter read in another
        order, also where a line end took a hyphen out of a word."""
        cited, record = (HYPHEN.sub("", folded(text)) for text in (self.title, title))
        return (len(letters(title)) >= MIN_TITLE_LENGTH
                and fuzz.token_sort_ratio(cited, record, processor=utils.default_process) >= NEAR_TITLE)

    def resembles(self, title: str) -> bool:
        """Tell whether a title is close to the title that the splitter read, as the title of a record of the cited
        authors may be with a word more or less. Only a record that names the cited authors counts by this test.

        The two titles replace no word with another: they differ only by words at the start or the end of one of
        them, such as a short name before a colon or a subtitle, and inside words as the text of a PDF does."""
        cited, record = letters(self.title), letters(title)
        if not (cited and record) or fuzz.ratio(cited, record) < CLOSE_TITLE:
            return False
        read, recorded = _title_words(self.title), _title_words(title)
        return (any(_in_step(read[start:], recorded) for start in range(len(read)))
                or any(_in_step(read, recorded[start:]) for start in range(1, len(recorded))))

    def holds_words(self, title: str) -> bool:
        """Tell whether the entry holds the words of a title in their order, as it holds the name of its venue."""
        words, held = WORD.findall(folded(title)), WORD.findall(self.entry)
        return bool(words) and any(held[start:start + len(words)] == words
                                   for start in range(len(held) - len(words) + 1))

    def same_authors(self, authors: Iterable[str], title: str = "") -> bool:
        """Tell whether a record under a title names the authors of the reference.

        The record does when it names at least half of the cited authors, only cited authors, as a record with a
        cut author list does, or the first author of an entry that goes on with et al. A record without an author
        to compare counts as the same, and so does every record for an entry that names a body and no person or no
        author at all."""
        names = compared_authors(authors)
        if not names or (self.cites_group and not self.families):
            return True
        if not self.families and not any(len(word) > 1 for word in NAME_WORD.findall(self._author_part(title))):
            return True
        named = self._named(names, title)
        cited = sum(1 for family in self.families if any(self._is_author(family, name) for name in names))
        if 2 * cited >= len(self.families) > 0 or named == len(names):
            return True
        if not self.families and 2 * named >= len(names):
            return True
        return bool(ET_AL.search(self._author_part(title))) and self._named(names[:1], title) == 1

    def _named(self, names: list[str], title: str) -> int:
        """Count the authors of a record that the reference names, among the authors that the splitter read or by
        the family name in the entry before the title, unless the splitter read that word as a given name."""
        part = _name_keys(WORD.findall(ET_AL.sub(" ", self._author_part(title)))) - self._given
        return sum(1 for name in names if _name_key(_family_name(name)) in part
                   or any(self._is_author(family, name) for family in self.families))

    def _is_author(self, family: str, name: str) -> bool:
        """Tell whether the cited author of a family name is the author of a record under a name.

        The two bear the same family name. Otherwise the record bears the cited family name as another word, as a
        name with the family name first or with two family names does, and a cited initial opens one more word of
        that name, unless the entry gives no initial. A family name one letter off is a spelling of the cited one
        where the record bears each given name that the entry spells out."""
        recorded = _name_key(_family_name(name))
        if family == recorded:
            return True
        words, initials, given = _name_keys(_words(name)), self._initials[family], self._given_names[family]
        if family in words:
            return not initials or any(word[0] in initials for word in words - {family})
        return (bool(given) and given <= words and min(len(family), len(recorded)) >= SPELLED_LETTERS
                and Levenshtein.distance(family, recorded) == 1)

    def _author_part(self, title: str) -> str:
        """Return the entry before the title of a record, or before the title that the splitter read."""
        place = self._place(title, field=True)
        if place is None:
            place = self._place(self.title, field=False)
        return "" if place is None else self.entry[:place]

    def _place(self, title: str, field: bool) -> int | None:
        """Return where a title of 16 letters or more starts in the entry, as a whole field when asked."""
        wanted = letters(title)
        start = self._letters.find(wanted) if len(wanted) >= MIN_TITLE_LENGTH else -1
        while start >= 0:
            first, last = self._places[start], self._places[start + len(wanted) - 1]
            before, after = self.entry[:first].rstrip(), self.entry[last + 1:].lstrip()
            if not field or ((not before or before[-1] in FIELD_OPENS) and (not after or after[0] in FIELD_CLOSES)):
                return first
            start = self._letters.find(wanted, start + 1)
        return None


def folded(text: str) -> str:
    """Return a text in lower case without accents, also without those that a PDF holds as marks of their own."""
    return _unaccented(text).lower().translate(PLAIN_LETTERS)


def letters(text: str) -> str:
    """Return the letters and digits of a text, folded, also those of another script such as a Greek letter."""
    return "".join(letter for letter in folded(text) if letter.isalnum())


def near(first: str, second: str) -> bool:
    """Tell whether two titles are nearly the same in their letters and digits."""
    first, second = letters(first), letters(second)
    return bool(first and second) and fuzz.ratio(first, second) >= NEAR_TITLE


def share_words(first: str, second: str) -> bool:
    """Tell whether two titles share half of their longer words, as two titles of one work do."""
    shared, fewer = _shared_longer_words(first, second)
    return bool(fewer) and shared >= SHARED_WORDS * fewer


def is_other_form(first: str, second: str) -> bool:
    """Tell whether two titles read as two forms of one title, such as the short and the full title of a standard:
    they share four longer words or more and two thirds of those of the title that has fewer."""
    shared, fewer = _shared_longer_words(first, second)
    return shared >= FORM_WORDS and shared >= FORM_SHARE * fewer


def _shared_longer_words(first: str, second: str) -> tuple[int, int]:
    """Return the number of longer words that two titles share and of those of the title that has fewer."""
    longer = [{word for word in WORD.findall(folded(title)) if len(word) >= LONG_WORD} for title in (first, second)]
    return len(longer[0] & longer[1]), min(map(len, longer))


def in_latin_letters(text: str) -> bool:
    """Tell whether at least half of the letters and digits of a text are Latin letters or digits."""
    found = letters(text)
    return 2 * sum(letter.isascii() for letter in found) >= len(found)


def family_names(names: Iterable[str]) -> set[str]:
    """Return the family name of each name in Latin letters, folded.

    The family name is the last word before a comma or, without a comma, of the name, once the initials and the
    mark of a generation after it are left out, as in Wilson, E. B., in Brennan TJ, and in King Jr."""
    return {family for name in names if (family := _family_name(name))}


def compared_authors(names: Iterable[str]) -> list[str]:
    """Return the authors of a record that a reference can name: each one with a family name in Latin letters
    that is no body. The only author of a record under one word is an organization, such as a company."""
    people = [name for name in names if _family_name(name) and not BODY_NAME.search(name)]
    return [] if len(people) == 1 and len(dblp.base_name(people[0]).split()) == 1 else people


def _title_words(title: str) -> list[str]:
    return WORD.findall(HYPHEN.sub("", folded(title)))


def _in_step(first: list[str], second: list[str]) -> bool:
    """Tell whether two lists of words agree word by word from their starts until one of them ends, where a word may
    also stand for two words of the other list that a line end or a hyphen split."""
    one = two = 0
    while one < len(first) and two < len(second):
        if _same_word(first[one], second[two]):
            one, two = one + 1, two + 1
        elif one + 1 < len(first) and _same_word(first[one] + first[one + 1], second[two]):
            one, two = one + 2, two + 1
        elif two + 1 < len(second) and _same_word(first[one], second[two] + second[two + 1]):
            one, two = one + 1, two + 2
        else:
            return False
    return True


def _same_word(first: str, second: str) -> bool:
    """Tell whether two words are one word that the text of a PDF may have changed by a letter or two."""
    if first == second:
        return True
    apart = Indel.distance(first, second)
    left_out = apart == abs(len(first) - len(second))
    return (max(len(first), len(second)) >= CHANGED_WORD
            and apart <= (LIGATURE_LETTERS if left_out else CHANGED_LETTERS))


def _family_name(name: str) -> str:
    head = dblp.base_name(name).split(",")[0]
    words = NAME_WORD.findall(_unaccented(head))
    while len(words) > 1 and (len(words[-1]) == 1 or words[-1].lower() in GENERATIONS
                              or (words[-1].isupper() and len(words[-1]) <= MOST_INITIALS and not words[0].isupper())):
        words.pop()
    family = words[-1].lower().translate(PLAIN_LETTERS) if words else ""
    return family if len(family) > 1 and WORD.fullmatch(family) else ""


def _words(name: str) -> list[str]:
    return WORD.findall(folded(dblp.base_name(name)))


def _name_keys(words: Iterable[str]) -> set[str]:
    """Return folded words of names with each written-out umlaut as one letter, as muller for mueller."""
    return {_name_key(word) for word in words}


def _name_key(word: str) -> str:
    return WRITTEN_UMLAUT.sub("", word)


def _unaccented(text: str) -> str:
    joined = "".join(letter for letter in text if unicodedata.category(letter) not in ("Sk", "Lm"))
    return "".join(letter for letter in unicodedata.normalize("NFKD", joined) if not unicodedata.combining(letter))
