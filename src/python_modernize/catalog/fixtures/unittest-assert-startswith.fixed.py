import unittest

class MyTest(unittest.TestCase):
    def test_x(self):
        self.assertStartsWith("abc", "a")
        self.assertNotEndsWith("abc", "z")
        self.assertTrue(other.startswith("a", 1))
        self.assertTrue(ok)
