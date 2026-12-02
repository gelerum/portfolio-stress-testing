from contextlib import nullcontext
from unittest.mock import Mock

import psycopg
from news_rpc import _nearby_publications


def test_invalid_revision_does_not_hide_other_search_results():
    db = Mock()
    db.transaction.side_effect = nullcontext
    neighbors = Mock()
    neighbors.fetchall.return_value = [
        {'article_id': 'corrupt', 'content_version': 1},
        {'article_id': 'clean', 'content_version': 2},
    ]
    clean = Mock()
    clean.fetchone.return_value = {'article_id': 'clean', 'title': 'Valid publication'}
    db.execute.side_effect = [psycopg.errors.CharacterNotInRepertoire(), neighbors,
                              psycopg.errors.CharacterNotInRepertoire(), clean]
    assert _nearby_publications(db, {}) == [clean.fetchone.return_value]
    assert db.transaction.call_count == 3
    assert db.execute.call_args.args[1] == {'article_id': 'clean', 'content_version': 2}

