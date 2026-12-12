#!/bin/sh
# Run from the checkout with its virtual environment activated.
set -eu
python -m compileall -q cortex tests
python -m unittest discover -s tests -v
python tests/measure.py
