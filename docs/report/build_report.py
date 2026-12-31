#!/usr/bin/env python3
"""Builds CampusFlow_report.pdf from CampusFlow_report.md.

    pip install markdown pypdf
    python3 docs/report/build_report.py            # writes the PDF next to the .md
    python3 docs/report/build_report.py out.pdf    # or somewhere else

Needs Google Chrome, Chromium or Microsoft Edge (131 or later) to print the page; set CHROME to its path if
it is not found. The cover comes from the block between the two --- lines at the top of the .md file. The
contents and their page numbers are made automatically: headings "## " and "### " are the entries.
"""
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import markdown
    from pypdf import PdfReader
except ImportError as e:
    sys.exit(f'Missing Python package: {e.name}. Run: python3 -m pip install markdown pypdf')

HERE = Path(__file__).resolve().parent
SOURCE = HERE / 'CampusFlow_report.md'
BROWSERS = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser',
]


def find_browser():
    for name in [os.environ.get('CHROME'), *BROWSERS]:
        path = name and (shutil.which(name) or (name if os.path.isfile(name) else None))
        if path:
            return path
    sys.exit('Google Chrome was not found. Install it, or set CHROME to the path of a Chromium browser.')


def read_source():
    """(cover fields, Markdown text). A field may repeat (member)."""
    text = SOURCE.read_text(encoding='utf-8')
    match = re.match(r'---\n(.*?)\n---\n', text, re.S)
    if not match:
        sys.exit(f'{SOURCE.name}: the cover block between two --- lines is missing at the top.')
    fields = {}
    for line in match[1].splitlines():
        key, _, value = line.partition(':')
        fields.setdefault(key.strip(), []).append(value.strip())
    missing = {'course', 'kind', 'title', 'instructor', 'member', 'date'} - set(fields)
    if missing:
        sys.exit(f'{SOURCE.name}: missing on the cover: {", ".join(sorted(missing))}')
    return fields, text[match.end():]


def check_figures(text):
    missing = [src for src in re.findall(r'<img[^>]*src="([^"]+)"', text) if not (HERE / src).is_file()]
    if missing:
        sys.exit('Missing figure files: ' + ', '.join(missing))


def body_html(text):
    """The report body. The number of dashes under a table header sets the relative column widths."""
    prose = re.sub(r'^```.*?^```', '', text, flags=re.M | re.S)
    rulers = re.findall(r'^\|(?:\s*:?-+:?\s*\|)+\s*$', prose, re.M)
    page = markdown.markdown(text, extensions=['tables', 'fenced_code', 'sane_lists', 'toc'])
    if page.count('<table>') != len(rulers):
        sys.exit(f'{len(rulers)} tables in the source but {page.count("<table>")} in the result: '
                 'a table needs an empty line above and below it.')
    for ruler in rulers:
        dashes = [cell.count('-') for cell in ruler.strip().strip('|').split('|')]
        cols = ''.join(f'<col style="width:{100 * n / sum(dashes):.2f}%">' for n in dashes)
        page = page.replace('<table>', f'<table class="t"><colgroup>{cols}</colgroup>', 1)
    return page


def cover_html(fields):
    one = {key: html.escape(values[0]) for key, values in fields.items()}
    team = ''.join('<tr>' + ''.join(f'<td>{html.escape(part.strip())}</td>' for part in member.split(',')) + '</tr>'
                   for member in fields['member'])
    return (f'<div class="cover"><img src="figures/logo.png" alt="VinUniversity">'
            f'<div>College of Engineering and Computer Science</div>'
            f'<div class="course">{one["course"]}<br><b>{one["kind"]}</b></div><h1>{one["title"]}</h1>'
            f'<div>Instructor: {one["instructor"]}</div><div class="team">Group members</div>'
            f'<table style="text-align:left">{team}</table><div class="date">{one["date"]}</div></div>')


def contents_html(headings, pages):
    rows = ''.join(f'<p class="l{level}"><a href="#{ident}">{re.sub("<[^>]+>", "", title)}</a><i></i>'
                   f'<span>{pages.get(ident, "00")}</span></p>' for level, ident, title in headings)
    return f'<div class="toc"><h2>Contents</h2>{rows}</div>'


def print_pdf(browser, page, pdf):
    # The page file must be next to the figures, fonts and style sheet it refers to.
    source = HERE / '_report_build.html'
    source.write_text(page, encoding='utf-8')
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            cmd = [browser, '--headless=new', '--disable-gpu', '--no-first-run', f'--user-data-dir={profile}',
                   '--no-pdf-header-footer', '--generate-pdf-document-outline', f'--print-to-pdf={pdf}', source.as_uri()]
            if hasattr(os, 'geteuid') and os.geteuid() == 0:
                cmd.insert(1, '--no-sandbox')
            pdf.unlink(missing_ok=True)
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if not pdf.is_file():
            sys.exit(f'{browser} did not write the PDF:\n{run.stderr[-800:]}')
    finally:
        source.unlink(missing_ok=True)


def main():
    out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else SOURCE.with_suffix('.pdf')
    browser = find_browser()
    fields, text = read_source()
    check_figures(text)
    body = body_html(text)
    headings = re.findall(r'<h([23]) id="([^"]+)">(.*?)</h\1>', body, re.S)
    pages = {}
    with tempfile.TemporaryDirectory() as tmp:
        draft = Path(tmp) / 'report.pdf'
        for _round in range(2):                 # the first round only finds the page of each heading
            print_pdf(browser, f'<!DOCTYPE html><html lang="en"><meta charset="utf-8">'
                               f'<title>{html.escape(fields["title"][0])}</title><link rel="stylesheet" href="style.css">'
                               f'<body>{cover_html(fields)}{contents_html(headings, pages)}{body}', draft)
            reader = PdfReader(draft)
            targets = {name.lstrip('/'): dest for name, dest in reader.named_destinations.items()}
            lost = [ident for _level, ident, _title in headings if ident not in targets]
            if lost:
                sys.exit(f'No page found for: {", ".join(lost)}')
            pages = {ident: reader.get_destination_page_number(targets[ident]) + 1 for _l, ident, _t in headings}
        count = len(reader.pages)
        shutil.copyfile(draft, out)
    print(f'{out} ({count} pages)')


if __name__ == '__main__':
    main()
