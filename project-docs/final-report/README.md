# Final project report

The LaTeX source of the final report, in the ACM `acmart` format (`sigplan`, 10 pt). `paper.tex` includes one file per section, `ref.bib` holds the references, and `acmart.cls` is the class.

## The PDF

The PDF is not tracked by git. On every push to `main` that changes a file in this directory, the [Build reports](../../.github/workflows/build-reports.yml) workflow rebuilds it and replaces it in the rolling `reports` release:

- <https://github.com/ounuvar/coralnpu/releases/download/reports/final-report.pdf>

On a pull request that touches the report, the same workflow builds it as a check and attaches the PDF to the run as an artifact, so reviewers can read it before merging.

## Building locally

```bash
make -C project-docs/final-report
```

The build needs TeX Live with the packages in [`.github/tex-packages.txt`](../../.github/tex-packages.txt). The system TeX Live on the LRC servers (2017) lacks some of them. The Makefile uses a local TeX Live 2026 under `/misc/scratch/$USER/texlive` when one exists: install `scheme-small` there, then `tlmgr install $(grep -v '^#' .github/tex-packages.txt)`. `make clean` removes the build files.

## Writing

- Every number in the report must already be posted on its GitHub issue, with the configuration and the commit it was measured on (CLAUDE.md, "Ground rules").
- `\TODO{...}` marks text still to write, and `\tbd` marks a number not measured yet. Both print in red. Remove all of them before submitting: `grep -n -e TODO -e tbd *.tex`.
- Each section file names its issues in a comment at the top.
