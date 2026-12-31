# Final report

Edit `CampusFlow_report.md`, then build the PDF:

```bash
python3 -m pip install markdown pypdf      # once
python3 docs/report/build_report.py
```

It needs Google Chrome (or Edge) and prints the file name and the number of pages. Commit the `.md` and the `.pdf` together.

- **Your section:** edit only its text. The cover, the contents and the page numbers are made by the script.
- **Figures:** replace the file in `figures/` and keep its name. Screenshots are 1600 × 1000 pixels.
- **Tables:** leave an empty line above and below. More dashes under a header make its column wider.
- **Cover:** the lines between the two `---` at the top of the `.md`.

| Section | Author |
|---|---|
| 1, 2, 3, 9, Appendices | Nguyen Minh Quyen |
| 4, 5, 8 | Huynh Le Hoang Ngoc |
| 6 | Le Hai Ngoc |
| 7 | Pham Thao Linh |

Fonts in `fonts/`: Libertinus Serif (SIL Open Font License) and DejaVu Sans Mono (DejaVu license).
