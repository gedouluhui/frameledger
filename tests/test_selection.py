import itertools
import unittest
from fractions import Fraction as F

from frameledger.errors import InputError
from frameledger.selection import StreamingSelector, parse_time, select_indices


class SelectionTests(unittest.TestCase):
    def test_vfr_differs_by_policy(self):
        stamps=[F(5),F(126,25),F(129,25)]
        self.assertEqual(select_indices(stamps,[F(257,50)],'nearest'),[2])
        self.assertEqual(select_indices(stamps,[F(257,50)],'previous'),[1])

    def test_exact_tie_prefers_earlier(self):
        self.assertEqual(select_indices([F(0),F(1)],[F(1,2)],'nearest'),[0])

    def test_endpoints_and_repetition(self):
        self.assertEqual(select_indices([F(5),F(6)],[F(6),F(5),F(5)],'previous'),[1,0,0])

    def test_handwritten_bruteforce_oracle(self):
        for ticks in itertools.combinations(range(8),3):
            times=list(map(F,ticks))
            requests=[F(n,2) for n in range(2*ticks[0],2*ticks[-1]+1)]
            nearest=[min(range(3),key=lambda i:(abs(times[i]-q),i)) for q in requests]
            previous=[max(i for i in range(3) if times[i]<=q) for q in requests]
            self.assertEqual(select_indices(times,requests,'nearest'),nearest)
            self.assertEqual(select_indices(times,requests,'previous'),previous)

    def test_bad_input_is_rejected(self):
        for times,queries,policy in [([], [F(0)],'nearest'),([F(0)],[],'nearest'),
                ([F(0),F(0)],[F(0)],'nearest'),([F(1),F(0)],[F(0)],'nearest'),
                ([F(0),F(1)],[F(2)],'nearest'),([F(0),F(1)],[F(-1)],'previous'),
                ([0.,1.],[F(0)],'nearest'),([F(0)],[True],'nearest'),
                ([F(0)],[F(0)],'approximate')]:
            with self.subTest(times=times,queries=queries),self.assertRaises(InputError):
                select_indices(times,queries,policy)

    def test_exact_decimal_and_rational_parse(self):
        self.assertEqual(parse_time('0.14'),F(7,50))
        self.assertEqual(parse_time('1/3'),F(1,3))
        self.assertEqual(parse_time('-5'),F(-5))
        for value in ['NaN','inf','1/0','',True,0.14,'1'*1000]:
            with self.subTest(value=value),self.assertRaises(InputError):parse_time(value)


class StreamingSelectionTests(unittest.TestCase):
    timestamps = [F(5), F(11, 2), F(6), F(13, 2), F(7)]

    def run_selector(self, requests, origin, policy):
        selector = StreamingSelector(requests, origin=origin, policy=policy)
        for index, stamp in enumerate(self.timestamps):
            selector.observe(dict(index=index, media_time=str(stamp)))
        return selector.finish()

    def test_unsorted_duplicates_boundaries_origins_and_policies(self):
        cases = [
            ('first-frame', ['0.9', '0', '0.9', '2', '0.75'],
             [F(59, 10), F(5), F(59, 10), F(7), F(23, 4)]),
            ('media', ['5.9', '5', '5.9', '7', '5.75'],
             [F(59, 10), F(5), F(59, 10), F(7), F(23, 4)]),
        ]
        for origin, requests, wanted in cases:
            for policy in ('nearest', 'previous'):
                with self.subTest(origin=origin, policy=policy):
                    actual_wanted, indices = self.run_selector(requests, origin, policy)
                    self.assertEqual(actual_wanted, wanted)
                    self.assertEqual(indices, select_indices(self.timestamps, wanted, policy))
        self.assertEqual(self.run_selector(cases[0][1], 'first-frame', 'nearest')[1], [2, 0, 2, 4, 1])
        self.assertEqual(self.run_selector(cases[0][1], 'first-frame', 'previous')[1], [1, 0, 1, 4, 1])

    def test_out_of_domain_requests_fail_in_either_origin(self):
        cases = [
            ('first-frame', '-0.1'), ('first-frame', '2.1'),
            ('media', '4.9'), ('media', '7.1'),
        ]
        for origin, request in cases:
            with self.subTest(origin=origin, request=request), self.assertRaises(InputError):
                self.run_selector([request], origin, 'nearest')

    def test_request_budget_and_contract_are_validated(self):
        for requests, kwargs in [([], {}), (['0'] * 129, {}), ([0], {}),
                                 (['0'], {'origin': 'guess'}), (['0'], {'policy': 'approximate'})]:
            with self.subTest(requests=len(requests), kwargs=kwargs), self.assertRaises(InputError):
                StreamingSelector(requests, **kwargs)

    def test_long_synthetic_timeline_matches_exact_selector(self):
        timestamps = [F(index * index + 5 * index, 7) for index in range(2000)]
        requests = [str(timestamps[1999] - timestamps[0]), str(timestamps[1000] - timestamps[0]),
                    str(F(1, 3)), '0', str(timestamps[1] - timestamps[0]),
                    str(timestamps[1999] - timestamps[0])]
        wanted = [parse_time(request) + timestamps[0] for request in requests]
        for policy in ('nearest', 'previous'):
            selector = StreamingSelector(requests, origin='first-frame', policy=policy)
            for index, stamp in enumerate(timestamps):
                selector.observe(dict(index=index, media_time=str(stamp)))
            actual_wanted, indices = selector.finish()
            self.assertEqual(actual_wanted, wanted)
            self.assertEqual(indices, select_indices(timestamps, wanted, policy))


if __name__ == '__main__':
    unittest.main()
