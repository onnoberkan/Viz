import unittest

import numpy as np

import emg_movement

FS = 1000.


def trace(seconds=60, hum=0.):
    t = np.arange(int(seconds*FS))/FS
    return t, 20*np.random.RandomState(0).randn(len(t)) + hum*np.sin(2*np.pi*60*t)


def movement(x, y):
    return [(a, b) for a, b, kind in emg_movement.detect([dict(x=x, y=y)], FS).spans if kind != 'rest']


class EmgMovementTests(unittest.TestCase):
    def test_quiet_trace_is_left_unmarked(self):
        found = emg_movement.detect([dict(zip('xy', trace()))], FS)
        self.assertEqual(found.spans, [])
        self.assertIsNone(found.threshold)

    def test_movement_is_found_under_mains_hum(self):
        x, y = trace(hum=300.)
        y[20000:25000] += 100*np.random.RandomState(1).randn(5000)
        (start, end), = movement(x + 7, y)
        self.assertAlmostEqual(start, 27, delta=.3)
        self.assertAlmostEqual(end, 32, delta=.3)

    def test_short_blips_are_ignored(self):
        x, y = trace()
        for start in range(5000, 55000, 5000):
            y[start:start+200] += 2000*np.hanning(200)*np.random.RandomState(start).randn(200)
        self.assertEqual(movement(x, y), [])

    def test_one_strong_artifact_does_not_mark_the_recording(self):
        # The filter rings after a very strong 0.3 s artifact, so about a second around that one may be marked.
        for start, count, size, most in ((30000, 5, 30000, 0), (30000, 300, 2000, 1.2), (0, 50, 800, 0), (59950, 50, 800, 0)):
            x, y = trace()
            y[start:start+count] = size*np.random.RandomState(1).choice((-1, 1), count)
            self.assertLessEqual(sum(b - a for a, b in movement(x, y)), most, (start, count, size))

    def test_short_movements_in_a_row_are_kept(self):
        x, y = trace()
        for start in range(20000, 40000, 1000):
            y[start:start+400] *= 10
        (start, end), = movement(x, y)
        self.assertAlmostEqual(start, 20, delta=.5)
        self.assertAlmostEqual(end, 39.4, delta=.5)

    def test_spans_cover_the_trace_without_gaps(self):
        x, y = trace()
        for start in (10000, 30000):
            y[start:start+4000] *= 8
        spans = emg_movement.detect([dict(x=x, y=y)], FS).spans
        self.assertEqual([kind for *_, kind in spans], ['rest', 'voluntary', 'rest', 'voluntary', 'rest'])
        self.assertEqual((spans[0][0], spans[-1][1]), (x[0], x[-1]))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(spans, spans[1:])))

    def test_regular_bursts_are_tremor(self):
        # A rhythm that is too slow, too fast or too short is voluntary movement.
        for rate, seconds, expected in ((3.5, 10, 'tremor'), (5, 10, 'tremor'), (7, 10, 'tremor'), (1, 10, 'voluntary'), (1.5, 10, 'voluntary'),
                                        (9.5, 10, 'voluntary'), (12, 10, 'voluntary'), (5, 2, 'voluntary')):
            x, y = trace()
            on = (x >= 20) & (x < 20 + seconds)
            y[on] *= 1 + 12*(np.sin(2*np.pi*rate*x[on]) > 0)
            spans = emg_movement.detect([dict(x=x, y=y)], FS).spans
            self.assertEqual({kind for *_, kind in spans}, {'rest', expected}, (rate, seconds))

    def test_tremor_ends_where_its_bursts_do(self):
        x, y = trace()
        on = (x >= 20) & (x < 30)
        y[on] *= 1 + 12*(np.sin(2*np.pi*5*x[on]) > 0)
        (start, end), = movement(x, y)
        self.assertAlmostEqual(start, 20, delta=.75)
        self.assertAlmostEqual(end, 30, delta=.75)

    def test_irregular_bursts_are_voluntary(self):
        x, y = trace()
        starts = np.random.RandomState(3).choice(np.arange(20000, 40000, 100), 80, replace=False)
        for start in starts:
            y[start:start+100] *= 12
        self.assertNotIn('tremor', {kind for *_, kind in emg_movement.detect([dict(x=x, y=y)], FS).spans})

    def test_tremor_from_end_to_end_is_found_without_a_threshold(self):
        x, y = trace()
        found = emg_movement.detect([dict(x=x, y=y*(1 + 12*(np.sin(2*np.pi*4*x) > 0)))], FS)
        self.assertIsNone(found.threshold)
        self.assertEqual(found.spans, [[x[0], x[-1], 'tremor']])

    def test_level_is_smooth(self):
        x, y = trace()
        y[20000:25000] *= 8
        level, = emg_movement.detect([dict(x=x, y=y)], FS).levels
        inside = level['y'][(level['x'] > 21) & (level['x'] < 24)]
        # No held values, and no jumps from one drawn point to the next.
        self.assertTrue(np.all(np.diff(inside) != 0))
        self.assertLess(np.abs(np.diff(level['y'])).max(), .2*np.ptp(level['y']))

    def test_level_is_over_the_threshold_only_in_movement(self):
        x, y = trace()
        y[20000:25000] *= 8
        found = emg_movement.detect([dict(x=x, y=y)], FS)
        level, = found.levels
        over = level['x'][level['y'] > found.threshold]
        (start, end), = movement(x, y)
        self.assertTrue(np.all((over >= start) & (over <= end)))
        self.assertAlmostEqual(over[-1] - over[0], end - start, delta=.11)

    def test_short_or_empty_traces_do_not_fail(self):
        for count in (0, 10, 999, 1001, 1200):
            y = np.zeros(count, dtype=np.int16)
            self.assertEqual(emg_movement.detect([dict(x=np.arange(count)/FS, y=y)], FS).spans, [])
        self.assertEqual(emg_movement.detect([], FS).spans, [])

    def test_leading_channel_needs_a_clear_lead(self):
        def pick(**seconds):return emg_movement.leading_channel({key: [[0., 20., 'tremor'], [20., 20. + s, 'voluntary']] for key, s in seconds.items()})[0]
        self.assertEqual(pick(a=3., b=12.), 'b')
        self.assertEqual(pick(a=6., b=12.), 'b')
        self.assertIsNone(pick(a=7., b=12.))
        self.assertIsNone(pick(a=0., b=4.))
        self.assertIsNone(pick(a=30.))
        self.assertIsNone(emg_movement.leading_channel({})[0])

    def test_cautious_calls_weak_movement_unclear(self):
        x, y = trace()
        y[10000:15000] *= 2     # 6 dB over rest
        y[30000:35000] *= 4     # 12 dB over rest
        found = emg_movement.detect([dict(x=x, y=y)], FS)
        self.assertEqual([kind for *_, kind in found.spans], ['rest', 'voluntary', 'rest', 'voluntary', 'rest'])
        self.assertEqual([kind for *_, kind in found.cautious], ['rest', 'unclear', 'rest', 'voluntary', 'rest'])
        self.assertEqual([span[:2] for span in found.spans], [span[:2] for span in found.cautious])

    def test_cautious_needs_rest_to_compare_with(self):
        quiet = [np.zeros(200), np.full(100, 9.)]
        self.assertEqual(emg_movement.cautious([[0, 2, 'tremor'], [2, 3, 'voluntary']], quiet), [[0, 2, 'tremor'], [2, 3, 'unclear']])
        self.assertEqual(emg_movement.cautious([[0, 2, 'rest'], [2, 3, 'voluntary']], quiet), [[0, 2, 'rest'], [2, 3, 'voluntary']])
        self.assertEqual(emg_movement.cautious([], []), [])

    def test_cautious_compares_across_pauses_in_the_recording(self):
        # The rest is in the first piece and the movement in the second.
        x, y = trace(20)
        found = emg_movement.detect([dict(x=x, y=y), dict(x=x + 30, y=y*4)], FS)
        self.assertEqual([kind for *_, kind in found.cautious], ['rest', 'voluntary'])


if __name__ == '__main__':
    unittest.main()
