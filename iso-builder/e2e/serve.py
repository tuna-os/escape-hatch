"""Serve app/public for the e2e suite with the response headers of production.

Workers static assets apply app/public/_headers; `python3 -m http.server` does
not, so a Content-Security-Policy that breaks the page would pass the suite.
This covers the part of the format the file uses: an exact path or a pattern
with `*`, then indented `Name: value` lines. Every matching rule applies.
"""
from fnmatch import fnmatchcase
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.parse import urlsplit

PUBLIC = Path(__file__).resolve().parents[1] / 'app' / 'public'


def load_rules(text):
    """[(path pattern, [(name, value), ...]), ...] in file order."""
    rules = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if line[0].isspace():
            name, _, value = line.partition(':')
            rules[-1][1].append((name.strip(), value.strip()))
        else:
            rules.append((line.strip(), []))
    return rules


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        path = urlsplit(self.path).path
        # Read again for each response: an edit needs no server restart.
        for pattern, headers in load_rules((PUBLIC / '_headers').read_text()):
            if fnmatchcase(path, pattern):
                for name, value in headers:
                    self.send_header(name, value)
        super().end_headers()


if __name__ == '__main__':
    address = ('127.0.0.1', int(sys.argv[1]))
    ThreadingHTTPServer(address, partial(Handler, directory=str(PUBLIC))).serve_forever()
