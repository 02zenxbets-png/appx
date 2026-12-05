#!/bin/bash
export PATH="/home/runner/workspace/.pythonlibs/bin:$PATH"
export PYTHONPATH="/home/runner/workspace/.pythonlibs/lib/python3.12/site-packages:$PYTHONPATH"

gunicorn --bind=0.0.0.0:${PORT:-5000} --reuse-port app:app &
python -m Extractor
