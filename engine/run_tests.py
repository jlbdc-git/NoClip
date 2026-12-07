#!/usr/bin/env python3
"""Run the engine test suite: python engine/run_tests.py"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

loader = unittest.TestLoader()
suite = loader.discover(str(HERE / "tests"), top_level_dir=str(HERE))
runner = unittest.TextTestRunner(verbosity=2)
result = runner.run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
