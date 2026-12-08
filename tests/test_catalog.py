"""Local mini-catalog query and license tests (CPython, no .NET)."""
import unittest

from bridge.catalog import CATALOG, CATALOG_LICENSE, query
from bridge.core import BridgeError


class CatalogTests(unittest.TestCase):
    def test_m42_field_query_returns_bright_local_targets(self):
        result = query({'ra_deg': 83.82, 'dec_deg': -5.39, 'radius_deg': 0.8, 'limit': 5})
        ids = [target['id'] for target in result['targets']]
        self.assertIn('M42', ids)
        self.assertIn('M43', ids)
        self.assertEqual(result['catalog'], 'SharpCap Bridge mini catalog v1')
        self.assertIn('OpenNGC', CATALOG_LICENSE)
        self.assertLessEqual(len(result['targets']), 5)
        for target in result['targets']:
            self.assertEqual(target['epoch'], 'J2000')
            self.assertIn('separation_deg', target)

    def test_text_search_without_center_and_kind_filter(self):
        result = query({'q': 'orion', 'limit': 20})
        names = ' '.join(target['name'] for target in result['targets'])
        self.assertIn('M42', names)
        stars = query({'q': 'Vega', 'kinds': ['star'], 'limit': 10})
        self.assertEqual([target['id'] for target in stars['targets']], ['Vega'])
        self.assertGreaterEqual(len(CATALOG), 30)

    def test_invalid_queries_are_rejected(self):
        for params, code in (
                ({'q': ''}, 'invalid_params'),
                ({'ra_deg': 10}, 'invalid_params'),
                ({'ra_deg': 10, 'dec_deg': 0, 'radius_deg': 0.001}, 'out_of_range'),
                ({'ra_deg': 10, 'dec_deg': 0, 'radius_deg': 1, 'limit': 0}, 'invalid_params'),
                ({'q': 'M42', 'kinds': ['nebula']}, 'invalid_params'),
                ({'q': 'M42', 'unknown': 1}, 'invalid_params')):
            with self.assertRaises(BridgeError) as raised:
                query(params)
            self.assertEqual(raised.exception.code, code, params)


if __name__ == '__main__':
    unittest.main()
