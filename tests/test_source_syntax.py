"""All application modules must be valid before they can be packaged."""
from pathlib import Path
import unittest


class SourceSyntaxTests(unittest.TestCase):
    def test_application_sources_compile(self):
        root = Path(__file__).resolve().parents[1]
        for source in root.glob('*.py'):
            with self.subTest(module=source.name):
                compile(source.read_bytes(), str(source), 'exec')


if __name__ == '__main__':
    unittest.main()
