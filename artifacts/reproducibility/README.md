# Preserved XAUUSD 2025 scan sources

This is a new preservation artifact for the completed annual scan. It is not an
original CED-One blueprint, a new scan, or an amendment to the research results.

`xauusd-2025-v3-fixed-b57fd95fb9b5-sources.tar.gz` contains the exact 97 Python
source files named by the completed scan's sealed plan, plus three provenance
files: the byte-identical plan, a preservation manifest, and current packaging
metadata. Packaging metadata is supplementary and was not part of the original
source seal. No dataset, checkpoint, SQLite archive, or virtual environment is
included.

- Original plan seal: `b57fd95fb9b541a6681420c8a9ca0e02eab21c48e3b50c55609aa206307b9872`
- Original plan file SHA256: `039f805764f70dd54f869abd6216f2fe70bb5a6408546851932b2fc87331072e`
- Archive SHA256: `b4a15ae2d1d739a5fc0021ec97640b1bb41a99385ef26c235356c8a409ff9820`
- Archive size: 567,933 bytes; original Python sources: 1,725,205 bytes.
- Preservation interpreter: CPython 3.12.10. Reproduction across other runtime
  environments has not been certified.

The original runner hashes every Python file beneath `src/ced_one` and every
top-level Python script. Consequently, adding product modules changes that map
even when all 97 original source files remain byte-identical. The existing
resume/verification guard must continue to reject the changed map. This archive
allows the original map to be restored separately, without weakening that guard
or reverting current development.

## Restore separately when needed

Verify the archive SHA256 above before extraction. Extract only into a new,
empty directory outside the active repository and the original research output.
Run these commands from the project root; they only restore source files:

```bash
RESEARCH_SOURCE_DIR="$(mktemp -d /private/tmp/ced-one-year-sources.XXXXXX)"
tar -xzf "artifacts/reproducibility/xauusd-2025-v3-fixed-b57fd95fb9b5-sources.tar.gz" \
  -C "$RESEARCH_SOURCE_DIR"
export PYTHONPATH="$RESEARCH_SOURCE_DIR/src"
export PYTHONDONTWRITEBYTECODE=1
```

Before any later research execution, verify that the restored source map has
exactly the 97 manifest entries and that every entry matches its SHA256. Keep
`PYTHONPATH` pointed at the restored `src` directory, use the restored runner
path, and invoke the existing interpreter from the project root:
`.venv/bin/python -B`.
This avoids importing current development through the editable installation.

The original dataset, manifest, replay profile and schedule remain at their
existing locations and must pass their original bindings. Do not put newer
Python modules into the restored tree. Use a separate output directory for any
new research execution; never replace the completed results. Restoration is
not authorization to run a scan or verification phase. Neither was executed
while creating this artifact.

Creation verification reopened the archive, checked its 100 regular-file
members, compared all 97 source hashes and the original plan bytes, and confirmed
the corresponding originals were unchanged. This proves source preservation,
not a new functional replay of the annual result.
