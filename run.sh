#!/usr/bin/env sh
# First run creates a virtual environment and installs the four dependencies.
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
[ -f .env ] || { cp .env.example .env; echo "Created .env - add your API key there, then restart."; }
python run.py "$@"
