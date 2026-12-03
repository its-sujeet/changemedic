# INT 334 Project Report

Generated in the format prescribed by `INT 334 Project File Format.doc`:

- A4, Times New Roman 12 pt, 1.5 line spacing
- Margins: top 1 in, left 1.5 in, bottom 1 in, right 1 in
- Centred cover page, Roman-numbered preliminary pages, Arabic page numbers
  centred in the footer (the first Introduction page is unnumbered)
- Chapter headings 16 pt bold capitals; sections 12 pt bold; sub-sections 12 pt
- Table captions above tables, figure captions below figures (10 pt)

## Files

| File | Purpose |
|---|---|
| `ChangeMedic_INT334_Project_Report.docx` | Editable Word report (submission copy) |
| `ChangeMedic_INT334_Project_Report.pdf` | Rendered copy for quick review and printing |
| `make_report.py` | Generator; rebuilds both files from the project docs |

## Regenerate

```bash
python3 docs/report/make_report.py        # needs python-docx and LibreOffice
```

The generator derives its content from the project documentation and source
layout, then converts the DOCX with LibreOffice and verifies TOC page numbers
against the rendered PDF before writing the final files.
