# PDF reader

Turns PDF files into Markdown or plain text, written only in [Blood](https://github.com/anomalyco/blood). `blood-sandbox pdf` runs it inside a VM; see the [CLI guide](../docs/cli.md#pdf-to-markdown).

It also builds for the Mac, which is handy while working on it:

~~~sh
make reader-check
cd reader
../.build/blood build bpdf.main -o ../.build/blood-pdf-mac
../.build/blood-pdf-mac file.pdf
../.build/blood-pdf-mac --ocr MODELS scan.pdf    # MODELS holds en.onnx and en.chars.txt
../.build/blood-pdf-mac --stats file.pdf         # counts, fonts and problems on stderr
~~~

## What it reads

- Headings, paragraphs, lists, contents pages, code blocks, and tables with or without lines.
- Several columns, text printed sideways, and right-to-left scripts.
- Fonts that don't say which characters they hold: it looks inside the embedded font file.
- Files with a damaged index: it finds the objects itself.
- Scanned pages, with `--ocr`: Flate, raw, fax, JPEG, JBIG2 and JPEG 2000 pictures, also tilted, sideways or upside down.

Not yet: password-protected files, handwriting, letters outside the Latin alphabet in scans, and Chinese, Japanese and Korean files that rely on Adobe's character tables. A page with both printed text and a scan gives only the printed text, unless `--ocr-again` is given. Some plain lines in scans become headings.

## Results

Measured on a MacBook Air (M4) on December 31, 2026, outside a VM:

| Set | Compared with | Words found |
| --- | --- | ---: |
| 36 public text PDFs, 424,202 words | Apple PDFKit | 99.7% |
| 50 made scans of 10 pages | The exact text | 98.3-99.1% |
| First 10 pages of 10 real scans, 36,104 words | Apple's text recognition | 95.1% (87-98.5% per file) |

Apple's results contain mistakes too, so those two rows show agreement, not accuracy. Eight scanned pages took 12 s and 243 MB of memory, on battery in Low Power Mode. Up to four scanned pages are read together; a page with a huge picture is read alone, to save memory.

Inside a VM on the same Mac, the 36 text PDFs and the first two pages of ten real files gave exactly the same output. Startup and cleanup add about 0.7 s, and ten scanned pages took 24 s.

84 JBIG2 pictures from real PDFs decode to exactly the pixels Apple's decoder gives. 18 JPEG 2000 pictures differ from it by less than 1 of 255 on average. JPEG 2000 files with packed packet headers (PPM, PPT) aren't read.

## Layout

| Path | What |
| --- | --- |
| `pkg/bpdf` | The reader. `content` and `fonts` find the letters, `layout`, `grid` and `markdown` arrange them; `pictures`, `lines_of_ink` and `letters` read scans; `fax`, `jbig2*` and `jpx*` decode their pictures |
| `pkg/pdf` | Blood's own PDF package at v0.0.23, without its tests |
| `pkg/image` | The JPEG decoder from Blood's `image` package at v0.0.23 |
| `pkg/bloodonnx` | Runs the letter model. From kishorek/bloodonnx at `74c4abde`, changed to borrow weights and free results early, with faster convolutions (`pointwise`, `depthwise`), which `conv_tests` checks against the definition |
