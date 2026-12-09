import unittest
from demo_stream import demo


class StreamTest(unittest.TestCase):
    def test_stream(self):
        self.assertEqual(demo(), ['pass', 'invalid', 'block'])
