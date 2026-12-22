"""Lexical relevance for public RSS results and legacy Relay source lists."""

import re
import time
import unicodedata
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

FOLD = str.maketrans("أإآٱىؤئ", "اااايوي")
STOP = set(
    """
من ما هو هي هل هذا هذه عن في الي مع اي متي كيف لماذا اين كم اخر الان حاليا الحالي الحالية الراهن
اليوم جديد الجديد الاحدث اخبار احدث حكم كان يكون ابحث بحث لي اريد اعطني معلومات حول مصادر روابط
the an a in of on for is are was were to and or who what how where when why with
current latest today news now find about search please
""".split()
)
CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
AR = re.compile(r"[ء-ي]")


def normalize(text):
    return re.sub(
        r"[\u0640\u064b-\u065f\u0670]",
        "",
        unicodedata.normalize("NFKC", text).casefold(),
    ).translate(FOLD)


def keywords(text):
    words = []
    for word in re.findall(r"[^\W_]+", normalize(text)):
        if word in STOP or len(word) < 2:
            continue
        if AR.search(word):
            word = re.sub(r"^(?:[وفبك]?ال|لل)(?=.{3})", "", word)
            if word.endswith("ا") and len(word) > 4:
                word = word[:-1]
            if word.endswith("ية") and len(word) > 5:
                word = word[:-2]
            elif word.endswith("ي") and len(word) > 4:
                word = word[:-1]
        elif word.endswith("s") and len(word) > 4 and not word.endswith("ss"):
            word = word[:-1]
        if word not in STOP:
            words.append(word)
    return set(words)


def retrieval_query(query):
    """Drop conversational wording from short Arabic office-holder questions."""
    if len(query.split()) <= 12 and re.search(r"من هو|من هي", query) and "رئيس" in query:
        simple = re.sub(r"\b(من هو|من هي|حكم|يحكم|الذي|التي|آخر|اخر)\b", " ", query)
        if re.search(r"\b(آخر|اخر)\b", query) and "الحالي" not in simple:
            simple += " الحالي"
        return " ".join(simple.split())
    return query


def right_office(query, title):
    q, t = normalize(query), normalize(title)
    if "رييس" in q and not re.search(r"رييس\s+(?:حزب|البرلمان|مجلس (?!الوزراء)|نادي|شركة)", q):
        minister = r"رييسا?\s+(?:ل?(?:مجلس\s+)?(?:ال)?وزراء|(?:ال)?حكوم[ةه])"
        if re.search(minister, q):
            return bool(re.search(minister, t))
        if re.search(minister, t) or re.search(r"رييس\s+(?:مجلس|حزب|البرلمان|نادي|شركة)", t):
            return False
    if "president" in q and "prime minister" in t and "president" not in t:
        return False
    return True


def score(query, title, snippet=""):
    if CJK.search(title) and not CJK.search(query):
        return 0
    if not right_office(query, title):
        return 0
    keys = keywords(query)
    if not keys:
        return 0
    headline = keywords(title)
    matched = headline & keys
    if not matched:
        return 0
    hits = matched | (keywords(snippet) & keys)
    if not any(not k.isnumeric() for k in matched) and any(not k.isnumeric() for k in keys):
        return 0
    subjects = {k for k in keys if not k.isnumeric() and k not in {"جمهور", "republic", "of"}}
    if len(subjects) <= 2 and not subjects.issubset(hits):
        return 0
    minimum = min(len(keys), max(2, (len(keys) + 1) // 2))
    if len(hits) < minimum and not (subjects and subjects.issubset(hits)):
        return 0
    if AR.search(query) and not AR.search(title) and not any(re.search("[a-z]", term) for term in matched):
        return 0
    return (2 * len(matched) + len(hits)) / len(keys)


def identity(link):
    parts = urlsplit(link)
    params = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid"}
    ]
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc.lower(),
            parts.path.rstrip("/"),
            urlencode(params),
            "",
        )
    )


def ranked(query, candidates):
    entries = []
    current = re.search(r"\b(?:الحالي|الحالية|حاليا|اليوم|current|latest|today|now)\b", normalize(query))
    if re.search(r"\b(?:19|20)\d{2}\b", query):
        current = False
    for r in candidates:
        weight = score(query, r["title"], r.get("snippet", ""))
        if not weight:
            continue
        if current:
            title = normalize(r["title"])
            if re.search(r"\b(?:السابق|الاسبق|الراحل|former|late)\b", title):
                continue
            try:
                age = (time.time() - parsedate_to_datetime(r["date"]).timestamp()) / 86400
                if age > 365:
                    continue
                weight += 0.4 / (1 + max(age, 0) / 90)
            except (TypeError, ValueError, OverflowError, KeyError):
                pass
            if re.search(r"\b(?:انتخاب|ينتخب|انتخب|الجديد|من هو|elected)\b", title):
                weight += 0.7
        entries.append((weight, r))
    links, titles = set(), set()
    results = []
    for weight, entry in sorted(entries, key=lambda pair: -pair[0]):
        if not weight:
            break
        link = identity(entry["url"])
        title = normalize(entry["title"].rsplit(" - ", 1)[0])
        if link in links or title in titles:
            continue
        links.add(link)
        titles.add(title)
        results.append(entry)
        if len(results) == 5:
            break
    return results


def visible_events(activity, prompt, answer):
    """Hide unrelated old batches without altering stored run events."""
    seen = set()
    output = []
    for event in activity:
        if event["kind"] != "search_sources":
            output.append(dict(event))
            continue
        sources = event["detail"]["sources"]
        if not event["detail"].get("filtered"):
            topics = keywords(prompt)
            supported = keywords((answer or "")[:3000])
            sources = [
                s
                for s in sources
                if (not CJK.search(s["title"]) or CJK.search(prompt))
                and (score(prompt, s["title"]) or len(supported & keywords(s["title"])) >= 2 or not topics)
            ]
        unique = []
        for s in sources:
            try:
                key = identity(s["url"])
            except ValueError:
                continue
            if key not in seen:
                seen.add(key)
                unique.append(s)
        if unique:
            output.append({**event, "detail": {"sources": unique}})
    return output
