import unittest
from unittest.mock import patch

from scenario_discovery.scenarios.global_events import political_events


class PoliticalTranslationTests(unittest.TestCase):
    def test_selected_markets_keep_their_order_after_translation(self):
        markets = [{"id": "3", "question": "Ceasefire by 2030?"},
                   {"id": "2", "question": "Military withdrawal?"}]
        first = [{"id": "2", "translation": "Вывод войск"},
                 {"id": "3", "translation": "Будет ли перемирие к 2030 году?"}]
        second = [{"id": "3", "translation": "Заключение перемирия к 2030 году"}]
        with patch("scenario_discovery.scenarios.global_events.request_scenarios", side_effect=[first, second]):
            self.assertEqual(political_events(markets), [second[0]["translation"], first[0]["translation"]])
