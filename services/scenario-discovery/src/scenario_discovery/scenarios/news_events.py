"""Conservative grouping of near-identical news headlines, not event inference."""

import re
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher

DIRECTION = re.compile(r"\b(?:не|нет|без|повыс\w*|сниз\w*|рост\w*|сократ\w*|продл\w*|отмен\w*|опроверг\w*|"
                       r"подтверд\w*|предлож\w*|заплан\w*|возобнов\w*)\b")
NUMBER = re.compile(r"(?<!\w)[+−-]?\d+(?:[.,]\d+)?%?")


def _normalize(text):
    return ' '.join(re.findall(r"\w+", text.casefold().replace('ё', 'е')))


def _key(article):
    title = article.get('title', '').casefold().replace('ё', 'е')
    published = datetime.fromisoformat(article['published_at'])
    return (_normalize(title), tuple(NUMBER.findall(title)), set(DIRECTION.findall(title)),
            published if published.tzinfo else published.replace(tzinfo=UTC))


def _same_event(left, right):
    a, numbers, direction, published = left
    b, other_numbers, other_direction, other_published = right
    if numbers != other_numbers or direction != other_direction or abs(published - other_published) > timedelta(days=2):
        return False
    if a == b and len(a.split()) >= 4:
        return True
    words, other_words = set(a.split()), set(b.split())
    return (len(words & other_words) >= 5 and len(words & other_words) / len(words | other_words) >= 0.8
            and SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.9)


def group_events(articles, *, excluded=()):
    """Input is ranked best-first; preserve independent provenance of related rows."""
    groups = []
    excluded = set(excluded)
    for article in articles:
        key = _key(article)
        for group in groups:
            if _same_event(group[0], key):
                group[1].append(article)
                break
        else:
            groups.append((key, [article]))
    events = []
    for _, members in groups:
        if any(article['article_id'] in excluded for article in members):
            continue
        best, *others = members
        sources = {best.get('source_name', '').casefold().strip()}
        related = []
        for article in others:
            source = article.get('source_name', '').casefold().strip()
            if source and source not in sources:
                related.append(article)
                sources.add(source)
                if len(related) == 2:
                    break
        events.append({**best, 'related_sources': related} if related else best)
    return events
