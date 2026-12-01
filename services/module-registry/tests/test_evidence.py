import json

import unittest

from t_module_registry.store import RegistryError, _evidence


class ReviewEvidenceTests(unittest.TestCase):
    def test_full_review_with_multibyte_reason_survives_roundtrip(self):
        reason = "я" * 1800
        evidence = {"tests": {"cases": ["x" * 450] * 57}, "semantic": {"reason": reason}, "reason": reason}
        encoded = json.dumps(evidence, ensure_ascii=False)
        self.assertGreater(len(encoded.encode()), 32_768)
        self.assertEqual(_evidence(encoded), evidence)


    def test_evidence_limit_counts_utf8_bytes(self):
        limit = 256 * 1024
        prefix, suffix = '{"reason":"', '"}'
        size = limit - len(prefix + suffix)
        raw = prefix + "я" * (size // 2) + "x" * (size % 2) + suffix
        self.assertEqual(len(raw.encode()), limit)
        self.assertTrue(_evidence(raw)["reason"])
        with self.assertRaisesRegex(RegistryError, "256 KiB"):
            _evidence(raw.replace(suffix, "x" + suffix))


if __name__ == "__main__":
    unittest.main()
