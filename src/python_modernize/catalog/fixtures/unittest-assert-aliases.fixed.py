import unittest

class MyTest(unittest.TestCase):
    def test_x(self):
        self.assertEqual(1, 1)
        self.assertRaises(ValueError, int, "x")
        self.assertRaisesRegex(ValueError, "x", int, "?")
        self.assertEqual(1, 1)
