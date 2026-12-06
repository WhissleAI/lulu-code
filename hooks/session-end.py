#!/usr/bin/env python3
"""SessionEnd: prune old session files, refresh the code index in the background."""
from _run import run


def main(data):
    from lulu_arc.engine import on_session_end
    on_session_end(data)


run(main)
